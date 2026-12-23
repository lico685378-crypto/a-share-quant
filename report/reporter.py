"""回测报告生成与可视化模块：输出控制台摘要、CSV 明细、JSON 指标与净值对比图。"""

from __future__ import annotations

import json
import math
from pathlib import Path
from typing import Any, Dict

import matplotlib

matplotlib.use("Agg")
import matplotlib.dates as mdates
import matplotlib.pyplot as plt
from matplotlib import font_manager
import pandas as pd

from backtest.models import BacktestResult
from config.loader import SystemConfig
from report.metrics import compute_performance_metrics


def _configure_matplotlib_chinese_font() -> str:
    """自动检测并配置中文字体，避免图表中文乱码或负号异常。"""
    preferred = [
        "Noto Sans CJK SC",
        "Noto Serif CJK SC",
        "SimHei",
        "Microsoft YaHei",
        "PingFang SC",
        "Heiti SC",
        "WenQuanYi Micro Hei",
        "Source Han Sans SC",
    ]
    available_names = {f.name for f in font_manager.fontManager.ttflist}
    chosen = "DejaVu Sans"
    for name in preferred:
        if name in available_names:
            chosen = name
            break

    plt.rcParams["font.sans-serif"] = [chosen, "DejaVu Sans"]
    plt.rcParams["axes.unicode_minus"] = False
    return chosen


class BacktestReporter:
    """回测结果汇总、文件导出与图表绘制器。"""

    def __init__(self, config: SystemConfig) -> None:
        self.config = config
        self.output_dir = config.report.resolved_output_dir(config.base_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def generate(self, result: BacktestResult) -> Dict[str, Any]:
        """生成全部报告产物，返回指标字典与生成文件路径。"""
        metrics = compute_performance_metrics(
            result=result,
            risk_free_rate=self.config.report.risk_free_rate,
            trading_days_per_year=self.config.report.trading_days_per_year,
        )

        # 1. 导出完整成交明细 CSV（utf-8-sig 兼容 Excel 直接打开中文）
        trades_path = self.output_dir / "trades.csv"
        result.trades_df().to_csv(trades_path, index=False, encoding="utf-8-sig")

        # 2. 导出每日净值与基准对比 CSV
        equity_path = self.output_dir / "equity_curve.csv"
        merged_curve = pd.merge(
            result.equity_curve,
            result.benchmark_curve[
                ["date", "close", "benchmark_nav", "benchmark_daily_return", "benchmark_drawdown"]
            ].rename(columns={"close": "benchmark_close"}),
            on="date",
            how="left",
        )
        merged_curve["date"] = pd.to_datetime(merged_curve["date"]).dt.strftime("%Y-%m-%d")
        merged_curve.to_csv(equity_path, index=False, encoding="utf-8-sig")

        # 3. 导出被 A股规则/风控拦截的委托明细 CSV
        rejected_path = self.output_dir / "rejected_orders.csv"
        result.rejected_orders_df().to_csv(rejected_path, index=False, encoding="utf-8-sig")

        # 4. 导出指标 JSON
        metrics_path = self.output_dir / "summary_metrics.json"
        serializable_metrics = {
            k: ("inf" if isinstance(v, float) and math.isinf(v) else v)
            for k, v in metrics.items()
        }
        metrics_path.write_text(
            json.dumps(serializable_metrics, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

        # 5. 绘制策略 vs 沪深300 净值、回撤与仓位图
        chart_path: Path | None = None
        if self.config.report.save_plots:
            chart_path = self.output_dir / "equity_curve.png"
            self._plot_equity_comparison(result, metrics, chart_path)

        artifacts = {
            "trades_csv": str(trades_path),
            "equity_curve_csv": str(equity_path),
            "rejected_orders_csv": str(rejected_path),
            "summary_metrics_json": str(metrics_path),
            "equity_curve_png": str(chart_path) if chart_path else None,
            "risk_alerts_log": str(self.config.risk.resolved_alert_log_path(self.config.base_dir)),
        }
        return {"metrics": metrics, "artifacts": artifacts}

    def _plot_equity_comparison(
        self,
        result: BacktestResult,
        metrics: Dict[str, Any],
        save_path: Path,
    ) -> None:
        _configure_matplotlib_chinese_font()

        eq = result.equity_curve
        bench = result.benchmark_curve
        dates = pd.to_datetime(eq["date"])

        fig, (ax1, ax2, ax3) = plt.subplots(
            3,
            1,
            figsize=(12, 9),
            sharex=True,
            gridspec_kw={"height_ratios": [3.0, 1.4, 1.1]},
        )

        bench_name = f"{self.config.benchmark.name} ({self.config.benchmark.code})"
        title = (
            f"A股量化回测净值对比：策略 [{self.config.strategy.name}] vs {bench_name}\n"
            f"区间 {metrics['start_date']} ~ {metrics['end_date']} | 数据源: {metrics['data_source']} | "
            f"总收益 {metrics['total_return']*100:+.2f}% | 年化 {metrics['annual_return']*100:+.2f}% | "
            f"最大回撤 {metrics['max_drawdown']*100:.2f}% | 夏普 {metrics['sharpe_ratio']:.2f}"
        )
        fig.suptitle(title, fontsize=11.5, fontweight="bold", y=0.98)

        # Panel 1: 归一化净值曲线
        ax1.plot(dates, eq["nav"], label="策略净值", color="#1f77b4", linewidth=2.0)
        ax1.plot(
            dates,
            bench["benchmark_nav"],
            label=f"{bench_name} 净值",
            color="#ff7f0e",
            linewidth=1.6,
            linestyle="--",
        )
        ax1.axhline(1.0, color="#888888", linewidth=0.8, linestyle=":")
        ax1.set_ylabel("归一化净值")
        ax1.grid(True, linestyle="--", alpha=0.35)
        ax1.legend(loc="upper left", frameon=True)

        # Panel 2: 动态回撤对比
        ax2.fill_between(
            dates,
            -eq["drawdown"] * 100.0,
            0.0,
            color="#d62728",
            alpha=0.28,
            label="策略回撤 (%)",
        )
        ax2.plot(
            dates,
            -bench["benchmark_drawdown"] * 100.0,
            color="#ff7f0e",
            linewidth=1.1,
            linestyle="--",
            label="基准回撤 (%)",
        )
        ax2.set_ylabel("回撤 (%)")
        ax2.grid(True, linestyle="--", alpha=0.35)
        ax2.legend(loc="lower left", frameon=True)

        # Panel 3: 股票仓位占比
        ax3.fill_between(
            dates,
            0.0,
            eq["position_ratio"] * 100.0,
            color="#2ca02c",
            alpha=0.30,
            label="每日仓位占比 (%)",
        )
        ax3.axhline(
            self.config.risk.max_total_position_pct * 100.0,
            color="#2ca02c",
            linewidth=0.9,
            linestyle=":",
            label=f"总仓位上限 ({self.config.risk.max_total_position_pct*100:.0f}%)",
        )
        ax3.set_ylabel("仓位 (%)")
        ax3.set_ylim(0, 105)
        ax3.grid(True, linestyle="--", alpha=0.35)
        ax3.legend(loc="upper left", frameon=True)

        ax3.xaxis.set_major_locator(mdates.AutoDateLocator(minticks=6, maxticks=12))
        ax3.xaxis.set_major_formatter(mdates.DateFormatter("%Y-%m"))
        fig.autofmt_xdate(rotation=25)

        plt.tight_layout(rect=[0, 0, 1, 0.94])
        fig.savefig(save_path, dpi=150)
        plt.close(fig)

    @staticmethod
    def format_console_summary(metrics: Dict[str, Any], artifacts: Dict[str, Any]) -> str:
        pl_ratio = metrics["profit_loss_ratio"]
        pl_str = "∞ (无亏损平仓)" if math.isinf(pl_ratio) else f"{pl_ratio:.2f}"
        lines = [
            "=" * 68,
            "                  A股量化回测绩效报告 (MVP)",
            "=" * 68,
            f"回测区间        : {metrics['start_date']} ~ {metrics['end_date']} ({metrics['trading_days']} 个交易日)",
            f"实际数据源      : {metrics['data_source']}",
            f"初始资金        : ¥{metrics['initial_cash']:,.2f}",
            f"期末资产        : ¥{metrics['final_equity']:,.2f}",
            "-" * 68,
            f"策略总收益率    : {metrics['total_return'] * 100:+.2f}%",
            f"策略年化收益率  : {metrics['annual_return'] * 100:+.2f}%",
            f"沪深300总收益   : {metrics['benchmark_total_return'] * 100:+.2f}%",
            f"相对基准超额收益: {metrics['excess_total_return'] * 100:+.2f}%",
            f"最大回撤        : {metrics['max_drawdown'] * 100:.2f}% "
            f"({metrics['max_drawdown_start']} ~ {metrics['max_drawdown_end']})",
            f"年化波动率      : {metrics['annual_volatility'] * 100:.2f}%",
            f"夏普比率        : {metrics['sharpe_ratio']:.2f}",
            f"卡玛比率        : {metrics['calmar_ratio']:.2f}",
            "-" * 68,
            f"总成交笔数      : {metrics['total_executions']} (买 {metrics['buy_count']} / 卖 {metrics['closed_trades']})",
            f"胜率            : {metrics['win_rate'] * 100:.2f}% ({metrics['win_count']} 盈 / {metrics['loss_count']} 亏)",
            f"盈亏比          : {pl_str}",
            f"日均仓位        : {metrics['avg_position_ratio'] * 100:.2f}%",
            f"交易税费合计    : ¥{metrics['total_fees']:,.2f} "
            f"(佣金 ¥{metrics['total_commission']:,.2f} | 印花税 ¥{metrics['total_stamp_duty']:,.2f} | 过户费 ¥{metrics['total_transfer_fee']:,.2f})",
            f"估算滑点损耗    : ¥{metrics['total_slippage']:,.2f}",
            f"规则/风控拦截数 : {metrics['rejected_orders_count']} {metrics['rejected_breakdown']}",
            f"风控告警条数    : {metrics['risk_alerts_count']}",
            "-" * 68,
            "输出文件:",
        ]
        for key, path in artifacts.items():
            if path:
                lines.append(f"  - {key:<22}: {path}")
        lines.append("=" * 68)
        return "\n".join(lines)
