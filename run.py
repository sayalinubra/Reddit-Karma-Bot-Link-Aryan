"""Entry point: python run.py  ->  http://localhost:8000"""
import logging
import socket
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

import uvicorn

HOST, PORT = "127.0.0.1", 8000
LOG_DIR = Path(__file__).resolve().parent / "logs"


def already_running():
    with socket.socket() as s:
        return s.connect_ex((HOST, PORT)) == 0


def main():
    if already_running():
        print(f"Reddit Radar is already running at http://localhost:{PORT}")
        return
    LOG_DIR.mkdir(exist_ok=True)
    handlers = [RotatingFileHandler(LOG_DIR / "radar.log", maxBytes=2_000_000, backupCount=3, encoding="utf-8")]
    if sys.stdout:  # pythonw has no console
        handlers.append(logging.StreamHandler())
    logging.basicConfig(level=logging.INFO, handlers=handlers,
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    from radar.server import app
    uvicorn.run(app, host=HOST, port=PORT, log_config=None, access_log=False)


if __name__ == "__main__":
    main()
