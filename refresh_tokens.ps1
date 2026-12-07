[CmdletBinding()]
param([switch]$Execute)
$ErrorActionPreference = 'Stop'
$commandArgs = @((Join-Path $PSScriptRoot 'uploader.py'), 'refresh')
if ($Execute) { $commandArgs += '--execute' }
& python @commandArgs
exit $LASTEXITCODE
