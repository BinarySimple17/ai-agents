# BL-121 — S11028 re-review: остаточные Minor обработки сбоев refresh-job

- **Статус:** открыт
- **Дата:** 2026-12-24
- **Сессия-источник:** S11028 (re-review fix-волны `cec0b17..329253c`, 3 Minor, verdict Ready to merge? Yes)
- **Приоритет:** P3

## Что обнаружено

1. `application/services/refresh_job_service.py` — outer-catch `process_job`:
   `try: self._store.finish(current, ...) except Exception: pass` — при
   недоступной control-БД в момент завершения job остаётся `running` в БД до
   рестарта процесса (событие `refresh.job.failed` с `error` эмитится, но
   серверного лога исключения нет). Добавить логирование/ретрай или зафиксировать
   «рестарт» в ранбуке.
2. `application/services/refresh_job_service.py::fail_started` — ловит только
   `AdminUnavailableError`; при `AdminNotFoundError` (job уже не running) событие
   `refresh.job.failed` не эмитится, вопреки докстрингу «эмитится всегда».
   Эмитить событие для обоих типов (до повторного raise).
3. `apps/agent_api.py::_launch_refresh_if_created` — игнорирует `False` от
   `_start_refresh_thread`: при провале старта фонового потока после
   авто-мутации каталога клиент получает 200 с `refresh_job_id` (job помечен
   `failed`), без `admin.unavailable`/предупреждения в ответе (только лог).
   Логировать/эмитить `admin.unavailable` или добавить статус в ответ мутации.

## Почему вне скоупа сессии

Редкие сценарии сбоя при завершении/старте фонового потока; Critical и все
Important ревью закрыты, приёмка S11028 не блокируется.

## Закрытие (заполняется при закрытии)

Закрыть при следующей правке refresh-воркера/админ-контура (S11029/S11031).
