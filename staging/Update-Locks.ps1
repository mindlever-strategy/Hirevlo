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
$interpreters = @{
    'py314' = 'C:\Users\Harshit Panchal\AppData\Local\Python\pythoncore-3.14-64\python.exe'
    'py311' = 'C:\Users\Harshit Panchal\AppData\Roaming\uv\python\cpython-3.11.15-windows-x86_64-none\python.exe'
}

function Get-PipCompile([string]$Key) {
    $venv = Join-Path $toolsRoot "pip-tools-$Key"
    $compile = Join-Path $venv 'Scripts\pip-compile.exe'
    $python = Join-Path $venv 'Scripts\python.exe'
    if (Test-Path -LiteralPath $compile -PathType Leaf) {
        $installed = & $python -m pip show pip-tools 2>$null | Select-String '^Version:\s*(\S+)' | ForEach-Object { $_.Matches[0].Groups[1].Value }
        if ($installed -eq $pipToolsVersion) { return $compile }
    }
    $base = $interpreters[$Key]
    if (-not (Test-Path -LiteralPath $base -PathType Leaf)) { throw "Python for $Key not found at $base. Update `$interpreters in this script." }
    Write-Output "Preparing pip-tools $pipToolsVersion in $venv"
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
