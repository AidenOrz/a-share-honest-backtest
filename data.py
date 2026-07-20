"""数据层 — 加载主板K线 + 基准指数

CSV 格式: date,open,close,high,low,volume,amount,code,name (升序, 前复权)
关键坑: code 列必须强制 str, 否则 pandas 把 000001 读成 int 丢前导零。
"""
import os
import glob

import pandas as pd

import config


def _read_kline_csv(path: str) -> pd.DataFrame:
    """读单只K线, 强制 code 为 str, date 为 datetime"""
    df = pd.read_csv(path, dtype={"code": str})
    if "date" not in df.columns:
        raise ValueError(f"missing date column: {path}")
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = (
        df.dropna(subset=["date"])
        .sort_values("date")
        .drop_duplicates("date", keep="last")
        .reset_index(drop=True)
    )
    for col in ["open", "high", "low", "close", "volume", "amount"]:
        if col in df.columns:
            df[col] = pd.to_numeric(df[col], errors="coerce")
    return df


def _clean_ohlc(df: pd.DataFrame) -> pd.DataFrame:
    """剔除非法OHLC行(0价/high<low等), 防止假成交价"""
    cols = ["open", "high", "low", "close"]
    if not all(c in df.columns for c in cols):
        return df
    mask = (
        df[cols].notna().all(axis=1)
        & (df[cols] > 0).all(axis=1)
        & (df["high"] >= df["low"])
        & (df["high"] >= df[["open", "close"]].max(axis=1))
        & (df["low"] <= df[["open", "close"]].min(axis=1))
    )
    return df.loc[mask].reset_index(drop=True)


def add_friction_flags(df: pd.DataFrame) -> pd.DataFrame:
    """加A股制度摩擦标记:
    - prev_close: 昨收
    - limit_up / limit_down: 当日是否触及涨/跌停(基于昨收±9.8%)
    - one_word_up: 一字涨停(最低价也接近涨停, 买不进)
    - one_word_down: 一字跌停(最高价也接近跌停, 卖不出)
    """
    df = df.copy()
    df["prev_close"] = df["close"].shift(1)
    lim = config.LIMIT_PCT_MAIN
    up_line = df["prev_close"] * (1 + lim)
    down_line = df["prev_close"] * (1 - lim)
    df["limit_up"] = df["high"] >= up_line
    df["limit_down"] = df["low"] <= down_line
    # 一字板: 全天几乎无波动且封在涨/跌停
    df["one_word_up"] = df["limit_up"] & (df["low"] >= up_line)
    df["one_word_down"] = df["limit_down"] & (df["high"] <= down_line)
    return df


def load_stock_klines(limit_stocks: int = 0) -> dict:
    """加载全部主板股票K线(保留完整历史供指标预热, 区间过滤在信号层做)

    Returns: {code: {"df": DataFrame(含摩擦标记), "name": str}}
    """
    paths = sorted(glob.glob(os.path.join(config.KLINE_DIR, "*.csv")))
    cache = {}
    count = 0
    for path in paths:
        fname = os.path.basename(path)
        if fname.startswith("_") or fname.startswith("all"):
            continue  # 跳过辅助/合并文件
        code = fname[:-4]
        if not config.is_main_board(code):
            continue
        try:
            df = _read_kline_csv(path)
            df = _clean_ohlc(df)
            if len(df) < config.MIN_BARS:
                continue
            name = str(df["name"].dropna().iloc[-1]) if "name" in df.columns and len(df) else ""
            df = add_friction_flags(df)
            cache[code] = {"df": df, "name": name}
            count += 1
            if limit_stocks and count >= limit_stocks:
                break
        except Exception:
            continue
    return cache


def load_benchmarks(start: str = None, end: str = None) -> dict:
    """加载基准指数, 返回 {name: DataFrame(date,close)}"""
    start = pd.Timestamp(start) if start else None
    end = pd.Timestamp(end) if end else None
    benches = {}
    for name, fname in config.BENCH_FILES.items():
        path = os.path.join(config.KLINE_DIR, fname)
        if not os.path.exists(path):
            continue
        df = _read_kline_csv(path)
        if start is not None:
            df = df[df["date"] >= start]
        if end is not None:
            df = df[df["date"] <= end]
        benches[name] = df.reset_index(drop=True)
    return benches


def trading_calendar(benches: dict) -> list:
    """用基准指数的日期作为统一交易日历(指数不停牌, 最完整)"""
    if not benches:
        raise ValueError("no benchmark data available for trading calendar")
    if config.PRIMARY_BENCH in benches:
        dates = benches[config.PRIMARY_BENCH]["date"].tolist()
    else:
        dates = next(iter(benches.values()))["date"].tolist()
    return sorted(set(pd.to_datetime(dates)))


# ── 板块共振 (v7): 申万一级行业历史涨跌幅 + 股票行业归属 ──

def load_sector_returns():
    """加载申万一级行业历史日涨跌幅(%)。

    Returns: DataFrame(index=date, columns=行业名), 无则 None。
    列名把 "银行_涨跌幅%" 归一成 "银行", 与映射表行业名对齐。
    无未来函数: 每行是当日收盘涨跌幅, 与个股信号同一时点(信号日收盘)可用。
    """
    path = getattr(config, "SECTOR_RETURNS_PATH", None)
    if not path or not os.path.exists(path):
        return None
    df = pd.read_csv(path, encoding="utf-8-sig")
    if "date" not in df.columns:
        return None
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date"]).sort_values("date").set_index("date")
    df = df.rename(columns={c: c.replace("_涨跌幅%", "") for c in df.columns})
    for c in df.columns:
        df[c] = pd.to_numeric(df[c], errors="coerce")
    return df


def load_stock_sector_map() -> dict:
    """加载 股票代码->申万一级行业 映射, 返回 {code(6位): industry}。"""
    path = getattr(config, "SECTOR_MAP_PATH", None)
    if not path or not os.path.exists(path):
        return {}
    df = pd.read_csv(path, dtype={"code": str}, encoding="utf-8-sig")
    if "code" not in df.columns or "industry" not in df.columns:
        return {}
    df["code"] = df["code"].astype(str).str.zfill(6)
    return dict(zip(df["code"], df["industry"]))
