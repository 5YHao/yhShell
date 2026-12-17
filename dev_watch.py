"""Development supervisor for yhShell.

``run.bat`` starts this script instead of ``app.py`` directly. It keeps the
desktop app running, watches ``app.py`` / ``yhshell`` / ``web`` for edits, and
restarts the app once changes settle so UI and Python edits show up without a
manual restart. Plain polling keeps this dependency-free.
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent
ENTRY = Path(os.environ.get("YHSHELL_DEV_ENTRY") or (ROOT / "app.py"))
WATCH_DIRS = (ROOT / "yhshell", ROOT / "web")
WATCH_SUFFIXES = {
    ".py", ".html", ".css", ".js", ".json",
    ".svg", ".png", ".ico", ".woff", ".woff2", ".ttf",
}
SKIP_DIRS = {"__pycache__", "node_modules", "dist", "build", ".venv", ".git", ".tools"}
POLL_INTERVAL = 0.3
SETTLE_TIME = 0.25


def _watch_paths():
    """Yield the files whose changes should restart the app."""
    if ENTRY.is_file():
        yield ENTRY
    for base in WATCH_DIRS:
        if not base.is_dir():
            continue
        for dirpath, dirnames, filenames in os.walk(base):
            dirnames[:] = sorted(name for name in dirnames if name not in SKIP_DIRS)
            for name in filenames:
                if Path(name).suffix.lower() in WATCH_SUFFIXES:
                    yield Path(dirpath) / name


def _snapshot() -> dict[str, tuple[int, int]]:
    state: dict[str, tuple[int, int]] = {}
    for path in _watch_paths():
        try:
            info = path.stat()
        except OSError:
            continue
        state[str(path)] = (info.st_mtime_ns, info.st_size)
    return state


def _start() -> subprocess.Popen:
    env = os.environ.copy()
    env.setdefault("PYTHONUNBUFFERED", "1")
    return subprocess.Popen([sys.executable, str(ENTRY)], cwd=str(ROOT), env=env)


def _stop(process: subprocess.Popen | None) -> None:
    if process is None or process.poll() is not None:
        return
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait(timeout=5)


def main() -> int:
    print(
        "[yhShell] watching app.py, yhshell/ and web/ - "
        "save a file to restart (Ctrl+C to stop)",
        flush=True,
    )
    process: subprocess.Popen | None = _start()
    state = _snapshot()
    try:
        while True:
            time.sleep(POLL_INTERVAL)
            if process is not None and process.poll() is not None:
                code = process.returncode
                if code == 0:
                    print("[yhShell] app closed, stop watching", flush=True)
                    return 0
                print(
                    f"[yhShell] app exited with code {code}; "
                    "fix the error and save a file to retry",
                    flush=True,
                )
                process = None
            current = _snapshot()
            if current == state:
                continue
            # Editors often write several files (or truncate then write), so
            # wait until the tree is quiet before relaunching once.
            while True:
                time.sleep(SETTLE_TIME)
                settled = _snapshot()
                if settled == current:
                    break
                current = settled
            if process is None:
                print("[yhShell] change detected, starting...", flush=True)
            else:
                print("[yhShell] change detected, restarting...", flush=True)
                _stop(process)
            process = _start()
            state = _snapshot()
    except KeyboardInterrupt:
        print("\n[yhShell] stopped", flush=True)
    finally:
        _stop(process)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
