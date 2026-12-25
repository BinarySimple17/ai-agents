# BL-121 — S11028 re-review: остаточные Minor обработки сбоев refresh-job

- **Статус:** закрыт (2026-12-25: WARNING с safe_error_text при сбое finish; fail_started эмитит событие при обоих типах ошибок; WARNING при False старта потока)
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

## Закрытие

2026-12-25, S11032 (ветка `harness/admin-backlog-minors`, коммит `0fc5241`; canon-check
rulings R1/R2):
1. `process_job` при сбое fallback `finish` пишет WARNING с `safe_error_text` и классом
   ошибки (без raw traceback/DSN — ruling R2); job остаётся `running` до рестарта, который
   по существующему контракту ADR-015 §4 п.7 помечает его `failed (interrupted)`.
   Регресс-тест `test_process_job_finish_failure_logs_safe_warning`.
2. `fail_started` ловит `AdminUnavailableError` и `AdminActionError` (включая
   `AdminNotFoundError`), эмитит `refresh.job.failed` всегда, затем re-raise.
   Регресс-тест `test_fail_started_not_found_still_emits_event_and_raises`.
3. `_launch_refresh_if_created` при `False` от `_start_refresh_thread` пишет WARNING с
   `job_id` (ruling R1: без события `admin.unavailable` — пара 503↔событие сохраняется,
   payload 200 не меняется); тест `test_catalog_mutation_launch_failure_logs_warning_keeps_payload`.
