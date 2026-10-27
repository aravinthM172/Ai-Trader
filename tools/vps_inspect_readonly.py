"""READ-ONLY inspection of the live VPS for the forward test (Phase 6, 2026-10-27). No MT5 attach, no orders, no writes
except one temp script that is deleted.  Reports: running processes, bot status files, trade DB counts / gaps, git
commit + dirty files, SHA-256 of strategy / execution code (compared with this laptop), non-secret settings.
    VPS_PW=... python -m tools.vps_inspect_readonly      -> research/forward/vps_inspection_<date>.json
"""
import base64
import glob
import hashlib
import json
import os
from datetime import datetime, timezone

from winrm.protocol import Protocol

PY = r'''
import json, sqlite3, hashlib, subprocess, os, glob
R = r"C:\gold-ai-trader"; out = {}
for f in ("reports/multi_live_status.json", "reports/swing_bot_status.json"):
    try:
        d = json.load(open(os.path.join(R, f), encoding="utf-8"))
        out[f] = {k: v for k, v in d.items() if not isinstance(v, (dict, list))}
    except Exception as e:
        out[f] = "ERR " + str(e)
for db in ("multi_live.sqlite", "swing_bot.sqlite"):
    try:
        c = sqlite3.connect("file:" + os.path.join(R, "state", db) + "?mode=ro", uri=True)
        q = lambda s: c.execute(s).fetchall()
        out[db] = {"trades": q("select status, count(*), min(opened_utc), max(opened_utc) from trades group by status"),
                   "exit_reasons": q("select exit_reason, count(*) from trades where status='CLOSED' group by exit_reason"),
                   "null_sl_tp_risk_pnl": q("select sum(sl is null), sum(tp is null), sum(risk_usd is null), sum(status='CLOSED' and pnl_usd is null) from trades"),
                   "events": q("select count(*), min(ts_utc), max(ts_utc) from events")}
    except Exception as e:
        out[db] = "ERR " + str(e)
g = lambda *a: subprocess.run(["git", *a], cwd=R, capture_output=True, text=True).stdout.strip()
out["git_commit"] = g("rev-parse", "HEAD")
out["git_dirty"] = g("status", "--short").splitlines()[:40]
files = sorted(glob.glob(R + r"\strategy\*.py")) + [R + r"\execution\live_multi.py", R + r"\execution\swing_bot.py"]
out["sha"] = {os.path.relpath(p, R).replace("\\", "/"): hashlib.sha256(open(p, "rb").read()).hexdigest() for p in files}
env = {}
for line in open(os.path.join(R, ".env"), encoding="utf-8", errors="ignore"):
    if "=" in line and not line.lstrip().startswith("#"):
        k, v = line.split("=", 1); k = k.strip()
        if k.startswith(("MULTI_", "SWING_", "BOT2_", "PROP_", "LIVE_ACCOUNT_MODE", "ACCOUNT_")) and not any(
                x in k.upper() for x in ("PASS", "SECRET", "TOKEN", "KEY", "LOGIN", "PW", "USER", "CHAT")):
            env[k] = v.strip()
out["env"] = env
print("JSON:" + json.dumps(out, default=str))
'''
PS = r"""
$ProgressPreference='SilentlyContinue'
$p = Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'live_multi|swing_bot|publisher|watchdog|terminal64' } |
     ForEach-Object { $_.Name + ' :: ' + ($_.CommandLine -replace '^.*?(-m |\\)([\w\.]+\.(py|exe)|[\w\.]+)\s*', '$2 ') + ' :: ' + $_.CreationDate }
'PROCS:' + ($p -join ' || ')
$py = (Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'execution\.live_multi' } | Select-Object -First 1).ExecutablePath
if (-not $py) { $py = 'C:\gold-ai-trader\venv\Scripts\python.exe' }
$f = Join-Path $env:TEMP 'inspect_ro.py'
[IO.File]::WriteAllBytes($f, [Convert]::FromBase64String((Get-Content (Join-Path $env:TEMP 'inspect_ro.b64') -Raw).Trim()))
Remove-Item (Join-Path $env:TEMP 'inspect_ro.b64')
& $py $f 2>&1
Remove-Item $f
"""


def main():
    b64 = base64.b64encode(PY.encode()).decode()
    p = Protocol(endpoint="http://160.250.204.196:55985/wsman", transport="ntlm", username="Administrator",
                 password=os.environ["VPS_PW"], operation_timeout_sec=200, read_timeout_sec=250)
    sh = p.open_shell()
    run = lambda cmd: p.run_command(sh, "powershell", ["-NoProfile", "-NonInteractive", "-EncodedCommand",
                                                       base64.b64encode(cmd.encode("utf-16-le")).decode()])
    try:
        for i in range(0, len(b64), 3000):                    # cmd.exe line limit: upload in chunks
            c = run(f"Add-Content -NoNewline -Path (Join-Path $env:TEMP 'inspect_ro.b64') -Value '{b64[i:i + 3000]}'")
            p.get_command_output(sh, c)
            p.cleanup_command(sh, c)
        cid = run(PS)
        o, e, rc = p.get_command_output(sh, cid)
        p.cleanup_command(sh, cid)
    finally:
        p.close_shell(sh)
    lines = o.decode("utf-8", "replace").splitlines()
    js = next((l[5:] for l in lines if l.startswith("JSON:")), None)
    if js is None:
        raise SystemExit("remote failed rc=%s\n%s\n%s" % (rc, "\n".join(lines)[-1500:], e.decode("utf-8", "replace")[-1500:]))
    d = json.loads(js)
    d["procs"] = next((l[6:] for l in lines if l.startswith("PROCS:")), "").split(" || ")
    d["inspected_utc"] = datetime.now(timezone.utc).isoformat()
    loc = {}
    for k in d["sha"]:
        try:
            loc[k] = hashlib.sha256(open(k, "rb").read()).hexdigest()
        except FileNotFoundError:
            loc[k] = None
    d["sha_vs_laptop"] = {k: ("same" if loc[k] == v else "missing on laptop" if loc[k] is None else "DIFFERENT") for k, v in d["sha"].items()}
    os.makedirs("research/forward", exist_ok=True)
    path = f"research/forward/vps_inspection_{datetime.now(timezone.utc):%Y-%m-%d}.json"
    json.dump(d, open(path, "w"), indent=1)
    for k, v in d.items():
        if k not in ("sha", "sha_vs_laptop"):
            print(k, "=>", v)
    print("code vs laptop:", {k: v for k, v in d["sha_vs_laptop"].items() if v != "same"} or "all same")
    print("saved", path)


if __name__ == "__main__":
    main()
