@echo off
REM Remove the goldfeed:// link used by the website's Start button.
reg delete "HKCU\Software\Classes\goldfeed" /f
pause
