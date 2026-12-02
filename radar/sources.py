"""Reddit data sources.

RSSSource works with no credentials (posts + comment activity, no scores).
APISource is used automatically once Reddit API keys are present in .env
(adds live upvotes / comment counts and deeper catch-up).
"""
import asyncio
import html
import logging
import os
import re
import time
import xml.etree.ElementTree as ET
from datetime import datetime

import httpx

from .db import ROOT

log = logging.getLogger("radar.sources")

USER_AGENT = "windows:nubra-radar:0.1 (local read-only dashboard)"
ATOM = "{http://www.w3.org/2005/Atom}"
MEDIA = "{http://search.yahoo.com/mrss/}"
BODY_MAX = 4000


class RateLimited(Exception):
    def __init__(self, delay):
        super().__init__(f"rate limited, backing off {int(delay)}s")
        self.delay = delay


class SubredditError(Exception):
    pass


class Fetcher:
    """Serialises all requests to Reddit with an adaptive gap between them.

    Each 429 doubles the gap (up to max_gap) and pauses; each success shrinks it
    back toward min_gap, so the fetcher settles at whatever pace Reddit tolerates.
    """

    def __init__(self, min_gap, max_gap=None):
        self.client = httpx.AsyncClient(
            headers={"User-Agent": USER_AGENT}, timeout=25, follow_redirects=False
        )
        self.min_gap = min_gap
        self.max_gap = max_gap or min_gap
        self.gap = min_gap
        self.blocked_until = 0.0  # wall-clock time
        self._last = 0.0
        self._lock = asyncio.Lock()

    async def get(self, url, **kw):
        async with self._lock:
            wait = max(self._last + self.gap - time.monotonic(), self.blocked_until - time.time())
            if wait > 0:
                await asyncio.sleep(wait)
            try:
                r = await self.client.get(url, **kw)
            finally:
                self._last = time.monotonic()
            if r.status_code == 429:
                self.gap = min(self.gap * 2, self.max_gap)
                retry_after = r.headers.get("retry-after", "")
                delay = float(retry_after) if retry_after.isdigit() else self.gap
                self.blocked_until = time.time() + delay
                raise RateLimited(delay)
            self.gap = max(self.min_gap, self.gap * 0.9)
            return r


def _ts(iso):
    return int(datetime.fromisoformat(iso).timestamp())


def _html_to_text(fragment):
    fragment = re.sub(r"</p>|<br\s*/?>|</li>|</h\d>", "\n", fragment)
    fragment = re.sub(r"<li>", "• ", fragment)
    text = html.unescape(re.sub(r"<[^>]+>", "", fragment))
    text = re.sub(r"[ \t]+", " ", text)
    return re.sub(r"\n\s*\n+", "\n\n", text).strip()


def _parse_feed(xml_text):
    try:
        return ET.fromstring(xml_text)
    except ET.ParseError as e:
        raise SubredditError(f"unreadable feed: {e}") from e


def parse_posts_feed(xml_text):
    posts = []
    for e in _parse_feed(xml_text).iter(f"{ATOM}entry"):
        pid = e.findtext(f"{ATOM}id") or ""
        if not pid.startswith("t3_"):
            continue
        content = e.findtext(f"{ATOM}content") or ""
        body_m = re.search(r'<div class="md">(.*?)</div>\s*<!-- SC_ON -->', content, re.S)
        link_m = re.search(r'<span><a href="([^"]+)">\[link\]</a></span>', content)
        link = e.find(f"{ATOM}link")
        permalink = link.get("href") if link is not None else ""
        link_url = html.unescape(link_m.group(1)) if link_m else None
        if link_url and "/comments/" in link_url and link_url.rstrip("/") == permalink.rstrip("/"):
            link_url = None  # self post
        thumb = e.find(f"{MEDIA}thumbnail")
        cat = e.find(f"{ATOM}category")
        author = (e.findtext(f"{ATOM}author/{ATOM}name") or "").removeprefix("/u/")
        posts.append({
            "id": pid,
            "subreddit": cat.get("term") if cat is not None else "",
            "title": html.unescape(e.findtext(f"{ATOM}title") or ""),
            "author": author or None,
            "permalink": permalink,
            "link_url": link_url,
            "body": _html_to_text(body_m.group(1))[:BODY_MAX] if body_m else "",
            "thumbnail": thumb.get("url") if thumb is not None else None,
            "created_utc": _ts(e.findtext(f"{ATOM}published") or e.findtext(f"{ATOM}updated")),
        })
    return posts


def parse_comments_feed(xml_text):
    """Returns [(comment_id, post_id, created_utc)]."""
    out = []
    for e in _parse_feed(xml_text).iter(f"{ATOM}entry"):
        cid = e.findtext(f"{ATOM}id") or ""
        link = e.find(f"{ATOM}link")
        m = re.search(r"/comments/([a-z0-9]+)/", link.get("href", "") if link is not None else "")
        if not cid.startswith("t1_") or not m:
            continue
        out.append((cid, "t3_" + m.group(1), _ts(e.findtext(f"{ATOM}updated") or e.findtext(f"{ATOM}published"))))
    return out


def _check(r, sub=None):
    if r.status_code in (301, 302, 303, 307, 308):
        # Reddit redirects unknown subreddits to a search page.
        raise SubredditError("subreddit not found")
    if r.status_code == 404:
        raise SubredditError("subreddit not found")
    if r.status_code == 403:
        raise SubredditError("private, banned or blocked (403)")
    r.raise_for_status()


class RSSSource:
    name = "rss"
    poll_interval = 180       # seconds between main poll cycles
    stats_supported = False

    def __init__(self):
        # Anonymous RSS tolerates very little; observed ~1 request per 30s+.
        self.fetcher = Fetcher(min_gap=30, max_gap=240)

    async def new_posts(self, subs, limit=100):
        r = await self.fetcher.get(f"https://www.reddit.com/r/{'+'.join(subs)}/new/.rss", params={"limit": limit})
        _check(r)
        return parse_posts_feed(r.text)

    async def sub_backfill(self, sub, since_utc):
        r = await self.fetcher.get(f"https://www.reddit.com/r/{sub}/new/.rss", params={"limit": 100})
        _check(r, sub)
        return parse_posts_feed(r.text)

    async def recent_comments(self, subs):
        r = await self.fetcher.get(
            f"https://www.reddit.com/r/{'+'.join(subs)}/comments/.rss", params={"limit": 100}
        )
        _check(r)
        return parse_comments_feed(r.text)

    async def refresh_stats(self, ids):
        return []

    async def close(self):
        await self.fetcher.client.aclose()


class APISource:
    name = "api"
    poll_interval = 60
    stats_supported = True
    TOKEN_URL = "https://www.reddit.com/api/v1/access_token"

    def __init__(self, client_id, secret, username, password):
        self.creds = (client_id, secret, username, password)
        self.fetcher = Fetcher(min_gap=1.0, max_gap=60)
        self._token = None
        self._token_exp = 0

    async def _auth(self):
        if self._token and time.time() < self._token_exp - 60:
            return self._token
        cid, secret, user, pw = self.creds
        r = await self.fetcher.client.post(
            self.TOKEN_URL, auth=(cid, secret),
            data={"grant_type": "password", "username": user, "password": pw},
        )
        r.raise_for_status()
        data = r.json()
        if "access_token" not in data:
            raise RuntimeError(f"Reddit login failed: {data.get('error', data)}")
        self._token = data["access_token"]
        self._token_exp = time.time() + data.get("expires_in", 3600)
        return self._token

    async def _get(self, path, **params):
        token = await self._auth()
        params["raw_json"] = 1
        r = await self.fetcher.get(
            "https://oauth.reddit.com" + path, params=params, headers={"Authorization": f"bearer {token}"}
        )
        _check(r)
        return r.json()

    @staticmethod
    def _post(d):
        thumb = d.get("thumbnail")
        return {
            "id": d["name"],
            "subreddit": d["subreddit"],
            "title": d["title"],
            "author": d.get("author"),
            "permalink": "https://www.reddit.com" + d["permalink"],
            "link_url": None if d.get("is_self") else d.get("url"),
            "body": (d.get("selftext") or "")[:BODY_MAX],
            "thumbnail": thumb if thumb and thumb.startswith("http") else None,
            "flair": d.get("link_flair_text"),
            "created_utc": int(d["created_utc"]),
            "score": d.get("score"),
            "num_comments": d.get("num_comments"),
            "upvote_ratio": d.get("upvote_ratio"),
        }

    async def new_posts(self, subs, limit=100):
        data = await self._get(f"/r/{'+'.join(subs)}/new", limit=limit)
        return [self._post(c["data"]) for c in data["data"]["children"]]

    async def sub_backfill(self, sub, since_utc):
        """Page back through /new until we reach posts we already have (max ~1000)."""
        out, after = [], None
        for _ in range(10):
            data = await self._get(f"/r/{sub}/new", limit=100, **({"after": after} if after else {}))
            batch = [self._post(c["data"]) for c in data["data"]["children"]]
            out.extend(batch)
            after = data["data"].get("after")
            if not batch or not after or (since_utc and batch[-1]["created_utc"] <= since_utc):
                break
        return out

    async def recent_comments(self, subs):
        data = await self._get(f"/r/{'+'.join(subs)}/comments", limit=100)
        return [
            (c["data"]["name"], c["data"]["link_id"], int(c["data"]["created_utc"]))
            for c in data["data"]["children"]
        ]

    async def refresh_stats(self, ids):
        out = []
        for i in range(0, len(ids), 100):
            data = await self._get("/api/info", id=",".join(ids[i:i + 100]))
            out.extend(self._post(c["data"]) for c in data["data"]["children"])
        return out

    async def close(self):
        await self.fetcher.client.aclose()


def load_env():
    env = {}
    path = ROOT / ".env"
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                k, v = line.split("=", 1)
                env[k.strip()] = v.strip().strip('"').strip("'")
    env.update({k: v for k, v in os.environ.items() if k.startswith("REDDIT_")})
    return env


def make_source():
    env = load_env()
    keys = ("REDDIT_CLIENT_ID", "REDDIT_CLIENT_SECRET", "REDDIT_USERNAME", "REDDIT_PASSWORD")
    if all(env.get(k) for k in keys):
        log.info("Reddit API credentials found - using API source")
        return APISource(*(env[k] for k in keys))
    log.info("No Reddit API credentials - using RSS source")
    return RSSSource()
