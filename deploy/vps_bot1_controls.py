"""Deploy the Bot 1 separate-controls change to the FundedNext VPS (owner 2026-10-27).

Uploads the patched execution/live_multi.py (it must already have bot1_switch.patch applied locally) and
dashboard/publisher.py (hash-verified), then restarts the trader / watchdog / publisher OUTSIDE the entry window
(minute 16-55).  Open positions and MT5 are untouched.  Identity-gated to the FundedNext machine.  Backups
*.bak.before-bot1ctl.  Adds Bot-1-only pause/stop (state/BOT1_KILL_SWITCH, state/BOT1_FLATTEN); with neither file
present nothing changes, so this is safe and reversible.

  --deploy   upload both files + restart
  --status   show the trader status + whether bot1_paused is reported yet
Run:  VPS_PW=... python deploy/vps_bot1_controls.py --deploy
Rollback: copy the .bak.before-bot1ctl files back and restart (or just never press Bot 1 Pause/Stop).
"""
import base64
import hashlib
import os
import sys

from winrm.protocol import Protocol

REPO = __import__("pathlib").Path(__file__).resolve().parents[1]
FILES = ["execution/live_multi.py", "dashboard/publisher.py"]
MODE = next((a for a in sys.argv[1:] if a in ("--deploy", "--status")), None)
if MODE is None:
    sys.exit(__doc__)

CHECK = r"""
Set-Location C:\gold-ai-trader
$env_ = Get-Content .env -Raw
$st = Get-Content reports\multi_live_status.json -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
'computer: ' + $env:COMPUTERNAME + ' | balance: ' + $st.balance
# refuse if the local live_multi.py was NOT patched (bot1 upload would be the wrong file)
if (($env_ -match '(?m)^PROP_CHALLENGE=fundednext_2step') -and ([double]$st.balance -gt 10000)) { 'IDENTITY OK' } else { 'IDENTITY WRONG' }
"""

INSTALL = r"""
Set-Location C:\gold-ai-trader
foreach ($f in @('execution\live_multi.py', 'dashboard\publisher.py')) {
  if (Test-Path "$f.new") {
    if ((Test-Path $f) -and -not (Test-Path "$f.bak.before-bot1ctl")) { Copy-Item $f "$f.bak.before-bot1ctl" }
    if (Test-Path $f) { Copy-Item $f ("$f.bak." + (Get-Date -Format yyyyMMddHHmmss)) }
    Move-Item "$f.new" $f -Force; 'installed ' + $f
  }
}
"""

RESTART = r"""
Set-Location C:\gold-ai-trader
$m = (Get-Date).ToUniversalTime().Minute
while ($m -lt 16 -or $m -gt 55) { 'minute ' + $m + ' inside the entry window -- waiting'; Start-Sleep 60; $m = (Get-Date).ToUniversalTime().Minute }
& .\venv\Scripts\python.exe -c "import ast; ast.parse(open(r'execution\live_multi.py').read()); ast.parse(open(r'dashboard\publisher.py').read()); print('parse ok')"
$t0 = (Get-Date).ToUniversalTime()
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'execution\.live_multi|tools\.watchdog|dashboard\.publisher' } |
  ForEach-Object { 'stopping ' + $_.ProcessId; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
'waiting 120 s for the loops to restart'; Start-Sleep 120
$st = Get-Content reports\multi_live_status.json -Raw | ConvertFrom-Json
'status: ' + $st.generated_utc + ' | mode ' + $st.mode + ' | kill ' + $st.kill_switch_active + ' | bot1_paused ' + $st.bot1_paused
if ([datetime]::Parse($st.generated_utc).ToUniversalTime() -gt $t0) { 'STATUS FRESH' } else { 'STATUS OLD' }
if ($st.PSObject.Properties.Name -contains 'bot1_paused') { 'BOT1 FLAGS LIVE' } else { 'bot1_paused MISSING -- old live_multi.py still running' }
"""

STATUS = r"""
Set-Location C:\gold-ai-trader
$st = Get-Content reports\multi_live_status.json -Raw | ConvertFrom-Json
'status ' + $st.generated_utc + ' | mode ' + $st.mode + ' | kill ' + $st.kill_switch_active + ' | bot1_paused ' + $st.bot1_paused + ' | balance ' + $st.balance
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'dashboard\.publisher' } |
  ForEach-Object { 'publisher pid ' + $_.ProcessId + ' up since ' + $_.CreationDate.ToUniversalTime().ToString('MM-dd HH:mm') }
"""


def run(p, sh, s, show=True):
    enc = base64.b64encode(("$ProgressPreference='SilentlyContinue'\n" + s).encode("utf-16-le")).decode()
    cid = p.run_command(sh, "powershell", ["-NoProfile", "-NonInteractive", "-EncodedCommand", enc])
    out, err, rc = p.get_command_output(sh, cid)
    p.cleanup_command(sh, cid)
    o = out.decode("utf-8", "replace")
    if show:
        print(o, flush=True)
    if rc != 0:
        print(f"[exit {rc}] {err.decode('utf-8', 'replace')[-500:]}")
    return o


def upload(p, sh, rel):
    data = base64.b64encode((REPO / rel).read_bytes()).decode()
    win = "C:\\gold-ai-trader\\" + rel.replace("/", "\\")
    run(p, sh, f"Set-Content '{win}.b64' '' -NoNewline; Remove-Item '{win}.new' -ErrorAction SilentlyContinue", show=False)
    for i in range(0, len(data), 1500):
        run(p, sh, f"[IO.File]::AppendAllText('{win}.b64', '{data[i:i + 1500]}')", show=False)
    o = run(p, sh, f"$b=[Convert]::FromBase64String([IO.File]::ReadAllText('{win}.b64')); [IO.File]::WriteAllBytes('{win}.new', $b);"
                   f" Remove-Item '{win}.b64'; (Get-FileHash '{win}.new').Hash", show=False).strip()
    if o != hashlib.sha256((REPO / rel).read_bytes()).hexdigest().upper():
        sys.exit(f"upload of {rel} corrupted -- nothing installed")
    print(f"uploaded {rel} (hash ok)")


pw = os.getenv("VPS_PW") or sys.exit("set VPS_PW")
# refuse if the local live_multi.py is not patched -- we would push the wrong file
if "BOT1_KILL" not in (REPO / "execution/live_multi.py").read_text(encoding="utf-8"):
    sys.exit("local execution/live_multi.py is NOT patched -- run: git apply bot1_switch.patch  (then re-run this)")
p = Protocol(endpoint="http://160.250.204.196:55985/wsman", transport="ntlm", username="Administrator", password=pw,
             operation_timeout_sec=3600, read_timeout_sec=3700)
sh = p.open_shell()
try:
    if "IDENTITY OK" not in run(p, sh, CHECK):
        sys.exit("NOT the FundedNext machine -- nothing changed.")
    if MODE == "--status":
        run(p, sh, STATUS)
    elif MODE == "--deploy":
        for f in FILES:
            upload(p, sh, f)
        run(p, sh, INSTALL)
        run(p, sh, RESTART)
finally:
    p.close_shell(sh)
