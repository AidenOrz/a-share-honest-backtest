# CLAUDE.md

This file provides guidance to Claude Code (claude.ai/code) when working with code in this repository.

## What this is

`honest_backtest/` is a from-scratch, accounting-honest backtest engine for A-share (Chinese
stock) right-side / breakout-momentum trading. It exists because the older engines in the
workspace (`quant-backtest-engine/`, `backtest*/`) produced illusory returns (~3900%) from four
accounting bugs. This engine reuses the **signal generation** logic of the v5.5 screener but
replaces the simulation and performance accounting entirely.

Current engine semantics are `2.0`. See `docs/AUDIT_2026-07-20.md` before comparing with historical
v6 artifacts; frozen M6/M7/M8 results used the legacy engine and must not be rerun on consumed OOS.

## Hard constraints (do not violate)

- **Main board only.** The user has trading permission for main board stocks only. Universe is
  restricted to `sh 600/601/603/605` and `sz 000/001/002/003`. Exclude 创业板(300), 科创板(688),
  北交所(8xx). Enforced by `config.is_main_board(code)` in `data.load_stock_klines`.
- **2026 OOS has been consumed.** `python run.py --oos` must refuse when the v6 `EXECUTED.json`
  sentinel exists. Never rerun, split, tune, or compare variants on 2026-01-01 ~ 2026-07-17.
- **Data source is `../a-share-kline-data/`.** The older `klines/` directory has dirty data; do not
  use it. Benchmark index files live in the same dir as `_bench_000300.csv`, `_bench_000905.csv`,
  `_bench_000001SH.csv`.
- **`code` column must be read as `str`.** pandas turns `000001` into an int and drops leading
  zeros otherwise. `data._read_kline_csv` forces `dtype={"code": str}` — preserve this.

## Commands

Run from inside `honest_backtest/`:

```bash
python run.py                 # in-sample backtest (2023-06 ~ 2025-12), reuses signal cache if present
python run.py --rescan        # force re-scan signals (slow, ~50 stocks/30s over ~3200 stocks)
python run.py --limit 100     # limit universe to first N main-board stocks (fast smoke test)
python run.py --oos           # OUT-OF-SAMPLE 2026 run — reserved, run only once when finalized
```

There is no `--scope` flag. Signal scans are cached to `output/signals_<tag>.csv` (`is` for
in-sample, `oos` for out-of-sample) and reused across runs unless `--rescan` is passed. Reports are
written UTF-8 to `output/report_<tag>.md`; the console prints ASCII-safe summaries because the
Windows console is GBK and garbles Chinese.

Run `python -m pytest -q`. The suite uses synthetic bars only and does not consume market outcomes.

## Concurrency warning

Two backtest runs writing the same `<tag>` files simultaneously will corrupt output (this already
happened once and produced misleading results). Run one backtest at a time, or use distinct tags.

## Architecture — data flow

```
data.py      load main-board klines + benchmarks, attach A-share friction flags
   │            (limit_up/down, one_word_up/down based on prev_close ±9.8%)
   ▼
signals.py   dynamically import v5.5 MomentumVPSelector (unmodified), replay it bar-by-bar
   │            → S/A/B signals. No look-ahead: row idx uses only df.iloc[:idx+1].
   │            → cached to output/signals_<tag>.csv
   ▼
engine.py    event-loop portfolio sim. Per trading day: (1) exit checks on open positions,
   │            (2) enter yesterday's signals at today's OPEN + slippage, (3) close mark-to-market.
   ▼
metrics.py   performance from the daily MTM equity curve (NOT from summed closed-trade P&L)
   │            + benchmark alpha vs 沪深300
   ▼
run.py       orchestrates; computes regime filter; writes report_<tag>.md
```

### The four accounting corrections (the whole point of this engine)

1. **Daily mark-to-market equity curve.** Every day, all open positions are revalued at close. The
   equity curve (`equity_curve` in `engine.run_backtest`) reflects real drawdown when the whole
   portfolio falls together. Old engine summed closed-trade P&L, hiding correlated drawdowns.
2. **Real costs.** `engine.buy_cost`/`sell_proceeds` apply commission (万2.5, min 5元), sell-side
   stamp tax (千0.5), and two-sided slippage (千1.5). See `config`.
3. **A-share friction.** `check_entry` rejects one-word limit-up opens (can't buy in), excessive
   gap-ups, and gap-downs below the signal close. `_common_exit` returns `"blocked"` on one-word
   limit-down (can't sell, position carries to next day).
4. **Return = equity[-1]/equity[0] − 1**, drawdown from the cummax of the MTM curve — not
   double-counted compounding.

### Timing convention

Signal is generated at day T's close → filled at T+1's open. The main loop enforces this: entries
on day T consume `signals_by_date[prev_date]`.

### Position sizing (the historical failure mode)

Risk-based: `shares = (equity × RISK_PER_TRADE) / (entry − stop)`. The original fatal flaw was no
cap — a tiny stop distance produced positions >100% of equity, causing −94% blowups. Three controls
in `engine.run_backtest` guard this, all read from `config`:
- `MIN_STOP_PCT` — floor on stop distance; signals with stops closer than this are skipped.
- `MAX_POS_WEIGHT` — hard cap on any single position as a fraction of equity.
- `REGIME_FILTER` — no new entries when 沪深300 is below its `REGIME_MA`-day moving average
  (`regime_ok` set is computed in `run.py` and passed into `run_backtest`).

### Three exit strategies

`engine.EXIT_FUNCS` maps `"A"/"B"/"C"` to `exit_A/exit_B/exit_C`, run as three independent
backtests each pass. A = fixed R-multiple targets (1R breakeven → 2R trim → 3R exit). B = staged +
trailing (EMA20 / highest-close − ATR). C = moving-average trend follow (exit below EMA20/EMA60).
Parameters per strategy live in `config.EXIT_PARAMS`.

## Signal layer coupling

`signals.py` imports the v5.5 selector from
the vendored `../a-share-factor-engine-v6/vendor/v5_5/scripts/momentum_vp_selector.py` selected by
`config.SELECTOR_PATH` (with `old_version/a-share-momentum-vp-screener-v5_5` as fallback) and calls
its private methods (`_prepare`, `_calc_indicators`, `_score`,
`_context`, `_calc_stop_loss`) directly. It does **not** modify the selector. If those method
signatures change in the screener, `signals._evaluate_row` breaks. Sector context is deliberately
passed as `None` — injecting live sector state would leak future information into the backtest.

## Workspace context

The parent workspace (`../`) stores superseded screener versions under `old_version/`; v6 keeps the
minimal frozen v5.5 dependency under `a-share-factor-engine-v6/vendor/v5_5`. Only `honest_backtest/`
and the vendored selector are active. When comparing against "the old engine," the reference is
`quant-backtest-engine/` — treat its headline numbers as known-wrong.
