"""Runtime settings, read from the environment and an optional .env file."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

DEFAULT_OUTPUT = "./tango-data"
DEFAULT_BASE_URL = "https://tango.makegov.com"


def _int(name: str, default: int) -> int:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def find_config_dir(explicit: str | None = None) -> Path:
    """Locate the folder that holds endpoints.yaml and shapes/.

    Order: explicit argument, TANGO_CONFIG_DIR, ./config in the working directory,
    then the copy bundled inside the installed package.
    """
    candidates: list[Path] = []
    if explicit:
        candidates.append(Path(explicit))
    if os.getenv("TANGO_CONFIG_DIR"):
        candidates.append(Path(os.environ["TANGO_CONFIG_DIR"]))
    candidates.append(Path.cwd() / "config")
    here = Path(__file__).resolve().parent
    candidates.append(here / "_config")
    candidates.append(here.parent.parent / "config")  # running from a source checkout
    for path in candidates:
        if (path / "endpoints.yaml").is_file():
            return path
    raise FileNotFoundError("Could not find endpoints.yaml. Set TANGO_CONFIG_DIR or run from the repository root.")


@dataclass
class Settings:
    """Everything the CLI needs, resolved once per invocation."""

    api_key: str | None
    output: str = DEFAULT_OUTPUT
    base_url: str = DEFAULT_BASE_URL
    config_dir: Path = field(default_factory=lambda: find_config_dir())
    log_dir: str = "./logs"
    part_rows: int = 10_000
    page_limit: int = 100
    daily_reserve_pct: int = 30
    first_fiscal_year: int = 2000
    alert_webhook: str | None = None
    burst_per_minute: int = 100
    lock_minutes: int = 10
    max_wait_seconds: int = 120
    light_checks: bool = False

    @classmethod
    def load(
        cls,
        output: str | None = None,
        config_dir: str | None = None,
        env_file: str | None = None,
    ) -> Settings:
        load_dotenv(env_file or os.getenv("TANGO_ENV_FILE") or ".env", override=False)
        return cls(
            api_key=os.getenv("TANGO_API_KEY"),
            output=output or os.getenv("TANGO_OUTPUT") or DEFAULT_OUTPUT,
            base_url=os.getenv("TANGO_BASE_URL") or DEFAULT_BASE_URL,
            config_dir=find_config_dir(config_dir),
            log_dir=os.getenv("TANGO_LOG_DIR") or "./logs",
            part_rows=_int("TANGO_PART_ROWS", 10_000),
            page_limit=min(_int("TANGO_PAGE_LIMIT", 100), 100),
            daily_reserve_pct=_int("TANGO_DAILY_RESERVE_PCT", 30),
            first_fiscal_year=_int("TANGO_FIRST_FY", 2000),
            alert_webhook=os.getenv("TANGO_ALERT_WEBHOOK") or None,
            burst_per_minute=_int("TANGO_BURST_PER_MINUTE", 100),
            lock_minutes=_int("TANGO_LOCK_MINUTES", 10),
            max_wait_seconds=_int("TANGO_MAX_WAIT_SECONDS", 120),
            light_checks=os.getenv("TANGO_LIGHT_CHECKS", "").lower() in ("1", "true", "yes"),
        )
