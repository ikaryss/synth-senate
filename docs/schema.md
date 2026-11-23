# Data schema

This file is the contract between the three data owners. Every table in
`data/processed/` (and in the Hugging Face dataset repo under `processed/`) must
match it. Change it only through a pull request that the other owners review,
and log the reason in [`decisions.md`](decisions.md).

Status: **v0.1 draft (2026-11-22)**, checked against real 2024–2025 data with a
prototype build (see "Validation" at the end).

## Conventions (apply to every table)

| Convention | Rule | Why |
|---|---|---|
| Senator key | `bioguide_id`, e.g. `S000148` | Official, stable for a career, and every other ID system maps to it. Names are never keys. |
| Vote key | `vote_id = s{congress}-{session}-{roll:05d}`, e.g. `s119-1-00001` | Senate roll numbers restart each session; matches senate.gov file names. |
| Measure key | `measure_id = {congress}-{type}-{number}`, e.g. `119-s-5`, `118-hr-4366`, `119-pn-11`, `118-samdt-1384` | Bill numbers restart each Congress; maps 1:1 to Congress.gov API paths. Types below. |
| Dates | ISO `YYYY-MM-DD` strings | Sort and compare correctly as text in every tool. |
| Times | Vote times in US Eastern time, as published: `YYYY-MM-DD HH:MM` | No timezone conversion errors; most logic uses dates only. |
| Time intervals | `[valid_from, valid_to)`: start inclusive, end **exclusive** | Sources use the same day as one period's end and the next one's start (e.g. terms end and begin on Jan 3). |
| Provenance | Every table has `source`, `source_url`, `retrieved_at` (UTC ISO timestamp) | Debugging, re-downloading stale rows, merging sources, bibliography access dates. Exception: `votes` inherits provenance from `rollcalls` via `vote_id`. |
| Point in time | Anything that changes over time carries its own date (`vote_date`, `version_date`, `speech_date`, `valid_from`/`valid_to`) | Prompts are later built "as of" a date; we can only filter out the future if every fact is dated. |
| Analysis-only columns | Marked **(A)** below | Outcomes of votes. Needed for evaluation, must never be put into a model prompt. |
| Missing values | Real nulls, never `""`, `"N/A"`, or a guess | An unmatched speaker or missing summary must be visible, not invented. |
| File format | Parquet; large tables split per Congress (`votes/congress=119/part-0.parquet`) | Compact, typed, read directly by pandas and DuckDB. |

`measure_id` types (Congress.gov's lowercase codes):

| senate.gov `document_type` | type | Example `measure_id` |
|---|---|---|
| `S.` | `s` | `119-s-5` |
| `H.R.` | `hr` | `118-hr-815` |
| `S.J.Res.` / `H.J.Res.` | `sjres` / `hjres` | `119-sjres-7` |
| `S.Res.` / `H.Res.` | `sres` / `hres` | `118-sres-12` |
| `S.Con.Res.` / `H.Con.Res.` | `sconres` / `hconres` | `119-sconres-7` |
| `PN` (nomination) | `pn` | `119-pn-11`; partitioned nominations keep the part: `119-pn-11-13` (Rubio, part 13 of the PN11 batch). Common: 333 of 585 nomination votes in 2024–2025. |
| `S.Amdt.` (amendment) | `samdt` | `118-samdt-1384` |
| `Treaty Doc.` | `treatydoc` | `118-treatydoc-5` |

## How the tables connect

```
                    senators (bioguide_id)
              /        |          |         \
     affiliations    votes       bios      speeches
                       |                      :
                  rollcalls (vote_id)         : mentioned_measure_ids
                    |        \                :
          measure_id|         amendment_id    :
                    v         v               :
                    measures (measure_id) <····
                 /             \
   measure_summaries      cosponsorships ── senators
```

## Ownership

| Owner | Tables |
|---|---|
| Votes owner (also owns shared `common/` code) | `senators`, `affiliations`, `rollcalls`, `votes`, `measures`, `measure_summaries`, `cosponsorships` |
| Bios owner | `bios` |
| Speeches owner | `speeches` |

`senators` and `affiliations` are built first: the other two parts use them to
know whom to collect and to translate their source's IDs into `bioguide_id`.

Scope: every person with a Senate term overlapping **2013-01-03 → today**
(113th Congress onward); see `decisions.md` D2.

---

## `senators`: one row per person

Key: `bioguide_id`. Source: unitedstates/congress-legislators (+ Voteview for extra ICPSR ids).

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `bioguide_id` | string | no | Primary key. |
| `lis_id` | string | no | Senate's internal ID used in senate.gov vote XML (e.g. `S428`). |
| `icpsr_ids` | list\<int\> | no (may be empty) | Voteview IDs. **A person can have several** (Voteview issues a new one after a party switch). |
| `govtrack_id` | int | yes | GovTrack ID. |
| `wikipedia_title` | string | yes | Article title, used by the bios owner. |
| `wikidata_id` | string | yes | Wikidata QID. |
| `first_name`, `last_name`, `official_full_name` | string | no | As in congress-legislators. Display only, never for joins. |
| `birthday` | date | yes | |
| `gender` | string | yes | `M` / `F`. |
| `source`, `source_url`, `retrieved_at` | string | no | Provenance. |

## `affiliations`: one row per period of service with one party

Key: `bioguide_id` + `chamber` + `valid_from`. Source: congress-legislators
`terms[]`, split by `party_affiliations[]` when a party changes mid-term.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `bioguide_id` | string | no | → `senators`. |
| `chamber` | string | no | `senate` or `house`. House periods are kept for senators who served there (see D9). |
| `valid_from` | date | no | First day of the period (inclusive). |
| `valid_to` | date | no | Day the period ends (**exclusive**). For a current term: the scheduled end of the term. **Build rule:** congress-legislators records early departures (resignation, death) as the *last day served*, so for a term whose end is not a Jan 3 date, `valid_to = end + 1 day` (Vance voted on his recorded end date 2025-01-09, Rubio on 2025-01-20). See D5. |
| `state` | string | no | Two-letter code. |
| `senate_class` | int | yes | 1, 2 or 3 (Senate only); tells which election year the seat is up. |
| `district` | int | yes | House only. |
| `party` | string | no | `D`, `R`, `I` (others as given). |
| `caucus` | string | no | Party the member organizes with: `D` or `R`. Equals `party` for D/R; for independents it comes from the source (Sanders, King, and Manchin after 2024-05-31 → `D`). **Party-line baselines use `caucus`.** |
| `source`, `source_url`, `retrieved_at` | string | no | |

Lookup rule: "party of X on date d" = the row with `valid_from <= d < valid_to`.
Exactly one Senate row must match every vote (tested).

## `rollcalls`: one row per Senate roll-call vote

Key: `vote_id`. Source: senate.gov per-vote XML (primary); Voteview for cross-checks.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `vote_id` | string | no | `s{congress}-{session}-{roll:05d}`. |
| `congress`, `session`, `roll_number` | int | no | Official numbering (`roll_number` restarts each session). |
| `vote_datetime_et` | string | no | `YYYY-MM-DD HH:MM`, Eastern time. |
| `vote_date` | date | no | Date part, used for all as-of logic. |
| `question` | string | no | Short question, e.g. `On the Cloture Motion`. |
| `question_text` | string | no | Full question, e.g. `On Cloture on the Motion to Proceed S. 5`. Needed because generic questions (`On the Motion`) only say what the motion was here. |
| `vote_title` | string | yes | senate.gov title, e.g. `Motion to Invoke Cloture: Motion to Proceed to S. 5`. |
| `vote_type` | string | no | Derived category from `question` + `question_text` (whitespace-normalized); the mapping lives in `vote_types.py` and the list in `decisions.md` D8. |
| `majority_requirement` | string | no | `1/2`, `3/5`, `2/3`. |
| `measure_id` | string | yes | What is being voted on: the bill/resolution/nomination. **For amendment votes, the bill the amendment would change** (from `amendment_to_document_number`). Null for purely procedural votes (e.g. motion to adjourn). |
| `amendment_id` | string | yes | e.g. `118-samdt-1384` when the vote is on (or about) an amendment. |
| `document_title` | string | yes | Title text as printed on the vote. |
| `amendment_purpose` | string | yes | Purpose text; null when senate.gov says `No Statement of Purpose on File.` |
| `result` **(A)** | string | no | e.g. `Cloture on the Motion to Proceed Agreed to`. |
| `yeas`, `nays`, `present`, `absent` **(A)** | int | no | Official counts. |
| `tie_breaker_by`, `tie_breaker_vote` **(A)** | string | yes | Vice President's tie-breaking vote (not in `votes`). |
| `source`, `source_url`, `retrieved_at` | string | no | |

## `votes`: one row per senator per roll call

Key: `vote_id` + `bioguide_id`. Source: the `<members>` list in the same XML.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `vote_id` | string | no | → `rollcalls`. |
| `bioguide_id` | string | no | → `senators` (translated from `lis_member_id`). |
| `position` | string | no | Exactly as published: `Yea`, `Nay`, `Not Voting`, `Present`, `Guilty`, `Not Guilty`. Mapping to model labels happens later (D10). |
| `party_raw`, `state_raw` | string | no | Letters printed by senate.gov, **audit only**. Use `affiliations` for party; senate.gov can lag (D4). |

## `measures`: one row per bill, resolution, nomination, amendment or treaty

Key: `measure_id`. Source: Congress.gov API (bill / nomination / amendment / treaty
endpoints), collected only for measures referenced by `rollcalls`.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `measure_id` | string | no | See types above. |
| `measure_type`, `congress`, `number` | string, int, string | no | Parsed parts of the ID. |
| `title` | string | yes | Official title (bills) or nomination description (`Scott Bessent, of South Carolina, to be Secretary of the Treasury.`). |
| `short_title` | string | yes | e.g. `Laken Riley Act`. |
| `policy_area` | string | yes | CRS policy area (bills only), e.g. `Immigration`. Needed for RQ4. |
| `sponsor_bioguide_id` | string | yes | Bill/amendment sponsor. |
| `introduced_date` | date | yes | Introduced (bills/amendments) or received (nominations). |
| `parent_measure_id` | string | yes | Amendments: the measure they amend. |
| `purpose` | string | yes | Amendments: purpose/description text. |
| `source`, `source_url`, `retrieved_at` | string | no | |

Deliberately **not stored**: `latestAction`, "became law" and similar outcome
fields. They reveal results and are never needed as inputs.

## `measure_summaries`: one row per version of a bill's CRS summary

Key: `measure_id` + `version_code`. Source: Congress.gov `/bill/.../summaries`.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `measure_id` | string | no | → `measures`. |
| `version_code` | string | no | Congress.gov version code (`00` = introduced, …). Part of the key because two versions can share a date. |
| `version_date` | date | no | `actionDate`: the legislative step this version describes. **Use this for as-of selection.** |
| `stage` | string | no | `actionDesc`, e.g. `Introduced in Senate`, `Passed Senate`, `Public Law`. |
| `text` | string | no | Summary text (HTML stripped). |
| `update_date` | string | no | When CRS last edited it. **Never use for as-of logic** (S.5's "Public Law" summary was edited in 2026). |
| `source`, `source_url`, `retrieved_at` | string | no | |

As-of rule: for a vote on date d, use the latest version with `version_date < d`.

## `cosponsorships`: one row per senator cosponsoring a bill

Key: `measure_id` + `bioguide_id` + `date_added`. Source: Congress.gov `/bill/.../cosponsors`.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `measure_id` | string | no | → `measures`. |
| `bioguide_id` | string | no | → `senators`. Only Senate cosponsors are needed; House cosponsors may be dropped. |
| `date_added` | date | no | `sponsorshipDate`. |
| `is_original` | bool | no | Signed on the day the bill was introduced. |
| `date_withdrawn` | date | yes | `sponsorshipWithdrawnDate`; null if never withdrawn. |
| `source`, `source_url`, `retrieved_at` | string | no | |

As-of rule: a senator "is a cosponsor at date d" if `date_added < d` and
(`date_withdrawn` is null or `date_withdrawn >= d`).

## `bios`: one row per version of one senator's biography from one source

Key: `bioguide_id` + `source` + `version_date`. Owner: bios.

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `bioguide_id` | string | no | → `senators`. |
| `source` | string | no | `wikipedia`, `bioguide`, `congress_gov`, … |
| `version_date` | date | no | Date the text represents: the Wikipedia revision's timestamp; for sources without history, the download date. |
| `as_of_requested` | date | yes | The cutoff date this version was requested for (e.g. `2023-12-31`), if any. |
| `revision_id` | string | yes | Wikipedia revision ID, so the exact text can be re-fetched. |
| `text` | string | no | Plain text, markup removed. |
| `url` | string | no | Link to this exact version. |
| `source_url`, `retrieved_at` | string | no | |

Must include, for each senator: the current version **and** a version as of
each candidate cutoff date (D11).

## `speeches`: one row per speech turn by one speaker

Key: `speech_id`. Owner: speeches. Source: GovInfo Congressional Record (or a
reused corpus, see `data_sources.md`).

| Column | Type | Null? | Meaning |
|---|---|---|---|
| `speech_id` | string | no | `{granule_id}#{turn}`, e.g. `CREC-2025-01-08-pt1-PgS46-3#4`. |
| `bioguide_id` | string | **yes** | → `senators`. Null if the speaker could not be matched; never guessed (D12). |
| `speaker_label_raw` | string | no | As printed, e.g. `Mr. SCHUMER`. |
| `speech_date` | date | no | Date of the Record issue. Same-day speeches may come after a vote, so as-of filters use `speech_date < vote_date`. |
| `congress`, `session` | int | no | |
| `chamber` | string | no | `senate` (House speeches dropped unless D9 changes). |
| `granule_id`, `granule_title` | string | no | GovInfo article ID and title (e.g. `LAKEN RILEY ACT--Motion To Proceed`). |
| `text` | string | no | The speaker's words for this turn. |
| `n_words` | int | no | For filtering short procedural turns. |
| `is_procedural` | bool | no | Presiding officer, unanimous-consent requests, quorum calls, etc. Rule in `decisions.md`. |
| `mentioned_measure_ids` | list\<string\> | no (may be empty) | Measures named in the text, **in the `measure_id` format above**, so speeches can later be linked to votes on the same bill. |
| `source`, `source_url`, `retrieved_at` | string | no | |

---

## Checks every build must pass

Each owner implements these as tests for their tables:

1. Keys are unique.
2. Every `bioguide_id` exists in `senators` (except null speakers in `speeches`).
3. Per roll call, `Yea`+`Guilty` positions = `yeas` and `Nay`+`Not Guilty` = `nays`.
4. Every vote falls inside exactly one Senate `affiliations` period.
5. Every non-null `measure_id` / `amendment_id` / `mentioned_measure_ids` entry matches the ID format.
6. No event date (`vote_date`, `version_date`, `speech_date`, `date_added`, `valid_from`) is later than the row's `retrieved_at` (`valid_to` may be in the future: scheduled term ends).
7. Votes agree with Voteview (join on `congress`, `session`, Voteview `clerk_rollnumber`), allowing documented exceptions only.

## Validation

A throwaway prototype built `senators`, `affiliations`, `rollcalls`, `votes`
and `measures` from real data for 2024–2025 (998 roll calls, 99,791
senator-votes) and passed all checks above. Details and what it changed:
the "Prototype validation" section of `decisions.md`.
