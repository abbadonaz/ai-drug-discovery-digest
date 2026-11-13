from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
import time
import math
import re

from digest_core.utils import load_json, save_json


MAX_RETRY_ATTEMPTS = 3
MAX_RETRY_DELAY_SECONDS = 5.0


def _valid_signature(value):
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


@dataclass(frozen=True)
class CacheEntry:
    value: list[dict]
    created_at: datetime

    @property
    def is_available(self):
        return bool(self.value)


class JsonSourceCache:
    def __init__(self, cache_dir="data/source_cache"):
        self.cache_dir = Path(cache_dir)

    def get(self, key: str, ttl_hours: int | None = None, *, compatibility_signature: str | None = None) -> CacheEntry | None:
        if not _valid_signature(compatibility_signature):
            return None
        payload = load_json(self.cache_dir / f"{key}.json", default={})
        if not isinstance(payload, dict) or "value" not in payload:
            return None
        if payload.get("compatibility_signature") != compatibility_signature:
            return None

        try:
            created_at = datetime.fromisoformat(payload.get("created_at", ""))
        except (ValueError, TypeError):
            return None
        if created_at.tzinfo is None or not isinstance(payload["value"], list) or created_at > datetime.now(timezone.utc):
            return None

        if ttl_hours is not None:
            expires_at = created_at + timedelta(hours=ttl_hours)
            if expires_at < datetime.now(timezone.utc):
                return None

        return CacheEntry(value=payload.get("value") or [], created_at=created_at)

    def get_stale(self, key: str, *, compatibility_signature: str | None = None) -> CacheEntry | None:
        return self.get(key, ttl_hours=None, compatibility_signature=compatibility_signature)

    def set(self, key: str, value: list[dict], *, compatibility_signature: str | None = None):
        if compatibility_signature is not None and not _valid_signature(compatibility_signature):
            raise ValueError("A SHA-256 compatibility signature is required")
        metadata = {"compatibility_signature": compatibility_signature} if compatibility_signature is not None else {}
        save_json(
            {
                "created_at": datetime.now(timezone.utc).isoformat(),
                "value": value,
                **metadata,
            },
            self.cache_dir / f"{key}.json",
        )


def validate_retry_budget(attempts, base_delay_seconds=1.0):
    if isinstance(attempts, bool) or not isinstance(attempts, int) or not 1 <= attempts <= MAX_RETRY_ATTEMPTS:
        raise ValueError("Retry attempts must be an integer from one to three")
    if (isinstance(base_delay_seconds, bool) or not isinstance(base_delay_seconds, (int, float))
            or not math.isfinite(base_delay_seconds) or not 0 <= base_delay_seconds <= MAX_RETRY_DELAY_SECONDS):
        raise ValueError("Retry delay must be finite and between zero and five seconds")


def retry_call(func, attempts=2, base_delay_seconds=1.0, *, should_retry=None):
    validate_retry_budget(attempts, base_delay_seconds)
    last_error = None

    for attempt in range(1, attempts + 1):
        try:
            return func()
        except Exception as error:
            last_error = error
            if attempt >= attempts or (should_retry is not None and not should_retry(error)):
                break
            time.sleep(min(base_delay_seconds * attempt, MAX_RETRY_DELAY_SECONDS))

    raise last_error
