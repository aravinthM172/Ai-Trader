@echo off
cd /d "%~dp0"
start "" venv\Scripts\pythonw.exe tools\mt5_widget.py --publish
