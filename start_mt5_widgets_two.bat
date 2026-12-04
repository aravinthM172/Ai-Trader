@echo off
REM Two widgets, one per MT5 terminal (read-only attach; never starts MT5, only follows a terminal that is already open).
cd /d "%~dp0"
start "" venv\Scripts\pythonw.exe tools\mt5_widget.py --terminal "C:\Program Files\MetaTrader 5\terminal64.exe" --name fundednext --publish
start "" venv\Scripts\pythonw.exe tools\mt5_widget.py --terminal "C:\Users\aravi\AppData\Roaming\MetaTrader 5\terminal64.exe" --name ftmo --publish
