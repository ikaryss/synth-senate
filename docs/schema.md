# Data schema

This file is the contract between the three data owners. Every table in
`data/processed/` (and under `processed/` in the Hugging Face dataset repo) must
match it. Change it only through a pull request that the other owners review,
and log the reason in [`decisions.md`](decisions.md).

Status: **v0.2 draft (2026-11-23)**, minimal core. It holds only what post-training
and first evaluations need. Raw downloads are kept unchanged (D10), so a column
can be added later without downloading again.

## The time rule (applies to every table)

**Future data must never reach an earlier example.**

1. **Every row is dated.** Each row carries the date or time at which its fact
   became true or known: `vote_datetime_et`, `valid_from`, `version_date`,
   `speech_date`. Tables keep history. A value is never overwritten with the
   current one, and a table stores **no undated value that can change over time**
   (for example a bill's current title or a current biography).
2. **One rule for building examples.** For an example whose vote happens at time t,
   prompt context may only use rows dated **strictly before t**. "Before" means:
   - **Votes:** an earlier `vote_datetime_et`. Within a session this is the same as
     a lower `roll_number`, so votes earlier the same day count as past and later
     ones don't.
   - **Date-only rows** (`speech_date`, `version_date`): an earlier **date**, so
     nothing from the vote's own day is used.
3. **Training windows.** A dataset built for a window [t1, t2] contains no row
   dated after t2, whether as a label or as context.
4. **Some columns are for lookups only** and must never appear in a prompt:
   - `affiliations.valid_to` can reveal a later party switch or departure. Use the
     table only through the lookup "party on date d".
   - The outcome of the vote being predicted, which other senators' `votes` reveal.

Rule 2 makes the window rule (3) hold for every example. The dataset builder
enforces it, and tests check it.

## Conventions

| Convention | Rule |
|---|---|
| Senator key | `bioguide_id`, e.g. `S000148`. Names are never keys. |
| Vote key | `vote_id = s{congress}-{session}-{roll:05d}`, e.g. `s119-1-00001`. |
| Measure key | `measure_id = {congress}-{type}-{number}`, lowercase Congress.gov type codes (table below). |
| Dates | ISO `YYYY-MM-DD`. Vote times in US Eastern time as published: `YYYY-MM-DD HH:MM`. |
| Intervals | `[valid_from, valid_to)`: start inclusive, end exclusive. |
| Missing values | Real nulls, never `""`, `"N/A"` or a guess. |
| Provenance | Recorded once per downloaded file in the raw `manifest.jsonl` (URL, `retrieved_at`, SHA-256), not repeated on every processed row. Exception: `bios` mixes sources, so it has a `source` column. |
| Format | Parquet. Large tables are split per Congress (`votes/congress=119/part-0.parquet`). |

`measure_id` types:

| senate.gov `document_type` | type | Example |
|---|---|---|
| `S.` / `H.R.` | `s` / `hr` | `119-s-5`, `118-hr-815` |
| `S.J.Res.` / `H.J.Res.` | `sjres` / `hjres` | `119-sjres-7` |
| `S.Res.` / `H.Res.` | `sres` / `hres` | `118-sres-12` |
| `S.Con.Res.` / `H.Con.Res.` | `sconres` / `hconres` | `119-sconres-7` |
| `PN` (nomination) | `pn` | `119-pn-11`; a part of a partitioned nomination keeps its part: `119-pn-11-13` |
| `S.Amdt.` | `samdt` | `118-samdt-1384` |
| `Treaty Doc.` | `treatydoc` | `118-treatydoc-5` |

These are the types that can appear inside a `measure_id`. A vote **without a
document** has no measure, so it gets `measure_id = null` rather than a "null type".
Examples are motions to adjourn and some points of order. The rule is:
- senate.gov `document_type` is empty → `measure_id` is null;
- a `document_type` that is not in this table → **the build fails**, and we add
  the type here (so a new type is never silently turned into null).

## Tables and owners

| Owner | Table | Source |
|---|---|---|
| votes | `senators`, `affiliations` | unitedstates/congress-legislators |
| votes | `rollcalls`, `votes` | senate.gov roll-call vote XML |
| bios | `bios` | owner's choice (see `data_sources.md`) |
| speeches | `speeches` | owner's choice (see `data_sources.md`) |

`senators` and `affiliations` are built first, because the other parts use them
to know whom to collect and to map their sources' IDs to `bioguide_id`.
Scope: everyone with a Senate term overlapping 2013-01-03 → today (D2).

```
            senators (bioguide_id)
       /         |          |        \
affiliations   votes       bios    speeches
                 |
           rollcalls (vote_id)
```

---

## `senators`: one row per person

Key: `bioguide_id`. These values don't change over time.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `bioguide_id` | string | no | Primary key. |
| `lis_id` | string | no | ID used in senate.gov vote XML (e.g. `S428`); needed to translate votes. |
| `wikipedia_title` | string | yes | For the bios owner. |
| `first_name`, `last_name`, `full_name` | string | no | For display and prompts only, never for joins. |
| `birthday` | date | yes | |
| `gender` | string | yes | `M` / `F`. |

## `affiliations`: one row per Senate period with one party and state

Key: `bioguide_id` + `valid_from`. A term is split where the party changes mid-term.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `bioguide_id` | string | no | → `senators`. |
| `valid_from` | date | no | First day (inclusive). |
| `valid_to` | date | no | End (exclusive). **Lookup only, never in prompts** (time rule 4). Early departures: the source records the last day served, so `valid_to = end + 1 day` when `end` is not a Jan 3 date (D5). |
| `state` | string | no | Two-letter code. |
| `party` | string | no | `D`, `R`, `I`, … |
| `caucus` | string | no | `D` or `R`; for independents taken from the source. Party-line logic uses `caucus`. |

Lookup: "party of X on date d" = the row with `valid_from <= d < valid_to`.
Exactly one row must match every vote.

## `rollcalls`: one row per Senate roll-call vote

Key: `vote_id`. All fields come from the vote's own XML, which is published at
the time of the vote.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `vote_id` | string | no | `s{congress}-{session}-{roll:05d}`. |
| `congress`, `session`, `roll_number` | int | no | Official numbering. |
| `vote_datetime_et` | string | no | `YYYY-MM-DD HH:MM`, Eastern time. **Time key.** |
| `vote_date` | date | no | Date part. |
| `question` | string | no | e.g. `On the Cloture Motion`. |
| `question_text` | string | no | Full question, whitespace-normalized, e.g. `On Cloture on the Motion to Proceed S. 5`. |
| `vote_title` | string | yes | e.g. `Motion to Invoke Cloture: Motion to Proceed to S. 5`. |
| `document_title` | string | yes | Title of the measure as printed on the vote. |
| `amendment_purpose` | string | yes | Null when senate.gov says `No Statement of Purpose on File.` |
| `majority_requirement` | string | no | `1/2`, `3/5`, `2/3`. |
| `measure_id` | string | yes | What is voted on. For amendment votes, the bill being amended (D7). Null for purely procedural votes. |
| `amendment_id` | string | yes | e.g. `118-samdt-1384`. |

Not stored, because the raw XML has them and they can be recomputed: the result,
the official counts (checked during the build) and the Vice President's tie-breaking vote.

## `votes`: one row per senator per roll call

Key: `vote_id` + `bioguide_id`. Its date comes from `rollcalls`.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `vote_id` | string | no | → `rollcalls`. |
| `bioguide_id` | string | no | → `senators` (translated from `lis_member_id`). |
| `position` | string | no | As published: `Yea`, `Nay`, `Not Voting`, `Present`, `Guilty`, `Not Guilty` (D8). |

## `bios`: one row per dated version of a biography (minimum columns; owner may add)

Key: `bioguide_id` + `source` + `version_date`.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `bioguide_id` | string | no | → `senators`. |
| `source` | string | no | e.g. `wikipedia`. |
| `version_date` | date | no | **Time key**: the date the text was written. For Wikipedia, the revision's timestamp. For sources without history, the download date, which means they can't be used for past windows. |
| `text` | string | no | Plain text. |
| `url` | string | no | Link to this exact version (e.g. Wikipedia `oldid`). |

To cover a window that ends at t2, there must be a version dated before t2. The
dates to collect come from the dataset configs.

## `speeches`: one row per speech turn by one speaker (minimum columns; owner may add)

Key: `speech_id`.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `speech_id` | string | no | Unique, stable ID. |
| `bioguide_id` | string | **yes** | → `senators`. Null if the speaker can't be matched; never guessed. |
| `speech_date` | date | no | **Time key** (date only, so a vote on the same day can't use it). |
| `title` | string | yes | Record section title. |
| `text` | string | no | The speaker's words. |
| `mentioned_measure_ids` | list\<string\> | yes | Optional: measures named in the text, in `measure_id` format. |

---

## Generated datasets (`datasets/` in the Hugging Face repo)

The repo is `synth-senate/data` (private, dataset type). Everyone authenticates with
`hf auth login` on each machine; no tokens in `.env`. The local `data/` folder
mirrors the repo layout (`data/raw/…`, `data/processed/…`, `data/datasets/…`).

Datasets for training and evaluation are generated from the processed tables by
one script, from a config file. They are pushed to `datasets/{name}/`, and
training machines load them from Hugging Face. Each dataset folder contains:

- `config.yaml`: the exact config used (senators, windows, label rule, format).
- `meta.json`: the processed-data revision (Hugging Face commit) and code commit
  it was built from, and the creation time.
- `train.jsonl` / `test.jsonl` (or as the config says).

Label rule (default, set in the config): `Yea`/`Guilty` → Yea, `Nay`/`Not Guilty`
→ Nay, other positions are not used as examples.

## Checks every build must pass

1. Keys are unique.
2. Every `bioguide_id` exists in `senators` (except null speakers in `speeches`).
3. During the vote build: per roll call, the counted positions equal the XML's official yea/nay counts.
4. Every vote falls inside exactly one `affiliations` period.
5. Every `measure_id` / `amendment_id` matches the ID format.
6. Time rule: no dated row is later than its file's `retrieved_at`. In generated
   datasets, no context row is dated at or after its example's time (date-only
   rows: not on or after the example's date), and nothing is dated after the window end.
