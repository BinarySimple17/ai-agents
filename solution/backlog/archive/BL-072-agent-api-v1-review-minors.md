# BL-072 — minor-находки ревью `agent-api` v1 (полировка S50)

- **Статус:** закрыт (S63, 2026-12-05)
- **Дата:** 2026-12-02
- **Сессия-источник:** S50 (re-review fix-волны, verdict Yes 0C/0I/10M)
- **Приоритет:** P3
- **Назначение:** S63 (мини-волна, план 2026-12-05)

## Что обнаружено

Minor-находки, не блокирующие закрытие feat-027; при закрытии S50 вынесены
сюда (ruling: код-путь стабилен, правки — отдельной волной):

1. `src/apps/agent_api.py` — ветка `if result.outcome is None` в
   `_terminal_frame` недостижима: `FSMResult.paused` уже определён как
   `outcome is None`. Убрать ветку либо переписать комментарий как защиту от
   будущего типа результата.
2. `src/tests/unit/test_agent_api_unit.py` — C1-тест белый (вызывает приватный
   `_start_run`). Добавить endpoint-level тест: получить `StreamingResponse`
   из маршрута / ASGI-транспортом, не итерировать тело, проверить
   `answer_question.calls` и свободный слот (ловит откат проводки хендлера).
3. Там же — I2-ассерт проверяет только имя события: закрепить payload
   `{"error_class", "thread_id"}` и отсутствие `"boom"`/message (PII-требование).
4. `infrastructure/llm/openai_provider.py::close` — нет тестов ownership:
   инъецированный клиент не закрыт, собственный закрыт, повторный close
   безопасен (флаги `_owns_client`/`_owns_embed_client` легко инвертировать).
5. `src/apps/agent_api.py` — `{"code": "internal_error", "message": "прогон
   прерван на границе API"}` голым литералом: вынести рядом с
   `API_FAIL_MESSAGE` (единый источник с примером `ErrorEvent` в yaml).
6. `src/apps/agent_api.py` — в ветке сбоя `thread.start()` нет
   `_record_boundary_fail`: «операторский след на любой границе» неполон.
7. `src/apps/agent_api.py` — воркер не логирует трейсбек (`_LOGGER.exception`),
   только событие с `error_class`: диагностика ограничена; лог — операторский,
   событие оставить без message/PII.

## Почему вне скоупа S50

Все пункты — не блокирующие (re-review Yes 0C/0I); правки требуют
пере-прогона код-тестов, а рабочая волна S50 закрыта. Пункты 2–4 — усиление
регрессионной защиты, а не исправление дефекта.

## Закрытие (S63, 2026-12-05)

1. Ветка `outcome is None` сохранена как страховка от будущих типов результата,
   комментарий переписан (не «недостижима», а защита инварианта контракта).
2. Endpoint-level C1-тест: `client.stream("/ask")` без итерации тела —
   `answer_question.calls` содержит «run», слот освобождён (ловит откат
   проводки хендлера).
3. Payload `api.boundary_fail` закреплён точно: `{error_class, thread_id}`,
   без message/«boom».
4. Тесты `openai_provider.close`: инъецированные клиенты не закрываются,
   собственные закрываются, повторный close безопасен, сбой одного не мешает
   второму.
5. Литерал error-кадра → `API_BOUNDARY_ERROR_CODE`/`API_BOUNDARY_ERROR_MESSAGE`
   рядом с `API_FAIL_MESSAGE` (совпадает с примером `ErrorEvent` в yaml).
6. Ветка сбоя `thread.start()` пишет `api.boundary_fail` (операторский след).
7. Воркер логирует трейсбек `_LOGGER.exception` без вопроса/строк; событие
   остаётся без message/PII.
