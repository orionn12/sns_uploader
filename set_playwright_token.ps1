# Saves the Playwright Extension token to the DPAPI vault (設計書 7-2) so the Codex browser
# route connects without the extension's per-run Connect page. The token is read without echo,
# passed to Python only on stdin, and never printed, logged or written to a file.
$ErrorActionPreference = 'Stop'
Write-Host 'Playwright拡張のトークンを貼り付けて Enter を押してください（画面には表示されません）。'
Write-Host '「PLAYWRIGHT_MCP_EXTENSION_TOKEN=…」の形のまま貼っても大丈夫です。'
$secure = Read-Host -AsSecureString 'トークン'
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try {
    $token = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr).Trim()
} finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr)
}
$token = $token -replace '^\s*(set\s+|\$env:)?PLAYWRIGHT_MCP_EXTENSION_TOKEN\s*=\s*', ''
$token = $token.Trim('"', "'", ' ')
if ($token -notmatch '^[A-Za-z0-9_-]{16,256}$') {
    Write-Host 'トークンの形が正しくありません。保存していません。' -ForegroundColor Red
} else {
    @{ token = $token } | ConvertTo-Json -Compress |
        & python (Join-Path $PSScriptRoot 'uploader.py') configure --provider playwright_extension | Out-Null
    if ($LASTEXITCODE -eq 0) {
        Write-Host '保存しました（このPCの保護された場所）。' -ForegroundColor Green
    } else {
        Write-Host '保存に失敗しました。' -ForegroundColor Red
    }
}
$token = $null
Read-Host 'Enter で閉じます' | Out-Null
