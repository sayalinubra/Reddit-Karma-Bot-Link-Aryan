"""Background loop: fetch new posts + comment activity, backfill gaps, push events to the UI."""
import asyncio
import logging
import time

from .sources import RateLimited, SubredditError

log = logging.getLogger("radar.poller")

CATCHUP_AFTER = 15 * 60     # if we've been offline longer than this, backfill every subreddit
STATS_EVERY = 5 * 60        # API mode: how often to refresh scores of recent posts
STATS_WINDOW_HOURS = 48


class Poller:
    def __init__(self, db, source, publish):
        self.db = db
        self.source = source
        self.publish = publish
        self._wake = asyncio.Event()
        self._backfill = set()
        self._last_stats = 0.0
        last_ok = float(db.get_meta("last_poll_ok", 0))
        if time.time() - last_ok > CATCHUP_AFTER:
            self._backfill = {s["name"] for s in db.subreddits(enabled_only=True)}
        self.status = {
            "source": source.name,
            "stats_supported": source.stats_supported,
            "poll_interval": source.poll_interval,
            "state": "starting",
            "last_poll_ok": last_ok or None,
            "last_error": None,
            "next_poll": None,
            "backfill_pending": sorted(self._backfill),
        }

    # ---- control ----------------------------------------------------------
    def poll_now(self):
        self._wake.set()

    def backfill(self, sub):
        self._backfill.add(sub)
        self._wake.set()

    def _subs(self):
        return [s["name"] for s in self.db.subreddits(enabled_only=True)
                if not (s["last_error"] or "").startswith("subreddit not found")]

    async def _set(self, **kw):
        self.status.update(kw)
        self.status["backfill_pending"] = sorted(self._backfill)
        await self.publish({"type": "status", "status": self.status})

    # ---- main loop --------------------------------------------------------
    async def run(self):
        while True:
            limited = False
            try:
                if self._backfill:
                    await self._set(state="catching up")
                    await self._do_backfill()
                await self._set(state="polling")
                await self._poll_new()
                await self._poll_comments()
                if self.source.stats_supported and time.time() - self._last_stats > STATS_EVERY:
                    await self._refresh_stats()
                now = time.time()
                self.db.set_meta("last_poll_ok", now)
                self.status.update(last_poll_ok=now, last_error=None)
            except RateLimited as e:
                log.warning("%s", e)
                limited = True
                self.status["last_error"] = f"Reddit rate limit - pausing {int(e.delay)}s"
            except Exception as e:  # keep the loop alive whatever happens
                log.exception("poll cycle failed")
                self.status["last_error"] = f"{type(e).__name__}: {e}"

            # After a rate limit, resume as soon as the pause ends rather than a full cycle later.
            blocked = self.source.fetcher.blocked_until - time.time()
            wait = max(blocked, 1) if limited else self.source.poll_interval
            await self._set(state="idle", next_poll=time.time() + wait)
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=wait)
            except asyncio.TimeoutError:
                pass
            self._wake.clear()

    async def _store(self, posts, backfill=False):
        new = self.db.insert_posts(posts, self.source.name)
        if new:
            new.sort(key=lambda p: p["created_utc"], reverse=True)
            log.info("%d new posts%s", len(new), " (backfill)" if backfill else "")
            await self.publish({
                "type": "new_posts",
                "count": len(new),
                "backfill": backfill,
                "posts": [{k: p.get(k) for k in ("id", "subreddit", "title", "created_utc")} for p in new[:5]],
            })
        return new

    async def _poll_new(self):
        subs = self._subs()
        if not subs:
            return
        had_posts = self.db.post_count() > 0
        posts = await self.source.new_posts(subs)
        new = await self._store(posts)
        # Every post in the window was unseen -> there may be a gap older than the window.
        if had_posts and posts and len(new) == len(posts):
            log.info("possible gap detected, scheduling backfill")
            self._backfill.update(subs)

    async def _poll_comments(self):
        subs = self._subs()
        if subs:
            added = self.db.record_comments(await self.source.recent_comments(subs))
            if added:
                await self.publish({"type": "activity", "count": added})

    async def _do_backfill(self):
        for sub in sorted(self._backfill):
            try:
                posts = await self.source.sub_backfill(sub, self.db.newest_created(sub))
                await self._store(posts, backfill=True)
                self.db.mark_subreddit(sub)
            except SubredditError as e:
                log.warning("r/%s: %s", sub, e)
                self.db.mark_subreddit(sub, str(e))
            self._backfill.discard(sub)
            await self._set()

    async def _refresh_stats(self):
        ids = self.db.recent_ids(STATS_WINDOW_HOURS)
        if ids:
            self.db.update_stats(await self.source.refresh_stats(ids))
            await self.publish({"type": "activity", "count": 0})
        self._last_stats = time.time()
