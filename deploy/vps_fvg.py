"""Deploy the fair-value-gap entry filter to Bot 1 on the FundedNext VPS (owner 2026-10-27).

Uploads the patched execution/live_multi.py and the new strategy/fvg_filter.py (hash-verified), sets
MULTI_FVG_SYMBOLS, and restarts the trader / watchdog / publisher OUTSIDE the entry window (minute 16-55), with open
positions and MT5 untouched.  Identity-gated to the FundedNext machine.  Backups *.bak.before-fvg and .env.bak.<time>.

  --deploy   apply it (MULTI_FVG_SYMBOLS=BTCUSD,ETHUSD,USDJPY,XAUUSD)
  --off      set MULTI_FVG_SYMBOLS= (empty) to turn the filter off again (code stays; restart)
  --status   show the live env + trader status
Run:  VPS_PW=... python deploy/vps_fvg.py --deploy
Rollback: --off, or copy the .bak.before-fvg files back and restart.
"""
import base64
import hashlib
import os
import sys

from winrm.protocol import Protocol

REPO = __import__("pathlib").Path(__file__).resolve().parents[1]
FILES = ["execution/live_multi.py", "strategy/fvg_filter.py"]
FVG = "BTCUSD,ETHUSD,USDJPY,XAUUSD"
MODE = next((a for a in sys.argv[1:] if a in ("--deploy", "--off", "--status")), None)
if MODE is None:
    sys.exit(__doc__)

CHECK = r"""
Set-Location C:\gold-ai-trader
$env_ = Get-Content .env -Raw
$st = Get-Content reports\multi_live_status.json -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
'computer: ' + $env:COMPUTERNAME + ' | balance: ' + $st.balance + ' at ' + $st.generated_utc
'fvg env: ' + (($env_ -split "`n" | Where-Object { $_ -match '^MULTI_FVG_SYMBOLS=' }) -join '')
if (($env_ -match '(?m)^PROP_CHALLENGE=fundednext_2step') -and ([double]$st.balance -gt 10000)) { 'IDENTITY OK' } else { 'IDENTITY WRONG' }
"""

SETENV = r"""
Set-Location C:\gold-ai-trader
Copy-Item .env ('.env.bak.' + (Get-Date -Format yyyyMMddHHmmss))
$l = @(Get-Content .env | Where-Object { $_ -notmatch '^MULTI_FVG_SYMBOLS=' }) + 'MULTI_FVG_SYMBOLS=__VAL__'
Set-Content .env $l
'env: ' + (Get-Content .env | Where-Object { $_ -match '^MULTI_FVG_SYMBOLS=' })
"""

INSTALL = r"""
Set-Location C:\gold-ai-trader
foreach ($f in @('execution\live_multi.py', 'strategy\fvg_filter.py')) {
  if (Test-Path "$f.new") {
    if ((Test-Path $f) -and -not (Test-Path "$f.bak.before-fvg")) { Copy-Item $f "$f.bak.before-fvg" }
    if (Test-Path $f) { Copy-Item $f ("$f.bak." + (Get-Date -Format yyyyMMddHHmmss)) }
    Move-Item "$f.new" $f -Force; 'installed ' + $f
  }
}
"""

RESTART = r"""
Set-Location C:\gold-ai-trader
$m = (Get-Date).ToUniversalTime().Minute
while ($m -lt 16 -or $m -gt 55) { 'minute ' + $m + ' inside the entry window -- waiting'; Start-Sleep 60; $m = (Get-Date).ToUniversalTime().Minute }
& .\venv\Scripts\python.exe -c "import ast; ast.parse(open(r'execution\live_multi.py').read()); import strategy.fvg_filter; print('import ok')"
$t0 = (Get-Date).ToUniversalTime()
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'execution\.live_multi|tools\.watchdog|dashboard\.publisher' } |
  ForEach-Object { 'stopping ' + $_.ProcessId; Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }
'waiting 120 s for the loops to restart'; Start-Sleep 120
$st = Get-Content reports\multi_live_status.json -Raw | ConvertFrom-Json
'status: ' + $st.generated_utc + ' | mode ' + $st.mode + ' | kill ' + $st.kill_switch_active
if ([datetime]::Parse($st.generated_utc).ToUniversalTime() -gt $t0) { 'STATUS FRESH' } else { 'STATUS OLD' }
$log = Get-ChildItem logs\multi_live*.log | Sort-Object LastWriteTime | Select-Object -Last 1
if ($log) { Get-Content $log.FullName -Tail 6 }
"""

STATUS = r"""
Set-Location C:\gold-ai-trader
'fvg env: ' + (Get-Content .env | Where-Object { $_ -match '^MULTI_FVG_SYMBOLS=' })
Get-CimInstance Win32_Process | Where-Object { $_.Name -match 'python' -and $_.CommandLine -match 'execution\.live_multi' } |
  ForEach-Object { 'proc ' + $_.ProcessId + ' started ' + $_.CreationDate.ToUniversalTime().ToString('MM-dd HH:mm') }
$st = Get-Content reports\multi_live_status.json -Raw | ConvertFrom-Json
'status ' + $st.generated_utc + ' | mode ' + $st.mode + ' | kill ' + $st.kill_switch_active + ' | balance ' + $st.balance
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
        print(f"[exit {rc}] {err.decode('utf-8', 'replace')[-600:]}")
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
p = Protocol(endpoint="http://160.250.204.196:55985/wsman", transport="ntlm", username="Administrator", password=pw,
             operation_timeout_sec=3600, read_timeout_sec=3700)
sh = p.open_shell()
try:
    if "IDENTITY OK" not in run(p, sh, CHECK):
        sys.exit("NOT the FundedNext machine -- nothing changed.")
    if MODE == "--status":
        run(p, sh, STATUS)
    elif MODE == "--off":
        run(p, sh, SETENV.replace("__VAL__", ""))
        run(p, sh, RESTART)
    elif MODE == "--deploy":
        for f in FILES:
            upload(p, sh, f)
        run(p, sh, INSTALL)
        run(p, sh, SETENV.replace("__VAL__", FVG))
        run(p, sh, RESTART)
finally:
    p.close_shell(sh)
