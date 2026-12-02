# Reddit Radar

Local dashboard that collects every new post from the tracked subreddits so you can
find threads to comment on. Read-only: it never posts, votes or logs in to comment.

## Run

| What | How |
|---|---|
| Start automatically at every Windows login (recommended) | `powershell -ExecutionPolicy Bypass -File install_autostart.ps1` |
| Stop autostart and the running tool | `powershell -ExecutionPolicy Bypass -File uninstall_autostart.ps1` |
| Run by hand in a console window | double-click `start.bat` |
| Dashboard | http://localhost:8000 (the installer also puts a "Reddit Radar" shortcut on the Desktop) |

First-time setup on a new PC: `python -m pip install -r requirements.txt`.

## Using it

- **Inbox**: every post that hasn't been handled yet. On each post, **Queue** saves it for later, **Acted**
  means you commented, **Ignore** hides it. Every action can be undone (the toast button or `u`).
- **Keys**: `j`/`k` move through posts, `o` opens the post on Reddit, `q`/`a`/`i` triage it.
- **Filters**: subreddit chips, search box, time window, sort (newest, hot, most comments, latest
  comment activity), minimum comments. Your choices are remembered in the browser.
- **Alerts**: click "Alerts off" once to allow browser notifications for new posts. Alerts only
  appear while the dashboard is open in a tab (it can be in the background).
- **Settings**: add, pause or remove subreddits. A newly added one is backfilled right away.

## How data is collected

- **Right now: RSS, no login.** Reddit's anonymous RSS allows only about 1 request every 45–60
  seconds. The tool checks new posts across all subs about every 3–4 minutes, and checks recent comments
  to measure activity. Upvote counts aren't available in RSS, and the 💬 number counts only the comments
  the tool has seen itself.
- **After the laptop has been off**: at startup it re-reads each subreddit's last 100 posts. That's
  about 1.5 days back for r/IndianStockMarket and several days for the smaller subs. The first check
  takes about 10 minutes because of the rate limit.
- **Once your Reddit API app is approved**: fill in `.env` and restart the tool (run the uninstall
  script, then the install script). It switches to the API automatically: checks every 60 s, shows live
  upvotes and comment counts, enables the "Most upvotes" sort, and catches up on up to about 1000 posts
  per sub.

## Files

- `data/radar.db`: every post collected, plus your Queue/Acted/Ignored choices (SQLite)
- `logs/radar.log`: what the poller is doing, including any errors
- `radar/`: backend (`sources.py` Reddit access, `poller.py` loop, `db.py` storage, `server.py` API)
- `static/`: dashboard
