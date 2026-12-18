param(
    [Parameter(Mandatory=$true)][string]$Work,
    [Parameter(Mandatory=$true)][int]$Seed,
    [Parameter(Mandatory=$true)][string]$MarginMm,
    [Parameter(Mandatory=$true)][int]$CheckSeeds,
    [switch]$CheckOnly
)

$ErrorActionPreference = 'Stop'
[Console]::OutputEncoding = [System.Text.UTF8Encoding]::new($false)
$sources = @(Get-ChildItem -LiteralPath $Work -Filter 'page_*.txt' -File | Sort-Object Name)
$options = @{
    InputFile = @($sources | ForEach-Object { $_.FullName })
    Seed = $Seed
    MarginMm = [double]::Parse($MarginMm, [System.Globalization.CultureInfo]::InvariantCulture)
    CheckSeeds = $CheckSeeds
    CheckOnly = [bool]$CheckOnly
    Reference = Join-Path $Work 'reference/sample.npy'
    ReferenceText = Join-Path $Work 'reference/sample.txt'
}
& (Join-Path $PSScriptRoot 'Generate.ps1') @options
