@echo off
cd /d "%~dp0"
if not exist .venv (
  py -3 -m venv .venv
  .venv\Scripts\pip install -q -r requirements.txt
)
if not exist config.toml copy config.example.toml config.toml
.venv\Scripts\python -m dropsfarmer %*
pause
