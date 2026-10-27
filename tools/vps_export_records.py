"""Run tools/export_live_records.py on the VPS READ-ONLY and bring the zip back (Phase 6, 2026-10-27).
Uploads the exporter to a temp folder (chunked), waits until minute 16-55 (outside the bot's entry window), runs it
with --root C:\\gold-ai-trader --out <temp>, downloads the zip, deletes the temp folder.  No orders, no settings,
nothing written in the bot folder.
    VPS_PW=... python -m tools.vps_export_records [--since 2026-09-01]   -> exports/live_records_<stamp>.zip
"""
import argparse
import base64
import os
from datetime import datetime, timezone
from pathlib import Path

from winrm.protocol import Protocol

ROOT = Path(__file__).resolve().parents[1]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--since", default="2026-09-01")
    a = ap.parse_args()
    b64 = base64.b64encode((ROOT / "tools" / "export_live_records.py").read_bytes()).decode()
    p = Protocol(endpoint="http://160.250.204.196:55985/wsman", transport="ntlm", username="Administrator",
                 password=os.environ["VPS_PW"], operation_timeout_sec=1400, read_timeout_sec=1450)
    sh = p.open_shell()
    run = lambda cmd: p.run_command(sh, "powershell", ["-NoProfile", "-NonInteractive", "-EncodedCommand",
                                                       base64.b64encode(cmd.encode("utf-16-le")).decode()])
    tmp = "$env:TEMP\\exp_forward"
    try:
        for cmd in (f"Remove-Item {tmp} -Recurse -Force -ErrorAction SilentlyContinue; New-Item -ItemType Directory {tmp} | Out-Null",
                    *[f"Add-Content -NoNewline -Path {tmp}\\x.b64 -Value '{b64[i:i + 3000]}'" for i in range(0, len(b64), 3000)]):
            c = run(cmd)
            p.get_command_output(sh, c)
            p.cleanup_command(sh, c)
        ps = rf"""
$ProgressPreference='SilentlyContinue'
$m = (Get-Date).ToUniversalTime().Minute
while ($m -lt 16 -or $m -gt 55) {{ Start-Sleep 30; $m = (Get-Date).ToUniversalTime().Minute }}
[IO.File]::WriteAllBytes("{tmp}\export_live_records.py", [Convert]::FromBase64String((Get-Content {tmp}\x.b64 -Raw).Trim()))
$py = (Get-CimInstance Win32_Process | Where-Object {{ $_.CommandLine -match 'execution\.live_multi' }} | Select-Object -First 1).ExecutablePath
if (-not $py) {{ $py = 'C:\gold-ai-trader\venv\Scripts\python.exe' }}
$log = & $py "{tmp}\export_live_records.py" --root C:\gold-ai-trader --out {tmp} --since {a.since} 2>&1 | Out-String
$z = Get-ChildItem {tmp} -Filter *.zip | Select-Object -First 1
if ($z) {{ 'ZIP:' + [Convert]::ToBase64String([IO.File]::ReadAllBytes($z.FullName)) }} else {{ 'NOZIP:' + $log }}
Remove-Item {tmp} -Recurse -Force
"""
        c = run(ps)
        o, e, rc = p.get_command_output(sh, c)
        p.cleanup_command(sh, c)
    finally:
        p.close_shell(sh)
    t = o.decode("utf-8", "replace").strip()
    if not t.startswith("ZIP:"):
        raise SystemExit(f"export failed rc={rc}: {t[:1500]} {e.decode('utf-8', 'replace')[-800:]}")
    (ROOT / "exports").mkdir(exist_ok=True)
    out = ROOT / "exports" / f"live_records_{datetime.now(timezone.utc):%Y%m%dT%H%M%SZ}.zip"
    out.write_bytes(base64.b64decode(t[4:]))
    print("saved", out, out.stat().st_size // 1024, "KB")


if __name__ == "__main__":
    main()
