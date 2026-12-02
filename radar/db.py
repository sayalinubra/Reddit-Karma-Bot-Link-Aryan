"""SQLite storage for posts, triage status and subreddit config."""
import math
import sqlite3
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
DB_PATH = ROOT / "data" / "radar.db"

STATUSES = ("inbox", "queue", "acted", "ignored")

# Seeded on first run; managed from the Settings page afterwards.
DEFAULT_SUBREDDITS = [
    "IndiaAlgoTrading",
    "IndianStreetBets",
    "IndiaStreetBets",
    "IndianStockMarket",
    "IndiaStockMarket",
    "NSEbets",
    "NSEBetsIndia",
    "IndianTradingBets",
    "DalalStreetTalks",
    "IndianStocks",
    "BhartiyaStockMarket",
    "IndiaOptionsSelling",
]

SCHEMA = """
CREATE TABLE IF NOT EXISTS posts (
    id            TEXT PRIMARY KEY,          -- reddit fullname, e.g. t3_abc123
    subreddit     TEXT NOT NULL,
    title         TEXT NOT NULL,
    author        TEXT,
    permalink     TEXT NOT NULL,
    link_url      TEXT,
    body          TEXT,
    thumbnail     TEXT,
    flair         TEXT,
    created_utc   INTEGER NOT NULL,
    first_seen    INTEGER NOT NULL,
    score         INTEGER,                   -- NULL until the API source is enabled
    num_comments  INTEGER,                   -- NULL until the API source is enabled
    upvote_ratio  REAL,
    seen_comments INTEGER NOT NULL DEFAULT 0,  -- comments observed via the comments feed
    last_comment_utc INTEGER,
    stats_updated INTEGER,
    status        TEXT NOT NULL DEFAULT 'inbox',
    status_at     INTEGER,
    source        TEXT
);
CREATE INDEX IF NOT EXISTS idx_posts_created ON posts(created_utc DESC);
CREATE INDEX IF NOT EXISTS idx_posts_status ON posts(status, created_utc DESC);
CREATE INDEX IF NOT EXISTS idx_posts_sub ON posts(subreddit COLLATE NOCASE);

CREATE TABLE IF NOT EXISTS comments_seen (
    id          TEXT PRIMARY KEY,
    post_id     TEXT NOT NULL,
    created_utc INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS subreddits (
    name        TEXT PRIMARY KEY COLLATE NOCASE,
    enabled     INTEGER NOT NULL DEFAULT 1,
    added_at    INTEGER NOT NULL,
    last_ok_at  INTEGER,
    last_error  TEXT
);

CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);
"""


def _hot(score, comments, created_utc, now):
    """Engagement per hour with gravity, so fresh active posts rank above old big ones."""
    hours = max(0.0, (now - created_utc) / 3600.0)
    return ((score or 0) + 2 * (comments or 0)) / math.pow(hours + 2, 1.5)


class DB:
    def __init__(self, path: Path = DB_PATH):
        path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(path, check_same_thread=False)
        self.conn.row_factory = sqlite3.Row
        self.conn.execute("PRAGMA journal_mode=WAL")
        self.conn.create_function("hot", 4, _hot, deterministic=True)
        self.conn.executescript(SCHEMA)
        if not self.conn.execute("SELECT 1 FROM subreddits LIMIT 1").fetchone():
            now = int(time.time())
            self.conn.executemany(
                "INSERT INTO subreddits(name, added_at) VALUES (?, ?)",
                [(s, now) for s in DEFAULT_SUBREDDITS],
            )
        self.conn.commit()

    # ---- meta -------------------------------------------------------------
    def get_meta(self, key, default=None):
        row = self.conn.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return row["value"] if row else default

    def set_meta(self, key, value):
        self.conn.execute(
            "INSERT INTO meta(key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            (key, str(value)),
        )
        self.conn.commit()

    # ---- subreddits -------------------------------------------------------
    def subreddits(self, enabled_only=False):
        sql = "SELECT * FROM subreddits"
        if enabled_only:
            sql += " WHERE enabled=1"
        return [dict(r) for r in self.conn.execute(sql + " ORDER BY name COLLATE NOCASE")]

    def add_subreddit(self, name):
        self.conn.execute(
            "INSERT OR IGNORE INTO subreddits(name, added_at) VALUES (?, ?)", (name, int(time.time()))
        )
        self.conn.commit()

    def set_subreddit_enabled(self, name, enabled):
        self.conn.execute("UPDATE subreddits SET enabled=? WHERE name=?", (int(enabled), name))
        self.conn.commit()

    def remove_subreddit(self, name):
        self.conn.execute("DELETE FROM subreddits WHERE name=?", (name,))
        self.conn.commit()

    def mark_subreddit(self, name, error=None):
        if error:
            self.conn.execute("UPDATE subreddits SET last_error=? WHERE name=?", (error, name))
        else:
            self.conn.execute(
                "UPDATE subreddits SET last_ok_at=?, last_error=NULL WHERE name=?", (int(time.time()), name)
            )
        self.conn.commit()

    # ---- posts ------------------------------------------------------------
    def insert_posts(self, posts, source):
        """Insert unseen posts; refresh stats on known ones. Returns the newly inserted posts."""
        now = int(time.time())
        new = []
        for p in posts:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO posts(id, subreddit, title, author, permalink, link_url, body, "
                "thumbnail, flair, created_utc, first_seen, score, num_comments, upvote_ratio, "
                "stats_updated, source) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    p["id"], p["subreddit"], p["title"], p.get("author"), p["permalink"],
                    p.get("link_url"), p.get("body"), p.get("thumbnail"), p.get("flair"),
                    p["created_utc"], now, p.get("score"), p.get("num_comments"),
                    p.get("upvote_ratio"), now if p.get("score") is not None else None, source,
                ),
            )
            if cur.rowcount:
                new.append(p)
                # Comments can arrive before their post does; credit them now.
                self.conn.execute(
                    "UPDATE posts SET seen_comments=(SELECT COUNT(*) FROM comments_seen WHERE post_id=?), "
                    "last_comment_utc=(SELECT MAX(created_utc) FROM comments_seen WHERE post_id=?) WHERE id=?",
                    (p["id"], p["id"], p["id"]),
                )
            elif p.get("score") is not None:
                self.update_stats([p])
        self.conn.commit()
        return new

    def update_stats(self, posts):
        now = int(time.time())
        self.conn.executemany(
            "UPDATE posts SET score=?, num_comments=?, upvote_ratio=?, flair=COALESCE(?, flair), "
            "stats_updated=? WHERE id=?",
            [(p["score"], p["num_comments"], p.get("upvote_ratio"), p.get("flair"), now, p["id"]) for p in posts],
        )
        self.conn.commit()

    def record_comments(self, comments):
        """comments: iterable of (comment_id, post_id, created_utc). Returns number of new ones."""
        added = 0
        for cid, pid, created in comments:
            cur = self.conn.execute(
                "INSERT OR IGNORE INTO comments_seen(id, post_id, created_utc) VALUES (?,?,?)",
                (cid, pid, created),
            )
            if cur.rowcount:
                added += 1
                self.conn.execute(
                    "UPDATE posts SET seen_comments = seen_comments + 1, "
                    "last_comment_utc = MAX(COALESCE(last_comment_utc, 0), ?) WHERE id=?",
                    (created, pid),
                )
        self.conn.commit()
        return added

    def known_ids(self, ids):
        if not ids:
            return set()
        q = ",".join("?" * len(ids))
        return {r["id"] for r in self.conn.execute(f"SELECT id FROM posts WHERE id IN ({q})", list(ids))}

    def post_count(self):
        return self.conn.execute("SELECT COUNT(*) FROM posts").fetchone()[0]

    def recent_ids(self, max_age_hours):
        cutoff = int(time.time()) - max_age_hours * 3600
        return [r["id"] for r in self.conn.execute(
            "SELECT id FROM posts WHERE created_utc >= ? ORDER BY created_utc DESC", (cutoff,)
        )]

    def newest_created(self, subreddit):
        row = self.conn.execute(
            "SELECT MAX(created_utc) FROM posts WHERE subreddit=? COLLATE NOCASE", (subreddit,)
        ).fetchone()
        return row[0]

    def set_status(self, post_id, status):
        if status not in STATUSES:
            raise ValueError(status)
        cur = self.conn.execute(
            "UPDATE posts SET status=?, status_at=? WHERE id=?", (status, int(time.time()), post_id)
        )
        self.conn.commit()
        return cur.rowcount > 0

    def counts(self):
        out = {s: 0 for s in STATUSES}
        for r in self.conn.execute("SELECT status, COUNT(*) c FROM posts GROUP BY status"):
            out[r["status"]] = r["c"]
        out["all"] = sum(out.values())
        return out

    def query_posts(self, status="inbox", subs=None, since_hours=None, q=None, min_score=None,
                    min_comments=None, sort="new", limit=50, offset=0):
        where, args = [], []
        if status and status != "all":
            where.append("status = ?")
            args.append(status)
        if subs:
            where.append(f"subreddit COLLATE NOCASE IN ({','.join('?' * len(subs))})")
            args.extend(subs)
        if since_hours:
            where.append("created_utc >= ?")
            args.append(int(time.time() - since_hours * 3600))
        if q:
            where.append("(title LIKE ? OR body LIKE ? OR author LIKE ?)")
            like = f"%{q}%"
            args.extend([like, like, like])
        if min_score is not None:
            where.append("COALESCE(score, 0) >= ?")
            args.append(min_score)
        if min_comments is not None:
            where.append("COALESCE(num_comments, seen_comments) >= ?")
            args.append(min_comments)
        clause = ("WHERE " + " AND ".join(where)) if where else ""

        now = int(time.time())
        order = {
            "new": "created_utc DESC",
            "old": "created_utc ASC",
            "comments": "COALESCE(num_comments, seen_comments) DESC, created_utc DESC",
            "score": "score IS NULL, score DESC, created_utc DESC",
            "hot": f"hot(score, COALESCE(num_comments, seen_comments), created_utc, {now}) DESC",
            "recent_activity": "last_comment_utc IS NULL, last_comment_utc DESC",
            "status_at": "status_at DESC",
        }.get(sort, "created_utc DESC")

        total = self.conn.execute(f"SELECT COUNT(*) FROM posts {clause}", args).fetchone()[0]
        rows = self.conn.execute(
            f"SELECT * FROM posts {clause} ORDER BY {order} LIMIT ? OFFSET ?", args + [limit, offset]
        )
        return total, [dict(r) for r in rows]
