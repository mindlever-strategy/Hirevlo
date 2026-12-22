param(
    [Parameter(Mandatory = $true)][string]$Sender,
    [Parameter(Mandatory = $true)][string]$ReceivingDomain,
    [Parameter(Mandatory = $true)][string]$ControlledInbox,
    [switch]$IncludeBounceSimulator,
    [switch]$SimulatorOnly,
    [string]$StackName = 'interview-mvp-stage-ses'
)

$ErrorActionPreference = 'Stop'
$region = 'us-east-1'
$projectRoot = Split-Path -Parent $PSScriptRoot
$settingsPath = Join-Path $projectRoot '.local/staging/settings.json'
if (-not (Test-Path -LiteralPath $settingsPath -PathType Leaf)) {
    throw "Initialize the local staging environment first."
}
$senderMail = [System.Net.Mail.MailAddress]::new($Sender)
$inboxMail = [System.Net.Mail.MailAddress]::new($ControlledInbox)
if ($ReceivingDomain -notmatch '^[A-Za-z0-9]+(?:[A-Za-z0-9.-]*[A-Za-z0-9])?\.[A-Za-z]{2,}$') {
    throw "Use a dedicated receiving domain or subdomain."
}

function Test-VerifiedIdentity([string]$Identity) {
    # Windows PowerShell 5.1 turns a native command's stderr into a terminating error under 'Stop',
    # even with 2>$null. An unknown identity is an expected answer here, not a failure.
    $ErrorActionPreference = 'Continue'
    $value = aws sesv2 get-email-identity --region $region --email-identity $Identity --query VerifiedForSendingStatus --output text 2>$null
    return ($LASTEXITCODE -eq 0 -and $value -eq 'True')
}

if (-not (Test-VerifiedIdentity $senderMail.Address) -and -not (Test-VerifiedIdentity $senderMail.Host)) {
    throw "Verify the sender address or its domain in SES before deployment."
}
if (-not (Test-VerifiedIdentity $ReceivingDomain)) {
    throw "Verify the dedicated receiving domain in SES before deployment."
}
$account = aws sesv2 get-account --region $region --output json | ConvertFrom-Json
if ($LASTEXITCODE -ne 0 -or -not $account.SendingEnabled) {
    throw "SES sending is unavailable in the selected account and region."
}
if (-not $SimulatorOnly -and -not $account.ProductionAccessEnabled -and
    -not (Test-VerifiedIdentity $inboxMail.Address) -and -not (Test-VerifiedIdentity $inboxMail.Host)) {
    throw "The controlled inbox or its domain must be verified while the account is in the SES sandbox."
}

function Get-ActiveReceiptRuleSet {
    $value = aws ses describe-active-receipt-rule-set --region $region --query 'Metadata.Name' --output text
    if ($LASTEXITCODE -ne 0) { throw "Unable to inspect the active SES receipt rule set." }
    if ($value -and $value -ne 'None') { return $value }
    return ''
}
$active = Get-ActiveReceiptRuleSet
$ruleSetParameter = $active
$ErrorActionPreference = 'Continue'
$existingStack = aws cloudformation describe-stacks --region $region --stack-name $StackName --output json 2>$null
$stackFound = $LASTEXITCODE -eq 0
$ErrorActionPreference = 'Stop'
if ($stackFound) {
    $existing = ($existingStack | ConvertFrom-Json).Stacks[0]
    $previousOutput = ($existing.Outputs | Where-Object OutputKey -eq 'ReceiptRuleSet').OutputValue
    if ($active -and $previousOutput -and $active -ne $previousOutput) {
        throw "The active receipt rule set does not match the existing staging stack."
    }
    $ruleSetParameter = ($existing.Parameters | Where-Object ParameterKey -eq 'ExistingReceiptRuleSet').ParameterValue
}
$deployArguments = @('cloudformation','deploy','--region',$region,'--template-file',(Join-Path $PSScriptRoot 'ses-stack.yaml'),
    '--stack-name',$StackName,'--parameter-overrides',"ReceivingDomain=$ReceivingDomain","ExistingReceiptRuleSet=$ruleSetParameter",
    '--no-fail-on-empty-changeset')
& aws @deployArguments
if ($LASTEXITCODE -ne 0) { throw "SES infrastructure deployment failed." }

$stack = aws cloudformation describe-stacks --region $region --stack-name $StackName --query 'Stacks[0].Outputs' --output json |
    ConvertFrom-Json
if ($LASTEXITCODE -ne 0) { throw "Unable to inspect staging stack outputs." }
$outputs = @{}
foreach ($item in $stack) { $outputs[$item.OutputKey] = $item.OutputValue }
$current = Get-ActiveReceiptRuleSet
if (-not $current) {
    aws ses set-active-receipt-rule-set --region $region --rule-set-name $outputs.ReceiptRuleSet
    if ($LASTEXITCODE -ne 0) { throw "Unable to activate the new staging receipt rule set." }
} elseif ($current -ne $outputs.ReceiptRuleSet) {
    throw "The active receipt rule set changed during deployment. Inspect it before proceeding."
}

$settings = Get-Content -LiteralPath $settingsPath -Raw | ConvertFrom-Json
$allowedRecipients = @()
if (-not $SimulatorOnly) {
    $allowedRecipients += $inboxMail.Address
}
if ($IncludeBounceSimulator -or $SimulatorOnly) {
    $allowedRecipients += 'bounce@simulator.amazonses.com'
}
$updates = @{
    INTERVIEW_EMAIL_PROVIDER = 'ses'
    INTERVIEW_EMAIL_FROM = $Sender
    INTERVIEW_EMAIL_REPLY_DOMAIN = $ReceivingDomain
    INTERVIEW_SES_REGION = $region
    INTERVIEW_SES_CONFIGURATION_SET = $outputs.ConfigurationSet
    INTERVIEW_SES_QUEUE_URL = $outputs.QueueUrl
    INTERVIEW_SES_OUTBOUND_TOPIC = $outputs.OutboundTopicArn
    INTERVIEW_SES_INBOUND_TOPIC = $outputs.InboundTopicArn
    INTERVIEW_SES_INBOUND_BUCKET = $outputs.InboundBucket
    INTERVIEW_SES_INBOUND_PREFIX = 'inbound/'
    INTERVIEW_SES_ALLOWED_RECIPIENTS = ($allowedRecipients -join ',')
}
foreach ($item in $updates.GetEnumerator()) {
    $settings.environment | Add-Member -NotePropertyName $item.Key -NotePropertyValue $item.Value -Force
}
[System.IO.File]::WriteAllText($settingsPath, ($settings | ConvertTo-Json -Depth 10), [System.Text.UTF8Encoding]::new($false))
Write-Output 'SES staging configuration saved. Restart the local staging application after confirming DNS.'
Write-Output 'Outbound mail remains subject to the application dispatch pause and individual message approvals.'
