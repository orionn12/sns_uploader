# Saves the YouTube OAuth client and the target channel to the DPAPI vault (設計書 7-1/7-2), then
# optionally opens the Google consent page. The client secret is read without echo and passed
# to Python only on stdin; nothing secret is printed, logged or written to a file.
$ErrorActionPreference = 'Stop'
$uploader = Join-Path $PSScriptRoot 'uploader.py'
Write-Host 'YouTube の設定を保存します（設計書 7-1 の手順で作った「デスクトップ アプリ」の OAuth クライアント）。'
$clientId = (Read-Host 'クライアント ID（…apps.googleusercontent.com）').Trim()
$secure = Read-Host -AsSecureString 'クライアント シークレット（画面には表示されません）'
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $secret = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr).Trim() } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
$channel = (Read-Host '投稿先チャンネルの ID（UC で始まる24文字。youtube.com/account_advanced に表示）').Trim()
$ok = $true
if ($clientId -notmatch '^[0-9A-Za-z_-]+\.apps\.googleusercontent\.com$') { Write-Host 'クライアント ID の形が違います。' -ForegroundColor Red; $ok = $false }
if ($secret -notmatch '^[0-9A-Za-z_-]{10,128}$') { Write-Host 'クライアント シークレットの形が違います。' -ForegroundColor Red; $ok = $false }
if ($channel -notmatch '^UC[0-9A-Za-z_-]{22}$') { Write-Host 'チャンネル ID の形が違います。' -ForegroundColor Red; $ok = $false }
if ($ok) {
    @{ client_id = $clientId; client_secret = $secret; account = $channel } | ConvertTo-Json -Compress |
        & python $uploader configure --provider youtube | Out-Null
    $secret = $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host '保存に失敗しました。' -ForegroundColor Red
    } else {
        Write-Host '保存しました。' -ForegroundColor Green
        if ((Read-Host '今すぐ Google の許可画面を開きますか？ (y/n)') -eq 'y') {
            Write-Host 'Chrome で、投稿先チャンネルの Google アカウントでログインし「許可」を押してください（3分以内）。'
            & python $uploader connect --provider youtube
            if ($LASTEXITCODE -eq 0) { Write-Host '接続できました。投稿はしていません。' -ForegroundColor Green }
            else { Write-Host '接続できませんでした。上の表示を Claude に伝えてください。' -ForegroundColor Red }
        }
    }
} else {
    Write-Host '保存していません。' -ForegroundColor Red
}
$secret = $null
Read-Host 'Enter で閉じます' | Out-Null
