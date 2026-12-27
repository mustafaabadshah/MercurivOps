@echo off
powershell -NoProfile -ExecutionPolicy RemoteSigned -File "%~dp0scripts\start-local.ps1" -Stop
pause
