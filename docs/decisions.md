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
- Amended 2026-11-25 (votes owner):
  - **Raw-upload exception.** A part whose raw files total more than 2 GB may upload
    only its `manifest.jsonl` files. Then every row of its tables must keep a stable
    ID or URL that returns exactly the same content again (e.g. a Wikipedia `oldid`,
    a GovInfo granule ID), and `data_sources.md` records the exception and the raw
    size. Below 2 GB, raw files are always uploaded (votes: 0.16 GB, bios: 0.7 GB).
  - **Content files vs. list files.** Content files hold the data itself (one vote's
    XML, one revision's text, one day's speeches): downloaded once, never changed or
    deleted. List files only say what exists (a session's vote menu, an article's
    edit-history pages): downloaded again on every run, so they may be overwritten,
    and a page that no longer exists may be removed.
  - **Archives.** When a source offers its documents only in large archives that are
    mostly material we don't use, the collector may keep only the members it uses
    instead of the whole archive. Each kept member is saved unchanged and is a content
    file. Its manifest record gives the archive URL, the member's path inside the
    archive, and the member's own size and SHA-256. The archive itself is not kept,
    and a re-run doesn't download an archive again once its members are saved.
    Example: GovInfo's ZIP per Congressional Record issue also holds House pages and
    PDFs (about 37 MB per issue, an estimated 90 GB for 2013–2026); speeches keep only
    its Senate HTML and MODS.
  - Why: a multi-GB raw folder makes every full `hf download` slow, while archival
    sources can return the same document by its ID. Below that size, keeping raw files
    turns a parser fix into a quick offline rebuild (bios: about 3 minutes instead of
    re-downloading ~1,700 files). Keeping only the archive members we use keeps raw
    data small enough to keep and share, while every file is still exactly what the
    source published.
- Amended 2026-11-27 (votes owner), **Proposed**:
  - **Bundles.** When the members kept from archives are too many files for Hugging
    Face (it recommends under 100,000 files per repo; speeches keeps about 147,000),
    a part stores each archive's kept members together in one `members.zip` next to
    that archive's manifest: unchanged, under the names the manifest lists. The zip
    is a content file: written once, never changed, and uploaded like other raw files.
  - Why: speeches' kept files are about 6 GB unzipped but about 1 GB as one zip per
    issue (about 2,800 files), small enough to keep and share. Without them, any
    rebuild or top-up means downloading every issue ZIP from GovInfo again (about
    91 GB).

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

## D15. Bios come from dated Wikipedia revisions
- 2026-11-24 · bios owner · **Proposed**
- Decision:
  - `bios` is built only from Wikipedia (MediaWiki API).
  - Versions: for each senator, the version live at the end of the first day of every
    quarter from `scope_start` to today (`bios.version_every`: year / quarter /
    month), plus extra `bios.version_dates` (e.g. a model cutoff), plus the current one.
  - The collector first downloads each article's edit history (IDs and dates only),
    picks the version live on each date, and downloads only the **distinct** versions.
    One row per distinct revision; a version live on several dates is stored once.
  - Dates before an article existed, and revisions that are only a redirect, get no row.
  - Text is the whole article as plain text: lead and all sections with their
    sub-sections; end matter (References, External links, See also, …), templates
    (infobox, citations), images and comments removed.
  - Only the schema's minimum columns: no infobox fields, no party/state columns
    (party and state come from `affiliations`).
- Why: training examples from 2013 on need a bio dated before each vote (D9), so one
  version per cutoff isn't enough. One version per edit would mean hundreds of
  thousands of versions, mostly small fixes, reverts and vandalism. Quarterly keeps
  every bio at most three months old. Wikipedia is the only biography source with
  full revision history: Bioguide blocks scripts (403), Congress.gov member data has
  no biography text, and Senate "Featured Biographies" has no current senators.
- Open: whether prompts use the whole text (~3,600 words on average) or a part of it.
- Amended 2026-11-25 (review, votes owner with bios owner):
  - Wikipedia answers are checked before they are saved (`bios/parse.check_response`):
    MediaWiki sends errors with HTTP 200, and an error must never be stored as data.
  - If a senator's `wikipedia_title` is corrected to a different article, the as-of
    lookup is redone for the new page, and versions not in the current article's edit
    history (left from the earlier page) are skipped with a warning. Their raw files
    stay (content files are never deleted, D10).
  - Edit-history pages are list files (D10): re-downloaded every run, and pages beyond
    the current end are removed.

## D16. Speeches raw files: one members.zip per issue, kept and shared
- 2026-11-27 · votes owner (review of the speeches part) · **Proposed**
- Decision: speech rows come only from GovInfo issue ZIPs that `collect speeches`
  downloads, never from an earlier export. Collect keeps the members the build
  reads (MODS, Senate HTML, an opening PDF when the HTML date is incomplete)
  unchanged in one `members.zip` per issue, with a manifest record per member
  (archive URL, member path, size, SHA-256, retrieval time). The issue ZIP itself
  is not kept (D10 "Archives" and "Bundles"). Nothing is deleted:
  `data/raw/speeches/` (zips, manifests, and collect's `issue.json` and
  `collection.json`) is uploaded to Hugging Face like other raw files.
- Senate floor days, used to find days that have no GovInfo issue of their own,
  come from senate.gov's floor archive. When senate.gov refuses (it answered
  HTTP 403 on 2026-11-27), collect uses the official roll-call days instead and
  records which list it used in `collection.json`. Days without votes are then
  not checked.
- Why: the first version deleted the extracted sources after each build, so any
  rebuild or top-up meant downloading every issue ZIP again (about 91 GB). Kept
  and shared, a top-up downloads only new issues and a parser fix rebuilds offline.

## D17. Conservative dates for overnight Senate proceedings
- 2026-11-25 · speeches owner · **Proposed**
- Decision: use each book's printed Senate calendar date, with an opening PDF
  fallback when the HTML date is incomplete. Advance uncertain turns to the latest
  calendar date supported by the book's proceedings, including explicit dated
  adjournment text and its numbered roll calls matched to the official roll-call
  table. Apply the conservative date in `speech_date` itself.
  An article ending before a later, officially dated roll call has that vote's
  date as an upper bound; overlapping pages remain conservatively dated.
  The bound applies only to articles that show floor procedure (a presiding-officer
  or clerk line). Statements handed in for printing (tributes, statements on
  introduced bills, notices) keep the sitting's end date: their place in the Record
  doesn't show when they were handed in (added 2026-11-27, votes owner).
- Why: the MODS issue date can be a legislative day, and even a correct printed
  opening date can precede debate after midnight. Date-only context must not make
  that later debate available to an earlier vote. Conservative dates sacrifice
  some usable earlier context rather than introducing future content.

## D18. One copy of each statement, excluding inserted documents
- 2026-11-25 · speeches owner · **Proposed**
- Decision: retain the original named-turn boundaries and their turn indices.
  Exclude presiding-officer and clerk turns. Resolve speakers only within the
  article's MODS speaking-member list; ambiguous or noncanonical IDs stay null.
  Prefer the umbrella article for introduced-bill statements when MODS identifies
  its enclosed individual copies. Parse a granule once across issue aliases,
  preferring the shortest package ID, then lexical order. A repackaged book with
  changed book labels is also kept once only when its complete article inventory,
  printed-page IDs, titles, categories, speakers, conservative dates and rendered
  text match; ignore only the generated Record header. Fail validation on any
  remaining identical text longer than 500 characters for the same senator/date.
  End a turn where material the speaker asked to print starts, and omit that
  material until the next original speaker boundary: at the Record's editorial
  insertion formula, at a "The material follows:" line, or, without either, at the
  document printed indented right after the request or at the end of the turn. A
  request to print something "at the conclusion of my remarks" does not end the
  remarks, and an indented quotation inside the remarks stays (changed 2026-11-27,
  votes owner: the first version dropped everything after any such request).
  When distinct inserted notices leave an identical consent introduction over
  500 characters for the same senator and date, keep the copy that comes first in
  build order (issue, article, turn). Require insertion-boundary evidence for
  every copy; other identical long texts still fail validation. Section-title
  variants do not change the spoken introduction.
  Also keep one copy (the first in build order) of an identical long procedural
  absence announcement for the same identified senator/date only when every copy
  consists of an absence
  notice in a cloture or executive-calendar/session article with a live numbered
  roll-call result. These announcements can genuinely be repeated at separate
  votes; their intentional collapse is logged, rather than treating the source
  articles as duplicates. Ordinary repeated debate is not covered by this rule.
- Why: individual bill articles and issue aliases repeat published statements;
  spending lists, letters and similar inserted documents are not the speaker's
  own words. Stable source-based IDs remain recoverable from the manifests.

## D19. `make-dataset`: one command, settings from configs
- 2026-11-30 · votes owner (datasets owner) · **Accepted** (team)
- Decision: `synth-senate make-dataset --name N` with exactly one of `--bioguide-id`,
  `--random N --seed S` or `--all` writes `data/datasets/N/` (schema.md "Generated
  datasets"). Settings apply in this order, each overriding the one before: the
  `datasets:` section of `configs/project.yaml`, `--config FILE`, the dedicated flags
  (`--cutoff`, `--no-<block>`, `--drop block.field`, …), then `--set key=value`.
  Unknown keys and wrong types fail. The resolved config (chosen senators, dates) is
  saved with the dataset, so `--config` with it rebuilds the same examples. Limits use
  -1 for "no limit" and 0 for "none". `--dry-run` writes nothing; an existing folder is
  replaced only with `--overwrite`. Uploads stay with the `hf` CLI (D13).
- Why: D12 asks for one script driven by configs; flags make the planned experiments
  one-liners, and the saved config keeps every run reproducible.

## D20. Windows, and what a prompt may show
- 2026-11-30 · votes owner · **Accepted** (team)
- Decision: cutoff 2024-01-01 (Llama 3.1 8B's pretraining data ends in December
  2023). Train = votes in [scope_start, cutoff), or [scope_start, val_start) with an
  optional validation window [val_start, cutoff); test = [cutoff, test_end], where
  test_end defaults to the last vote date. The speeches table must reach the last
  vote day before the dataset's last example (the newest day a prompt can use),
  otherwise the build fails. A test prompt may use every row dated before its
  vote (time rule 2), including earlier test-period votes and speeches; training
  examples are all before the cutoff, so nothing after it reaches training.
- Why: test prompts are then built the same way as training prompts. Freezing test
  prompts at the cutoff would show a 2026 vote with 2023 context; using only
  test-period rows would leave early-2024 prompts almost empty. Consequence for G4:
  new senators' later test prompts show their own earlier votes; use `--no-past-votes`
  if G4 should have none.

## D21. Choosing senators
- 2026-11-30 · votes owner · **Accepted** (team)
- Decision: the pool is every senator with an example in [scope_start, test_end].
  `--filter` (only with `--random`/`--all`): several filters must all hold, commas
  inside one mean any value. party, caucus and state match any affiliations period
  overlapping the window (a party switcher matches both parties). `break_rate` (share
  of votes against the majority of the other caucus members, ties not counted) uses
  only the training window. Filters choose senators, not votes. `--random N` shuffles
  the pool, sorted by bioguide_id, with the seed and takes the first N. A senator
  listed with `--bioguide-id` must have test examples (otherwise the build stops); a
  group fails only if the whole test split is empty.
- Why: choosing senators by their test-period behavior would bias the results; a
  fixed set of filter fields lets each one state its time rule; the same pool and seed
  always give the same group.

## D22. Prompt inputs and their limits
- 2026-11-30 · votes owner · **Accepted** (team)
- Decision: besides the vote itself, the prompt has five blocks that can be switched
  off, with fields that can be dropped: `senator` (name, gender, age), `affiliations`
  (party, caucus, state, senate_since), `bios` (newest version before the vote's date,
  first 2,000 characters cut at a paragraph or sentence end), `speeches` (the
  senator's 3 newest speeches of at least 500 characters from the 365 days before the
  vote's date, each cut to 1,500 characters) and `past_votes` (up to 5 earlier votes on
  the same measure, then the 20 newest others; Yea/Nay only). A switched-off field is
  left out, never shown as "unknown". Wording comes from a versioned template
  (`persona_v1`); messages are model-neutral chat messages. Limits count characters,
  so no tokenizer is needed.
- Why: about 2,600 tokens per prompt. Whole bios average 18,700 characters; 59% of
  examples have an earlier vote by the same senator on the same measure; speech turns
  under 500 characters are mostly procedure (the median turn has 345 characters). Speeches about the voted measure need
  `mentioned_measure_ids`, which is empty (docs/todo.md).
- Note for ablations: dropping a field doesn't remove the information. The bio's first
  sentence names party and state, and the name lets a model recall the party.

## D23. Evaluation facts go in `meta`, never in prompts
- 2026-11-30 · votes owner · **Accepted** (team)
- Decision: each example carries the facts listed in schema.md ("One example"),
  including `caucus_majority` from the *other* members of the senator's caucus,
  `breaks_with_caucus` (null on a tie), `party_line` and `margin`, and the IDs and
  dates of everything in its prompt. Whether a vote passed is not stored. Per-senator
  statistics are computed during evaluation from `train.jsonl`.
- Why: RQ2, the B2 baseline and checks C1/C5 need these, and they come from other
  senators' votes (time rule 4). Counting the senator's own vote would pull the
  majority toward agreement. Recorded prompt contents let anyone re-check the time
  rule from the files alone. Passing depends on rules the tables don't store (D11).

## D24. Optional cap on training examples
- 2026-11-30 · votes owner · **Accepted** (team)
- Decision: `--max-train-per-senator N` keeps N random training examples per senator,
  seeded by the seed and the senator, so adding senators doesn't change the others.
  Validation and test are never cut; dropped examples still appear as past votes.
- Why: all senators give 362,966 training examples, about 1 billion tokens per epoch
  (5.9 GB of JSONL), too much to train on one GPU in our time.

## Open questions
- Bill descriptions beyond the vote XML (CRS summaries or text from Congress.gov),
  added later as dated rows only. Known case: for "shell" bills the title printed
  on the vote is the original one. senate.gov describes the 2024-02-13 passage of
  H.R. 815 (the Ukraine/Israel aid package) as "A bill to amend title 38 … veterans …".
- Whether to collect House votes for senators who came from the House.
