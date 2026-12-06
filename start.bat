@echo off
cd /d "%~dp0"
set PY=%~dp0..\ofps\venv\Scripts\python.exe
if not exist "%PY%" set PY=%~dp0.venv\Scripts\python.exe
if not exist "%PY%" set PY=python
echo Using: %PY%
"%PY%" main.py
pause