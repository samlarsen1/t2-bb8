# T2-BB8 — Trading212 Instrument Harvester

<p align="center"><img src="docs/images/t2-bb8.jpg" width="320" alt="t2-bb8: a robot cube; it has a wide lens, and its screen shows a radar and the word SCAN"></p>

Harvests every instrument Trading212 offers — its Trading212 ticker, market ticker symbol, name,
ISIN, type, currency, exchange and every other attribute the API returns — plus the exchange
list, and stores them under `./data`.

Sibling of `t2-d2`, with the same guardrails.

## Part of the T2 system

This repo is one of the T2 droids, coordinated from the `t2-hq` repo, which holds the system
architecture (`ARCHITECTURE.md`) and plan (`PLAN.md`). All the T2 repos live under the same
GitHub owner as this one.

| Repo | Role |
|---|---|
| `t2-d2` | buys dips; places buy orders on its own timers |
| `t2-k2` | harvests gains from overbought holdings; places sell orders |
| **t2-bb8** (this repo) | harvests the Trading212 instrument list; metadata only |
| `t2-3po` | advisory council; reviews theses, strategy and configuration; read-only |
| `t2-hq` | hub: plan, architecture, and the orchestrator and Telegram interface |

T2-BB8 supplies the list of instruments Trading212 offers. `t2-3po` uses it to check that any holding it suggests exists, with the exact Trading212 ticker. It runs on its own and doesn't need the other repos to be running.

---

## Architecture

```
t2-bb8/
├── src/t2bb8/
│   ├── cli.py       # `t2bb8-harvest` entrypoint: locks, run report, exit codes
│   ├── config.py    # env var settings (T212_*)
│   ├── client.py    # Trading212 metadata client, retries + rate-limit handling
│   ├── models.py    # pydantic models (extra attributes are kept)
│   ├── harvest.py   # fetch → validate → join exchanges → replace previous outputs
│   ├── storage.py   # atomic JSON/text writers
│   └── t2contract.py  # vendored from t2-hq: run reports, exit codes, locks
├── deploy/systemd/  # unit templates installed by t2-hq's bin/t2-deploy
├── tests/           # mocked-API tests
└── data/            # output (local only, not committed)
```

Each run calls two Trading212 endpoints:

| Endpoint | Rate limit | Gives |
|----------|-----------|-------|
| `GET /api/v0/equity/metadata/instruments` | 1 request / 50s | Every tradeable instrument |
| `GET /api/v0/equity/metadata/exchanges` | 1 request / 30s | Exchanges and their working schedules |

Instruments are linked to exchanges through `workingScheduleId`.

---

## Quick Start

### Prerequisites
- Python 3.12+
- [uv](https://github.com/astral-sh/uv) package manager
- Trading212 API key and secret with the **Metadata** permission (live or demo)

### Local Setup

```bash
# Install
uv sync

# Copy and fill in secrets
cp .env.example .env

# Harvest into ./data
uv run t2bb8-harvest

# Harvest somewhere else
uv run t2bb8-harvest --data-dir /tmp/t212-data

# Harvest again even though the last harvest was recent
uv run t2bb8-harvest --force
```

### Staying inside the rate limits

The harvester is deliberately conservative, so the shared Trading212 key is never blocked:

- **One harvest a day at most.** If the data directory's `last-run.txt` is less than 20 hours old,
  the run logs `harvest_skipped` and exits 0 without calling Trading212 or touching the data.
  Change the threshold with `--min-age-hours`, or pass `--force`. A missing or unreadable
  `last-run.txt` never blocks a run.
- **Two requests per harvest:** one to each endpoint, one after the other.
- **No retry inside an endpoint's window.** A failed, timed-out or rate-limited request may still
  count against the limit, so a retry waits at least the endpoint's interval plus 1s (51s for
  instruments, 31s for exchanges). It waits longer if the server's `Retry-After` or
  `x-ratelimit-reset` header asks for more, up to 120s.
- **Three attempts at most** per endpoint, so a run that keeps failing stops after about two minutes
  of waiting instead of hammering the API.

A normal run takes a few seconds.

### Output

Each run downloads and checks everything first, then replaces the previous run's files in the data
directory:

| File | Contents |
|------|----------|
| `data/instruments.json` | One object per instrument: every API attribute (original camelCase keys) plus `exchangeId` and `exchangeName`, sorted by `ticker` |
| `data/exchanges.json` | Each exchange's `id`, `name`, `workingScheduleIds` and `instrumentCount` |
| `data/manifest.json` | Run time, base URL, counts (including skipped or unmatched instruments) and instrument types |
| `data/last-run.txt` | UTC timestamp of the last successful run, e.g. `2026-11-13T20:57:10.123456+00:00` |

Ticker fields:

| Field | Example | Meaning |
|-------|---------|---------|
| `ticker` | `AAPL_US_EQ`, `VODl_EQ` | Trading212's ticker, used in all other Trading212 API calls |
| `shortName` | `AAPL`, `VOD` | The instrument's ticker symbol on its exchange |

Only files with the four names above are replaced (and their leftover temp files deleted), so
anything else in `--data-dir` is left alone. If the download fails, or the answer is malformed or
has no valid instruments or no exchanges, the run exits `1` and the previous files stay as they
were; re-run it once the problem is fixed. All four files are written to temp files before any is
replaced, so a full disk doesn't affect the previous files either. `last-run.txt` is replaced last,
so it always holds the time of the last run that fully succeeded, and a failed run never makes the
next one skip as recent.

Instruments that fail validation (for example, no `ticker`) are skipped, logged as
`instrument_invalid`, and counted in `manifest.json`.

Harvested data is not committed: `data/` is gitignored apart from `.gitkeep`, so only code and
configuration go to GitHub. Run `uv run t2bb8-harvest` to rebuild it on any machine.

### Run reports, exit codes and locks

T2-BB8 follows the T2 droid contract (t2-hq `CONTRACT.md`):

- **Run report.** Every run writes a JSON report to `var/runs/<UTC timestamp>-<command>.json`
  (or `$T2_RUNS_DIR`). It records the version, command, start and end time, dry-run flag, status,
  exit code, a one-line summary and errors. Its `result` holds the counts from `manifest.json` and the data directory. `--report PATH` writes it somewhere else.
- **Exit codes:** `0` success, `1` the run failed, `2` configuration or usage error, `3` skipped
  (a recent harvest, or a lock is held).
- **One run at a time.** A second run while one is in progress exits `3` at once.
- **The Trading212 account is shared.** Before calling Trading212 a run waits for the account lock,
  which every droid takes, so droids on independent timers don't trip the per-account rate limits.
  If it is still held after 10 minutes (`T2_T212_LOCK_TIMEOUT`, in seconds), the run exits `3`.

Locks live in `/run/user/<uid>/t2` (or `$T2_LOCK_DIR`).

```bash
uv run t2bb8-harvest
ls var/runs/
```

### Development

```bash
# Install and enable pre-commit hooks (run once after cloning)
uv sync
.venv/bin/pre-commit install

# Hooks run automatically on commit: detect-secrets, ruff, bandit, semgrep, pip-audit, mypy, pytest,
# plus a branch name check (see Branch naming below)
# To run manually against all files:
.venv/bin/pre-commit run --all-files
```

### Tests

```bash
.venv/bin/pytest -v
```

All Trading212 calls are mocked with realistic payloads, including timeouts, 5xx, 429 and auth
errors. Tests never read `.env`.

### Linters

```bash
.venv/bin/ruff check .
.venv/bin/mypy src/ tests/
```

#### Branch naming

Commit on a branch named after the type of change, in lowercase with hyphens:

| Pattern | Use for |
|---------|---------|
| `feature/<name>` | New behaviour |
| `bug/<name>` | Fixes |
| `task/<name>` | Everything else: config, docs, dependencies, CI |
| `hotfix/<name>` | Urgent fixes |
| `dependabot/...` | Created by Dependabot |

```bash
git switch -c feature/instrument-harvest
```

The `branch-name` hook rejects commits on any other branch, including `main`. The `Branch Name`
GitHub workflow checks pull requests the same way.

#### Vulnerability scanning

These hooks block the commit on any finding:

| Hook | Checks | Runs when |
|------|--------|-----------|
| `bandit` | Insecure Python patterns, medium severity and above (config in `pyproject.toml`) | Python files change |
| `semgrep` | Semgrep's OWASP Top 10 and Python rulesets, fetched from its registry (needs network) | Any file changes |
| `pip-audit` | Every package in `uv.lock` against known advisories (needs network) | Every commit |

```bash
# Run one scanner on its own
.venv/bin/pre-commit run bandit --all-files
.venv/bin/pre-commit run semgrep --all-files
.venv/bin/pre-commit run pip-audit --all-files

# Fix a vulnerable dependency, then re-run pip-audit
uv lock --upgrade-package <package>
uv sync
```

`detect-secrets` also scans `data/`, but skips lines that are exactly an ISIN field: some ISINs
(e.g. `CA03464C2058`) are all hex characters and would otherwise be flagged as keys.

The [Dependency Audit](.github/workflows/dependency-audit.yml) workflow also runs `pip-audit` daily.
`uv` ignores package versions published in the last 7 days (`exclude-newer` in `pyproject.toml`);
if a fix is too new or you're offline, commit with `SKIP=pip-audit git commit` and upgrade later.
Dependabot keeps GitHub Actions pinned to commit SHAs (`.github/dependabot.yml`).

---

## Deployment

t2-bb8 is deployed with t2-hq's `bin/t2-deploy`, which checks out a release tag in
`$T2_APPS/t2-bb8`, builds its virtual environment and installs the systemd user units in
`deploy/systemd/`:

```bash
# From the t2-hq checkout
bin/t2-deploy release t2-bb8 v0.2.0   # tag a clean, tested main and push the tag
bin/t2-deploy deploy t2-bb8           # deploy the newest tag
bin/t2-deploy status
```

The units run `t2bb8-harvest --data-dir var/data` every Sunday at 06:00 UK time (`t2bb8.timer`).
A run missed while the machine was off or asleep runs at the next start-up. Because of the
20-hour guard, a manual run the day before is skipped, not repeated.

The deploy never creates, reads or edits `.env`: write `$T2_APPS/t2-bb8/.env` from `.env.example`
first, or the deploy stops before enabling anything.

## Environment Variables

| Variable | Description |
|----------|-------------|
| `T212_API_KEY` | Trading212 API key (needs the Metadata permission) |
| `T212_API_SECRET` | Trading212 API secret |
| `T212_BASE_URL` | `https://live.trading212.com` (default) or `https://demo.trading212.com`; any other host is rejected |
| `T2_RUNS_DIR` | Where run reports go (default `var/runs`) |
| `T2_LOCK_DIR` | Where the run and Trading212 locks live (default `/run/user/<uid>/t2`) |
| `T2_T212_LOCK_TIMEOUT` | Seconds to wait for the shared Trading212 lock before skipping (default `600`) |
| `LOG_LEVEL` | `DEBUG`, `INFO` (default), `WARNING` or `ERROR` |

`.env` is read from the directory you run the command in; variables already set in the shell win.

---

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| `config_error` … `Missing required environment variables` | Create `.env` from `.env.example`, or export the variables |
| `t212_api_error` with `status=401` / `403` | Check the key and secret, and that the key has the Metadata permission. Demo keys only work with the demo URL |
| `t212_api_error` with `status=429` | Another process is using the same key; wait a minute and re-run with `--force` |
| `harvest_skipped` with `reason=recent_harvest` | The last harvest is under 20 hours old, so nothing was fetched. Pass `--force` to harvest anyway |
| `t212_payload_invalid` | Trading212 changed the exchanges response; update `models.py` (run with `LOG_LEVEL=DEBUG` for detail) |
| Many `instrument_invalid` warnings | The warnings list the failing fields; update `models.py` to match |
| `harvest_empty` | Trading212 returned no valid instruments or no exchanges, so the previous files were kept. Check for `instrument_invalid` warnings, then re-run later |
| Files in `data/` are older than the last run | That run failed and kept the previous files; check the log, fix the cause and re-run |
