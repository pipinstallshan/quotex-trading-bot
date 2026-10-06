@echo off
title QX Miss Watcher (silent = healthy) - KEEP OPEN
cd /d "%~dp0"
:loop
powershell -NoProfile -Command "python -u qx_watch.py 2>&1 | Tee-Object -FilePath state\watch.log -Append"
echo.
echo ==== watcher exited, restarting in 30s ====
timeout /t 30 /nobreak
goto loop
