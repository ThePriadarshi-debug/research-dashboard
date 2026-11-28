@echo off
rem Double-click on Windows to start the dashboard.
cd /d "%~dp0"
if not exist .venv (
  echo First run: setting up Python environment...
  py -m venv .venv || python -m venv .venv
  .venv\Scripts\python -m pip install -q -r requirements.txt
)
.venv\Scripts\python app.py serve
pause
