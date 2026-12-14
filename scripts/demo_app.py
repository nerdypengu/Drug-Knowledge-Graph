r"""Launcher for the separated FastAPI backend (backend/app.py) and frontend UI (frontend/).

Usage:
    .\.venv\Scripts\python.exe scripts\demo_app.py
    .\.venv\Scripts\python.exe scripts\demo_app.py --port 8765 --no-browser
    .\.venv\Scripts\uvicorn.exe backend.app:app --host 127.0.0.1 --port 8765 --reload
"""

from __future__ import annotations

import argparse
import os
import sys
import threading
import webbrowser
from pathlib import Path

import uvicorn

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))


def main() -> None:
    parser = argparse.ArgumentParser(description="Run RelateDB FastAPI + Frontend demo app.")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--db-path", default=str(ROOT_DIR / "data" / "polypharmacy.rl"))
    parser.add_argument("--reload", action="store_true", help="Enable auto-reload for backend/frontend dev")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser tab")
    args = parser.parse_args()

    os.environ["RELATE_DB_PATH"] = str(Path(args.db_path))
    url = f"http://{args.host}:{args.port}"
    print(f"RelateDB FastAPI UI running at {url} (OpenAPI docs: {url}/docs)")
    if not args.no_browser:
        threading.Timer(1.2, lambda: webbrowser.open(url)).start()

    uvicorn.run(
        "backend.app:app",
        host=args.host,
        port=args.port,
        reload=args.reload,
        log_level="warning",
    )


if __name__ == "__main__":
    main()
