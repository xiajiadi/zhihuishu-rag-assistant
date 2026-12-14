@echo off
setlocal
cd /d "%~dp0"
if not exist .venv\Scripts\python.exe (
  echo Please run setup.cmd first.
  pause
  exit /b 1
)
if not exist config.json copy config.example.json config.json >nul
if not exist resume.json copy resume.example.json resume.json >nul
.venv\Scripts\python.exe review_gui.py
pause
