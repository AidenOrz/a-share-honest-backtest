from __future__ import annotations

import pandas as pd
import pytest

import config
import engine


def _bars(rows: list[dict]) -> pd.DataFrame:
    frame = pd.DataFrame(rows)
    frame["date"] = pd.to_datetime(frame["date"])
    defaults = {
        "volume": 1_000_000,
        "amount": 10_000_000,
        "ema_20": 0.0,
        "ema_60": 0.0,
        "one_word_up": False,
        "one_word_down": False,
    }
    for column, value in defaults.items():
        if column not in frame:
            frame[column] = value
    return frame


def _signal(date: str, code: str, close: float = 10.0) -> dict:
    return {
        "date": date,
        "code": code,
        "name": code,
        "signal": "S级",
        "score": 90,
        "close": close,
        "stop_loss": close * 0.9,
    }


def test_regime_filter_uses_signal_day_close() -> None:
    signal_day = pd.Timestamp("2025-01-02")
    entry_day = pd.Timestamp("2025-01-03")
    cache = {
        "000001": {
            "name": "样本",
            "df": _bars(
                [
                    {"date": signal_day, "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 1.0},
                    {"date": entry_day, "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 1.0},
                ]
            ),
        }
    }

    result = engine.run_backtest(
        "C",
        pd.DataFrame([_signal("2025-01-02", "000001")]),
        cache,
        [signal_day, entry_day],
        verbose=False,
        regime_ok={signal_day},
    )

    assert len(result["trades"]) == 1


def test_entry_stop_uses_signal_day_atr() -> None:
    signal_day = pd.Timestamp("2025-01-02")
    entry_day = pd.Timestamp("2025-01-03")
    cache = {
        "000001": {
            "name": "样本",
            "df": _bars(
                [
                    {"date": signal_day, "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 1.0},
                    {"date": entry_day, "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.1},
                ]
            ),
        }
    }

    result = engine.run_backtest(
        "C",
        pd.DataFrame([_signal("2025-01-02", "000001")]),
        cache,
        [signal_day, entry_day],
        verbose=False,
    )

    assert len(result["trades"]) == 1
    assert result["trades"][0]["R"] == pytest.approx(1.5)


def test_position_sizing_uses_entry_open_not_entry_close() -> None:
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"])
    cache = {
        "000001": {
            "name": "先持仓",
            "df": _bars(
                [
                    {"date": dates[0], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                    {"date": dates[1], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                    {"date": dates[2], "open": 10, "high": 100, "low": 9.8, "close": 100, "atr": 0.4},
                ]
            ),
        },
        "000002": {
            "name": "后入场",
            "df": _bars(
                [
                    {"date": dates[1], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                    {"date": dates[2], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                ]
            ),
        },
    }
    signals = pd.DataFrame(
        [
            _signal("2025-01-02", "000001"),
            _signal("2025-01-03", "000002"),
        ]
    )

    result = engine.run_backtest("C", signals, cache, list(dates), verbose=False)
    second_trade = next(trade for trade in result["trades"] if trade["code"] == "000002")

    assert second_trade["shares"] == 3300


def test_suspension_carries_last_close_and_does_not_fake_terminal_sale() -> None:
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"])
    cache = {
        "000001": {
            "name": "停牌样本",
            "df": _bars(
                [
                    {"date": dates[0], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                    {"date": dates[1], "open": 10, "high": 12, "low": 9.8, "close": 12, "atr": 0.4},
                ]
            ),
        }
    }

    result = engine.run_backtest(
        "C",
        pd.DataFrame([_signal("2025-01-02", "000001")]),
        cache,
        list(dates),
        verbose=False,
    )

    assert result["trades"] == []
    assert len(result["open_positions"]) == 1
    assert result["open_positions"][0]["mark_price"] == 12
    assert result["equity_curve"][-1][1] == result["final_equity"]


def test_terminal_liquidation_cost_is_in_final_equity(monkeypatch) -> None:
    monkeypatch.setattr(config, "COMMISSION_RATE", 0.001)
    monkeypatch.setattr(config, "STAMP_TAX_RATE", 0.001)
    monkeypatch.setattr(config, "SLIPPAGE_RATE", 0.001)
    dates = pd.to_datetime(["2025-01-02", "2025-01-03"])
    cache = {
        "000001": {
            "name": "费用样本",
            "df": _bars(
                [
                    {"date": dates[0], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                    {"date": dates[1], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                ]
            ),
        }
    }

    result = engine.run_backtest(
        "C",
        pd.DataFrame([_signal("2025-01-02", "000001")]),
        cache,
        list(dates),
        verbose=False,
    )

    assert result["open_positions"] == []
    assert result["equity_curve"][-1][1] == pytest.approx(result["final_cash"])
    assert result["final_equity"] == pytest.approx(result["final_cash"])
    assert result["final_cash"] < config.INITIAL_CAPITAL


def test_gap_filter_uses_raw_open_before_slippage(monkeypatch) -> None:
    monkeypatch.setattr(config, "SLIPPAGE_RATE", 0.0015)
    dates = pd.to_datetime(["2025-01-02", "2025-01-03"])
    open_price = 10 * 1.0299
    cache = {
        "000001": {
            "name": "边界样本",
            "df": _bars(
                [
                    {"date": dates[0], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4},
                    {"date": dates[1], "open": open_price, "high": 10.5, "low": 10.0, "close": 10.3, "atr": 0.4},
                ]
            ),
        }
    }

    result = engine.run_backtest(
        "C",
        pd.DataFrame([_signal("2025-01-02", "000001")]),
        cache,
        list(dates),
        verbose=False,
    )

    assert len(result["trades"]) == 1
