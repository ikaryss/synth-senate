"""Command-line entry point: `uv run synth-senate <step> <part> [options]`.

    synth-senate collect senators
    synth-senate build senators
    synth-senate collect votes [--congress N] [--session S] [--force]
    synth-senate build votes
    synth-senate collect bios [--every year|quarter|month] [--dates YYYY-MM-DD ...]
    synth-senate build bios
    synth-senate collect speeches [--start YYYY-MM-DD] [--end YYYY-MM-DD]
    synth-senate build speeches
    synth-senate make-dataset --name NAME (--bioguide-id ID ... | --random N | --all) [...]

`collect` downloads source files into data/raw/, `build` turns them into the
tables in data/processed/, `make-dataset` turns the tables into a training and
evaluation dataset in data/datasets/<name>/. Uploading and downloading to/from
Hugging Face is done with the `hf` CLI (see README).
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path

from synth_senate.bios import build as bios_build
from synth_senate.bios import collect as bios_collect
from synth_senate.bios.parse import NoRevision
from synth_senate.common.checks import CheckFailed
from synth_senate.common.config import load_settings
from synth_senate.common.http import DownloadError
from synth_senate.common.ids import UnknownDocumentType
from synth_senate.datasets import build as datasets_build
from synth_senate.datasets import config as datasets_config
from synth_senate.senators import build as senators_build
from synth_senate.senators import collect as senators_collect
from synth_senate.speeches import build as speeches_build
from synth_senate.speeches import collect as speeches_collect
from synth_senate.votes import build as votes_build
from synth_senate.votes import collect as votes_collect


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="synth-senate", description=__doc__.split("\n")[0])
    steps = parser.add_subparsers(dest="step", required=True)

    collect = steps.add_parser("collect", help="download source files into data/raw/")
    collect_parts = collect.add_subparsers(dest="part", required=True)
    collect_parts.add_parser("senators", help="congress-legislators files")
    cv = collect_parts.add_parser("votes", help="senate.gov roll-call vote XML")
    cv.add_argument("--congress", type=int, help="only this Congress (default: config range)")
    cv.add_argument("--session", type=int, choices=[1, 2], help="only this session")
    cv.add_argument("--force", action="store_true", help="download vote files again")
    cb = collect_parts.add_parser("bios", help="dated Wikipedia versions (needs senators)")
    cb.add_argument(
        "--every",
        choices=["year", "quarter", "month"],
        help="snapshot spacing from scope_start (default: bios.version_every in config)",
    )
    cb.add_argument(
        "--dates",
        nargs="+",
        type=bios_collect.iso_date,
        metavar="YYYY-MM-DD",
        help="extra dates to collect (default: bios.version_dates in config)",
    )

    cs = collect_parts.add_parser("speeches", help="GovInfo Senate Record (needs rollcalls)")
    cs.add_argument("--start", help="inclusive ISO date (default: scope_start)")
    cs.add_argument("--end", help="inclusive ISO date (default: today)")

    build = steps.add_parser("build", help="build tables in data/processed/")
    build_parts = build.add_subparsers(dest="part", required=True)
    build_parts.add_parser("senators", help="senators + affiliations")
    build_parts.add_parser("votes", help="rollcalls + votes (needs senators)")
    build_parts.add_parser("bios", help="bios (needs senators)")
    build_parts.add_parser("speeches", help="speech turns (needs senators and rollcalls)")

    add_make_dataset(steps)

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is too much
    settings = load_settings()

    try:
        if args.step == "make-dataset":
            make_dataset(args, settings)
        elif (args.step, args.part) == ("collect", "senators"):
            senators_collect.collect(settings)
        elif (args.step, args.part) == ("collect", "votes"):
            votes_collect.collect(settings, args.congress, args.session, args.force)
        elif (args.step, args.part) == ("build", "senators"):
            senators_build.build(settings)
        elif (args.step, args.part) == ("build", "votes"):
            votes_build.build(settings)
        elif (args.step, args.part) == ("collect", "bios"):
            bios_collect.collect(settings, args.every, args.dates)
        elif (args.step, args.part) == ("build", "bios"):
            bios_build.build(settings)
        elif (args.step, args.part) == ("collect", "speeches"):
            speeches_collect.collect(settings, args.start, args.end)
        elif (args.step, args.part) == ("build", "speeches"):
            speeches_build.build(settings)
    except (
        CheckFailed,
        FileNotFoundError,
        DownloadError,
        UnknownDocumentType,
        bios_collect.BadConfig,
        NoRevision,
        datasets_config.DatasetError,
    ) as e:
        logging.error("%s", e)
        return 1
    return 0


MAKE_DATASET_HELP = """\
Turn the processed tables into a dataset in data/datasets/<name>/: config.yaml,
meta.json, train.jsonl, test.jsonl (and val.jsonl with --val-start). Train:
[scope_start, cutoff); validation: [val-start, cutoff); test: [cutoff, test-end].
Settings apply in this order: configs/project.yaml `datasets:` < --config < flags < --set.

examples:
  make-dataset --name S1-C001035 --bioguide-id C001035
  make-dataset --name A1-C001035 --bioguide-id C001035 --no-affiliations --no-bios --no-speeches
  make-dataset --name A3-C001035 --bioguide-id C001035 --drop affiliations.state
  make-dataset --name G3-D-118 --random 10 --seed 0 --filter caucus=D --filter congress=118
  make-dataset --name loyal --all --filter "break_rate<0.02" --dry-run

filters (README "Make a dataset"): party, caucus, state, congress, gender (= !=);
has_train, has_test (=true/false); n_train, n_test, break_rate (= != > >= < <=).
Several --filter flags must all hold; commas inside one mean any value (state=MI,OH).
Quote filters with < or > so the shell doesn't read them as redirection.
"""


def add_make_dataset(steps) -> None:
    md = steps.add_parser(
        "make-dataset",
        help="build a training/evaluation dataset in data/datasets/<name>/",
        description=MAKE_DATASET_HELP,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    md.add_argument("--name", required=True, help="dataset folder name (also on Hugging Face)")
    who = md.add_mutually_exclusive_group()
    who.add_argument(
        "--bioguide-id",
        "--bioguide_id",
        dest="bioguide_ids",
        nargs="+",
        metavar="ID",
        help="these senators (space- or comma-separated)",
    )
    who.add_argument("--random", type=int, metavar="N", help="N random senators from the pool")
    who.add_argument("--all", action="store_true", help="every senator in the pool")
    md.add_argument(
        "--filter",
        dest="filters",
        action="append",
        metavar="EXPR",
        help='narrow the pool for --random/--all, e.g. caucus=D, state=MI,OH, "break_rate>=0.1"',
    )
    md.add_argument("--seed", type=int, help="seed for --random and the training cap (default 0)")
    md.add_argument("--cutoff", metavar="DATE", help="first day of the test window")
    md.add_argument("--val-start", metavar="DATE", help="first day of the validation window")
    md.add_argument("--test-end", metavar="DATE", help="last day of the test window")
    for block in datasets_config.BLOCKS:
        flag = block.replace("_", "-")
        md.add_argument(f"--no-{flag}", action="store_true", help=f"leave out the {flag} block")
    md.add_argument(
        "--drop",
        action="append",
        default=[],
        metavar="BLOCK.FIELD",
        help="leave out one field, e.g. affiliations.state",
    )
    md.add_argument(
        "--max-train-per-senator",
        type=int,
        metavar="N",
        help="keep N random training examples per senator (-1: all)",
    )
    md.add_argument(
        "--set",
        dest="sets",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="any config value, e.g. bios.max_chars=1000 (-1 = no limit)",
    )
    md.add_argument(
        "--config", type=Path, help="start from this config file (e.g. a saved config.yaml)"
    )
    md.add_argument(
        "--dry-run", action="store_true", help="print counts and one example; write nothing"
    )
    md.add_argument("--overwrite", action="store_true", help="replace an existing dataset folder")


def make_dataset(args, settings) -> None:
    overrides = []
    for key, value in (
        ("cutoff", args.cutoff),
        ("val_start", args.val_start),
        ("test_end", args.test_end),
        ("seed", args.seed),
        ("max_train_per_senator", args.max_train_per_senator),
    ):
        if value is not None:
            overrides.append((key, value))
    for block in datasets_config.BLOCKS:
        if getattr(args, f"no_{block}"):
            overrides.append((f"{block}.enabled", False))
    overrides += [(datasets_config.drop_key(field), False) for field in args.drop]
    cfg = datasets_config.resolve(
        settings,
        args.name,
        config_file=args.config,
        bioguide_ids=args.bioguide_ids,
        random_n=args.random,
        all_senators=args.all,
        filters=args.filters,
        overrides=overrides,
        sets=args.sets,
    )
    datasets_build.make(settings, cfg, dry_run=args.dry_run, overwrite=args.overwrite)


if __name__ == "__main__":
    sys.exit(main())
