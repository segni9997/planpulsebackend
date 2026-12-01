# Bootstrap the Hadaf API: create a virtualenv and install dependencies.
$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

if (-not (Test-Path '.venv')) {
    py -m venv .venv
}

& .\.venv\Scripts\python.exe -m pip install --quiet --upgrade pip
& .\.venv\Scripts\python.exe -m pip install --quiet -r requirements.txt
& .\.venv\Scripts\python.exe -c "import django, rest_framework, psycopg; print('django', django.get_version()); print('drf', rest_framework.VERSION); print('psycopg', psycopg.__version__)"
