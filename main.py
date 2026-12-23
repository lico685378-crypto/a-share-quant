#!/usr/bin/env python3
"""A股量化研究与回测系统（MVP）统一命令行入口。

常用命令：
  python main.py update                   # 增量更新本地 SQLite 行情缓存
  python main.py backtest                 # 运行回测并生成报告（缺数据自动补齐）
  python main.py run                      # 一键执行：数据更新 -> 回测 -> 报告生成
  python main.py run --source mock        # 使用内置模拟 A股数据离线运行全流程
"""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import List, Optional

# 确保从任意工作目录执行 main.py 均可正确导入项目内模块
PROJECT_ROOT = Path(__file__).resolve().parent
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backtest.engine import AShareBacktestEngine
from config.loader import SystemConfig, load_config
from data.manager import DataManager
from report.reporter import BacktestReporter
from strategy import create_strategy


def _setup_logging(verbose: bool = False) -> None:
    level = logging.DEBUG if verbose else logging.INFO
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s - %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )


def _cmd_update(config: SystemConfig, args: argparse.Namespace) -> None:
    dm = DataManager(config)
    source_used, stats_list = dm.update_all(
        source_override=args.source,
        start_date=args.start_date,
        end_date=args.end_date,
        force_refresh=args.force_refresh,
    )
    print(f"\n数据更新完成（实际数据源: {source_used}，数据库: {config.data.resolved_db_path(config.base_dir)}）:")
    for st in stats_list:
        ranges_desc = (
            ", ".join(f"{a}~{b}" for a, b in st.fetched_ranges)
            if st.fetched_ranges
            else "命中本地缓存（无增量拉取）"
        )
        print(
            f"  - [{st.asset_type:<5}] {st.symbol}: 拉取区间=[{ranges_desc}] | "
            f"本次写入={st.rows_written} 行 | 本地累计={st.total_cached_rows} 行"
        )


def _cmd_backtest(config: SystemConfig, args: argparse.Namespace, auto_update: bool) -> None:
    if args.start_date:
        config.backtest.start_date = args.start_date
    if args.end_date:
        config.backtest.end_date = args.end_date
    if args.output_dir:
        config.report.output_dir = args.output_dir
        config.risk.alert_log_path = str(Path(args.output_dir) / "risk_alerts.log")

    dm = DataManager(config)
    source_used, stock_data, benchmark_df = dm.load_market_data(
        source_override=args.source,
        start_date=config.backtest.start_date,
        end_date=config.backtest.end_date,
        auto_update=auto_update,
        force_refresh=getattr(args, "force_refresh", False),
    )

    strategy = create_strategy(config.strategy.name, config.strategy.params)
    engine = AShareBacktestEngine(
        config=config,
        strategy=strategy,
        console_alerts=not args.quiet_alerts,
    )
    result = engine.run(
        stock_data=stock_data,
        benchmark_df=benchmark_df,
        data_source_used=source_used,
    )

    reporter = BacktestReporter(config)
    report_bundle = reporter.generate(result)
    print("\n" + reporter.format_console_summary(report_bundle["metrics"], report_bundle["artifacts"]))


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="a-share-quant",
        description="可扩展的 A股量化研究与回测系统 (MVP)",
    )
    parser.add_argument(
        "-c",
        "--config",
        default=str(PROJECT_ROOT / "config" / "settings.yaml"),
        help="YAML 配置文件路径（默认 config/settings.yaml）",
    )
    parser.add_argument(
        "-v",
        "--verbose",
        action="store_true",
        help="输出更详细的调试日志",
    )

    subparsers = parser.add_subparsers(dest="command")

    # 共有参数工厂
    def add_common_args(p: argparse.ArgumentParser, with_bt_opts: bool = False) -> None:
        p.add_argument(
            "--source",
            choices=["auto", "akshare", "mock"],
            default=None,
            help="覆盖配置中的数据源（auto / akshare / mock）",
        )
        p.add_argument("--start-date", default=None, help="覆盖起始日期 (YYYY-MM-DD)")
        p.add_argument("--end-date", default=None, help="覆盖结束日期 (YYYY-MM-DD)")
        p.add_argument(
            "--force-refresh",
            action="store_true",
            help="强制全量重拉（用于除权除息后重对齐前复权因子）",
        )
        if with_bt_opts:
            p.add_argument("--output-dir", default=None, help="覆盖回测报告输出目录")
            p.add_argument(
                "--quiet-alerts",
                action="store_true",
                help="静默控制台风控告警（仍写入 risk_alerts.log）",
            )

    p_update = subparsers.add_parser("update", help="增量更新本地 SQLite 历史行情缓存")
    add_common_args(p_update, with_bt_opts=False)

    p_bt = subparsers.add_parser("backtest", help="执行回测并生成绩效报告")
    add_common_args(p_bt, with_bt_opts=True)
    p_bt.add_argument(
        "--no-update",
        action="store_true",
        help="仅使用本地 SQLite 已有缓存，不触发增量拉取",
    )

    p_run = subparsers.add_parser("run", help="一键执行：增量更新数据 + 回测 + 报告生成")
    add_common_args(p_run, with_bt_opts=True)

    return parser


def main(argv: Optional[List[str]] = None) -> int:
    parser = build_parser()
    raw_argv = list(sys.argv[1:] if argv is None else argv)

    # 若未显式传入子命令（例如直接执行 python main.py），默认进入 run 子命令
    if not raw_argv or raw_argv[0].startswith("-"):
        if "-h" not in raw_argv and "--help" not in raw_argv:
            raw_argv = ["run"] + raw_argv

    args = parser.parse_args(raw_argv)
    _setup_logging(verbose=args.verbose)
    config = load_config(args.config)

    if args.command == "update":
        _cmd_update(config, args)
    elif args.command == "backtest":
        _cmd_backtest(config, args, auto_update=not args.no_update)
    elif args.command == "run":
        _cmd_update(config, args)
        _cmd_backtest(config, args, auto_update=False)
    else:
        parser.print_help()
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
