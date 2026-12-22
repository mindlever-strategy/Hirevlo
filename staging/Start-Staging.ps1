param([string]$PythonExe)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'StagingSettings.ps1')
$projectRoot = Split-Path -Parent $PSScriptRoot
$stageRoot = Get-StagingRoot
$settings = Read-StagingSettings
Protect-LocalData
if (-not $PythonExe) {
    $PythonExe = $settings.python
}
if (-not $PythonExe) {
    $PythonExe = 'python'
}
Import-StagingEnvironment -Settings $settings
if ($settings.environment.INTERVIEW_ASSESSMENT_TRANSCRIBER -eq 'whisper') {
    $healthUrl = $settings.environment.INTERVIEW_WHISPER_URL.TrimEnd('/') + '/health'
    $headers = @{ Authorization = 'Bearer ' + $env:INTERVIEW_WHISPER_SERVICE_TOKEN }
    $expectedModel = 'whisper-' + $settings.environment.INTERVIEW_WHISPER_MODEL
    $healthy = $false
    try {
        $health = Invoke-RestMethod -Uri $healthUrl -Headers $headers -TimeoutSec 2
        $healthy = $health.ready -and $health.model_id -eq $expectedModel
    } catch { $healthy = $false }
    if (-not $healthy) {
        $launcher = (Get-Process -Id $PID).Path
        $whisperScript = Join-Path $PSScriptRoot 'Start-Whisper.ps1'
        Start-Process -FilePath $launcher -ArgumentList @('-NoProfile', '-File', ('"' + $whisperScript + '"')) -WindowStyle Hidden `
            -RedirectStandardOutput (Join-Path $stageRoot 'whisper.stdout.log') -RedirectStandardError (Join-Path $stageRoot 'whisper.stderr.log')
        for ($attempt = 0; $attempt -lt 60 -and -not $healthy; $attempt++) {
            try {
                $health = Invoke-RestMethod -Uri $healthUrl -Headers $headers -TimeoutSec 2
                $healthy = $health.ready -and $health.model_id -eq $expectedModel
            } catch { Start-Sleep -Milliseconds 500 }
        }
        if (-not $healthy) { throw 'Local Whisper did not become ready. Check the Whisper service logs.' }
    }
}
Set-Location -LiteralPath $projectRoot
$database = Join-Path $stageRoot 'recruiting.db'
& $PythonExe -m interview_mvp --db $database serve --port ([int]$settings.port)
exit $LASTEXITCODE
