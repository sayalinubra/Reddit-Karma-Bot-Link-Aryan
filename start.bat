@echo off
rem Runs Reddit Radar in this window (Ctrl+C to stop) and opens the dashboard.
cd /d "%~dp0"
start "" http://localhost:8000
python run.py
