from __future__ import annotations
import os
import tomllib
from dataclasses import dataclass, fields
from pathlib import Path
from app.core.models import SUPPORTED_INSTRUMENTS, SUPPORTED_TIMEFRAMES
APP_NAME = 'DeepcoinAlerter'

def default_data_dir() -> 'Path':
    override = os.getenv('DEEPCOIN_ALERTER_DATA_DIR')
    if override:
        return Path(override)
    if os.name == 'nt' and os.getenv('LOCALAPPDATA'):
        return Path(os.environ['LOCALAPPDATA']) / APP_NAME
    return Path.home() / f'.{APP_NAME.lower()}'

@dataclass(slots=True)
class AppConfig:
    rest_base_url: 'str' = 'https://api.deepcoin.com'
    websocket_url: 'str' = ''
    instruments: 'tuple[str, ...]' = SUPPORTED_INSTRUMENTS
    timeframes: 'tuple[str, ...]' = SUPPORTED_TIMEFRAMES
    request_timeout_seconds: 'float' = 20.0
    rest_poll_seconds: 'float' = 15.0
    history_limit: 'int' = 300
    max_candles_per_series: 'int' = 5000
    alert_cooldown_minutes: 'int' = 30
    starting_equity: 'float' = 10000.0
    taker_fee_rate: 'float' = 0.0006
    slippage_bps: 'float' = 2.0
    funding_rate_per_8h: 'float' = 0.0
    data_dir: 'Path | None' = None
    def __post_init__(self) -> 'None':
        if self.data_dir is None:
            self.data_dir = default_data_dir()
            return
        self.data_dir = Path(self.data_dir)

    @property
    def database_path(self) -> 'Path':
        return self.data_dir / 'deepcoin_alerter.db'


def load_config(config_path: 'Path | None'=None) -> 'AppConfig':
    path = config_path or Path.cwd() / 'config.toml'
    if not path.exists():
        return AppConfig()
    with path.open('rb') as handle:
        raw = tomllib.load(handle)
    allowed = {item.name for item in fields(AppConfig)}
    values = {key: value for key, value in raw.items() if key in allowed}
    for key in ('instruments', 'timeframes'):
        if key in values:
            values[key] = tuple(values[key])
    return AppConfig(**values)

