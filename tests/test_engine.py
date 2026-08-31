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


def _replacement_scenario() -> tuple[pd.DatetimeIndex, dict, pd.DataFrame]:
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"])
    cache = {
        "000001": {
            "name": "旧持仓",
            "df": _bars(
                [
                    {"date": dates[0], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.5},
                    {"date": dates[1], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.5},
                    {
                        "date": dates[2],
                        "open": 10,
                        "high": 10.1,
                        "low": 8.9,
                        "close": 9,
                        "atr": 0.5,
                        "ema_60": 9.5,
                    },
                ]
            ),
        },
        "000002": {
            "name": "新信号",
            "df": _bars(
                [
                    {"date": dates[1], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.5},
                    {"date": dates[2], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.5},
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
    return dates, cache, signals


def test_same_day_exit_does_not_release_opening_slot(monkeypatch) -> None:
    monkeypatch.setattr(config, "MAX_POSITIONS", 1)
    dates, cache, signals = _replacement_scenario()

    result = engine.run_backtest("C", signals, cache, list(dates), verbose=False)

    assert [trade["code"] for trade in result["trades"]] == ["000001"]
    assert result["risk_states"][-1]["entries"] == 0


def test_same_day_exit_proceeds_cannot_fund_opening_entry(monkeypatch) -> None:
    monkeypatch.setattr(config, "MAX_POSITIONS", 2)
    monkeypatch.setattr(config, "EQUAL_WEIGHT_AMOUNT", 99_000)
    dates, cache, signals = _replacement_scenario()

    result = engine.run_backtest("C", signals, cache, list(dates), verbose=False)

    assert [trade["code"] for trade in result["trades"]] == ["000001"]
    assert result["risk_states"][-1]["entries"] == 0


def test_risk_callback_receives_only_previous_close_state() -> None:
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06"])
    cache = {
        "000001": {
            "name": "风险上下文",
            "df": _bars(
                [
                    {"date": dates[0], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.5},
                    {"date": dates[1], "open": 10, "high": 12.2, "low": 9.8, "close": 12, "atr": 0.5},
                    {"date": dates[2], "open": 12, "high": 12.2, "low": 11.8, "close": 12, "atr": 0.5},
                ]
            ),
        }
    }
    contexts = []

    result = engine.run_backtest(
        "C",
        pd.DataFrame([_signal("2025-01-02", "000001")]),
        cache,
        list(dates),
        verbose=False,
        risk_multiplier_fn=lambda context: contexts.append(context) or 1.0,
    )

    assert len(contexts) == len(dates)
    assert contexts[0].previous_equity == config.INITIAL_CAPITAL
    assert contexts[2].previous_equity == pytest.approx(result["risk_states"][1]["closing_equity"])
    assert contexts[2].previous_peak >= contexts[2].previous_equity


def test_explicit_atr_multiplier_does_not_mutate_config() -> None:
    signal_day = pd.Timestamp("2025-01-02")
    entry_day = pd.Timestamp("2025-01-03")
    cache = {
        "000001": {
            "name": "ATR参数",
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
        stop_atr_multiplier=2.0,
    )

    assert result["trades"][0]["R"] == pytest.approx(2.0)
    assert config.MIN_STOP_ATR_MULT == 1.5
    assert result["engine_semantics_version"] == "2.1"


@pytest.mark.parametrize("value", [float("nan"), float("inf"), -0.1])
def test_invalid_risk_multiplier_is_rejected(value: float) -> None:
    with pytest.raises(ValueError, match="finite non-negative"):
        engine.run_backtest(
            "C",
            pd.DataFrame(columns=["date", "code", "signal"]),
            {},
            [pd.Timestamp("2025-01-02")],
            verbose=False,
            risk_multiplier_fn=lambda _context: value,
        )


def test_entry_day_close_counts_toward_highest_close() -> None:
    """入场日收盘价必须计入 highest_close, 否则策略B移动止盈线被低估。

    信号日ATR=0.4 → stop=9.415, R=0.6, r1=10.615。入场日收盘11.0应成为最高收盘。
    次日(01-06) high=10.7>=r1 触发保本, trail=max(ema20=9.0, 11.0-2.5*0.4)=10.0,
    close=9.5<=10.0 触发移动止盈。旧代码漏记入场日收盘, highest=fill=10.015,
    trail=max(9.0, 9.015)=9.015, 9.5>9.015 不触发, 仓位扛到01-07止损。
    """
    dates = pd.to_datetime(["2025-01-02", "2025-01-03", "2025-01-06", "2025-01-07"])
    cache = {
        "000001": {
            "name": "入场日峰值样本",
            "df": _bars(
                [
                    {"date": dates[0], "open": 10, "high": 10.2, "low": 9.8, "close": 10, "atr": 0.4, "ema_20": 10.0},
                    {"date": dates[1], "open": 10, "high": 11.0, "low": 10.0, "close": 11.0, "atr": 0.4, "ema_20": 10.2},
                    {"date": dates[2], "open": 10.5, "high": 10.7, "low": 9.45, "close": 9.5, "atr": 0.4, "ema_20": 9.0},
                    {"date": dates[3], "open": 9.0, "high": 9.2, "low": 8.8, "close": 9.0, "atr": 0.4, "ema_20": 9.0},
                ]
            ),
        }
    }

    result = engine.run_backtest(
        "B",
        pd.DataFrame([_signal("2025-01-02", "000001")]),
        cache,
        list(dates),
        verbose=False,
    )

    assert len(result["trades"]) == 1
    assert result["trades"][0]["exit_reason"] == "移动止盈"
    assert result["trades"][0]["exit_date"] == "2025-01-06"


def test_exit_c_ema20_exit_fires_for_small_positions(monkeypatch) -> None:
    """仓位100股时减半批次取整为0, EMA20退出不能死锁, 必须直接清仓。"""
    monkeypatch.setattr(config, "EQUAL_WEIGHT_AMOUNT", 10_900)  # fill≈100.15 → 100股
    dates = pd.to_datetime(
        ["2025-01-02", "2025-01-03"]
        + [pd.Timestamp(2025, 1, d) for d in range(6, 20)]
        + [pd.Timestamp(2025, 1, 20)]
    )
    rows = [
        {"date": dates[0], "open": 100, "high": 100.2, "low": 99.8, "close": 100, "atr": 4.0, "ema_20": 100, "ema_60": 100},
        {"date": dates[1], "open": 100, "high": 100.2, "low": 99.8, "close": 100, "atr": 4.0, "ema_20": 100, "ema_60": 100},
    ]
    for d in dates[2:]:
        rows.append(
            {"date": d, "open": 99, "high": 99.2, "low": 98.8, "close": 99, "atr": 4.0, "ema_20": 99.5, "ema_60": 95.0}
        )
    cache = {"000001": {"name": "小仓位样本", "df": _bars(rows)}}

    result = engine.run_backtest(
        "C",
        pd.DataFrame([_signal("2025-01-02", "000001", close=100.0)]),
        cache,
        list(dates),
        verbose=False,
    )

    assert len(result["trades"]) == 1
    assert result["trades"][0]["exit_reason"] == "跌破EMA20清仓"
    assert result["trades"][0]["exit_date"] == "2025-01-07"  # 连续2日收盘<EMA20后
    assert result["open_positions"] == []
