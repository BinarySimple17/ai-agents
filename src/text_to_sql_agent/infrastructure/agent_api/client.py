"""Адаптер HTTP-стыка frontend → `agent-api` (S52/feat-029; canon-check R1/R4).

Стык живёт в `infrastructure/`: presentation-слой (`apps/frontend.py`) не ходит
в сеть напрямую, сборка — `composition/frontend_runtime.py`. Тело ответа не
читается и не пересобирается: отдаём поток `aiter_raw()` байт-в-байт (R4) —
SSE-кадры, heartbeat-комментарии и JSON-ошибки приходят к браузеру как есть.

Таймауты: `read` — по простою между чанками (`api_sse_heartbeat_s` приходит
чаще), поэтому длинный прогон не режется: httpx считает read-таймаут на каждое
чтение, а не на весь ответ; общий срок ограничивает дедлайн FSM на стороне
`agent-api`. Ретраев нет: `POST /ask` не идемпотентен (повтор — второй прогон).
"""

from __future__ import annotations

import httpx

# connect 5 s — локальный процесс на loopback; дольше ждать нечего (соединение
# «висит» — это сбой, а не медленный ответ). write 10 s — тело вопроса малое.
_CONNECT_TIMEOUT_S = 5.0
_WRITE_TIMEOUT_S = 10.0
# Запас чтения поверх idle-heartbeat: три пропущенных heartbeat подряд — точно
# мёртвый upstream; один-два пропуска бывают при паузе планировщика.
_READ_TIMEOUT_HEARTBEATS = 3.0


def read_idle_timeout_s(heartbeat_s: float) -> float:
    """Read-таймаут httpx: простой между чанками, а не общий срок прогона."""
    return heartbeat_s * _READ_TIMEOUT_HEARTBEATS


class HttpAgentApiClient:
    """Клиент upstream: открывает поток, не буферизуя его целиком."""

    def __init__(self, base_url: str, *, heartbeat_s: float) -> None:
        self._client = httpx.AsyncClient(
            base_url=base_url.rstrip("/"),
            timeout=httpx.Timeout(
                connect=_CONNECT_TIMEOUT_S,
                read=read_idle_timeout_s(heartbeat_s),
                write=_WRITE_TIMEOUT_S,
                pool=_CONNECT_TIMEOUT_S,
            ),
            follow_redirects=False,
        )

    async def open_ask(self, question: str, *, token: str) -> httpx.Response:
        return await self._open("/ask", {"question": question}, token)

    async def open_resume(self, thread_id: str, answer: str, *, token: str) -> httpx.Response:
        return await self._open(f"/ask/{thread_id}/resume", {"answer": answer}, token)

    async def _open(self, path: str, payload: dict[str, str], token: str) -> httpx.Response:
        """Отправить запрос и вернуть ответ ДО чтения тела (код/заголовки нужны прокси)."""
        request = self._client.build_request(
            "POST",
            path,
            json=payload,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "text/event-stream",
            },
        )
        return await self._client.send(request, stream=True)

    async def aclose(self) -> None:
        await self._client.aclose()
