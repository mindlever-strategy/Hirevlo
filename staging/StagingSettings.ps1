# Shared helpers for the local staging scripts. Dot-source this file: . "$PSScriptRoot\StagingSettings.ps1"
#
# Secret values in .local/staging/settings.json can be stored as "dpapi:<blob>". Windows DPAPI ties the blob to
# the current Windows user on this machine, so a copied settings file or another local account cannot read it.
# Use Protect-StagingSecret.ps1 to add or convert a secret.

$script:DpapiPrefix = 'dpapi:'

function Get-StagingRoot {
    Join-Path (Split-Path -Parent $PSScriptRoot) '.local/staging'
}

function Read-StagingSettings {
    $path = Join-Path (Get-StagingRoot) 'settings.json'
    if (-not (Test-Path -LiteralPath $path -PathType Leaf)) {
        throw 'Missing staging settings. Initialize the local staging environment first.'
    }
    Get-Content -LiteralPath $path -Raw | ConvertFrom-Json
}

function Unprotect-StagingValue([string]$Value) {
    if (-not $Value.StartsWith($script:DpapiPrefix)) { return $Value }
    $secure = ConvertTo-SecureString -String $Value.Substring($script:DpapiPrefix.Length)
    $pointer = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
    try { return [Runtime.InteropServices.Marshal]::PtrToStringBSTR($pointer) }
    finally { [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($pointer) }
}

function Protect-StagingValue([Security.SecureString]$Secret) {
    $script:DpapiPrefix + (ConvertFrom-SecureString -SecureString $Secret)
}

function Import-StagingEnvironment {
    param([Parameter(Mandatory)]$Settings, [string]$Like = '*')
    foreach ($entry in $Settings.environment.PSObject.Properties) {
        if ($entry.Name -like $Like) {
            [Environment]::SetEnvironmentVariable($entry.Name, (Unprotect-StagingValue ([string]$entry.Value)), 'Process')
        }
    }
}

function Protect-LocalData {
    # New folders on a non-system drive such as D:\ inherit access for every signed-in user. Limit the local data
    # folder (database, resumes, audio, credentials, settings) to this Windows user, SYSTEM and Administrators.
    $localRoot = Split-Path -Parent (Get-StagingRoot)
    if (-not (Test-Path -LiteralPath $localRoot -PathType Container)) { return }
    $user = [Security.Principal.WindowsIdentity]::GetCurrent().User.Value
    $output = & icacls.exe $localRoot /inheritance:r /grant:r "*${user}:(OI)(CI)F" '*S-1-5-18:(OI)(CI)F' '*S-1-5-32-544:(OI)(CI)F' /Q 2>&1
    if ($LASTEXITCODE -ne 0) { throw "Could not restrict access to ${localRoot}: $output" }
}
