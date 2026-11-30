"""`make-dataset`: processed tables -> data/datasets/<name>/ (docs/schema.md, decisions D19-D24).

    data/datasets/<name>/
    ├── config.yaml   the resolved config (chosen senators, dates, inputs, limits)
    ├── meta.json     code commit, input tables (SHA-256, rows, HF commit), counts, sizes
    ├── train.jsonl   one example per line: {id, messages, label, meta}
    ├── val.jsonl     only with val_start
    └── test.jsonl

One example = one senator on one roll call with a label (Yea/Nay). The model sees only
`messages`; `meta` is for evaluation and auditing.

Before an example is written, an audit that doesn't share code with the lookups checks
it against the tables: every context vote is earlier than the example's vote, every
bio version and speech is dated before the vote's date, the split matches the date,
the label matches the position, and the ID is new. Files are written into
`<name>.part/` and renamed at the end, so a failed check (CheckFailed) or any other
error leaves no dataset behind.
"""

from __future__ import annotations

import hashlib
import json
import logging
import random
import shutil
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow.parquet as pq
import yaml

from synth_senate.common.checks import CheckFailed
from synth_senate.common.config import REPO_ROOT, Settings
from synth_senate.datasets.config import LABEL_RULES, DatasetError, split_of
from synth_senate.datasets.context import History
from synth_senate.datasets.inputs import Base, ContextTables, load_base, load_context, table_path
from synth_senate.datasets.render import cut_text, render
from synth_senate.datasets.select import check_known, choose, parse_filter, senator_attributes

log = logging.getLogger(__name__)

SPLITS = ("train", "val", "test")
DRY_RUN_SAMPLE = 300  # examples rendered by --dry-run to estimate prompt sizes
MAX_LISTED = 25  # senators listed one by one in the report


def _none(value):
    """pandas missing values (NaN, NA) -> None."""
    return (
        None
        if value is None or (not isinstance(value, (list, tuple)) and pd.isna(value))
        else value
    )


def full_years(start: str | None, day: str) -> int | None:
    if not start:
        return None
    a, b = date.fromisoformat(start), date.fromisoformat(day)
    return b.year - a.year - ((b.month, b.day) < (a.month, a.day))


def example_rows(base: Base, cfg: dict) -> pd.DataFrame:
    """The chosen senators' labeled votes in [scope_start, test_end], with their split.

    With `max_train_per_senator` N >= 0, each senator keeps N random training examples
    (seeded by the seed and the senator, so adding senators doesn't change the others).
    Validation and test examples are never cut.
    """
    lab = base.labeled
    rows = lab[lab["bioguide_id"].isin(cfg["senators"]) & (lab["vote_date"] >= cfg["scope_start"])]
    rows = rows.copy()
    rows["split"] = [split_of(d, cfg) for d in rows["vote_date"]]
    cap = cfg["max_train_per_senator"]
    if cap >= 0:
        dropped: list = []
        train = rows[rows["split"] == "train"]
        for bid, index in train.groupby("bioguide_id").groups.items():
            index = list(index)
            if len(index) > cap:
                kept = set(random.Random(f"{cfg['seed']}:{bid}").sample(index, cap))
                dropped.extend(i for i in index if i not in kept)
        rows = rows.drop(index=dropped)
    return rows


def check_rows(cfg: dict, rows: pd.DataFrame, attrs: pd.DataFrame) -> None:
    counts = rows.groupby(["bioguide_id", "split"]).size().unstack(fill_value=0)
    counts = counts.reindex(index=cfg["senators"], columns=list(SPLITS), fill_value=0)
    if cfg["selection"]["mode"] == "ids":
        missing = counts[counts["test"] == 0]
        if len(missing):
            lines = []
            for bid in missing.index:
                if bid in attrs.index:
                    a = attrs.loc[bid]
                    lines.append(
                        f"{bid} ({a['name']}): {int(counts.loc[bid, 'train'])} train and 0 test "
                        f"examples (last vote {a['last_vote']})"
                    )
                else:
                    lines.append(f"{bid}: no votes in {cfg['scope_start']}..{cfg['test_end']}")
            raise DatasetError(
                f"no test examples (test window {cfg['cutoff']}..{cfg['test_end']}) for: "
                + "; ".join(lines)
            )
        for bid in counts.index[counts["train"] == 0]:
            log.warning("%s has no training examples (fine for prompting-only runs)", bid)
    if counts["test"].sum() == 0:
        raise DatasetError(f"no test examples in {cfg['cutoff']}..{cfg['test_end']}")
    if counts["train"].sum() == 0:
        log.warning("the dataset has no training examples")
    if cfg["val_start"] is not None and counts["val"].sum() == 0:
        log.warning("the validation window %s..%s has no examples", cfg["val_start"], cfg["cutoff"])


class Auditor:
    """Re-checks each example against the tables, independently of context.py."""

    def __init__(self, cfg: dict, base: Base, ctx: ContextTables):
        self.cfg = cfg
        lab = base.labeled[base.labeled["bioguide_id"].isin(cfg["senators"])]
        keys = lab["vote_id"] + ":" + lab["bioguide_id"]
        self.vote_time = dict(zip(keys, lab["vote_datetime_et"], strict=True))
        self.bios = set()
        if ctx.bios is not None:
            self.bios = set(zip(ctx.bios["bioguide_id"], ctx.bios["version_date"], strict=True))
        self.speeches = {}
        if ctx.speeches is not None:
            s = ctx.speeches
            self.speeches = dict(
                zip(
                    s["speech_id"],
                    zip(s["bioguide_id"], s["speech_date"], strict=True),
                    strict=True,
                )
            )
        self.rule = LABEL_RULES[cfg["label_rule"]]
        self.seen: set[str] = set()

    def fail(self, rec: dict, problem: str):
        raise CheckFailed(f"dataset {self.cfg['name']}: example {rec['id']}: {problem}")

    def check(self, rec: dict) -> None:
        cfg, m = self.cfg, rec["meta"]
        bid, t, day = m["bioguide_id"], m["vote_datetime_et"], m["vote_date"]
        if rec["id"] in self.seen:
            self.fail(rec, "duplicate ID")
        self.seen.add(rec["id"])
        if rec["id"] != f"{m['vote_id']}:{bid}":
            self.fail(rec, "ID doesn't match vote_id and bioguide_id")
        if not cfg["scope_start"] <= day <= cfg["test_end"]:
            self.fail(rec, f"vote date {day} outside {cfg['scope_start']}..{cfg['test_end']}")
        if split_of(day, cfg) != m["split"]:
            self.fail(rec, f"vote date {day} is not in the {m['split']} window")
        if self.rule.get(m["position"]) != rec["label"] or rec["messages"][-1] != {
            "role": "assistant",
            "content": rec["label"],
        }:
            self.fail(rec, f"label {rec['label']!r} doesn't match position {m['position']!r}")
        for vid in m["past_vote_ids"] + m["same_measure_vote_ids"]:
            when = self.vote_time.get(f"{vid}:{bid}")
            if when is None or not when < t:
                self.fail(rec, f"context vote {vid} ({when}) is not before {t}")
        if m["bio_version_date"] is not None:
            if (bid, m["bio_version_date"]) not in self.bios or not m["bio_version_date"] < day:
                self.fail(rec, f"bio version {m['bio_version_date']} is not before {day}")
        for sid in m["speech_ids"]:
            speaker, when = self.speeches.get(sid, (None, None))
            if speaker != bid or when is None or not when < day:
                self.fail(rec, f"speech {sid} ({speaker}, {when}) is not {bid}'s before {day}")


def records(base: Base, ctx: ContextTables, cfg: dict, rows: pd.DataFrame):
    """Yield one example record per row, senator by senator, oldest vote first."""
    lab_by_senator = dict(tuple(base.labeled.groupby("bioguide_id")))
    aff = base.affiliations
    bios = dict(tuple(ctx.bios.groupby("bioguide_id"))) if ctx.bios is not None else {}
    speeches = dict(tuple(ctx.speeches.groupby("bioguide_id"))) if ctx.speeches is not None else {}
    pv, b, sp = cfg["past_votes"], cfg["bios"], cfg["speeches"]

    for bid, group in rows.groupby("bioguide_id", sort=True):
        hist = History(
            bid,
            lab_by_senator[bid],
            aff[aff["bioguide_id"] == bid],
            bios.get(bid) if b["enabled"] else None,
            speeches.get(bid) if sp["enabled"] else None,
        )
        votes = hist.votes[
            ["vote_id", "vote_datetime_et", "question_text", "document_text", "label"]
        ]
        votes = [{k: _none(v) for k, v in r.items()} for r in votes.to_dict("records")]
        senator = base.senators.loc[bid]
        name, gender, birthday = (
            senator["full_name"],
            _none(senator["gender"]),
            _none(senator["birthday"]),
        )
        bio_cache: dict[int, str] = {}
        speech_cache: dict[int, str] = {}

        for r in group.sort_values(["vote_datetime_et", "vote_id"]).itertuples(index=False):
            day, when, measure = r.vote_date, r.vote_datetime_et, _none(r.measure_id)
            aff_now = hist.affiliation_on(day)
            same, recent = ([], [])
            if pv["enabled"]:
                same, recent = hist.past_votes(when, measure, pv["recent"], pv["same_measure"])
            bio = bio_row = None
            if b["enabled"]:
                bio_row = hist.bio_before(day)
                if bio_row is not None:
                    if bio_row not in bio_cache:
                        bio_cache[bio_row] = cut_text(hist.bios.at[bio_row, "text"], b["max_chars"])
                    if bio_cache[bio_row]:
                        bio = (hist.bios.at[bio_row, "version_date"], bio_cache[bio_row])
                    else:
                        bio_row = None
            speech_rows = []
            if sp["enabled"]:
                speech_rows = hist.speeches_before(day, sp["k"], sp["lookback_days"])
                for i in speech_rows:
                    if i not in speech_cache:
                        speech_cache[i] = cut_text(hist.speeches.at[i, "text"], sp["max_chars"])
            rollcall = {
                "vote_datetime_et": when,
                "question_text": r.question_text,
                "vote_title": _none(r.vote_title),
                "document_text": _none(r.document_text),
                "amendment_purpose": _none(r.amendment_purpose),
                "majority_requirement": r.majority_requirement,
            }
            inputs = {
                "name": name,
                "gender": gender,
                "age": full_years(birthday, day),
                **aff_now,
                "bio": bio,
                "speeches": [
                    (
                        hist.speeches.at[i, "speech_date"],
                        _none(hist.speeches.at[i, "title"]),
                        speech_cache[i],
                    )
                    for i in speech_rows
                ],
                "same_measure_votes": [votes[i] for i in same],
                "recent_votes": [votes[i] for i in recent],
                "rollcall": rollcall,
                "label": r.label,
            }
            messages = render(cfg, inputs)
            meta = {
                "split": r.split,
                "vote_id": r.vote_id,
                "congress": int(r.congress),
                "session": int(r.session),
                "roll_number": int(r.roll_number),
                "vote_datetime_et": when,
                "vote_date": day,
                "question": r.question,
                "measure_id": measure,
                "measure_type": _none(r.measure_type),
                "amendment_id": _none(r.amendment_id),
                "majority_requirement": r.majority_requirement,
                "bioguide_id": bid,
                "party": r.party,
                "caucus": r.caucus,
                "state": r.state,
                "gender": gender,
                "age": full_years(birthday, day),
                "years_in_senate": full_years(aff_now["senate_since"], day),
                "position": r.position,
                "caucus_yea": int(r.caucus_yea),
                "caucus_nay": int(r.caucus_nay),
                "caucus_majority": r.caucus_majority,
                "breaks_with_caucus": _none(r.breaks_with_caucus),
                "other_caucus_majority": r.other_caucus_majority,
                "party_line": bool(r.party_line),
                "yea_total": int(r.yea_total),
                "nay_total": int(r.nay_total),
                "margin": int(r.margin),
                "bio_version_date": bio[0] if bio else None,
                "bio_url": hist.bios.at[bio_row, "url"] if bio else None,
                "speech_ids": [hist.speeches.at[i, "speech_id"] for i in speech_rows],
                "past_vote_ids": [votes[i]["vote_id"] for i in recent],
                "same_measure_vote_ids": [votes[i]["vote_id"] for i in same],
                "prompt_chars": len(messages[0]["content"]) + len(messages[1]["content"]),
            }
            yield {"id": f"{r.vote_id}:{bid}", "messages": messages, "label": r.label, "meta": meta}


def sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def hf_commit(settings: Settings, rel: str, digest: str) -> str | None:
    """The HF commit a table came from, if `hf download --local-dir` fetched it and it
    hasn't been rebuilt since (the download record's SHA-256 still matches)."""
    record = settings.data_dir / ".cache" / "huggingface" / "download" / f"{rel}.metadata"
    if not record.exists():
        return None
    lines = record.read_text().splitlines()
    return lines[0].strip() if len(lines) >= 2 and lines[1].strip() == digest else None


def code_version() -> dict:
    try:

        def git(*args: str) -> str:
            return subprocess.run(
                ["git", *args], cwd=REPO_ROOT, capture_output=True, text=True, check=True
            ).stdout.strip()

        return {
            "commit": git("rev-parse", "HEAD"),
            "uncommitted_changes": bool(git("status", "--porcelain")),
        }
    except (OSError, subprocess.CalledProcessError):
        return {"commit": None, "uncommitted_changes": None}


def input_info(settings: Settings, tables: list[str]) -> dict:
    info = {}
    for table in tables:
        path = table_path(settings, table)
        rel = path.relative_to(settings.data_dir).as_posix()
        digest = sha256(path)
        info[rel] = {
            "sha256": digest,
            "rows": pq.ParquetFile(path).metadata.num_rows,
            "hf_commit": hf_commit(settings, rel, digest),
        }
    return info


class Stats:
    """Counts collected while examples are produced (for meta.json and the report)."""

    def __init__(self):
        self.prompt_chars: list[int] = []
        self.no_bio = self.no_speeches = self.no_past_votes = 0
        self.bytes = 0

    def add(self, rec: dict, line: str) -> None:
        m = rec["meta"]
        self.prompt_chars.append(m["prompt_chars"])
        self.no_bio += m["bio_version_date"] is None
        self.no_speeches += not m["speech_ids"]
        self.no_past_votes += not (m["past_vote_ids"] or m["same_measure_vote_ids"])
        self.bytes += len(line.encode())

    def summary(self, cfg: dict) -> dict:
        chars = np.array(self.prompt_chars or [0])
        missing = {}
        if cfg["bios"]["enabled"]:
            missing["bio"] = self.no_bio
        if cfg["speeches"]["enabled"]:
            missing["speeches"] = self.no_speeches
        if cfg["past_votes"]["enabled"]:
            missing["past_votes"] = self.no_past_votes
        return {
            "examples_without": missing,
            "prompt_chars": {
                "median": int(np.median(chars)),
                "p95": int(np.percentile(chars, 95)),
                "max": int(chars.max()),
            },
        }


def counts(rows: pd.DataFrame, cfg: dict) -> tuple[dict, dict]:
    per_split = {}
    for split in SPLITS:
        s = rows[rows["split"] == split]
        if split == "val" and cfg["val_start"] is None:
            continue
        breaks = s["breaks_with_caucus"]
        per_split[split] = {
            "examples": len(s),
            "senators": int(s["bioguide_id"].nunique()),
            "yea_share": round(float((s["label"] == "Yea").mean()), 4) if len(s) else None,
            "breaks_with_caucus": int(breaks[breaks.notna()].astype(bool).sum()),
        }
    table = rows.groupby(["bioguide_id", "split"]).size().unstack(fill_value=0)
    per_senator = {
        bid: {split: int(table.loc[bid].get(split, 0)) for split in SPLITS}
        for bid in sorted(table.index)
    }
    return per_split, per_senator


def report(
    cfg: dict, attrs: pd.DataFrame, rows: pd.DataFrame, summary: dict, sampled: bool
) -> None:
    per_split, per_senator = counts(rows, cfg)
    log.info(
        "%s: %d senator%s; train [%s, %s)%s, test [%s, %s]",
        cfg["name"],
        len(cfg["senators"]),
        "" if len(cfg["senators"]) == 1 else "s",
        cfg["scope_start"],
        cfg["val_start"] or cfg["cutoff"],
        f", val [{cfg['val_start']}, {cfg['cutoff']})" if cfg["val_start"] else "",
        cfg["cutoff"],
        cfg["test_end"],
    )
    for split, c in per_split.items():
        log.info(
            "  %-5s %8d examples, %3d senators, Yea %.1f%%, %d against caucus majority",
            split,
            c["examples"],
            c["senators"],
            100 * (c["yea_share"] or 0),
            c["breaks_with_caucus"],
        )
    if len(per_senator) <= MAX_LISTED:
        for bid, c in per_senator.items():
            name = attrs.loc[bid, "name"] if bid in attrs.index else ""
            log.info(
                "  %s %-28s train %5d  val %5d  test %5d",
                bid,
                name,
                c["train"],
                c["val"],
                c["test"],
            )
    pc = summary["prompt_chars"]
    note = f" (estimated from {DRY_RUN_SAMPLE} sampled examples)" if sampled else ""
    log.info(
        "  prompt characters: median %d, 95%% %d, max %d (about %d tokens at the median)%s",
        pc["median"],
        pc["p95"],
        pc["max"],
        pc["median"] // 4,
        note,
    )
    for what, n in summary["examples_without"].items():
        log.info("  examples without %s: %d", what.replace("_", " "), n)


def print_example(rec: dict) -> None:
    print(f"\n----- example {rec['id']} ({rec['meta']['split']}) -----")
    for msg in rec["messages"]:
        print(f"[{msg['role']}]\n{msg['content']}\n")


def make(
    settings: Settings, cfg: dict, *, dry_run: bool = False, overwrite: bool = False
) -> Path | None:
    """Build the dataset `cfg["name"]`; return its folder (None for a dry run)."""
    out = settings.data_dir / "datasets" / cfg["name"]
    if out.exists() and not overwrite and not dry_run:
        raise DatasetError(f"{out} already exists; add --overwrite to replace it")
    for text in cfg["selection"]["filters"]:
        parse_filter(text)  # fail on a bad filter before reading any data

    base = load_base(settings, cfg)  # also resolves cfg["test_end"]
    attrs = senator_attributes(base, cfg)
    if cfg["senators"] is None:
        cfg["senators"] = choose(cfg, attrs, base.senators)
    else:
        cfg["senators"] = sorted(set(cfg["senators"]))
        check_known(cfg["senators"], base.senators)
    rows = example_rows(base, cfg)
    check_rows(cfg, rows, attrs)
    last = rows["vote_date"].max()
    earlier_days = base.labeled.loc[base.labeled["vote_date"] < last, "vote_date"]
    needed = earlier_days.max() if len(earlier_days) else None
    ctx = load_context(settings, cfg, cfg["senators"], needed)
    auditor = Auditor(cfg, base, ctx)
    stats = Stats()

    if dry_run:
        n = min(DRY_RUN_SAMPLE, len(rows))
        sample = rows.loc[sorted(random.Random(cfg["seed"]).sample(list(rows.index), n))]
        shown = None
        for rec in records(base, ctx, cfg, sample):
            auditor.check(rec)
            stats.add(rec, json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n")
            if shown is None or (
                shown["meta"]["split"] != "test" and rec["meta"]["split"] == "test"
            ):
                shown = rec
        report(cfg, attrs, rows, stats.summary(cfg), sampled=True)
        size = stats.bytes / max(n, 1) * len(rows)
        log.info("  estimated size: %.0f MB; dry run, nothing written", size / 1e6)
        print(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))
        if shown is not None:
            print_example(shown)
        return None

    part = out.with_name(out.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    part.mkdir(parents=True)
    try:
        files = {split: (part / f"{split}.jsonl").open("w", encoding="utf-8") for split in SPLITS}
        try:
            for rec in records(base, ctx, cfg, rows):
                auditor.check(rec)
                line = json.dumps(rec, ensure_ascii=False, separators=(",", ":")) + "\n"
                files[rec["meta"]["split"]].write(line)
                stats.add(rec, line)
        finally:
            for f in files.values():
                f.close()
        if cfg["val_start"] is None:
            (part / "val.jsonl").unlink()
        summary = stats.summary(cfg)
        per_split, per_senator = counts(rows, cfg)
        meta = {
            "name": cfg["name"],
            "created_at": datetime.now(UTC).isoformat(timespec="seconds"),
            "code": code_version(),
            "inputs": input_info(settings, base.tables + ctx.tables),
            "counts": per_split,
            "per_senator": per_senator,
            **summary,
        }
        (part / "config.yaml").write_text(yaml.safe_dump(cfg, sort_keys=False, allow_unicode=True))
        (part / "meta.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False) + "\n")
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)
        raise
    if out.exists():
        shutil.rmtree(out)
    part.rename(out)

    report(cfg, attrs, rows, summary, sampled=False)
    shown = out if not out.is_relative_to(Path.cwd()) else out.relative_to(Path.cwd())
    log.info("  written to %s (%.0f MB)", shown, stats.bytes / 1e6)
    log.info(
        'upload: hf upload %s %s datasets/%s --type dataset --commit-message "datasets: %s"',
        settings.hf_repo,
        shown,
        cfg["name"],
        cfg["name"],
    )
    return out
