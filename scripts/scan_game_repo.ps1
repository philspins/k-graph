# Rescan the game repository with every k-graph tool, then open the explorer.
#
#   .\scripts\scan_game_repo.ps1                 full rescan, report, explorer
#   .\scripts\scan_game_repo.ps1 -NoExplore      skip the browser
#   .\scripts\scan_game_repo.ps1 -Bench          also run k-graph-bench (slow)
#   .\scripts\scan_game_repo.ps1 -Doctor         also run k-graph-mcp doctor
#
# Activates the repository's .venv if no virtual environment is active.
# Output files (graph, ontology, unresolved terms) go in the output folder of this repository
# (-OutputDir to change it); a name with a folder in it is used as given.
# Steps: back up the old graph, rebuild, verify, list unlinked terms, build the
# ontology, diff against the old graph, then explore.

param(
    [string]$Repository = '..\My First Board Game',
    [string]$OutputDir = (Join-Path (Split-Path -Parent $PSScriptRoot) 'output'),
    [string]$Graph = 'game.json',
    [string]$OntologyJson = 'game-ontology.json',
    [string]$UnresolvedFile = 'unresolved-terms.txt',
    [switch]$NoExplore,
    [switch]$Bench,
    [switch]$Doctor
)

$ErrorActionPreference = 'Stop'
# A trailing backslash breaks quoted arguments in Windows PowerShell 5.1.
$Repository = $Repository.TrimEnd('\')
$Rules = Join-Path $Repository '.kgraph-ontology'
New-Item -ItemType Directory -Force $OutputDir | Out-Null
function In-Output($Name) { if ([System.IO.Path]::IsPathRooted($Name) -or $Name -match '[\\/]') { $Name } else { Join-Path $OutputDir $Name } }
$Graph = In-Output $Graph
$OntologyJson = In-Output $OntologyJson
$UnresolvedFile = In-Output $UnresolvedFile
$Previous = "$Graph.previous"

# Activate the k-graph virtual environment (.venv at the repository root) unless one is active.
if (-not $env:VIRTUAL_ENV) {
    $Activate = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\Activate.ps1'
    if (-not (Test-Path $Activate)) { throw "No virtual environment active and none found at $Activate" }
    . $Activate
    Write-Host "Activated $env:VIRTUAL_ENV"
}

# Command-line tools are created when the package is installed, so a venv installed before a
# tool was added lacks it. Reinstall (editable, so it is quick) if any are missing.
$Tools = 'k-graph', 'k-graph-ontology', 'k-graph-diff', 'k-graph-mcp', 'k-graph-bench', 'k-graph-explore'
if ($Tools | Where-Object { -not (Get-Command $_ -ErrorAction SilentlyContinue) }) {
    Write-Host 'Some k-graph tools are missing; reinstalling the package...'
    python -m pip install -q -e (Split-Path -Parent $PSScriptRoot)
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
}

function Step($Title) { Write-Host "`n=== $Title ===" -ForegroundColor Cyan }

function Invoke-Tool {
    # Run a k-graph command; stop unless its exit code is allowed.
    param([string]$Name, [string[]]$ToolArgs, [int[]]$Allow = @(0))
    & $Name @ToolArgs
    if ($Allow -notcontains $LASTEXITCODE) { throw "$Name exited with $LASTEXITCODE" }
}

Step 'Keep the previous graph for the diff'
$HavePrevious = Test-Path $Graph
if ($HavePrevious) { Copy-Item $Graph $Previous -Force; Write-Host "Saved $Graph as $Previous" }
else { Write-Host 'No earlier graph; the diff will be skipped.' }

Step 'Generate the graph (about 2-3 minutes)'
Invoke-Tool k-graph @($Repository, '--output', $Graph, '--unresolved-file', $UnresolvedFile)

Step 'Verify the graph against the repository'
# Exit 1 means the repository changed since the build; report it, keep going.
Invoke-Tool k-graph @($Repository, '--output', $Graph, '--verify') -Allow 0, 1

Step 'Terms left unlinked because too many files define them'
Invoke-Tool k-graph @($Repository, '--output', $Graph, '--unresolved')
Write-Host "The full list of unlinked terms is in $UnresolvedFile"

Step 'Ontology'
$OntologyArgs = @($Graph, '--output', $OntologyJson, '--suggest')
if (Test-Path $Rules) { $OntologyArgs += @('--rules', $Rules); Write-Host "Using rules from $Rules" }
else { Write-Host 'No .kgraph-ontology file; grouping by folder and type.' }
Invoke-Tool k-graph-ontology $OntologyArgs

if ($HavePrevious) {
    Step 'What changed since the last scan'
    # Exit 2 means the graphs were built with different options; compare anyway.
    Invoke-Tool k-graph-diff @($Previous, $Graph, '--force') -Allow 0, 1
}

if ($Doctor) {
    Step 'Memory bank setup check'
    Invoke-Tool k-graph-mcp @('doctor', '--repository', $Repository, '--graph', $Graph) -Allow 0, 1
}

if ($Bench) {
    Step 'Benchmark (drift, hook, related, latency)'
    Invoke-Tool k-graph-bench @('all', '--repository', $Repository, '--graph', $Graph)
}

if (-not $NoExplore) {
    Step 'Open the explorer'
    $ExploreArgs = @($Graph, '--repository', $Repository)
    if (Test-Path $Rules) { $ExploreArgs += @('--ontology', $Rules) }
    Invoke-Tool k-graph-explore $ExploreArgs
}
