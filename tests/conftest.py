from __future__ import annotations

import sys
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import config


@pytest.fixture(autouse=True)
def stable_engine_config(monkeypatch):
    monkeypatch.setattr(config, "INITIAL_CAPITAL", 100_000)
    monkeypatch.setattr(config, "TRADEABLE_GRADES", ["S级"])
    monkeypatch.setattr(config, "MAX_POSITIONS", 10)
    monkeypatch.setattr(config, "RISK_PER_TRADE", 0.02)
    monkeypatch.setattr(config, "MAX_POS_WEIGHT", 1.0)
    monkeypatch.setattr(config, "MIN_STOP_PCT", 0.04)
    monkeypatch.setattr(config, "MAX_STOP_PCT", 0.20)
    monkeypatch.setattr(config, "MIN_STOP_ATR_MULT", 1.5)
    monkeypatch.setattr(config, "EQUAL_WEIGHT_AMOUNT", 0)
    monkeypatch.setattr(config, "ENTRY_MAX_GAP", 0.095)
    monkeypatch.setattr(config, "ENTRY_MIN_OPEN", -0.03)
    monkeypatch.setattr(config, "ENTRY_MAX_GAP_FILTER", 0.03)
    monkeypatch.setattr(config, "COMMISSION_RATE", 0.0)
    monkeypatch.setattr(config, "COMMISSION_MIN", 0.0)
    monkeypatch.setattr(config, "STAMP_TAX_RATE", 0.0)
    monkeypatch.setattr(config, "SLIPPAGE_RATE", 0.0)
    monkeypatch.setattr(config, "TIME_EXIT_DAYS", 20)
    monkeypatch.setattr(config, "TRADEABLE_PHASE_TAGS", [])
    monkeypatch.setattr(config, "TRADEABLE_VOLUME_TAGS", [])
