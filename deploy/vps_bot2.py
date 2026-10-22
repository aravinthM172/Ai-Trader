"""Bot 2 (swing book) on the FundedNext VPS.  Never stops, restarts or edits the H1 bot (live_multi) or its files.

  --dry-pass   identity check, upload strategy/swing_book.py + execution/swing_bot.py + start_swing_bot.bat, then ONE pass
               with BOT2_LIVE_TRADING forced false (no order possible); prints what each component would do
  --install    the above, plus .env BOT2_LIVE_TRADING=false and the scheduled task "GoldAI Swing Bot" (at log-on,
               interactive, start_swing_bot.bat), started now -> runs in DRY RUN
  --update     upload the files again (+ risk/account_risk.py, shared with Bot 1) and restart Bot 2's loop (keeps its .env setting -- dry run stays dry run)
  --live       .env BOT2_LIVE_TRADING=true and restart Bot 2's loop (real orders from the next signal)    <- owner only
  --dashboard  install dashboard/data.py + dashboard/publisher.py (Bot 1 / Bot 2 labels, P/L by bot, Bot 2 buttons) after
               checking the VPS copies equal commit 79b24f1 (the version they were changed from); restarts ONLY the
               dashboard publisher (both bots keep running)
  --status     Bot 2 processes, status file, last log lines
  --stop       stop Bot 2's loop and disable its task (open Bot 2 positions keep their broker stop / target)
Rollback: --stop, then delete the three files; .env backups are .env.bak.<time>.
Run:  VPS_PW=... python deploy/vps_bot2.py --dry-pass
"""
import base64
import hashlib
import os
import subprocess
import sys
from pathlib import Path

from winrm.protocol import Protocol

REPO = Path(__file__).resolve().parents[1]
FILES = ["strategy/swing_book.py", "execution/swing_bot.py", "start_swing_bot.bat", "risk/account_risk.py"]
MODE = next((a for a in sys.argv[1:] if a in ("--dry-pass", "--install", "--update", "--dashboard", "--live", "--status", "--stop")), None)
if MODE is None:
    sys.exit(__doc__)

CHECK = r"""
Set-Location C:\gold-ai-trader
$env_ = Get-Content .env -Raw
$st = Get-Content reports\multi_live_status.json -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
'computer: ' + $env:COMPUTERNAME + ' | status balance: ' + $st.balance + ' at ' + $st.generated_utc
if (($env_ -match '(?m)^PROP_CHALLENGE=fundednext_2step') -and ([double]$st.balance -gt 10000)) { 'IDENTITY OK' } else { 'IDENTITY WRONG' }
"""

INSTALL = r"""
Set-Location C:\gold-ai-trader
foreach ($f in @('strategy\swing_book.py', 'execution\swing_bot.py', 'start_swing_bot.bat', 'risk\account_risk.py')) {
  if (Test-Path "$f.new") {
    if (Test-Path $f) { Copy-Item $f ("$f.bak." + (Get-Date -Format yyyyMMddHHmmss)) }
    Move-Item "$f.new" $f -Force; 'installed ' + $f
  }
}
"""

ONE_PASS = r"""
Set-Location C:\gold-ai-trader
$env:BOT2_LIVE_TRADING = 'false'
& .\venv\Scripts\python.exe -W ignore -m execution.swing_bot 2>&1 | Select-Object -Last 15
$s = Get-Content reports\swing_bot_status.json -Raw | ConvertFrom-Json
'mode: ' + $s.mode + ' | ' + $s.send_block_reason + ' | login ' + $s.login + ' | equity ' + $s.equity
$s.entries.PSObject.Properties | ForEach-Object { '  ' + $_.Name + ': ' + ($_.Value | ConvertTo-Json -Compress -Depth 4) }
'open Bot 2 positions: ' + @($s.open_positions).Count
"""

SET_ENV = r"""
Set-Location C:\gold-ai-trader
Copy-Item .env ('.env.bak.' + (Get-Date -Format yyyyMMddHHmmss))
$l = @(Get-Content .env | Where-Object { $_ -notmatch '^BOT2_LIVE_TRADING=' }) + 'BOT2_LIVE_TRADING=__VALUE__'
Set-Content .env $l
'env: ' + (Get-Content .env | Where-Object { $_ -match '^BOT2_' })
"""

TASK = r"""
$a = New-ScheduledTaskAction -Execute 'cmd.exe' -Argument '/c start "swing" /min cmd /c C:\gold-ai-trader\start_swing_bot.bat' -WorkingDirectory 'C:\gold-ai-trader'
$t = New-ScheduledTaskTrigger -AtLogOn -User 'Administrator'
$p = New-ScheduledTaskPrincipal -UserId 'Administrator' -LogonType Interactive -RunLevel Highest
$s = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -ExecutionTimeLimit ([TimeSpan]::Zero)
Register-ScheduledTask -TaskName 'GoldAI Swing Bot' -Action $a -Trigger $t -Principal $p -Settings $s -Force | Out-Null
if (-not (Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'execution\.swing_bot' })) { Start-ScheduledTask -TaskName 'GoldAI Swing Bot' }
Start-Sleep 90
"""

RESTART = r"""
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'execution\.swing_bot' } |
  ForEach-Object { 'stopping pid ' + $_.ProcessId; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
'waiting 100 s for start_swing_bot.bat to restart it'
Start-Sleep 100
"""

STOP = r"""
Disable-ScheduledTask -TaskName 'GoldAI Swing Bot' -ErrorAction SilentlyContinue | Out-Null
Get-CimInstance Win32_Process | Where-Object { $_.CommandLine -match 'start_swing_bot\.bat|execution\.swing_bot' } |
  ForEach-Object { 'stopping pid ' + $_.ProcessId; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
"""

STATUS = r"""
Set-Location C:\gold-ai-trader
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'execution\.(swing_bot|live_multi)' } |
  ForEach-Object { 'proc ' + $_.ProcessId + ' started ' + $_.CreationDate.ToUniversalTime().ToString('MM-dd HH:mm') + ' | ' + (('' + $_.CommandLine) -replace '.*python.exe"?\s*','') }
'task: ' + (Get-ScheduledTask -TaskName 'GoldAI Swing Bot' -ErrorAction SilentlyContinue).State
'env: ' + (Get-Content .env | Where-Object { $_ -match '^BOT2_' })
$s = Get-Content reports\swing_bot_status.json -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
if ($s) {
  'status ' + $s.generated_utc + ' | mode ' + $s.mode + ' | ' + $s.send_block_reason + ' | equity ' + $s.equity + ' | open ' + @($s.open_positions).Count + ' | closed ' + $s.closed_trades + ' net ' + $s.net_pl_usd
  $s.entries.PSObject.Properties | ForEach-Object { '  ' + $_.Name + ': ' + ($_.Value | ConvertTo-Json -Compress -Depth 4) }
}
'--- swing_console.log'
Get-Content logs\swing_console.log -Tail 6 -ErrorAction SilentlyContinue
'--- swing_bot.log'
Get-Content logs\swing_bot.log -Tail 8 -ErrorAction SilentlyContinue
"""


DASH_FILES = ["dashboard/data.py", "dashboard/publisher.py"]
DASH_BASE = "79b24f1"
DASH_INSTALL = r"""
Set-Location C:\gold-ai-trader
foreach ($f in @('dashboard\data.py', 'dashboard\publisher.py')) {
  if (Test-Path "$f.new") { Copy-Item $f ("$f.bak." + (Get-Date -Format yyyyMMddHHmmss)); Move-Item "$f.new" $f -Force; 'installed ' + $f }
}
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'dashboard\.publisher' } |
  ForEach-Object { 'stopping publisher pid ' + $_.ProcessId; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
'waiting 90 s for start_dashboard_publisher.bat to restart it'
Start-Sleep 90
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'dashboard\.publisher|execution\.(live_multi|swing_bot)' } |
  ForEach-Object { 'proc ' + $_.ProcessId + ' started ' + $_.CreationDate.ToUniversalTime().ToString('MM-dd HH:mm:ss') + ' | ' + (('' + $_.CommandLine) -replace '.*python.exe"?\s*','') }
Get-Content logs\dashboard_publisher.log -Tail 4 -ErrorAction SilentlyContinue
"""


def norm(b: bytes) -> bytes:
    return b.replace(b"\r\n", b"\n")


def run(p, sh, s, show=True):
    enc = base64.b64encode(("$ProgressPreference='SilentlyContinue'\n" + s).encode("utf-16-le")).decode()
    cid = p.run_command(sh, "powershell", ["-NoProfile", "-NonInteractive", "-EncodedCommand", enc])
    out, err, rc = p.get_command_output(sh, cid)
    p.cleanup_command(sh, cid)
    o = out.decode("utf-8", "replace")
    if show:
        print(o, flush=True)
    if rc != 0:
        print(f"[exit {rc}] {err.decode('utf-8', 'replace')[-600:]}")
        o += f"\n[exit {rc}]"
    return o


def upload(p, sh, rel: str):
    data = base64.b64encode((REPO / rel).read_bytes()).decode()
    win = "C:\\gold-ai-trader\\" + rel.replace("/", "\\")
    run(p, sh, f"Set-Content '{win}.b64' '' -NoNewline; Remove-Item '{win}.new' -ErrorAction SilentlyContinue", show=False)
    for i in range(0, len(data), 1500):            # -EncodedCommand limit: ~1500 base64 chars per call
        if "[exit" in run(p, sh, f"[IO.File]::AppendAllText('{win}.b64', '{data[i:i + 1500]}')", show=False):
            sys.exit(f"upload of {rel} failed -- nothing installed yet")
    o = run(p, sh, f"$b=[Convert]::FromBase64String([IO.File]::ReadAllText('{win}.b64')); [IO.File]::WriteAllBytes('{win}.new', $b);"
                   f" Remove-Item '{win}.b64'; (Get-FileHash '{win}.new').Hash", show=False).strip()
    if o != hashlib.sha256((REPO / rel).read_bytes()).hexdigest().upper():
        sys.exit(f"upload of {rel} corrupted -- nothing installed yet")
    print(f"uploaded {rel} (hash ok)")


pw = os.getenv("VPS_PW") or sys.exit("set VPS_PW")
p = Protocol(endpoint="http://160.250.204.196:55985/wsman", transport="ntlm", username="Administrator", password=pw,
             operation_timeout_sec=900, read_timeout_sec=960)
sh = p.open_shell()
try:
    if "IDENTITY OK" not in run(p, sh, CHECK):
        sys.exit("NOT the FundedNext machine -- nothing changed.")
    if MODE in ("--dry-pass", "--install", "--update"):
        for f in FILES:
            upload(p, sh, f)
        run(p, sh, INSTALL)
        print("== one dry pass (no order possible)")
        run(p, sh, ONE_PASS)
    if MODE == "--install":
        run(p, sh, SET_ENV.replace("__VALUE__", "false"))
        run(p, sh, TASK)
        run(p, sh, STATUS)
    elif MODE == "--dashboard":
        for rel in DASH_FILES:
            win = "C:\\gold-ai-trader\\" + rel.replace("/", "\\")
            remote = base64.b64decode(run(p, sh, f"[Convert]::ToBase64String([IO.File]::ReadAllBytes('{win}'))", show=False).strip())
            base = subprocess.run(["git", "-C", str(REPO), "show", f"{DASH_BASE}:{rel}"], capture_output=True, check=True).stdout
            if norm(remote) != norm(base):
                out = REPO / "deploy" / ("vps_current_" + rel.replace("/", "_"))
                out.write_bytes(remote)
                sys.exit(f"VPS {rel} differs from {DASH_BASE} -- nothing changed. Its copy: {out}")
            print(f"{rel}: VPS copy == {DASH_BASE}")
        for rel in DASH_FILES:
            upload(p, sh, rel)
        run(p, sh, DASH_INSTALL)
    elif MODE == "--update":
        run(p, sh, RESTART)
        run(p, sh, STATUS)
    elif MODE == "--live":
        run(p, sh, SET_ENV.replace("__VALUE__", "true"))
        run(p, sh, RESTART)
        run(p, sh, STATUS)
    elif MODE == "--stop":
        run(p, sh, STOP)
        run(p, sh, STATUS)
    elif MODE == "--status":
        run(p, sh, STATUS)
finally:
    p.close_shell(sh)
