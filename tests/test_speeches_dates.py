"""Printed Senate calendar dates override legislative package labels."""

from io import BytesIO
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile

import pytest
from pypdf import PdfReader

from synth_senate.speeches.parse import (
    calendar_dates,
    date_candidates,
    metadata_articles,
    printed_calendar_date,
    printed_date_from_text,
    table_row,
    zip_articles,
)

FIXTURE = Path(__file__).parent / "fixtures" / "speeches" / "dates"


def metadata(package):
    return (FIXTURE / f"{package}.mods-excerpt.xml").read_text()


def renditions(package):
    return {path.stem: path.read_text() for path in FIXTURE.glob(f"{package}-*.htm")}


def transcript(body):
    return (
        "<pre>[Congressional Record Volume 163, Number 20 (Monday, February 6, 2017)]\n"
        "[Senate]\n" + body + "</pre>"
    )


def fixture_archive(package, *, include_pdf=True):
    output = BytesIO()
    with ZipFile(output, "w", ZIP_DEFLATED) as archive:
        archive.writestr(f"{package}/mods.xml", metadata(package))
        for path in FIXTURE.glob(f"{package}-*.htm"):
            archive.writestr(f"{package}/html/{path.name}", path.read_bytes())
        if include_pdf:
            for path in FIXTURE.glob(f"{package}-*.pdf"):
                archive.writestr(f"{package}/pdf/{path.name}", path.read_bytes())
    return ZipFile(BytesIO(output.getvalue()))


def test_misordered_real_metadata_selects_first_printed_page():
    package = "CREC-2013-03-19"
    xml = metadata(package)
    assert metadata_articles(xml, package)[0].granule_id.endswith("PgS1965")
    assert date_candidates(xml, package) == {"pt1": [f"{package}-pt1-PgS1913"]}
    assert calendar_dates(xml, package, renditions(package)) == {"pt1": "2013-03-19"}


def test_real_calendar_dates_differ_within_one_legislative_package():
    package = "CREC-2017-02-06"
    xml = metadata(package)
    assert {article.date for article in metadata_articles(xml, package)} == {"2017-02-06"}
    assert calendar_dates(xml, package, renditions(package)) == {
        "pt1": "2017-02-06",
        "pt2": "2017-02-07",
        "pt3": "2017-02-08",
    }
    with fixture_archive(package) as archive:
        articles = zip_articles(archive, package)
    assert {article.date for article in articles} == {"2017-02-06", "2017-02-07", "2017-02-08"}
    assert all(article.granule_id.startswith("CREC-2017-02-06-") for article in articles)


def test_multiple_books_do_not_imply_incrementing_dates():
    package = "CREC-2022-12-20"
    assert calendar_dates(metadata(package), package, renditions(package)) == {
        "pt1": "2022-12-20",
        "pt2": "2022-12-20",
        "pt3": "2022-12-20",
    }


@pytest.mark.parametrize(
    ("name", "date", "issue"),
    [
        ("CREC-2013-09-24-pt2-PgS-FrontMatter-4.htm", "2013-09-24", "127"),
        ("CREC-2013-12-11-pt2-PgS-FrontMatter-3.htm", "2013-12-12", "175"),
    ],
)
def test_real_masthead_without_space_before_issue_number(name, date, issue):
    path = FIXTURE / name
    html = path.read_text()
    assert f"2013No. {issue}--Part II" in html
    assert printed_calendar_date(html) == date


def test_truncated_html_year_requires_independent_printed_pdf_evidence():
    package = "CREC-2013-04-08"
    html = renditions(package)
    assert "Monday, April 8, 201\n" in next(iter(html.values()))
    assert printed_calendar_date(next(iter(html.values()))) is None
    with pytest.raises(ValueError, match="Missing or conflicting printed date"):
        calendar_dates(metadata(package), package, html)
    pdf = (FIXTURE / f"{package}-pt1-PgS2439.pdf").read_bytes()
    text = PdfReader(BytesIO(pdf)).pages[0].extract_text()
    assert printed_date_from_text(text) == "2013-04-08"
    assert calendar_dates(metadata(package), package, html, {"pt1": text}) == {"pt1": "2013-04-08"}
    with fixture_archive(package) as archive:
        assert [article.date for article in zip_articles(archive, package)] == ["2013-04-08"]
    with fixture_archive(package, include_pdf=False) as archive:
        with pytest.raises(ValueError, match="Missing or conflicting printed date"):
            zip_articles(archive, package)


@pytest.mark.parametrize(
    "body",
    [
        "Senate\n(Legislative day of Monday, February 6, 2017)\n",
        "  Mr. REID. I submit yesterday's letter.\n"
        "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20\n",
        "  The Senate met at noon.\nSenate\nTuesday, February 7, 2017\n",
        "WASHINGTON, TUESDAY, FEBRUARY 7, 2017\n",  # no printed masthead structure
        "Mr. REID. Yesterday was Tuesday, February 7, 2017.\n",
    ],
)
def test_generated_headers_legislative_days_and_quotes_are_not_calendar_evidence(body):
    assert printed_calendar_date(transcript(body)) is None


@pytest.mark.parametrize(
    "heading",
    [
        "Senate\nTuesday, February 7, 2017\n",
        "SENATE—TUESDAY, FEBRUARY 7, 2017\n",
        "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20--Part II\n",
        "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20—Part II\n",
        "Vol. 163\n\nWASHINGTON, TUESDAY, FEBRUARY 7, 2017\n\nNo. 20--Book II\n",
    ],
)
def test_structural_printed_dates_and_book_masthead_formats(heading):
    assert printed_calendar_date(transcript(heading)) == "2017-02-07"


def test_calendar_date_checks_weekday_and_conflicting_structural_dates():
    with pytest.raises(ValueError, match="weekday"):
        printed_calendar_date(transcript("Senate\nMonday, February 7, 2017\n"))
    with pytest.raises(ValueError, match="Conflicting printed Senate dates"):
        printed_calendar_date(
            transcript(
                "Vol. 163 WASHINGTON, TUESDAY, FEBRUARY 7, 2017 No. 20\n"
                "Senate\nWednesday, February 8, 2017\n"
            )
        )


def test_calendar_correction_keeps_original_source_identity():
    row = {
        "package_id": "CREC-2017-02-06",
        "granule_id": "CREC-2017-02-06-pt3-PgS873",
        "turn_index": "1",
        "date": "2017-02-06",
        "bioguide_id": "R000146",
        "speech": "Some text.",
    }
    before = table_row(row, {"R000146"}, "2026-11-23T12:00:00Z")
    after = table_row({**row, "date": "2017-02-08"}, {"R000146"}, "2026-11-23T12:00:00Z")
    assert before["speech_id"] == after["speech_id"]
    assert after["speech_date"] == "2017-02-08"


def test_midnight_mentions_do_not_create_unproved_speech_date_offsets():
    # The printed opening date identifies the sitting, not a clock for each turn.
    assert (
        printed_calendar_date(
            transcript("Senate\nTuesday, February 7, 2017\n  Mr. REID. It is now after midnight.\n")
        )
        == "2017-02-07"
    )
