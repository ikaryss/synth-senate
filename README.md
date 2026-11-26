# Synthetic Senate

Can an open LLM predict how individual U.S. senators vote, including the votes in
which they break with their party? (Course project; see `texts/proposal/`.)

**Current phase: data.** This repo holds the data pipeline. The data itself lives in
the private Hugging Face dataset repo
[`synth-senate/data`](https://huggingface.co/datasets/synth-senate/data), never in git.

- [`docs/schema.md`](docs/schema.md): the tables and the **time rule** (read this first)
- [`docs/decisions.md`](docs/decisions.md): judgment calls and why
- [`docs/data_sources.md`](docs/data_sources.md): sources, URLs and quirks
- [`AGENTS.md`](AGENTS.md): rules for AI coding assistants (scope, ownership, pipeline pattern). If your tool doesn't read it automatically, point it there first.

## How the data is organized

| Layer | What | Made by | Where |
|---|---|---|---|
| raw | Source files exactly as downloaded, plus `manifest.jsonl` per folder (URL, time, SHA-256) | `synth-senate collect <part>` | `data/raw/<part>/<source>/` |
| processed | The tables in `docs/schema.md` (Parquet) | `synth-senate build <part>` | `data/processed/<part>/` |
| datasets | Training/evaluation examples for one experiment | later: `make-dataset` | `data/datasets/<name>/` |

The local `data/` folder has the same layout as the Hugging Face repo, so `hf upload`
and `hf download` map folders one to one. `data/` and `.env` are git-ignored.

| Part | Owner | Tables | Source |
|---|---|---|---|
| `senators` | votes owner | `senators`, `affiliations` | [congress-legislators](https://github.com/unitedstates/congress-legislators) |
| `votes` | votes owner | `rollcalls`, `votes` | senate.gov roll-call vote XML |
| `bios` | bios owner | `bios` | to do |
| `speeches` | speeches owner | `speeches` | GovInfo Congressional Record |

## Setup (once per machine)

1. Install [uv](https://docs.astral.sh/uv/getting-started/installation/) and the
   [Hugging Face CLI](https://huggingface.co/docs/huggingface_hub/guides/cli):
   ```bash
   curl -LsSf https://astral.sh/uv/install.sh | sh
   curl -LsSf https://hf.co/cli/install.sh | bash -s
   ```
2. Clone and install the Python environment (Python version and packages come from
   `pyproject.toml` / `uv.lock`):
   ```bash
   git clone git@github.com:ikaryss/synth-senate.git && cd synth-senate
   uv sync
   ```
3. Log in to Hugging Face. Use a token with **write** access to the `synth-senate`
   organization (or read-only on training machines). Don't set an `HF_TOKEN`
   environment variable; it would override the login.
   ```bash
   hf auth login
   hf auth whoami          # should list synth-senate among your orgs
   ```
4. API key (needed only by parts that use Congress.gov or GovInfo; the votes part
   doesn't). Get a free key at <https://api.congress.gov/sign-up/>, then:
   ```bash
   cp .env.example .env    # and fill in CONGRESS_API_KEY
   ```
5. Check that everything works:
   ```bash
   uv run pytest -q
   uv run synth-senate --help
   ```

## Get the data (no need to collect anything)

```bash
# Only the tables (~1 MB, seconds): enough to use the data or build datasets
hf download synth-senate/data --type dataset --local-dir data --include "processed/*"

# Everything, including raw source files (~175 MB, ~5,000 small files: about 7 minutes).
# Needed to rebuild tables or to add new votes without collecting from scratch.
hf download synth-senate/data --type dataset --local-dir data
```

Running the same command again later fetches only files that changed. Read the
tables with pandas:

```python
import pandas as pd

votes = pd.read_parquet("data/processed/votes/votes.parquet")
```

## Rebuild or update a part

```bash
uv run synth-senate collect senators          # ~15 MB, seconds
uv run synth-senate build senators

uv run synth-senate collect votes             # all Congresses in configs/project.yaml
uv run synth-senate collect votes --congress 119 --session 2   # just one session
uv run synth-senate build votes               # needs the senators tables

uv run synth-senate collect speeches          # 2013-01-03 through today
uv run synth-senate collect speeches --start 2026-01-01 --end 2026-11-25
uv run synth-senate build speeches            # needs senators + rollcalls; discards source content
```

- `collect` skips files that are already on disk, so after `hf download` it only
  fetches what is new (e.g. votes cast since the last upload). Interrupted runs can
  simply be restarted. `--force` downloads vote files again.
- Collecting all votes from scratch takes over an hour (about 5,000 files at one
  request per second; senate.gov temporarily blocks faster clients with HTTP 403,
  and the downloader then pauses and retries).
- `build` fails with a clear message if any check in `docs/schema.md` fails, and then
  writes nothing.

## Upload (only your own part's folders)

```bash
hf upload synth-senate/data data/raw/votes raw/votes --type dataset --commit-message "votes: raw XML"
hf upload synth-senate/data data/processed/votes processed/votes --type dataset --commit-message "votes: tables"
```

Replace `votes` with your part. Each upload is a commit in the Hugging Face repo, so
earlier versions stay available. Upload `senators` before others need it; the other
parts translate their IDs with it.

If a part's raw files total more than 2 GB, upload only its manifests (add
`--include "*manifest.jsonl"` to the raw upload); see decisions.md D10 for the conditions.

## Adding a part (bios, speeches)

Copy the pattern of `src/synth_senate/votes/`:

```
src/synth_senate/<part>/
├── collect.py   # download into settings.raw_dir("<part>", "<source>", ...) with common.http.Downloader
├── parse.py     # optional: one source file -> dicts (pure functions, easy to test)
└── build.py     # raw -> data/processed/<part>/<table>.parquet via common.tables.write_table
```

Then add two lines in `src/synth_senate/cli.py` (`collect <part>`, `build <part>`) and
tests in `tests/test_<part>.py` with a few small real source files in
`tests/fixtures/<part>/`. Shared code in `src/synth_senate/common/`:

| Module | Use it for |
|---|---|
| `config.py` | `load_settings()`: config, `.env`, and data paths (`raw_dir`, `processed_dir`) |
| `http.py` | `Downloader`: skip existing files, delay, retries, API key header, manifest, `validate=` check before saving |
| `ids.py` | `vote_id`, `measure_id`, ID regexes (e.g. for `mentioned_measure_ids`) |
| `tables.py` | `write_table` / `read_table` with a fixed pyarrow schema |
| `checks.py` | `unique`, `not_null`, `exists_in` (foreign keys), `matches` (ID format), `not_after` (time rule) |

Rules: every row is dated (time rule), senators are identified by `bioguide_id`
looked up in `data/processed/senators/senators.parquet` (never guessed from names),
and a schema change goes through a PR that the other owners review.

## Repository layout

```
configs/project.yaml     shared settings (HF repo, scope, Congress range, User-Agent)
src/synth_senate/        pipeline code (cli.py, common/, senators/, votes/)
tests/                   pytest; fixtures are small real source files
docs/                    schema, decisions, data sources
texts/proposal/          project proposal (LaTeX)
data/                    local copy of the Hugging Face repo (git-ignored)
```

Development: `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format .`.
Training dependencies (PyTorch etc.) will go into a separate `train` dependency group,
so laptops that only handle data don't install them.
