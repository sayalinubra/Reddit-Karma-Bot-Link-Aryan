"""FastAPI app: JSON API + server-sent events + static dashboard."""
import asyncio
import json
import logging
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import FileResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from .db import DB, ROOT, STATUSES
from .poller import Poller
from .sources import make_source

log = logging.getLogger("radar.server")
STATIC = ROOT / "static"

db = DB()
_listeners: set[asyncio.Queue] = set()


async def publish(event):
    for q in list(_listeners):
        if q.qsize() < 100:
            q.put_nowait(event)


@asynccontextmanager
async def lifespan(app):
    source = make_source()
    app.state.poller = Poller(db, source, publish)
    task = asyncio.create_task(app.state.poller.run())
    yield
    task.cancel()
    await source.close()


app = FastAPI(title="Reddit Radar", lifespan=lifespan)
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
async def index():
    return FileResponse(STATIC / "index.html")


@app.get("/api/posts")
async def posts(status: str = "inbox", subs: str = "", since_hours: float | None = None, q: str = "",
                min_score: int | None = None, min_comments: int | None = None, sort: str = "new",
                limit: int = 50, offset: int = 0):
    total, rows = db.query_posts(
        status=status, subs=[s for s in subs.split(",") if s], since_hours=since_hours,
        q=q.strip() or None, min_score=min_score, min_comments=min_comments, sort=sort,
        limit=min(limit, 200), offset=offset,
    )
    return {"total": total, "posts": rows}


@app.get("/api/counts")
async def counts():
    return db.counts()


class StatusBody(BaseModel):
    status: str


@app.post("/api/posts/{post_id}/status")
async def set_status(post_id: str, body: StatusBody):
    if body.status not in STATUSES:
        raise HTTPException(400, f"status must be one of {STATUSES}")
    if not db.set_status(post_id, body.status):
        raise HTTPException(404, "post not found")
    await publish({"type": "triaged", "id": post_id, "status": body.status})
    return {"ok": True}


@app.get("/api/status")
async def status(request: Request):
    return request.app.state.poller.status


@app.post("/api/poll-now")
async def poll_now(request: Request):
    request.app.state.poller.poll_now()
    return {"ok": True}


@app.get("/api/subreddits")
async def list_subs():
    return db.subreddits()


class SubBody(BaseModel):
    name: str


@app.post("/api/subreddits")
async def add_sub(body: SubBody, request: Request):
    name = re.sub(r"^(https?://(www\.)?reddit\.com)?/?(r/)?", "", body.name.strip()).strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_]{2,21}", name):
        raise HTTPException(400, "not a valid subreddit name")
    db.add_subreddit(name)
    request.app.state.poller.backfill(name)
    return {"ok": True, "name": name}


class SubPatch(BaseModel):
    enabled: bool


@app.patch("/api/subreddits/{name}")
async def patch_sub(name: str, body: SubPatch, request: Request):
    db.set_subreddit_enabled(name, body.enabled)
    if body.enabled:
        request.app.state.poller.backfill(name)
    return {"ok": True}


@app.delete("/api/subreddits/{name}")
async def delete_sub(name: str):
    db.remove_subreddit(name)
    return {"ok": True}


@app.get("/api/stream")
async def stream(request: Request):
    q: asyncio.Queue = asyncio.Queue()
    _listeners.add(q)

    async def gen():
        try:
            yield f"data: {json.dumps({'type': 'status', 'status': request.app.state.poller.status})}\n\n"
            while True:
                try:
                    event = await asyncio.wait_for(q.get(), timeout=20)
                    yield f"data: {json.dumps(event)}\n\n"
                except asyncio.TimeoutError:
                    yield ": keepalive\n\n"
        finally:
            _listeners.discard(q)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
