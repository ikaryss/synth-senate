# Real source files for `tests/test_bios.py`

All from English Wikipedia (text licensed CC BY-SA 4.0), as MediaWiki API answers in
the format the collector requests (`formatversion=2`), or wikitext excerpts.

| File | What it shows | Source |
|---|---|---|
| `history_A000383_001.json` | an edit-history page (Armstrong) | raw bios snapshot, retrieved 2026-11-24 |
| `asof_A000360_2013-01-01.json` | the version live on 2013-01-01 (Alexander) | raw bios snapshot, retrieved 2026-11-24 |
| `revision_M001242_1024210724_redirect.json` | a revision that is only a redirect (Moreno's title, 2021) | `revids=1024210724`, retrieved 2026-11-25 |
| `revision_S001232_1232002077.json` | a short real article (Sheehy as a candidate, 2024) | `revids=1232002077`, retrieved 2026-11-25 |
| `burr_741217219_excerpt.wikitext` | `<ref name="no pay raise"/` with its `>` missing, followed by a paragraph | excerpt of `oldid=741217219` |
| `moran_1129861746_excerpt.wikitext` | `'''<ref>…</ref>'''` turns into unclosed bold markup once the ref is removed; later an image link sits inside a paragraph | excerpt of `oldid=1129861746`, up to the line where the markup closes |

The two excerpts are contiguous pieces of the real wikitext, cut at line boundaries:
the old cleaning lost a paragraph in each (see decisions.md D15).
