# A股选股、盘中盯盘与买卖信号提醒系统

基于 **Python + Streamlit + Plotly + AkShare** 构建的简体中文 A股多因子条件选股、自选股盘中定时盯盘与买卖信号实时提醒系统（同时保留事件驱动历史回测引擎作为辅助研究模块），开箱即支持本地运行与 **Streamlit Community Cloud** 一键免费部署。

---

## 一、核心功能一览

1. **📡 自选股盘中盯盘（定时自动刷新）**：
   - 支持手动输入 6 位代码增删自选股、从选股结果一键加入，并持久化保存至 `storage/watchlist.json`（首次启动预置 5 只常见标的样例）。
   - 使用 Streamlit 原生 `@st.fragment(run_every=...)` 实现局部定时自动刷新（支持 1 / 2 / 3 / 5 分钟及「立即刷新」），盘中持续扫描不卡死页面。
   - 实时展示最新价、涨跌幅、今开/最高/最低、成交额、换手率、量比、动态 PE、总市值、当前监控状态与距触发价差距；点击任意自选股即可查看 **Plotly 交互走势图**（叠加突破买入价/低吸价/止盈价/止损价参考虚线）。

2. **🔔 灵活买卖信号规则与网页提醒列表**：
   - 支持为每只自选股单独配置：
     - **买入信号**：向上突破买入价、向下跌破低吸价、日内涨幅 ≥ X%、实时量比 ≥ X、放量拉升组合（涨幅 & 量比同时满足）；
     - **卖出/风控信号**：达到止盈价、跌破止损价、日内跌幅 ≤ -X%。
   - 触发后在页面顶部弹出醒目横幅与 Toast 通知，并按时间倒序写入提醒列表（🔴 买入信号 / 🟢 卖出风控信号），支持「全部标记已读 / 清空记录 / 导出 CSV」以及**同一分钟防重复刷屏**。

3. **🔎 自定义条件选股器（5,500+ 只全市场 A股）**：
   - 优先通过 AkShare 获取 A股全市场行情快照（东方财富 -> 腾讯证券自动容错），海外限流或断网时自动回退至本地缓存 `storage/market_snapshot_cache.csv` 或内置模拟全市场快照，并在顶部醒目标注 **实时 / 缓存 / 模拟** 状态与更新时间。
   - 支持按板块（主板/创业板/科创板/北交所/剔除 ST）、行业、关键词/代码、涨跌幅、成交额、成交量、换手率、量比、总市值/流通市值、动态 PE（含剔除亏损股 PE ≤ 0）、PB 多维度筛选与排序，支持勾选一键加入自选股及导出 CSV。

4. **📊 历史回测（辅助标签页 + CLI）**：
   - 完整保留严格遵循 A股交易规则（T+1、分板块 5%/10%/20% 涨跌停、前复权 `qfq`、停牌过滤、100 股整手、最低 5 元佣金/印花税/过户费/滑点、防未来函数）的回测引擎，既可在网页第 4 个辅助标签页中按需运行，也可通过 `python main.py run` 命令行使用。

---

## 二、目录结构

```text
a_share_quant/
├── app.py                        # Streamlit + Plotly 中文交互主入口（选股 / 盯盘 / 提醒 / 辅助回测）
├── screener/
│   ├── snapshot.py               # 全市场行情快照与自选股毫秒级实时报价（实时 -> 缓存 -> 模拟三层兜底）
│   ├── filters.py                # 多因子条件选股与排序引擎
│   └── mock_market.py            # 内置全板块仿真行情生成器（含盘中微幅波动）
├── monitor/
│   ├── models.py                 # WatchlistItem / SignalRule / AlertEvent 数据模型
│   ├── store.py                  # 自选股与提醒事件本地 JSON 持久化（storage/watchlist.json）
│   ├── engine.py                 # 买卖信号规则扫描与同分钟防重复刷屏引擎
│   └── charts.py                 # 自选股交互走势图（叠加突破/低吸/止盈/止损参考线）
├── data/                         # 历史前复权日线拉取与 SQLite 增量缓存
├── strategy/                     # 策略基类与双均线+量能过滤示例策略
├── backtest/                     # A股事件驱动回测引擎与交易规则模块
├── risk/                         # 组合与个股风控及告警接口
├── report/                       # 绩效指标、静态报告、Plotly 图表与辅助回测视图
├── storage/
│   ├── market_snapshot_cache.csv # 预置全市场 5,500+ A股快照缓存（云端秒开）
│   ├── market_snapshot_meta.json # 快照时间戳元数据
│   ├── market_data.db            # 预置历史前复权日线 SQLite 缓存
│   └── watchlist.json            # 自选股与个股买卖规则配置
├── .github/workflows/
│   └── update_data.yml           # 工作日 16:00（北京时间）自动更新全市场快照与历史缓存
├── .streamlit/
│   ├── config.toml               # Streamlit Cloud 公网安全配置与主题
│   └── secrets.toml.example      # 可选 APP_PASSWORD 密码保护示例
├── tests/
│   ├── test_a_share_rules.py     # A股回测规则与增量缓存测试
│   └── test_screener_and_monitor.py # 选股器、自选股、信号判定与断网降级测试
├── main.py                       # 历史回测命令行入口
├── requirements.txt              # 云端精简运行依赖
├── requirements-dev.txt          # 本地测试依赖（含 pytest）
├── runtime.txt                   # 指定 Python 3.11
└── .gitignore
```

---

## 三、本地安装与运行

```bash
cd a_share_quant
python3 -m venv .venv
source .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -r requirements.txt

# 启动中文 Web 交互系统（选股 + 盯盘 + 信号提醒）
streamlit run app.py
```

运行全部单元测试（含回测规则、选股器与盘中信号引擎）：

```bash
pip install -r requirements-dev.txt
pytest -v
```

运行命令行历史回测：

```bash
python main.py run
```

---

## 四、Streamlit Community Cloud 免费部署与更新教程

### 1. 首次推送或更新至 GitHub

```bash
cd a_share_quant
git init                                          # 若已有仓库则跳过此行
git branch -M main
git add .
git commit -m "feat: 重构为 A股选股、盘中盯盘与买卖信号提醒系统"
git remote add origin https://github.com/<你的用户名>/<你的仓库名>.git   # 若已关联则跳过
git push -u origin main
```

> 若在已有 Streamlit Cloud 仓库上覆盖更新，直接 `git add . && git commit -m "..." && git push`，Streamlit Cloud 会在 1 分钟内自动重新构建并生效。

### 2. 在 Streamlit Community Cloud 创建应用

1. 访问 [https://share.streamlit.io](https://share.streamlit.io) 登录 GitHub。
2. 点击 **Create app** → 选择对应仓库与 `main` 分支：
   - **Main file path**：填写 **`app.py`**
   - **Advanced settings → Python version**：选择 **`3.11`**
3. 点击 **Deploy!** 等待依赖安装完成即可获取公网访问 URL。

### 3. 可选访问密码保护（Secrets）

默认无需配置即可公开访问。如需密码保护，在 **App settings → Secrets** 添加：

```toml
APP_PASSWORD = "请替换为你的密码"
```

保存后自动启用中文登录验证页；删除该行即恢复免密访问。

### 4. 工作日盘后自动更新数据（GitHub Actions）

仓库已内置 `.github/workflows/update_data.yml`，每个工作日北京时间 16:00（UTC 08:00）自动更新 `storage/market_snapshot_cache.csv` 与 `storage/market_data.db`。请在 GitHub 仓库 **Settings → Actions → General → Workflow permissions** 开启 **Read and write permissions**，也可在 Actions 页面点击 **Run workflow** 手动触发。
