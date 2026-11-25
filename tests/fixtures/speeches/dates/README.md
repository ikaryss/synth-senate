Calendar-date regression fixtures from GovInfo daily Congressional Record ZIPs
and unchanged static HTML renditions, retrieved November 23–24, 2026.

- `CREC-2013-03-19`: the source MODS lists end-of-book nominations before the
  opening article. The excerpt preserves that order.
- `CREC-2013-04-08`: the opening HTML truncates the year to `201`; the unchanged
  Senate opening PDF page prints `2013` in both masthead and Senate heading.
- `CREC-2013-09-24`: the part II masthead runs the four-digit year directly
  into `No.` without a separating space; the corresponding PDF uses an em dash
  before `Part II`.
- `CREC-2013-12-11`: the part II masthead has the same missing space and explicitly
  prints December 12 despite the package and generated header's December 11 date.
- `CREC-2017-02-06`: three books print February 6, 7 and 8, while generated HTML
  headers and MODS granule dates repeat the February 6 legislative package date.
- `CREC-2022-12-20`: all three books print December 20; book numbers cannot be
  interpreted as date offsets.

HTML and PDF files are complete, unchanged source files. `*.mods-excerpt.xml`
files retain the original originInfo and selected constituent elements, in
source order, serialized as a small XML fixture. They are excerpts, not complete
package metadata files.

Package source pattern:
`https://www.govinfo.gov/content/pkg/{package_id}.zip`

HTML source pattern:
`https://www.govinfo.gov/content/pkg/{package_id}/html/{granule_id}.htm`

PDF source pattern:
`https://www.govinfo.gov/content/pkg/{package_id}/pdf/{granule_id}.pdf`

These U.S. federal government proceedings are public domain. The calendar date
is the printed date for a sitting/book; these fixtures do not establish exact
dates for every turn in sittings continuing past midnight.
