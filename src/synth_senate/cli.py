"""Command-line entry point: `uv run synth-senate <step> <part> [options]`.

    synth-senate collect senators
    synth-senate build senators
    synth-senate collect votes [--congress N] [--session S] [--force]
    synth-senate build votes
    synth-senate collect bios [--every year|quarter|month] [--dates YYYY-MM-DD ...]
    synth-senate build bios
    synth-senate collect speeches [--start YYYY-MM-DD] [--end YYYY-MM-DD]
    synth-senate build speeches

`collect` downloads source files into data/raw/, `build` turns them into the
tables in data/processed/. Uploading and downloading to/from Hugging Face is done
with the `hf` CLI (see README).
"""

from __future__ import annotations

import argparse
import logging
import sys

from synth_senate.bios import build as bios_build
from synth_senate.bios import collect as bios_collect
from synth_senate.bios.parse import NoRevision
from synth_senate.common.checks import CheckFailed
from synth_senate.common.config import load_settings
from synth_senate.common.http import DownloadError
from synth_senate.common.ids import UnknownDocumentType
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

    cs = collect_parts.add_parser("speeches", help="GovInfo Senate Record sources")
    cs.add_argument("--start", help="inclusive ISO date (default: scope_start)")
    cs.add_argument("--end", help="inclusive ISO date (default: today)")

    build = steps.add_parser("build", help="build tables in data/processed/")
    build_parts = build.add_subparsers(dest="part", required=True)
    build_parts.add_parser("senators", help="senators + affiliations")
    build_parts.add_parser("votes", help="rollcalls + votes (needs senators)")
    build_parts.add_parser("bios", help="bios (needs senators)")
    build_parts.add_parser(
        "speeches", help="speech turns (needs senators and rollcalls; discards source cache)"
    )

    args = parser.parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    logging.getLogger("httpx").setLevel(logging.WARNING)  # one line per request is too much
    settings = load_settings()

    try:
        if (args.step, args.part) == ("collect", "senators"):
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
    ) as e:
        logging.error("%s", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
