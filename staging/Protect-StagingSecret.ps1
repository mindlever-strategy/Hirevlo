<#
.SYNOPSIS
Store a staging secret in .local/staging/settings.json encrypted with Windows DPAPI for the current user.

.EXAMPLE
.\staging\Protect-StagingSecret.ps1 -Name OPENAI_API_KEY
Prompts for the value without echoing it.

.EXAMPLE
.\staging\Protect-StagingSecret.ps1 -Name INTERVIEW_WHISPER_SERVICE_TOKEN -FromPlaintext
Encrypts the plaintext value already in settings.json in place.
#>
param(
    [Parameter(Mandatory)][ValidatePattern('^[A-Z][A-Z0-9_]*$')][string]$Name,
    [switch]$FromPlaintext
)

$ErrorActionPreference = 'Stop'
. (Join-Path $PSScriptRoot 'StagingSettings.ps1')
$path = Join-Path (Get-StagingRoot) 'settings.json'
$settings = Read-StagingSettings
$current = $settings.environment.PSObject.Properties[$Name]

if ($FromPlaintext) {
    if (-not $current -or -not [string]$current.Value) { throw "$Name has no value in settings.json to encrypt." }
    if (([string]$current.Value).StartsWith('dpapi:')) { Write-Output "$Name is already encrypted."; return }
    $secret = ConvertTo-SecureString -String ([string]$current.Value) -AsPlainText -Force
} else {
    $secret = Read-Host -Prompt "Value for $Name" -AsSecureString
    if ($secret.Length -eq 0) { throw 'No value entered.' }
}

$settings.environment | Add-Member -NotePropertyName $Name -NotePropertyValue (Protect-StagingValue $secret) -Force
[System.IO.File]::WriteAllText($path, ($settings | ConvertTo-Json -Depth 10), [System.Text.UTF8Encoding]::new($false))
Write-Output "$Name is stored encrypted for $([Environment]::UserName) on this computer."
