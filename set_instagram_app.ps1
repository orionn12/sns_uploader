# Saves the Instagram (Instagram Login) app and target account to the DPAPI vault (設計書 7-1/7-2),
# then optionally opens the Instagram consent page. The app secret is read without echo and passed
# to Python only on stdin. The callback is https://localhost:8443/callback with the local
# self-signed certificate in %LOCALAPPDATA%\sns_uploader\tls (never committed or uploaded).
$ErrorActionPreference = 'Stop'
$uploader = Join-Path $PSScriptRoot 'uploader.py'
$tls = Join-Path $env:LOCALAPPDATA 'sns_uploader\tls'
$cert = Join-Path $tls 'cert.pem'
$key = Join-Path $tls 'key.pem'
if (-not ((Test-Path $cert) -and (Test-Path $key))) {
    Write-Host "証明書がありません：$tls。Claude に作成を頼んでください（設計書 7-1）。" -ForegroundColor Red
    Read-Host 'Enter で閉じます' | Out-Null
    exit 1
}
Write-Host 'Instagram の設定を保存します（設計書 7-1 の手順で作った Meta アプリの「Instagram ログイン」）。'
Write-Host 'Meta 側の「有効な OAuth リダイレクト URI」には https://localhost:8443/callback を登録しておいてください。'
$clientId = (Read-Host 'Instagram アプリ ID（数字）').Trim()
$secure = Read-Host -AsSecureString 'Instagram アプリ シークレット（画面には表示されません）'
$ptr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
try { $secret = [Runtime.InteropServices.Marshal]::PtrToStringBSTR($ptr).Trim() } finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($ptr) }
$account = (Read-Host '投稿先 Instagram アカウントの ID（数字。Meta の画面でアカウントの横に出る番号）').Trim()
$username = (Read-Host '投稿先 Instagram のユーザーネーム（@ は付けない）').Trim().TrimStart('@')
$ok = $true
if ($clientId -notmatch '^\d{5,32}$') { Write-Host 'アプリ ID の形が違います。' -ForegroundColor Red; $ok = $false }
if ($secret -notmatch '^[0-9A-Za-z]{16,128}$') { Write-Host 'アプリ シークレットの形が違います。' -ForegroundColor Red; $ok = $false }
if ($account -notmatch '^\d{5,32}$') { Write-Host 'アカウント ID の形が違います。' -ForegroundColor Red; $ok = $false }
if ($username -notmatch '^[A-Za-z0-9._]{1,30}$') { Write-Host 'ユーザーネームの形が違います。' -ForegroundColor Red; $ok = $false }
if ($ok) {
    @{ client_id = $clientId; client_secret = $secret; account = $account; username = $username
       api_version = 'v26.0'; redirect_uri = 'https://localhost:8443/callback'
       tls_cert = $cert; tls_key = $key; approved_media_hosts = @('blog.studio-orionn.com') } |
        ConvertTo-Json -Compress | & python $uploader configure --provider instagram | Out-Null
    $secret = $null
    if ($LASTEXITCODE -ne 0) {
        Write-Host '保存に失敗しました。' -ForegroundColor Red
    } else {
        Write-Host '保存しました。' -ForegroundColor Green
        if ((Read-Host '今すぐ Instagram の許可画面を開きますか？ (y/n)') -eq 'y') {
            Write-Host 'Chrome で投稿先の Instagram にログインし「許可」を押してください（3分以内）。'
            Write-Host '最後に「この接続ではプライバシーが保護されません」と出たら、アドレス欄が https://localhost:8443/callback で始まることを確かめてから「詳細設定」→「localhost にアクセスする」で進んでください。ほかのアドレスなら進まないでください。'
            & python $uploader connect --provider instagram
            if ($LASTEXITCODE -eq 0) { Write-Host '接続できました。投稿はしていません。' -ForegroundColor Green }
            else { Write-Host '接続できませんでした。上の表示を Claude に伝えてください。' -ForegroundColor Red }
        }
    }
} else {
    Write-Host '保存していません。' -ForegroundColor Red
}
$secret = $null
Read-Host 'Enter で閉じます' | Out-Null
