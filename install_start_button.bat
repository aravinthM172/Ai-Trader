@echo off
REM Make the website's Start button work on this PC: registers the goldfeed:// link for your Windows user only.
REM The link can only run start_mt5_feed.bat (the read-only data feed); nothing from the link is passed on.
REM Remove: uninstall_start_button.bat
set "KEY=HKCU\Software\Classes\goldfeed"
reg add "%KEY%" /ve /d "URL:Trading data feed" /f >nul
reg add "%KEY%" /v "URL Protocol" /d "" /f >nul
reg add "%KEY%\shell\open\command" /ve /d "\"%~dp0venv\Scripts\pythonw.exe\" \"%~dp0tools\mt5_feed.py\" --launch" /f >nul
if errorlevel 1 (echo Could not register the link.) else (echo Done. Press Start on the website, then allow the browser to open it.)
pause
