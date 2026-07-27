# A-share Honest Backtest

面向 A 股主板右侧突破策略的事件驱动回测台。项目重点不是追求最快速度，而是确保信号时点、成交约束、交易成本和每日盯市净值之间没有隐含的未来信息或重复记账。

## 当前状态

- 引擎语义版本：`2.1`
- 信号时点：`T` 日收盘生成，`T+1` 日开盘成交
- 组合记账：每日 MTM，期末可成交持仓计入卖出滑点、佣金和印花税
- A 股约束：100 股整手、涨停买入过滤、一字跌停卖出顺延、停牌价格结转
- 测试：合成行情覆盖时序、定仓、停牌、费用、数据去重和 OOS 哨兵

`2.0` 修复了入场日 ATR、regime 和持仓收盘价被提前用于开盘决策的问题。`2.1` 进一步禁止用 T 日收盘退出的回款或槽位资助 T 日开盘入场，并提供只读取上一收盘状态的风险倍率回调。旧结果、`2.0` 与 `2.1` 不可混为同一回测口径。

## 数据与依赖

默认目录结构：

```text
workspace/
├── honest_backtest/
├── a-share-kline-data/
└── a-share-factor-engine-v6/
    └── vendor/v5_5/scripts/momentum_vp_selector.py
```

可通过环境变量覆盖：

```powershell
$env:BACKTEST_WORK_DIR = "D:\quant-workspace"
$env:V55_SELECTOR_PATH = "D:\path\momentum_vp_selector.py"
```

安装开发依赖：

```powershell
python -m pip install -e ".[dev]"
```

## 使用

在项目目录运行：

```powershell
python run.py
python run.py --limit 100
python run.py --rescan
```

`--oos` 受到一次性哨兵保护。当前工作区的 `2026-01-01 ~ 2026-07-17` 已由 v6 M8 消费，程序检测到 `EXECUTED.json` 后会拒绝重跑。

## 正确性约定

1. 入场 ATR 来自信号日，不读取入场日完整 K 线。
2. regime 放行状态来自信号日收盘，不读取入场日收盘。
3. 开盘定仓使用现金、已有持仓当日开盘价或最近可得收盘价。
4. 停牌期间按最近可得收盘价 MTM，不回退到入场价。
5. 回测末日无法成交的持仓保留为 `open_positions`，不虚构平仓。
6. 同日信号的 CSV 行序仍是有限仓位下的优先级契约。
7. T 日收盘退出产生的回款和空槽只能从下一交易日使用。

组合风控通过显式参数接入，不修改全局配置：

```python
engine.run_backtest(
    "C",
    signals,
    cache,
    calendar,
    stop_atr_multiplier=1.5,
    risk_multiplier_fn=lambda context: 1.0,
)
```

回调中的 `context` 只包含当前日期和上一交易日收盘后的权益、峰值与回撤。

## 已知限制

- EMA/移动止盈使用“当日收盘确认并按当日收盘减滑点”的近似，尚未升级为次日开盘成交状态机。
- K 线只有当前股票名称，没有历史 PIT 风险警示状态，因此无法准确还原 ST 股票历史 5% 涨跌停制度；不能用当前名称回溯剔除历史样本。
- 信号缓存仍需由操作者保证与选择器、配置和 K 线版本匹配；正式研究建议传入冻结信号文件并保存输入哈希。
- 本项目只实现主板股票；不覆盖创业板、科创板和北交所的不同涨跌停制度。

## 测试

```powershell
python -m pytest -q
```

审计结论见 [docs/AUDIT_2026-07-20.md](docs/AUDIT_2026-07-20.md)，工作区清理建议见 [docs/WORKSPACE_CLEANUP.md](docs/WORKSPACE_CLEANUP.md)。

仓库不发布旧的单次分析脚本和本地 `output/` 产物；它们依赖机器绝对路径或冻结数据，应在研究工作区单独保留。
