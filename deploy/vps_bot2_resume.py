"""Resume Bot 2 on the FundedNext VPS: clear its soft kill switch (state/BOT2_KILL_SWITCH) so the swing loop
can place orders again (owner 2026-10-27).  Identity-gated to the FundedNext machine.  The loop is already
running and evaluating -- this only removes the order-send block; it does NOT flatten or open anything itself,
but Bot 2 WILL act on the next valid signal (W_HK50 has one queued right now).

  (default)  remove the kill file + confirm kill cleared
  --status   just show the current kill / mode without changing anything
To pause again: dashboard Bot 2 Stop button (re-creates the file), or vps_bot2.py --stop (disables the task).
Run:  VPS_PW=... python deploy/vps_bot2_resume.py
"""
import base64
import os
import sys

from winrm.protocol import Protocol

STATUS_ONLY = "--status" in sys.argv[1:]

CHECK = r"""
Set-Location C:\gold-ai-trader
$env_ = Get-Content .env -Raw
$s = Get-Content reports\swing_bot_status.json -Raw -ErrorAction SilentlyContinue | ConvertFrom-Json
'computer: ' + $env:COMPUTERNAME + ' | equity: ' + $s.equity
'kill now: ' + (Test-Path state\BOT2_KILL_SWITCH) + ' | mode ' + $s.mode + ' | task ' + (Get-ScheduledTask -TaskName 'GoldAI Swing Bot' -ErrorAction SilentlyContinue).State
if (($env_ -match '(?m)^PROP_CHALLENGE=fundednext_2step') -and ([double]$s.equity -gt 10000)) { 'IDENTITY OK' } else { 'IDENTITY WRONG' }
"""

RESUME = r"""
Set-Location C:\gold-ai-trader
if (Test-Path state\BOT2_KILL_SWITCH) {
  $f = Get-Item state\BOT2_KILL_SWITCH
  'removing BOT2_KILL_SWITCH (created ' + $f.CreationTimeUtc + ')'
  Remove-Item state\BOT2_KILL_SWITCH -Force
} else { 'no BOT2_KILL_SWITCH file -- Bot 2 was not soft-paused' }
'waiting 70 s for the next swing cycle'
Start-Sleep 70
$s = Get-Content reports\swing_bot_status.json -Raw | ConvertFrom-Json
'AFTER: kill_switch_active ' + $s.kill_switch_active + ' | mode ' + $s.mode + ' | equity ' + $s.equity + ' | open ' + @($s.open_positions).Count
'blocked components now:'
$s.entries.PSObject.Properties | Where-Object { $_.Value -match 'blocked' } | ForEach-Object { '  ' + $_.Name + ': ' + $_.Value }
if ($s.kill_switch_active) { 'STILL KILLED (shared kill switch may be on -- check Bot 1)' } else { 'BOT 2 LIVE -- order-send unblocked' }
"""


def run(p, sh, s):
    enc = base64.b64encode(("$ProgressPreference='SilentlyContinue'\n" + s).encode("utf-16-le")).decode()
    cid = p.run_command(sh, "powershell", ["-NoProfile", "-NonInteractive", "-EncodedCommand", enc])
    out, err, rc = p.get_command_output(sh, cid)
    p.cleanup_command(sh, cid)
    o = out.decode("utf-8", "replace")
    print(o, flush=True)
    if rc != 0:
        print(f"[exit {rc}] {err.decode('utf-8', 'replace')[-400:]}")
    return o


pw = os.getenv("VPS_PW") or sys.exit("set VPS_PW")
p = Protocol(endpoint="http://160.250.204.196:55985/wsman", transport="ntlm", username="Administrator", password=pw,
             operation_timeout_sec=300, read_timeout_sec=360)
sh = p.open_shell()
try:
    if "IDENTITY OK" not in run(p, sh, CHECK):
        sys.exit("NOT the FundedNext machine -- nothing changed.")
    if not STATUS_ONLY:
        run(p, sh, RESUME)
finally:
    p.close_shell(sh)
