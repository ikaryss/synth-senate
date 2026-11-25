"""Tests for the bios part.

Collecting runs against a small fake Wikipedia (FakeWiki below) that answers the
three kinds of MediaWiki API requests the collector sends, in the real response
format (formatversion=2). Its articles reproduce the cases found on real senators:
an article edited over time (Jane Example), a title that was only a redirect before
the person got their own article (John Newcomer, like Moreno), an article never
edited in the period (Pat Unchanged), and a missing article.
"""

import json
import shutil
from datetime import date
from urllib.parse import parse_qs

import httpx
import pandas as pd
import pytest
from conftest import FIXTURES

from synth_senate import cli
from synth_senate.bios import build, collect
from synth_senate.bios.parse import (
    _pre_clean,
    check_response,
    is_redirect,
    page_id,
    parse_revisions,
    revision_list,
    wikitext_to_plain,
)
from synth_senate.common.checks import CheckFailed
from synth_senate.common.http import Downloader, DownloadError, InvalidResponse, RetryLater
from synth_senate.common.tables import read_table, write_table
from synth_senate.senators.build import SENATORS_SCHEMA

ARTICLE = """{{Short description|American politician}}
{{Infobox officeholder
| name = Jane Example
| alma_mater = [[University of Michigan]]
}}
'''Jane Example''' ({{IPAc-en|ˈ|dʒ|eɪ|n}}; born March 1, 1960) is an American politician \
serving as a [[United States Senate|United States senator]] from [[Michigan]].\
<ref>{{cite news |title=Example elected |work=Detroit Free Press}}</ref>

== Early life ==
Example was born in [[Ann Arbor, Michigan|Ann Arbor]].<ref name="bio" />
[[File:Example.jpg|thumb|Example in 2010]]

== Political career ==
=== House of Representatives ===
Example served three terms in the House.<!-- needs a source -->

=== Senate ===
In 2012, Example was elected to the Senate.<ref name="bio">{{cite web |url=https://x.org}}</ref>

== References ==
{{reflist}}

== External links ==
* [https://example.senate.gov Official website]

[[Category:Living people]]
"""

# title -> [(revision_id, timestamp, text)], oldest first; None = no such article
WIKI = {
    "Jane Example": [
        (1001, "2012-05-01T00:00:00Z", ARTICLE),
        (1002, "2013-02-10T10:00:00Z", ARTICLE + "\nTypo fix."),
        (1003, "2013-02-20T10:00:00Z", ARTICLE + "\nShe chairs a committee."),
        (1004, "2014-08-01T00:00:00Z", ARTICLE + "\nShe was reelected in 2014."),
    ],
    "John Newcomer": [
        (2001, "2013-03-01T00:00:00Z", "#REDIRECT [[2014 Senate election]]"),
        (2002, "2014-01-15T00:00:00Z", "'''John Newcomer''' (born 1975) is a senator."),
    ],
    "Pat Unchanged": [(4001, "2011-01-01T00:00:00Z", "'''Pat Unchanged''' was a senator.")],
    "Nobody Here": None,
    # A different article, for the title-correction test.
    "Jane Example (senator)": [(5001, "2012-01-01T00:00:00Z", "'''Jane Example''' is a senator.")],
}
PAGE_IDS = {title: 100 + i for i, title in enumerate(WIKI)}
SENATORS = {
    "T000001": "Jane Example",
    "T000002": "John Newcomer",
    "T000004": "Pat Unchanged",
    "T000005": "Nobody Here",
}


class FakeWiki:
    """Answers history, as-of and text requests like the MediaWiki API."""

    page_size = 2  # small, to exercise paging

    def __init__(self):
        self.requests = []

    def __call__(self, request):
        q = {k: v[0] for k, v in parse_qs(request.url.query.decode()).items()}
        self.requests.append(q)
        if "revids" in q:
            return self._json(self._texts(q["revids"].split("|")))
        title = q["titles"]
        revs = WIKI[title]
        if revs is None:
            return self._json({"query": {"pages": [{"title": title, "missing": True}]}})
        newest_first = list(reversed(revs))
        if "rvstart" in q:  # as-of request
            found = [r for r in newest_first if r[1] <= q["rvstart"]][:1]
            return self._json(self._page(title, found))
        newer = [r for r in newest_first if r[1] >= q["rvend"]]
        start = int(q.get("rvcontinue", 0))
        page = newer[start : start + self.page_size]
        data = self._page(title, page)
        if start + self.page_size < len(newer):
            data["continue"] = {"rvcontinue": str(start + self.page_size), "continue": "||"}
        return self._json(data)

    @staticmethod
    def _page(title, revs, text=False):
        page = {"pageid": PAGE_IDS[title], "title": title}
        if revs:
            page["revisions"] = []
            for r, t, c in revs:
                rev = {"revid": r, "timestamp": t}
                if text:
                    rev["slots"] = {"main": {"content": c}}
                page["revisions"].append(rev)
        return {"query": {"pages": [page]}}

    def _texts(self, ids):
        found = [(t, r) for t, revs in WIKI.items() if revs for r in revs if str(r[0]) in ids]
        pages = [self._page(t, [r], text=True)["query"]["pages"][0] for t, r in found]
        return {"query": {"pages": pages}}

    @staticmethod
    def _json(data):
        return httpx.Response(200, content=json.dumps(data).encode())


@pytest.fixture
def with_senators(settings):
    rows = [
        {
            "bioguide_id": bid,
            "lis_id": f"S{i:03d}",
            "wikipedia_title": title,
            "first_name": title.split()[0],
            "last_name": title.split()[1],
            "full_name": title,
            "birthday": None,
            "gender": None,
        }
        for i, (bid, title) in enumerate(SENATORS.items())
    ]
    write_table(
        pd.DataFrame(rows), SENATORS_SCHEMA, settings.processed_dir("senators") / "senators.parquet"
    )
    return settings


def run_collect(settings, wiki, config, today="2015-01-15"):
    with Downloader("t", 0, transport=httpx.MockTransport(wiki), sleep=lambda s: None) as d:
        collect.collect(settings, downloader=d, config_path=config, today=today)


@pytest.fixture
def config(tmp_path):
    path = tmp_path / "project.yaml"
    path.write_text('bios:\n  version_every: quarter\n  version_dates: ["2013-12-31"]\n')
    return path


# --- dates and picking ---------------------------------------------------------------


def test_target_dates():
    assert collect.target_dates("2013-01-03", "year", "2015-06-01") == [
        "2013-01-01",
        "2014-01-01",
        "2015-01-01",
    ]
    assert collect.target_dates("2013-01-03", "quarter", "2013-12-31") == [
        "2013-01-01",
        "2013-04-01",
        "2013-07-01",
        "2013-10-01",
    ]
    assert collect.target_dates("2013-11-20", "month", "2014-01-01") == [
        "2013-11-01",
        "2013-12-01",
        "2014-01-01",
    ]


def test_choose_picks_the_version_live_at_the_end_of_each_day():
    revs = [{"revision_id": str(r), "timestamp": t} for r, t, _ in WIKI["Jane Example"]]
    picked = collect.choose(revs, ["2012-01-01", "2013-01-01", "2013-02-20", "2014-07-01"])
    assert picked == {
        "2013-01-01": "1001",
        "2013-02-20": "1003",  # saved during that day: counts
        "2014-07-01": "1003",
        "current": "1004",
    }  # 2012-01-01: before the article existed


# --- parsing and cleaning ------------------------------------------------------------


def test_revision_list_and_texts():
    page = {
        "query": {"pages": [{"title": "A", "revisions": [{"revid": 5, "timestamp": "t"}]}]},
        "continue": {"rvcontinue": "x"},
    }
    assert revision_list(json.dumps(page).encode()) == (
        [{"revision_id": "5", "timestamp": "t"}],
        {"rvcontinue": "x"},
    )
    missing = {"query": {"pages": [{"title": "B", "missing": True}]}}
    assert revision_list(json.dumps(missing).encode()) == ([], None)
    hidden = {
        "query": {
            "pages": [
                {
                    "title": "A",
                    "revisions": [
                        {"revid": 1, "timestamp": "t", "slots": {"main": {"content": "x"}}},
                        {"revid": 2, "timestamp": "t", "slots": {"main": {"texthidden": True}}},
                    ],
                }
            ]
        }
    }
    assert [r["revision_id"] for r in parse_revisions(json.dumps(hidden).encode())] == ["1"]
    assert is_redirect("#REDIRECT [[X]]") and not is_redirect("'''X''' is")


def test_cleaning():
    text = wikitext_to_plain(ARTICLE)
    assert text.startswith("Jane Example (born March 1, 1960) is an American politician")
    assert "Example served three terms in the House." in text  # sub-sections kept
    assert "In 2012, Example was elected to the Senate." in text
    for gone in [
        "Official website",
        "Detroit Free Press",
        "cite",
        "Infobox",
        "{{",
        "[[",
        "<ref",
        "thumb",
        "needs a source",
        "Living people",
        "(;",
        "( ;",
    ]:
        assert gone not in text, gone


def test_cleaning_nested_empty_brackets():
    wikitext = "'''A B''' ({{IPA|x}} ({{respell|y}}); born 1960) is a senator."
    assert wikitext_to_plain(wikitext).startswith("A B (born 1960)")


# --- collect and build ---------------------------------------------------------------


def test_collect_downloads_each_distinct_version_once(with_senators, config):
    wiki = FakeWiki()
    run_collect(with_senators, wiki, config)
    texts = [q["revids"] for q in wiki.requests if "revids" in q]
    downloaded = {r for ids in texts for r in ids.split("|")}
    # Jane: 1001 (2013-01-01), 1003 (Apr 2013 to Jul 2014), 1004 (Oct 2014 on);
    # 1002 was replaced the same month and is never live on a target date.
    assert downloaded == {"1001", "1003", "1004", "2001", "2002", "4001"}

    wiki.requests.clear()
    run_collect(with_senators, wiki, config)  # second run: history again, no texts
    assert not [q for q in wiki.requests if "revids" in q]
    assert any(q.get("rvlimit") == "max" for q in wiki.requests)


def test_build(with_senators, config):
    run_collect(with_senators, FakeWiki(), config)
    build.build(with_senators)
    bios = read_table(with_senators.processed_dir("bios") / "bios.parquet")
    assert list(bios.columns) == build.BIOS_SCHEMA.names
    assert {(r.bioguide_id, r.version_date) for r in bios.itertuples()} == {
        ("T000001", "2012-05-01"),
        ("T000001", "2013-02-20"),
        ("T000001", "2014-08-01"),
        ("T000002", "2014-01-15"),  # 2001 was only a redirect: no row
        ("T000004", "2011-01-01"),  # never edited: one row
    }  # T000005: no article
    assert set(bios.source) == {"wikipedia"}
    assert bios.url.str.startswith("https://en.wikipedia.org/w/index.php?oldid=").all()


def test_build_fails_on_future_version(with_senators):
    raw = pd.DataFrame(
        [
            {
                "bioguide_id": "T000001",
                "source": "wikipedia",
                "version_date": "2027-01-05",
                "text": "x",
                "url": "https://en.wikipedia.org/w/index.php?oldid=1",
                "revision_id": 1,
                "retrieved_at": "2026-11-23T12:00:00Z",
            }
        ]
    )
    with pytest.raises(CheckFailed):
        build.to_table(raw, collect.load_senators(with_senators))


def test_build_without_raw_files(with_senators):
    with pytest.raises(FileNotFoundError):
        build.build(with_senators)


# --- fixes found in review (2026-11-25) ------------------------------------------------

REAL = FIXTURES / "bios"  # real MediaWiki answers and wikitext excerpts, see README.md there


def test_real_history_page_and_asof_answer():
    history = (REAL / "history_A000383_001.json").read_bytes()
    revs, _ = revision_list(history)
    assert len(revs) > 10
    assert all(r["revision_id"].isdigit() and r["timestamp"].endswith("Z") for r in revs)
    assert page_id(history) is not None
    asof = (REAL / "asof_A000360_2013-01-01.json").read_bytes()
    revs, cont = revision_list(asof)
    # One revision: the one live at the end of that day. The real answer also offers to
    # continue with older ones (`cont`), which the collector doesn't need.
    assert len(revs) == 1 and revs[0]["timestamp"] <= "2013-01-01T23:59:59Z"
    assert cont is not None


def test_real_redirect_and_short_article():
    [redirect] = parse_revisions((REAL / "revision_M001242_1024210724_redirect.json").read_bytes())
    assert redirect["revision_id"] == "1024210724" and is_redirect(redirect["wikitext"])
    [article] = parse_revisions((REAL / "revision_S001232_1232002077.json").read_bytes())
    text = wikitext_to_plain(article["wikitext"])
    assert text.startswith("Timothy Sheehy")
    assert not any(junk in text for junk in ["{{", "[[", "<ref", "thumb|"])


def test_real_broken_ref_keeps_the_next_paragraph():
    # Burr 2016: `<ref name="no pay raise"/` without its ">" used to swallow a paragraph.
    text = wikitext_to_plain((REAL / "burr_741217219_excerpt.wikitext").read_text())
    assert "the height of hypocrisy" in text
    assert "<ref" not in text and "no pay raise" not in text


def test_real_image_inside_paragraph_keeps_the_paragraph():
    # Moran 2022: unclosed bold markup nests the rest of the article, so the image
    # link inside the paragraph was missed and its whole line deleted.
    text = wikitext_to_plain((REAL / "moran_1129861746_excerpt.wikitext").read_text())
    assert "In March 2018, Moran was one of five Republican senators" in text
    assert "thumb" not in text and "Kansans serving in Afghanistan in April 2011" not in text


def test_cleaning_unclosed_ref_keeps_later_sections():
    wikitext = (
        'Lead.<ref name="a">unclosed\n== Life ==\nLife text.\n== Career ==\nWork.<ref>y</ref>'
    )
    text = wikitext_to_plain(wikitext)
    assert "Life text." in text and "Work." in text and "<ref" not in text


@pytest.mark.parametrize(
    "wikitext, kept",
    [
        ("A.<ref name>107th Congress roll call</ref> B.", "A. B."),  # no value
        ("A.<ref name=Providence Journal>{{cite|x}}</ref> B.", "A. B."),  # unquoted, spaces
        ('A.<ref name="x”>x</ref> B.', "A. B."),  # curly quote
        ('A.<ref name="x"/ He said that. B.', "He said that. B."),  # "/" without ">"
        ('Took issues.<ref name="x>y</ref> and pledged to "find" it.', "and pledged to"),
        ('Harris.<ref <ref name="TeamReid">{{cite|x}}</ref> Next.', "Harris. Next."),  # Reid
        ("Fund.<ref>{{cite|t=#Wear}}<nowiki><ref></nowiki>\n</ref> Next.", "Fund. Next."),  # Kim
        (
            "votes. <ref {{cite web |url=http://x.com/a  </ref>y.com/b|t=z}} Ayotte",
            "Ayotte",
        ),  # Hassan
    ],
)
def test_cleaning_malformed_refs_from_real_articles(wikitext, kept):
    text = wikitext_to_plain(wikitext)
    assert kept in text
    assert not any(junk in text for junk in ["<ref", "ref>", "name>", "name="])


def test_cleaning_removes_leftover_bold_marks():
    assert "'''" not in wikitext_to_plain("== X ==\n116th Congress'''\nText.")


def test_cleaning_image_nested_in_a_tag():
    wikitext = (
        "== Life ==\nShe served two terms. <div>[[File:A.jpg|thumb|Cap]]</div> Then she retired."
    )
    text = wikitext_to_plain(wikitext)
    assert "She served two terms." in text and "Then she retired." in text and "Cap" not in text


def test_pre_clean_leaves_references_tag_alone():
    assert _pre_clean("a <references /> b") == "a <references /> b"


def test_check_response():
    check_response(httpx.Response(200, json={"query": {"pages": []}}))
    with pytest.raises(InvalidResponse) as e:
        check_response(httpx.Response(200, json={"error": {"code": "badrevids", "info": "x"}}))
    assert not isinstance(e.value, RetryLater)
    with pytest.raises(RetryLater):
        check_response(httpx.Response(200, json={"error": {"code": "ratelimited"}}))
    with pytest.raises(RetryLater):
        check_response(httpx.Response(200, content=b"<html>cut off"))


def test_collect_never_saves_api_errors(with_senators, config):
    class ErrorWiki(FakeWiki):
        def _texts(self, ids):
            return {"error": {"code": "badrevids", "info": "invalid revision"}}

    with pytest.raises(DownloadError, match="badrevids"):
        run_collect(with_senators, ErrorWiki(), config)
    assert not list(with_senators.raw_dir("bios", "wikipedia", "revisions").glob("*.json"))


def test_dates_must_be_iso():
    assert collect.iso_date("2023-12-31") == "2023-12-31"
    assert collect.iso_date(date(2023, 12, 31)) == "2023-12-31"  # unquoted YAML date
    for bad in ["12/31/2023", "2023-02-30", "2023-1-5", ""]:
        with pytest.raises(collect.BadConfig):
            collect.iso_date(bad)


def test_bad_dates_are_rejected_before_downloading(with_senators, tmp_path):
    bad = tmp_path / "bad.yaml"
    bad.write_text('bios:\n  version_dates: ["12/31/2023"]\n')
    wiki = FakeWiki()
    with pytest.raises(collect.BadConfig, match="12/31/2023"):
        run_collect(with_senators, wiki, bad)
    assert not wiki.requests
    with pytest.raises(SystemExit):
        cli.main(["collect", "bios", "--dates", "12/31/2023"])


def test_title_correction_uses_only_the_new_article(with_senators, config):
    wiki = FakeWiki()
    run_collect(with_senators, wiki, config)  # T000001 -> "Jane Example"
    path = with_senators.processed_dir("senators") / "senators.parquet"
    senators = read_table(path)
    senators.loc[senators.bioguide_id == "T000001", "wikipedia_title"] = "Jane Example (senator)"
    write_table(senators, SENATORS_SCHEMA, path)

    wiki.requests.clear()
    run_collect(with_senators, wiki, config)
    assert any("rvstart" in q and q["titles"] == "Jane Example (senator)" for q in wiki.requests)

    build.build(with_senators)  # the old article's texts stay on disk but are skipped
    bios = read_table(with_senators.processed_dir("bios") / "bios.parquet")
    jane = bios[bios.bioguide_id == "T000001"]
    assert list(jane.url.str.rsplit("=", n=1).str[1]) == ["5001"]


def test_build_with_nothing_usable_fails_clearly(settings):
    folder = settings.raw_dir("bios", "wikipedia", "revisions")
    folder.mkdir(parents=True)
    shutil.copy(
        REAL / "revision_M001242_1024210724_redirect.json", folder / "M001242_0123456789ab.json"
    )
    with pytest.raises(CheckFailed, match="no usable versions .*1 redirects"):
        build.read_raw(settings)
