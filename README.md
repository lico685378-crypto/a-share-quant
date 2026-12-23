# A股量化研究与回测系统 (MVP)

一个结构清晰、模块化、严格遵循 A股真实交易规则的可扩展 Python 量化研究与回测框架。内置 **AkShare 免费行情接入 + SQLite 增量缓存 + 离线模拟 A股数据降级 + 事件驱动回测引擎 + 风控告警 + 绩效可视化报告**。

---

## 一、核心特性与 A股交易规则实现

| 规则类别 | 本系统实现细节 | 代码位置 |
| --- | --- | --- |
| **T+1 交收限制** | 持仓区分 `available_shares`（当日可卖）与 `frozen_shares`（当日新买冻结），新交易日开盘前自动执行交收解冻；当日买入仓位当日无法卖出 | `backtest/models.py`、`backtest/engine.py` |
| **涨跌停限制** | 自动区分主板（±10%）、创业板 `300/301` 与科创板 `688/689`（±20%）、ST（±5%）、北交所（±30%）。支持 `limit_check_mode="open"`（开盘涨跌停即限制）或 `"open_or_close"`（开盘或收盘任一触及即限制），并兼顾前复权（qfq）数值容差 | `backtest/rules.py` |
| **前复权与停牌处理** | 信号计算与收益统计统一基于前复权（`qfq`）日线；停牌日（`volume <= 0` 或无有效交易数据）禁止撮合，组合估值自动沿用最后有效收盘价 | `data/base.py`、`backtest/engine.py` |
| **交易成本与滑点** | 支持配置买卖佣金（含单笔最低 5 元）、卖出印花税（默认 0.05%）、双向过户费（默认 0.001%）与双边滑点（bps） | `backtest/rules.py`、`config/settings.yaml` |
| **整手交易** | 买入数量按 100 股（1 手）向下取整，综合扣除滑点、最低佣金与过户费后确保不出现负现金 | `backtest/rules.py` |
| **严格防未来函数** | 策略指标均为向右因果滚动计算；引擎按交易日推进，T 日收盘后仅传入 `<= T` 日历史切片生成信号，统一在 T+1 日开盘价撮合 | `backtest/engine.py`、`strategy/ma_volume.py` |
| **基础风控与告警** | 单票仓位上限、总仓位上限、固定比例止损、移动止盈（含盈利激活门槛）、组合最大回撤熔断；预留 `BaseAlertHandler` 扩展接口，默认输出至控制台与 `outputs/risk_alerts.log` | `risk/manager.py`、`risk/alerts.py` |

---

## 二、目录结构

```text
a_share_quant/
├── config/
│   ├── settings.yaml         # 集中配置：标的池、时间区间、初始资金、税费滑点、策略与风控参数
│   └── loader.py             # YAML 配置读取与强类型 dataclass 校验
├── data/
│   ├── base.py               # 数据源抽象基类与标准 OHLCV 清洗
│   ├── storage.py            # SQLite 持久化与增量写入/查询
│   ├── akshare_provider.py   # AkShare 前复权日线 + 沪深300（支持腾讯/东财/新浪多源容错）
│   ├── mock_provider.py      # 内置仿真 A股日线生成器（含趋势、涨跌停与停牌场景）
│   └── manager.py            # 统一数据门面（自动增量更新 + 失败降级）
├── strategy/
│   ├── base.py               # BaseStrategy 基类、Signal 信号对象与策略注册表
│   └── ma_volume.py          # 示例策略：双均线交叉 + 成交量放量过滤
├── backtest/
│   ├── rules.py              # A股板块识别、涨跌停判定、整手取整、税费滑点计算
│   ├── models.py             # Position / Order / TradeRecord / BacktestResult
│   └── engine.py             # 事件驱动日频回测引擎
├── risk/
│   ├── alerts.py             # 提醒接口（控制台、日志文件，预留企业微信/钉钉/邮件扩展）
│   └── manager.py            # 仓位控制、固定止损、移动止盈、最大回撤熔断
├── report/
│   ├── metrics.py            # 总收益、年化、最大回撤、夏普、卡玛、胜率、盈亏比等指标
│   ├── reporter.py           # 控制台摘要、CSV/JSON 导出与静态资金曲线图（策略 vs 沪深300）
│   └── charts.py             # Plotly 交互式中文图表构建模块（净值/回撤、日K线买卖点、风控统计）
├── .github/
│   └── workflows/
│       └── update_data.yml   # GitHub Actions：每个工作日盘后（16:00 北京时间）自动增量更新缓存
├── .streamlit/
│   ├── config.toml           # Streamlit Cloud 公网部署安全配置与主题
│   └── secrets.toml.example  # 可选访问密码配置示例（勿提交真实 secrets.toml）
├── storage/
│   └── market_data.db        # 预置 SQLite 行情缓存（确保云端首次启动离线秒开）
├── tests/
│   └── test_a_share_rules.py # A股核心规则、防未来函数、风控与增量缓存单元测试
├── app.py                    # Streamlit + Plotly 中文交互式 Web 界面入口
├── main.py                   # 统一命令行入口
├── requirements.txt          # 云端精简运行依赖（Streamlit Community Cloud 自动读取）
├── requirements-dev.txt      # 本地开发与单元测试依赖（含 pytest）
├── runtime.txt               # 指定 Python 3.11 运行时版本
├── .gitignore                # 排除虚拟环境、缓存、日志与密钥文件
└── README.md
```

---

## 三、安装步骤

要求 Python 3.10 / 3.11 及以上版本：

```bash
cd a_share_quant
python3 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt
# 如需在本地运行 pytest 单元测试，可额外安装开发依赖：
pip install -r requirements-dev.txt
```

---

## 四、配置说明

所有参数集中在 `config/settings.yaml` 中管理，关键字段如下：

- `universe.symbols`：标的池（支持 `code`、`name`、`is_st`，板块涨跌幅自动按代码前缀和 `is_st` 识别）。
- `benchmark`：基准指数，默认 `000300`（沪深300）。
- `data.source`：
  - `auto`（默认）：优先通过 AkShare 拉取真实 A股前复权数据；若离线或上游限流则自动降级为内置模拟数据。
  - `akshare`：强制使用 AkShare。
  - `mock`：强制使用内置仿真 A股日线数据（离线/快速验证推荐）。
- `backtest.limit_check_mode`：
  - `open`（默认）：按 T+1 成交日开盘价是否涨停/跌停决定是否可买入/卖出。
  - `open_or_close`：开盘或收盘任一触及涨跌停均限制撮合（更保守）。
- `costs`：买入/卖出佣金、最低 5 元佣金、0.05% 卖出印花税、0.001% 双向过户费、单边滑点 bps。
- `risk`：单票上限、总仓位上限、固定止损、移动止盈及激活阈值、最大回撤熔断阈值与告警日志路径。

---

## 五、运行方式

### 1. 启动交互式中文 Web 可视化界面（推荐）

系统内置基于 **Streamlit + Plotly** 的中文可视化研究与回测界面，直接复用底层数据、策略、回测与风控引擎：

```bash
streamlit run app.py
```

启动后默认在本地 `http://localhost:8501` 访问，界面包含：
- **左侧参数配置栏**：切换数据源（AkShare 实时/缓存 或 内置模拟数据）、勾选/手动输入 6 位 A股代码（支持 `ST:000001` 标记）、基准指数、回测日期、初始资金、双均线与成交量过滤开关、交易成本与风控参数，并提供「更新本地数据」和「开始回测」按钮；
- **顶部 KPI 指标卡片**：总收益率、年化收益率、基准收益率、超额收益、最大回撤、夏普比率、胜率、盈亏比、总成交笔数；
- **四大交互式标签页**：
  1. **资金曲线**：策略净值 vs 沪深300 基准归一化/收益率曲线与动态回撤联动图（支持缩放、悬停查看精确值与时间范围快捷切换）；
  2. **个股买卖点**：红涨绿跌交互式日 K 线 + 快慢均线 + 成交量柱状图，叠加 T 日收盘信号与 T+1 开盘买卖点（`B`/`S`）；
  3. **成交明细**：支持按股票代码、买卖方向、来源筛选，并支持一键导出 UTF-8-SIG 格式 CSV；
  4. **风控与日志**：汇总展示固定止损、移动止盈、回撤熔断、T+1 锁定、涨跌停无法成交及停牌跳过等完整记录。

### 2. 命令行一键运行（增量更新 + 回测 + 报告生成）

```bash
python main.py run
```

### 3. 单独增量更新本地 SQLite 缓存

```bash
python main.py update
# 强制全量重拉（例如个股新除权除息后重对齐前复权因子）：
python main.py update --force-refresh
```

### 4. 仅使用本地缓存运行回测

```bash
python main.py backtest --no-update
```

### 5. 使用内置模拟数据离线端到端运行

```bash
python main.py run --source mock --output-dir outputs_mock
```

### 6. 运行自动化单元测试

```bash
pytest -v
```

### 输出产物（默认位于 `outputs/`）

- `trades.csv`：完整逐笔成交明细（含信号日、成交日、滑点前后价格、佣金、印花税、过户费、单笔盈亏）
- `equity_curve.csv`：每日资金、持仓市值、净值、回撤、仓位占比与沪深300基准对比
- `rejected_orders.csv`：被 A股规则（涨跌停/停牌/T+1/资金不足）或风控熔断拦截的委托记录
- `summary_metrics.json`：结构化绩效评估指标
- `equity_curve.png`：三联对比图（策略 vs 沪深300 净值曲线、动态回撤曲线、每日仓位占比）
- `risk_alerts.log`：风控触发与熔断日志

---

## 六、如何新增自定义策略

系统通过 `BaseStrategy` + `@register_strategy` 装饰器解耦策略逻辑与回测引擎，新增策略只需 3 步：

1. 在 `strategy/` 目录下新建策略文件（例如 `strategy/rsi_reversion.py`）：

```python
from typing import Dict, List
import pandas as pd
from backtest.models import Position
from strategy.base import BaseStrategy, Signal, register_strategy


@register_strategy("rsi_reversion")
class RSIReversionStrategy(BaseStrategy):
    def prepare_data(self, market_data: Dict[str, pd.DataFrame]) -> Dict[str, pd.DataFrame]:
        period = int(self.params.get("rsi_period", 14))
        out = {}
        for sym, df in market_data.items():
            d = df.copy()
            delta = d["close"].diff()
            gain = delta.clip(lower=0).rolling(period).mean()
            loss = (-delta.clip(upper=0)).rolling(period).mean()
            rs = gain / loss.replace(0, pd.NA)
            d["rsi"] = 100 - (100 / (1 + rs))
            out[sym] = d
        return out

    def generate_signals(
        self,
        current_date: pd.Timestamp,
        history: Dict[str, pd.DataFrame],
        positions: Dict[str, Position],
        cash: float,
        total_equity: float,
    ) -> List[Signal]:
        signals: List[Signal] = []
        oversold = float(self.params.get("oversold", 30))
        overbought = float(self.params.get("overbought", 70))

        for sym, hist in history.items():
            if hist.empty:
                continue
            curr = hist.iloc[-1]
            if pd.Timestamp(curr["date"]) != current_date or bool(curr["is_suspended"]):
                continue
            if pd.isna(curr["rsi"]):
                continue
            holding = positions[sym].total_shares if sym in positions else 0
            if holding == 0 and curr["rsi"] < oversold:
                signals.append(Signal(date=current_date, symbol=sym, action="BUY", reason="RSI超卖"))
            elif holding > 0 and curr["rsi"] > overbought:
                signals.append(Signal(date=current_date, symbol=sym, action="SELL", reason="RSI超买"))
        return signals
```

2. 在 `strategy/__init__.py` 中导入新策略类使其自动注册：

```python
from strategy.rsi_reversion import RSIReversionStrategy
```

3. 在 `config/settings.yaml` 中切换策略名与参数即可直接运行：

```yaml
strategy:
  name: "rsi_reversion"
  params:
    rsi_period: 14
    oversold: 30
    overbought: 70
```

> **提示**：同样可以通过继承 `risk/alerts.py` 中的 `BaseAlertHandler`，接入企业微信、钉钉机器人、飞书或邮件推送，无需改动回测与风控核心逻辑。

---

## 七、Streamlit Community Cloud 免费部署教程

本项目已针对 **Streamlit Community Cloud** 完成开箱即用适配（精简 Linux 依赖、`runtime.txt` 指定 Python 3.11、预置 `storage/market_data.db` 离线缓存、公网安全 `config.toml` 以及可选密码保护）。

### 第 1 步：将项目上传至 GitHub

1. 在 GitHub 上新建一个仓库（Public 或 Private 均可，例如 `a-share-quant`）。
2. 在本地项目根目录执行以下命令推送代码（`.gitignore` 已自动排除 `.venv/`、`__pycache__/`、`outputs/` 和 `.streamlit/secrets.toml`，同时**保留** `storage/market_data.db` 以便云端首次启动秒开）：

```bash
cd a_share_quant
git init
git branch -M main
git add .
git commit -m "feat: 初始化 A股量化研究与回测系统（支持 Streamlit Cloud 部署）"
git remote add origin https://github.com/<你的GitHub用户名>/<你的仓库名>.git
git push -u origin main
```

> 如果您不想使用命令行，也可以直接解压项目打包好的 `a_share_quant_streamlit_deploy.zip`，在 GitHub 网页端通过 **Add file → Upload files** 上传全部文件。

### 第 2 步：在 Streamlit Community Cloud 创建并部署应用

1. 访问 [https://share.streamlit.io](https://share.streamlit.io) 并使用 GitHub 账号登录。
2. 点击右上角 **Create app（或 New app）** → 选择 **Deploy a public app from GitHub**（或连接私有仓库）。
3. 填写部署配置：
   - **Repository**：选择 `<你的GitHub用户名>/<你的仓库名>`
   - **Branch**：`main`
   - **Main file path**：填写 **`app.py`**
4. 点击展开 **Advanced settings...**：
   - **Python version**：选择 **`3.11`**（与仓库中 `runtime.txt` 一致）
   - 如需开启访问密码，可直接在此处的 **Secrets** 框内配置（见第 3 步），也可以部署后再随时修改。
5. 点击 **Deploy!**，等待约 1～2 分钟安装依赖后，系统将自动分配一个 `https://<你的应用名>.streamlit.app` 公网访问地址。

### 第 3 步：配置可选访问密码（Secrets）

默认情况下**无需配置任何 Secrets**，部署完成后即可直接访问看板。如果您希望限制只有知道密码的人才能查看：

1. 在 Streamlit Cloud 控制台打开您的应用，点击右下角 **Manage app** → 右上角菜单 **Settings** → **Secrets**。
2. 输入以下 TOML 配置并点击 **Save**：

```toml
APP_PASSWORD = "请替换为你的强密码"
```

3. 保存后应用会自动重启并展示中文密码验证页；若以后希望重新开放访问，只需删掉 `APP_PASSWORD` 这一行并保存即可。

### 第 4 步：启用工作日盘后自动更新缓存（可选）

由于 Streamlit Community Cloud 位于海外机房，在线实时抓取国内 AkShare 行情偶发超时或限流。为此，本项目已内置两重保障：

1. **优先读取仓库自带 SQLite 缓存**：默认打开页面时零网络请求秒出图表；即使在海外机房点击刷新遇限流，也会自动回退到本地缓存或模拟数据并给出中文提示，不会报错白屏。
2. **GitHub Actions 盘后自动增量更新**：仓库已包含 `.github/workflows/update_data.yml`，默认在**每个工作日（周一至周五）北京时间 16:00（UTC 08:00）** 自动拉取最新前复权日线并提交回 `storage/market_data.db`。
   - 请在 GitHub 仓库的 **Settings → Actions → General → Workflow permissions** 中勾选 **Read and write permissions** 并保存，即可让工作流自动提交更新后的缓存文件。
   - 您也可以随时在仓库的 **Actions** 页面手动点击 **Run workflow** 立即触发一次增量更新（或勾选 `force_refresh` 校准除权因子）。

