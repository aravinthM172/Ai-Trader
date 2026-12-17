"""
Cloud trading journal (runs on the Oracle Cloud VM).  Python stdlib only.

  GET  /  and /index.html  redirect to /journal             (HTTP Basic auth: DASHBOARD_USER / DASHBOARD_PASSWORD)
  GET  /journal            the journal page                  (Basic auth)
  GET  /api/journal        trades and charts                 (Basic auth)
  POST /api/journal        upload from the PC, tools/push_journal.py  (Authorization: Bearer DASHBOARD_PUSH_TOKEN)
  GET  /api/journal/notes  all notes                         (Basic auth)
  POST /api/journal/notes  save one trade's notes            (Basic auth, JSON, same site only)
  POST /api/live           live account from the PC (Bearer token; memory only; new closed trades go into the journal)
  POST /api/bars           price candles from the desktop widget (Bearer token; kept in memory only)
  GET  /api/bars           price candles for the charts      (Basic auth)
  GET  /api/live           live accounts                     (Basic auth)
  POST /mcp/<key>          read-only MCP over HTTPS for Claude / ChatGPT  (key in the link, or Authorization: Bearer <key>)
  POST /api/ask            ask a question: finds the best passages of your rules, trades, notes, payouts and live accounts, then answers
                           with Claude when an API key is set (env ANTHROPIC_API_KEY or file <data>/anthropic.key), else shows the passages
  GET/POST /api/knowledge  list / save a rules document (any prop firm) the assistant can search   (Basic auth, same site for POST)
  POST /api/ai/key         save (or clear) the ChatGPT / Claude API key the Ask tab uses; never sent back   (page only)
  GET  /api/fn/status      is FundedNext connected?                              (Basic auth)
  POST /api/fn/connect     start the FundedNext sign-in (read-only scope)        (page only) -> {url}
  GET  /oauth/fn/callback  FundedNext sends you back here after you approve      (single-use state)
  POST /api/fn/ask         question -> FundedNext's own tools and knowledge base, no AI model   (page only)
  POST /api/fn/disconnect  forget the FundedNext token                            (page only)
  GET  /api/mcp            the link and key to paste, built for the Connect tab   (Basic auth)
  GET  /healthz            liveness                          (no auth, no data)

The bot dashboard, bot commands and the airdrop page are no longer served: this server cannot control anything.

Binds 127.0.0.1:8080 by default; Caddy in front provides HTTPS (deploy/dashboard_setup_docker.sh).

    DASHBOARD_PUSH_TOKEN=... DASHBOARD_USER=... DASHBOARD_PASSWORD=... python -m dashboard.cloud_app
"""
from __future__ import annotations

import base64
import hmac
import json
import math
import os
import re
import threading
import time
import zlib
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import urlsplit

HERE = Path(__file__).resolve().parent
DATA = Path(os.getenv("DASHBOARD_DATA_DIR", HERE.parent / "data" / "dashboard"))
MAX_BODY = 8 * 1024 * 1024                        # upload as sent (gzip)
MAX_UNPACKED = 16 * 1024 * 1024                   # upload after unzipping (the container has 128 MB)
MAX_NOTE_BODY = 128 * 1024
MAX_NOTE_FIELD = 4000                             # characters
NOTE_FIELDS = ("setup", "plan", "why", "mistake", "lesson")
TEXT_KEYS = ("a", "y", "s", "o", "c")             # account, symbol, side, opened, closed
NUMBER_KEYS = ("e", "x", "g", "k", "w", "net")    # entry, exit, gross, commission, swap, net
OPTIONAL_KEYS = ("l", "sl", "tp", "i")            # lots, stop, target, chart file name
IMAGE_NAME = re.compile(r"[\w.-]{1,80}")
IMAGE_URI = re.compile(r"data:image/jpeg;base64,[A-Za-z0-9+/]+={0,2}")
_LOCK = threading.Lock()                          # guards journal.json and journal_notes.json writes
_LIVE: dict = {}                                  # login -> newest live snapshot (memory only)
MAX_LIVE_BODY, MAX_LIVE_UNPACKED, MAX_ACCOUNTS = 512 * 1024, 2 * 1024 * 1024, 6
_BARS: dict = {}                                  # login -> newest price candles (memory only)
MAX_BARS_BODY, MAX_BARS_UNPACKED = 1024 * 1024, 4 * 1024 * 1024
MAX_BAR_SYMBOLS, MAX_BARS = 8, 400
TIMEFRAMES = {"M1", "M5", "M15", "H1", "H4", "D1"}
MAX_MONEY = 100_000                               # bytes of payout data inside an upload
IST = timezone(timedelta(hours=5, minutes=30))    # journal times
MAX_TRADES, MAX_SEEN = 20_000, 500
_STOPS: dict = {}                                 # open position ticket -> (stop, target) last seen
_RECORDED: dict = {}                              # journal path -> (mtime, tickets in it)


def _cfg():
    return (os.getenv("DASHBOARD_PUSH_TOKEN", ""), os.getenv("DASHBOARD_USER", ""), os.getenv("DASHBOARD_PASSWORD", ""))


def bearer_ok(header: str | None, token: str) -> bool:
    if not token or not header or not header.startswith("Bearer "):
        return False
    return hmac.compare_digest(header[7:].strip().encode(), token.encode())


def basic_ok(header: str | None, user: str, password: str) -> bool:
    if not (user and password) or not header or not header.startswith("Basic "):
        return False
    try:
        u, _, p = base64.b64decode(header[6:]).decode().partition(":")
    except Exception:
        return False
    return hmac.compare_digest(u.encode(), user.encode()) & hmac.compare_digest(p.encode(), password.encode())


def same_site(headers) -> bool:
    """True unless a browser says the request comes from another website.  The JSON content type forces other
    sites into a CORS preflight (which this server never approves); Origin / Sec-Fetch-Site are checked as well."""
    if (headers.get("Content-Type") or "").split(";")[0].strip().lower() != "application/json":
        return False
    if headers.get("Sec-Fetch-Site") not in (None, "same-origin", "none"):
        return False
    origin = headers.get("Origin")
    return origin is None or urlsplit(origin).netloc.lower() == (headers.get("Host") or "").lower()


def _write_json(path: Path, obj) -> None:
    """Atomic write: the old file stays whole until the new one is completely on disk."""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(obj, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp, path)


def _read_json(path: Path, default):
    """The file's content, `default` if there is no file yet.  A file that cannot be read raises."""
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return default
    obj = json.loads(text)
    if not isinstance(obj, dict):
        raise ValueError(f"{path.name} is not a JSON object")
    return obj


def _is_number(v) -> bool:
    return isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v)


def clean_journal(body) -> tuple[dict, str]:
    """Validate an upload -> (journal, error).  Only known trade fields are kept (never account ids)."""
    if not isinstance(body, dict):
        return {}, "upload must be an object"
    trades, images, about = body.get("trades"), body.get("images", {}), body.get("about", {})
    if not isinstance(trades, list) or not trades:
        return {}, "trades must be a non-empty list"
    if not isinstance(images, dict) or not isinstance(about, dict):
        return {}, "images and about must be objects"
    for name, uri in images.items():
        if not IMAGE_NAME.fullmatch(name) or not isinstance(uri, str) or not IMAGE_URI.fullmatch(uri):
            return {}, "images must be named JPEG data URIs"
    out, seen = [], set()
    for t in trades:
        if not isinstance(t, dict) or type(t.get("id")) is not int or t["id"] in seen:
            return {}, "every trade needs its own whole-number ticket"
        seen.add(t["id"])
        if not all(isinstance(t.get(k), str) and len(t[k]) <= 60 for k in TEXT_KEYS):
            return {}, f"trade {t['id']}: bad text field"
        if not all(_is_number(t.get(k)) for k in NUMBER_KEYS):
            return {}, f"trade {t['id']}: bad number field"
        if not all(t.get(k) is None or _is_number(t[k]) or (isinstance(t[k], str) and len(t[k]) <= 80)
                   for k in OPTIONAL_KEYS + ("n",)):
            return {}, f"trade {t['id']}: bad optional field"
        if t.get("i") and t["i"] not in images:
            return {}, f"trade {t['id']}: its chart is missing from the upload"
        out.append({k: t.get(k) for k in ("id", "n") + TEXT_KEYS + NUMBER_KEYS + OPTIONAL_KEYS})
    points = about.get("points", [])
    if not isinstance(points, list) or len(points) > 30 or not all(isinstance(p, str) and len(p) <= 500 for p in points):
        return {}, "about.points must be a short list of text lines"
    money = body.get("money", {})
    if not isinstance(money, dict) or len(json.dumps(money)) > MAX_MONEY:
        return {}, "money must be a small object"
    return {"trades": out, "images": images, "money": money,
            "about": {"checked": str(about.get("checked", ""))[:100], "points": points}}, ""


def store_journal(journal: dict, *, data_dir: Path = DATA) -> None:
    """Replace the trades and charts.  Trades the server recorded itself and the upload does not have are kept.
    Notes live in their own file and are never touched here."""
    journal = {**journal, "uploaded_utc": datetime.now(timezone.utc).isoformat()}
    with _LOCK:
        try:
            old = _read_json(data_dir / "journal.json", {}).get("trades", [])
        except Exception:
            old = []                                  # a broken trades file is what an upload repairs
        have = {t["id"] for t in journal["trades"]}
        kept = [t for t in old if t.get("auto") and t["id"] not in have]
        if kept:
            top = max((t["n"] for t in journal["trades"] if _is_number(t.get("n"))), default=0)
            journal["trades"] = journal["trades"] + [{**t, "n": top + i} for i, t in enumerate(kept, 1)]
        _write_json(data_dir / "journal.json", journal)


def _closed_row(h) -> bool:
    return (isinstance(h, dict) and type(h.get("ticket")) is int and h.get("type") in ("BUY", "SELL")
            and isinstance(h.get("symbol"), str) and 0 < len(h["symbol"]) <= 24
            and all(_is_number(h.get(k)) for k in ("volume", "time_open", "time_close", "price_open", "price_close", "profit", "commission", "swap", "net"))
            and 0 < h["time_open"] <= h["time_close"] < 4e9)


def _when(epoch: float) -> str:
    return datetime.fromtimestamp(epoch, IST).strftime("%Y-%m-%d %H:%M:%S")


def record_trades(snapshot: dict, *, data_dir: Path = DATA) -> int:
    """Add the closed trades of a live snapshot that the journal does not have yet -> how many were added.
    Existing trades are never changed.  Demo and trial accounts are left out.  An unreadable file is left alone."""
    with _LOCK:
        for p in snapshot.get("positions", []):
            if type(p.get("ticket")) is int:
                _STOPS[p["ticket"]] = tuple(p[k] if _is_number(p.get(k)) and p[k] else None for k in ("sl", "tp"))
        while len(_STOPS) > MAX_SEEN:
            del _STOPS[next(iter(_STOPS))]
    if re.search(r"demo|trial", f"{snapshot.get('server', '')} {snapshot.get('firm', '')}", re.I):
        return 0
    history = [h for h in snapshot.get("history", []) if _closed_row(h)]
    path = data_dir / "journal.json"
    try:
        stamp = path.stat().st_mtime_ns
    except OSError:
        return 0                                      # nothing uploaded yet
    known = _RECORDED.get(str(path))
    if known and known[0] == stamp and all(h["ticket"] in known[1] for h in history):
        return 0                                      # the usual case, every 3 seconds: nothing to do
    with _LOCK:
        try:
            j = _read_json(path, None)
            trades = j["trades"]
            ids = {t["id"] for t in trades}
        except Exception:
            return 0
        by_id = {t["id"]: t for t in trades}
        both = [(by_id[h["ticket"]], h) for h in history if h["ticket"] in by_id]
        offset, since = 0.0, 0.0
        if both:                                      # an account already in the journal
            names = [t["a"] for t, _ in both]
            account = max(set(names), key=names.count)
            since = min(h["time_close"] for _, h in both)
            gaps = []
            for t, h in sorted(both, key=lambda x: x[1]["time_close"])[-21:]:
                try:                                  # the PC's broker-clock correction can be missing (weekend start)
                    gaps.append(datetime.strptime(t["o"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=IST).timestamp() - h["time_open"])
                except ValueError:
                    pass
            if gaps:
                offset = round(sorted(gaps)[len(gaps) // 2] / 1800) * 1800
        else:                                         # a new account: named by firm, size and the last 4 digits
            firm = (str(snapshot.get("firm", "")).split() or ["Account"])[0][:20]
            size = snapshot.get("initial")
            account = f"{firm} {size / 1000:g}K" if _is_number(size) and size > 0 else firm
            account += f" ·{str(snapshot.get('login', ''))[-4:]}"
        new = sorted((h for h in history if h["ticket"] not in ids and h["time_close"] >= since), key=lambda h: h["time_close"])
        new = new[:max(0, MAX_TRADES - len(trades))]
        top = max((t["n"] for t in trades if _is_number(t.get("n"))), default=0)
        for i, h in enumerate(new, 1):
            sl, tp = _STOPS.get(h["ticket"], (None, None))
            trades.append({"id": h["ticket"], "n": top + i, "a": account[:60], "y": h["symbol"], "s": "Buy" if h["type"] == "BUY" else "Sell",
                           "o": _when(h["time_open"] + offset), "c": _when(h["time_close"] + offset), "e": h["price_open"], "x": h["price_close"],
                           "g": h["profit"], "k": h["commission"], "w": h["swap"], "net": h["net"], "l": h["volume"], "sl": sl, "tp": tp,
                           "i": None, "auto": True})
        if new:
            try:
                _write_json(path, j)
            except OSError:
                return 0
        _RECORDED[str(path)] = (path.stat().st_mtime_ns, ids | {h["ticket"] for h in history})
    return len(new)


def journal(*, data_dir: Path = DATA) -> dict:
    return _read_json(data_dir / "journal.json",
                      {"trades": [], "images": {}, "about": {},
                       "error": "No trades uploaded yet. Run tools/push_journal.py on the PC."})


def notes(*, data_dir: Path = DATA) -> dict:
    return _read_json(data_dir / "journal_notes.json", {})


def save_note(body, *, data_dir: Path = DATA) -> tuple[int, dict]:
    """Merge the given fields into one trade's notes -> (HTTP status, reply)."""
    if not isinstance(body, dict) or set(body) != {"ticket", "fields"}:
        return 400, {"error": "send ticket and fields"}
    ticket, fields = body["ticket"], body["fields"]
    if type(ticket) is not int:
        return 400, {"error": "ticket must be a whole number"}
    if not isinstance(fields, dict) or not fields or not set(fields) <= set(NOTE_FIELDS):
        return 400, {"error": "allowed fields: " + ", ".join(NOTE_FIELDS)}
    if not all(isinstance(v, str) and len(v) <= MAX_NOTE_FIELD for v in fields.values()):
        return 400, {"error": f"each note must be text of at most {MAX_NOTE_FIELD} characters"}
    try:
        "".join(fields.values()).encode("utf-8")
    except UnicodeEncodeError:
        return 400, {"error": "notes contain a broken character"}
    with _LOCK:
        try:
            trades = journal(data_dir=data_dir)["trades"]
            known = any(t["id"] == ticket for t in trades)
        except Exception:
            return 500, {"error": "the trades file on the server cannot be read"}
        if not known:
            return 404, {"error": "no trade with that ticket"}
        try:
            all_notes = notes(data_dir=data_dir)
            note = {**all_notes.get(str(ticket), {}), **fields}
        except Exception:
            return 500, {"error": "the notes file on the server cannot be read; nothing was changed"}
        all_notes[str(ticket)] = note
        try:
            _write_json(data_dir / "journal_notes.json", all_notes)
        except OSError:
            return 500, {"error": "the server could not write the notes file"}
    return 200, {"ok": True, "ticket": ticket, "note": note}


def store_live(body) -> str:
    """Keep the newest snapshot of one account -> error text, or "" when stored."""
    if not isinstance(body, dict):
        return "snapshot must be an object"
    login = str(body.get("login", ""))
    if not re.fullmatch(r"[\w-]{1,20}", login):
        return "bad login"
    if not all(_is_number(body.get(k)) for k in ("equity", "balance")):
        return "equity and balance must be numbers"
    for key, cap in (("positions", 200), ("history", 300), ("alerts", 60), ("meters", 6)):
        v = body.get(key, [])
        if not isinstance(v, list) or len(v) > cap:
            return f"bad {key}"
        if key != "alerts" and not all(isinstance(x, dict) for x in v):
            return f"bad {key}"
    if not isinstance(body.get("specs", {}), dict):
        return "bad specs"
    with _LOCK:
        if login not in _LIVE and len(_LIVE) >= MAX_ACCOUNTS:
            del _LIVE[min(_LIVE, key=lambda k: _LIVE[k]["received"])]
        _LIVE[login] = {**body, "received": time.time()}
    return ""


def live() -> dict:
    with _LOCK:
        return {"accounts": [{**a, "age_s": round(time.time() - a["received"], 1)}
                             for _, a in sorted(_LIVE.items(), key=lambda kv: str(kv[1].get("firm", "")))]}


def store_bars(body) -> str:
    """Keep the newest candles of one account -> error text, or "" when stored."""
    if not isinstance(body, dict) or not re.fullmatch(r"[\w-]{1,20}", str(body.get("login", ""))):
        return "bad login"
    symbols = body.get("symbols")
    if not isinstance(symbols, dict) or len(symbols) > MAX_BAR_SYMBOLS:
        return "bad symbols"
    for name, frames in symbols.items():
        if not re.fullmatch(r"[A-Za-z0-9._#+-]{1,24}", name) or not isinstance(frames, dict) or not set(frames) <= TIMEFRAMES:
            return "bad symbols"
        for rows in frames.values():
            if not isinstance(rows, list) or len(rows) > MAX_BARS or not all(
                    isinstance(r, list) and len(r) == 5 and all(type(v) in (int, float) and math.isfinite(v) for v in r)
                    for r in rows):
                return "bad bars"
    login = str(body["login"])
    with _LOCK:
        if login not in _BARS and len(_BARS) >= MAX_ACCOUNTS:
            del _BARS[min(_BARS, key=lambda k: _BARS[k]["received"])]
        _BARS[login] = {"symbols": symbols, "received": time.time()}
    return ""


def bars() -> dict:
    with _LOCK:
        return {"accounts": dict(_BARS)}


# ---------- read-only MCP over HTTPS (Streamable HTTP, stateless) ----------
MCP_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
MCP_TOOLS = {
    "live_accounts": ("Each MT5 account syncing now: equity, balance, open trades, rule meters, alerts.", {}),
    "live_closed_trades": ("Last n closed trades per live account, newest first (max 100).", {"n": "integer"}),
    "journal_summary": ("Totals and per-account results of the uploaded trade journal.", {}),
    "journal_trades": ("Last n journal trades, newest first (max 100).", {"n": "integer"}),
    "payouts": ("Payout terms and history saved with the journal (see its checked date).", {}),
}


def mcp_key(token: str | None = None) -> str:
    """The key for the MCP link: derived from the push token, so there is nothing more to store.  Empty if no token is set."""
    token = _cfg()[0] if token is None else token
    return hmac.new(token.encode(), b"trader-dashboard-mcp-v1", "sha256").hexdigest()[:40] if token else ""


def mcp_key_ok(given: str) -> bool:
    key = mcp_key()
    return bool(key) and hmac.compare_digest(given.encode(), key.encode())


def _n(args, default=20):
    try:
        return max(1, min(100, int((args or {}).get("n", default))))
    except (TypeError, ValueError):
        return default


def mcp_tool(name: str, args: dict, *, data_dir: Path = DATA):
    if name == "live_accounts":
        acc = [{k: v for k, v in a.items() if k not in ("history", "specs")} for a in live()["accounts"]]
        return {"accounts": acc} if acc else {"error": "no live data: open MT5 on the PC (the feed starts by itself)"}
    if name == "live_closed_trades":
        return {"accounts": [{"login": a.get("login"), "closed": (a.get("history") or [])[-_n(args):][::-1]} for a in live()["accounts"]]}
    j = journal(data_dir=data_dir)
    trades = [t for t in j.get("trades", []) if isinstance(t, dict)]
    if name == "journal_trades":
        return {"trades": trades[-_n(args):][::-1], "total": len(trades)}
    if name == "journal_summary":
        by: dict = {}
        for t in trades:
            r = by.setdefault(str(t.get("a", "")), {"trades": 0, "wins": 0, "net": 0.0})
            r["trades"] += 1
            r["wins"] += 1 if (t.get("net") or 0) > 0 else 0
            r["net"] = round(r["net"] + (t.get("net") or 0), 2)
        return {"trades": len(trades), "accounts": by}
    if name == "payouts":
        return j.get("money") or {"error": "no payouts uploaded"}
    raise KeyError(name)


def mcp_reply(msg, *, data_dir: Path = DATA):
    """One JSON-RPC message -> reply dict, or None for a notification."""
    if not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0":
        return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
    mid, method, params = msg.get("id"), msg.get("method"), msg.get("params") or {}
    if mid is None:
        return None
    ok = lambda r: {"jsonrpc": "2.0", "id": mid, "result": r}
    bad = lambda c, m: {"jsonrpc": "2.0", "id": mid, "error": {"code": c, "message": m}}
    if method == "initialize":
        want = params.get("protocolVersion")
        return ok({"protocolVersion": want if want in MCP_VERSIONS else MCP_VERSIONS[0], "capabilities": {"tools": {}},
                   "serverInfo": {"name": "trading-dashboard", "version": "1"},
                   "instructions": "Read-only view of the owner's manual trading. Nothing here can trade or change anything."})
    if method == "ping":
        return ok({})
    if method == "tools/list":
        return ok({"tools": [{"name": n, "description": d, "annotations": {"readOnlyHint": True},
                              "inputSchema": {"type": "object", "properties": {k: {"type": t} for k, t in props.items()}}}
                             for n, (d, props) in MCP_TOOLS.items()]})
    if method == "tools/call":
        name = params.get("name")
        if name not in MCP_TOOLS:
            return bad(-32602, "unknown tool")
        try:
            out = mcp_tool(name, params.get("arguments") or {}, data_dir=data_dir)
        except Exception:
            return ok({"content": [{"type": "text", "text": "the server could not read this"}], "isError": True})
        return ok({"content": [{"type": "text", "text": json.dumps(out, default=str)}]})
    return bad(-32601, "method not found")


# ---------- ask the website (retrieval, then Claude if a key is set) ----------
ASK_MODEL, ASK_DAILY_MAX, ASK_CHUNK, ASK_TOP = "claude-haiku-5-5", 60, 700, 6
MAX_DOC, MAX_DOCS = 60_000, 60
_ASKED: dict = {}                                 # day -> questions answered by Claude
_WORD = re.compile(r"[a-z0-9$%.]+")


def _words(text: str) -> list[str]:
    return [w.strip(".") for w in _WORD.findall(text.lower()) if w.strip(".")]


def _chunks(title: str, text: str) -> list[tuple[str, str]]:
    out, cur = [], ""
    for line in str(text).splitlines():
        if cur and len(cur) + len(line) > ASK_CHUNK:
            out.append((title, cur.strip()))
            cur = ""
        cur += line + "\n"
    if cur.strip():
        out.append((title, cur.strip()))
    return out


def knowledge_list(*, data_dir: Path = DATA) -> list[dict]:
    d = data_dir / "knowledge"
    docs = []
    for f in sorted(d.glob("*.txt")) if d.is_dir() else []:
        try:
            t = json.loads(f.read_text(encoding="utf-8"))
            docs.append({"id": f.stem, "title": str(t.get("title", f.stem)), "text": str(t.get("text", ""))})
        except Exception:
            pass
    return docs


def knowledge_save(body, *, data_dir: Path = DATA) -> tuple[int, dict]:
    if not isinstance(body, dict) or not isinstance(body.get("title"), str) or not isinstance(body.get("text", ""), str):
        return 400, {"error": "title and text are needed"}
    title = body["title"].strip()[:80]
    ident = re.sub(r"[^a-z0-9]+", "-", title.lower()).strip("-")[:60]
    if not ident:
        return 400, {"error": "give it a title"}
    path = data_dir / "knowledge" / f"{ident}.txt"
    text = body.get("text", "")
    if len(text) > MAX_DOC:
        return 413, {"error": "document too long"}
    with _LOCK:
        if not text.strip():
            path.unlink(missing_ok=True)
            return 200, {"ok": True, "removed": ident}
        if not path.exists() and len(knowledge_list(data_dir=data_dir)) >= MAX_DOCS:
            return 413, {"error": "too many documents"}
        _write_json(path, {"title": title, "text": text})
    return 200, {"ok": True, "id": ident}


def corpus(*, data_dir: Path = DATA) -> list[tuple[str, str]]:
    """Every passage the assistant may use -> (source title, text)."""
    out = []
    for a in live()["accounts"]:
        out.append((f"Live account {a.get('login')}", f"{a.get('firm','')} {a.get('login')} balance {a.get('balance')} equity {a.get('equity')} start {a.get('initial')} "
                    f"closed today {a.get('closed_today')} trades today {a.get('trades_today')} trading days {a.get('trading_days')}. Open: "
                    + "; ".join(f"{p.get('type')} {p.get('symbol')} {p.get('volume')} P/L {p.get('profit')}" for p in a.get("positions", [])[:20])
                    + ". Rule meters: " + "; ".join(str(m.get("text", m)) for m in a.get("meters", []))))
    j = journal(data_dir=data_dir)
    trades = [t for t in j.get("trades", []) if isinstance(t, dict)]
    by: dict = {}
    for t in trades:
        r = by.setdefault(str(t.get("a", "")), [0, 0, 0.0])
        r[0] += 1
        r[1] += 1 if (t.get("net") or 0) > 0 else 0
        r[2] = round(r[2] + (t.get("net") or 0), 2)
    if by:
        out.append(("Journal summary", "; ".join(f"account {k}: {v[0]} trades, {v[1]} wins, net {v[2]}" for k, v in by.items())))
    for i in range(0, min(len(trades), 200), 10):
        grp = trades[::-1][i:i + 10]
        out.append(("Recent trades", "\n".join(f"{t.get('a')} {t.get('y')} {t.get('s')} opened {t.get('o')} closed {t.get('c')} lots {t.get('l')} net {t.get('net')}" for t in grp)))
    if j.get("money"):
        out += _chunks("Payouts", json.dumps(j["money"]))
    for tid, n in (notes(data_dir=data_dir) or {}).items():
        if isinstance(n, dict) and any(n.values()):
            out.append((f"Note on trade {tid}", " ".join(f"{k}: {v}" for k, v in n.items() if v)))
    for d in knowledge_list(data_dir=data_dir):
        out += _chunks(d["title"], d["text"])
    return out


def retrieve(question: str, docs: list[tuple[str, str]], k: int = ASK_TOP) -> list[tuple[str, str]]:
    """BM25 ranking of passages."""
    q = set(_words(question))
    if not q or not docs:
        return []
    toks = [_words(t + " " + x) for t, x in docs]
    n, avg = len(docs), (sum(map(len, toks)) / len(docs)) or 1
    df = {w: sum(1 for d in toks if w in d) for w in q}
    scored = []
    for (title, text), d in zip(docs, toks):
        sc = 0.0
        for w in q:
            f = d.count(w)
            if f:
                sc += math.log(1 + (n - df[w] + .5) / (df[w] + .5)) * f * 2.2 / (f + 1.2 * (.25 + .75 * len(d) / avg))
        if sc > 0:
            scored.append((sc, title, text))
    scored.sort(key=lambda r: -r[0])
    return [(t, x) for _, t, x in scored[:k]]


def _key(env: str, file: str, data_dir: Path) -> str:
    k = os.getenv(env, "").strip()
    if not k:
        try:
            k = (data_dir / file).read_text().strip()
        except OSError:
            k = ""
    return k


def ask_provider(*, data_dir: Path = DATA) -> tuple[str, str]:
    """-> (provider, key): "openai" if a ChatGPT API key is set (env OPENAI_API_KEY or <data>/openai.key), else "anthropic", else ("", "")."""
    k = _key("OPENAI_API_KEY", "openai.key", data_dir)
    if k:
        return "openai", k
    k = _key("ANTHROPIC_API_KEY", "anthropic.key", data_dir)
    return ("anthropic", k) if k else ("", "")


KEY_FILES = {"openai": "openai.key", "anthropic": "anthropic.key"}


def save_ai_key(body, *, data_dir: Path = DATA) -> tuple[int, dict]:
    if not isinstance(body, dict) or body.get("provider") not in KEY_FILES:
        return 400, {"error": "provider must be openai or anthropic"}
    key = str(body.get("key", "")).strip()
    path = data_dir / KEY_FILES[body["provider"]]
    with _LOCK:
        if not key:
            path.unlink(missing_ok=True)
            return 200, {"ok": True, "removed": body["provider"]}
        if not re.fullmatch(r"[A-Za-z0-9_\-]{20,250}", key):
            return 400, {"error": "that does not look like an API key"}
        data_dir.mkdir(parents=True, exist_ok=True)
        path.write_text(key)
        try:
            os.chmod(path, 0o600)
        except OSError:
            pass
    return 200, {"ok": True, "provider": body["provider"]}


def ask_key(*, data_dir: Path = DATA) -> str:
    return ask_provider(data_dir=data_dir)[1]


ASK_SYSTEM = ("You are the assistant inside a manual trader's dashboard. Answer ONLY from the numbered CONTEXT. If the answer is not there, say so "
              "and say what to add. Be brief, use the account currency, cite passages like [2]. Rules can be out of date: mention a checked date "
              "when the context has one. You cannot trade or change anything; do not tell the user to open or close a specific trade.")


def call_openai(question: str, passages: list[tuple[str, str]], key: str, model: str = "") -> str:
    import urllib.request
    context = "\n\n".join(f"[{i + 1}] {t}\n{x}" for i, (t, x) in enumerate(passages))
    body = {"model": model or os.getenv("OPENAI_MODEL", "gpt-4o-mini"), "max_tokens": 700,
            "messages": [{"role": "system", "content": ASK_SYSTEM}, {"role": "user", "content": f"CONTEXT\n{context}\n\nQUESTION\n{question}"}]}
    req = urllib.request.Request("https://api.openai.com/v1/chat/completions", json.dumps(body).encode(),
                                 {"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return (json.load(r)["choices"][0]["message"]["content"] or "").strip()


def call_claude(question: str, passages: list[tuple[str, str]], key: str) -> str:
    import urllib.request
    context = "\n\n".join(f"[{i + 1}] {t}\n{x}" for i, (t, x) in enumerate(passages))
    body = {"model": ASK_MODEL, "max_tokens": 700,
            "system": ASK_SYSTEM,
            "messages": [{"role": "user", "content": f"CONTEXT\n{context}\n\nQUESTION\n{question}"}]}
    req = urllib.request.Request("https://api.anthropic.com/v1/messages", json.dumps(body).encode(),
                                 {"x-api-key": key, "anthropic-version": "2023-06-01", "content-type": "application/json"})
    with urllib.request.urlopen(req, timeout=40) as r:
        return "".join(b.get("text", "") for b in json.load(r).get("content", []))


def ask(question, *, data_dir: Path = DATA, llm=None, fn=None, use_ai: bool = True) -> tuple[int, dict]:
    if not isinstance(question, str) or not question.strip():
        return 400, {"error": "ask a question"}
    question = question.strip()[:1000]
    passages = retrieve(question, corpus(data_dir=data_dir))
    provider, key = ask_provider(data_dir=data_dir)
    if not use_ai:
        key = ""                                                                 # search only: free, no model call
    if llm is None:
        llm = call_openai if provider == "openai" else call_claude
    if key and fn is None and fn_status(data_dir=data_dir)["connected"]:        # a written answer may use FundedNext's own numbers too
        fn = lambda q: fn_ask(q, data_dir=data_dir)
    if key and fn:
        try:
            code, got = fn(question)
            for b in (got.get("blocks") or []) if code == 200 else []:
                passages.insert(0, (f"FundedNext: {b['title']}", "\n".join(b["lines"])[:2500]))
        except Exception:
            pass
    sources = list(dict.fromkeys(t for t, _ in passages))
    day = time.strftime("%Y-%m-%d", time.gmtime())
    if key and passages and _ASKED.get(day, 0) < ASK_DAILY_MAX:
        try:
            ans = llm(question, passages, key)
            _ASKED.clear()
            _ASKED[day] = _ASKED.get(day, 0) + 1
            return 200, {"mode": "ai", "answer": ans, "sources": sources}
        except Exception:
            pass                                              # fall back to the passages
    note = "" if (key or not use_ai) else "No AI key set: showing the best matching passages. "
    if key and _ASKED.get(day, 0) >= ASK_DAILY_MAX:
        note = "Daily AI limit reached: showing passages. "
    text = "\n\n".join(f"{t}:\n{x}" for t, x in passages[:3]) or "Nothing in your data matches that. Add the rules or notes under Ask > Add knowledge."
    return 200, {"mode": "search", "answer": note + text, "sources": sources}


# ---------- FundedNext MCP from the website itself (OAuth sign-in, read-only tools, no AI model) ----------
FN_BASE = "https://mcp.fundednext.com"
FN_SCOPE = "mcp:read"
FN_TOOLS = {"search_knowledge", "get_accounts", "get_account_overview", "get_account_payout_terms", "get_payout_history_v2",
            "get_trading_overview", "get_payout_withdrawal_history"}          # read tools only; nothing that requests, pays or changes
_FN_STATE: dict = {}                                                         # oauth state -> (verifier, redirect_uri, time)
_FN_SESSION: dict = {}


def fn_http(url: str, body: bytes | None = None, headers: dict | None = None, method: str | None = None) -> tuple[int, dict, str]:
    import urllib.error
    import urllib.request
    req = urllib.request.Request(url, body, headers or {}, method=method)
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read().decode("utf-8", "replace")
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read().decode("utf-8", "replace")


def _fn_file(data_dir: Path = DATA) -> Path:
    return data_dir / "fn_oauth.json"


def _fn_load(data_dir: Path = DATA) -> dict:
    d = _read_json(_fn_file(data_dir), {})
    return d if isinstance(d, dict) else {}


def _fn_save(d: dict, data_dir: Path = DATA) -> None:
    with _LOCK:
        _write_json(_fn_file(data_dir), d)
        try:
            os.chmod(_fn_file(data_dir), 0o600)
        except OSError:
            pass


def fn_redirect(headers) -> str:
    host = headers.get("Host") or ""
    local = host.startswith(("127.0.0.1", "localhost"))
    proto = "http" if local else (headers.get("X-Forwarded-Proto") or "https")
    return f"{proto}://{host}/oauth/fn/callback"


def fn_status(*, data_dir: Path = DATA) -> dict:
    d = _fn_load(data_dir)
    return {"connected": bool(d.get("access_token")), "scope": FN_SCOPE}


def fn_connect(headers, *, data_dir: Path = DATA) -> tuple[int, dict]:
    import base64 as b64
    import hashlib
    import secrets
    from urllib.parse import urlencode
    redirect = fn_redirect(headers)
    st, _, txt = fn_http(f"{FN_BASE}/.well-known/oauth-authorization-server")
    if st != 200:
        return 502, {"error": "FundedNext sign-in is not reachable"}
    meta = json.loads(txt)
    d = _fn_load(data_dir)
    if d.get("redirect") != redirect or not d.get("client_id"):
        st, _, txt = fn_http(meta["registration_endpoint"], json.dumps({
            "client_name": "My Trading Dashboard (read-only)", "redirect_uris": [redirect], "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"], "token_endpoint_auth_method": "none", "scope": FN_SCOPE}).encode(), {"Content-Type": "application/json"})
        if st not in (200, 201):
            return 502, {"error": "FundedNext did not accept the connection request"}
        d = {**d, "client_id": json.loads(txt)["client_id"], "redirect": redirect}
        _fn_save(d, data_dir)
    verifier = secrets.token_urlsafe(48)
    challenge = b64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    state = secrets.token_urlsafe(24)
    now = time.time()
    for k in [k for k, v in _FN_STATE.items() if now - v[2] > 600]:
        del _FN_STATE[k]
    _FN_STATE[state] = (verifier, redirect, now)
    q = urlencode({"response_type": "code", "client_id": d["client_id"], "redirect_uri": redirect, "scope": FN_SCOPE, "state": state,
                   "code_challenge": challenge, "code_challenge_method": "S256"})
    return 200, {"url": f"{meta['authorization_endpoint']}?{q}"}


def _fn_token_request(form: dict) -> dict | None:
    from urllib.parse import urlencode
    st, _, txt = fn_http(f"{FN_BASE}/oauth/token", urlencode(form).encode(), {"Content-Type": "application/x-www-form-urlencoded", "Accept": "application/json"})
    if st != 200:
        return None
    try:
        t = json.loads(txt)
    except ValueError:
        return None
    return t if t.get("access_token") else None


def fn_callback(query: dict, *, data_dir: Path = DATA) -> tuple[bool, str]:
    state, code = (query.get("state") or [""])[0], (query.get("code") or [""])[0]
    held = _FN_STATE.pop(state, None)
    if not held or not code or time.time() - held[2] > 600:
        return False, "This sign-in link has expired or was not started here. Start again from the Ask tab."
    d = _fn_load(data_dir)
    t = _fn_token_request({"grant_type": "authorization_code", "code": code, "redirect_uri": held[1], "client_id": d.get("client_id", ""), "code_verifier": held[0]})
    if not t:
        return False, "FundedNext did not give an access token."
    _fn_save({**d, "access_token": t["access_token"], "refresh_token": t.get("refresh_token", ""),
              "expires_at": time.time() + float(t.get("expires_in") or 3600) - 60}, data_dir)
    _FN_SESSION.clear()
    return True, ""


def fn_disconnect(*, data_dir: Path = DATA) -> tuple[int, dict]:
    d = _fn_load(data_dir)
    for k in ("access_token", "refresh_token", "expires_at"):
        d.pop(k, None)
    _fn_save(d, data_dir)
    _FN_SESSION.clear()
    return 200, {"ok": True}


def _fn_token(data_dir: Path) -> str:
    d = _fn_load(data_dir)
    if not d.get("access_token"):
        raise PermissionError("not connected")
    if time.time() >= float(d.get("expires_at") or 0) and d.get("refresh_token"):
        t = _fn_token_request({"grant_type": "refresh_token", "refresh_token": d["refresh_token"], "client_id": d.get("client_id", "")})
        if not t:
            raise PermissionError("FundedNext sign-in expired: connect again")
        d = {**d, "access_token": t["access_token"], "refresh_token": t.get("refresh_token", d["refresh_token"]),
             "expires_at": time.time() + float(t.get("expires_in") or 3600) - 60}
        _fn_save(d, data_dir)
    return d["access_token"]


def _fn_rpc(token: str, method: str, params: dict | None, mid: int | None, session: str = "") -> tuple[dict | None, str]:
    msg = {"jsonrpc": "2.0", "method": method, **({"params": params} if params is not None else {}), **({"id": mid} if mid is not None else {})}
    h = {"Authorization": f"Bearer {token}", "Content-Type": "application/json", "Accept": "application/json, text/event-stream", "MCP-Protocol-Version": "2025-06-18"}
    if session:
        h["Mcp-Session-Id"] = session
    st, hd, txt = fn_http(f"{FN_BASE}/mcp", json.dumps(msg).encode(), h)
    if st == 401:
        raise PermissionError("FundedNext sign-in expired: connect again")
    if st >= 400:
        raise RuntimeError(f"FundedNext answered {st}")
    sid = hd.get("mcp-session-id", session)
    if mid is None or not txt.strip():
        return None, sid
    if "data:" in txt and not txt.lstrip().startswith("{"):
        lines = [ln[5:].strip() for ln in txt.splitlines() if ln.startswith("data:")]
        for ln in reversed(lines):
            try:
                j = json.loads(ln)
            except ValueError:
                continue
            if j.get("id") == mid:
                return j, sid
        raise RuntimeError("no answer from FundedNext")
    return json.loads(txt), sid


def fn_call(tool: str, args: dict, *, data_dir: Path = DATA):
    if tool not in FN_TOOLS:
        raise PermissionError("that FundedNext tool is not allowed here")
    token = _fn_token(data_dir)
    _, sid = _fn_rpc(token, "initialize", {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "trading-dashboard", "version": "1"}}, 1)
    _fn_rpc(token, "notifications/initialized", None, None, sid)
    out, _ = _fn_rpc(token, "tools/call", {"name": tool, "arguments": args}, 2, sid)
    if not out or "error" in out:
        raise RuntimeError((out or {}).get("error", {}).get("message", "FundedNext error"))
    res = out.get("result") or {}
    text = "".join(c.get("text", "") for c in res.get("content", []) if isinstance(c, dict))
    if res.get("isError"):
        raise RuntimeError(text[:200] or "FundedNext error")
    try:
        return json.loads(text)
    except ValueError:
        return text


_SKIP = re.compile(r"(icon|url|signature|created_at|updated_at|deleted_at|description|_id$|^id$|links|first_page|last_page|next_page|prev_page|path)", re.I)


def _flat(o, prefix="", out=None, limit=45):
    out = [] if out is None else out
    if len(out) >= limit:
        return out
    if isinstance(o, dict):
        for k, v in o.items():
            if _SKIP.search(str(k)) or v in (None, "", [], {}):
                continue
            _flat(v, f"{prefix}{k}.", out, limit)
    elif isinstance(o, list):
        for i, v in enumerate(o[:12]):
            _flat(v, f"{prefix}{i + 1}.", out, limit)
    elif len(out) < limit:
        out.append(f"{prefix.rstrip('.').replace('_', ' ')}: {o}")
    return out


def _rows(res, *keys) -> list:
    """The list of records inside a FundedNext reply, whatever the nesting: {key: {data: [..]}}, {key: [..]}, {data: [..]} or [..]."""
    cur = res
    for k in keys + ("data",):
        if isinstance(cur, dict) and k in cur:
            cur = cur[k]
    return cur if isinstance(cur, list) else []


def _accounts_block(res) -> tuple[list[dict], dict]:
    rows = [a for a in _rows(res) if isinstance(a, dict)]
    lines = [f"{a.get('login')}  {(a.get('plan') or {}).get('title') or a.get('type')}  balance {a.get('balance')}  equity {a.get('equity')}" for a in rows]
    return rows, {"title": "Your FundedNext accounts", "lines": lines or ["No active accounts."]}


def fn_ask(question, *, data_dir: Path = DATA, call=None) -> tuple[int, dict]:
    if not isinstance(question, str) or not question.strip():
        return 400, {"error": "ask a question"}
    if not fn_status(data_dir=data_dir)["connected"]:
        return 409, {"error": "Connect FundedNext first."}
    call = call or (lambda t, a: fn_call(t, a, data_dir=data_dir))
    q = question.strip()[:500]
    low = q.lower()
    wants = lambda *w: any(x in low for x in w)
    blocks, notes = [], []

    def run(title, tool, args, fmt):
        try:
            res = call(tool, args)
        except PermissionError:
            raise
        except Exception as e:
            notes.append(f"{title}: {str(e)[:120]}")
            return
        try:
            lines = fmt(res) if isinstance(res, (dict, list)) else [str(res)[:1500]]
        except Exception:                                   # an unexpected shape: show what came back instead of failing
            lines = _flat(res) if isinstance(res, (dict, list)) else [str(res)[:1500]]
        blocks.append({"title": title, "lines": lines or ["Nothing returned."]})

    account = None
    money, state = wants("payout", "withdraw", "split", "paid", "disburs"), wants("balance", "equity", "drawdown", "loss", "limit", "target", "objective", "left", "remaining", "breach", "trading day", "account", "profit")
    try:
        if money or state or wants("account"):
            rows, blk = _accounts_block(call("get_accounts", {"type": "active", "tab": "forex"}))
            if wants("accounts", "list"):
                blocks.append(blk)
            digits = re.findall(r"\d{5,}", q)
            account = next((a for a in rows if str(a.get("login")) in digits), rows[0] if rows else None)
        if state and account:
            run(f"Account {account.get('login')}: limits and progress", "get_account_overview", {"account_id": int(account["id"])}, _flat)
        if money:
            run("Payout history", "get_payout_history_v2", {"tab": "disbursed_payout", "per_page": 10},
                lambda r: [f"{p.get('disbursed_at') or p.get('requested_at')}  {p.get('payment_method')}  {p.get('amount')}  {p.get('status')}  (account {p.get('login')})"
                           for p in _rows(r, "payouts_data") if isinstance(p, dict)] or ["No payouts yet."])
            if account:
                run(f"Payout terms for {account.get('login')}", "get_account_payout_terms", {"account_id": int(account["id"])}, _flat)
        if not (money or state) or wants("can i", "allowed", "rule", "how", "what", "why", "when", "?"):
            run("FundedNext knowledge base", "search_knowledge", {"query": q},
                lambda r: [f"{x.get('article_title')}: {x.get('snippet')}  {x.get('article_url')}" for x in _rows(r, "results") if isinstance(x, dict)][:4] or ["Nothing found."])
    except PermissionError as e:
        return 409, {"error": str(e)}
    return 200, {"blocks": blocks, "notes": notes}


def unzip(raw: bytes, limit: int = MAX_UNPACKED) -> bytes:
    d = zlib.decompressobj(16 + zlib.MAX_WBITS)
    out = d.decompress(raw, limit + 1)
    if len(out) > limit or not d.eof:
        raise ValueError("too large or incomplete")
    return out


class Handler(BaseHTTPRequestHandler):
    server_version = "dash/2"
    timeout = 60

    def log_message(self, *_):                    # keep secrets / noise out of stdout
        pass

    def _send(self, code: int, body: bytes, ctype: str = "application/json", extra: dict | None = None):
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        for k, v in (extra or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(body)

    def _json(self, code: int, obj: dict):
        self._send(code, json.dumps(obj).encode())

    def _auth(self) -> bool:
        _, user, pw = _cfg()
        if basic_ok(self.headers.get("Authorization"), user, pw):
            return True
        time.sleep(0.5)                           # slow down guessing
        self._send(401, b'{"error":"auth"}', extra={"WWW-Authenticate": 'Basic realm="trader", charset="UTF-8"'})
        return False

    def _drain(self, limit: int = MAX_BODY) -> None:
        """Throw the body of a refused request away, so the client gets the answer instead of a dropped connection."""
        try:
            left = min(int(self.headers.get("Content-Length") or 0), limit)
        except ValueError:
            return
        while left > 0:
            chunk = self.rfile.read(min(left, 65536))
            if not chunk:
                return
            left -= len(chunk)

    def _body(self, limit: int) -> bytes | None:
        """The request body, or None after answering 413."""
        try:
            n = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            n = 0
        if n <= 0 or n > limit:
            self._json(413, {"error": "size"})
            return None
        return self.rfile.read(n)

    def do_GET(self):
        if self.path == "/healthz":
            return self._send(200, b'{"ok":true}')
        if urlsplit(self.path).path == "/oauth/fn/callback":                 # FundedNext sends the browser back here (single-use state)
            from urllib.parse import parse_qs
            ok, why = fn_callback(parse_qs(urlsplit(self.path).query), data_dir=DATA)
            if ok:
                return self._send(302, b"", "text/plain", {"Location": "/journal#ask"})
            return self._send(400, f"<!doctype html><meta charset=utf-8><body style='font:16px system-ui;max-width:560px;margin:12vh auto'><p>{why}</p><p><a href='/journal#ask'>Back to the dashboard</a></p>".encode(), "text/html; charset=utf-8")
        if self.path.split("?")[0].startswith("/mcp"):
            given = urlsplit(self.path).path[len("/mcp/"):]
            if "text/html" in (self.headers.get("Accept") or "") and given and mcp_key_ok(given):
                page = ("<!doctype html><meta charset=utf-8><title>Private link</title><body style='font:16px system-ui;max-width:560px;margin:12vh auto;padding:0 18px'>"
                        "<h2>This link works</h2><p>It is not a web page. Do not open it here. Copy it and paste it into the Claude app, ChatGPT "
                        "or Claude Code (steps are on the <b>Connect</b> tab of your dashboard). Keep it private.</p>")
                return self._send(200, page.encode(), "text/html; charset=utf-8")
            return self._send(405, b'{"error":"POST only"}', extra={"Allow": "POST"})
        if not self._auth():
            return
        path = urlsplit(self.path).path
        if path == "/api/fn/status":
            return self._json(200, fn_status(data_dir=DATA))
        if path == "/api/knowledge":
            docs = knowledge_list(data_dir=DATA)
            return self._json(200, {"docs": [{"id": d["id"], "title": d["title"], "chars": len(d["text"]), "text": d["text"]} for d in docs],
                                    "ai": bool(ask_key(data_dir=DATA)), "provider": ask_provider(data_dir=DATA)[0], "limit": ASK_DAILY_MAX})
        if path == "/api/mcp":
            key = mcp_key()
            return self._json(200, {"key": key, "path": f"/mcp/{key}"} if key else {"error": "no push token set"})
        if path in ("/", "/index.html"):
            return self._send(302, b"", "text/plain", {"Location": "/journal"})
        if path == "/journal":
            return self._send(200, (HERE / "journal.html").read_bytes(), "text/html; charset=utf-8")
        if path == "/api/live":
            return self._json(200, live())
        if path == "/api/bars":
            return self._json(200, bars())
        if path in ("/api/journal", "/api/journal/notes"):
            try:
                return self._json(200, journal(data_dir=DATA) if path == "/api/journal" else notes(data_dir=DATA))
            except Exception:
                return self._json(500, {"error": "a journal file on the server cannot be read"})
        self._json(404, {"error": "not found"})

    def _mcp(self):
        path = urlsplit(self.path).path
        given = path[len("/mcp/"):] if path.startswith("/mcp/") else ""
        if not given:
            auth = self.headers.get("Authorization") or ""
            given = auth[7:] if auth.startswith("Bearer ") else ""
        if not mcp_key_ok(given):
            self._drain(MAX_NOTE_BODY)
            time.sleep(0.5)
            return self._json(401, {"error": "auth"})
        raw = self._body(MAX_NOTE_BODY)
        if raw is None:
            return
        try:
            msg = json.loads(raw)
        except Exception:
            return self._json(400, {"error": "bad json"})
        if isinstance(msg, list):
            out = [r for r in (mcp_reply(m, data_dir=DATA) for m in msg[:20]) if r is not None]
            return self._json(200, out) if out else self._send(202, b"")
        out = mcp_reply(msg, data_dir=DATA)
        return self._json(200, out) if out is not None else self._send(202, b"")

    def _page_post(self, handler):
        """POST made by the logged-in page itself (Basic auth + same site) -> JSON body to `handler`."""
        _, user, pw = _cfg()
        if not (basic_ok(self.headers.get("Authorization"), user, pw) and same_site(self.headers)):
            self._drain(MAX_NOTE_BODY)
            if not self._auth():
                return
            return self._json(403, {"error": "only the page itself may do this"})
        raw = self._body(MAX_DOC + 1000)
        if raw is None:
            return
        try:
            body = json.loads(raw)
        except Exception:
            return self._json(400, {"error": "bad json"})
        self._json(*handler(body))

    def do_POST(self):
        path0 = urlsplit(self.path).path
        if path0 == "/api/ask":
            return self._page_post(lambda b: ask((b or {}).get("question") if isinstance(b, dict) else None, data_dir=DATA,
                                                 use_ai=not (isinstance(b, dict) and b.get("mode") == "search")))
        if path0 == "/api/ai/key":
            return self._page_post(lambda b: save_ai_key(b, data_dir=DATA))
        if path0 == "/api/fn/connect":
            return self._page_post(lambda b: fn_connect(self.headers, data_dir=DATA))
        if path0 == "/api/fn/disconnect":
            return self._page_post(lambda b: fn_disconnect(data_dir=DATA))
        if path0 == "/api/fn/ask":
            return self._page_post(lambda b: fn_ask((b or {}).get("question") if isinstance(b, dict) else None, data_dir=DATA))
        if path0 == "/api/knowledge":
            return self._page_post(lambda b: knowledge_save(b, data_dir=DATA))
        if urlsplit(self.path).path == "/mcp" or urlsplit(self.path).path.startswith("/mcp/"):
            return self._mcp()
        if self.path == "/api/journal/notes":                 # from the logged-in page
            _, user, pw = _cfg()
            if not (basic_ok(self.headers.get("Authorization"), user, pw) and same_site(self.headers)):
                self._drain(MAX_NOTE_BODY)
                if not self._auth():
                    return
                return self._json(403, {"error": "only the journal page itself may save notes"})
            raw = self._body(MAX_NOTE_BODY)
            if raw is None:
                return
            try:
                body = json.loads(raw)
            except Exception:
                return self._json(400, {"error": "bad json"})
            return self._json(*save_note(body, data_dir=DATA))
        if self.path not in ("/api/journal", "/api/live", "/api/bars"):
            self._drain(MAX_NOTE_BODY)
            return self._json(404, {"error": "not found"})
        token, _, _ = _cfg()                                  # upload from the PC
        if not bearer_ok(self.headers.get("Authorization"), token):
            self._drain()
            time.sleep(0.5)
            return self._json(401, {"error": "auth"})
        small = {"/api/live": (MAX_LIVE_BODY, MAX_LIVE_UNPACKED, store_live),
                 "/api/bars": (MAX_BARS_BODY, MAX_BARS_UNPACKED, store_bars)}.get(self.path)
        size, unpacked, store = small or (MAX_BODY, MAX_UNPACKED, None)
        raw = self._body(size)
        if raw is None:
            return
        try:
            if self.headers.get("Content-Encoding") == "gzip":
                raw = unzip(raw, unpacked)
            if store:
                body = json.loads(raw)
                err = store(body)
                if not err and store is store_live:
                    try:
                        record_trades(body, data_dir=DATA)
                    except Exception:
                        pass                          # the live view must keep working whatever the journal does
                return self._json(400, {"error": err}) if err else self._json(200, {"ok": True})
            data, err = clean_journal(json.loads(raw))
        except Exception:
            return self._json(400, {"error": "bad upload"})
        if err:
            return self._json(400, {"error": err})
        try:
            store_journal(data, data_dir=DATA)
        except OSError:
            return self._json(500, {"error": "the server could not write the trades file"})
        self._json(200, {"ok": True, "trades": len(data["trades"]), "images": len(data["images"])})


def main() -> int:
    token, user, pw = _cfg()
    if not (token and user and pw):
        print("set DASHBOARD_PUSH_TOKEN, DASHBOARD_USER and DASHBOARD_PASSWORD")
        return 1
    host, port = os.getenv("DASHBOARD_HOST", "127.0.0.1"), int(os.getenv("DASHBOARD_PORT", 8080))
    print(f"journal on http://{host}:{port}  (put HTTPS in front -- deploy/dashboard_setup_docker.sh)")
    ThreadingHTTPServer((host, port), Handler).serve_forever()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
