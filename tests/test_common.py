import httpx
import pandas as pd
import pyarrow as pa
import pytest

from synth_senate.common import checks
from synth_senate.common.http import (
    Downloader,
    DownloadError,
    InvalidResponse,
    NotFound,
    RetryLater,
    read_manifest,
)
from synth_senate.common.ids import (
    MEASURE_ID_RE,
    UnknownDocumentType,
    measure_id,
    measure_id_from_ref,
    vote_id,
)
from synth_senate.common.tables import read_table, write_table


def make_downloader(handler, **kw):
    return Downloader(
        "test-agent",
        delay_seconds=0,
        transport=httpx.MockTransport(handler),
        sleep=lambda s: None,
        **kw,
    )


def test_fetch_writes_file_and_manifest_then_skips(tmp_path):
    calls = []

    def handler(request):
        calls.append(request)
        return httpx.Response(200, content=b"<xml/>")

    dest = tmp_path / "a" / "file.xml"
    with make_downloader(handler, api_key="SECRET") as d:
        assert d.fetch("https://example.org/file.xml", dest) is True
        assert d.fetch("https://example.org/file.xml", dest) is False  # exists: skipped
    assert dest.read_bytes() == b"<xml/>"
    assert len(calls) == 1
    assert calls[0].headers["User-Agent"] == "test-agent"
    assert calls[0].headers["X-Api-Key"] == "SECRET"
    record = read_manifest(dest.parent)["file.xml"]
    assert record["url"] == "https://example.org/file.xml" and record["bytes"] == 6
    assert "SECRET" not in (dest.parent / "manifest.jsonl").read_text()


def test_fetch_retries_on_server_errors():
    responses = iter(
        [
            httpx.Response(503),
            httpx.Response(429),
            httpx.Response(403),
            httpx.Response(200, content=b"ok"),
        ]
    )
    with make_downloader(lambda r: next(responses)) as d:
        assert d._get("https://example.org/x").content == b"ok"


def test_fetch_gives_up_after_max_retries(tmp_path):
    with make_downloader(lambda r: httpx.Response(500), max_retries=2) as d:
        with pytest.raises(DownloadError):
            d.fetch("https://example.org/x", tmp_path / "x")
    assert not (tmp_path / "x").exists()


@pytest.mark.parametrize("status", [404, 301, 302])
def test_not_found_and_redirects_are_not_saved(tmp_path, status):
    response = httpx.Response(status, headers={"Location": "https://example.org/not_found.htm"})
    with make_downloader(lambda r: response) as d:
        with pytest.raises(NotFound):
            d.fetch("https://example.org/x", tmp_path / "x")
    assert not (tmp_path / "x").exists()


def json_api_check(response):
    """Like a MediaWiki check: HTTP 200 with an error body is not data."""
    error = response.json().get("error")
    if error and error["code"] == "ratelimited":
        raise RetryLater(error["code"])
    if error:
        raise InvalidResponse(error["code"])


def test_validate_accepts_good_response(tmp_path):
    with make_downloader(lambda r: httpx.Response(200, json={"ok": 1})) as d:
        assert d.fetch("https://example.org/a", tmp_path / "a.json", validate=json_api_check)
    assert (tmp_path / "a.json").exists()
    assert "a.json" in read_manifest(tmp_path)


def test_validate_rejects_error_body_and_saves_nothing(tmp_path):
    body = {"error": {"code": "badtimestamp"}}
    with make_downloader(lambda r: httpx.Response(200, json=body)) as d:
        with pytest.raises(DownloadError, match="badtimestamp"):
            d.fetch("https://example.org/a", tmp_path / "a.json", validate=json_api_check)
    assert not (tmp_path / "a.json").exists()
    assert not (tmp_path / "manifest.jsonl").exists()


def test_validate_retries_temporary_refusal(tmp_path):
    responses = iter(
        [
            httpx.Response(200, json={"error": {"code": "ratelimited"}}),
            httpx.Response(200, json={"ok": 1}),
        ]
    )
    with make_downloader(lambda r: next(responses)) as d:
        assert d.fetch("https://example.org/a", tmp_path / "a.json", validate=json_api_check)
    assert (tmp_path / "a.json").read_bytes() == b'{"ok":1}'


def test_validate_gives_up_on_persistent_refusal(tmp_path):
    body = {"error": {"code": "ratelimited"}}
    with make_downloader(lambda r: httpx.Response(200, json=body), max_retries=2) as d:
        with pytest.raises(DownloadError, match="gave up"):
            d.fetch("https://example.org/a", tmp_path / "a.json", validate=json_api_check)
    assert not (tmp_path / "a.json").exists()


def test_vote_and_measure_ids():
    assert vote_id(119, 1, 1) == "s119-1-00001"
    assert measure_id(119, "S.", "5") == "119-s-5"
    assert measure_id(118, "H.R.", "815") == "118-hr-815"
    assert measure_id(119, "PN", "11-13") == "119-pn-11-13"
    assert measure_id(113, "S. Con. Res.", "8") == "113-sconres-8"
    assert measure_id(115, "Treaty Doc.", "114-12") == "114-treatydoc-12"
    assert measure_id_from_ref(113, "S.Amdt. 2175") == "113-samdt-2175"
    assert measure_id_from_ref(113, "S. 1197") == "113-s-1197"
    assert measure_id_from_ref(119, "PN11-13") == "119-pn-11-13"
    for good in ["119-s-5", "119-pn-11", "119-pn-11-13", "118-samdt-1384", "118-treatydoc-5"]:
        assert MEASURE_ID_RE.match(good)
    for bad in ["119-s-5-1", "119-xx-5", "s-5", "119-s-"]:
        assert not MEASURE_ID_RE.match(bad)


def test_unknown_document_type_fails():
    with pytest.raises(UnknownDocumentType):
        measure_id(119, "H.Amdt.", "12")
    with pytest.raises(UnknownDocumentType):
        measure_id(119, "S.", "5-1")  # parts exist only for nominations


def test_checks():
    df = pd.DataFrame({"k": ["a", "a"], "v": ["x", None]})
    with pytest.raises(checks.CheckFailed):
        checks.unique(df, ["k"], "t")
    with pytest.raises(checks.CheckFailed):
        checks.not_null(df, ["v"], "t")
    with pytest.raises(checks.CheckFailed):
        checks.exists_in(df, "k", {"b"}, "t")
    checks.exists_in(df, "v", {"x"}, "t")  # nulls are allowed
    dated = pd.DataFrame({"d": ["2024-01-02"], "r": ["2024-01-01T10:00:00Z"]})
    with pytest.raises(checks.CheckFailed):
        checks.not_after(dated, "d", "r", "t")


def test_write_table_enforces_schema(tmp_path):
    schema = pa.schema([("a", pa.string()), ("b", pa.int16())])
    path = write_table(
        pd.DataFrame({"b": [1], "a": ["x"], "extra": [0]}), schema, tmp_path / "t.parquet"
    )
    assert list(read_table(path).columns) == ["a", "b"]
    with pytest.raises(ValueError):
        write_table(pd.DataFrame({"a": ["x"]}), schema, tmp_path / "t.parquet")
