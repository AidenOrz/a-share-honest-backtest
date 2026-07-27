"""诚实回测台 — 全局配置

设计目标: 修正旧引擎的四个致命记账问题
  1. 每日盯市(MTM)净值曲线, 回撤从真实净值取
  2. 真实交易成本(佣金/印花税/滑点)
  3. A股制度摩擦(涨停买不进/跌停卖不出)
  4. 基准对比 + 样本外隔离

只做主板(沪市 600/601/603/605, 深市 000/001/002/003)。
"""
import os

# ── 路径 ──
PROJECT_DIR = os.path.dirname(os.path.abspath(__file__))
WORK_DIR = os.environ.get(
    "BACKTEST_WORK_DIR",
    os.path.dirname(PROJECT_DIR),
)
KLINE_DIR = os.path.join(WORK_DIR, "a-share-kline-data")
OUTPUT_DIR = os.path.join(PROJECT_DIR, "output")

ENGINE_SEMANTICS_VERSION = "2.1"

# v5.5 选股器路径 (复用其评分逻辑, 不改动)
_SELECTOR_CANDIDATES = [
    os.environ.get("V55_SELECTOR_PATH"),
    os.path.join(WORK_DIR, "a-share-factor-engine-v6", "vendor", "v5_5", "scripts", "momentum_vp_selector.py"),
    os.path.join(WORK_DIR, "old_version", "a-share-momentum-vp-screener-v5_5", "scripts", "momentum_vp_selector.py"),
]
SELECTOR_PATH = next((path for path in _SELECTOR_CANDIDATES if path and os.path.isfile(path)), None)

# ── 基准指数 (westock 已拉好, 存在 KLINE_DIR/_bench_*.csv) ──
BENCH_FILES = {
    "沪深300": "_bench_000300.csv",
    "中证500": "_bench_000905.csv",
    "上证指数": "_bench_000001SH.csv",
}
PRIMARY_BENCH = "沪深300"

# ── 回测区间 ──
# 全样本: 2023-06 ~ 2026-07 (约3年, 750个交易日)
FULL_START = "2023-06-01"
FULL_END = "2026-07-17"
# 样本内(可调参): 2023-06 ~ 2025-12
IS_START = "2023-06-01"
IS_END = "2025-12-31"
# 样本外(留出, 只跑一次): 2026 全年
OOS_START = "2026-01-01"
OOS_END = "2026-07-17"
OOS_EXECUTED_SENTINEL = os.environ.get(
    "BACKTEST_OOS_SENTINEL",
    os.path.join(WORK_DIR, "a-share-factor-engine-v6", "artifacts", "m8_oos", "EXECUTED.json"),
)

# 指标预热: 至少90根K线, 信号从预热期之后才开始
MIN_BARS = 90

# ── 候选池过滤 ──
LIQ_THRESHOLD = 1e8       # 20日均成交额 >= 1亿
MAX_STOP_PCT = 0.20       # 止损距离 > 20% 不买
MAX_POSITIONS = 10        # 同时最多持仓
RISK_PER_TRADE = 0.02     # 单笔风险预算 2%
EQUAL_WEIGHT_AMOUNT = 0   # 0=风险定仓; >0=等权实验
INITIAL_CAPITAL = 5_000_000  # 初始资金 500万

# ── 改进版风控 (v2, 修正样本内爆仓) ──
# 单笔仓位上限: 占当前净值比例. 堵住"止损极近→仓位炸到满仓单只"
MAX_POS_WEIGHT = 0.20     # 单只最多占净值 20%
# 最小可接受止损距离: 低于该值的信号跳过, 避免风险定仓失真
MIN_STOP_PCT = 0.04       # 最小可接受止损距离 4%
# ATR止损倍数: 止损距离至少为ATR的该倍数，避免被正常波动扫出
MIN_STOP_ATR_MULT = 1.5   # 最小止损 = 1.5倍ATR
# 入场gap上限: 次日开盘相对信号日收盘涨幅超过该值则放弃（避免追高）
ENTRY_MAX_GAP_FILTER = 0.03  # 开盘gap > 3% 不入场 (实测2%恶化/关闭无差异, 保留3%防追高)
# 大盘环境过滤: 沪深300 收盘在 MA_N 下方时不开新仓 (熊市空仓)
REGIME_FILTER = True
REGIME_MA = 60            # 沪深300 60日均线
# 开关: 是否启用以上改进 (False 时退回原始逻辑, 便于对照)
USE_IMPROVED_RISK = True

# ── 真实交易成本 ──
COMMISSION_RATE = 0.00025   # 佣金 万2.5 (双边)
COMMISSION_MIN = 5.0        # 佣金最低 5 元
STAMP_TAX_RATE = 0.0005     # 印花税 千0.5 (仅卖出)
SLIPPAGE_RATE = 0.0015      # 滑点 千1.5 (双边各扣, 覆盖冲击成本)

# ── A股制度摩擦 ──
# 涨跌停幅度: 主板 ±10%。用 9.8% 阈值判定(考虑四舍五入)
LIMIT_PCT_MAIN = 0.098
# 次日开盘涨幅 >= 该值视为一字/秒板, 买不进
ENTRY_MAX_GAP = 0.095
# 信号日收盘价 -3% 以下开盘视为跳空破位, 放弃入场
ENTRY_MIN_OPEN = -0.03

# ── 止盈方案参数 (沿用旧引擎, 保持可对照) ──
EXIT_PARAMS = {
    "A": {"r1": 1.0, "r2": 2.0, "r3": 3.0, "sell_r2": 0.5, "sell_r3": 1.0},
    "B": {"r1": 1.0, "r2": 2.0, "r3": 3.0, "sell_r2": 1 / 3, "sell_r3": 1 / 3,
          "atr_mult": 2.5, "ema_period": 20},
    "C": {"ema_fast": 20, "ema_slow": 60, "below_days": 2, "sell_first": 0.5},
}
TIME_EXIT_DAYS = 20        # 20交易日未达1R退出

# 可交易信号级别
# v3: 只交易S级，A/B级期望为负
TRADEABLE_GRADES = ["S级"]

# v6: phase_tag/volume_tag过滤（空列表=不过滤）
TRADEABLE_PHASE_TAGS = []
# v8: 不过滤。v6"健康放量期望-2049元"是坏引擎(固定4%止损+策略A的3R止盈)假象;
# 修复引擎后在策略C下, 健康放量55笔期望+28,533元/笔, 放开后C从+50.63%升至+124.10%。
TRADEABLE_VOLUME_TAGS = []

# ── 板块共振过滤 (v7) ──
# 用申万一级行业历史日涨跌幅算板块20日动量+横截面排名, 弱板块的S信号降级过滤。
# 无未来函数: 信号日D的板块动量只用截至D(含)的涨跌幅, 与个股信号同一时点。
#
# ⚠️ 实证结论(2026-07-13): 中等强度过滤(弱板块降级)让三策略全部恶化,
#    策略C从+50.63%崩到-4.87%。根因: 主升浪个股领先于板块, 突破时板块20日
#    动量尚未起来被判弱板块, 大赢家(600151/603767汽车)被砍。滞后板块动量
#    过滤右侧突破信号方向错误。故默认关闭, 保留代码供后续实验(如bonus-only)。
SECTOR_FILTER = False
SECTOR_RETURNS_PATH = os.path.join(
    WORK_DIR, "sector kline", "申万一级行业_涨跌幅_only_202306-202512.csv"
)
SECTOR_MAP_PATH = os.path.join(os.path.dirname(OUTPUT_DIR), "data", "stock_sector_map.csv")
SECTOR_MOM_WINDOW = 20        # 板块动量窗口(交易日)
# 中等强度: 板块20日动量横截面排名(共31个) >= 此值视为弱板块 → 加risk_tag, S信号降级过滤
SECTOR_WEAK_RANK = 22         # 底部约1/3 (排名22-31)
SECTOR_STRONG_RANK = 8        # 顶部约1/4 (排名1-8) → bonus加分, 提升选仓优先级
SECTOR_BONUS = 3              # 强板块加分(只影响排序, 不新增S信号)


def is_main_board(code: str) -> bool:
    """主板判定: 沪 600/601/603/605, 深 000/001/002/003"""
    code = str(code).zfill(6)
    return code[:3] in {"600", "601", "603", "605", "000", "001", "002", "003"}
