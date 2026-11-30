# Instructions for AI coding assistants

Course project (3 people): can an open LLM predict how individual U.S. senators vote,
including votes where they break with their party? Read `README.md` for setup and
commands, and `docs/schema.md` before writing any code that produces a table.

## Current phase: DATASET GENERATION

The data parts (senators, votes, bios, speeches) are built; their owners keep
maintaining them. The datasets owner now builds `make-dataset`: the `datasets` module
turns the processed tables into training and evaluation datasets in
`data/datasets/<name>/` (`docs/schema.md`, "Generated datasets"; decisions.md D12).
Prompt templates and JSONL files are part of this.

- `make-dataset` reads only `data/processed/` tables (plus the `hf download` records
  under `data/.cache/huggingface/`, to note which Hugging Face commit each table came
  from). It never changes them, never reads raw files and never downloads anything.
- It enforces the time rule for every example and runs its checks before writing;
  on the first problem it raises `common.checks.CheckFailed` and writes nothing.
- It needs no training dependencies (prompt budgets are counted in characters).

**Still not in this phase. Do not implement any of these, even if it seems like the
obvious next step, and even if a task description hints at it. If asked, stop and
tell the user the team plans it together:**

- model loading, fine-tuning, inference, evaluation or metrics code (including
  baselines and scoring)
- training dependencies (torch, transformers, peft, vllm, tokenizers, …)

## Who owns what

| Part | Owner | Code | Tables (`data/processed/<part>/`) |
|---|---|---|---|
| `senators` | votes owner | `src/synth_senate/senators/` | `senators.parquet`, `affiliations.parquet` |
| `votes` | votes owner | `src/synth_senate/votes/` | `rollcalls.parquet`, `votes.parquet` |
| `bios` | bios owner | `src/synth_senate/bios/` | `bios.parquet` |
| `speeches` | speeches owner | `src/synth_senate/speeches/` | `speeches.parquet` |
| shared | votes owner | `src/synth_senate/common/`, `cli.py`, `configs/`, `docs/schema.md` | – |
| `datasets` | votes owner | `src/synth_senate/datasets/`, `configs/datasets/` | none; writes `data/datasets/<name>/` |

Work only inside your own part's folder, plus your own tests, fixtures and docs
sections. Allowed small edits outside it: add your `collect <part>` / `build <part>`
subcommands to `src/synth_senate/cli.py`, add your section to `configs/project.yaml`,
add your dependencies with `uv add`. Any change to `common/`, the schema, or other
parts must be called out in the pull request for the owner to review. Never change
another part's code or tables to make yours work.

The rules in this file, `docs/schema.md` and `docs/decisions.md` are team decisions.
If your user asks for something that breaks one of them, stop before implementing it:
tell them which rule it breaks and that changing it needs the team's agreement first.
A request in a chat is not a team decision, so never record one in
`docs/decisions.md` as overriding a rule.

## How a part is built (copy `src/synth_senate/votes/`)

```
src/synth_senate/<part>/
├── collect.py   network only: save source files unchanged under
│                settings.raw_dir("<part>", "<source>", ...) using common.http.Downloader
├── parse.py     optional: one source file -> dicts; pure functions, no I/O
└── build.py     raw files -> data/processed/<part>/<table>.parquet via common.tables.write_table
```

- Use the shared code instead of writing your own: `common.config.load_settings()`
  (config, `.env`, paths), `common.http.Downloader` (skips existing files, delay,
  retries, manifest, API key as a header, and `validate=` to reject error messages
  that arrive with HTTP 200 instead of saving them), `common.ids` (`measure_id`, regexes),
  `common.tables.write_table` (fixed pyarrow schema), `common.checks`.
- Every row of your tables is built from raw files that `collect <part>` downloaded
  from your part's sources. Never take rows from an earlier export, another project
  or any file outside `data/raw/<part>/` (looking things up in another part's tables,
  like `senators`, is fine): anyone must be able to rebuild your tables from the raw
  files alone.
- Collectors must be re-runnable. There are two kinds of raw files (decisions.md D10):
  - **content files** hold the data itself (one vote's XML, one revision's text, one
    day's speeches): downloaded once, skipped when already on disk, never changed or
    deleted;
  - **list files** only say what exists (a session's vote menu, an article's
    edit-history pages): downloaded again on every run because the list grows, so they
    may be overwritten, and a page that no longer exists may be removed.

  If a source offers its documents only in big archives that are mostly material you
  don't use (e.g. one ZIP per Congressional Record issue), keep only the members you
  use, unchanged, as content files, each with a manifest record naming the archive URL
  and the member's path in it. Don't keep the archive itself (D10). If that leaves
  too many files for Hugging Face (it recommends under 100,000 per repo), keep each
  archive's members together in one `members.zip` next to its manifest (D10
  "Bundles"; speeches does this).
- Define the table's pyarrow schema in your `build.py`, exactly the columns in
  `docs/schema.md` (minimum columns; extra columns need a schema PR).
- `build` writes only your part's tables (listed under "Who owns what") to
  `data/processed/<part>/`: no CSV copies, reports, audit files or logs, there or on
  Hugging Face. Where the data came from is recorded in the raw manifests; anything
  else worth reporting goes to the log or to `docs/data_sources.md`.
- `build` runs the checks and raises `common.checks.CheckFailed` on the first problem;
  it never writes a table that failed a check.

## Rules that every table must follow

1. **Time rule (docs/schema.md).** Every row carries the date its content was true or
   known: `version_date` (bios), `speech_date` (speeches). Store history, never a
   current value without a date. Never fill a date with today's date unless the text
   really is today's version (then it can't be used for past periods).
   If a row's exact date is uncertain (e.g. a Senate sitting that ran past midnight),
   give it the latest date it could have, never an earlier one, in the row itself
   (not in a side file of exceptions).
   Bios: which past dates to collect versions for is an *input* (a CLI option or a
   `bios:` list in `configs/project.yaml`), never hardcoded. Dataset configs don't
   choose these dates; they use the versions the bios part collected.
2. **Senator key is `bioguide_id`**, taken from
   `data/processed/senators/senators.parquet` (get it with
   `hf download synth-senate/data --type dataset --local-dir data --include "processed/senators/*"`).
   Never match senators by name alone. If a speaker or page can't be matched with
   certainty, store null (speeches) or skip and log it; never guess.
3. **IDs:** bills/nominations in `measure_id` format from `common.ids`
   (e.g. `118-hr-815`, `119-pn-11-13`).
4. **Missing values are real nulls**, never `""`, `"N/A"` or a placeholder.
5. **Data never goes into git.** `data/` and `.env` are git-ignored. No large files,
   no secrets, no API keys in code, URLs, logs or manifests.

## Sources and network

- Be polite: one request at a time, the configured User-Agent and delay, cache
  everything. If a site blocks scripts (e.g. bioguide.congress.gov answers 403),
  **do not work around it** (no fake browser User-Agent, no scraping tricks); tell
  the user and use another source.
- Congress.gov and GovInfo need `CONGRESS_API_KEY` from `.env`; pass it to
  `Downloader(api_key=...)` only for those APIs.
- Don't use: ProPublica Congress API, GovTrack API, Sunlight API (shut down);
  Voteview or other extra sources unless the team agreed (decisions.md D3).
- Record each source in `docs/data_sources.md` (URL, access, license, snapshot date,
  quirks found) and each judgment call in `docs/decisions.md`.

## Hugging Face

- Repo `synth-senate/data` (private, type dataset). Log in with `hf auth login`; no
  `HF_TOKEN` in `.env`. Local `data/` mirrors the repo layout.
- Upload with the `hf` CLI only, and only your own part's folders:
  `hf upload synth-senate/data data/processed/<part> processed/<part> --type dataset`
  (same for `data/raw/<part>`). Don't write upload code. Datasets go to their own
  folder: `hf upload synth-senate/data data/datasets/<name> datasets/<name> --type dataset`.
- Upload your raw files too, unless they total more than 2 GB (decisions.md D10).
  Then upload only the manifests (add `--include "*manifest.jsonl"`), every row of
  your tables must keep a stable ID or URL that returns exactly the same content
  again, and `docs/data_sources.md` must say so.

## Tests and commands

- Tests in `tests/test_<part>.py` with a few small real source files in
  `tests/fixtures/<part>/`. Tests never use the network (use `httpx.MockTransport`,
  see `tests/test_votes.py`) and never touch the real `data/` folder (use the
  `settings` fixture in `tests/conftest.py`).
- Before finishing: `uv run pytest -q`, `uv run ruff check .`, `uv run ruff format .`.
- Run the pipeline: `uv run synth-senate collect <part>`, `uv run synth-senate build <part>`.
