"""信号层 — 复用 v5.5 选股器逐日出信号

关键: 每只股票只算一次指标, 再逐日调用同一套 v5.5 评分/上下文逻辑。
不做任何未来函数: 第 idx 日的信号只用 df.iloc[:idx+1]。
不在此注入实时板块上下文(会引入未来状态), sector_context 一律为 None。
"""
import importlib.util
import os
import sys

import pandas as pd

import config
import data


def load_selector(path: str | None = None):
    """动态加载 v5.5 MomentumVPSelector, 不改动其源码"""
    selector_path = path or config.SELECTOR_PATH
    if not selector_path:
        raise FileNotFoundError(
            "v5.5 selector not found; set V55_SELECTOR_PATH or place the v6 vendor directory "
            "beside honest_backtest"
        )
    spec = importlib.util.spec_from_file_location(
        "momentum_vp_selector_v55", selector_path
    )
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    # v3: 不传benchmark_returns，在逐日扫描时动态设置
    return module.MomentumVPSelector(liquidity=config.LIQ_THRESHOLD, benchmark_returns=None)


def prepare_indicators(selector, code: str, name: str, raw_df: pd.DataFrame):
    """一次性计算全部指标, 返回带指标的 DataFrame"""
    kline = raw_df.to_dict("records")
    prepared = selector._prepare({"code": code, "name": name, "kline": kline})
    if isinstance(prepared, dict):  # 出错返回 dict
        raise ValueError(prepared.get("reason", "prepare failed"))
    selector._calc_indicators(prepared)
    prepared["_date_ts"] = pd.to_datetime(prepared["date"], errors="coerce")
    return prepared


def _build_sector_ctx(industry, rank):
    """按板块20日动量横截面排名构建 sector_ctx (无未来函数, 见 scan_all)。

    中等强度策略(用户选定): 弱板块(排名>=SECTOR_WEAK_RANK) 触发 grade cap,
    把 S 级信号降级到 B → 因只交易 S级, 等价于过滤掉弱板块的 S 信号。
    强板块(排名<=SECTOR_STRONG_RANK) 给 bonus, 只提升排序优先级, 不新增 S 信号。

    对齐选股器 _context 的板块 grade cap 逻辑:
      - veto_flags.trend_down=True → sector_grade_cap="B" (禁S)
      - bonus → sector_bonus, _evaluate_row 加进 final_score 用于排序
    """
    if industry is None or rank is None or pd.isna(rank):
        return None
    ctx = {"sector_name": industry, "score": 0, "risk_tags": [],
           "veto_flags": {}, "bonus": 0}
    if rank >= config.SECTOR_WEAK_RANK:
        ctx["risk_tags"].append("板块动量弱")
        ctx["veto_flags"]["trend_down"] = True  # 弱板块 → grade cap B, 过滤 S
    elif rank <= config.SECTOR_STRONG_RANK:
        ctx["bonus"] = config.SECTOR_BONUS
    return ctx


def _evaluate_row(selector, df: pd.DataFrame, idx: int, code: str, name: str,
                  sector_ctx=None):
    """对第 idx 行评分, 返回信号 dict 或 None (完全复刻 analyze 的止损惩罚流程)"""
    last = df.iloc[idx]
    if selector._safe_float(last.get("amount_ma20")) < selector.liquidity:
        return None

    score, details = selector._score(last)
    base_n = len(details)
    slice_df = df.iloc[: idx + 1]
    context = selector._context(slice_df, last, score, details, sector_ctx)

    stop_loss = selector._calc_stop_loss(last)
    risk_pct = (last["close"] - stop_loss) / last["close"] * 100
    # 止损距离惩罚 (与 analyze 一致)
    for lo, hi, cap, div in [(25, None, 15, 1.5), (20, 25, 8, 2), (15, 20, 2, None)]:
        if risk_pct > lo and (hi is None or risk_pct <= hi):
            penalty = 2 if div is None else min(cap, int((risk_pct - lo) / div))
            score -= penalty
            del details[base_n:]
            details.append(f"止损距离({risk_pct:.1f}%)-{penalty}")
            context = selector._context(slice_df, last, score, details, sector_ctx)
            break

    final_score = context.get("score", score) + context.get("sector_bonus", 0)
    grade = context["grade"]
    signal = "拒绝" if grade == "C" else f"{grade}级"
    if signal not in ("S级", "A级", "B级"):
        return None

    return {
        "date": last["_date_ts"],
        "code": code,
        "name": name,
        "signal": signal,
        "score": final_score,
        "close": round(float(last["close"]), 2),
        "stop_loss": round(float(stop_loss), 2),
        "risk_pct": round(float(risk_pct), 2),
        "phase_tag": context.get("phase_tag", ""),
        "volume_tag": context.get("volume_tag", ""),
        "sector_name": context.get("sector_name", ""),
        "sector_grade_cap": context.get("sector_grade_cap", None),
    }


def scan_all(cache: dict, start: str, end: str) -> pd.DataFrame:
    """全量扫描, 返回 [start, end] 区间内所有 S/A/B 信号

    Args:
        cache: data.load_stock_klines() 的输出
        start, end: 信号日期区间(指标预热用全历史, 只输出区间内信号)
    """
    selector = load_selector()
    bt_start = pd.Timestamp(start)
    bt_end = pd.Timestamp(end)

    # v3: 加载沪深300基准，用于逐日计算RS
    bench_path = os.path.join(config.KLINE_DIR, config.BENCH_FILES[config.PRIMARY_BENCH])
    bench_data = None
    if os.path.exists(bench_path):
        bench_df = pd.read_csv(bench_path, dtype={"code": str})
        bench_df["date"] = pd.to_datetime(bench_df["date"], errors="coerce")
        bench_data = bench_df.set_index("date")["close"].sort_index()

    # v7: 板块共振 — 预算每交易日各板块20日动量的横截面排名(1=最强)
    # 无未来函数: 信号日D的排名只用截至D(含)的板块涨跌幅, 与个股信号同一时点。
    sector_rank = None      # DataFrame(index=date, columns=行业) 排名值
    stock_sector = {}       # {code: industry}
    if getattr(config, "SECTOR_FILTER", False):
        sec_ret = data.load_sector_returns()
        stock_sector = data.load_stock_sector_map()
        if sec_ret is not None and stock_sector:
            # 20日累计动量 = 连乘(1+日涨跌幅%/100) - 1, 滚动窗口
            win = config.SECTOR_MOM_WINDOW
            growth = 1 + sec_ret / 100.0
            mom = growth.rolling(win).apply(lambda x: x.prod(), raw=True) - 1
            # 横截面排名: 每行(每日)对各板块动量降序排名, 1=最强
            sector_rank = mom.rank(axis=1, ascending=False, method="min")

    rows = []
    for code, info in cache.items():
        try:
            df = prepare_indicators(selector, code, info["name"], info["df"])
        except Exception:
            continue
        mask = (df["_date_ts"] >= bt_start) & (df["_date_ts"] <= bt_end)
        for idx in df.index[mask].tolist():
            if idx + 1 < selector.min_bars:
                continue

            # v3: 计算信号日基准20日收益，动态设置benchmark_returns
            signal_date = df.iloc[idx]["_date_ts"]
            if bench_data is not None and signal_date in bench_data.index:
                bench_loc = bench_data.index.get_loc(signal_date)
                if bench_loc >= 20:
                    bench_ret20 = bench_data.iloc[bench_loc] / bench_data.iloc[bench_loc - 20] - 1
                    selector.benchmark_returns = float(bench_ret20)
                else:
                    selector.benchmark_returns = None
            else:
                selector.benchmark_returns = None

            # v7: 板块共振 — 按个股行业 + 信号日板块排名构建 sector_ctx
            # 无未来函数: sector_rank 行索引就是信号日, 只用截至当日的板块动量
            sector_ctx = None
            if sector_rank is not None:
                industry = stock_sector.get(str(code).zfill(6))
                if industry and industry in sector_rank.columns \
                        and signal_date in sector_rank.index:
                    rank_val = sector_rank.at[signal_date, industry]
                    sector_ctx = _build_sector_ctx(industry, rank_val)

            r = _evaluate_row(selector, df, idx, code, info["name"], sector_ctx)
            if r:
                rows.append(r)

    sig = pd.DataFrame(rows)
    if len(sig):
        sig = sig.sort_values(["date", "signal", "score"],
                              ascending=[True, True, False]).reset_index(drop=True)
    return sig


def enrich_cache_indicators(selector, cache: dict) -> int:
    """就地为 cache 每只股票的 df 补齐指标列 (atr/ema_20/ema_60/vol_ratio 等)。

    修复 bug#2: 引擎的止损(ATR)、策略B(ATR/EMA20)、策略C(EMA20/EMA60)退出
    此前全部拿不到指标 —— 指标只算在信号层的临时 df 上, 从未写回 cache,
    导致 bar.get("atr",0)=0, 止损退化为固定4%, B/C 的移动/均线退出形同虚设。
    这里复用信号层同一套 _calc_indicators, 保证引擎与信号完全一致。

    注意: _calc_indicators 就地加列, 只依赖 OHLCV+amount(cache 已具备),
    不会覆盖 add_friction_flags 加的 limit_up/one_word_up 等列
    (仅 prev_close 会被同值重算, 无副作用)。
    """
    n = 0
    for code, info in cache.items():
        df = info["df"]
        try:
            selector._calc_indicators(df)  # 就地加列
            n += 1
        except Exception:
            continue
    return n


def save_signals(sig: pd.DataFrame, tag: str = "full") -> str:
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    path = os.path.join(config.OUTPUT_DIR, f"signals_{tag}.csv")
    sig.to_csv(path, index=False, encoding="utf-8-sig")
    return path
