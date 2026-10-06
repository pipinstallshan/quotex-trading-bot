@echo off
rem Replaced by supervisor.bat, which starts and watches every bot.
rem Starting a bot directly risks a second copy, so this opens the supervisor
rem instead. It refuses to run twice, so double-clicking is always safe.
start "" "%~dp0supervisor.bat"
