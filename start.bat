@echo off
cd /d "%~dp0"
title DuoSpeaker
if not exist .venv\Scripts\python.exe (
  py -3.12 -m venv .venv && .venv\Scripts\python -m pip install -r requirements.txt || (pause & exit /b 1)
)
start "" .venv\Scripts\pythonw.exe duo.py %*
