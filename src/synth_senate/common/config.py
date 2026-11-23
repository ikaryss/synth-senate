"""Project settings and the local data layout.

Settings come from `configs/project.yaml` (shared, committed) and `.env`
(personal, never committed). The local `data/` folder mirrors the Hugging Face
dataset repo, so `hf upload` / `hf download` map folders one to one:

    data/raw/{part}/{source}/...      original downloads + manifest.jsonl
    data/processed/{part}/*.parquet   schema tables (docs/schema.md)
    data/datasets/{name}/...          generated training/evaluation datasets
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import yaml
from dotenv import load_dotenv

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_CONFIG = REPO_ROOT / "configs" / "project.yaml"


@dataclass(frozen=True)
class Settings:
    data_dir: Path
    hf_repo: str
    scope_start: str  # ISO date
    congresses: tuple[int, int]  # inclusive range
    user_agent: str
    delay_seconds: float
    congress_api_key: str | None = None

    def raw_dir(self, part: str, source: str, *sub: str) -> Path:
        return self.data_dir.joinpath("raw", part, source, *sub)

    def processed_dir(self, part: str) -> Path:
        return self.data_dir / "processed" / part


def load_settings(config_path: Path = DEFAULT_CONFIG, data_dir: Path | None = None) -> Settings:
    """Read the project config and `.env`. `SYNTH_SENATE_DATA` overrides the data folder."""
    load_dotenv(REPO_ROOT / ".env")
    cfg = yaml.safe_load(Path(config_path).read_text())
    if data_dir is None:
        data_dir = Path(os.environ.get("SYNTH_SENATE_DATA", REPO_ROOT / "data"))
    first, last = cfg["congresses"]
    return Settings(
        data_dir=Path(data_dir),
        hf_repo=cfg["hf_repo"],
        scope_start=str(cfg["scope_start"]),
        congresses=(int(first), int(last)),
        user_agent=cfg["http"]["user_agent"],
        delay_seconds=float(cfg["http"]["delay_seconds"]),
        congress_api_key=os.environ.get("CONGRESS_API_KEY") or None,
    )
