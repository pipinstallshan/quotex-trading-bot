@echo off
title SUPERVISOR - keeps the trading bots running (KEEP OPEN)
cd /d "%~dp0"
:loop
python -u supervisor.py
if errorlevel 3 if not errorlevel 4 (
  echo Another supervisor is already running. This window can be closed.
  timeout /t 10
  exit /b
)
echo.
echo ==== supervisor exited, restarting in 15s ====
timeout /t 15 /nobreak
goto loop
