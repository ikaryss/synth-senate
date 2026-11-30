# Data sources

One section per source: what we take from it, how to access it, and the quirks
we found. The votes-part sources (congress-legislators, senate.gov) are verified on
the full 2026-11-23 snapshot. Notes on the other sources come from a throwaway
prototype (2026-11-22); each owner re-checks them during implementation and records
the date of their snapshot here (these dates go into the "Accessed …" notes of the
bibliography).

Quick map:

| Need | Source | Owner | Status |
|---|---|---|---|
| Senator IDs, terms, party history, caucus | congress-legislators | votes | ✅ implemented |
| Senate roll-call votes | senate.gov vote XML | votes | ✅ implemented (only vote source, D3) |
| Bills, summaries, cosponsors, nominations, amendments | Congress.gov API | votes | deferred (not in core, D11) |
| Floor speeches | GovInfo Congressional Record issue ZIPs | speeches | ✅ collector/parser implemented |
| Biographies | Wikipedia (MediaWiki API), Congress.gov member API | bios | ✅ candidate |
| Biographies | Bioguide (bioguide.congress.gov) | bios | ⚠️ blocks scripts (403) |
| Biographies | Senate "Featured Biographies" | — | ❌ no current senators |
| — | ProPublica Congress API, GovTrack API, Sunlight API | — | ❌ shut down |

## API keys

Congress.gov and GovInfo use the same free **api.data.gov** key
(sign up at <https://api.congress.gov/sign-up/>). Each team member gets their own
key, because rate limits are per key.

- Put it in `.env` as `CONGRESS_API_KEY=...` (never commit `.env`).
- Send it as the HTTP header `X-Api-Key`, not as `?api_key=` in the URL, so it
  never ends up in logs or manifests.
- `DEMO_KEY` works for quick tests but allows only ~30 requests/hour.

---

## unitedstates/congress-legislators

- **What:** every member of Congress since 1789: IDs in all systems, names,
  birthday, gender, terms with state/class/party/caucus, mid-term party changes.
- **URLs:** `https://unitedstates.github.io/congress-legislators/legislators-current.json`
  and `legislators-historical.json` (also `.yaml`, `.csv`). Repo:
  <https://github.com/unitedstates/congress-legislators>.
- **Access:** static files, no key. ~1.5 MB + ~13 MB.
- **License:** public domain (CC0).
- **Builds:** `senators`, `affiliations`.
- **Snapshot: 2026-11-23.** 176 senators in scope, 485 affiliation periods.
- **Quirks found:**
  - `id` contains `bioguide`, `lis` (senate.gov XML), `icpsr` (Voteview),
    `govtrack`, `wikipedia`, `wikidata`, and more. This is our ID crosswalk.
  - Mid-term party changes are in `terms[].party_affiliations[]`, e.g. Manchin:
    Democrat `2019-01-03 → 2024-05-31`, Independent (caucus Democrat)
    `2024-05-31 → 2025-01-03`. The switch day is both an end and a start, hence
    our `[valid_from, valid_to)` rule.
  - `caucus` is recorded for independents (from the 113th Congress on).
  - A senator's term `end` is the scheduled end date (e.g. a 2025 term ends `2031-01-03`),
    **except for early departures**, where `end` is the last day served: Vance's term
    ends `2025-01-09` and Rubio's `2025-01-20`, and both voted on those days. Two
    conventions in one field, so the build converts early ends (see D5).
  - Party switches write the switch day two ways: Manchin's D period ends
    2024-05-31 and his I period starts 2024-05-31; Sinema's D period ends 2022-12-08
    and her I period starts 2022-12-09. The build makes each period end where the
    next starts.
  - Terms can overlap by a day (Ricketts' appointment ends 2024-11-05, his elected
    term starts 2024-11-05); the build cuts the earlier one.
  - The data lags events: on 2026-11-23 Husted and Moody were listed as current but
    their appointed terms still ended on 2026-11-03 (special-election day). See D14.

## senate.gov roll-call vote XML (the only vote source)

**Snapshot: 2026-11-23** (113th Congress through 2026-11-20: 5,056 roll calls,
505,567 senator-votes). Code: `src/synth_senate/votes/`.

- **What:** the official record of every Senate roll call: question, full
  question text, document, amendment, counts, result, and each senator's position.
- **URLs:**
  - List per session: `https://www.senate.gov/legislative/LIS/roll_call_lists/vote_menu_{congress}_{session}.xml`
  - One vote: `https://www.senate.gov/legislative/LIS/roll_call_votes/vote{congress}{session}/vote_{congress}_{session}_{nnnnn}.xml`
    (e.g. `vote1191/vote_119_1_00001.xml`)
- **Access:** no key. One request per second with a descriptive User-Agent
  (`configs/project.yaml`). senate.gov sits behind bot protection: after ~360
  requests at 0.5 s it answered **HTTP 403** for a short time; at 1 s, 7 requests out
  of ~4,700 got a 403 and all succeeded on retry. The downloader treats 403 as
  "pause and retry" and fails if it persists. A full collection takes ~80 minutes.
- **Missing files** are answered with a redirect (301/302) to an HTML "file not
  found" page, not a 404. The downloader never follows redirects, so that page is
  never saved as data.
- **License:** U.S. government work, public domain.
- **Builds:** `rollcalls`, `votes`.
- **Size:** 5,084 files, 159 MB raw. Votes per session: 113: 291/366, 114: 339/163,
  115: 325/274, 116: 428/292, 117: 528/421, 118: 352/339, 119: 659/279 (2nd session
  still running).
- **Quirks (verified on the full snapshot):**
  - Senators are identified by `lis_member_id` (e.g. `S428`), not bioguide. All
    176 senators in scope map through congress-legislators' `id.lis`.
  - `vote_date` looks like `January 8, 2024,  05:27 PM` (note the double space).
    Files also carry a `modify_date`: a vote file can be edited after the vote.
  - `question` has 26 distinct values and can be generic (`On the Motion`: 368
    votes); the real motion is only in `vote_question_text`.
  - `vote_document_text` describes what is voted on (bill title, nominee and
    office, or amendment purpose); `document_title` is sometimes missing, so we use
    the former (`rollcalls.document_text`, null for 21 votes).
  - Document types seen: `PN` 2,734 votes, `H.R.` 959, `S.` 622, `S.Con.Res.` 280,
    `S.J.Res.` 196, `H.J.Res.` 94, `S.Res.` 59, `H.Con.Res.` 54, `Treaty Doc.` 18,
    `H.Res.` 3 (counted on `measure_id`, so amendment votes count as their bill).
  - Nominations are often **partitioned**: `document_number` = `11-13` means part 13
    of PN11 (Rubio).
  - **Treaty documents** are numbered by the Congress that received them:
    `Treaty Doc. 114-12` was voted on in the 115th → `114-treatydoc-12`.
  - **Amendment votes** (1,062): the amendment is in `amendment_number`, the amended
    bill in `amendment_to_document_number`. Older files leave `document_type` empty;
    newer ones put `S.Amdt.` there with an empty number.
  - **En bloc votes** list many `<document>`s (`s119-1-00655`: ~100 nominations in
    one vote); 37 votes have no single measure (en bloc or no document).
  - `amendment_purpose` is often the placeholder `No Statement of Purpose on File.`
  - Positions: `Yea`, `Nay`, `Not Voting`, `Present`, `Guilty`/`Not Guilty`
    (impeachment trials), and `Present, Giving Live Pair` (4 times: a present senator
    pairs with an absent one). 98–100 senators per vote.
  - Per vote, `Yea`+`Guilty` and `Nay`+`Not Guilty` add up to the official counts in
    all 5,056 votes.
  - The party letter printed next to a senator can lag behind: Manchin was still
    printed as `D` on 8 votes (2024-06-03 to 06-05) after his 2024-05-31 switch.
    We use `affiliations` for party (D4).
  - Vice President tie-breaking votes appear under `<tie_breaker>`, not among the
    members (e.g. `s119-1-00015`, Hegseth).

## Congress.gov API (what was voted on): deferred, not in the core schema

Kept for later. If bill data is added, store only dated rows (summaries by
version, cosponsors by date); current titles, policy areas and `latestAction`
are undated current values and break the time rule (D9).

- **What:** bills (titles, policy area, subjects, sponsors, cosponsors, actions,
  CRS summaries), amendments, nominations, treaties, members, links to the
  Congressional Record, House votes. **No Senate vote endpoint.**
- **URL:** `https://api.congress.gov/v3/...`, e.g. `bill/119/s/5`,
  `bill/119/s/5/summaries`, `bill/119/s/5/cosponsors`, `nomination/119/11`,
  `amendment/119/samdt/1`, `member/M001183`.
  Docs: <https://github.com/LibraryOfCongress/api.congress.gov>.
- **Access:** api.data.gov key; 5,000 requests/hour; up to `limit=250` items per page.
- **License:** U.S. government work, public domain.
- **If used, collect only measures referenced by `rollcalls`** (a few thousand calls per
  Congress, well within the rate limit).
- **Quirks found:**
  - Bill `actions[].recordedVotes[]` link directly to senate.gov vote XML (S.5 →
    Senate votes 1, 2, 5, 7 of 2025). Votes on *amendments* to the bill are not listed there.
  - Summaries are versioned: S.5 has `Introduced in Senate` (2025-01-06) and
    `Public Law` (2025-01-29). H.R. 1 (2025) has five versions; the final one
    switches from "This bill…" to "This act…", which reveals that it passed.
    Two versions can share an `actionDate`, so the key uses `versionCode`.
  - `updateDate` on a summary is when CRS last edited it (S.5's Public Law
    summary: 2026-06-22). Never use it for as-of logic.
  - `latestAction` (e.g. "Became Public Law No: 119-1.") reveals outcomes. Don't store it.
  - Cosponsors carry `sponsorshipDate`, `isOriginalCosponsor`, and
    `sponsorshipWithdrawnDate` (only when withdrawn); the response's pagination
    also reports `countIncludingWithdrawnCosponsors`.
  - Members: `partyHistory` exists but has **year** precision only
    (Manchin: D 2010–2024, I from 2024). Use congress-legislators for exact dates.
    No narrative biography text.
  - Nominations: `nomination/119/11` returned `citation` = `PN11`, `partNumber` =
    `00`, `description` = "Scott Bessent, of South Carolina, to be Secretary of
    the Treasury.", but PN11 is partitioned (part 13 is Rubio). **Open:** how to
    fetch a specific part from the API. Until then, the nominee description
    printed on the senate.gov vote (`document_title`) is enough for prompts.
  - Amendments: `purpose`/`description` can be empty (e.g. `119-samdt-1`).

## GovInfo Congressional Record (floor speeches)

- **What:** Senate articles in the daily Congressional Record, split into named
  speaker turns. The Record is an edited publication; submitted statements may
  appear alongside floor dialogue. It is not a word-for-word audio transcript.
- **Discovery:** `https://www.govinfo.gov/sitemap/CREC_{year}_sitemap.xml`, plus
  `https://www.senate.gov/legislative/LIS/floor_activity/all-floor-activity-files.htm`
  (the Senate floor days). These list files are overwritten on each collection run.
  senate.gov answered HTTP 403 to every request from our network on 2026-11-27
  (also in a browser). When it refuses, collect checks GovInfo's issues against the
  official roll-call days instead and records `floor_days_source` in
  `collection.json` (D16).
- **Content:** `https://www.govinfo.gov/content/pkg/{package_id}.zip`.
  Keep only the unchanged MODS, Senate HTML (including date front matter), and
  opening PDFs needed when the HTML date is incomplete, in one `members.zip` per
  issue. House-only issues are identified by public
  `https://www.govinfo.gov/metadata/pkg/{package_id}/mods.xml`.
- **Access:** public static URLs, no API key; shared Downloader, configured
  descriptive User-Agent and delay, one request at a time. Validate MODS and the
  ZIP central directory/CRCs before caching a response, including HTTP 200 bodies.
- **License:** U.S. government work, public domain.
- **Builds:** only `processed/speeches/speeches.parquet`, exactly the six schema
  columns. All rows come from source members downloaded by `collect speeches`.
  Canonical senator and affiliation tables validate identities and service dates;
  official roll calls supply calendar-date anchors for numbered votes in the text.
- **Validated snapshot: 2026-11-28.** 154,040 turns, 176 senators, 86 null speakers;
  2013-01-03 through 2026-11-20, collected with `--end 2026-11-20` (the last vote day
  in `rollcalls`, since senate.gov refused the vote refresh). Parquet: 194.7 MB.
  Raw: 2,808 issues (2,442 with Senate articles, 365 House-only, and 2014-12-24
  with no sitting), 146,703 kept members (6.06 GB unzipped) in 0.69 GB of
  `members.zip`, 8,442 files. Checked against senate.gov's floor-day list: 20 floor
  days are printed in an earlier issue. All 28 audited vote dates have attributed
  turns; no duplicate long statements remain (502 repeated introductions to
  inserted documents and 23 repeated absence announcements are collapsed). A
  second collect downloaded only list files.
- **Provenance and storage (D16, D10 "Bundles"):** each issue folder
  `raw/speeches/govinfo/{package_id}/` holds `members.zip` (the kept members,
  unchanged), `manifest.jsonl` (one record per member: archive URL, member path,
  bytes, SHA-256, UTC retrieval time) and collect's `issue.json`. The issue ZIP is
  temporary and removed after extraction. Nothing else is ever deleted, and
  `data/raw/speeches/` is uploaded to Hugging Face like other raw files.
- **Re-runs and top-ups:** complete issues (zip matching its manifest) are skipped,
  so a top-up downloads only new issues and a parser change rebuilds offline. Build
  reads all saved sources and does not filter to the most recent collection's
  requested range. Collect needs `processed/votes/rollcalls.parquet` and stops
  without it: the official vote dates decide which days an overnight issue covers.
- **Dates (D17):** use the printed masthead/Senate heading rather than the generated
  rendition header or MODS legislative date. For an uncertain overnight book, use
  its latest supported calendar date directly in `speech_date`, based on explicit
  end-date evidence and the dates of numbered roll calls in the official table.
  This can delay earlier turns from that book, reducing available context safely.
  An article completed before a later, dated roll-call article can use that vote's
  date as an upper bound; an overlapping article stays conservatively dated. Only
  articles with floor procedure (a presiding-officer or clerk line) get that bound;
  handed-in statements keep the sitting's end date.
- **Speakers:** match only against the article's MODS `SPEAKING` members carrying
  Bioguide IDs. Labels such as an unqualified Scott remain null when ambiguous.
  Names alone never establish identity. Presiding-officer and clerk turns are
  excluded; `mentioned_measure_ids` is null until measure extraction is added.
  Some GovInfo renditions, including 2022-12-21, indent the entire body five
  additional spaces. Normalize that common margin before identifying turns,
  preserving the relative indentation that separates quoted material.
- **Repeated statements (D18):** MODS identifies the introduced-bill umbrella as
  `SSTATEMENTS` and individual bill copies as `SSTATEMENTSIND`. Keep the umbrella
  copy when the individual article is enclosed within its pages. Across issue
  aliases, parse each granule once, preferring the shortest package ID and then
  lexical order. A book may also be repackaged with a different book number:
  2025-03-11's generic package book 2 and issue-46 book 1 repeat all 14 articles.
  Match the complete article inventory, printed-page IDs, titles, categories,
  speakers, conservative dates and rendered text, ignoring only the generated
  Record header; keep the generic package's stable IDs. Any remaining identical
  text over 500 characters for one
  senator/date fails the build for investigation.
- **Inserted material (D18):** a turn ends where material the speaker asked to print
  starts, and that material is omitted until the next original speaker boundary:
  at the Record's editorial formula ("There being no objection, the material was
  ordered to be printed in the Record, as follows:"), at a "The material follows:"
  line, or, without either, at the document printed indented right after the
  request (Murray 2024-03-05's spending list, Cardin 2020-12-16's bill text) or at
  the end of the turn (Wyden 2019-12-05's letters). A request to print something "at
  the conclusion of my remarks" doesn't end the remarks (Leahy 2015-04-23), and an
  indented quotation inside the remarks stays (Hirono 2013-06-13). Turn indices
  are assigned before this omission so IDs of later turns remain stable. A
  sentence continued on the next printed page stays one paragraph.
  Distinct notices sometimes share the same consent introduction, for example
  Menendez's 2022-12-15 arms-sales notices on pages S7244 and S7245. After omitting
  their different inserted letters, retain one copy of an identical introduction
  over 500 characters for the same identified senator and date, keeping the
  first copy in build order (issue, article, turn). Every copy must have explicit
  insertion-boundary evidence; titles such as `MORNING BUSINESS` and
  singular/plural arms-sales headings can differ. Recognize attested
  printing-formula typos; the 2016-06-22 Office of Compliance regulations printed
  after Hatch's request are excluded while his request is kept. Unexplained long
  duplicates still fail the build.
- **Repeated procedural notices (D18):** whip absence announcements can be spoken
  identically at different roll calls. Keep one copy of an identical notice over
  500 characters for the same identified senator/date (the first copy in build
  order), only if every copy is pure absence-notice text in a cloture or executive
  calendar/session article with a structural numbered roll-call result.
  The full source review found 12 such groups containing 33 turns; the 21
  repetitions are intentionally collapsed. Preserve other debate in those
  articles, and fail on ordinary repeated speeches without this evidence.
- **Known discovery quirk:** some Senate floor archive dates refer to an earlier
  issue's overnight proceedings. Check the parsed calendar coverage before trying
  a fallback package URL. A dead link is not proof of a missing sitting or of
  completeness; a non-sitting classification requires saved official evidence.
  For 2014-12-24, the preceding Senate issue records adjournment sine die, and
  the dated Senate floor XML contains only a later reconvening notice. Save both
  sources as evidence. Older floor XML may use a written weekday/date without an
  ISO field; validate that date and require any ISO field to agree.
  Zero-turn warnings require review. The 2013-04-26, 2013-04-30 and 2013-05-03
  issues were checked: their dialogue uses only presiding-officer roles, which
  this table intentionally excludes, and MODS lists no speaking-member IDs.
  The 2013-06-05 issue contains amendments submitted during adjournment, with no
  floor dialogue or roll calls. Its `SAMENDMENTTEXTIND` entries tag amendment
  authors as speaking members; those document categories may legitimately yield
  zero turns. An unexplained zero-turn issue with other speaking-member entries
  still fails the build.

## Wikipedia, MediaWiki API (biographies)

- **What:** full biography text, with complete revision history, so we can get
  the article exactly as it was on any date.
- **Requests** (`https://en.wikipedia.org/w/api.php?action=query&prop=revisions&format=json&formatversion=2&…`),
  code in `src/synth_senate/bios/collect.py`:
  - edit history: `titles={title}&redirects=1&rvprop=ids|timestamp&rvlimit=max&rvdir=older&rvend={first date}T23:59:59Z`
    (500 edits per page, paged with `rvcontinue`);
  - the version live on a date: `…&rvlimit=1&rvdir=older&rvstart={date}T23:59:59Z`;
  - text of chosen versions: `revids={id}|{id}|…&rvprop=ids|timestamp|content&rvslots=main`
    (10 per request; a response can be cut short, so missing ones are fetched alone).
  The title comes from `senators.wikipedia_title`.
- **Access:** no key; the project User-Agent and 1 request per second
  (`configs/project.yaml`).
- **License:** CC BY-SA 4.0 (attribute; share derived text under the same license).
- **Builds:** `bios`.
- **Snapshot: 2026-11-24** (quarterly, D15): the version live on the first day of
  each quarter from 2013-01-01 to 2026-10-01, plus 2023-12-31, plus the current one.
  176 senators, 9,230 distinct versions (8 revisions that were only a redirect are
  skipped). Raw: 993 text files (678 MB) and 750 edit-history files (19 MB).
- **Quirks found:**
  - **Leakage:** Manchin's article as of 2023-12-31 does not mention his 2024
    switch to independent; the current one does. Current text can't be used for
    past windows (the time rule handles this through `version_date`).
  - **No article yet:** on 2023-12-31, three senators (Armstrong, Graham, Helmy) had
    no article at all, and for two (Moreno, Sheehy) the title was only a redirect to
    an election page. Such dates get no row.
  - **Edit counts:** busy articles have thousands of edits since 2013, mostly small
    fixes and reverts, so we take versions on fixed dates, not one per edit.
  - **Cleaning** (`bios/parse.py`): keeping only top-level sections lost up to 90%
    of some articles, because most text sits in sub-sections (`=== House tenure ===`);
    sub-sections are kept. One unclosed tag made the parser drop the rest of an
    article (Gallego 2023: 4,069 raw words -> 193), so comments and `<ref>`s are
    removed with regexes before parsing. Removed pronunciation templates can leave
    `((); born`, so empty brackets are cleaned in a loop. Cleaned texts average
    ~3,600 words (median ~2,900, max ~15,300), about half of the raw wikitext.
  - **Cleaning fixes from review (2026-11-25)**, measured on all 9,230 versions: 486
    versions of 34 senators changed and 6,148 words were recovered; 63 versions lost at
    most 18 words each, all image debris (`80px`, `frameless`, captions); texts with
    leftover tag or markup debris dropped from 340 to 0.
    - A `<ref …>` tag never spans a line break or another tag, and a `<ref>…</ref>`
      match never runs across another `<ref`: a broken `<ref name="no pay raise"/`
      (its `>` missing) used to delete the next paragraph (Burr 2016). Malformed tags
      seen in real articles still count as tags (`<ref name>`,
      `<ref name=Providence Journal>`, a curly closing quote), a bare `<ref` before
      another tag is removed (Reid), and markup inside `<nowiki>` is treated as text
      (Kim: a citation quoting `<ref>`).
    - Images are removed at any depth: `'''<ref>…</ref>'''` becomes six apostrophes
      once the ref is removed, which leaves bold markup open and nests the rest of the
      article; an image link inside a paragraph was then missed, and the line rule for
      leftover images deleted the whole paragraph (Moran, Kerry). That rule now only
      removes lines that are pure image captions.
    - Leftover bold/italic marks are removed (`Register'''s` -> `Register's`).
  - Infobox fields (education, spouse, …) are not stored (D15). Religion is no
    longer in politicians' infoboxes; occupation is rarely filled.

## Bioguide (bioguide.congress.gov)

- **What:** the official short biography of every member.
- **Status:** per-member JSON (`/search/bio/{bioguide_id}.json`) returns
  **HTTP 403** to scripted requests (tested 2026-11-22). Don't try to get around
  this. Not used (D15).
- A third-party GitHub copy of Bioguide texts exists, but it is a single undated
  snapshot (about late 2024: no 119th-Congress members, Manchin's switch already
  included), so it can't give versions as of earlier dates. Not used.

## Not usable

- **Senate "Featured Biographies"**
  (<https://www.senate.gov/senators/featured-biographies.htm>): ~145 historical
  senators, no current ones. Remove from the proposal's data plan (or cite only
  as background).
- **ProPublica Congress API**: shut down; no keys issued.
- **GovTrack bulk data/API**: ended in 2017.
- **Sunlight Congress API**: shut down in 2017.

These still appear in tutorials and AI-generated code. Don't use them.
