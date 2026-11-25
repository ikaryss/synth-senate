# Speeches checkpoint — final local build 2026-11-24

## Final local status — 2026-11-24

**The CSV/Parquet build and validated source cleanup succeeded. No collector or
other task process is running. Source coverage remains explicitly incomplete.**
This final status supersedes earlier progress figures and obsolete-preview warnings.

- Requested range: **2013-01-03 through 2026-11-24**, inclusive. The latest available
  speech in the export is dated **2026-11-20**.
- Final exports contain **157,605 rows**, **176 canonical senator IDs**, and
  **88 null speakers**, with exactly the six schema columns. They replace the
  obsolete 101,792-row preview; IDs and text retain the original turn segmentation.
- Files under `data/processed/speeches/`:
  - `speeches.csv`: **386,619,858 bytes**.
  - `speeches.parquet`: **198,349,423 bytes**.
  - `build_report.json`: output hashes, counts, dates, source status and conventions.
  - `date_audit.json`: **417 turns** in two known overnight-date ambiguity scopes.
  - `source_date_review.json` and `source_review_fetches.json`: supporting source
    review and retrieval evidence.
  - `cleanup_report.json` and `source_audit/62c413ac1b10c6b5-cfbb0c09/`: verified
    cleanup inventory, compressed manifests, original source audit and compact
    collection/coverage reports.
- All **2,815 discovered packages** were checked: **640 usable ZIPs**, **333
  verified no-Senate packages**, **1,839 reused legacy packages**, and **3 source
  errors**. ZIP URLs for **2014-12-24**, **2020-10-26**, and **2021-03-06** returned
  **HTTP 302**. They remain errors, with no invented replacement coverage.
- The final build deliberately used `--allow-incomplete`; **`collection_complete`
  remains `false`**. Three unavailable standalone packages and unresolved per-turn
  overnight dates are documented limitations of this local export.
- The **2013-09-24** and **2013-12-11** parser failures were fixed and successfully
  revalidated against the real cache. Printed Senate calendar/session headings
  override legislative metadata dates; **907 legacy rows' dates** were corrected
  without changing their IDs or text. Damaged HTML can fall back to the opening
  PDF's first page via `pypdf` and `fonttools`.
- Session dates cannot establish exact individual turn times across midnight.
  `date_audit.json` lists affected IDs in **2020-10-25 book `pt2`** and the
  **2021-03-05** overnight session. Exclude those IDs from strict historical context
  until their exact calendar dates are reviewed. This audit is nonexhaustive; do
  not infer that every other turn has a certified exact calendar date.
- Cleanup compared every CSV/Parquet row and verified source/output hashes before
  deleting **1,203 files, 24,576,672,647 bytes** from `data/raw/speeches/`, which is
  now absent. The exact owned temporary ZIP probe (**50,754,956 bytes**) was also
  deleted after hash verification. Compact provenance remains in the audit path
  above. This follows the user's speeches-only override of D10.
- **98 tests passed**, the full Ruff check and formatting passed, and
  `git diff --check` was clean. Canonical senator tables, other parts, and the
  original parent-project CSV were untouched. **No Hugging Face upload or git
  commit was made.**

No required local build or cleanup step remains. Rebuilding requires collecting
source payloads again because the cache was intentionally deleted. Any future
publication should retain the incomplete-coverage flag and the date/source audits.

## Historical checkpoint — 2026-11-23 (superseded)

The sections below are preserved as a historical record. Their stopped-process
status, counts, test totals, missing PDF dependencies and pending cleanup/date-fix
claims are superseded by the final status above.

User requested this checkpoint before losing connectivity. Work is unfinished.
All collector processes have been stopped; no background collection is intended.
Code and local data are saved on disk. No data was uploaded or committed to git.

## Current user instructions

- Create the speeches table in this repo using yesterday's parser and follow
  `AGENTS.md`'s data-collection scope and six-column schema.
- Expand the original range to **2013-01-03 through present** (this run requested
  2026-11-23 inclusive).
- Canonical senator tables have now been downloaded to
  `data/processed/senators/{senators,affiliations}.parquet`.
- **Latest preference: do not keep raw data.** This supersedes the earlier answer
  to retain raw sources and D10 for this task. Download/cache only as needed for
  parsing; remove downloaded inputs after final output readback validation. Keep
  compact provenance, hashes, coverage and error reports. Do not remove senator
  tables or yesterday's final parsed CSV. Final raw cleanup is not implemented yet.

## Implemented and validated so far

- New package `src/synth_senate/speeches/`: `record.py` copies yesterday's pure
  turn parser, `parse.py` adapts to the schema, `collect.py` uses the shared serial
  Downloader, `import_snapshot.py` imports yesterday's six companion files
  unchanged, `build.py` checks sources and rows before writing Parquet and CSV.
- Added `collect speeches` / `build speeches` to CLI; no changes to common code,
  senator/vote code, their tables, or schema. No new dependencies.
- Stable IDs: `package_id:granule_id:turn_index`, before identity filtering.
  Canonical explicit Bioguide IDs only; unknowns are real nulls.
  `mentioned_measure_ids` is null throughout. All six schema columns only.
- Checks: source SHA-256, unique IDs, nonempty text, canonical FK, ISO dates and
  speech date not after original retrieval date. The build requires complete
  collection unless `--allow-incomplete` is explicitly used.
- Last checks: **52 tests passed**, Ruff check passed, Ruff format completed.
  Tests use two real Senate article fixtures and an excerpt of actual MODS.

## Local artifacts (not final)

- `data/processed/speeches/speeches.parquet`: **101,792 turns**, 173 senator IDs,
  71 null speakers, **129,226,698 bytes**. Also `speeches.csv` and
  `build_report.json`. This was a partial smoke build; coverage is explicitly
  incomplete and it predates the date investigation below. **Do not treat it as
  final or safe for temporal modeling yet.**
- `data/raw/speeches/govinfo-zip/`: **66 completed ZIP downloads**,
  **2,280,435,894 bytes**, latest `CREC-2013-05-09.zip`. They can be reused while
  finishing parsing and then removed after validation. Full issue ZIPs contain
  House material and PDFs, so they are much larger than the final table.
- `data/raw/speeches/govinfo-index/`: yearly sitemaps, Senate archive, manifests,
  and **19 MODS files** at checkpoint. Some required multi-book MODS are still
  missing because collection was interrupted. Both undated and daily-revision
  index filenames may exist; cache all of them until final cleanup.
- `data/raw/speeches/legacy-csv/`: unchanged import of yesterday's CSV, unresolved
  CSV, coverage, errors, export manifest and compressed source audit. The original
  GovInfo HTML was deleted yesterday at the user's request and cannot be recovered
  from these reports. The parsed CSV is still available in the parent project's
  `../data/` folder and must remain there.
- `data/raw/speeches/date-audit/`: one retained HTML audit file from before the
  latest cleanup preference. Remove with the other raw inputs after validation.
- `govinfo-zip/collection.json` is a partial progress report. Expected discovery
  was **2,810 packages**, of which **1,839** were covered by legacy status `ok`.
  Other discovered packages include House-only dates; their MODS is checked before
  deciding whether a full ZIP is needed. All requests are serial with 1 s delay.

## Blocking correctness investigation: calendar date versus legislative date

**Important new finding:** package date, HTML's generated top header, and MODS
`granuleDate` can all be the legislative date, while the printed Senate calendar
date is later. Merely using `granuleDate` does NOT fix this.

Verified official examples:

- Package `CREC-2017-02-06`, book 2, front matter
  `CREC-2017-02-06-pt2-PgS-FrontMatter.htm`: generated header says February 6,
  but the body prints `WASHINGTON, TUESDAY, FEBRUARY 7, 2017 ... Part II`.
- Same package, opening Senate article `CREC-2017-02-06-pt3-PgS873.htm`: generated
  header says February 6, but the body contains a standalone Senate heading,
  `Wednesday, February 8, 2017`, followed by
  `(Legislative day of Monday, February 6, 2017)`.
- The related MODS for book 3 still says `granuleDate=2017-02-06`. Some of this
  opening article's metadata calls it "House of Representatives" and even sets
  chamber HOUSE, despite `granuleClass=SENATE`; inspect actual text.
- The PDF for `CREC-2017-02-06-pt3-PgS928` prints February 8, as does the full
  book 3 PDF. Its HTML generated header is February 6. Do not trust that header.

The final two date-check HTML downloads were placed in a TemporaryDirectory and
deleted automatically on completion, following the revised user preference. Their
verified excerpts above are sufficient to implement a printed-calendar-date parser.

Suggested next work:

1. Parse a book's printed calendar date from its front matter's WASHINGTON line
   or the opening article's standalone Senate/date heading. Use exact MODS-listed
   HTML filenames, not guessed FrontMatter suffixes. Propagate that explicit date
   to articles in that package/book. Fail clearly on unresolved disagreements.
   Preserve speech IDs and original turn segmentation.
2. Native issue ZIPs contain the front matter and opening HTML, so this can be
   done without extra network requests. Keep parsing pure and test with real small
   fixtures for the February 6/7/8 example. No PDF dependency seems necessary.
3. Yesterday's CSV lost these printed dates. `multibook_packages(settings)` now
   identifies 19 packages with parts >1 (2,530 such legacy rows). Fetch only their
   small front matter/opening HTML, or their official ZIPs, to repair dates while
   preserving CSV text and IDs. The current metadata-only correction is insufficient.
4. The legacy export reported standalone missing package URLs on 2017-02-08,
   2020-10-26, 2021-03-06. The first is demonstrably in a multi-day package above;
   inspect the other two. Do not invent missing dates or silently declare coverage.
   `CREC-2021-03-05` has 332 legacy turns with pt1 IDs only, so parts >1 alone may
   not detect every overnight/calendar discrepancy. Treat date claims cautiously.
5. Replace inaccurate docs statements saying the MODS date always proves calendar
   date. Document any remaining overnight/within-day limitation explicitly.
6. Finish collection, build/read back both outputs, then implement and execute safe
   raw cleanup with compact source audit. Output must remain explicitly partial if
   genuine source gaps remain. Avoid rebuilding repeatedly while inputs are changing.

## Resume commands and environment

Working directory:
`/Users/serra.dane/Desktop/UMich/595/Final Project/synth-senate`

```bash
UV_CACHE_DIR=/tmp/synth-senate-uv-cache uv run pytest -q
UV_CACHE_DIR=/tmp/synth-senate-uv-cache uv run ruff check .
UV_CACHE_DIR=/tmp/synth-senate-uv-cache uv run ruff format .

# After fixing calendar dates and cleanup behavior:
UV_CACHE_DIR=/tmp/synth-senate-uv-cache uv run synth-senate collect speeches \
  --start 2013-01-03 --end 2026-11-23
UV_CACHE_DIR=/tmp/synth-senate-uv-cache uv run synth-senate build speeches --csv
```

Network requires sandbox escalation. Reuse shared Downloader and configured headers;
do not increase concurrency. The local HF CLI originally reported not logged in;
the user downloaded senator tables manually, so that dependency is satisfied.
No HF upload is authorized. No training datasets, prompts, models or evaluation code.

One automatic approval rejection occurred when an older queued audit command said
it would retain two raw files after the user's new preference. A safer temporary
download with automatic removal was approved and completed. Do not retry the old
retaining command. There is no unresolved permission question.
