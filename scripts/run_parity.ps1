[CmdletBinding()]
param(
    [Parameter(Mandatory=$true, Position=0)]
    [ValidateSet('qwen','neutrino','both')]
    [string]$Model,
    [switch]$Sweep,
    [switch]$Worker,
    [switch]$HeldOut
)
$ErrorActionPreference = 'Stop'
if ($Sweep -and ($Worker -or $HeldOut)) { throw 'Use -Sweep separately for adapter sweeps.' }
$root = Split-Path -Parent $PSScriptRoot
$cpuPython = Join-Path $root '.venv\Scripts\python.exe'
if ($env:OS -ne 'Windows_NT') { $cpuPython = Join-Path $root '.venv/bin/python' }
if ($env:EVALS_PARITY_PYTHON) { $cpuPython = $env:EVALS_PARITY_PYTHON }
$gpuPython = Join-Path $HOME 'miniconda3\envs\torch-gpu\python.exe'
if ($env:OS -ne 'Windows_NT') { $gpuPython = Join-Path $HOME 'miniconda3/envs/torch-gpu/bin/python' }
if ($env:NEUTRINO_PYTHON) { $gpuPython = $env:NEUTRINO_PYTHON }
$families = if ($Model -eq 'both') { @('qwen', 'neutrino') } else { @($Model.ToLowerInvariant()) }
$originalPath = $env:PYTHONPATH
$failed = @()
Push-Location -LiteralPath $root
try {
    foreach ($family in $families) {
        $python = $cpuPython
        $env:PYTHONPATH = $originalPath
        if ($family -eq 'neutrino') {
            $python = $gpuPython
            $native = Join-Path (Split-Path -Parent $root) 'neutrino-live'
            if ($env:EVALS_NEUTRINO_HOME) { $native = $env:EVALS_NEUTRINO_HOME }
            $deps = if ($Worker -or $HeldOut) { Join-Path (Split-Path -Parent $root) 'neutrino-runtime-deps' } else { Join-Path $native 'gpu-deps' }
            if (($Worker -or $HeldOut) -and $env:EVALS_NEUTRINO_DEPS) { $deps = $env:EVALS_NEUTRINO_DEPS }
            $env:PYTHONPATH = @((Join-Path $native 'vendor'), $deps, $root) -join [IO.Path]::PathSeparator
        }
        if (!(Test-Path -LiteralPath $python -PathType Leaf)) {
            Write-Warning "Missing interpreter $python"
            $failed += $family
            continue
        }
        $arguments = @('-B','-m','scripts.check_torch_parity',$family)
        if ($Sweep) { $arguments += '--sweep' }
        if ($Worker -or $HeldOut) {
            $arguments = @('-B','-m','scripts.worker_parity',$family)
            if ($Worker) { $arguments += '--worker' }
            if ($HeldOut) { $arguments += '--held-out' }
        }
        & $python @arguments
        if ($LASTEXITCODE -ne 0) { $failed += $family }
    }
} finally {
    $env:PYTHONPATH = $originalPath
    Pop-Location
}
if ($failed.Count) { throw "Parity failed for $($failed -join ', '). Check the output and JSONL reports." }
