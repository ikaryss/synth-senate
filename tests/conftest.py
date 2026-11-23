from pathlib import Path

import pytest

from synth_senate.common.config import Settings

FIXTURES = Path(__file__).parent / "fixtures"


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Settings that write into a temporary data folder (never the real data/)."""
    return Settings(
        data_dir=tmp_path / "data",
        hf_repo="test/test",
        scope_start="2013-01-03",
        congresses=(118, 118),
        user_agent="synth-senate-tests",
        delay_seconds=0.0,
    )
