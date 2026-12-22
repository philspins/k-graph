# Rescan the game repository with every k-graph tool, then open the explorer.
#
#   .\scripts\scan_game_repo.ps1                 full rescan, report, explorer
#   .\scripts\scan_game_repo.ps1 -NoExplore      skip the browser
#   .\scripts\scan_game_repo.ps1 -NoSuggest      do not ask a model to propose ontology rules
#   .\scripts\scan_game_repo.ps1 -FromScratch    propose a whole rules file, ignoring the repository's
#   .\scripts\scan_game_repo.ps1 -Deepen 2       also run 2 rounds of dividing the large groups
#   .\scripts\scan_game_repo.ps1 -Bench          also run k-graph-bench (slow)
#   .\scripts\scan_game_repo.ps1 -Doctor         also run k-graph-mcp doctor
#   .\scripts\scan_game_repo.ps1 -NoSpinner      no animation while a step is working
#
# Activates the repository's .venv if no virtual environment is active.
# Output files (graph, ontology, unresolved terms) go in the .k-graph\output folder of this
# repository (-OutputDir to change it); a name with a folder in it is used as given.
# Ontology rules are read from .k-graph\.kgraph-ontology in the scanned repository, or from
# .kgraph-ontology at its root (the older place) if that folder has none.
# Steps: back up the old graph, rebuild, verify, list unlinked terms, build the
# ontology, ask a model to propose ontology rules (it asks before sending anything, and a
# failure there does not stop the rescan), diff against the old graph, then explore.
# Every line starts with the time, each step ends with how long it took, and the times are
# listed together before the explorer opens. While a tool is working, a spinner shows the step
# and how long it has been running (in a terminal only, not when the output goes to a file).

param(
    [string]$Repository = '..\My First Board Game',
    [string]$OutputDir = (Join-Path (Split-Path -Parent $PSScriptRoot) '.k-graph\output'),
    [string]$Graph = 'game.json',
    [string]$OntologyJson = 'game-ontology.json',
    [string]$UnresolvedFile = 'unresolved-terms.txt',
    [switch]$NoExplore,
    [switch]$NoSuggest,
    [switch]$FromScratch,
    [int]$Deepen = 0,
    [switch]$Bench,
    [switch]$Doctor,
    [switch]$NoSpinner
)

$ErrorActionPreference = 'Stop'
$ScanStart = Get-Date
# A trailing backslash breaks quoted arguments in Windows PowerShell 5.1.
$Repository = $Repository.TrimEnd('\')
$Rules = Join-Path $Repository '.k-graph\.kgraph-ontology'
$OldRules = Join-Path $Repository '.kgraph-ontology'
if (-not (Test-Path $Rules) -and (Test-Path $OldRules)) { $Rules = $OldRules }
New-Item -ItemType Directory -Force $OutputDir | Out-Null
function In-Output($Name) { if ([System.IO.Path]::IsPathRooted($Name) -or $Name -match '[\\/]') { $Name } else { Join-Path $OutputDir $Name } }
$Graph = In-Output $Graph
$OntologyJson = In-Output $OntologyJson
$UnresolvedFile = In-Output $UnresolvedFile
$Previous = "$Graph.previous"

# ---------- log lines, step times and the spinner ----------

# In a terminal a tool's question stays on its own line and the spinner can be drawn. Output
# that goes to a file or a pipe gets plain lines.
$OnConsole = $false
try { $OnConsole = (-not [Console]::IsOutputRedirected) -and [Console]::WindowWidth -gt 40 } catch { }
$Animate = $OnConsole -and -not $NoSpinner

function Stamp { Write-Host ('[{0:HH:mm:ss}] ' -f (Get-Date)) -NoNewline -ForegroundColor DarkGray }

function Log([string]$Text, [string]$Color = '') {
    # One log line, starting with the time.
    Stamp
    if ($Color) { Write-Host $Text -ForegroundColor $Color } else { Write-Host $Text }
}

function Format-Span([TimeSpan]$Span) {
    if ($Span.TotalSeconds -lt 60) { return '{0:0.0}s' -f $Span.TotalSeconds }
    '{0}m {1:00}s' -f [int][math]::Floor($Span.TotalMinutes), $Span.Seconds
}

$Timings = New-Object System.Collections.ArrayList
$StepName = ''
$StepStart = $ScanStart

function Complete-Step {
    # Say how long the step that is ending took, and keep it for the list at the end.
    if (-not $script:StepName) { return }
    $took = (Get-Date) - $script:StepStart
    [void]$script:Timings.Add(@{ Step = $script:StepName; Took = $took })
    Log "Took $(Format-Span $took)" DarkGreen
    $script:StepName = ''
}

function Step($Title) {
    Complete-Step
    Write-Host ''
    Log "=== $Title ===" Cyan
    $script:StepName = $Title
    $script:StepStart = Get-Date
}

$Spinner = @{ Width = 0; Frame = 0 }  # how much of the spinner's line is in use, and the frame to draw next

function Clear-Spinner {
    if ($Spinner.Width) { Write-Host ("`r" + (' ' * $Spinner.Width) + "`r") -NoNewline; $Spinner.Width = 0 }
}

function Show-Spinner([string]$Label, [datetime]$Since) {
    # An arrow that runs back and forth between brackets and changes colour each time it turns,
    # then the step and how long it has been running.
    $room = 8
    $at = $Spinner.Frame % (2 * $room)
    $arrow = '==>'
    if ($at -ge $room) { $at = 2 * $room - $at; $arrow = '<==' }
    $color = ('Cyan', 'Magenta', 'Yellow', 'Green')[[int][math]::Floor($Spinner.Frame / $room) % 4]
    $ran = (Get-Date) - $Since
    $tail = ' {0}  {1}:{2:00}' -f $Label, [int][math]::Floor($ran.TotalMinutes), $ran.Seconds
    $fits = [Console]::WindowWidth - $room - $arrow.Length - 3
    if ($tail.Length -gt $fits) { $tail = $tail.Substring(0, [math]::Max(0, $fits)) }
    Write-Host "`r[" -NoNewline -ForegroundColor DarkGray
    Write-Host ((' ' * $at) + $arrow + (' ' * ($room - $at))) -NoNewline -ForegroundColor $color
    Write-Host ']' -NoNewline -ForegroundColor DarkGray
    Write-Host $tail -NoNewline
    $Spinner.Width = $room + $arrow.Length + 2 + $tail.Length
    $Spinner.Frame++
}

function Format-Argument([string]$Argument) {
    # One argument for a command line that cmd.exe passes on: quoted unless it is plainly safe.
    if ($Argument -match '"') { throw "An argument with a double quote in it cannot be passed on: $Argument" }
    if ($Argument -match '^[\w\-./:\\=+@]+$') { return $Argument }
    '"' + ($Argument -replace '(\\+)$', '$1$1') + '"'
}

function Invoke-Tool {
    # Run a k-graph command; stop unless its exit code is allowed. Its output is read here, so
    # that each line gets the time and the spinner can be drawn while it works. The command still
    # reads the keyboard itself: a line it leaves unfinished is a question, shown as it is while
    # the spinner waits for the answer. -Serving is for a command that runs until it is stopped.
    param([string]$Name, [string[]]$ToolArgs, [int[]]$Allow = @(0), [switch]$Serving)

    $tool = (Get-Command $Name -CommandType Application | Select-Object -First 1).Source
    $command = (@($tool) + $ToolArgs | ForEach-Object { Format-Argument $_ }) -join ' '
    $start = New-Object System.Diagnostics.ProcessStartInfo
    # cmd.exe sends the command's error output down the same pipe as its other output, so the
    # lines arrive in the order they were written.
    $start.FileName = $env:ComSpec
    $start.Arguments = "/d /s /c `"$command 2>&1`""
    $start.WorkingDirectory = (Get-Location -PSProvider FileSystem).ProviderPath
    $start.UseShellExecute = $false
    $start.RedirectStandardOutput = $true
    $start.StandardOutputEncoding = [System.Text.Encoding]::UTF8
    $start.EnvironmentVariables['PYTHONUNBUFFERED'] = '1'  # lines arrive as they are printed
    $start.EnvironmentVariables['PYTHONIOENCODING'] = 'utf-8'
    $process = [System.Diagnostics.Process]::Start($start)

    $reader = $process.StandardOutput
    $buffer = New-Object char[] 4096
    $task = $reader.ReadAsync($buffer, 0, 4096)
    $text = ''           # output read but not shown yet: an unfinished line
    $arrived = Get-Date  # when the last of it arrived
    $open = $true
    $since = Get-Date    # what the spinner's clock counts from
    $asking = $false     # an unfinished line is on screen as a question
    $ended = $null
    try {
        while ($open) {
            $read = $false
            while ($open -and $task.IsCompleted) {
                $count = $task.Result
                if ($count -eq 0) { $open = $false; break }
                $text += [string]::new($buffer, 0, $count)
                $arrived = Get-Date
                $task = $reader.ReadAsync($buffer, 0, 4096)
                $read = $true
            }
            while ($text) {
                $end = $text.IndexOf("`n")
                if ($end -ge 0) {
                    $line = $text.Substring(0, $end).TrimEnd("`r")
                    $text = $text.Substring($end + 1)
                    $question = $false
                } else {
                    # No line end yet: more is coming, or (after a moment) it is a question, or
                    # the command ended without one.
                    if ($open -and ((Get-Date) - $arrived).TotalMilliseconds -lt 300) { break }
                    $line = $text
                    $text = ''
                    $question = $open -and $OnConsole
                }
                Clear-Spinner
                # The Enter that ends an answer moves the cursor to a new line. Until then, more
                # text carries on the question's line.
                $carriesOn = $asking -and [Console]::CursorLeft -ne 0
                if ($asking -and -not $carriesOn) { $since = Get-Date }
                if (-not $carriesOn) { Stamp }
                if ($question) {
                    Write-Host $line -NoNewline -ForegroundColor Yellow
                    [Console]::CursorVisible = $true
                } else { Write-Host $line }
                $asking = $question
            }
            if (-not $open) { break }
            if ($process.HasExited) {
                # Something the command started may still hold its output open: do not wait for that.
                if (-not $ended) { $ended = Get-Date } elseif (((Get-Date) - $ended).TotalSeconds -gt 2) { break }
            }
            if ($read) { continue }
            if ($asking -and [Console]::CursorLeft -eq 0) { $asking = $false; $since = Get-Date }  # answered
            if ($Animate -and -not $asking -and -not $Serving) {
                [Console]::CursorVisible = $false
                Show-Spinner $script:StepName $since
            }
            Start-Sleep -Milliseconds 100
        }
    } finally {
        try { Clear-Spinner; if ($OnConsole) { [Console]::CursorVisible = $true } } catch { }
        if (-not $process.HasExited) { try { $process.Kill() } catch { } }  # stopped with Ctrl+C: the command stops too
    }
    $process.WaitForExit()
    if ($Allow -notcontains $process.ExitCode) { throw "$Name exited with $($process.ExitCode)" }
}

# ---------- the scan ----------

# Activate the k-graph virtual environment (.venv at the repository root) unless one is active.
if (-not $env:VIRTUAL_ENV) {
    $Activate = Join-Path (Split-Path -Parent $PSScriptRoot) '.venv\Scripts\Activate.ps1'
    if (-not (Test-Path $Activate)) { throw "No virtual environment active and none found at $Activate" }
    . $Activate
    Log "Activated $env:VIRTUAL_ENV"
}

# Command-line tools are created when the package is installed, so a venv installed before a
# tool was added lacks it. Reinstall (editable, so it is quick) if any are missing.
$Tools = 'k-graph', 'k-graph-ontology', 'k-graph-diff', 'k-graph-mcp', 'k-graph-bench', 'k-graph-explore'
if ($Tools | Where-Object { -not (Get-Command $_ -ErrorAction SilentlyContinue) }) {
    Log 'Some k-graph tools are missing; reinstalling the package...'
    python -m pip install -q -e (Split-Path -Parent $PSScriptRoot)
    if ($LASTEXITCODE -ne 0) { throw 'pip install failed' }
}

Step 'Keep the previous graph for the diff'
$HavePrevious = Test-Path $Graph
if ($HavePrevious) { Copy-Item $Graph $Previous -Force; Log "Saved $Graph as $Previous" }
else { Log 'No earlier graph; the diff will be skipped.' }

Step 'Generate the graph (about 2-3 minutes)'
Invoke-Tool k-graph @($Repository, '--output', $Graph, '--unresolved-file', $UnresolvedFile)

Step 'Verify the graph against the repository'
# Exit 1 means the repository changed since the build; report it, keep going.
Invoke-Tool k-graph @($Repository, '--output', $Graph, '--verify') -Allow 0, 1

Step 'Terms left unlinked because too many files define them'
Invoke-Tool k-graph @($Repository, '--output', $Graph, '--unresolved')
Log "The full list of unlinked terms is in $UnresolvedFile"

Step 'Ontology'
$OntologyArgs = @($Graph, '--output', $OntologyJson)
if (Test-Path $Rules) { $OntologyArgs += @('--rules', $Rules); Log "Using rules from $Rules" }
else { Log "No rules file at $Rules; grouping by folder." }
Invoke-Tool k-graph-ontology $OntologyArgs

if (-not $NoSuggest) {
    Step 'Ask a model to propose ontology rules'
    # --suggest only drafts rules, so it is a step of its own. With a rules file it proposes lines
    # to add to that file; without one, or with -FromScratch, a whole file that ignores it. With
    # -Deepen N it then runs up to N rounds of dividing the groups that still hold more than 10
    # entities, a few groups per request (with a rules file, only that is asked). Exit 1 means no usable
    # answer and 2 that nothing was sent; report it, keep going.
    $SuggestArgs = @($Graph, '--suggest')
    if ($FromScratch) { Log 'Proposing a whole rules file; the one in the repository is not sent.' }
    elseif (Test-Path $Rules) { $SuggestArgs += @('--rules', $Rules) }
    if ($Deepen -gt 0) { $SuggestArgs += @('--deepen', "$Deepen") }
    Invoke-Tool k-graph-ontology $SuggestArgs -Allow 0, 1, 2
}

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

Complete-Step
Write-Host ''
Log 'How long each step took:' Cyan
foreach ($Timing in $Timings) { Log ('{0,8}  {1}' -f (Format-Span $Timing.Took), $Timing.Step) }
Log ('{0,8}  in all' -f (Format-Span ((Get-Date) - $ScanStart))) Green

if (-not $NoExplore) {
    Step 'Open the explorer'
    $ExploreArgs = @($Graph, '--repository', $Repository)
    if (Test-Path $Rules) { $ExploreArgs += @('--ontology', $Rules) }
    Invoke-Tool k-graph-explore $ExploreArgs -Serving
}
