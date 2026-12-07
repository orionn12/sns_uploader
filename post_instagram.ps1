[CmdletBinding()]
param([Parameter(Mandatory=$true)][string]$JobId, [switch]$Execute)
$ErrorActionPreference = 'Stop'
$commandArgs = @((Join-Path $PSScriptRoot 'uploader.py'), 'publish', '--platform', 'instagram', '--job', $JobId)
if ($Execute) { $commandArgs += '--execute' }
& python @commandArgs
exit $LASTEXITCODE
