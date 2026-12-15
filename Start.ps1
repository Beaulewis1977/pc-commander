param(
    [Parameter(Mandatory, Position=0)]
    [ValidateSet('Setup', 'ChatGPT', 'Claude', 'NewClaudeKey', 'PairGemini', 'UseAllLocalDrives', 'UseSharedFolder')]
    [string]$Mode,
    [string]$TunnelId,
    [string]$SharedFolder,
    [string]$PublicUrl
)

$ErrorActionPreference = 'Stop'
Set-Location -LiteralPath $PSScriptRoot

function Get-OpenAITunnelClient {
    $clientPath = Join-Path $PSScriptRoot 'private\openai\tunnel-client.exe'
    if (Test-Path -LiteralPath $clientPath -PathType Leaf) { return $clientPath }

    $architecture = [System.Runtime.InteropServices.RuntimeInformation]::OSArchitecture.ToString()
    $architecture = switch ($architecture) {
        'X64' { 'amd64' }
        'Arm64' { 'arm64' }
        default { throw "OpenAI does not publish a Windows binary for $architecture." }
    }
    $release = Invoke-RestMethod -Uri 'https://api.github.com/repos/openai/tunnel-client/releases/latest'
    $asset = $release.assets | Where-Object { $_.name -match "^tunnel-client-v[\d.]+-windows-$architecture\.zip$" }
    if (@($asset).Count -ne 1 -or $asset.digest -notmatch '^sha256:([a-f0-9]{64})$') {
        throw 'Could not identify a checksummed Windows binary in the official OpenAI release.'
    }
    $expectedHash = $Matches[1]
    $target = Split-Path -Parent $clientPath
    New-Item -ItemType Directory -Path $target -Force | Out-Null
    $archive = Join-Path $target $asset.name
    Write-Host "Downloading OpenAI tunnel-client $($release.tag_name)."
    Invoke-WebRequest -UseBasicParsing -Uri $asset.browser_download_url -OutFile $archive
    if ((Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash -ne $expectedHash) {
        throw 'The download did not match the official release checksum.'
    }

    $extract = Join-Path $target 'release'
    Expand-Archive -LiteralPath $archive -DestinationPath $extract -Force
    $binary = Get-ChildItem -LiteralPath $extract -Recurse -Filter 'tunnel-client.exe' -File
    if (@($binary).Count -ne 1) { throw 'The OpenAI archive has an unexpected layout.' }
    Copy-Item -LiteralPath $binary.FullName -Destination $clientPath
    return $clientPath
}

$python = Join-Path $PSScriptRoot '.venv\Scripts\python.exe'
if ($Mode -eq 'Setup') {
    if (-not (Get-Command uv -ErrorAction SilentlyContinue)) {
        throw 'Install uv from https://docs.astral.sh/uv/getting-started/installation/ and reopen PowerShell.'
    }
    if (-not (Get-Command npm.cmd -ErrorAction SilentlyContinue) -or
        -not (Get-Command node.exe -ErrorAction SilentlyContinue)) {
        throw 'Install Node.js 22.12 or newer from https://nodejs.org/ and reopen PowerShell.'
    }
    $nodeVersion = & node.exe -p 'process.versions.node'
    if ($LASTEXITCODE -ne 0 -or [version]$nodeVersion -lt [version]'22.12.0') {
        throw 'Node.js 22.12 or newer is required. Check node.exe on PATH before setup.'
    }
    npm.cmd ci --ignore-scripts --no-audit --no-fund
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    uv sync --python 3.12 --locked --no-dev
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    & $python -I bridge.py init
    if ($LASTEXITCODE -ne 0) { exit $LASTEXITCODE }
    Write-Host "Ready. The chat file tools start in $PSScriptRoot\shared."
    Write-Host 'For a fresh standalone connection check, run .\.venv\Scripts\python.exe -I client_setup.py --check'
    exit 0
}
if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or -not (Test-Path 'shared' -PathType Container)) {
    throw 'Run Start.ps1 Setup first.'
}

$savedFolder = $env:PC_MCP_SHARED_FOLDER
try {
    if ($SharedFolder) { $env:PC_MCP_SHARED_FOLDER = $SharedFolder }
    switch ($Mode) {
        'NewClaudeKey' { & $python -I bridge.py new-claude-key }
        'PairGemini' { & $python -I bridge.py pair-gemini }
        'UseAllLocalDrives' { & $python -I bridge.py all-local-drives }
        'UseSharedFolder' { & $python -I bridge.py shared-folder-only }
        'Claude' {
            if ($PublicUrl) { & $python -I bridge.py claude --public-url $PublicUrl }
            else { & $python -I bridge.py claude }
        }
        'ChatGPT' {
            $tunnelClient = Get-OpenAITunnelClient
            if (-not $TunnelId) { $TunnelId = Read-Host 'OpenAI tunnel ID' }
            if ($TunnelId -notmatch '^tunnel_[a-zA-Z0-9]+$') { throw 'Enter a valid OpenAI tunnel ID.' }

            $controlDir = Join-Path $PSScriptRoot 'private\control'
            New-Item -ItemType Directory -Path $controlDir -Force | Out-Null
            if (Test-Path -LiteralPath (Join-Path $controlDir 'emergency')) { throw 'Emergency disconnect is active.' }
            $lock = [IO.File]::Open((Join-Path $controlDir 'tunnel.lock'), 'OpenOrCreate', 'ReadWrite', 'None')
            $savedKey = $env:CONTROL_PLANE_API_KEY
            try {
                if (-not $savedKey) {
                    $enteredKey = Read-Host 'Restricted OpenAI tunnel runtime key' -AsSecureString
                    $env:CONTROL_PLANE_API_KEY = [System.Net.NetworkCredential]::new('', $enteredKey).Password
                    if (-not $env:CONTROL_PLANE_API_KEY) { throw 'A tunnel runtime key is required.' }
                }
                $healthFile = Join-Path $PSScriptRoot 'private\chatgpt-health-url.txt'
                & $tunnelClient run --control-plane.tunnel-id $TunnelId --control-plane.api-key 'env:CONTROL_PLANE_API_KEY' --mcp.command './.venv/Scripts/python.exe -I -u bridge.py stdio --client chatgpt' --health.listen-addr '127.0.0.1:0' --health.url-file $healthFile
            }
            finally { $env:CONTROL_PLANE_API_KEY = $savedKey; $lock.Dispose() }
        }
    }
}
finally { $env:PC_MCP_SHARED_FOLDER = $savedFolder }
exit $LASTEXITCODE
