@echo off
title QX Mirror (places what the paper bot opens) - KEEP OPEN
cd /d "%~dp0"
:loop
powershell -NoProfile -Command "python -u qx_mirror.py 2>&1 | Tee-Object -FilePath state\mirror.log"
echo.
echo ==== mirror exited, restarting in 30s ====
timeout /t 30 /nobreak
goto loop
