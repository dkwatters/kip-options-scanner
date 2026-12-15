# Perspectives milestone: 3 questions x 3 setups, then free scoring, ticker check and blind-grading sheet.
# Estimated cost: about $5.25 (per question: perspectives council ~$0.85, plain council ~$0.70, GPT-5.4 alone ~$0.20).
# Estimated time: 35-45 minutes. Keys come from the repo .env (OPENROUTER_API_KEY, TRADIER_API_TOKEN, TRADIER_ENVIRONMENT).
#
# Run from the repo folder:   powershell -ExecutionPolicy Bypass -File scripts\run_lens_milestone.ps1
# Re-running starts a new set of answers; delete data\research\milestone first if you want a clean slate.

$base = "data\research\milestone"
$crypto = "Which publicly traded companies are positioned to help organizations find and fix weaknesses in cryptography already running in production, as AI makes those weaknesses faster and cheaper to discover and exploit? Exclude quantum-computing threats and post-quantum migration."
$questions = @(
    @{ name = "cyber";   label = "Cybersecurity";  ask = @("--benchmark", "critical-infrastructure-cybersecurity") },
    @{ name = "fintech"; label = "Fintech";        ask = @("--benchmark", "fintech") },
    @{ name = "crypto";  label = "Cryptography";   ask = @("--question", $crypto) }
)
$setups = @(
    @{ name = "perspectives"; extra = @("--lenses") },
    @{ name = "plain";        extra = @() },
    @{ name = "gpt-alone";    extra = @("--single", "openai/gpt-5.4") }
)

$failed = @()
foreach ($q in $questions) {
    foreach ($s in $setups) {
        $out = Join-Path $base "$($q.name)\$($s.name)"
        Write-Host "`n===== $($q.label): $($s.name) =====" -ForegroundColor Cyan
        python scripts/council_debug_run.py @($q.ask) @($s.extra) --output-dir $out
        if ($LASTEXITCODE -ne 0) {
            Write-Warning "$($q.label) / $($s.name) reported errors; see the output above."
            $failed += "$($q.label) / $($s.name)"
        }
    }
}

Write-Host "`n===== Scores (cyber and fintech have answer keys; cryptography does not) =====" -ForegroundColor Cyan
python scripts/rescore_rce_artifacts.py $base
Write-Host "`n===== Ticker check =====" -ForegroundColor Cyan
python scripts/check_research_tickers.py $base

function Latest($folder) {
    $file = Get-ChildItem (Join-Path $base $folder) -Filter "council-*.json" -ErrorAction SilentlyContinue |
        Sort-Object LastWriteTime | Select-Object -Last 1
    if ($file) { return $file.FullName } else { return $null }
}

$pairs = @()
foreach ($q in $questions) {
    $p = Latest "$($q.name)\perspectives"
    foreach ($other in @("plain", "gpt-alone")) {
        $o = Latest "$($q.name)\$other"
        if ($p -and $o) { $pairs += @("--pair", "$($q.label) vs $other", $p, $o) }
    }
}
if ($pairs.Count -gt 0) {
    Write-Host "`n===== Blind-grading sheet =====" -ForegroundColor Cyan
    python scripts/blind_grade.py make --out "$base\grading" --force @pairs
}

if ($failed.Count -gt 0) {
    Write-Warning ("Runs with errors: " + ($failed -join "; "))
} else {
    Write-Host "`nAll 9 runs finished." -ForegroundColor Green
}
