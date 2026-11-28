import json
from pathlib import Path

import pytest

from adsarchiver.config import load_config

ROOT = Path(__file__).resolve().parent.parent
FIX = Path(__file__).resolve().parent / "fixtures"


@pytest.fixture(scope="session")
def cfg():
    return load_config(ROOT / "config.yaml")


@pytest.fixture
def items():
    return json.loads((FIX / "sample_items.json").read_text())


@pytest.fixture(scope="session")
def nov27_pages():
    return json.loads((FIX / "nov27_pages.json").read_text())
