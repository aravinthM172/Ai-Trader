@echo off
REM Start the hidden MT5 feed with Windows (adds one file to your Startup folder). Remove: uninstall_mt5_feed.bat
set "LINK=%APPDATA%\Microsoft\Windows\Start Menu\Programs\Startup\trader-dashboard-feed.bat"
> "%LINK%" echo @echo off
>> "%LINK%" echo call "%~dp0start_mt5_feed.bat"
echo Installed: %LINK%
