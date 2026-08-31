"""诚实回测引擎 — 事件循环 + 每日盯市(MTM) + 真实成本 + A股制度摩擦

修正旧引擎的四个致命问题:
  1. 每日对所有持仓按收盘价盯市, 净值曲线真实反映组合齐跌
  2. 买入佣金/卖出印花税/双边滑点全部扣除
  3. 涨停(一字板)买不进 / 跌停封死卖不出(顺延)
  4. 净值曲线交给 metrics.py 做绩效统计和基准对比

时序: 信号在 T 日收盘产生 → T+1 开盘价入场。
主循环每个交易日: 用昨日收盘状态定风险 → 按昨日信号开盘入场 → 检查旧持仓退出 → 收盘MTM记净值。
入场决策只能使用信号日收盘和入场日开盘已知信息。
"""
from dataclasses import dataclass
import math
from typing import Callable

import pandas as pd

import config


@dataclass
class Position:
    code: str
    name: str
    entry_date: str
    entry_price: float          # 含滑点的实际成交价
    initial_stop: float
    R: float                    # 风险单位 = entry_price - initial_stop
    shares: int                 # 初始股数
    grade: str
    remaining_shares: int = 0   # 剩余股数
    highest_close: float = 0.0
    last_close: float = 0.0
    breakeven_done: bool = False
    holding_days: int = 0
    cost_basis: float = 0.0     # 总买入成本(含费用), 用于盈亏核算
    realized_proceeds: float = 0.0  # 已卖出部分的累计净回款(含费用扣除)
    exit_notes: list = None     # 分批卖出记录, 用于交易明细

    def __post_init__(self):
        if self.remaining_shares == 0:
            self.remaining_shares = self.shares
        if self.highest_close == 0.0:
            self.highest_close = self.entry_price
        if self.last_close == 0.0:
            self.last_close = self.entry_price
        if self.exit_notes is None:
            self.exit_notes = []


@dataclass(frozen=True)
class RiskContext:
    date: pd.Timestamp
    previous_equity: float
    previous_peak: float
    previous_drawdown: float


def buy_cost(price: float, shares: int) -> float:
    """买入总现金支出 = 成交额 + 佣金(万2.5,最低5)"""
    turnover = price * shares
    commission = max(turnover * config.COMMISSION_RATE, config.COMMISSION_MIN)
    return turnover + commission


def sell_proceeds(price: float, shares: int) -> float:
    """卖出净回款 = 成交额 - 佣金 - 印花税(千0.5)"""
    turnover = price * shares
    commission = max(turnover * config.COMMISSION_RATE, config.COMMISSION_MIN)
    stamp = turnover * config.STAMP_TAX_RATE
    return turnover - commission - stamp


def entry_fill_price(open_price: float) -> float:
    """入场成交价: 开盘价 + 滑点(买方向上滑)"""
    return open_price * (1 + config.SLIPPAGE_RATE)


def exit_fill_price(raw_price: float) -> float:
    """退出成交价: 目标价 - 滑点(卖方向下滑)"""
    return raw_price * (1 - config.SLIPPAGE_RATE)


def check_entry(signal: dict, next_bar: dict) -> dict | None:
    """入场规则(次日开盘). 返回 None 表示放弃入场.

    摩擦过滤:
      - 一字/秒板涨停开盘 → 买不进
      - 高开超过 ENTRY_MAX_GAP → 追高放弃
      - 低开跌破信号日收盘 ENTRY_MIN_OPEN → 破位放弃
    """
    if next_bar is None:
        return None
    if next_bar.get("one_word_up", False):
        return None  # 一字涨停买不进
    open_price = next_bar["open"]
    sig_close = signal["close"]
    gap = (open_price - sig_close) / sig_close
    if gap > config.ENTRY_MAX_GAP:
        return None  # 高开追高
    if gap < config.ENTRY_MIN_OPEN:
        return None  # 低开破位
    return {"entry_date": next_bar["date"], "open_price": open_price}


# ── 三套止盈方案 ──
# 返回 (action, raw_price, reason, sell_shares) 或 None
# action: "all" 全卖剩余 / "part" 卖指定股数

def _common_exit(pos: Position, bar: dict):
    """公共退出: 初始止损 + 时间退出. 跌停封死则顺延(返回特殊标记)."""
    # 跌停一字板封死 → 今日卖不出
    if bar.get("one_word_down", False):
        return "blocked"
    low = bar["low"]
    if low <= pos.initial_stop:
        # 跳空低开低于止损 → 用开盘价, 否则止损价成交
        open_price = bar["open"]
        raw = min(open_price, pos.initial_stop) if open_price < pos.initial_stop else pos.initial_stop
        return ("all", raw, "止损", pos.remaining_shares)
    # 时间退出: 20交易日未达1R
    if pos.holding_days >= config.TIME_EXIT_DAYS:
        if (pos.highest_close - pos.entry_price) < pos.R:
            return ("all", bar["close"], "时间退出", pos.remaining_shares)
    return None


def exit_A(pos: Position, bar: dict, df_slice, p: dict):
    """A 固定盈亏比: 1R保本 → 2R卖50% → 3R全卖"""
    c = _common_exit(pos, bar)
    if c is not None:
        return c
    high = bar["high"]
    r1 = pos.entry_price + p["r1"] * pos.R
    r2 = pos.entry_price + p["r2"] * pos.R
    r3 = pos.entry_price + p["r3"] * pos.R
    if high >= r3:
        return ("all", r3, "3R止盈", pos.remaining_shares)
    if high >= r2 and pos.remaining_shares >= pos.shares:  # 尚未减仓
        sell = _round_lot(int(pos.shares * p["sell_r2"]))
        if sell > 0:
            return ("part", r2, "2R止盈", sell)
    if high >= r1 and not pos.breakeven_done:
        pos.breakeven_done = True
        pos.initial_stop = pos.entry_price
    return None


def exit_B(pos: Position, bar: dict, df_slice, p: dict):
    """B 分批+移动止盈: 1R保本 → 2R卖1/3 → 3R卖1/3 → 剩余 max(EMA20,最高收-2.5ATR) 跟踪"""
    c = _common_exit(pos, bar)
    if c is not None:
        return c
    high = bar["high"]
    close = bar["close"]
    atr = bar.get("atr", 0) or 0
    ema20 = bar.get("ema_20", 0) or 0
    r1 = pos.entry_price + p["r1"] * pos.R
    r2 = pos.entry_price + p["r2"] * pos.R
    r3 = pos.entry_price + p["r3"] * pos.R
    sold = pos.shares - pos.remaining_shares
    if high >= r3 and sold < _round_lot(int(pos.shares * (p["sell_r2"] + p["sell_r3"]))):
        sell = _round_lot(int(pos.shares * p["sell_r3"]))
        if sell > 0:
            return ("part", r3, "3R止盈1/3", min(sell, pos.remaining_shares))
    if high >= r2 and sold < _round_lot(int(pos.shares * p["sell_r2"])):
        sell = _round_lot(int(pos.shares * p["sell_r2"]))
        if sell > 0:
            return ("part", r2, "2R止盈1/3", min(sell, pos.remaining_shares))
    if high >= r1 and not pos.breakeven_done:
        pos.breakeven_done = True
        pos.initial_stop = pos.entry_price
    # 移动止盈: 保本后启用, 收盘跌破跟踪线 → 次日概念用当日收盘近似
    if pos.breakeven_done and atr > 0 and ema20 > 0:
        trail = max(ema20, pos.highest_close - p["atr_mult"] * atr)
        if close <= trail:
            return ("all", close, "移动止盈", pos.remaining_shares)
    return None


def exit_C(pos: Position, bar: dict, df_slice, p: dict):
    """C 均线趋势: 跌破EMA20连续N日减半 → 再破清仓; 跌破EMA60强制清仓"""
    c = _common_exit(pos, bar)
    if c is not None:
        return c
    close = bar["close"]
    ema20 = bar.get("ema_20", 0) or 0
    ema60 = bar.get("ema_60", 0) or 0
    r1 = pos.entry_price + 1.0 * pos.R
    if bar["high"] >= r1 and not pos.breakeven_done:
        pos.breakeven_done = True
        pos.initial_stop = pos.entry_price
    if ema60 > 0 and close < ema60:
        return ("all", close, "跌破EMA60清仓", pos.remaining_shares)
    if ema20 > 0:
        n = p["below_days"]
        below = 0
        for i in range(1, n + 1):
            if len(df_slice) - i < 0:
                break
            row = df_slice.iloc[len(df_slice) - i]
            re20 = row.get("ema_20", 0) or 0
            if re20 > 0 and row["close"] < re20:
                below += 1
        if below >= n:
            # 先减半, 再触发则清仓。减半批次取整为0(仓位<200股)时必须直接清仓,
            # 否则 remaining>=shares 恒成立, EMA20退出路径永久失效
            sell = _round_lot(int(pos.shares * p["sell_first"]))
            if pos.remaining_shares >= pos.shares and 0 < sell < pos.remaining_shares:
                return ("part", close, f"跌破EMA20_{n}日减半", sell)
            return ("all", close, "跌破EMA20清仓", pos.remaining_shares)
    return None


def _round_lot(shares: int) -> int:
    """A股按手(100股)取整"""
    return (shares // 100) * 100


EXIT_FUNCS = {"A": exit_A, "B": exit_B, "C": exit_C}

def _index_by_date(cache: dict) -> dict:
    """把每只股票的 df 按 date 建索引, 加速逐日查 bar"""
    indexed = {}
    for code, info in cache.items():
        df = info["df"]
        indexed[code] = {
            "df": df,
            "name": info["name"],
            "by_date": {d: i for i, d in enumerate(df["date"])},
        }
    return indexed


def run_backtest(
    strategy_name: str,
    signals_df,
    cache: dict,
    calendar: list,
    verbose: bool = True,
    regime_ok: set = None,
    stop_atr_multiplier: float | None = None,
    risk_multiplier_fn: Callable[[RiskContext], float] | None = None,
) -> dict:
    """运行单套止盈策略的组合回测

    Args:
        strategy_name: "A"/"B"/"C"
        signals_df: 信号表(含 date,code,name,signal,score,close,stop_loss)
        cache: {code: {"df","name"}} 已含指标和摩擦标记
        calendar: 统一交易日历(升序 Timestamp 列表)
        regime_ok: 信号日收盘允许开新仓的日期集合; None=不过滤
        stop_atr_multiplier: ATR止损倍数; None=使用配置默认值
        risk_multiplier_fn: 只接收上一交易日收盘状态的风险倍率回调; None=1.0

    Returns:
        {"equity_curve": [(date,equity)], "trades": [dict], "strategy": name}
    """
    calendar = sorted(set(pd.to_datetime(calendar)))
    if not calendar:
        return {
            "strategy": strategy_name,
            "engine_semantics_version": getattr(config, "ENGINE_SEMANTICS_VERSION", "legacy"),
            "equity_curve": [],
            "trades": [],
            "open_positions": [],
            "final_cash": config.INITIAL_CAPITAL,
            "final_equity": config.INITIAL_CAPITAL,
            "risk_states": [],
        }

    atr_multiplier = float(
        config.MIN_STOP_ATR_MULT if stop_atr_multiplier is None else stop_atr_multiplier
    )
    if not math.isfinite(atr_multiplier) or atr_multiplier <= 0:
        raise ValueError("stop_atr_multiplier must be finite and positive")

    p = config.EXIT_PARAMS[strategy_name]
    exit_func = EXIT_FUNCS[strategy_name]
    indexed = _index_by_date(cache)

    # 只保留可交易级别的信号, 按日期分组
    sig = signals_df[signals_df["signal"].isin(config.TRADEABLE_GRADES)].copy()
    sig["date"] = pd.to_datetime(sig["date"])
    sig["code"] = sig["code"].astype(str).str.replace(r"\.0$", "", regex=True).str.zfill(6)
    signals_by_date = {}
    for _, row in sig.iterrows():
        signals_by_date.setdefault(row["date"], []).append(row.to_dict())

    cash = config.INITIAL_CAPITAL
    positions: list[Position] = []
    closed_trades = []
    equity_curve = []
    risk_states = []

    def get_bar(code, date):
        rec = indexed.get(code)
        if rec is None:
            return None, None, None
        idx = rec["by_date"].get(date)
        if idx is None:
            return None, None, None
        return rec["df"].iloc[idx].to_dict(), rec["df"], idx

    for di, T in enumerate(calendar):
        prev_date = calendar[di - 1] if di > 0 else None
        previous_equity = equity_curve[-1][1] if equity_curve else float(config.INITIAL_CAPITAL)
        previous_peak = max(
            [float(config.INITIAL_CAPITAL), *(value for _, value in equity_curve)]
        )
        previous_drawdown = previous_equity / previous_peak - 1.0
        risk_context = RiskContext(
            date=T,
            previous_equity=float(previous_equity),
            previous_peak=float(previous_peak),
            previous_drawdown=float(previous_drawdown),
        )
        risk_multiplier = 1.0 if risk_multiplier_fn is None else float(risk_multiplier_fn(risk_context))
        if not math.isfinite(risk_multiplier) or risk_multiplier < 0:
            raise ValueError("risk_multiplier_fn must return a finite non-negative value")

        # 1. 新信号入场 (T-1 日信号, 今日 T 开盘成交)。旧持仓今日即使退出，
        # 其槽位和回款在开盘时仍未知，不能资助本轮入场。
        opening_positions = list(positions)
        # 大盘环境过滤必须使用信号日收盘状态；T日收盘在开盘入场时尚不可知。
        regime_allows = (regime_ok is None) or (prev_date in regime_ok)
        day_sigs = signals_by_date.get(prev_date, []) if (prev_date is not None and regime_allows) else []
        entries = 0
        for s in day_sigs:
            if len(positions) >= config.MAX_POSITIONS:
                break
            if any(pp.code == s["code"] for pp in positions):
                continue
            bar, df, idx = get_bar(s["code"], T)
            if bar is None:
                continue
            entry = check_entry(s, bar)
            if entry is None:
                continue
            fill = entry_fill_price(entry["open_price"])

            # v3: gap过滤 — 次日开盘高开超过阈值则放弃（避免追高）
            gap = (entry["open_price"] - s["close"]) / s["close"]
            if gap > config.ENTRY_MAX_GAP_FILTER:
                continue

            # v6: phase_tag/volume_tag过滤
            allowed_phases = getattr(config, "TRADEABLE_PHASE_TAGS", [])
            if allowed_phases and s.get("phase_tag") not in allowed_phases:
                continue
            allowed_volumes = getattr(config, "TRADEABLE_VOLUME_TAGS", [])
            if allowed_volumes and s.get("volume_tag") not in allowed_volumes:
                continue

            # v4修复: 止损从入场价计算，不使用信号价基准
            # 问题诊断：v3用信号价计算止损，gap>0时止损过紧
            signal_bar, _, _ = get_bar(s["code"], prev_date)
            atr = signal_bar.get("atr", 0) if signal_bar is not None else 0
            atr = atr or 0

            # 止损距离至少为1.5×ATR（从入场价算）
            if atr > 0:
                stop = fill - atr_multiplier * atr
            else:
                # ATR缺失时fallback：入场价的96%（4%止损）
                stop = fill * (1 - config.MIN_STOP_PCT)

            risk_pct = (fill - stop) / fill
            # 止损距离地板: 过近的止损会让风险定仓爆炸, 且不可信
            if risk_pct < config.MIN_STOP_PCT:
                continue
            if risk_pct <= 0 or risk_pct > config.MAX_STOP_PCT:
                continue
            # 定仓: 等权模式 or 风险定仓
            equal_w = getattr(config, "EQUAL_WEIGHT_AMOUNT", 0)
            if equal_w > 0:
                shares = _round_lot(int(equal_w / fill))
            else:
                equity_now = cash
                for pp in positions:
                    current_bar, _, _ = get_bar(pp.code, T)
                    known_price = current_bar["open"] if current_bar is not None else pp.last_close
                    equity_now += pp.remaining_shares * known_price
                risk_budget = equity_now * config.RISK_PER_TRADE * risk_multiplier
                shares = _round_lot(int(risk_budget / (fill - stop)))
                max_shares_by_weight = _round_lot(int(equity_now * config.MAX_POS_WEIGHT / fill))
                if max_shares_by_weight > 0:
                    shares = min(shares, max_shares_by_weight)
            if shares <= 0:
                continue
            cost = buy_cost(fill, shares)
            if cost > cash:  # 现金不足, 按可用现金缩量
                shares = _round_lot(int(cash / (fill * (1 + config.SLIPPAGE_RATE)) * 0.99))
                if shares <= 0:
                    continue
                cost = buy_cost(fill, shares)
                if cost > cash:
                    continue
            cash -= cost
            positions.append(Position(
                code=s["code"], name=s.get("name", ""),
                entry_date=T.strftime("%Y-%m-%d"),
                entry_price=fill, initial_stop=stop,
                R=fill - stop, shares=shares, grade=s["signal"],
                cost_basis=cost, last_close=fill,
            ))
            entries += 1

        # 2. 只检查开盘前已经持有的仓位。今日新仓从下一交易日开始接受退出检查。
        still_open = []
        for pos in opening_positions:
            bar, df, idx = get_bar(pos.code, T)
            if bar is None:
                still_open.append(pos)  # 停牌, 保留
                continue
            pos.holding_days += 1
            pos.last_close = bar["close"]
            if bar["close"] > pos.highest_close:
                pos.highest_close = bar["close"]
            df_slice = df.iloc[: idx + 1]
            result = exit_func(pos, bar, df_slice, p)
            if result == "blocked" or result is None:
                still_open.append(pos)
                continue
            action, raw_price, reason, sell_shares = result
            fill = exit_fill_price(raw_price)
            sell_shares = min(sell_shares, pos.remaining_shares)
            proceeds = sell_proceeds(fill, sell_shares)
            cash += proceeds
            pos.realized_proceeds += proceeds
            pos.remaining_shares -= sell_shares
            pos.exit_notes.append((reason, round(fill, 3), sell_shares))
            if action == "all" or pos.remaining_shares < 100:
                if pos.remaining_shares > 0:
                    extra = sell_proceeds(fill, pos.remaining_shares)
                    cash += extra
                    pos.realized_proceeds += extra
                    pos.remaining_shares = 0
                closed_trades.append(_close_record(pos, T, fill, reason))
            else:
                still_open.append(pos)
        new_positions = positions[len(opening_positions):]
        positions = still_open + new_positions

        # 3. 收盘盯市 (MTM): 记录当日总权益
        mtm = cash
        for pos in positions:
            bar, _, _ = get_bar(pos.code, T)
            if bar is not None:
                pos.last_close = bar["close"]
                # T日新仓不进退出检查, 其入场日收盘价只能在这里并入最高收盘,
                # 否则策略B移动止盈线和时间退出的1R判断会低估最高价
                if bar["close"] > pos.highest_close:
                    pos.highest_close = bar["close"]
            price = pos.last_close
            mtm += pos.remaining_shares * price
        equity_curve.append((T, mtm))
        risk_states.append(
            {
                "date": T,
                "previous_equity": risk_context.previous_equity,
                "previous_peak": risk_context.previous_peak,
                "previous_drawdown": risk_context.previous_drawdown,
                "risk_multiplier": risk_multiplier,
                "entries": entries,
                "closing_equity": mtm,
            }
        )

        if verbose and (di % 100 == 0 or di == len(calendar) - 1):
            print(f"  [{di+1}/{len(calendar)}] {T.date()} 权益={mtm:,.0f} "
                  f"持仓={len(positions)} 已平={len(closed_trades)}", flush=True)

    # 回测结束: 当日可交易的持仓按收盘强平并计费；停牌/一字跌停持仓只做MTM，
    # 不虚构成交。最终净值必须反映强平费用。
    last_T = calendar[-1]
    terminal_open = []
    for pos in positions:
        bar, _, _ = get_bar(pos.code, last_T)
        if bar is None or bar.get("one_word_down", False):
            terminal_open.append(_open_record(pos, last_T))
            continue
        price = bar["close"]
        fill = exit_fill_price(price)
        proceeds = sell_proceeds(fill, pos.remaining_shares)
        cash += proceeds
        pos.realized_proceeds += proceeds
        pos.exit_notes.append(("回测结束平仓", round(fill, 3), pos.remaining_shares))
        pos.remaining_shares = 0
        closed_trades.append(_close_record(pos, last_T, fill, "回测结束平仓"))

    final_equity = cash + sum(
        item["remaining_shares"] * item["mark_price"] for item in terminal_open
    )
    equity_curve[-1] = (last_T, final_equity)

    return {
        "strategy": strategy_name,
        "engine_semantics_version": getattr(config, "ENGINE_SEMANTICS_VERSION", "legacy"),
        "equity_curve": equity_curve,
        "trades": closed_trades,
        "open_positions": terminal_open,
        "final_cash": cash,
        "final_equity": final_equity,
        "risk_states": risk_states,
    }


def _open_record(pos: Position, as_of_date) -> dict:
    return {
        "code": pos.code,
        "name": pos.name,
        "entry_date": pos.entry_date,
        "as_of_date": as_of_date.strftime("%Y-%m-%d") if hasattr(as_of_date, "strftime") else str(as_of_date),
        "remaining_shares": pos.remaining_shares,
        "mark_price": float(pos.last_close),
        "market_value": float(pos.remaining_shares * pos.last_close),
        "reason": "回测结束不可成交",
    }


def _close_record(pos: Position, exit_date, exit_price: float, reason: str) -> dict:
    """生成平仓交易记录.

    净盈亏 = 全部卖出净回款(含佣金/印花税扣除) - 买入总成本(含佣金).
    分批止盈时 realized_proceeds 已累加各笔不同价位的真实回款, 不会失真.
    pnl_pct 基于买入成本, 是这笔交易的真实净收益率.
    """
    net_pnl = pos.realized_proceeds - pos.cost_basis
    pnl_pct = net_pnl / pos.cost_basis * 100 if pos.cost_basis > 0 else 0.0
    return {
        "code": pos.code, "name": pos.name, "grade": pos.grade,
        "entry_date": pos.entry_date, "entry_price": round(pos.entry_price, 3),
        "exit_date": exit_date.strftime("%Y-%m-%d") if hasattr(exit_date, "strftime") else str(exit_date),
        "exit_price": round(exit_price, 3), "exit_reason": reason,
        "shares": pos.shares, "holding_days": pos.holding_days,
        "R": round(pos.R, 3),
        "cost_basis": round(pos.cost_basis, 2),
        "proceeds": round(pos.realized_proceeds, 2),
        "pnl": round(net_pnl, 2),
        "pnl_pct": round(pnl_pct, 2),
        "exit_detail": "; ".join(f"{r}@{px}x{sh}" for r, px, sh in pos.exit_notes),
    }
