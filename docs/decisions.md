# Decisions log

Judgment calls about the data, with the reason for each. Add new entries at the
end. Once a decision is **Accepted**, change it only by adding an entry that
supersedes it. Status: **Proposed** (needs team agreement) → **Accepted**, or **Open**.

Template:

```
## Dn. Title
- Date / author / status:
- Decision:
- Why:
```

v0.2 (2026-11-23) replaces the v0.1 drafts with a minimal core (D11). The v0.1
version is in git history.

---

## D1. `bioguide_id` is the only senator key
- 2026-11-22 · votes owner · **Proposed**
- Decision: every table identifies senators by `bioguide_id`. Each part translates
  its source's IDs at build time and fails the build on any ID it can't translate.
- Why: official, stable over a career, and congress-legislators maps the other ID
  systems to it. Names are ambiguous (two Senator Scotts).

## D2. Scope: senators serving from 2013-01-03 (113th Congress) onward
- 2026-11-22 · votes owner · **Proposed**
- Decision: everyone with a Senate term overlapping 2013-01-03 → today; Senate
  votes and speeches from the 113th Congress on.
- Why: about 10 years of history before any likely training cutoff, and still small.
  The range is a config value.

## D3. One source per table; no cross-check sources in the core
- 2026-11-23 · votes owner · **Proposed**
- Decision: `senators`/`affiliations` come only from unitedstates/congress-legislators;
  `rollcalls`/`votes` come only from senate.gov vote XML. Voteview is not used.
  Congress.gov bill data is deferred (see Open).
- Why: simplest pipeline that is enough for post-training. senate.gov has no
  bioguide IDs and no exact party-switch dates, so congress-legislators is the
  one extra source we need. The build checks consistency against the official
  counts inside the vote XML, so no second vote source is needed.

## D4. Party and caucus come only from `affiliations`
- 2026-11-22 · votes owner · **Proposed**
- Decision: party on a date = the `affiliations` row covering that date. The party
  letter printed in senate.gov XML is not used.
- Why: congress-legislators has exact switch dates (e.g. Manchin D → I on
  2024-05-31). The printed letter may lag behind (to verify during implementation).

## D5. Time intervals are half-open `[valid_from, valid_to)`
- 2026-11-22 · votes owner · **Proposed**
- Decision: start inclusive, end exclusive. Build rule: if a term's recorded end is
  not a Jan 3 date (early departure), `valid_to = end + 1 day`.
- Why: sources reuse the switch day as one period's end and the next one's start.
  For early departures congress-legislators records the last day served.

## D6. ID formats for votes and measures
- 2026-11-22 · votes owner · **Proposed**
- Decision: `vote_id = s{congress}-{session}-{roll:05d}`;
  `measure_id = {congress}-{type}-{number}` with Congress.gov lowercase types;
  partitioned nominations keep the part (`119-pn-11-13`).
- Why: unique, sortable, and they map to senate.gov file names and Congress.gov
  API paths. Speeches use the same format for `mentioned_measure_ids`.

## D7. Amendment votes point at the bill they amend
- 2026-11-22 · votes owner · **Proposed**
- Decision: for amendment votes, `measure_id` = the amended bill
  (`amendment_to_document_number`), and `amendment_id` = the amendment.
- Why: otherwise amendment votes have no link to their bill.
- Added 2026-11-23: a vote with no document, or with **several** documents (en bloc
  nominations, e.g. `s119-1-00655` with ~100 nominees), gets `measure_id = null`;
  its description stays in `document_text`. A document type we don't know fails
  the build instead of becoming null.

## D8. Positions are stored exactly as published
- 2026-11-22 · votes owner · **Proposed**
- Decision: `votes.position` keeps senate.gov values. Mapping to labels happens in
  the dataset config (default: Yea/Guilty → Yea, Nay/Not Guilty → Nay, others dropped).
- Why: different experiments may need different label rules.

## D9. The time rule
- 2026-11-23 · votes owner · **Proposed**
- Decision: see "The time rule" in `schema.md`:
  - Every row is dated, and tables store no undated values that change over time.
  - An example at time t uses only rows dated strictly before t.
  - A dataset for a window [t1, t2] contains nothing dated after t2.
  - `affiliations.valid_to` and vote outcomes are for lookups only.
- Why: training on [t1, t2] and testing after t2 is only valid if nothing from
  after t2 leaks into training data or prompts. One rule for every table is easier
  to enforce and test than a separate rule per table.
- Consequences: v0.1's Congress.gov `measures` table stored current titles and
  policy areas without dates, which broke this rule. It is removed from the core.
  For example, H.R. 815's current title is "Making emergency supplemental
  appropriations…", but on 2023-02-02 it was introduced as a veterans' bill.

## D10. Raw downloads are kept and shared
- 2026-11-22 · votes owner · **Proposed**
- Decision: raw files are stored unchanged in the Hugging Face dataset repo under
  `raw/{part}/{source}/…` as plain files (no archives, no date folders), each folder
  with a `manifest.jsonl` (URL without the key, status, SHA-256, `retrieved_at`).
  For votes: one folder per session, `raw/votes/senate-xml/{congress}-{session}/`.
- Why: nobody needs to download again (collecting all votes takes over an hour at a
  polite rate; downloading them from Hugging Face takes about 7 minutes), results are
  reproducible, and dropped columns can be rebuilt later. The repo's git history
  keeps earlier versions, so date folders are unnecessary. ~5,000 vote files are
  well within Hugging Face limits; a part with far more files can bundle them.

## D11. Minimal core schema
- 2026-11-23 · votes owner · **Proposed**
- Decision: the core holds only what post-training and first evaluations need:
  `senators`, `affiliations`, `rollcalls`, `votes`, `bios`, `speeches`. Removed
  from v0.1:
  - Voteview IDs and the Voteview cross-check
  - `measures`, `measure_summaries` and `cosponsorships`
  - House service periods
  - the senate.gov party/state letters
  - vote results and counts
  - the `vote_type` taxonomy
  - per-row provenance columns
- Why: simpler is better for now. Anything else is added later, from the raw
  files where possible, for ablations or analysis.

## D12. Datasets are generated from configs and served from Hugging Face
- 2026-11-23 · votes owner · **Proposed**
- Decision: one script turns a config (senators, time windows, label rule, format)
  into a dataset. It is pushed to `datasets/{name}/` in the Hugging Face repo with
  its config and the data revision it was built from. Training machines read only
  from Hugging Face.
- Why: anyone can create a dataset on request (e.g. one senator), and training runs
  on other machines reproducibly.

## D13. Hugging Face access only through the `hf` CLI login
- 2026-11-23 · votes owner · **Proposed**
- Decision: the data repo is `synth-senate/data`. Everyone (including training
  machines) runs `hf auth login`; no `HF_TOKEN` in `.env`. Uploads and downloads
  use `hf upload` / `hf download` with `--type dataset`, and the local `data/`
  folder mirrors the repo layout. Each owner uploads only their own folders.
- Why: one way to authenticate, and no custom sync code: the CLI already resumes
  interrupted uploads and splits large folders into several commits.

## D14. Current members whose new term isn't recorded yet
- 2026-11-23 · votes owner · **Proposed**
- Decision: if a person is in `legislators-current.json`, their latest term is a
  Senate term, and that term ends before the file's download date, `build senators`
  extends their last `affiliations` period through the download date (same party)
  and prints a warning.
- Why: congress-legislators lags behind events. On 2026-11-23 it still ended the
  appointed terms of Husted (OH) and Moody (FL) on 2026-11-03 (special-election
  day) while listing both as current, and senate.gov shows both voting after that.
  Without the rule, the vote build fails on 46 senator-votes. The rule uses only
  what the source states (the person is current) and disappears once the source adds
  the new term.
- Consequences: re-run `collect senators` + `build senators` before building votes
  cast after the senators download; the build fails otherwise (by design).

## D15. Speeches reuse the original turn parser and stable source keys
- 2026-11-24 · speeches owner · **Implemented locally**
- Decision: the daily Record parser is copied into the speeches part, with no
  dependency on the previous project's directory. A speech ID is
  `{package_id}:{granule_id}:{turn_index}`, with the turn index assigned before
  canonical-ID checks. Unknown speakers retain their turns with null IDs.
- Why: preserve yesterday's attribution behavior and make rebuilds independent of
  row order or later canonical senator additions. Only explicit dated MODS speaker
  identities are accepted; ambiguous article labels remain unresolved.
- Consequences: all six schema columns are preserved exactly. Procedural,
  submitted and quoted material remains included. Measure IDs are not extracted.
  The original parser's anonymous-text omissions and heuristic boundaries remain.
  Segmentation changes need a new parser version and an explicit rebuild decision.
- Date convention: use the calendar/session date printed in each Senate book's
  masthead or opening Senate heading. It overrides the legislative date in MODS
  and generated HTML headers. When HTML has a damaged date, read the opening PDF's
  first page with `pypdf` and `fonttools`; missing or conflicting dates fail the
  build. Apply the same verified book dates to imported legacy turns. This does
  not provide exact turn timestamps: an overnight sitting can continue into a
  later calendar day while retaining the session date. Date-only use still follows
  the strict-before-vote-date rule, subject to that source limitation.

## D16. Speeches source caching and the legacy snapshot
- 2026-11-24 · speeches owner · **Implemented locally; validated partial export and cleanup complete**
- Decision: cache unchanged official ZIPs using shared Downloader manifests,
  serial requests, and rerunnable collection.
  Metadata verifies House-only dates without downloading an entire issue ZIP.
  Discovery indexes use dated filenames so future collection can discover new
  issues without overwriting prior source snapshots.
- Why: one issue ZIP contains Senate HTML and MODS, avoiding tens of thousands of
  individual requests. It also includes House content and PDFs, increasing storage.
- Legacy migration: cache the original CSV, unresolved rows, source audit and
  coverage reports unchanged under `raw/speeches/legacy-csv` during collection. These are explicitly
  parsed sources, not recovered original HTML. Use actual original retrieval times
  from the audit, never the import time as the speech date. The user initially
  confirmed retention, then explicitly changed this to **not keep raw data**.
  The latest instruction overrides D10 for this speeches task: remove downloaded
  inputs after final output validation, retaining compact hashes and provenance.
- Cleanup: `build speeches --csv --delete-raw` validates exact schema and every
  CSV/Parquet row, checks source hashes, and atomically preserves compressed
  manifests, the original source audit and compact reports under
  `processed/speeches/source_audit/` before deleting only `raw/speeches/`.
  `cleanup_report.json` records the retained audit and deleted inventory. Symlinks,
  changed sources, and untracked files stop cleanup. Other parts and the original
  external CSV are outside its deletion boundary.
- Consequences: rebuilding after cleanup requires collecting sources again;
  re-segmenting legacy coverage requires downloading its original HTML. Missing
  source packages and parser
  limitations remain explicit. Incomplete builds require an explicit flag and keep
  an incomplete report; no coverage is invented for unavailable proceedings.
- Local result: the 2026-11-24 build used `--allow-incomplete` and retains
  `collection_complete: false` for three unavailable standalone ZIPs (2014-12-24,
  2020-10-26, 2021-03-06; HTTP 302). It contains 157,605 rows. After full output
  validation, cleanup deleted 1,203 owned raw files (24,576,672,647 bytes), preserving
  `source_audit/62c413ac1b10c6b5-cfbb0c09/` and supporting date/source reviews in
  `processed/speeches/`. The owned temporary ZIP probe was separately removed
  after hash verification. No raw speeches payloads remain locally; no upload or
  git commit was made.

## Open questions
- Training and test windows: set later, in dataset configs.
- Bill descriptions beyond the vote XML (CRS summaries or text from Congress.gov),
  added later as dated rows only. Known case: for "shell" bills the title printed
  on the vote is the original one. senate.gov describes the 2024-02-13 passage of
  H.R. 815 (the Ukraine/Israel aid package) as "A bill to amend title 38 … veterans …".
- Whether to collect House votes for senators who came from the House.
