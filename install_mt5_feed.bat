@echo off
REM Auto-sync: at logon and every 2 minutes, make sure the hidden read-only MT5 feed is running.
REM The feed waits for MT5, so opening MT5 at any time starts the sync within ~2 minutes. Remove: uninstall_mt5_feed.bat
set "TASK=TraderDashboardFeed"
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\trader-dashboard-feed.bat" 2>nul
schtasks /Create /F /TN "%TASK%" /SC MINUTE /MO 2 /TR "wscript.exe \"%~dp0start_mt5_feed_hidden.vbs\"" >nul
if errorlevel 1 (echo Could not create the task. & exit /b 1)
schtasks /Create /F /TN "%TASK%-logon" /SC ONLOGON /TR "wscript.exe \"%~dp0start_mt5_feed_hidden.vbs\"" >nul
echo Installed. The feed now starts by itself whenever MT5 is open.
wscript.exe "%~dp0start_mt5_feed_hidden.vbs"
