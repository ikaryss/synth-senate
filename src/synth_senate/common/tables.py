"""Write and read processed tables with a fixed schema (docs/schema.md).

Each table is one Parquet file with exactly the declared columns, in order, with
the declared types. File names are fixed, so re-building overwrites the same file
and `hf upload` replaces it instead of adding new files.
"""

from __future__ import annotations

from pathlib import Path

import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq


def write_table(df: pd.DataFrame, schema: pa.Schema, path: Path) -> Path:
    """Write `df` to `path`, failing if columns are missing or types don't fit."""
    missing = [name for name in schema.names if name not in df.columns]
    if missing:
        raise ValueError(f"{path.name}: missing columns {missing}")
    table = pa.Table.from_pandas(df[schema.names], schema=schema, preserve_index=False)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".parquet.part")
    pq.write_table(table, tmp)
    tmp.replace(path)
    return path


def read_table(path: Path) -> pd.DataFrame:
    """Read a processed table; strings stay strings and missing values are None/NaN."""
    return pq.read_table(path).to_pandas()
