from __future__ import annotations

import pytest

import config
import run


def test_oos_guard_rejects_consumed_period(tmp_path, monkeypatch) -> None:
    sentinel = tmp_path / "EXECUTED.json"
    sentinel.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(config, "OOS_EXECUTED_SENTINEL", str(sentinel))

    with pytest.raises(SystemExit, match="already been consumed"):
        run._assert_oos_available()
