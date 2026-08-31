"""诚实回测台 — 一键编排

流程:
  1. 加载全部主板K线 + 基准指数
  2. 扫描 v5.5 信号 (缓存到 signals_<tag>.csv, 只算一次)
  3. 对 A/B/C 三套止盈跑组合回测 (每日盯市)
  4. 计算真实绩效 + 基准对比, 写 UTF-8 Markdown 报告

用法:
  python run.py                 # 样本内(IS) 2023-06 ~ 2025-12
  python run.py --oos           # 样本外(OOS) 2026 全年, 只在定稿后跑一次
  python run.py --limit 200     # 只跑前200只(冒烟)
  python run.py --rescan        # 忽略信号缓存, 重新扫描
"""
import argparse
import os
import time

import pandas as pd

import config
import data
import signals
import engine
import metrics


def _assert_oos_available() -> None:
    sentinel = getattr(config, "OOS_EXECUTED_SENTINEL", None)
    if sentinel and os.path.exists(sentinel):
        raise SystemExit(
            "2026 OOS has already been consumed; refusing to rerun. "
            f"Sentinel: {sentinel}"
        )


def _load_or_scan(cache, start, end, tag, rescan):
    path = os.path.join(config.OUTPUT_DIR, f"signals_{tag}.csv")
    if os.path.exists(path) and not rescan:
        print(f"复用信号缓存: {path}")
        sig = pd.read_csv(path, dtype={"code": str})
        return sig
    print(f"扫描信号 (全量, 约每50只30秒)...")
    t0 = time.time()
    sig = signals.scan_all(cache, start, end)
    os.makedirs(config.OUTPUT_DIR, exist_ok=True)
    sig.to_csv(path, index=False, encoding="utf-8-sig")
    print(f"信号扫描完成: {len(sig)} 条, 耗时 {time.time()-t0:.0f}s, 已存 {path}")
    return sig


def _fmt(d: dict) -> list:
    lines = []
    for k, v in d.items():
        if k == "退出原因":
            continue
        lines.append(f"| {k} | {v} |")
    return lines


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--oos", action="store_true", help="跑样本外(2026), 只在定稿后跑一次")
    ap.add_argument("--limit", type=int, default=0, help="限制股票数(冒烟测试)")
    ap.add_argument("--rescan", action="store_true", help="忽略信号缓存重扫")
    args = ap.parse_args()

    if args.oos:
        _assert_oos_available()
        start, end, tag = config.OOS_START, config.OOS_END, "oos"
    else:
        start, end, tag = config.IS_START, config.IS_END, "is"
    if args.limit:
        tag += f"_lim{args.limit}"

    print(
        f"=== 诚实回测台 v{config.ENGINE_SEMANTICS_VERSION} "
        f"[{'样本外OOS' if args.oos else '样本内IS'}] {start} ~ {end} ==="
    )

    # 1. 数据
    t0 = time.time()
    cache = data.load_stock_klines(limit_stocks=args.limit)
    benches = data.load_benchmarks()
    calendar = [d for d in data.trading_calendar(benches)
                if pd.Timestamp(start) <= d <= pd.Timestamp(end)]
    print(f"加载 {len(cache)} 只主板股票, 日历 {len(calendar)} 天, 耗时 {time.time()-t0:.0f}s")

    # bug#2 修复: 把指标(atr/ema_20/ema_60/vol_ratio...)就地写回 cache,
    # 否则引擎止损退化为固定4%, 策略B/C的ATR/EMA退出全部失效。
    _selector = signals.load_selector()
    n_enriched = signals.enrich_cache_indicators(_selector, cache)
    print(f"指标已注入引擎缓存: {n_enriched}/{len(cache)} 只")

    # 2. 信号 (缓存)
    sig = _load_or_scan(cache, start, end, tag, args.rescan)
    sig_bt = sig[sig["signal"].isin(config.TRADEABLE_GRADES)]
    print(f"可交易信号({'+'.join(config.TRADEABLE_GRADES)}): {len(sig_bt)} 条")

    # 基准净值
    bench_eq = metrics.benchmark_equity(benches[config.PRIMARY_BENCH], calendar)

    # 大盘环境过滤集合: 沪深300 收盘 > MA60 的交易日才允许开新仓
    regime_ok = None
    if config.REGIME_FILTER:
        b = benches[config.PRIMARY_BENCH].set_index("date")["close"].sort_index()
        ma = b.rolling(config.REGIME_MA).mean()
        regime_ok = set(b.index[b > ma])
        print(f"大盘过滤: {len(regime_ok)} 个可开仓日 (沪深300>MA{config.REGIME_MA})")

    # 3+4. 三套策略回测 + 绩效
    reports = {}
    for name in ["A", "B", "C"]:
        print(f"\n--- 回测策略 {name} ---")
        result = engine.run_backtest(name, sig, cache, calendar, verbose=True,
                                     regime_ok=regime_ok)
        reports[name] = metrics.full_report(result, bench_eq)
        # 存交易明细
        pd.DataFrame(result["trades"]).to_csv(
            os.path.join(config.OUTPUT_DIR, f"trades_{tag}_{name}.csv"),
            index=False, encoding="utf-8-sig")

    # 写报告
    _write_report(reports, benches, bench_eq, start, end, tag, len(cache), len(sig_bt))


def _write_report(reports, benches, bench_eq, start, end, tag, n_stocks, n_sig):
    lines = []
    lines.append(f"# 诚实回测报告 [{tag}]\n")
    lines.append(f"> 区间: {start} ~ {end} | 主板股票: {n_stocks} 只 | "
                 f"可交易信号(S+A): {n_sig} 条 | 初始资金: {config.INITIAL_CAPITAL:,}元\n")
    lines.append(f"> 引擎语义版本: {config.ENGINE_SEMANTICS_VERSION}\n")
    lines.append("> 记账: 每日盯市净值 + 佣金万2.5 + 印花税千0.5 + 双边滑点千1.5 + "
                 "涨停买不进/跌停顺延\n")

    # 基准
    if len(bench_eq) >= 2:
        bt = bench_eq.iloc[-1] / bench_eq.iloc[0] - 1
        lines.append(f"\n**基准(满仓{config.PRIMARY_BENCH}): 总收益 {bt*100:.2f}%**\n")

    # 三策略核心对比
    lines.append("\n## 核心指标对比\n")
    keys = ["期末净值", "总收益率", "年化收益", "最大回撤", "夏普比率", "Calmar比率",
            "超额收益(alpha)", "交易数", "胜", "负", "保本", "胜率(排除保本)",
            "盈亏比", "期望值/笔", "平均持仓天数"]
    header = "| 指标 | 策略A 固定盈亏比 | 策略B 分批移动 | 策略C 均线趋势 |"
    lines.append(header)
    lines.append("|---|---|---|---|")
    for k in keys:
        row = f"| {k} |"
        for name in ["A", "B", "C"]:
            row += f" {reports[name].get(k, '-')} |"
        lines.append(row)

    # 退出原因
    lines.append("\n## 退出原因分布\n")
    for name in ["A", "B", "C"]:
        r = reports[name].get("退出原因", {})
        lines.append(f"- **策略{name}**: " + ", ".join(f"{k}={v}" for k, v in r.items()))

    path = os.path.join(config.OUTPUT_DIR, f"report_{tag}.md")
    with open(path, "w", encoding="utf-8") as f:
        f.write("\n".join(lines))
    print(f"\n报告已写入: {path}")
    # 同时打印到控制台(ASCII安全)
    print("\n" + "=" * 50)
    for name in ["A", "B", "C"]:
        r = reports[name]
        print(f"[{name}] 总收益={r.get('总收益率')} 回撤={r.get('最大回撤')} "
              f"alpha={r.get('超额收益(alpha)')} 夏普={r.get('夏普比率')} "
              f"胜率={r.get('胜率(排除保本)')} 交易={r.get('交易数')}")


if __name__ == "__main__":
    main()
