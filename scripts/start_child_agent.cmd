@echo off
cd /d "%~dp0.."
set "PYTHONPATH=%CD%\src"
".venv\Scripts\python.exe" -B -m lalc.child_agent
if errorlevel 1 pause
