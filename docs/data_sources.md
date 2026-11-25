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
| Floor speeches | GovInfo Congressional Record public ZIP/MODS | speeches | ✅ implemented |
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

## GovInfo API, Congressional Record (floor speeches)

- **What:** the daily Congressional Record, split into "granules" (articles),
  each with HTML text and metadata including speakers.
- **URLs:** `https://api.govinfo.gov/packages/CREC-{YYYY-MM-DD}/granules?offsetMark=*&pageSize=200`,
  then per granule `.../granules/{granuleId}/summary` (metadata) and `.../htm` (text).
- **Access:** same api.data.gov key.
- **License:** U.S. government work, public domain.
- **Builds:** `speeches`.
- **Quirks found (2025-01-08 issue):**
  - 37 granules, 29 with `granuleClass = SENATE`. Many are procedural (one
    titled "House of Representatives" is a Senate-section notice), and they have
    an empty `members` list.
  - A substantive granule (`LAKEN RILEY ACT--Motion To Proceed`) lists its
    speakers in `members[]` with `bioGuideId`, `memberName`, `role: SPEAKING`.
  - **Speakers are per granule, not per paragraph.** The text has turn markers
    like `Mr. SCHUMER.` / `Mrs. BLACKBURN.`; split on those and match each last
    name to the granule's `members[]` to get the bioguide ID.
  - Per GovInfo, `bioGuideId` is only present when they could match the name,
    so it can be missing (especially for newly seated members).
- **Alternatives to check before writing a parser:**
  - unitedstates/congressional-record parser (<https://github.com/unitedstates/congressional-record>)
    splits the Record into speaker turns with bioguide IDs "wherever possible".
  - *You Have the Floor* corpus (ICWSM 2025, <https://ojs.aaai.org/index.php/ICWSM/article/view/35941>).
  - Iowa Congressional Speech Project (<https://congressionalspeech.lib.uiowa.edu/>).
  - Stanford Gentzkow–Shapiro–Taddy corpus (<https://data.stanford.edu/congress_text>)
    ends at the 114th Congress (2017): too old for our test period.
  - Coverage of 2013–2026 Senate speeches has **not** been verified for any of these.

### Speeches implementation: public static files (2026-11-24)

- Discovery: `https://www.govinfo.gov/sitemap/CREC_{year}_sitemap.xml`, cross-checked
  against the Senate [floor archive](https://www.senate.gov/legislative/LIS/floor_activity/all-floor-activity-files.htm).
  The Senate archive starts in 2014; GovInfo sitemaps supply 2013. Sitemaps include
  House-only dates, so absence of Senate content is verified against MODS.
- Original issue bundle: `https://www.govinfo.gov/content/pkg/{package_id}.zip`.
  Cached unchanged during collection, including metadata, HTML and PDFs. The parser reads the
  package MODS and Senate HTML members directly, without extraction or repacking.
- Package metadata: `https://www.govinfo.gov/metadata/pkg/{package_id}/mods.xml`.
  Used for special-package probes and verifying no-Senate issues without a ZIP.
  Opening/frontmatter HTML and, when needed, PDFs are fetched separately to verify
  dates for reused legacy packages.
- Access: public static URLs, **no API key**. This differs from the API endpoints
  above. Shared `Downloader`, configured User-Agent and one request at a time with
  the configured delay. No scripts bypass site blocks. Official references:
  [Record formats and identifiers](https://www.govinfo.gov/help/crec),
  [URL structure](https://www.govinfo.gov/help/url-structure),
  [developer hub](https://www.govinfo.gov/developers).
- License: U.S. government work, public domain. Snapshot dates, source URLs and
  hashes are recorded per file in raw manifests; earlier parsed snapshot sources
  retain their original timestamps in the compressed source audit. Under the
  user's speeches-only exception to D10, `build speeches --csv --delete-raw`
  validates both exports and source hashes, then removes `raw/speeches/` while
  retaining compact provenance under `processed/speeches/source_audit/`.
- Preserve exact package IDs: a date can have multiple `-vNNN` or `-iNNN` issues.
  Some January 3 volume packages are absent from sitemaps, requiring both adjacent
  volume probes. MODS identifies articles and speakers, but its article dates and
  generated HTML headers can follow a legislative day rather than the printed
  Senate calendar/session date. Each book's printed masthead or Senate heading
  supplies `speech_date`, overriding those legislative dates. If the HTML date is
  damaged, `pypdf` with `fonttools` reads the opening PDF's first page. Missing or
  conflicting printed dates fail validation. This session-date convention cannot
  establish an individual turn's exact calendar day or time during an overnight
  sitting. Senate granules may use legacy `-txt-` and `PgSnull` identifiers.
- HTTP 200 can contain a GovInfo error page. Invalid MODS, ZIPs, missing HTML members
  and non-Record HTML are errors, never silently parsed as speeches. Failed source
  responses are marked unusable in the collection report and cached until an
  explicitly permitted cleanup of a validated build.
- Reused local snapshot: 2016-11-16 through 2026-11-16, 100,295 attributed turns and
  70 unresolved turns. It reported unavailable standalone packages on 2017-02-08,
  2020-10-26 and 2021-03-06. Original HTML was deleted before this repo integration;
  the imported CSV and its five audit companions are cached unchanged and labeled
  as parsed legacy data. Later books in earlier legislative-date packages can cover
  those archive dates; the printed headings are verified before accepting coverage.
  Uncovered packages are collected. Cleanup removes imported speech payloads while
  preserving the original retrieval audit and compact reports.
- Scope is the daily Record's attributed turns, including additional/submitted
  statements and procedural remarks. It is not certified verbatim speech. Metadata
  supplies dated speaker candidates; textual named turns are resolved only within
  that article, then their explicit Bioguide IDs are checked against canonical
  senators. Unknowns become null. Pure parser segmentation is reused from the
  previous parser; omitted anonymous passages and heuristic boundaries remain
  limitations. No measure-name extraction or name-based canonical joins are made.
- Actual coverage, last available issue, null-speaker count and source failures are
  in the local `collection.json` and `build_report.json`, not inferred from the
  requested end date. The 2026-11-24 local export contains 157,605 turns through
  2026-11-20, with 176 senator IDs and 88 null speakers. All 2,815 discovered
  packages were checked: 640 usable ZIPs, 333 verified no-Senate packages, 1,839
  legacy packages and three HTTP 302 source errors (2014-12-24, 2020-10-26,
  2021-03-06). The explicit partial build keeps `collection_complete: false`.
  `date_audit.json` flags 417 turns in two known overnight ambiguity scopes;
  `source_date_review.json` and `source_review_fetches.json` preserve supporting
  review evidence. Raw speeches payloads were deleted after validation. Consult
  `cleanup_report.json` for the preserved collection report's audit directory.

## Wikipedia, MediaWiki API (biographies)

- **What:** full biography text, with complete revision history, so we can get
  the article exactly as it was on any date.
- **URL:** `https://en.wikipedia.org/w/api.php?action=query&prop=revisions&rvprop=ids|timestamp|content&rvslots=main&format=json&formatversion=2&titles={title}&rvlimit=1&rvstart={ISO timestamp}&rvdir=older`
  returns the last revision at or before the timestamp. Drop `rvstart`/`rvdir`
  for the current version. The article title comes from `senators.wikipedia_title`.
- **Access:** no key; descriptive User-Agent, modest request rate.
- **License:** CC BY-SA 4.0 (attribute; share derived text under the same license).
- **Builds:** `bios`.
- **Quirk found (leakage):** Manchin's article as of 2023-12-31 (revision
  1192658793) does not mention his 2024 switch to independent or anything from
  2025. The current article (revision 1386632406, 2026-11-19) does. Current text
  must never be used for test-period prompts.

## Bioguide (bioguide.congress.gov)

- **What:** the official short biography of every member.
- **Status:** per-member JSON (`/search/bio/{bioguide_id}.json`) returns
  **HTTP 403** to scripted requests (tested 2026-11-22). Don't try to get around
  this. Look for the site's official bulk download (reportedly on the
  "Browse Bios" search page) or ask the Library of Congress. Until then, use
  Wikipedia + congress-legislators + Congress.gov member data.

## Not usable

- **Senate "Featured Biographies"**
  (<https://www.senate.gov/senators/featured-biographies.htm>): ~145 historical
  senators, no current ones. Remove from the proposal's data plan (or cite only
  as background).
- **ProPublica Congress API**: shut down; no keys issued.
- **GovTrack bulk data/API**: ended in 2017.
- **Sunlight Congress API**: shut down in 2017.

These still appear in tutorials and AI-generated code. Don't use them.
