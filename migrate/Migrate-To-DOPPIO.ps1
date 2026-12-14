# Prepare a copied VID tree on DOPPIO.
# Double-click RUN_ON_DOPPIO.cmd for a read-only check.
# Apply changes from this folder:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\Migrate-To-DOPPIO.ps1 -Apply
# Also create the Python environments:
#   powershell -NoProfile -ExecutionPolicy Bypass -File .\Migrate-To-DOPPIO.ps1 -Apply -InstallEnvs

param(
    [string]$VidRoot = "",
    [string]$VoiceRoot = "",
    [string]$OldRoot = "F:\VID",
    [switch]$Apply,
    [switch]$InstallEnvs,
    [switch]$DownloadModels,
    [switch]$DryRun,
    [switch]$ForceVenv
)

$ErrorActionPreference = "Stop"
$Here = Split-Path -Parent $MyInvocation.MyCommand.Path

if (-not (Get-Command py -ErrorAction SilentlyContinue)) {
    throw "The Python launcher 'py' is not installed. Install Python 3.11.9 and Python 3.12.10 and enable the py launcher."
}

$Launcher = $null
foreach ($Spec in @("-3.11", "-3.12", "-3")) {
    & py $Spec -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 11) else 1)"
    if ($LASTEXITCODE -eq 0) {
        $Launcher = $Spec
        break
    }
}
if (-not $Launcher) {
    throw "Python 3.11 or newer was not found. Install Python 3.11.9 (VID and VoxCPM2) and Python 3.12.10 (Qwen3-TTS). Do not use Python 3.14 for these environments."
}

$Arguments = @($Launcher, (Join-Path $Here "migrate_app.py"), "--old-root", $OldRoot)
if ($VidRoot) { $Arguments += @("--vid-root", $VidRoot) }
if ($VoiceRoot) { $Arguments += @("--voice-root", $VoiceRoot) }
if ($Apply) { $Arguments += "--apply" }
if ($InstallEnvs) { $Arguments += "--install-envs" }
if ($DownloadModels) { $Arguments += "--download-models" }
if ($DryRun) { $Arguments += "--dry-run" }
if ($ForceVenv) { $Arguments += "--force-venv" }

& py @Arguments
exit $LASTEXITCODE
