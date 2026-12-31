<#
.SYNOPSIS
  Loads D:\KPMG\NL2SQL\NL2SQL\.env into process environment and prints/validates
  synchronized startup configuration for Java (:8080) and Python (:8000) services.
#>
param(
    [string]$EnvFile = (Join-Path (Split-Path $PSScriptRoot -Parent) ".env")
)

if (-not (Test-Path $EnvFile)) {
    throw "Missing .env file at $EnvFile"
}

Get-Content $EnvFile | ForEach-Object {
    if ($_ -match "^\s*([^#=\s]+)\s*=\s*(.*)\s*$") {
        [Environment]::SetEnvironmentVariable($matches[1], $matches[2], "Process")
    }
}

if (-not $env:NL2SQL_APPROVAL_SIGNING_SECRET -or $env:NL2SQL_APPROVAL_SIGNING_SECRET.Length -lt 16) {
    throw "NL2SQL_APPROVAL_SIGNING_SECRET must be set (>= 16 chars) in $EnvFile"
}
if (-not $env:NL2SQL_METADATA_SERVICE_TOKEN) {
    throw "NL2SQL_METADATA_SERVICE_TOKEN must be set in $EnvFile"
}

if (-not $env:METADATA_DB_URL) { $env:METADATA_DB_URL = "jdbc:postgresql://localhost:5432/nl2sql_app" }
if (-not $env:METADATA_DB_USERNAME) { $env:METADATA_DB_USERNAME = "postgres" }
if (-not $env:TARGET_DB_URL) { $env:TARGET_DB_URL = "jdbc:postgresql://localhost:5432/bankcorp" }
if (-not $env:TARGET_DB_USERNAME) { $env:TARGET_DB_USERNAME = "nl2sql_reader" }

Write-Output "Environment synchronized from $EnvFile (secrets loaded into current PowerShell session)."
Write-Output "  METADATA_DB_URL=$env:METADATA_DB_URL"
Write-Output "  TARGET_DB_URL=$env:TARGET_DB_URL (user=$env:TARGET_DB_USERNAME)"
Write-Output "  NL2SQL_METADATA_SERVICE_URL=$env:NL2SQL_METADATA_SERVICE_URL"
