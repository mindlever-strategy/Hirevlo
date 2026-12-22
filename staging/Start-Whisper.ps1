$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
. (Join-Path $PSScriptRoot 'StagingSettings.ps1')
Import-StagingEnvironment -Settings (Read-StagingSettings) -Like 'INTERVIEW_WHISPER_*'
$whisperPython = Join-Path $projectRoot '.local/whisper-venv/Scripts/python.exe'
if (-not (Test-Path -LiteralPath $whisperPython -PathType Leaf)) {
    throw 'Create .local\whisper-venv with Python 3.11 and run: pip install --require-hashes -r requirements-whisper.txt'
}
$env:HF_HOME = Join-Path $projectRoot '.local/whisper-model-cache'
$env:HF_HUB_OFFLINE = '1'
Set-Location -LiteralPath $projectRoot
& $whisperPython (Join-Path $projectRoot 'backend/whisper_service.py')
exit $LASTEXITCODE
