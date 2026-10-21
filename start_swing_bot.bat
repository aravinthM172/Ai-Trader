@echo off
REM Bot 2 -- swing book (execution/swing_bot.py) -- keeps restarting if Python exits.  Runs beside start_live_multi.bat on
REM the same account with its own magic numbers.  Sends real orders ONLY if .env has BOT2_LIVE_TRADING=true AND
REM LIVE_TRADING=true AND the account type matches LIVE_ACCOUNT_MODE; state\KILL_SWITCH or state\BOT2_KILL_SWITCH stop entries.
cd /d "%~dp0"
:loop
venv\Scripts\python.exe -u -m execution.swing_bot --loop 60 >> logs\swing_console.log 2>&1
echo %date% %time% swing_bot exited (code %errorlevel%), restarting in 30s >> logs\swing_console.log
timeout /t 30 /nobreak > nul
goto loop
