"""Rate limit per user — token bucket в памяти процесса (S51/feat-028; security §3).

Одна реплика = один бакет: при нескольких процессах лимит умножается на N —
граница этапа ADR-012 (общее хранилище, Valkey, в v1 не строится; см. security
§3). Восполнение непрерывное: rate = `rate_limit_user` / 60 токенов в секунду,
ёмкость = минутный лимит (первый запрос после простоя не наказывается).

Состояние — только для границы API: живёт в `AppRuntime` (composition, ruling
R2 canon-check), не в `Container` (его собирает и CLI, где guardrails нет).
"""

import math
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass

_SECONDS_PER_MINUTE = 60.0


@dataclass(slots=True)
class _Bucket:
    tokens: float
    updated: float


class UserRateLimiter:
    """Порт не нужен: хранилище фиксировано (память процесса) — ruling R2."""

    def __init__(
        self,
        *,
        per_minute: int,
        clock: Callable[[], float] = time.monotonic,
        max_buckets: int | None = None,
    ) -> None:
        if per_minute <= 0:
            raise ValueError("per_minute должен быть > 0")
        if max_buckets is not None and max_buckets <= 0:
            raise ValueError("max_buckets должен быть > 0 или None")
        self._capacity = float(per_minute)
        self._rate_per_s = per_minute / _SECONDS_PER_MINUTE
        self._clock = clock
        self._lock = threading.Lock()
        # Ключи бакетов: у /ask — user_id из проверенного токена (конечны), у
        # входа — имя из формы (недоверенно): для него задаётся max_buckets и
        # вытеснение старейшего (FIFO) — память ограничена (I-3 ревью S53).
        self._max_buckets = max_buckets
        self._buckets: dict[str, _Bucket] = {}

    def acquire(self, user_id: str) -> int | None:
        """Списать токен: None — разрешено, иначе Retry-After в секундах (≥ 1)."""
        now = self._clock()
        with self._lock:
            bucket = self._buckets.get(user_id)
            if bucket is None:
                if self._max_buckets is not None and len(self._buckets) >= self._max_buckets:
                    # FIFO: переборщик вытесняет прежде всего собственные записи;
                    # цель — ограничить память, а не точность лимита (I-3 ревью).
                    self._buckets.pop(next(iter(self._buckets)))
                bucket = _Bucket(tokens=self._capacity, updated=now)
                self._buckets[user_id] = bucket
            elapsed_s = max(0.0, now - bucket.updated)
            bucket.tokens = min(self._capacity, bucket.tokens + elapsed_s * self._rate_per_s)
            bucket.updated = now
            if bucket.tokens >= 1.0:
                bucket.tokens -= 1.0
                return None
            wait_s = (1.0 - bucket.tokens) / self._rate_per_s
        # ceil: клиент не должен повторять чаще, чем появится токен.
        return max(1, math.ceil(wait_s))
