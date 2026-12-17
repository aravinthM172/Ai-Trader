@echo off
REM Remove the auto-sync tasks and stop the feed now.
schtasks /Delete /F /TN "TraderDashboardFeed" >nul 2>&1
schtasks /Delete /F /TN "TraderDashboardFeed-logon" >nul 2>&1
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\trader-dashboard-feed.bat" 2>nul
call "%~dp0stop_mt5_feed.bat"
