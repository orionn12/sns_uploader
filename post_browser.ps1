[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][string]$JobId,
    [ValidateSet('x','tiktok')][string]$Platform = 'x',
    [ValidateSet('claude','codex')][string]$Route = 'claude',
    [switch]$Execute,
    [switch]$EnableBrowserAutomation,
    [string]$AutomationReference,
    [ValidateRange(60,1800)][int]$TimeoutSeconds = 600
)
# Optional full-automation route (設計書 4-4). Without all three of -Execute,
# -EnableBrowserAutomation and -AutomationReference this only performs a dry run.
$ErrorActionPreference = 'Stop'
$commandArgs = @((Join-Path $PSScriptRoot 'browser_publish.py'), '--job', $JobId,
                 '--platform', $Platform, '--route', $Route, '--timeout', $TimeoutSeconds)
if ($Execute) { $commandArgs += '--execute' }
if ($EnableBrowserAutomation) { $commandArgs += '--enable-browser-automation' }
if ($AutomationReference) { $commandArgs += @('--automation-reference', $AutomationReference) }
& python @commandArgs
exit $LASTEXITCODE
