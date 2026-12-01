@echo off
cd /d "%~dp0.."
if not exist .venv (
  py -m venv .venv || goto :error
)
.venv\Scripts\python.exe -m pip install --upgrade pip || goto :error
.venv\Scripts\python.exe -m pip install -r requirements.txt || goto :error
.venv\Scripts\python.exe -c "import django, rest_framework, psycopg; print('django', django.get_version()); print('drf', rest_framework.VERSION); print('psycopg', psycopg.__version__)" || goto :error
echo BOOTSTRAP_OK
exit /b 0
:error
echo BOOTSTRAP_FAILED
exit /b 1
