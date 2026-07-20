# 工作区清理建议

盘点日期：2026-07-20
工作区：`C:\Users\Lenovo\Documents\New project`

本文件只给删除建议，本轮没有执行删除。删除前先关闭正在采集 MX 数据或生成面板的其他窗口。

## 可安全重建

| 路径 | 约占用 | 建议 |
|---|---:|---|
| `a-share-factor-engine-v6/artifacts/panel/` | 3.12 GB | 可删。大面板由 K 线和代码重建；删除后首次研究会重新生成 |
| `a-share-factor-engine-v6/artifacts/m8_rehearsal/` | 0.92 GB | 可删。它是正式 M8 前的 rehearsal；正式证据在 `artifacts/m8_oos/` |
| `a-share-factor-engine-v6/artifacts/signals/` | 43.6 MB | 可删。属于可重建的普通信号输出，不是冻结 `signals_m6` |
| 全工作区 `__pycache__/`、`.pytest_cache/` | 约 1.64 MB | 可随时删 |
| 根目录 `.cache/kline.sqlite3` | 约 497 MB | 可重建的查询缓存；若仍频繁查 K 线建议保留 |

前三项合计约可释放 **4.08 GB**；连 SQLite 缓存一起删除约 **4.57 GB**。

## 核对后再删

| 路径 | 约占用 | 原因 |
|---|---:|---|
| `klines/` | 94 MB | 已知旧脏数据，当前正式路径不用；先确认没有旧脚本仍引用 |
| `backtest/`、`backtest_smoke*/`、`backtest_fast_smoke_one/` | 很小 | 旧实验输出，可归档后删 |
| `backtest_v55_full_clean/` | 5.3 MB | 历史对照，非当前生产依赖；若不再需要人工复核可归档 |
| `quant-backtest-engine/` | 0.2 MB | 已知记账错误的旧引擎，仅保留历史警示价值 |
| `vectorbt_rebuild/` | 2.8 MB | 独立研究原型，不属于 v6 生产路径 |
| `honest_backtest/output/` | 7.4 MB | 历史报告与交易明细；体积小，建议压缩归档而非直接删 |

## 不要删除

- `a-share-kline-data/`：冻结 CSV 和正式回测输入。
- `a-share-factor-engine-v6/artifacts/m8_oos/`：已消费 OOS 的哨兵、输入哈希和正式结果。
- `a-share-factor-engine-v6/artifacts/signals_m6/`、`baselines/`、`rank_binding_analysis/`、`m7_portfolio/`：冻结研究证据。
- `a-share-factor-engine-v6/artifacts/mx_main_netflow/`：另一个窗口仍在采集/修复。
- `artifacts/custom_screen_20260719/`、`custom_screen_js_exact_20260720/`、`live_screen_20260720/`、`scripts/run_custom_screen_backtest.py`：用户未提交研究，不代删。
- `a-share-factor-engine-v6_1/`：v6.1 后续施工目录。
- `old_version/`：体积很小，保存历史来源；v6 虽已 vendor 最小依赖，但无需为不足 1 MB 冒险删除。

## 建议的手动顺序

1. 关闭面板生成和 MX 采集窗口。
2. 先删 `artifacts/panel/` 与 `artifacts/m8_rehearsal/`。
3. 启动一次 v6 health，确认 `m8.executed=true`、K 线目录存在。
4. 若仍需空间，再决定是否删除 SQLite 查询缓存和旧 `klines/`。
5. 不要用通配符删除整个 `artifacts/`。
