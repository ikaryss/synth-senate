"""Dataset configs for `make-dataset` (decisions.md D19).

A config is a nested dict. Values are applied in this order, each overriding the one
before:

1. the `datasets:` section of configs/project.yaml (plus its `scope_start`);
2. a YAML file given with `--config`, e.g. a saved data/datasets/<name>/config.yaml;
3. the dedicated command-line flags (`--cutoff`, `--no-bios`, `--drop affiliations.state`, ...);
4. `--set key=value`.

Unknown keys and wrong types fail. The build fills in the chosen senators and the
resolved `test_end`, and saves the result next to the dataset, so `--config` with that
file rebuilds the same dataset.

Limits (`*.max_chars`, `speeches.k`, `past_votes.recent`, ...): -1 = no limit, 0 = none.
"""

from __future__ import annotations

import copy
import difflib
import re
from datetime import date
from pathlib import Path
from typing import Any

import yaml

from synth_senate.common.config import DEFAULT_CONFIG, Settings


class DatasetError(ValueError):
    """A problem with what was asked for (config, flags, chosen senators)."""


# Published position -> label. Positions not listed are not examples (D8).
LABEL_RULES = {
    "yea_nay": {"Yea": "Yea", "Guilty": "Yea", "Nay": "Nay", "Not Guilty": "Nay"},
}
TEMPLATES = ("persona_v1",)  # implemented in render.py
BLOCKS = ("senator", "affiliations", "bios", "speeches", "past_votes")

# Every key that a config file or `--set` may change, with its kind.
#   date / date?  ISO date (date? may be null)
#   bool, int     plain values
#   limit         int >= -1 (-1 = no limit, 0 = none)
#   count         int >= 0
#   a tuple       one of these strings
KEYS: dict[str, Any] = {
    "scope_start": "date",
    "cutoff": "date",
    "val_start": "date?",
    "test_end": "date?",
    "seed": "int",
    "max_train_per_senator": "limit",
    "label_rule": tuple(LABEL_RULES),
    "template": TEMPLATES,
    "senator.enabled": "bool",
    "senator.name": "bool",
    "senator.gender": "bool",
    "senator.age": "bool",
    "affiliations.enabled": "bool",
    "affiliations.party": "bool",
    "affiliations.caucus": "bool",
    "affiliations.state": "bool",
    "affiliations.senate_since": "bool",
    "bios.enabled": "bool",
    "bios.max_chars": "limit",
    "speeches.enabled": "bool",
    "speeches.k": "limit",
    "speeches.min_chars": "count",
    "speeches.max_chars": "limit",
    "speeches.lookback_days": "limit",
    "past_votes.enabled": "bool",
    "past_votes.recent": "limit",
    "past_votes.same_measure": "limit",
}
# Fields that `--drop block.field` can switch off.
DROPPABLE = tuple(
    k for k, kind in KEYS.items() if kind == "bool" and "." in k and not k.endswith(".enabled")
)
SELECTION_MODES = ("ids", "random", "all")
# Keys that change who is in the pool (or who --random picks): changing one of them on a
# saved config means choosing the senators again.
POOL_KEYS = ("scope_start", "cutoff", "val_start", "test_end", "seed")
NAME_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*$")
BIOGUIDE_RE = re.compile(r"^[A-Z]\d{6}$")
DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _unknown(key: str, known) -> DatasetError:
    close = difflib.get_close_matches(key, list(known), n=1)
    hint = f" (did you mean {close[0]!r}?)" if close else ""
    return DatasetError(f"unknown config key {key!r}{hint}")


def _check_value(key: str, value: Any) -> Any:
    """Return `value` in its stored form, or fail if it doesn't fit the key's kind."""
    kind = KEYS[key]
    if isinstance(value, date):  # YAML reads unquoted 2024-01-01 as a date
        value = value.isoformat()
    if kind in ("date", "date?"):
        if value is None and kind == "date?":
            return None
        if isinstance(value, str) and DATE_RE.match(value):
            try:
                date.fromisoformat(value)
                return value
            except ValueError:
                pass
        raise DatasetError(f"{key} must be a date YYYY-MM-DD, not {value!r}")
    if kind == "bool":
        if isinstance(value, bool):
            return value
        raise DatasetError(f"{key} must be true or false, not {value!r}")
    if kind in ("int", "limit", "count"):
        if not isinstance(value, int) or isinstance(value, bool):
            raise DatasetError(f"{key} must be a whole number, not {value!r}")
        if kind == "limit" and value < -1:
            raise DatasetError(f"{key} must be -1 (no limit), 0 or more, not {value}")
        if kind == "count" and value < 0:
            raise DatasetError(f"{key} must be 0 or more, not {value}")
        return value
    if value not in kind:
        raise DatasetError(f"{key} must be one of {list(kind)}, not {value!r}")
    return value


def set_value(cfg: dict, key: str, value: Any) -> None:
    """Set one key (dotted for blocks, e.g. `bios.max_chars`) after checking it."""
    if key not in KEYS:
        raise _unknown(key, KEYS)
    value = _check_value(key, value)
    if "." in key:
        block, field = key.split(".", 1)
        cfg[block][field] = value
    else:
        cfg[key] = value


def parse_assignment(text: str) -> tuple[str, Any]:
    """`bios.max_chars=1000` -> ("bios.max_chars", 1000). The value is read as YAML."""
    key, sep, raw = text.partition("=")
    if not sep or not key.strip():
        raise DatasetError(f"--set needs KEY=VALUE, not {text!r}")
    try:
        value = yaml.safe_load(raw) if raw.strip() else None
    except (yaml.YAMLError, ValueError) as e:  # ValueError: e.g. a date like 2024-13-01
        raise DatasetError(f"--set {text!r}: can't read the value ({e})") from e
    return key.strip(), value


def _flatten(d: dict, prefix: str = "") -> dict[str, Any]:
    out = {}
    for k, v in d.items():
        if isinstance(v, dict) and k in BLOCKS:
            out.update(_flatten(v, f"{k}."))
        else:
            out[prefix + k] = v
    return out


def defaults(settings: Settings, project_config: Path = DEFAULT_CONFIG) -> dict:
    """The starting config: `datasets:` in configs/project.yaml plus `scope_start`."""
    project = yaml.safe_load(Path(project_config).read_text())
    section = project.get("datasets")
    if not isinstance(section, dict):
        raise DatasetError(f"{project_config}: no `datasets:` section")
    cfg: dict[str, Any] = {
        "name": None,
        "scope_start": settings.scope_start,
        "cutoff": None,
        "val_start": None,
        "test_end": None,
        "seed": None,
        "max_train_per_senator": None,
        "label_rule": None,
        "template": None,
        "selection": {"mode": None, "bioguide_ids": None, "n": None, "filters": []},
        "senators": None,
    }
    cfg.update({block: {} for block in BLOCKS})
    flat = _flatten(section)
    missing = [k for k in KEYS if k != "scope_start" and k not in flat]
    if missing:
        raise DatasetError(f"{project_config}: `datasets:` is missing {missing}")
    for key, value in flat.items():
        set_value(cfg, key, value)
    return cfg


def apply_file(cfg: dict, path: Path) -> None:
    """Apply a YAML config file (same layout as a saved config.yaml)."""
    try:
        data = yaml.safe_load(Path(path).read_text()) or {}
    except (yaml.YAMLError, ValueError) as e:
        raise DatasetError(f"{path}: can't read the config ({e})") from e
    if not isinstance(data, dict):
        raise DatasetError(f"{path}: expected a mapping of config keys")
    for key, value in data.items():
        if key == "name":
            cfg["name"] = value
        elif key == "selection":
            if not isinstance(value, dict) or set(value) - set(cfg["selection"]):
                raise DatasetError(f"{path}: selection must have only {list(cfg['selection'])}")
            cfg["selection"].update(value)
            cfg["selection"]["filters"] = list(cfg["selection"].get("filters") or [])
        elif key == "senators":
            cfg["senators"] = list(value) if value is not None else None
        elif key in BLOCKS:
            if not isinstance(value, dict):
                raise DatasetError(f"{path}: {key} must be a mapping")
            for field, v in value.items():
                set_value(cfg, f"{key}.{field}", v)
        else:
            set_value(cfg, key, value)


def apply_selection(
    cfg: dict,
    bioguide_ids: list[str] | None = None,
    random_n: int | None = None,
    all_senators: bool = False,
    filters: list[str] | None = None,
) -> None:
    """Apply the selection flags. Any of them replaces a saved list of senators."""
    sel = cfg["selection"]
    if bioguide_ids:
        ids = [i.strip() for item in bioguide_ids for i in item.split(",") if i.strip()]
        sel.update(mode="ids", bioguide_ids=ids, n=None)
        if filters is None:
            sel["filters"] = []  # filters from a config file don't apply to listed IDs
    elif random_n is not None:
        sel.update(mode="random", bioguide_ids=None, n=random_n)
    elif all_senators:
        sel.update(mode="all", bioguide_ids=None, n=None)
    if filters is not None:
        sel["filters"] = list(filters)
    if bioguide_ids or random_n is not None or all_senators or filters is not None:
        cfg["senators"] = None


def drop_key(field: str) -> str:
    """Check a `--drop block.field` argument and return its config key."""
    if field not in DROPPABLE:
        raise DatasetError(f"--drop takes one of {list(DROPPABLE)}, not {field!r}")
    return field


def validate(cfg: dict) -> None:
    """Checks that need the whole config (run after every override is applied)."""
    name = cfg["name"]
    if not name or not NAME_RE.match(str(name)) or str(name).endswith(".part"):
        raise DatasetError(
            f"dataset name {name!r}: use letters, digits, '.', '_' or '-' (it is a folder "
            "name) and don't end it with .part (used while writing)"
        )
    if not cfg["scope_start"] < cfg["cutoff"]:
        raise DatasetError(f"cutoff {cfg['cutoff']} must be after scope_start {cfg['scope_start']}")
    val = cfg["val_start"]
    if val is not None and not cfg["scope_start"] < val < cfg["cutoff"]:
        raise DatasetError(f"val_start {val} must be between scope_start and cutoff")
    if cfg["test_end"] is not None and cfg["test_end"] < cfg["cutoff"]:
        raise DatasetError(f"test_end {cfg['test_end']} is before the cutoff {cfg['cutoff']}")

    sel = cfg["selection"]
    if cfg["senators"] is not None:
        bad = [i for i in cfg["senators"] if not isinstance(i, str) or not BIOGUIDE_RE.match(i)]
        if bad or not cfg["senators"]:
            raise DatasetError(f"senators must be a non-empty list of bioguide IDs; bad: {bad}")
    if sel["mode"] not in SELECTION_MODES:
        raise DatasetError("choose senators with --bioguide-id, --random N or --all")
    if sel["mode"] == "ids":
        ids = sel["bioguide_ids"] or []
        bad = [i for i in ids if not BIOGUIDE_RE.match(i)]
        if not ids or bad:
            raise DatasetError(f"--bioguide-id needs IDs like C001035; bad: {bad}")
        if sel["filters"]:
            raise DatasetError("--filter works only with --random or --all")
    if sel["mode"] == "random" and (not isinstance(sel["n"], int) or sel["n"] < 1):
        raise DatasetError(f"--random needs a number of senators >= 1, not {sel['n']!r}")


def resolve(
    settings: Settings,
    name: str,
    *,
    config_file: Path | None = None,
    bioguide_ids: list[str] | None = None,
    random_n: int | None = None,
    all_senators: bool = False,
    filters: list[str] | None = None,
    overrides: list[tuple[str, Any]] = (),
    sets: list[str] = (),
    project_config: Path = DEFAULT_CONFIG,
) -> dict:
    """Build the config in the documented order and check it."""
    cfg = defaults(settings, project_config)
    if config_file is not None:
        apply_file(cfg, config_file)
    cfg["name"] = name
    apply_selection(cfg, bioguide_ids, random_n, all_senators, filters)
    before = {key: cfg[key] for key in POOL_KEYS}
    for key, value in overrides:
        set_value(cfg, key, value)
    for text in sets:
        set_value(cfg, *parse_assignment(text))
    if cfg["selection"]["mode"] in ("random", "all"):
        changed = [key for key in POOL_KEYS if cfg[key] != before[key]]
        if changed and not (changed == ["seed"] and cfg["selection"]["mode"] == "all"):
            cfg["senators"] = None  # new dates or seed: choose the group again
    validate(cfg)
    return copy.deepcopy(cfg)


def train_end(cfg: dict) -> str:
    """Exclusive end of the training window: val_start if there is one, else cutoff."""
    return cfg["val_start"] or cfg["cutoff"]


def split_of(vote_date: str, cfg: dict) -> str:
    if vote_date >= cfg["cutoff"]:
        return "test"
    if cfg["val_start"] is not None and vote_date >= cfg["val_start"]:
        return "val"
    return "train"
