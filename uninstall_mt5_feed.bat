@echo off
REM Remove the hidden MT5 feed from Windows startup and stop it now.
del "%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\trader-dashboard-feed.bat" 2>nul
call "%~dp0stop_mt5_feed.bat"
