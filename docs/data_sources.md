# Data sources

One section per source: what we take from it, how to access it, and the quirks
we found. **Last verified: 2026-11-22** (prototype downloads, see `decisions.md`).
When you start using a source, add the date of your snapshot here; these dates
go into the "Accessed …" notes of the bibliography.

Quick map:

| Need | Source | Owner | Status |
|---|---|---|---|
| Senator IDs, terms, party history, caucus | congress-legislators | votes | ✅ used |
| Senate roll-call votes | senate.gov vote XML | votes | ✅ primary |
| Senate roll-call votes (check), ideology | Voteview | votes | ✅ cross-check |
| Bills, summaries, cosponsors, nominations, amendments | Congress.gov API | votes | ✅ used |
| Floor speeches | GovInfo Congressional Record API | speeches | ✅ candidate |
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

## senate.gov roll-call vote XML (primary source for votes)

- **What:** the official record of every Senate roll call: question, full
  question text, document, amendment, counts, result, and each senator's position.
- **URLs:**
  - List per session: `https://www.senate.gov/legislative/LIS/roll_call_lists/vote_menu_{congress}_{session}.xml`
  - One vote: `https://www.senate.gov/legislative/LIS/roll_call_votes/vote{congress}{session}/vote_{congress}_{session}_{nnnnn}.xml`
    (e.g. `vote1191/vote_119_1_00001.xml`)
- **Access:** no key. Be polite: one request at a time with a short delay, a
  descriptive User-Agent, cache everything. At ~0.4 s delay we got ~25 files/min,
  so a full session (300–700 votes) takes 15–30 min.
- **License:** U.S. government work, public domain.
- **Builds:** `rollcalls`, `votes`.
- **Size:** 2023: 352 votes, 2024: 339, 2025: 659.
- **Quirks found:**
  - Senators are identified by `lis_member_id` (e.g. `S428`), not bioguide.
  - `vote_date` looks like `January 8, 2024,  05:27 PM` (note the double space).
  - `question` can be generic (`On the Motion`: 69 of 998 votes in 2024–2025).
    The real motion (commit, waive, concur, recess…) is only in
    `vote_question_text`, which can contain double spaces (`Motion to  Waive`), so
    normalize whitespace before matching.
  - 20 distinct `question` values in 2024–2025; most common: `On the Cloture
    Motion` (290), `On the Nomination` (279), `On the Amendment` (98).
  - Nominations are often **partitioned**: `document_number` = `11-13` means part
    13 of nomination PN11 (Rubio; PN11 was the batch of cabinet nominations).
    333 of 585 nomination votes in 2024–2025 were on a part.
  - Document types seen in 2024–2025: `PN` 585, `S.Amdt.` 127, `H.R.` 113,
    `S.J.Res.` 65, `S.` 45, `H.J.Res.` 31, `S.Res.` 14, `S.Con.Res.` 4,
    `H.Con.Res.` 2; 12 votes have no document (adjourn, some points of order).
  - Positions seen: `Yea`, `Nay`, `Not Voting`, `Present` (8 times in two years).
    98–100 senators per vote (vacancies after resignations).
  - For amendment votes, `document_type` is `S.Amdt.` with an **empty**
    document number; the bill being amended is in `amendment_to_document_number`
    (e.g. `H.R. 2872`), the amendment in `amendment_number` (`S.Amdt. 1384`).
  - `amendment_purpose` is often the placeholder `No Statement of Purpose on File.`
  - The party letter printed next to a senator can lag behind reality: Manchin
    was still printed as `D` on votes up to 2024-06-03, after his 2024-05-31
    switch. Use `affiliations` for party.
  - Vice President tie-breaking votes appear under `<tie_breaker>`, not among
    the members (7 in 2025, e.g. `s119-1-00015`, a nomination, and
    `s119-1-00372`, passage of H.R. 1).

## Voteview (cross-check and ideology)

- **What:** every roll call of every Congress, cleaned, plus DW-NOMINATE /
  Nokken–Poole ideology scores. Updated as votes happen.
- **URLs:** `https://voteview.com/static/data/out/{votes|rollcalls|members}/S{congress}_{votes|rollcalls|members}.csv`
  (e.g. `S119_votes.csv`); JSON versions add issue codes and CRS policy area.
  Docs: <https://voteview.com/data>.
- **Access:** static files, no key. A Senate Congress is ~2–3 MB.
- **Citation:** Lewis, Poole, Rosenthal, Boche, Rudkin & Sonnet, *Voteview:
  Congressional Roll-Call Votes Database*, <https://voteview.com/>.
- **Used for:** checking `votes`; later, pre-cutoff ideology features.
- **Quirks found:**
  - `rollnumber` counts across the whole Congress, so it equals the official
    roll number in first sessions but **never** in second sessions (checked for
    the 118th and 119th). Join on `congress` + `session` + `clerk_rollnumber`.
  - Agreement with senate.gov in 2024–2025: 99.997% of 99,791 senator-votes. The
    3 disagreements (`s119-1-00026`, `-00089`, `-00114`) are Voteview errors: its
    own yea/nay totals there differ from the official counts by one, while
    senate.gov's per-senator positions add up to the official counts.
  - `members.csv` includes `bioguide_id` directly; a person can have several `icpsr` IDs.
  - `cast_code`: 1–3 Yea (incl. paired/announced), 4–6 Nay, 7–8 Present,
    9 Not Voting, 0 not a member.
  - Question wording differs from senate.gov (`On the Cloture Motion` vs
    `On Cloture on the Motion to Proceed`), so use senate.gov text in prompts.
  - **Leakage:** ideology scores are re-estimated as new votes arrive, and the
    `prob` column is computed from the actual vote. Never use either for
    test-period predictions (see the project plan).

## Congress.gov API (what was voted on)

- **What:** bills (titles, policy area, subjects, sponsors, cosponsors, actions,
  CRS summaries), amendments, nominations, treaties, members, links to the
  Congressional Record, House votes. **No Senate vote endpoint.**
- **URL:** `https://api.congress.gov/v3/...`, e.g. `bill/119/s/5`,
  `bill/119/s/5/summaries`, `bill/119/s/5/cosponsors`, `nomination/119/11`,
  `amendment/119/samdt/1`, `member/M001183`.
  Docs: <https://github.com/LibraryOfCongress/api.congress.gov>.
- **Access:** api.data.gov key; 5,000 requests/hour; up to `limit=250` items per page.
- **License:** U.S. government work, public domain.
- **Builds:** `measures`, `measure_summaries`, `cosponsorships`.
- **Collect only measures referenced by `rollcalls`** (a few thousand calls per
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
