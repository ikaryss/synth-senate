# Decisions log

Judgment calls about the data, with the reason for each. Add new entries at the
end; to change a decision, add a new entry that supersedes the old one (don't
edit history). Status: **Proposed** (needs team agreement) → **Accepted**, or
**Open** (not decided yet).

Template:

```
## Dn. Title
- Date / author / status:
- Decision:
- Why:
- Consequences:
```

---

## D1. `bioguide_id` is the only senator key
- 2026-11-22 · votes owner · **Proposed**
- Decision: every table identifies senators by `bioguide_id`. Other IDs (`lis_id`,
  `icpsr_ids`, names) appear only in `senators` and as `*_raw` audit columns.
- Why: official and career-stable, used by Congress.gov and GovInfo, and
  congress-legislators maps every other ID system to it. Voteview IDs change on a
  party switch; names are ambiguous (two Senator Scotts).
- Consequences: each part translates its source's IDs at build time and fails
  the build on any ID it can't translate.

## D2. Scope: senators serving from 2013-01-03 (113th Congress) onward
- 2026-11-22 · votes owner · **Proposed**
- Decision: collect everyone with a Senate term overlapping 2013-01-03 → today
  (~176 people), and Senate votes/speeches from the 113th Congress onward.
- Why: congress-legislators records `caucus` from the 113th Congress; this gives
  ~10 years of history before any plausible model cutoff; still small (votes for
  one Congress ≈ 2–3 MB).
- Consequences: the start year can be moved later by re-running collectors with
  a different range; nothing in the schema depends on it.

## D3. senate.gov XML is the primary vote source; Voteview is the check
- 2026-11-22 · votes owner · **Proposed**
- Decision: build `rollcalls`/`votes` from senate.gov per-vote XML. Use Voteview
  only to cross-check positions and, later, for ideology features.
- Why: official source; has the full question text, amendment numbers and
  purposes that prompts need. In the prototype, Voteview agreed with senate.gov
  on 99.997% of 99,791 senator-votes; the 3 disagreements were Voteview errors
  (its totals didn't match the official counts, senate.gov's did).
- Consequences: we download one XML per vote (slow but cacheable). Join to
  Voteview only on `congress + session + clerk_rollnumber`.

## D4. Party and caucus come only from `affiliations`
- 2026-11-22 · votes owner · **Proposed**
- Decision: party on a date = the `affiliations` row covering that date (from
  congress-legislators). senate.gov's printed party letter is stored as
  `votes.party_raw` for auditing only. Party-line logic uses `caucus`.
- Why: senate.gov lagged Manchin's 2024-05-31 switch (printed `D` until
  2024-06-03); Congress.gov `partyHistory` has year precision only.
- Consequences: the check "senate.gov letter = affiliations" has a documented
  exception list (currently: Manchin, 2024-05-31 to 2024-06-03).

## D5. Time intervals are half-open `[valid_from, valid_to)`
- 2026-11-22 · votes owner · **Proposed**
- Decision: start date inclusive, end date exclusive, everywhere.
- Why: sources reuse the switch day as both the end of one period and the start
  of the next (Manchin `… → 2024-05-31` then `2024-05-31 → …`; terms end and
  begin on Jan 3). With inclusive ends, a vote on that day would match two rows.
- Consequences: "on date d" means `valid_from <= d < valid_to`; tested by
  "exactly one period per vote".
- **Amendment after testing:** congress-legislators uses a *different* convention
  for early departures: the recorded `end` is the last day served (Vance's term
  ends 2025-01-09, Rubio's 2025-01-20, and both voted on those days). Build rule:
  if a term's end is not a Jan 3 date, `valid_to = end + 1 day`. Without this, 4
  senator-votes had no matching period.

## D6. ID formats for votes and measures
- 2026-11-22 · votes owner · **Proposed**
- Decision: `vote_id = s{congress}-{session}-{roll:05d}`;
  `measure_id = {congress}-{type}-{number}` with Congress.gov lowercase types
  (table in `schema.md`); nominations `119-pn-11`, or `119-pn-11-13` for part 13
  of a partitioned nomination (this is the majority case: 333 of 585 nomination
  votes in 2024–2025); amendments `118-samdt-1384`.
- Why: unique across sessions and Congresses, sortable, and maps directly to
  senate.gov file names and Congress.gov API paths.
- Consequences: the speeches owner writes `mentioned_measure_ids` in the same
  format, so speeches can be linked to votes on the same bill.

## D7. Amendment votes point at the bill they amend
- 2026-11-22 · votes owner · **Proposed**
- Decision: for votes on amendments, `rollcalls.measure_id` = the amended bill
  (from `amendment_to_document_number`), and `rollcalls.amendment_id` = the amendment.
- Why: senate.gov gives amendment votes a document of type `S.Amdt.` with an
  empty number; without this rule those votes would have no link to the bill's
  title, summary and policy area.
- Consequences: "all votes on bill X" includes its amendment votes; amendment
  details live in `measures` rows of type `samdt`.

## D8. Vote types (draft taxonomy)
- 2026-11-22 · votes owner · **Proposed**, to be reviewed with the evaluation owner
- Decision: classify each roll call from `question` and whitespace-normalized
  `question_text` into: `cloture`, `motion_to_proceed`, `nomination`, `passage`,
  `amendment`, `motion_to_table`, `budget_point_of_order` (points of order,
  motions to waive), `motion_to_commit` (incl. recommit), `concurrence`,
  `motion_to_discharge`, `motion_to_instruct`, `appeal_ruling_of_chair`
  ("On the Decision of the Chair"), `veto_override`, `treaty`, `impeachment`,
  `procedural` (adjourn, recess, close the doors, attendance, reconsider, refer,
  proceed to legislative session), `other_motion` (should stay empty).
- 2024–2025 counts with the prototype rules: cloture 331, nomination 279,
  amendment 98, motion_to_proceed 84, passage 65, budget_point_of_order 29,
  motion_to_commit 28, motion_to_table 25, motion_to_discharge 15,
  concurrence 15, procedural 12, other_motion 10 (→ procedural/waive after the
  two fixes above), appeal_ruling_of_chair 4, veto_override 2, motion_to_instruct 1.
- Why: RQ4 needs errors by vote type, and "Yea" means different things per type
  (a Yea to table an amendment kills it). The generic question `On the Motion`
  hides commits, waivers and concurrences, so the full text is needed.
- Consequences: the mapping lives in one reviewed module (`vote_types.py`) with
  tests; anything landing in `other_motion` is reviewed by hand.

## D9. Keep House service periods in `affiliations`
- 2026-11-22 · votes owner · **Proposed**
- Decision: `affiliations` includes House periods for people in scope;
  `rollcalls`/`votes`/`speeches` stay Senate-only for now.
- Why: several 2025 senators have no prior Senate record but long House careers
  (see Validation). Keeping their House periods costs nothing and leaves the
  option of using House votes for them later.
- Consequences: whether to collect House votes is **Open** (decide with the
  experiment design).

## D10. Store positions exactly as published; label mapping comes later
- 2026-11-22 · votes owner · **Proposed**
- Decision: `votes.position` keeps senate.gov values (`Yea`, `Nay`, `Not Voting`,
  `Present`, `Guilty`, `Not Guilty`). The mapping to model labels is a dataset
  decision, proposed as: Yea/Guilty → `Yea`, Nay/Not Guilty → `Nay`, others excluded.
- Why: different experiments may need different label rules; raw values keep
  that choice reversible.

## D11. Outcomes are analysis-only; summaries are chosen by `version_date`
- 2026-11-22 · votes owner · **Proposed**
- Decision: `rollcalls.result`, counts and tie-breakers are marked analysis-only;
  `latestAction` is not stored at all. A prompt for a vote on date d uses the
  latest summary with `version_date < d`, never `update_date`.
- Why: S.5's final summary is dated 2025-01-29 (Public Law), after all its
  Senate votes, but was edited on 2026-06-22. Selecting by edit date, or using
  the newest summary, would leak the outcome.

## D12. Bios keep dated versions; speeches never guess speakers
- 2026-11-22 · votes owner (for bios/speeches owners to confirm) · **Proposed**
- Decision: `bios` stores the current version and one version per candidate
  cutoff date (Wikipedia revision at or before that date). `speeches.bioguide_id`
  comes from GovInfo's granule `members[]` matched to the turn's speaker label;
  if no match, it is null.
- Why: Manchin's current Wikipedia article covers 2024–2026 events that his
  2023-12-31 version doesn't. A wrongly attributed speech is worse than a missing one.

## D13. Bioguide is not scraped
- 2026-11-22 · bios owner to confirm · **Open**
- Decision so far: bioguide.congress.gov returns 403 to scripts; we don't work
  around that. Look for an official bulk download; otherwise bios come from
  Wikipedia + congress-legislators + Congress.gov member data.

## D14. Raw downloads are kept and shared
- 2026-11-22 · votes owner · **Proposed**
- Decision: raw files are stored unchanged under `raw/{part}/{source}/{snapshot-date}/`
  in the Hugging Face dataset repo, bundled into one archive per session/year,
  each with a `manifest.jsonl` (URL without key, status, bytes, SHA-256, `retrieved_at`).
- Why: sources change and are slow to download (senate.gov ≈ 25 files/min);
  everyone builds from the same snapshot, and results stay reproducible.

## Open questions
- Model choice → training cutoff → test period (2024–2025 or later). Blocks the
  final list of `as_of_requested` dates for bios.
- House votes for senators who came from the House (D9).
- Build our own speech parser vs. reuse an existing corpus (speeches owner, after
  checking 2013–2026 Senate coverage).
- Rule for `speeches.is_procedural` (presiding officer, unanimous-consent
  requests, quorum calls, minimum length).
- Whether to collect House cosponsors (probably not).

---

## Prototype validation (2026-11-22)

A throwaway prototype (kept outside this repo) downloaded real data and built
the votes-side tables exactly as `schema.md` describes, then ran the checks.

**Data used:** congress-legislators (current + historical), all senate.gov vote
XML for 2024 (118-2, 339 votes) and 2025 (119-1, 659 votes), Voteview S118/S119,
plus samples from Congress.gov (S.5 bill, summaries, cosponsors, actions; H.R. 1
summaries; a member, a nomination, an amendment), GovInfo (Congressional Record
of 2025-01-08) and Wikipedia (Manchin as of 2023-12-31 and now).

**Built:** `senators` 176 rows, `affiliations` 854, `rollcalls` 998, `votes`
99,791, `measures` 399 (from vote documents only). Parquet sizes: all tables
together < 0.3 MB; raw senate.gov XML for two years: 33 MB. Downloading 998
vote files took ~30 min at a polite rate, with 0 failures.

**Checks (all pass after the fixes listed below):**

| # | Check | Result |
|---|---|---|
| C1 | every senate.gov `lis_member_id` maps to a `bioguide_id` | 115 senators, 0 unmapped |
| C2 | unique keys in all tables | 0 duplicates |
| C3 | per-senator positions add up to official yea/nay counts | 998/998 roll calls |
| C4 | every vote inside a Senate `affiliations` period | pass after the D5 amendment (failed for Vance, Rubio before) |
| C5 | senate.gov party letter = `affiliations` party | pass except documented Manchin lag (8 votes, 2024-06-03..05) |
| C6 | exactly one period matches each vote | pass |
| C7 | agreement with Voteview (`congress+session+clerk_rollnumber`) | 99.997%; 3 Voteview errors |
| C8 | every document type maps to a `measure_id` type | pass after adding the `S.Amdt.` rule (D7) |
| C9 | as-of party lookup: Manchin on 2024-05-30 → D; 2024-05-31 → I (caucus D) | pass |
| C10 | senators voting in 2025 whose Senate service began ≥ 2024 | 14 (9 ex-House): Schiff, Kim, Blunt Rochester, Banks, Slotkin, McCormick, Moreno, Curtis, Sheehy, Gallego, Alsobrooks, Justice, Husted, Moody |
| C11 | assemble one example as of the vote date (Alsobrooks, `s119-1-00001`) | D-MD, caucus D, cloture on S.5 (`119-s-5`), label Yea, **0 past Senate votes** |
| C12 | cosponsorship join (S.5 passage vote, `s119-1-00007`) | see below |
| C13 | as-of summary choice for every S.5 vote picks "Introduced", never the post-vote "Public Law" version | pass |

C12 result: S.5 had 51 Republican and 2 Democratic cosponsors (Fetterman and
Gallego, both added 2025-01-08). On passage (98 senators listed), every
cosponsor in the vote voted Yea (49 Republicans, 2 Democrats), while the 45
non-cosponsoring Democrats split 10 Yea / 35 Nay.

**What testing changed in the plan:**
1. D5 amended: early-departure term ends must be shifted by one day.
2. D7 added: amendment votes carry an `S.Amdt.` document with an empty number;
   the bill comes from `amendment_to_document_number`.
3. D6 clarified: partitioned nominations (`119-pn-11-13`) are the common case.
4. D8 extended: `On the Motion` (69 votes) must be classified from the full
   question text, after normalizing whitespace; added `appeal_ruling_of_chair`
   and recess/close-doors as `procedural`.
5. D4 confirmed with evidence: senate.gov's party letter lags real changes.
6. `measure_summaries` keyed by `version_code` (two H.R. 1 versions share a date);
   as-of selection by `version_date`, not `update_date`.
7. Bioguide returns 403 to scripts (D13). Congress.gov member `partyHistory`
   exists but only with year precision.

**Not tested yet:** full Congress.gov collection (the test used `DEMO_KEY`,
~30 requests/hour), speech segmentation beyond one granule, bios beyond one
senator, and years before 2024.
