<#
.SYNOPSIS
Compile the hash-pinned requirements*.txt lock files from the requirements*.in sources with pip-tools.

.DESCRIPTION
The .in files hold the allowed version ranges and are edited by hand. The .txt files are generated: they pin
every package, including indirect ones, to one version and list the SHA-256 hash of each published file for that
version. pip then refuses anything whose hash does not match.

The app locks are compiled with Python 3.14 (the staging interpreter) and the Whisper lock with Python 3.11 (the
.local\whisper-venv base), because dependency markers resolve per Python version. pip-tools runs from its own
virtual environments under .local\tools, so the tested environments are never modified by this script.

requirements-dev.txt is compiled first. requirements-staging.txt and requirements.txt are then constrained to it,
so a package always has the same version in all three app locks.

.EXAMPLE
.\staging\Update-Locks.ps1
Re-lock after editing a .in file. Existing pins are kept; only new or changed requirements are resolved.

.EXAMPLE
.\staging\Update-Locks.ps1 -UpgradePackage boto3, botocore
Move only these packages to the newest versions the ranges allow.

.EXAMPLE
.\staging\Update-Locks.ps1 -Upgrade
Move every package to the newest version the ranges allow. Run the full test suite before using the result.
#>
param(
    [switch]$Upgrade,
    [string[]]$UpgradePackage = @(),
    [switch]$SkipWhisper
)

$ErrorActionPreference = 'Stop'
$projectRoot = Split-Path -Parent $PSScriptRoot
$toolsRoot = Join-Path $projectRoot '.local\tools'
# Pin the tool itself so every run generates files the same way. Change deliberately.
$pipToolsVersion = '7.7.0'
$versions = @{ 'py314' = '3.14'; 'py311' = '3.11' }

# INTERVIEW_PYTHON_314 / INTERVIEW_PYTHON_311 name an interpreter; otherwise the py launcher or uv finds one.
function Find-Python([string]$Key) {
    $version = $versions[$Key]
    $candidates = @([Environment]::GetEnvironmentVariable('INTERVIEW_PYTHON_' + $version.Replace('.', '')))
    if (Get-Command py -ErrorAction SilentlyContinue) {
        $candidates += try { & py "-$version" -c 'import sys; print(sys.executable)' 2>$null } catch { $null }
    }
    if (Get-Command uv -ErrorAction SilentlyContinue) {
        $candidates += try { & uv python find $version 2>$null } catch { $null }
    }
    foreach ($candidate in $candidates) {
        if (-not $candidate -or -not (Test-Path -LiteralPath $candidate -PathType Leaf)) { continue }
        $found = & $candidate -c 'import sys; print(str(sys.version_info[0]) + chr(46) + str(sys.version_info[1]))'
        if ($found -eq $version) { return $candidate }
    }
    throw "Python $version was not found. Install it, or set INTERVIEW_PYTHON_$($version.Replace('.', '')) to its python.exe."
}

function Get-PipCompile([string]$Key) {
    $venv = Join-Path $toolsRoot "pip-tools-$Key"
    $compile = Join-Path $venv 'Scripts\pip-compile.exe'
    $python = Join-Path $venv 'Scripts\python.exe'
    if (Test-Path -LiteralPath $compile -PathType Leaf) {
        $installed = & $python -m pip show pip-tools 2>$null | Select-String '^Version:\s*(\S+)' | ForEach-Object { $_.Matches[0].Groups[1].Value }
        if ($installed -eq $pipToolsVersion) { return $compile }
    }
    $base = Find-Python $Key
    # Not Write-Output: this function returns a path, and output would become part of it.
    Write-Host "Preparing pip-tools $pipToolsVersion in $venv"
    & $base -m venv $venv
    if ($LASTEXITCODE -ne 0) { throw "Could not create $venv" }
    & $python -m pip install --disable-pip-version-check --quiet "pip-tools==$pipToolsVersion"
    if ($LASTEXITCODE -ne 0) { throw "Could not install pip-tools into $venv" }
    return $compile
}

function Invoke-Compile([string]$Compile, [string]$Name, [string[]]$Extra = @()) {
    $arguments = @('--generate-hashes', '--allow-unsafe', '--strip-extras', '--no-emit-index-url', '--quiet',
                   '--output-file', "$Name.txt") + $Extra
    if ($Upgrade) { $arguments += '--upgrade' }
    foreach ($package in $UpgradePackage) { $arguments += @('--upgrade-package', $package) }
    & $Compile @arguments "$Name.in"
    if ($LASTEXITCODE -ne 0) { throw "pip-compile failed for $Name.in" }
    Write-Output "Locked $Name.txt"
}

Push-Location -LiteralPath $projectRoot
try {
    # Shown in each lock file's header as the command that regenerates it.
    $env:CUSTOM_COMPILE_COMMAND = '.\staging\Update-Locks.ps1'
    $app = Get-PipCompile 'py314'
    Invoke-Compile $app 'requirements-dev'
    Invoke-Compile $app 'requirements-staging' @('--constraint', 'requirements-dev.txt')
    Invoke-Compile $app 'requirements' @('--constraint', 'requirements-dev.txt')
    if (-not $SkipWhisper) {
        Invoke-Compile (Get-PipCompile 'py311') 'requirements-whisper'
    }
    Write-Output ''
    Write-Output 'Next: review the diff of requirements*.txt, install with --require-hashes, and run the test suite.'
} finally {
    Remove-Item Env:CUSTOM_COMPILE_COMMAND -ErrorAction SilentlyContinue
    Pop-Location
}
