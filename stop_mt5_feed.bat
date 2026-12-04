@echo off
REM Stop the hidden MT5 feed (it stops within a few seconds).
cd /d "%~dp0"
venv\Scripts\python.exe tools\mt5_feed.py --stop
