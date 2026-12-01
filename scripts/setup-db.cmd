@echo off
cd /d "%~dp0.."
.venv\Scripts\python.exe manage.py makemigrations || goto :error
.venv\Scripts\python.exe manage.py migrate || goto :error
.venv\Scripts\python.exe manage.py seed_demo --reset || goto :error
echo READY
exit /b 0
:error
echo SETUP_FAILED
exit /b 1
