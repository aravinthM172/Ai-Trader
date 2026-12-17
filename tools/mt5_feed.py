"""
Hidden MT5 -> website feed: the desktop widget's data connection without any window.

One process per terminal.  READ-ONLY: it uses the widget's own reader (tools/mt5_widget.py LocalMT5), which only
attaches to a terminal that is already open and never logs in, starts MT5 or touches orders.  It saves
state/live/<name>.json for the MCP and sends the account and candles to the dashboard (DASHBOARD_URL /
DASHBOARD_PUSH_TOKEN, as the widget with --publish).

    pythonw tools\\mt5_feed.py --terminal "C:\\...\\terminal64.exe" --name ftmo
    python  tools\\mt5_feed.py --stop                      stop all running feeds

Start with start_mt5_feed.bat; install_mt5_feed.bat also starts it with Windows.  Status: logs/mt5_feed_<name>.log
"""
from __future__ import annotations

import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))

import live_feed
import mt5_widget as w

STATE = ROOT / "state"
STOP = STATE / "mt5_feed.stop"
LOG_LIMIT = 200_000
READ_S = 1.0


def log(name: str, text: str, folder: Path = ROOT / "logs") -> None:
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / f"mt5_feed_{name}.log"
    old = path.read_text(encoding="utf-8", errors="replace") if path.exists() else ""
    path.write_text((old + time.strftime("%Y-%m-%d %H:%M:%S ") + text + "\n")[-LOG_LIMIT:], encoding="utf-8")


def single_instance(name: str):
    """Hold a lock file so a second copy for the same terminal exits.  -> open handle, or None if already running."""
    import msvcrt
    STATE.mkdir(exist_ok=True)
    handle = open(STATE / f"mt5_feed_{name}.lock", "a+")
    try:
        handle.seek(0)
        msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
    except OSError:
        handle.close()
        return None
    return handle


def stop_asked(since: float, path: Path = STOP) -> bool:
    try:
        return path.stat().st_mtime > since
    except OSError:
        return False


def step(source, feed, cfg: dict, events: list) -> str:
    """One read -> hand the snapshot (and any candles) to the uploader.  -> short status text."""
    data = source.read(lambda server, login: w.profile(cfg, server, login)["day_clock"])
    if data.get("status") != "live":
        return "waiting for MT5"
    prof = w.profile(cfg, data.get("server", ""), data.get("login"))
    alerts, meters = w.evaluate(data, prof, events)
    feed.offer(live_feed.snapshot(data, prof["name"], alerts, meters))
    if data.get("bars"):
        feed.offer_bars(data["login"], data["bars"])
    return f"reading account {data['login']}"


def launch(root: Path = ROOT, run=subprocess.Popen) -> None:
    """The website's Start button (goldfeed:// link): run start_mt5_feed.bat without a window.  Takes nothing from the link."""
    run(["cmd.exe", "/c", str(root / "start_mt5_feed.bat")], cwd=str(root), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))


def main(argv: list[str]) -> int:
    if "--launch" in argv:
        launch()
        return 0
    if "--stop" in argv:
        STATE.mkdir(exist_ok=True)
        STOP.write_text(str(time.time()))
        print("asked all MT5 feeds to stop")
        return 0
    if "--terminal" not in argv or "--name" not in argv:
        print(__doc__)
        return 2
    terminal = argv[argv.index("--terminal") + 1]
    name = re.sub(r"[^\w-]", "_", argv[argv.index("--name") + 1])
    lock = single_instance(name)
    if lock is None:
        return 0
    started, last = time.time(), ""
    log(name, f"started for {terminal}")
    feed = live_feed.LiveFeed(name, publish=True)
    source = w.LocalMT5(path=terminal)
    source.want_bars = True
    news, cfg, cfg_at = w.News(), w.load_rules(), time.time()
    while not stop_asked(started):
        t0 = time.time()
        try:
            if t0 - cfg_at > 60:
                cfg, cfg_at = w.load_rules(), t0
            status = step(source, feed, cfg, news.events)
        except Exception as e:
            status = f"error: {type(e).__name__}: {e}"[:120]
        status += f" | {feed.note}" if feed.note and status.startswith("reading") else ""
        if status != last:
            log(name, status)
            last = status
        time.sleep(max(0.05, READ_S - (time.time() - t0)))
    log(name, "stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
