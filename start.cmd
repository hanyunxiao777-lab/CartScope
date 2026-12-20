@echo off
title CartScope
setlocal
cd /d "%~dp0"
if not exist config.ini (
  copy /-Y config.example.ini config.ini >nul || goto :error
)
if not exist .venv\Scripts\python.exe (
  python -m venv .venv || goto :error
)
.venv\Scripts\python.exe -c "import fastapi,langgraph,sqlalchemy,openpyxl,sqlglot" 2>nul
if errorlevel 1 (
  .venv\Scripts\python.exe -m pip install -r requirements.txt || goto :error
)
if not exist src\frontend\node_modules\vue\dist\vue.global.prod.js (
  call npm.cmd --prefix src/frontend ci --omit=dev --ignore-scripts --no-audit --no-fund || goto :error
)
.venv\Scripts\python.exe run.py --open-browser
if errorlevel 1 goto :error
exit /b 0
:error
echo Startup failed. See README.md.
pause
exit /b 1
