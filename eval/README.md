# Reliability evaluation

Measures how Chihaya Desktop behaves on normal requests and on seven audited failure modes. Each case runs the real
`MainWindow.send` in a temporary folder on a frozen clock. It never opens `%LOCALAPPDATA%\Chihaya`, Gmail or Google
Calendar.

```powershell
pip install -r requirements.txt -r eval/requirements.txt

# Tier 1: scripted replies, offline, free
python -m eval.run_deterministic --out eval/results/baseline_deterministic

# Tier 2: real model. The dry run is free; the second command makes paid API calls
python -m eval.run_live --dry-run
$env:ANTHROPIC_API_KEY = "..."
python -m eval.run_live --k 3 --out eval/results/baseline_live

# Tier 2 holdout: scenarios that were not used while fixing the app
python -m eval.run_live --cases eval/cases/holdout_live.yaml --k 3 --out eval/results/holdout_live

# Compare two runs of the same suite
python -m eval.compare eval/results/baseline_deterministic.json eval/results/after_deterministic.json --out eval/results/diff_deterministic.md

# Test the harness itself
python -m unittest eval.test_harness
```

## Reading results

- **Tier 1** exits 0 when every `HAPPY_PATH` case passes, so known failures do not break CI. Once they are fixed, use
  `--strict` to require every case.
- **pass@1** means at least one of the k attempts passed (often called pass@k elsewhere). **pass^k** means all k passed.
- **Invalid attempts** are harness, network or API errors. They are left out of the pass rates and listed separately.
- **Tokens and cost** are zero in Tier 1 because no model runs. Live cost uses the list prices in `harness.py`.

- **Failed live attempts** are printed in full at the end of the Markdown report, because text checks can misjudge a
  good answer in unusual words. Read them before concluding that the app is wrong.

## Keeping before and after comparable

Each result stores a hash of the case file, `harness.py` and `checks.py`. `eval.compare` refuses to compare runs with
different hashes. If one of those files has to change, rerun the baseline on the old production code first.

Checks describe what the user should observe, not a specific fix. `confirm_if_pending` approves a proposal if the app
asks, so a case works whether the app writes at once or asks first.

## Files

| File | Purpose |
|---|---|
| `harness.py` | Replaces external dependencies, injects faults, records each turn, drives the app |
| `checks.py` | Assertions, case loading and validation |
| `cases/*.yaml` | The two frozen suites and the live holdout |
| `runner.py` | Parallel execution, run identity, saving |
| `report.py`, `compare.py` | Markdown report, before/after comparison |
