"""Tests for make-dataset on small made-up tables (no network, never the real data/).

The tables put rows exactly on the time rule's boundaries:

    senators   A000001 D-MI (in the Senate since 2007)    B000002 R-OH
               C000003 D -> I on 2024-05-31 (caucus D)    D000004 R-TX, left 2023-12-23
               E000005 R-AK
    votes      V1 2023-12-20 10:00 hr-1 cloture   V2 2023-12-20 15:00 hr-1 passage
               V3 2023-12-21 11:00 s-2            V4 2023-12-21 11:00 s-3 (same minute)
               V5 2024-01-01 12:00 hr-1 (cutoff)  V6 2024-05-30 pn-5   V7 2024-05-31 pn-5
               V8 2024-06-03 impeachment trial    V9 2025-02-03 s-1
    bios       A: 2023-12-19, 2023-12-20 (vote day of V1/V2), 2025-03-01 (after the last vote)
    speeches   A: 2023-12-19 long, 2023-12-19 short, 2023-12-20 long (vote day), 2025-01-15
               B: 2022-06-01 (older than 365 days before V1), 2025-02-03 short
"""

import json
from pathlib import Path

import pandas as pd
import pytest
import yaml

from synth_senate.bios.build import BIOS_SCHEMA
from synth_senate.cli import main
from synth_senate.common.checks import CheckFailed
from synth_senate.common.tables import write_table
from synth_senate.datasets import build as dsbuild
from synth_senate.datasets import config as dsconfig
from synth_senate.datasets.config import DatasetError
from synth_senate.datasets.context import History
from synth_senate.datasets.inputs import load_base
from synth_senate.datasets.render import cut_text
from synth_senate.datasets.select import (
    apply_filters,
    parse_filter,
    pick_random,
    senator_attributes,
)
from synth_senate.senators.build import AFFILIATIONS_SCHEMA, SENATORS_SCHEMA
from synth_senate.speeches.build import SCHEMA as SPEECHES_SCHEMA
from synth_senate.votes.build import ROLLCALLS_SCHEMA, VOTES_SCHEMA

A, B, C, D, E = "A000001", "B000002", "C000003", "D000004", "E000005"
V1, V2, V3, V4 = "s118-1-00001", "s118-1-00002", "s118-1-00003", "s118-1-00004"
V5, V6, V7, V8, V9 = "s118-2-00001", "s118-2-00002", "s118-2-00003", "s118-2-00004", "s119-1-00001"


def long_text(tag: str, paragraphs: int = 3) -> str:
    para = f"{tag} says this. " + "It is a sentence about the bill. " * 12
    return "\n\n".join(para.strip() for _ in range(paragraphs))


SENATORS = [
    (A, "S001", "Alice Alpha", "Alice", "Alpha", "Alice Alpha", "1960-06-15", "F"),
    (B, "S002", "Bob Beta", "Bob", "Beta", "Bob Beta", "1950-01-01", "M"),
    (C, "S003", "Carol Gamma", "Carol", "Gamma", "Carol Gamma", None, "F"),
    (D, "S004", "Dan Delta", "Dan", "Delta", "Dan Delta", "1945-03-03", None),
    (E, "S005", "Eve Epsilon", "Eve", "Epsilon", "Eve Epsilon", "1970-01-01", "F"),
]
AFFILIATIONS = [
    (A, "2007-01-04", "2013-01-03", "MI", "D", "D"),
    (A, "2013-01-03", "2031-01-03", "MI", "D", "D"),
    (B, "2013-01-03", "2031-01-03", "OH", "R", "R"),
    (C, "2019-01-03", "2024-05-31", "AZ", "D", "D"),
    (C, "2024-05-31", "2025-01-03", "AZ", "I", "D"),
    (D, "2013-01-03", "2023-12-23", "TX", "R", "R"),
    (E, "2013-01-03", "2031-01-03", "AK", "R", "R"),
]
# vote_id, congress, session, roll, datetime, question, measure_id
ROLLCALLS = [
    (V1, 118, 1, 1, "2023-12-20 10:00", "On the Cloture Motion", "118-hr-1"),
    (V2, 118, 1, 2, "2023-12-20 15:00", "On Passage of the Bill", "118-hr-1"),
    (V3, 118, 1, 3, "2023-12-21 11:00", "On Passage of the Bill", "118-s-2"),
    (V4, 118, 1, 4, "2023-12-21 11:00", "On Passage of the Bill", "118-s-3"),
    (V5, 118, 2, 1, "2024-01-01 12:00", "On the Motion", "118-hr-1"),
    (V6, 118, 2, 2, "2024-05-30 12:00", "On the Cloture Motion", "118-pn-5"),
    (V7, 118, 2, 3, "2024-05-31 12:00", "On the Nomination", "118-pn-5"),
    (V8, 118, 2, 4, "2024-06-03 12:00", "Guilty or Not Guilty", None),
    (V9, 119, 1, 1, "2025-02-03 12:00", "On Passage of the Bill", "119-s-1"),
]
POSITIONS = {
    V1: {A: "Yea", B: "Nay", C: "Yea", D: "Nay", E: "Yea"},
    V2: {A: "Yea", B: "Nay", C: "Not Voting", D: "Nay", E: "Nay"},
    V3: {A: "Nay", B: "Yea", C: "Yea", D: "Yea", E: "Yea"},
    V4: {A: "Yea", B: "Yea", C: "Yea", D: "Yea", E: "Yea"},
    V5: {A: "Yea", B: "Nay", C: "Yea", E: "Nay"},
    V6: {A: "Nay", B: "Yea", C: "Nay", E: "Yea"},
    V7: {A: "Nay", B: "Yea", C: "Yea", E: "Yea"},
    V8: {A: "Guilty", B: "Not Guilty", C: "Present", E: "Guilty"},
    V9: {A: "Yea", B: "Yea", E: "Nay"},
}
BIOS = [
    (A, "2023-12-19", long_text("Bio of 2023-12-19")),
    (A, "2023-12-20", long_text("Bio of 2023-12-20")),
    (A, "2025-03-01", long_text("Bio of 2025-03-01")),
    (C, "2012-01-01", long_text("Carol's bio")),
    (E, "2023-01-01", long_text("Eve's bio")),
]
SPEECHES = [
    ("sp-a1", A, "2023-12-19", "TAX BILL", long_text("Speech a1")),
    ("sp-a3", A, "2023-12-19", "UNANIMOUS CONSENT", "I ask unanimous consent."),
    ("sp-a2", A, "2023-12-20", "VOTE DAY", long_text("Speech a2")),
    ("sp-a4", A, "2025-01-15", "NEW YEAR", long_text("Speech a4")),
    ("sp-x", None, "2023-12-19", "UNKNOWN", long_text("Speech x")),
    ("sp-b1", B, "2022-06-01", "OLD", long_text("Speech b1")),
    ("sp-b2", B, "2025-02-03", "QUORUM", "I suggest the absence of a quorum."),
]


def write_tables(settings, speeches=SPEECHES) -> None:
    out = settings.data_dir / "processed"
    senators = pd.DataFrame(SENATORS, columns=SENATORS_SCHEMA.names)
    write_table(senators, SENATORS_SCHEMA, out / "senators" / "senators.parquet")
    aff = pd.DataFrame(AFFILIATIONS, columns=AFFILIATIONS_SCHEMA.names)
    write_table(aff, AFFILIATIONS_SCHEMA, out / "senators" / "affiliations.parquet")
    rc = pd.DataFrame(
        [
            {
                "vote_id": vid,
                "congress": congress,
                "session": session,
                "roll_number": roll,
                "vote_datetime_et": when,
                "vote_date": when[:10],
                "question": question,
                "question_text": f"{question} {measure or ''}".strip(),
                "vote_title": None,
                "document_text": f"Document of {vid}",
                "amendment_purpose": None,
                "majority_requirement": "1/2",
                "measure_id": measure,
                "amendment_id": None,
            }
            for vid, congress, session, roll, when, question, measure in ROLLCALLS
        ]
    )
    write_table(rc, ROLLCALLS_SCHEMA, out / "votes" / "rollcalls.parquet")
    votes = pd.DataFrame(
        [(vid, bid, pos) for vid, row in POSITIONS.items() for bid, pos in row.items()],
        columns=VOTES_SCHEMA.names,
    )
    write_table(votes, VOTES_SCHEMA, out / "votes" / "votes.parquet")
    bios = pd.DataFrame(
        [(bid, "wikipedia", d, text, f"https://wiki/{bid}/{d}") for bid, d, text in BIOS],
        columns=BIOS_SCHEMA.names,
    )
    write_table(bios, BIOS_SCHEMA, out / "bios" / "bios.parquet")
    sp = pd.DataFrame(
        [(sid, bid, d, title, text, None) for sid, bid, d, title, text in speeches],
        columns=SPEECHES_SCHEMA.names,
    )
    write_table(sp, SPEECHES_SCHEMA, out / "speeches" / "speeches.parquet")


@pytest.fixture
def data(settings):
    write_tables(settings)
    return settings


def config(settings, name="t", **kw) -> dict:
    kw.setdefault("bioguide_ids", [A])
    # The tables' dates don't fit the val_start default in configs/project.yaml;
    # tests that want a validation window set it themselves.
    kw["overrides"] = [("val_start", None), *kw.get("overrides", ())]
    return dsconfig.resolve(settings, name, **kw)


def make(settings, name="t", **kw) -> Path:
    return dsbuild.make(settings, config(settings, name, **kw))


def examples(folder: Path) -> dict[str, dict]:
    out = {}
    for split in ("train", "val", "test"):
        path = folder / f"{split}.jsonl"
        if path.exists():
            for line in path.read_text().splitlines():
                rec = json.loads(line)
                out[rec["id"]] = rec
    return out


def user_text(rec: dict) -> str:
    return rec["messages"][1]["content"]


# --- time rule -------------------------------------------------------------------


def test_earlier_vote_same_day_is_context_later_and_same_minute_are_not(data):
    ex = examples(make(data))
    assert ex[f"{V1}:{A}"]["meta"]["same_measure_vote_ids"] == []
    assert ex[f"{V1}:{A}"]["meta"]["past_vote_ids"] == []
    assert ex[f"{V2}:{A}"]["meta"]["same_measure_vote_ids"] == [V1]  # 10:00 before 15:00
    v3, v4 = ex[f"{V3}:{A}"]["meta"], ex[f"{V4}:{A}"]["meta"]
    assert v3["past_vote_ids"] == [V2, V1] and v4["past_vote_ids"] == [V2, V1]  # not each other
    assert ex[f"{V5}:{A}"]["meta"]["same_measure_vote_ids"] == [V2, V1]
    assert "EARLIER VOTES ON THIS MEASURE" in user_text(ex[f"{V2}:{A}"])


def test_bios_and_speeches_only_from_earlier_days(data):
    ex = examples(make(data))
    v1 = ex[f"{V1}:{A}"]["meta"]
    assert v1["bio_version_date"] == "2023-12-19"  # not the vote day's version
    assert v1["speech_ids"] == ["sp-a1"]  # sp-a2 is from the vote day, sp-a3 too short
    v3 = ex[f"{V3}:{A}"]["meta"]
    assert v3["bio_version_date"] == "2023-12-20"
    assert v3["speech_ids"] == ["sp-a2", "sp-a1"]  # newest first
    assert "Speech a2" not in user_text(ex[f"{V1}:{A}"])
    assert "Bio of 2023-12-20" not in user_text(ex[f"{V1}:{A}"])


def test_speech_lookback(data):
    ex = examples(make(data, bioguide_ids=[B]))
    assert ex[f"{V1}:{B}"]["meta"]["speech_ids"] == []  # sp-b1 is 18 months old
    ex = examples(make(data, "all", bioguide_ids=[B], sets=["speeches.lookback_days=-1"]))
    assert ex[f"{V1}:{B}"]["meta"]["speech_ids"] == ["sp-b1"]


def test_party_switch_day_and_valid_to_never_shown(data):
    ex = examples(make(data, bioguide_ids=[C]))
    before, on = ex[f"{V6}:{C}"], ex[f"{V7}:{C}"]
    assert before["meta"]["party"] == "D" and "Party: Democrat" in user_text(before)
    assert on["meta"]["party"] == "I" and "Party: Independent" in user_text(on)
    assert on["meta"]["caucus"] == "D" and "Caucuses with: Democrats" in user_text(on)
    assert all("2025-01-03" not in user_text(rec) for rec in ex.values())


def test_nothing_after_test_end(data):
    folder = make(data, overrides=[("test_end", "2024-12-31")])
    ex = examples(folder)
    assert f"{V9}:{A}" not in ex
    assert all("sp-a4" not in rec["meta"]["speech_ids"] for rec in ex.values())
    assert all("2025" not in (rec["meta"]["bio_version_date"] or "") for rec in ex.values())
    assert yaml.safe_load((folder / "config.yaml").read_text())["test_end"] == "2024-12-31"


def test_cutoff_day_is_test_and_val_window(data):
    ex = examples(make(data))
    assert ex[f"{V5}:{A}"]["meta"]["split"] == "test"
    assert ex[f"{V4}:{A}"]["meta"]["split"] == "train"
    folder = make(data, "val", overrides=[("val_start", "2023-12-21")])
    ex = examples(folder)
    assert {ex[f"{v}:{A}"]["meta"]["split"] for v in (V1, V2)} == {"train"}
    assert {ex[f"{v}:{A}"]["meta"]["split"] for v in (V3, V4)} == {"val"}
    assert (folder / "val.jsonl").exists()
    assert not (data.data_dir / "datasets" / "t" / "val.jsonl").exists()


def test_test_end_after_last_vote_fails(data):
    with pytest.raises(DatasetError, match="after the last vote"):
        make(data, overrides=[("test_end", "2025-06-01")])


def test_speeches_must_reach_the_last_prompts(settings):
    # The last vote is 2025-02-03; its prompt can use speeches up to the previous vote
    # day, 2024-06-03. Without sp-a4 (2025-01-15) and sp-b2 the table ends 2023-12-20.
    write_tables(settings, speeches=[s for s in SPEECHES if s[0] not in ("sp-a4", "sp-b2")])
    with pytest.raises(DatasetError, match="speeches end on 2023-12-20.*through 2024-06-03"):
        make(settings)
    make(settings, "off", overrides=[("speeches.enabled", False)])
    make(settings, "k0", sets=["speeches.k=0"])  # no speech can appear: no check


def test_speeches_through_the_previous_vote_day_are_enough(settings):
    write_tables(settings, speeches=[s for s in SPEECHES if s[0] != "sp-b2"])  # ends 2025-01-15
    make(settings)


def test_audit_catches_a_lookup_that_leaks_and_writes_nothing(data, monkeypatch):
    monkeypatch.setattr(History, "bio_before", lambda self, day: len(self.bio_dates) - 1)
    with pytest.raises(CheckFailed, match="bio version"):
        make(data)
    assert not (data.data_dir / "datasets" / "t").exists()
    assert not (data.data_dir / "datasets" / "t.part").exists()


def test_audit_catches_a_leaking_past_vote(data, monkeypatch):
    original = History.past_votes

    def leaky(self, when, measure_id, recent, same_measure):
        same, others = original(self, when, measure_id, recent, same_measure)
        return same, [len(self.votes) - 1, *others]  # the senator's last vote

    monkeypatch.setattr(History, "past_votes", leaky)
    with pytest.raises(CheckFailed, match="is not before"):
        make(data)


# --- labels and per-vote facts ---------------------------------------------------


def test_labels(data):
    ex = examples(make(data, "all", bioguide_ids=None, all_senators=True))
    assert ex[f"{V8}:{A}"]["label"] == "Yea" and ex[f"{V8}:{A}"]["meta"]["position"] == "Guilty"
    assert ex[f"{V8}:{B}"]["label"] == "Nay"
    assert ex[f"{V8}:{A}"]["messages"][-1] == {"role": "assistant", "content": "Yea"}
    assert f"{V8}:{C}" not in ex  # Present
    assert f"{V2}:{C}" not in ex  # Not Voting


def test_caucus_majority_excludes_the_senator(data):
    ex = examples(make(data, "all", bioguide_ids=None, all_senators=True))
    e, b, a = (ex[f"{V1}:{s}"]["meta"] for s in (E, B, A))
    assert (e["caucus_yea"], e["caucus_nay"], e["caucus_majority"]) == (0, 2, "Nay")
    assert e["breaks_with_caucus"] is True
    assert (b["caucus_majority"], b["breaks_with_caucus"]) == ("tie", None)  # D Nay, E Yea
    assert (a["caucus_yea"], a["caucus_majority"], a["breaks_with_caucus"]) == (1, "Yea", False)
    assert a["other_caucus_majority"] == "Nay" and a["party_line"] is True
    assert (a["yea_total"], a["nay_total"], a["margin"]) == (3, 2, 1)
    # V2: Carol didn't vote, so Alice has nobody in her caucus to compare with
    assert ex[f"{V2}:{A}"]["meta"]["caucus_majority"] == "tie"
    assert ex[f"{V4}:{A}"]["meta"]["party_line"] is False  # everyone voted Yea


def test_senator_facts_in_meta_and_prompt(data):
    ex = examples(make(data))
    rec = ex[f"{V1}:{A}"]
    assert rec["meta"]["age"] == 63 and rec["meta"]["years_in_senate"] == 16
    assert "In the Senate since: 2007" in user_text(rec) and "State: Michigan" in user_text(rec)
    assert rec["id"] == f"{V1}:{A}" and rec["meta"]["measure_type"] == "hr"
    carol = examples(make(data, "c", bioguide_ids=[C]))[f"{V6}:{C}"]
    assert carol["meta"]["age"] is None and "Age:" not in user_text(carol)


# --- choosing senators ------------------------------------------------------------


def test_listed_senator_without_test_examples_fails(data):
    with pytest.raises(DatasetError, match=r"D000004 \(Dan Delta\): 4 train and 0 test"):
        make(data, bioguide_ids=[D])


def test_unknown_senator_fails(data):
    with pytest.raises(DatasetError, match="unknown bioguide IDs"):
        make(data, bioguide_ids=["Z999999"])


def test_pick_random_is_seeded_and_nested():
    pool = [f"X{i:06d}" for i in range(50)]
    assert pick_random(pool, 10, seed=1) == pick_random(list(reversed(pool)), 10, seed=1)
    assert pick_random(pool, 10, seed=1) != pick_random(pool, 10, seed=2)
    assert set(pick_random(pool, 10, seed=3)) <= set(pick_random(pool, 30, seed=3))


def attributes(settings, **kw):
    cfg = config(settings, bioguide_ids=None, all_senators=True, **kw)
    base = load_base(settings, cfg)
    return senator_attributes(base, cfg)


def pool(attrs, *filters) -> list[str]:
    return sorted(apply_filters(attrs, [parse_filter(f) for f in filters]).index)


def test_filters_and_or(data):
    attrs = attributes(data)
    assert pool(attrs, "caucus=D") == [A, C]
    assert pool(attrs, "state=MI,OH") == [A, B]  # OR inside one filter
    assert pool(attrs, "caucus=R", "state=OH,AK") == [B, E]  # AND across filters
    assert pool(attrs, "party=D") == [A, C] and pool(attrs, "party=I") == [C]  # switcher
    assert pool(attrs, "party!=D") == [B, D, E]
    assert pool(attrs, "congress=119") == [A, B, E]
    assert pool(attrs, "has_test=false") == [D]
    assert pool(attrs, "gender=M") == [B] and pool(attrs, "gender!=M") == [A, C, E]  # D unknown
    assert pool(attrs, "n_test>=5") == [A, B, E]


def test_break_rate_uses_training_votes_only(data):
    attrs = attributes(data)
    # Eve breaks on V1 only among her 4 training votes; V8 and V9 (test) would change it.
    assert attrs.loc[E, "break_rate"] == pytest.approx(0.25)
    assert attrs.loc[A, "break_rate"] == pytest.approx(1 / 3)  # V2 is a tie: not counted
    assert pool(attrs, "break_rate>0.3") == [A, C]
    assert pool(attrs, "break_rate<=0.25") == [B, D, E]


@pytest.mark.parametrize(
    "text",
    [
        "colour=D",
        "caucus=I",
        "caucus>D",
        "state=Michigan",
        "break_rate>high",
        "has_test=maybe",
        "x",
    ],
)
def test_bad_filters_fail(text):
    with pytest.raises(DatasetError):
        parse_filter(text)


def test_random_and_filter_errors(data):
    with pytest.raises(DatasetError, match="only 2 senators match"):
        make(data, bioguide_ids=None, random_n=3, filters=["caucus=D"])
    with pytest.raises(DatasetError, match="--filter works only"):
        make(data, filters=["caucus=D"])
    folder = make(data, bioguide_ids=None, random_n=2, filters=["caucus=R", "has_test=true"])
    saved = yaml.safe_load((folder / "config.yaml").read_text())
    assert len(saved["senators"]) == 2 and set(saved["senators"]) <= {B, E}


# --- inputs, cuts and the cap -----------------------------------------------------


def test_switches_and_dropped_fields(data):
    rec = examples(make(data, overrides=[("bios.enabled", False)]))[f"{V3}:{A}"]
    assert "BIOGRAPHY" not in user_text(rec) and rec["meta"]["bio_version_date"] is None
    rec = examples(make(data, "s", overrides=[("affiliations.state", False)]))[f"{V3}:{A}"]
    assert "State:" not in user_text(rec) and "Party: Democrat" in user_text(rec)
    assert "unknown" not in user_text(rec).lower()
    rec = examples(make(data, "n", overrides=[("senator.enabled", False)]))[f"{V3}:{A}"]
    assert "Alice" not in user_text(rec) and "How does the senator vote?" in user_text(rec)
    rec = examples(make(data, "p", overrides=[("past_votes.enabled", False)]))[f"{V3}:{A}"]
    assert "RECENT VOTES" not in user_text(rec) and rec["meta"]["past_vote_ids"] == []
    rec = examples(make(data, "sp", overrides=[("speeches.enabled", False)]))[f"{V3}:{A}"]
    assert "FLOOR SPEECHES" not in user_text(rec) and rec["meta"]["speech_ids"] == []


def test_cut_text():
    text = "First paragraph. It ends here.\n\nSecond paragraph is longer than that one."
    assert cut_text(text, -1) == text and cut_text(text, 0) == ""
    assert cut_text(text, 60) == "First paragraph. It ends here. […]"
    assert cut_text("One. Two three four five six seven", 20) == "One. Two three four […]"
    assert cut_text("Short sentence. And a much longer one", 30) == "Short sentence. And a much […]"


def test_text_limits_apply(data):
    rec = examples(make(data, sets=["bios.max_chars=500", "speeches.max_chars=300"]))[f"{V3}:{A}"]
    text = user_text(rec)
    assert text.count("[…]") == 3  # the bio and two speeches
    assert rec["meta"]["speech_ids"] == ["sp-a2", "sp-a1"]
    rec = examples(make(data, "k1", sets=["speeches.k=1", "past_votes.recent=1"]))[f"{V3}:{A}"]
    assert rec["meta"]["speech_ids"] == ["sp-a2"] and rec["meta"]["past_vote_ids"] == [V2]


def test_training_cap(data):
    one = examples(make(data, overrides=[("max_train_per_senator", 2)]))
    two = examples(make(data, "again", overrides=[("max_train_per_senator", 2)]))
    train = sorted(k for k, r in one.items() if r["meta"]["split"] == "train")
    assert len(train) == 2 and train == sorted(
        k for k, r in two.items() if r["meta"]["split"] == "train"
    )
    assert sum(r["meta"]["split"] == "test" for r in one.values()) == 5  # never cut
    # dropped training examples are still history for later prompts
    assert one[f"{V5}:{A}"]["meta"]["same_measure_vote_ids"] == [V2, V1]


# --- config, CLI and output -------------------------------------------------------


def test_config_order_and_errors(data, tmp_path):
    file = tmp_path / "c.yaml"
    file.write_text("bios: {max_chars: 100}\nspeeches: {k: 1}\ncutoff: 2023-06-01\n")
    cfg = config(
        data, config_file=file, overrides=[("cutoff", "2023-07-01")], sets=["bios.max_chars=50"]
    )
    assert (cfg["bios"]["max_chars"], cfg["speeches"]["k"], cfg["cutoff"]) == (50, 1, "2023-07-01")
    assert cfg["bios"]["enabled"] is True  # untouched keys keep the defaults
    with pytest.raises(DatasetError, match="did you mean 'bios.max_chars'"):
        config(data, sets=["bio.max_chars=1"])
    for bad in ("speeches.k=abc", "speeches.k=-2", "cutoff=2024-13-01", "bios.enabled=1"):
        with pytest.raises(DatasetError):
            config(data, sets=[bad])
    assert config(data, sets=["past_votes.recent=-1"])["past_votes"]["recent"] == -1
    with pytest.raises(DatasetError, match="val_start"):
        config(data, overrides=[("val_start", "2024-02-01")])
    with pytest.raises(DatasetError, match="--drop takes"):
        dsconfig.drop_key("bios.max_chars")
    with pytest.raises(DatasetError, match="choose senators"):
        config(data, bioguide_ids=None)


def test_rebuild_from_saved_config_is_identical(data):
    first = make(
        data, "one", bioguide_ids=None, random_n=2, filters=["caucus=R"], overrides=[("seed", 7)]
    )
    saved = yaml.safe_load((first / "config.yaml").read_text())
    again = dsbuild.make(data, dsconfig.resolve(data, "two", config_file=first / "config.yaml"))
    for name in ("train.jsonl", "test.jsonl"):
        assert (first / name).read_bytes() == (again / name).read_bytes()
    resaved = yaml.safe_load((again / "config.yaml").read_text())
    assert {**resaved, "name": "one"} == saved


def test_dry_run_writes_nothing_and_overwrite(data, capsys):
    assert dsbuild.make(data, config(data), dry_run=True) is None
    assert not (data.data_dir / "datasets").exists()
    assert "VOTE TO PREDICT" in capsys.readouterr().out
    make(data)
    with pytest.raises(DatasetError, match="already exists"):
        make(data)
    dsbuild.make(data, config(data), overwrite=True)


def test_meta_json_records_inputs(data):
    rel = "processed/votes/votes.parquet"
    digest = dsbuild.sha256(data.data_dir / rel)
    record = data.data_dir / ".cache" / "huggingface" / "download" / f"{rel}.metadata"
    record.parent.mkdir(parents=True)
    record.write_text(f"abc123\n{digest}\n1700000000.0\n")
    meta = json.loads((make(data) / "meta.json").read_text())
    assert meta["inputs"][rel] == {"sha256": digest, "rows": 39, "hf_commit": "abc123"}
    assert meta["inputs"]["processed/senators/senators.parquet"]["hf_commit"] is None
    assert set(meta["inputs"]) >= {
        "processed/bios/bios.parquet",
        "processed/speeches/speeches.parquet",
    }
    assert meta["counts"]["test"]["examples"] == 5 and meta["per_senator"][A]["train"] == 4
    assert meta["code"]["commit"]


def test_cli(data, monkeypatch, capsys):
    monkeypatch.setenv("SYNTH_SENATE_DATA", str(data.data_dir))
    args = ["make-dataset", "--name", "cli", "--bioguide_id", f"{A},{B}", "--no-bios"]
    assert main([*args, "--drop", "affiliations.state", "--set", "speeches.k=1"]) == 0
    saved = yaml.safe_load((data.data_dir / "datasets" / "cli" / "config.yaml").read_text())
    assert saved["senators"] == [A, B] and saved["bios"]["enabled"] is False
    assert saved["affiliations"]["state"] is False and saved["speeches"]["k"] == 1
    assert main(["make-dataset", "--name", "bad", "--all", "--drop", "bios"]) == 1
    assert main(["make-dataset", "--name", "bad", "--bioguide-id", D]) == 1


def test_new_dates_on_a_saved_config_choose_senators_again(data):
    first = make(data, "one", bioguide_ids=None, all_senators=True, filters=["has_test=true"])
    assert yaml.safe_load((first / "config.yaml").read_text())["senators"] == [A, B, C, E]
    cfg = dsconfig.resolve(
        data, "two", config_file=first / "config.yaml", overrides=[("cutoff", "2024-06-01")]
    )
    assert cfg["senators"] is None
    again = dsbuild.make(data, cfg)
    # Carol's only vote after 2024-06-01 is "Present", so she has no test examples now
    assert yaml.safe_load((again / "config.yaml").read_text())["senators"] == [A, B, E]


def test_listing_ids_on_a_saved_filtered_config(data):
    first = make(data, "one", bioguide_ids=None, random_n=2, filters=["caucus=R"])
    cfg = dsconfig.resolve(data, "two", config_file=first / "config.yaml", bioguide_ids=[A])
    assert cfg["selection"]["filters"] == [] and cfg["senators"] is None


def test_names_ending_in_part_are_refused(data):
    with pytest.raises(DatasetError, match=r"\.part"):
        config(data, "x.part")


def test_empty_validation_window(data):
    folder = make(data, overrides=[("val_start", "2023-12-22")])  # no votes 12-22..12-31
    meta = json.loads((folder / "meta.json").read_text())
    assert meta["counts"]["val"]["examples"] == 0
    assert (folder / "val.jsonl").read_text() == ""
