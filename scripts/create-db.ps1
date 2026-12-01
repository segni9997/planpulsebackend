# Creates the `hadaf` role and database on an existing local PostgreSQL server,
# then runs migrations and seeds the demo workspace.
#
# Usage (from the backend folder):
#   powershell -ExecutionPolicy Bypass -File scripts\create-db.ps1
#
# You will be prompted for the password of a PostgreSQL superuser (usually
# `postgres`) — the one chosen when PostgreSQL was installed.

param(
    [string]$SuperUser = 'postgres',
    [string]$HostName = '127.0.0.1',
    [int]$Port = 5432,
    [string]$AppDb = 'hadaf',
    [string]$AppUser = 'hadaf',
    [string]$AppPassword = '1212'
)

$ErrorActionPreference = 'Stop'
Set-Location (Split-Path -Parent $PSScriptRoot)

$psql = Get-Command psql -ErrorAction SilentlyContinue
if (-not $psql) {
    $candidate = Get-ChildItem 'C:\Program Files\PostgreSQL\*\bin\psql.exe' -ErrorAction SilentlyContinue |
        Sort-Object FullName -Descending | Select-Object -First 1
    if (-not $candidate) { throw 'psql.exe not found. Add the PostgreSQL bin folder to PATH.' }
    $psql = $candidate.FullName
} else {
    $psql = $psql.Source
}

Write-Host "Using $psql"
$secure = Read-Host "Password for PostgreSQL superuser '$SuperUser'" -AsSecureString
$plain = [Runtime.InteropServices.Marshal]::PtrToStringAuto(
    [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure))

$sql = @"
DO `$`$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_roles WHERE rolname = '$AppUser') THEN
        CREATE ROLE $AppUser LOGIN PASSWORD '$AppPassword';
    ELSE
        ALTER ROLE $AppUser WITH LOGIN PASSWORD '$AppPassword';
    END IF;
END
`$`$;

SELECT 'CREATE DATABASE $AppDb OWNER $AppUser'
WHERE NOT EXISTS (SELECT 1 FROM pg_database WHERE datname = '$AppDb')\gexec

ALTER DATABASE $AppDb OWNER TO $AppUser;
"@

$sqlFile = Join-Path $env:TEMP 'hadaf-create-db.sql'
Set-Content -Path $sqlFile -Value $sql -Encoding UTF8

$previousPgPassword = $env:PGPASSWORD
$env:PGPASSWORD = $plain
try {
    & $psql -h $HostName -p $Port -U $SuperUser -d postgres -v ON_ERROR_STOP=1 -f $sqlFile
    if ($LASTEXITCODE -ne 0) { throw "psql exited with code $LASTEXITCODE" }
} finally {
    $env:PGPASSWORD = $previousPgPassword
    Remove-Item $sqlFile -ErrorAction SilentlyContinue
}

Write-Host "Role '$AppUser' and database '$AppDb' are ready on $HostName`:$Port."

if (-not (Test-Path '.env')) {
    Copy-Item '.env.example' '.env'
    Write-Host 'Created .env from .env.example.'
}

& .\.venv\Scripts\python.exe manage.py migrate
if ($LASTEXITCODE -ne 0) { throw 'migrate failed' }

& .\.venv\Scripts\python.exe manage.py seed_demo --reset
if ($LASTEXITCODE -ne 0) { throw 'seed_demo failed' }

Write-Host ''
Write-Host 'Done. Start the API with:'
Write-Host '  .\.venv\Scripts\python.exe manage.py runserver 8000'
