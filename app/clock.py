"""The one place that says what day it is.

"Today" follows APP_TIMEZONE, not UTC. Call clock.today() through the module, so a test can
patch it: monkeypatch.setattr(clock, "today", ...). Do not write `from app.clock import today`.
"""

from datetime import date, datetime
from functools import lru_cache
from zoneinfo import ZoneInfo

from app.config import get_settings


@lru_cache
def _zone() -> ZoneInfo:
    return ZoneInfo(get_settings().app_timezone)


def today() -> date:
    return datetime.now(_zone()).date()
