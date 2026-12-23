"""配置加载模块：读取 YAML 配置并转换为强类型 dataclass 结构。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List

import yaml

PROJECT_ROOT = Path(__file__).resolve().parent.parent


@dataclass
class SymbolSpec:
    code: str
    name: str = ""
    is_st: bool = False


@dataclass
class BenchmarkConfig:
    code: str = "000300"
    name: str = "沪深300"


@dataclass
class DataConfig:
    source: str = "auto"  # auto | akshare | mock
    adjust: str = "qfq"
    db_path: str = "storage/market_data.db"
    start_date: str = "2022-01-01"
    end_date: str = "2024-12-31"
    mock_seed: int = 42

    def resolved_db_path(self, base_dir: Path = PROJECT_ROOT) -> Path:
        p = Path(self.db_path)
        return p if p.is_absolute() else (base_dir / p)


@dataclass
class BacktestConfig:
    start_date: str = "2022-01-01"
    end_date: str = "2024-12-31"
    initial_cash: float = 1_000_000.0
    execution_price: str = "open"  # open | close
    limit_check_mode: str = "open"  # open | open_or_close
    risk_exit_next_open: bool = True


@dataclass
class CostConfig:
    buy_commission_rate: float = 0.00025
    sell_commission_rate: float = 0.00025
    min_commission: float = 5.0
    stamp_duty_rate: float = 0.0005
    transfer_fee_rate: float = 0.00001
    slippage_bps: float = 5.0


@dataclass
class StrategyConfig:
    name: str = "ma_volume"
    params: Dict[str, Any] = field(default_factory=dict)


@dataclass
class RiskConfig:
    max_single_position_pct: float = 0.35
    max_total_position_pct: float = 0.90
    stop_loss_pct: float = 0.08
    trailing_stop_pct: float = 0.10
    trailing_stop_activation_pct: float = 0.05
    max_drawdown_circuit_breaker: float = 0.15
    halt_buy_on_circuit_breaker: bool = True
    alert_log_path: str = "outputs/risk_alerts.log"

    def resolved_alert_log_path(self, base_dir: Path = PROJECT_ROOT) -> Path:
        p = Path(self.alert_log_path)
        return p if p.is_absolute() else (base_dir / p)


@dataclass
class ReportConfig:
    output_dir: str = "outputs"
    risk_free_rate: float = 0.02
    trading_days_per_year: int = 252
    save_plots: bool = True

    def resolved_output_dir(self, base_dir: Path = PROJECT_ROOT) -> Path:
        p = Path(self.output_dir)
        return p if p.is_absolute() else (base_dir / p)


@dataclass
class SystemConfig:
    symbols: List[SymbolSpec]
    benchmark: BenchmarkConfig
    data: DataConfig
    backtest: BacktestConfig
    costs: CostConfig
    strategy: StrategyConfig
    risk: RiskConfig
    report: ReportConfig
    base_dir: Path = PROJECT_ROOT

    @property
    def symbol_codes(self) -> List[str]:
        return [s.code for s in self.symbols]

    @property
    def symbol_map(self) -> Dict[str, SymbolSpec]:
        return {s.code: s for s in self.symbols}


def _normalize_symbol(code: str) -> str:
    return str(code).strip().zfill(6)


def load_config(config_path: str | Path | None = None) -> SystemConfig:
    """加载 YAML 配置文件并进行基础参数校验。"""
    path = Path(config_path) if config_path else (PROJECT_ROOT / "config" / "settings.yaml")
    if not path.is_absolute():
        path = (Path.cwd() / path).resolve()
        if not path.exists():
            path = (PROJECT_ROOT / config_path).resolve()  # type: ignore[arg-type]

    if not path.exists():
        raise FileNotFoundError(f"配置文件不存在: {path}")

    with path.open("r", encoding="utf-8") as f:
        raw = yaml.safe_load(f) or {}

    raw_symbols = raw.get("universe", {}).get("symbols", [])
    symbols: List[SymbolSpec] = []
    for item in raw_symbols:
        if isinstance(item, str):
            symbols.append(SymbolSpec(code=_normalize_symbol(item)))
        elif isinstance(item, dict):
            code = _normalize_symbol(item["code"])
            name = str(item.get("name", ""))
            is_st = bool(item.get("is_st", "ST" in name.upper()))
            symbols.append(SymbolSpec(code=code, name=name, is_st=is_st))
        else:
            raise ValueError(f"无法解析标的池配置项: {item}")

    if not symbols:
        raise ValueError("universe.symbols 不能为空")

    bench_raw = raw.get("benchmark", {})
    benchmark = BenchmarkConfig(
        code=_normalize_symbol(bench_raw.get("code", "000300")),
        name=str(bench_raw.get("name", "沪深300")),
    )

    data_cfg = DataConfig(**raw.get("data", {}))
    bt_cfg = BacktestConfig(**raw.get("backtest", {}))
    cost_cfg = CostConfig(**raw.get("costs", {}))
    strat_raw = raw.get("strategy", {})
    strat_cfg = StrategyConfig(
        name=str(strat_raw.get("name", "ma_volume")),
        params=dict(strat_raw.get("params", {})),
    )
    risk_cfg = RiskConfig(**raw.get("risk", {}))
    report_cfg = ReportConfig(**raw.get("report", {}))

    if data_cfg.source not in {"auto", "akshare", "mock"}:
        raise ValueError(f"不支持的数据源配置 data.source={data_cfg.source}")
    if data_cfg.adjust != "qfq":
        raise ValueError("当前系统强制要求前复权 (qfq) 数据，请保持 data.adjust='qfq'")
    if bt_cfg.initial_cash <= 0:
        raise ValueError("backtest.initial_cash 必须大于 0")
    if bt_cfg.execution_price not in {"open", "close"}:
        raise ValueError(f"不支持的成交价配置 backtest.execution_price={bt_cfg.execution_price}")
    if bt_cfg.limit_check_mode not in {"open", "open_or_close"}:
        raise ValueError(f"不支持的涨跌停判定配置 backtest.limit_check_mode={bt_cfg.limit_check_mode}")

    return SystemConfig(
        symbols=symbols,
        benchmark=benchmark,
        data=data_cfg,
        backtest=bt_cfg,
        costs=cost_cfg,
        strategy=strat_cfg,
        risk=risk_cfg,
        report=report_cfg,
        base_dir=PROJECT_ROOT,
    )
