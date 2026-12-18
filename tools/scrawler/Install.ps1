<#
.SYNOPSIS
Sets up Scrawler and its local MCP server on Windows.
.DESCRIPTION
Requires Git, Node.js LTS with npm, and uv in PATH. Installs the pinned upstream,
Python 3.12 environments, model weights, MathJax, and the MCP server dependencies.
See INSTALL.md for the model and weight terms.
.PARAMETER TorchBackend
Use auto to let uv select a PyTorch build, or cpu for a CPU-only installation.
An existing working PyTorch installation is retained.
.PARAMETER CheckOnly
Verify the existing model, Python environments, weights, and MathJax without installing.
.PARAMETER Json
Write one JSON result to stdout. Installation progress goes to stderr.
#>
[CmdletBinding()]
param(
    [ValidateSet('auto', 'cpu')][string]$TorchBackend = 'auto',
    [switch]$CheckOnly,
    [switch]$Json
)

$ErrorActionPreference = 'Stop'
$project = (Resolve-Path -LiteralPath (Join-Path $PSScriptRoot '../..')).Path
$model = Join-Path $project 'model'
$modelUrl = 'https://github.com/Levos06/Scrawler-open.git'
$modelCommit = 'ed97ff135c8aee81236265cba5a3ec783ee60fab'
$weightsUrl = 'https://huggingface.co/levossadtchi/Scrawler-open'
$modelVenv = Join-Path $model '.venv'
$mcpVenv = Join-Path $PSScriptRoot 'mcp/.venv'
$server = Join-Path $PSScriptRoot 'mcp_server.py'

function Write-InstallMessage([string]$Message) {
    if ($Json) {
        [Console]::Error.WriteLine($Message)
    } else {
        Write-Host $Message
    }
}

function Get-InstallerCommand([string]$Name) {
    $command = Get-Command $Name -CommandType Application -ErrorAction SilentlyContinue |
        Select-Object -First 1
    if (-not $command) {
        throw "Required command '$Name' was not found in PATH. See INSTALL.md, then open a new PowerShell window."
    }
    return $command.Source
}

function Invoke-InstallCommand([string]$Command, [string[]]$Arguments, [string]$Failure) {
    # Native programs legitimately use stderr for routine progress.
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    & $Command @Arguments
    if ($LASTEXITCODE -ne 0) {
        throw "$Failure (exit $LASTEXITCODE)."
    }
}

function Invoke-InstallStep([string]$Command, [string[]]$Arguments, [string]$Failure) {
    Invoke-InstallCommand $Command $Arguments $Failure | ForEach-Object { Write-InstallMessage $_ }
}

function Test-InstallCommand([string]$Command, [string[]]$Arguments) {
    $ErrorActionPreference = 'Continue'
    $PSNativeCommandUseErrorActionPreference = $false
    & $Command @Arguments 2>$null | Out-Null
    return $LASTEXITCODE -eq 0
}

function Get-LocalPython([string]$EnvironmentPath) {
    $python = Join-Path $EnvironmentPath 'Scripts/python.exe'
    if (-not (Test-Path -LiteralPath $EnvironmentPath)) {
        if ($CheckOnly) {
            throw "Python environment is missing at '$EnvironmentPath'. Run Install.ps1."
        }
        Invoke-InstallStep $uv @('venv', '--python', '3.12', '--managed-python', $EnvironmentPath) "Could not create the Python 3.12 environment at '$EnvironmentPath'"
    }
    $checkVenv = 'import os, sys; sys.exit(0 if sys.version_info[:2] == (3, 12) and sys.prefix != sys.base_prefix and os.path.samefile(sys.prefix, sys.argv[1]) else 1)'
    if (-not (Test-Path -LiteralPath $python -PathType Leaf) -or
        -not (Test-InstallCommand $python @('-I', '-B', '-c', $checkVenv, $EnvironmentPath))) {
        throw "The existing path '$EnvironmentPath' is not a usable Python 3.12 virtual environment. Move it aside and rerun Install.ps1."
    }
    return $python
}

if (-not (Test-Path -LiteralPath $server -PathType Leaf)) {
    throw "MCP server is missing at '$server'. Use a complete checkout of the Scrawler pipeline."
}

$git = Get-InstallerCommand 'git'
$node = Get-InstallerCommand 'node'
$npm = Get-InstallerCommand 'npm.cmd'
$uv = Get-InstallerCommand 'uv'

if (-not (Test-Path -LiteralPath $model)) {
    if ($CheckOnly) {
        throw "Scrawler-open is missing at '$model'. Run Install.ps1."
    }

    # Publish the checkout only when the pinned version is ready.
    $staging = Join-Path $project ('.scrawler-model-' + [guid]::NewGuid().ToString('N'))
    try {
        Invoke-InstallStep $git @('clone', '--no-checkout', $modelUrl, $staging) 'Could not clone Scrawler-open'
        Invoke-InstallStep $git @('-C', $staging, 'checkout', '--detach', $modelCommit) "Could not check out Scrawler-open at $modelCommit"
        [IO.Directory]::Move($staging, $model)
    } finally {
        if (Test-Path -LiteralPath $staging -PathType Container) {
            $stagingItem = Get-Item -LiteralPath $staging -Force
            if ($stagingItem.FullName -eq $staging -and $stagingItem.Parent.FullName -eq $project -and
                -not ($stagingItem.Attributes -band [IO.FileAttributes]::ReparsePoint)) {
                Remove-Item -LiteralPath $stagingItem.FullName -Recurse -Force -ErrorAction SilentlyContinue
            }
        }
    }
}

if (-not (Test-Path -LiteralPath (Join-Path $model '.git'))) {
    throw "Expected a Scrawler-open checkout at '$model'. Move the existing path aside before installing."
}
$installedCommit = Invoke-InstallCommand $git @('-C', $model, 'rev-parse', '--verify', 'HEAD') "Could not read the Scrawler-open version at '$model'"
if ($installedCommit -ne $modelCommit) {
    throw "Scrawler-open at '$model' is at $installedCommit. Expected $modelCommit. Move the existing checkout aside or select the expected commit yourself."
}

$modelPython = Get-LocalPython $modelVenv
$mcpPython = Get-LocalPython $mcpVenv

$modelModules = 'import torch, numpy, PIL, huggingface_hub'
if (-not $CheckOnly -and -not (Test-InstallCommand $modelPython @('-I', '-B', '-c', $modelModules))) {
    $requirements = Join-Path $model 'requirements.txt'
    $installModel = @('pip', 'install', '--python', $modelPython, '--torch-backend', $TorchBackend, '-r', $requirements)
    Invoke-InstallStep $uv $installModel 'Could not install Scrawler-open Python dependencies'
}
$torchProbe = $modelModules + '; import json; print(json.dumps(dict(torch_version=torch.__version__, cuda_available=torch.cuda.is_available(), cuda_build=torch.version.cuda)))'
$torch = Invoke-InstallCommand $modelPython @('-I', '-B', '-c', $torchProbe) 'Could not load Scrawler-open Python dependencies. See INSTALL.md' |
    ConvertFrom-Json
if ($TorchBackend -eq 'cpu' -and $torch.cuda_build) {
    throw "The existing model environment uses a CUDA build of PyTorch. For a CPU-only build, move '$modelVenv' aside and rerun with -TorchBackend cpu."
}

$weightsScript = Join-Path $model 'download_weights.py'
$checkWeights = @'
from pathlib import Path
import runpy
import sys

downloader = Path(sys.argv[1])
manifest = runpy.run_path(str(downloader))
for name in manifest['WRITER'] + manifest['SITE']:
    path = downloader.parent / name
    if not path.is_file() or path.stat().st_size == 0:
        print(path)
'@
$missingWeights = Invoke-InstallCommand $modelPython @('-I', '-B', '-c', $checkWeights, $weightsScript) 'Could not check Scrawler-open weight files'
if ($missingWeights -and -not $CheckOnly) {
    Write-InstallMessage "Downloading noncommercial Scrawler-open weights. Terms: $weightsUrl"
    $previousXetSetting = $env:HF_HUB_DISABLE_XET
    try {
        # The public weights are available over HTTPS, including on networks that stall Xet transfers.
        if ($null -eq $previousXetSetting) { $env:HF_HUB_DISABLE_XET = '1' }
        Invoke-InstallStep $modelPython @('-B', '-X', 'utf8', $weightsScript, '--site') 'Could not download Scrawler-open weights'
    } finally {
        $env:HF_HUB_DISABLE_XET = $previousXetSetting
    }
    $missingWeights = Invoke-InstallCommand $modelPython @('-I', '-B', '-c', $checkWeights, $weightsScript) 'Could not check downloaded Scrawler-open weight files'
}
if ($missingWeights) {
    throw "Required weight files are missing or empty: $($missingWeights -join ', '). Run Install.ps1 to download them."
}

$mathjax = Join-Path $model 'tools/mathjax'
$checkMathJax = @('-e', 'require(process.argv[1]);', (Join-Path $mathjax 'node_modules/mathjax-full/js/mathjax.js'))
if (-not $CheckOnly -and -not (Test-InstallCommand $node $checkMathJax)) {
    Invoke-InstallStep $npm @('--prefix', $mathjax, 'ci') 'Could not install MathJax'
}
Invoke-InstallCommand $node $checkMathJax 'MathJax is unavailable. Run Install.ps1 to install it' | Out-Null

if (-not $CheckOnly) {
    Invoke-InstallStep $uv @('pip', 'install', '--python', $mcpPython, '--requirements', $server) 'Could not install MCP server dependencies'
    $exportProbe = @('run', '--quiet', '--no-project', '--isolated', '--python', '3.12', '--with', 'pymupdf', '--with', 'pillow', 'python', '-c', 'import pymupdf, PIL')
    Invoke-InstallStep $uv $exportProbe 'Could not prepare PDF export dependencies'
}
Invoke-InstallCommand $mcpPython @('-I', '-B', '-c', 'from mcp.server.fastmcp import FastMCP; from PIL import Image') 'Could not load MCP server dependencies. Run Install.ps1 to install them' | Out-Null

$result = [ordered]@{
    status = 'ready'
    model_commit = $modelCommit
    weights_terms = $weightsUrl
    torch_version = $torch.torch_version
    cuda_available = $torch.cuda_available
    mcp = [ordered]@{
        command = $mcpPython
        args = @($server)
        working_directory = $project
    }
}
if ($Json) {
    # Keep the JSON lossless in Windows PowerShell when stdout uses a legacy code page.
    $resultJson = $result | ConvertTo-Json -Depth 4
    [regex]::Replace($resultJson, '[^\u0000-\u007f]', {
        param($NonAscii)
        '\u{0:x4}' -f [int][char]$NonAscii.Value[0]
    })
} else {
    Write-InstallMessage "Scrawler is ready. PyTorch $($torch.torch_version), CUDA available $($torch.cuda_available)."
    Write-InstallMessage "Scrawler-open weight terms: $weightsUrl"
    Write-InstallMessage 'Register a local stdio MCP server in your MCP client using this command:'
    Write-InstallMessage ('"{0}" "{1}"' -f $mcpPython, $server)
}
