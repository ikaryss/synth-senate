# Synthetic Senate

Can an open LLM predict how individual U.S. senators vote, including the votes in
which they break with their party? (Course project; see `texts/proposal/`.)

This repo holds the data pipeline. The data itself lives in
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
| datasets | Training/evaluation examples for one experiment | `synth-senate make-dataset` | `data/datasets/<name>/` |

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

uv run synth-senate collect speeches          # 2013-01-03 through today; needs rollcalls
uv run synth-senate collect speeches --start 2026-01-01 --end 2026-11-25
uv run synth-senate build speeches            # needs senators + rollcalls
```

- `collect` skips files that are already on disk, so after `hf download` it only
  fetches what is new (e.g. votes cast since the last upload). Interrupted runs can
  simply be restarted. `--force` downloads vote files again.
- Collecting all votes from scratch takes over an hour (about 5,000 files at one
  request per second; senate.gov temporarily blocks faster clients with HTTP 403,
  and the downloader then pauses and retries).
- `build` fails with a clear message if any check in `docs/schema.md` fails, and then
  writes nothing.

## Make a dataset

`make-dataset` turns the processed tables into training and evaluation examples for
one experiment (`docs/experiments.md`). It needs only the tables
(`hf download … --include "processed/*"`, see above) and takes seconds for one
senator, about 1.5 minutes (3 GB of memory, 6 GB of JSONL) for all of them.

```bash
# S1: one senator, all inputs
uv run synth-senate make-dataset --name S1-C001035 --bioguide-id C001035

# Ablations: switch off a block, or drop one field (or use configs/datasets/<ID>.yaml)
uv run synth-senate make-dataset --name A2-C001035 --bioguide-id C001035 --no-affiliations
uv run synth-senate make-dataset --name A3-C001035 --bioguide-id C001035 --drop affiliations.state
uv run synth-senate make-dataset --name A1-C001035 --bioguide-id C001035 --no-affiliations --no-bios --no-speeches
uv run synth-senate make-dataset --name A1-C001035 --bioguide-id C001035 --config configs/datasets/A1.yaml

# P1: persona prompt without past votes (prompting only needs test.jsonl)
uv run synth-senate make-dataset --name P1-C001035 --bioguide-id C001035 --no-past-votes

# Several senators; random or filtered groups
uv run synth-senate make-dataset --name S2-panel --bioguide-id C001035 M001153 S000148
uv run synth-senate make-dataset --name G2-r10-s0 --random 10 --seed 0
uv run synth-senate make-dataset --name G3-D-118 --random 10 --seed 0 --filter caucus=D --filter congress=118
uv run synth-senate make-dataset --name G1-all --all --max-train-per-senator 500

# Check before writing: chosen senators, counts, prompt sizes and one full example
uv run synth-senate make-dataset --name G3-D-118 --random 10 --filter caucus=D --dry-run

# Rebuild exactly (the saved config lists the chosen senators and dates)
uv run synth-senate make-dataset --name S1-C001035-again --config data/datasets/S1-C001035/config.yaml
```

`uv run synth-senate make-dataset --help` lists every flag.

### Windows and labels

| Split | Votes dated | Notes |
|---|---|---|
| train | `scope_start` (2013-01-03) ≤ date < `val_start` (2023-07-01) | without a validation window: date < `cutoff` |
| val | `val_start` (2023-07-01) ≤ date < `cutoff` | for choosing training settings without looking at test |
| test | `cutoff` (2024-01-01) ≤ date ≤ `test_end` | `test_end` defaults to the last vote date |

The validation window is on by default: the last 6 months before the cutoff. `val_start`
is a fixed date, not an offset, so when you move the cutoff, move it too
(`--cutoff 2025-01-01 --val-start 2024-07-01`); a `val_start` that isn't before the
cutoff stops the command. `--set val_start=null` turns validation off (no `val.jsonl`).

One example is one senator on one roll call. Labels: `Yea`/`Guilty` → `Yea`,
`Nay`/`Not Guilty` → `Nay`; `Not Voting` and `Present` are not examples. A prompt only
contains rows dated before its vote (the time rule in `docs/schema.md`): earlier votes
by timestamp (an earlier vote the same day counts; a vote in the same minute doesn't),
bios and speeches from earlier *days*. Test prompts may use everything before their
vote, including earlier test-period votes; nothing after the cutoff reaches training.

### Choosing senators

Use exactly one of:

- `--bioguide-id ID [ID …]` (also `--bioguide_id`, space- or comma-separated): these
  senators. Each must have test examples; otherwise the command stops and says why
  (e.g. Shelby, `S000320`, left in 2023: 3,318 train and 0 test examples).
- `--random N [--seed S]`: N senators from the pool. The pool is sorted by
  `bioguide_id`, shuffled with the seed (default 0) and the first N are taken, so the
  same pool and seed always give the same group.
- `--all`: the whole pool.

The pool is every senator with at least one example in [scope_start, test_end]
(176 today). `--filter` narrows it, for `--random` and `--all` only:

- several `--filter` flags must **all** hold (AND);
- commas inside one filter mean **any** of the values (OR).

| Field | Operators | Matches a senator who… |
|---|---|---|
| `party` | `=` `!=` | had this party (`D`, `R`, `I`) in any period overlapping the window. Party switchers match both: Manchin matches `party=D` and `party=I`. |
| `caucus` | `=` `!=` | caucused with `D` or `R` in any period overlapping the window. |
| `state` | `=` `!=` | represented this state (two-letter code) in the window. |
| `congress` | `=` `!=` | has an example (a Yea/Nay vote) in that Congress, e.g. `congress=118`. |
| `gender` | `=` `!=` | is `M` / `F` in `senators`. |
| `has_train`, `has_test` | `=` | has (`true`) or has no (`false`) examples in that window. |
| `n_train`, `n_test` | `=` `!=` `>` `>=` `<` `<=` | has that many examples in that window. |
| `break_rate` | `=` `!=` `>` `>=` `<` `<=` | voted against the caucus majority that often in the training window (below). |

```bash
--filter state=MI,OH                                     # Michigan or Ohio
--filter state=MI,OH --filter caucus=D                   # (MI or OH) and caucus D
--filter caucus=D --filter congress=118,119              # caucus D and voted in the 118th or 119th
--filter has_train=true --filter has_test=true           # usable for train and test (99 today)
--filter "break_rate>=0.1" --filter "n_train>=500"       # often breaks with the caucus (quote < and >!)
```

Write `<` and `>` filters **in quotes**: unquoted, the shell reads `>` as "write output
to a file" (`--filter break_rate>=0.1` creates a file named `=0.1`). A senator without a
value for a field (no `break_rate`, unknown gender) is left out by any filter on that field.

**`break_rate`** is the share of the senator's training-window votes (before
`val_start`, else before the cutoff) in which they voted against the majority of the
*other* members of their caucus on that roll call. Roll calls where the rest of the
caucus tied are not counted. Validation and test votes are never used: choosing
senators by how they vote in the test period would bias the results. Senators with no
training votes have no `break_rate`. Values with the defaults (training before 2023-07-01):

| | break_rate |
|---|---|
| median senator | 0.06 |
| 10% / 90% of senators | 0.025 / 0.13 |
| highest | Collins 0.32, Murkowski 0.27, Doug Jones 0.22, Manchin 0.19 |
| `"break_rate>=0.1"` | 33 senators (15 of them with test votes) |
| `"break_rate<0.03"` | 21 senators |

Combine it with `"n_train>=500"`: a senator with a few votes can have an extreme rate
by chance (John Kerry: 4 training votes, rate 0).

### Prompt inputs and settings

The prompt has a fixed part (the vote: date, question, title, document, required
majority) and five blocks. `--no-<block>` leaves out a block, `--drop block.field` one
field; a left-out field is not shown at all (never as "unknown").

| Block | Fields and limits (default) | What an example dated t uses |
|---|---|---|
| `senator` | `name`, `gender`, `age` | age on the vote date |
| `affiliations` | `party`, `caucus`, `state`, `senate_since` | the period covering the vote date; `senate_since` is the first day in the Senate |
| `bios` | `max_chars` (10000) | the newest Wikipedia version dated before the vote's date, cut at a paragraph or sentence end |
| `speeches` | `k` (10), `min_chars` (500), `max_chars` (1500), `lookback_days` (365) | the senator's newest `k` speeches of at least `min_chars` characters, dated before the vote's date and within `lookback_days`; each cut to `max_chars` |
| `past_votes` | `recent` (50), `same_measure` (5) | the senator's earlier votes on the same `measure_id`, then other recent votes (Yea/Nay), newest first |

Limits: `-1` = no limit, `0` = none. Watch the size: `past_votes.recent=-1` puts every
earlier vote into the prompt (up to ~3,800 lines); `--dry-run` shows prompt sizes.
With the defaults a prompt is ~33,000 characters (~8,300 tokens; Collins, median).

Settings are applied in this order, each overriding the one before:

1. the `datasets:` section of `configs/project.yaml` (defaults);
2. `--config FILE` (e.g. `configs/datasets/A1.yaml` or a saved `config.yaml`);
3. the flags: `--cutoff`, `--val-start`, `--test-end`, `--seed`, `--max-train-per-senator`,
   `--no-<block>`, `--drop`;
4. `--set key=value` for any other setting, e.g. `--set bios.max_chars=1000`,
   `--set speeches.k=5`, `--set past_votes.recent=-1`.

A misspelled key or a wrong type stops the command. `--max-train-per-senator N` keeps N
random training examples per senator (seeded); validation and test are never cut, and
dropped examples still appear as past votes in other prompts.

### Output

```
data/datasets/<name>/
├── config.yaml   every setting, the chosen senators and the resolved dates
├── meta.json     code commit, input tables (SHA-256, rows, HF commit), counts, prompt sizes
├── train.jsonl   one example per line
├── val.jsonl     unless val_start is null
└── test.jsonl
```

Each line is `{"id": "<vote_id>:<bioguide_id>", "messages": [...], "label": "Yea"|"Nay",
"meta": {...}}`. `messages` (system, user, assistant) is the only thing a model sees;
`meta` holds the facts for evaluation (the vote, the senator on that date, the caucus
majority, `breaks_with_caucus`, `margin`, and the IDs of everything in the prompt). See
`docs/schema.md`, "Generated datasets", for every field.

Before anything is written, every example is checked against the tables (context
dated before the vote, split, label); on any problem nothing is written. Upload and
download with the `hf` CLI (the command prints the upload line):

```bash
hf upload synth-senate/data data/datasets/S1-C001035 datasets/S1-C001035 --type dataset --commit-message "datasets: S1-C001035"
hf download synth-senate/data --type dataset --local-dir data --include "datasets/S1-C001035/*"
```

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
configs/project.yaml     shared settings (HF repo, scope, Congress range, User-Agent, dataset defaults)
configs/datasets/        dataset configs per experiment (prompt inputs)
src/synth_senate/        pipeline code (cli.py, common/, senators/, votes/, bios/, speeches/, datasets/)
tests/                   pytest; fixtures are small real source files
docs/                    schema, decisions, data sources
texts/proposal/          project proposal (LaTeX)
data/                    local copy of the Hugging Face repo (git-ignored)
```

Development: `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format .`.
Training dependencies (PyTorch etc.) will go into a separate `train` dependency group,
so laptops that only handle data don't install them.
