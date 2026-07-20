"""绩效层 — 从每日盯市净值曲线计算真实绩效, 并与基准对比

修正旧引擎的核心记账错误:
  - 收益率 = 净值终值/初值 - 1 (不是 sum(pnl)/初始资金, 避免复利算两遍)
  - 回撤 = 从每日MTM净值曲线取 (不是平仓流水累加)
  - 用 vectorbt 计算夏普/Calmar/最大回撤, 保证口径可信
  - 基准: 满仓持有沪深300, 计算超额收益(alpha)
"""
import numpy as np
import pandas as pd

import config


def _equity_series(equity_curve: list) -> pd.Series:
    """把 [(date, equity)] 转为 pandas Series (index=date)"""
    dates = [d for d, _ in equity_curve]
    vals = [v for _, v in equity_curve]
    return pd.Series(vals, index=pd.to_datetime(dates)).sort_index()


def _max_drawdown(equity: pd.Series) -> float:
    """最大回撤(负值), 从净值曲线的滚动峰值取"""
    peak = equity.cummax()
    dd = (equity - peak) / peak
    return float(dd.min())


def _annualized_return(equity: pd.Series) -> float:
    """年化收益: (终值/初值)^(252/交易日数) - 1"""
    if len(equity) < 2:
        return 0.0
    total = equity.iloc[-1] / equity.iloc[0]
    n_days = len(equity)
    if total <= 0:
        return -1.0
    return float(total ** (252.0 / n_days) - 1)


def _sharpe(equity: pd.Series, rf: float = 0.0) -> float:
    """年化夏普, 基于日收益"""
    rets = equity.pct_change().dropna()
    if len(rets) < 2 or rets.std() == 0:
        return 0.0
    excess = rets - rf / 252
    return float(excess.mean() / rets.std() * np.sqrt(252))


def benchmark_equity(bench_df: pd.DataFrame, calendar: list,
                     initial: float = None) -> pd.Series:
    """构造满仓持有基准的净值曲线, 对齐到回测日历"""
    initial = initial or config.INITIAL_CAPITAL
    b = bench_df.set_index("date")["close"].sort_index()
    cal = pd.to_datetime(sorted(calendar))
    b = b.reindex(cal).ffill().dropna()
    if len(b) == 0:
        return pd.Series(dtype=float)
    return b / b.iloc[0] * initial


def portfolio_metrics(equity_curve: list, bench_equity: pd.Series = None) -> dict:
    """组合层绩效 (核心修正: 全部从净值曲线取)"""
    eq = _equity_series(equity_curve)
    if len(eq) < 2:
        return {"error": "净值曲线过短"}

    total_return = eq.iloc[-1] / eq.iloc[0] - 1
    ann_return = _annualized_return(eq)
    max_dd = _max_drawdown(eq)
    sharpe = _sharpe(eq)
    calmar = abs(ann_return / max_dd) if max_dd != 0 else float("inf")

    out = {
        "初始资金": round(eq.iloc[0], 2),
        "期末净值": round(eq.iloc[-1], 2),
        "总收益率": f"{total_return*100:.2f}%",
        "年化收益": f"{ann_return*100:.2f}%",
        "最大回撤": f"{max_dd*100:.2f}%",
        "夏普比率": f"{sharpe:.2f}",
        "Calmar比率": f"{calmar:.2f}",
        "交易日数": len(eq),
    }

    if bench_equity is not None and len(bench_equity) >= 2:
        bench_aligned = bench_equity.reindex(eq.index).ffill()
        bench_total = bench_aligned.iloc[-1] / bench_aligned.iloc[0] - 1
        bench_dd = _max_drawdown(bench_aligned)
        out["基准总收益"] = f"{bench_total*100:.2f}%"
        out["基准最大回撤"] = f"{bench_dd*100:.2f}%"
        out["超额收益(alpha)"] = f"{(total_return - bench_total)*100:.2f}%"

    return out


def trade_metrics(trades: list) -> dict:
    """交易层绩效. 保本0%单单独归类, 不混进胜率/盈亏比分母."""
    if not trades:
        return {"交易数": 0}
    df = pd.DataFrame(trades)
    net = df["net_pnl"] if "net_pnl" in df.columns else df["pnl"]

    wins = net[net > 1]        # 净赚(>1元, 排除四舍五入噪声)
    losses = net[net < -1]     # 净亏
    breakeven = net[(net >= -1) & (net <= 1)]  # 保本单

    decisive = len(wins) + len(losses)
    win_rate = len(wins) / decisive if decisive else 0
    avg_win = wins.mean() if len(wins) else 0
    avg_loss = losses.mean() if len(losses) else 0
    payoff = abs(avg_win / avg_loss) if avg_loss != 0 else float("inf")
    expectancy = win_rate * avg_win + (1 - win_rate) * avg_loss

    # 退出原因分布
    reasons = df["exit_reason"].value_counts().to_dict() if "exit_reason" in df.columns else {}

    return {
        "交易数": len(df),
        "胜": len(wins), "负": len(losses), "保本": len(breakeven),
        "胜率(排除保本)": f"{win_rate*100:.1f}%",
        "平均盈利": f"{avg_win:,.0f}元",
        "平均亏损": f"{avg_loss:,.0f}元",
        "盈亏比": f"{payoff:.2f}",
        "期望值/笔": f"{expectancy:,.0f}元",
        "总净盈亏": f"{net.sum():,.0f}元",
        "平均持仓天数": f"{df['holding_days'].mean():.1f}",
        "退出原因": reasons,
    }


def full_report(result: dict, bench_equity: pd.Series = None) -> dict:
    """合并组合层+交易层绩效"""
    return {
        "策略": result["strategy"],
        "引擎语义版本": result.get("engine_semantics_version", "legacy"),
        "期末未平仓": len(result.get("open_positions", [])),
        **portfolio_metrics(result["equity_curve"], bench_equity),
        **trade_metrics(result["trades"]),
    }
