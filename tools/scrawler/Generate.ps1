param(
    [Parameter(Mandatory=$true)][string[]]$InputFile,
    [int]$Seed = 42,
    [ValidateRange(5,15)][double]$MarginMm = 6,
    [int]$CheckSeeds = 0,
    [switch]$CheckOnly,
    [string]$Reference,
    [string]$ReferenceText
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path (Join-Path $PSScriptRoot '../..')).Path

$sources = @()
if ($InputFile.Count -eq 1 -and (Test-Path -LiteralPath $InputFile[0] -PathType Container)) {
    $folder = (Resolve-Path -LiteralPath $InputFile[0]).Path
    if ((Split-Path -Leaf $folder) -ne 'work') {
        throw 'Place the input TXT files in the work folder of a generation job.'
    }
    $sources = @($folder)
    $work = $folder
} else {
    foreach ($item in $InputFile) {
        $path = (Resolve-Path -LiteralPath $item).Path
        if (Test-Path -LiteralPath $path -PathType Container) {
            throw 'Pass either one work directory or explicit source files.'
        }
        if ((Split-Path -Leaf (Split-Path -Parent $path)) -ne 'work') {
            throw 'Place the input in the work folder of a generation job.'
        }
        $sources += $path
    }
    $folders = @($sources | ForEach-Object { Split-Path -Parent $_ } | Select-Object -Unique)
    if ($folders.Count -ne 1) {
        throw 'All source files of one task must be in the same work folder.'
    }
    $work = $folders[0]
}
$output = Join-Path (Split-Path -Parent $work) 'output'
if (-not $CheckOnly -and (Test-Path -LiteralPath $output)) {
    throw "$output already exists. Move it into work to preserve it before exporting again."
}
if (-not $Reference) { $Reference = Join-Path $project 'references/my_line.npy' }
if (-not $ReferenceText) { $ReferenceText = Join-Path $project 'references/my_line.txt' }
$referencePath = (Resolve-Path -LiteralPath $Reference).Path
$transcriptionPath = (Resolve-Path -LiteralPath $ReferenceText).Path
$python = Join-Path $project 'model/.venv/Scripts/python.exe'
# Keep the model in a child process that exits before layout and export.
$ink = Join-Path $PSScriptRoot 'ink_worker.py'
$export = Join-Path $PSScriptRoot 'export.py'
$validation = @()
if ($CheckOnly) { $validation += '--check-only' }
$margin = $MarginMm.ToString([System.Globalization.CultureInfo]::InvariantCulture)

$previousUtf8 = $env:PYTHONUTF8
try {
    $env:PYTHONUTF8 = '1'
    $inkArgs = @($ink, '--launcher-pid', $PID) + $sources + @('--ref', $referencePath, '--ref-text', $transcriptionPath)
    & {
        # Windows PowerShell treats redirected native stderr as nonterminating errors.
        $ErrorActionPreference = 'Continue'
        $PSNativeCommandUseErrorActionPreference = $false
        & $python @inkArgs
    }
    if ($LASTEXITCODE -ne 0) { throw "Handwriting generation failed ($LASTEXITCODE)." }
    $exportArgs = @($export) + $sources + @('--seed', $Seed, '--margin-mm', $margin, '--check-seeds', $CheckSeeds) + $validation
    & {
        $ErrorActionPreference = 'Continue'
        $PSNativeCommandUseErrorActionPreference = $false
        & uv run --quiet --no-project --python 3.12 --with pymupdf --with pillow python @exportArgs
    }
    if ($LASTEXITCODE -ne 0) { throw "Layout or export failed ($LASTEXITCODE)." }
} finally {
    $env:PYTHONUTF8 = $previousUtf8
}
