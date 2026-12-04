@echo off
REM Hidden read-only feed: both MT5 terminals -> website. No windows. Never starts MT5; waits until each is open.
cd /d "%~dp0"
start "" venv\Scripts\pythonw.exe tools\mt5_feed.py --terminal "C:\Program Files\MetaTrader 5\terminal64.exe" --name fundednext
start "" venv\Scripts\pythonw.exe tools\mt5_feed.py --terminal "C:\Users\aravi\AppData\Roaming\MetaTrader 5\terminal64.exe" --name ftmo
