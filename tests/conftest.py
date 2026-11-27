from __future__ import annotations

import copy
from pathlib import Path

import pytest
import yaml

from people_counter.config import AppConfig

ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def raw_config() -> dict:
    with (ROOT / "config.yaml").open(encoding="utf-8") as f:
        return yaml.safe_load(f)


@pytest.fixture
def make_config(raw_config, tmp_path):
    """Build an AppConfig from config.yaml with overrides; data goes to tmp_path, models stay shared."""

    def _make(**overrides) -> AppConfig:
        raw = copy.deepcopy(raw_config)
        for dotted, value in overrides.items():
            node = raw
            *parents, leaf = dotted.split("__")
            for p in parents:
                node = node[p]
            node[leaf] = value
        raw["storage"]["db_path"] = str(tmp_path / "test.db")
        raw["server"]["data_dir"] = str(tmp_path / "data")
        raw["debug"]["save_dir"] = str(tmp_path / "debug")
        raw["base_dir"] = ROOT
        return AppConfig.model_validate(raw)

    return _make
