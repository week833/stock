[CmdletBinding()]
param(
    [Parameter(Mandatory = $true)][ValidateSet('full', 'global')][string]$Mode,
    [int]$MaxAttempts = 3,
    [int]$RetryDelaySeconds = 1800,
    [int]$LocalErrorRetryDelaySeconds = 60,
    [int]$MaxWallMinutes = 330,
    [int]$GlobalMaxAttempts = 2,
    [int]$GlobalRetryDelaySeconds = 60,
    [int]$GlobalMaxWallMinutes = 39,
    [int]$GlobalRunReserveSeconds = 1500,
    [switch]$DryRun
)
# Central market-data update wrapper for the pre-open daily schedule (ADR-0008).
#   full   : enabled-route incremental update (prices, chips, global, revenue, ...). Retries when the
#            exit code is not 0 (success) or 10 (published with a partial route), except 27
#            (publication/refinement incomplete for this scope; a same-night retry repeats it) and 28.
#            A retry is started only if the last attempt's duration still fits inside MaxWallMinutes
#            (below the task's 6h limit), so an attempt is never killed mid-run by the scheduler.
#            A deterministic local failure (the attempt printed [PublishedCoverageError] or
#            [CurrentScopeChanged]) is retried after LocalErrorRetryDelaySeconds: waiting cannot change
#            it, and the failed attempt has already committed what the retry needs (2026-11-07).
#            The updater itself waits up to 30 min for a busy writer lock on the first attempt
#            (TWSTOCK_UPDATER_WRITER_WAIT_SECONDS default); retries already waited RetryDelaySeconds
#            here, so attempts 2+ run with a zero lock wait and keep the old retry timeline
#            (a waited attempt plus a long run could otherwise reach the 6h task limit; 2026-11-12).
#   global : single-route update of global_market_history (last night's US close). One retry
#            (GlobalMaxAttempts) after GlobalRetryDelaySeconds when the exit code is not 0 or 10,
#            with the same 27/28 exceptions (2026-11-21). The scheduled task is stopped after 40
#            minutes and a complete run has taken up to 1405 s, so the retry is started only if
#            the update can still begin within GlobalMaxWallMinutes minus GlobalRunReserveSeconds
#            of this wrapper's start (06:44 for a 06:30 start). It covers a first attempt that
#            fails within about 13 minutes, not one that used up the 900 s writer-lock wait.
#            The retry's own writer-lock wait is limited to what is left of that window
#            (never more than the updater's 900 s).
# Both run D:\TWStockUpdater with its own venv and TWSTOCK_UPDATER_ROOT=D:\TWStockData\updater_runtime,
# exactly the commands documented in PREOPEN_DAILY_SCHEDULE_PLAN_20261018.md. ASCII only on purpose.

Set-StrictMode -Version 2.0
$ErrorActionPreference = 'Stop'

$updaterRoot = 'D:\TWStockUpdater'
$python = Join-Path $updaterRoot 'runtime\.venv\Scripts\python.exe'
$runtimeRoot = 'D:\TWStockData\updater_runtime'
$logDir = 'D:\TWStockData\program_data\stock_daily_preopen\logs'
$okExitCodes = @(0, 10)

foreach ($required in @($updaterRoot, $python, $runtimeRoot)) {
    if (-not (Test-Path -LiteralPath $required)) { throw "Required path is missing: $required" }
}
if ($Mode -eq 'global') { $MaxAttempts = $GlobalMaxAttempts }

$arguments = @('-B', '-m', 'twstock_updater', 'update', '--mode', 'incremental')
if ($Mode -eq 'global') { $arguments += @('--routes', 'global_market_history') }
$arguments += '--headless'

$env:PYTHONPATH = Join-Path $updaterRoot 'src'
$env:TWSTOCK_UPDATER_ROOT = $runtimeRoot
Remove-Item Env:\TWSTOCKUPDATER_ROOT -ErrorAction SilentlyContinue   # user env var conflicts with the one above
$env:PYTHONDONTWRITEBYTECODE = '1'
$env:PYTHONUTF8 = '1'
$env:PYTHONIOENCODING = 'utf-8'

New-Item -ItemType Directory -Force -Path $logDir | Out-Null
$stamp = Get-Date -Format 'yyyyMMdd_HHmmss'
$logPath = Join-Path $logDir ("central_{0}_{1}.log" -f $Mode, $stamp)

function Write-Log {
    param([string]$Message)
    $line = "{0} {1}" -f (Get-Date -Format 'yyyy-MM-dd HH:mm:ss'), $Message
    Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8
    Write-Host $line
}

$collectionDoc = Get-Content -LiteralPath (Join-Path $updaterRoot "config\route_registry.json") -Raw -Encoding UTF8 | ConvertFrom-Json
$activeRows = @($collectionDoc.shared_raw_requirements | Where-Object { $_.enabled -eq $true })
$disabledRows = @($collectionDoc.shared_raw_requirements | Where-Object { $_.enabled -eq $false })
$collectionMessage = [System.Text.Encoding]::UTF8.GetString([Convert]::FromBase64String("5pS26ZuG5pS/562W77ya5a+m6Zqb5oqT5Y+WezB96aCF44CB5YGc5pS2ezF96aCF77yb5a+m6Zqb5oqT5Y+W6Lev55Sx77yaezJ9"))
Write-Log ($collectionMessage -f $activeRows.Count, $disabledRows.Count, (($activeRows | ForEach-Object { $_.route_id }) -join ","))
Write-Log ("mode={0} cwd={1} python={2} args={3}" -f $Mode, $updaterRoot, $python, ($arguments -join ' '))
if ($DryRun) {
    Write-Log 'dry-run: no update executed'
    exit 0
}

Set-Location -LiteralPath $updaterRoot
# Python writes UTF-8 (PYTHONIOENCODING); decode it as UTF-8, not the console code page.
try { [Console]::OutputEncoding = New-Object System.Text.UTF8Encoding($false) }
catch { Write-Log ("WARN: console output encoding not set: {0}" -f $_.Exception.Message) }
$wallStart = Get-Date
$exitCode = 1
$globalRetryLockWait = 0
try {
    for ($attempt = 1; $attempt -le $MaxAttempts; $attempt++) {
        Write-Log ("attempt {0}/{1} start" -f $attempt, $MaxAttempts)
        if ($attempt -gt 1 -and $Mode -eq 'global') {
            # The retry may wait for the writer lock only while the update can still start in time.
            $env:TWSTOCK_UPDATER_WRITER_WAIT_SECONDS = [string]$globalRetryLockWait
            Write-Log ("retry: updater writer-lock wait limited to {0}s (TWSTOCK_UPDATER_WRITER_WAIT_SECONDS)" -f $globalRetryLockWait)
        }
        elseif ($attempt -gt 1) {
            # This loop already waited before the retry: no second wait inside the updater.
            $env:TWSTOCK_UPDATER_WRITER_WAIT_SECONDS = '0'
            Write-Log 'retry: updater writer-lock wait disabled (TWSTOCK_UPDATER_WRITER_WAIT_SECONDS=0)'
        }
        $attemptStart = Get-Date
        $nativeFailure = $null
        $localFailure = $false
        $previousErrorPreference = $ErrorActionPreference
        try {
            # Windows PowerShell 5 turns redirected native stderr into errors.
            # Preserve the stream and the process exit; log I/O still fails fast.
            $ErrorActionPreference = 'Continue'
            $global:LASTEXITCODE = $null
            & $python @arguments 2>&1 | ForEach-Object {
                $line = [string]$_
                if ($line.Contains('[PublishedCoverageError]') -or $line.Contains('[CurrentScopeChanged]')) { $localFailure = $true }
                Add-Content -LiteralPath $logPath -Value $line -Encoding UTF8 -ErrorAction Stop
            }
            $exitCode = if ($null -eq $global:LASTEXITCODE) { 1 } else { [int]$global:LASTEXITCODE }
        }
        catch {
            $nativeFailure = $_.Exception.Message
            $exitCode = 1
        }
        finally {
            $ErrorActionPreference = $previousErrorPreference
        }
        Write-Log ("attempt {0}/{1} exit={2}" -f $attempt, $MaxAttempts, $exitCode)
        if ($null -ne $nativeFailure) {
            Write-Log ("FAILED: native invocation or log write failed: {0}" -f $nativeFailure)
            break
        }
        if ($exitCode -eq 10) {
            Write-Log 'PARTIAL: usable data published or retained; exit=10; not a complete 25-route update'
        }
        if ($okExitCodes -contains $exitCode) { break }
        if ($exitCode -eq 28) {
            Write-Log 'WAITING_CAPACITY: stopping automatic retries; non-success exit preserved'
            break
        }
        if ($exitCode -eq 27) {
            Write-Log 'PUBLICATION_INCOMPLETE: exit=27; stopping automatic retries (same scope repeats it); non-success exit preserved'
            break
        }
        if ($attempt -lt $MaxAttempts -and $Mode -eq 'global') {
            # 06:30 run: retry only while the update can still start early enough to finish before
            # the scheduler stops the task; an attempt is never started to be killed mid-run.
            $delay = $GlobalRetryDelaySeconds
            $latestUpdateStart = $wallStart.AddMinutes($GlobalMaxWallMinutes).AddSeconds(-$GlobalRunReserveSeconds)
            $globalRetryLockWait = [int][Math]::Floor(($latestUpdateStart - (Get-Date).AddSeconds($delay)).TotalSeconds)
            if ($globalRetryLockWait -lt 0) {
                Write-Log ("NO_TIME_FOR_RETRY: the update could no longer start by {0:HH:mm:ss} ({1}-minute budget minus {2}s run reserve); non-success exit preserved" -f $latestUpdateStart, $GlobalMaxWallMinutes, $GlobalRunReserveSeconds)
                break
            }
            $globalRetryLockWait = [Math]::Min($globalRetryLockWait, 900)
            Write-Log ("waiting {0}s before retry" -f $delay)
            Start-Sleep -Seconds $delay
        }
        elseif ($attempt -lt $MaxAttempts) {
            $delay = if ($localFailure) { $LocalErrorRetryDelaySeconds } else { $RetryDelaySeconds }
            $attemptSeconds = ((Get-Date) - $attemptStart).TotalSeconds
            $projectedEnd = (Get-Date).AddSeconds($delay + $attemptSeconds)
            if ($projectedEnd -gt $wallStart.AddMinutes($MaxWallMinutes)) {
                Write-Log ("NO_TIME_FOR_RETRY: last attempt took {0:N0}s; a retry would end after the {1}-minute budget; non-success exit preserved" -f $attemptSeconds, $MaxWallMinutes)
                break
            }
            if ($localFailure) { Write-Log 'LOCAL_ERROR: deterministic local failure; short retry delay' }
            Write-Log ("waiting {0}s before retry" -f $delay)
            Start-Sleep -Seconds $delay
        }
    }
}
finally {
    Write-Log ("final exit={0}" -f $exitCode)
}
exit $exitCode
