from __future__ import annotations

import pandas as pd
import pytest

import data


def test_read_kline_deduplicates_dates_keep_last(tmp_path) -> None:
    path = tmp_path / "000001.csv"
    pd.DataFrame(
        [
            {"date": "2025-01-02", "open": 10, "high": 11, "low": 9, "close": 10, "volume": 1, "amount": 1},
            {"date": "2025-01-02", "open": 20, "high": 21, "low": 19, "close": 20, "volume": 2, "amount": 2},
        ]
    ).to_csv(path, index=False)

    frame = data._read_kline_csv(str(path))

    assert len(frame) == 1
    assert frame.iloc[0]["close"] == 20


def test_trading_calendar_rejects_missing_benchmark() -> None:
    with pytest.raises(ValueError, match="no benchmark data"):
        data.trading_calendar({})
