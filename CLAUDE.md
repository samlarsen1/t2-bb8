# T2-BB8

uv project (Python 3.12), `src/t2bb8`: harvests Trading212 instrument + exchange metadata into `./data`.

## System context

Part of the T2 droid system. The hub repo is `../t2-hq`:
read its `ARCHITECTURE.md` and `PLAN.md` before changing how this repo interacts with the others.
Repos sit side by side in one development directory (`$T2_SRC`) and one apps directory (`$T2_APPS`).

- `../t2-d2`: buys dips; places buy orders on its own timers
- `../t2-k2`: harvests gains from overbought holdings; places sell orders
- `../t2-3po`: advisory council; reviews theses, strategy and configuration; read-only
- `../t2-hq`: hub; plan, architecture, orchestrator and Telegram interface

T2-BB8 supplies the list of instruments Trading212 offers. `t2-3po` uses it to check that any holding it suggests exists, with the exact Trading212 ticker.
This repo must keep working standalone: never import a sibling repo's code. Changes to the
shared droid contract (run reports, exit codes, locks) are agreed in `t2-hq` first.

## Commands

```bash
.venv/bin/pytest                         # tests (tests/)
.venv/bin/pre-commit run --all-files     # detect-secrets, ruff, bandit, semgrep, pip-audit, mypy --strict, pytest
uv sync                                  # install/update deps (uv.lock)
uv run t2bb8-harvest [--data-dir DIR] [--min-age-hours H] [--force]    # harvest (needs .env with T212_API_KEY / T212_API_SECRET)
```

## Rules

- **README.md is the developer entry point**: any new run/setup/test/lint command, output file or env var must be documented there with copy-paste-ready commands (Quick Start, Local Setup, Output, Tests, Linters, Env Vars table, Troubleshooting).
- **Never commit secrets.** Secrets live in `.env` (gitignored); document vars in `.env.example` with placeholders. Don't log exception messages that may contain sensitive data. Tests must never read `.env`.
- **Harvested data in `data/` is never committed** (gitignored apart from `.gitkeep`); only code and configuration go to GitHub. Outputs must never include credentials or account details (the manifest records only the base URL).
- Keep every attribute the API returns: models use `extra="allow"` and records keep the raw keys.
- Outputs are only `instruments.json`, `exchanges.json`, `manifest.json` and `last-run.txt` (replaced last, UTC ISO timestamp). Each run downloads and checks everything before replacing the previous ones; a failed or empty harvest leaves them unchanged. No CSV output. Replacing and deleting must only match those names (and their temp files), never other files in the data dir.
- **Follow the T2 droid contract** (t2-hq `CONTRACT.md`): every run writes a run report and exits 0/1/2/3, runs take the run lock and, before any Trading212 call, the shared `t212_lock()`. `t2contract.py` is vendored from t2-hq: never edit it here; change it in t2-hq and run `bin/t2-contract sync`.
- Respect Trading212 rate limits (instruments 1 req/50s, exchanges 1 req/30s); don't add loops that hammer the API. Retries never come sooner than the endpoint's interval (`ENDPOINT_INTERVALS` in `client.py`), and the CLI skips a harvest when `last-run.txt` is under `--min-age-hours` old. Keep both.
- Style: ruff (line length 100), full type hints passing `mypy --strict`, Google-style docstrings on public APIs, structured logging, specific exceptions — never swallow silently.
- Tests: add for every feature/fix under `tests/`. Mock all external APIs with realistic payloads, including error cases (timeouts, 5xx, rate limits).
- **Only a new version is deployed.** A pull request that changes the code, its dependencies or anything
  else that gets deployed raises the version in `pyproject.toml` (and `uv.lock`). The `New version`
  check enforces it: never skip or loosen it. `version.yml` is a copy; the original is in `t2-hq`.
- Git: atomic commits, clear messages, no force-push to shared branches. Commit only on `feature/<name>`, `bug/<name>`, `task/<name>` or `hotfix/<name>` branches (lowercase-with-hyphens); never directly on `main`.
- Keep changes scoped — no unrelated refactors alongside fixes.
