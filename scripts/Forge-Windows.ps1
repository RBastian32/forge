# Windows desktop entry point for an existing WSL2 Ubuntu distribution.
$ErrorActionPreference = "Stop"
$root = (Resolve-Path (Join-Path $PSScriptRoot "..")).Path
if (!(Get-Command wsl.exe -ErrorAction SilentlyContinue)) {
    throw "Install WSL2 with Ubuntu first."
}
# Keep the Linux virtualenv off the Windows mount, separate from any Windows venv.
$bootstrap = @'
set -eu
export PATH="$HOME/.local/bin:$PATH"
if ! command -v uv >/dev/null; then
  echo "Install uv inside WSL, then start Forge again." >&2
  exit 1
fi
venv="$HOME/.local/share/forge/venv"
UV_PROJECT_ENVIRONMENT="$venv" uv sync --frozen --extra visual --no-dev
cd "$HOME"
export PATH="$venv/bin:$PATH"
exec "$venv/bin/forge" app --no-open --port 0
'@
$opened = $false
$bootstrap.Replace("`r","") | wsl.exe --cd $root --exec bash -s | ForEach-Object {
    Write-Host $_
    if (!$opened -and $_ -match '^forge app: (http://127\.0\.0\.1:[0-9]+/(?:#gallery)?) ') {
        Start-Process $Matches[1]
        $opened = $true
    }
}
if ($LASTEXITCODE -ne 0) { throw "Forge stopped in WSL. Check the message above." }
