[CmdletBinding(DefaultParameterSetName='New')]
param(
    [Parameter(Mandatory=$true, Position=0, ParameterSetName='New')][string]$InputFile,
    [Parameter(Mandatory=$true, ParameterSetName='Resume')][string]$Resume,
    [ValidateRange(0,10000)][int]$Pages,
    [ValidateRange(0.76,1)][double]$MinSizeFactor,
    [ValidateSet('auto','always','off')][string]$Ocr,
    [string]$OcrLanguage,
    [string]$ReviewFile,
    [int]$Seed,
    [ValidateRange(5,15)][double]$MarginMm,
    [ValidateRange(0,20)][int]$CheckSeeds,
    [string]$Reference,
    [string]$ReferenceText,
    [switch]$PrepareOnly,
    [switch]$Offline
)

$ErrorActionPreference = 'Stop'
$argsForPython = @(Join-Path $PSScriptRoot 'pdf_pipeline.py')
$options = [ordered]@{
    InputFile='--input'; Resume='--resume'; Pages='--pages'; MinSizeFactor='--min-size-factor'
    Ocr='--ocr'; OcrLanguage='--ocr-lang'; ReviewFile='--review-file'; Seed='--seed'
    MarginMm='--margin-mm'; CheckSeeds='--check-seeds'; Reference='--reference'; ReferenceText='--reference-text'
}
foreach ($key in $options.Keys) {
    if ($PSBoundParameters.ContainsKey($key)) {
        $argsForPython += $options[$key]
        $argsForPython += [string]::Format([System.Globalization.CultureInfo]::InvariantCulture, '{0}', $PSBoundParameters[$key])
    }
}
if ($PrepareOnly) { $argsForPython += '--prepare-only' }
$uvArgs = @('run', '--quiet', '--no-project', '--python', '3.12', '--with', 'pymupdf', '--with', 'pillow')
if ($Offline) { $uvArgs += '--offline' }
$previousUtf8 = $env:PYTHONUTF8
try {
    $env:PYTHONUTF8 = '1'
    & {
        # Windows PowerShell treats redirected native stderr as nonterminating errors.
        $ErrorActionPreference = 'Continue'
        $PSNativeCommandUseErrorActionPreference = $false
        & uv @uvArgs python @argsForPython
    }
    $code = $LASTEXITCODE
    if ($code -eq 3) { Write-Host 'PDF review required. Edit the review JSON and resume the job.' }
    elseif ($code -ne 0) { Write-Host "PDF conversion stopped ($code). See the task files in work/." }
    exit $code
} finally {
    $env:PYTHONUTF8 = $previousUtf8
}
