# BL-073 — Minor-находки ревью S18 (полировка плоскости наблюдаемости)

- **Статус:** закрыт (S63, 2026-12-05)
- **Дата:** 2026-12-02
- **Сессия-источник:** S18/feat-018 (REVIEW-GATE: ревью-1 3C/3I/6M, ре-ревью 2I, финальное ревью 2I/7M; Crit/Important закрыты в S18)
- **Приоритет:** P3
- **Назначение:** S63 (мини-волна, план 2026-12-05)
  `docker-compose.yml` / `infra/observability/**`

## Что обнаружено

Minor-находки, не блокирующие закрытие feat-018; Crit/Important исправлены в
S18, остаток вынесен сюда:

1. `infra/observability/prometheus/prometheus.yml` — адрес скрейпа
   `host.docker.internal:8000` захардкожен, тогда как порт API конфигурируем
   (`API_PORT`/uvicorn). При смене порта скрейп молча падает (`up == 0`,
   сработает только алерт `TelemetryTargetDown`). Варианты: генерировать
   конфиг из `.env` перед `infra-obs-up` либо документировать шаг смены порта
   в README профиля.
2. `docker-compose.yml` — `GF_SECURITY_ADMIN_PASSWORD: ${GRAFANA_ADMIN_PASSWORD:-…}`
   сохраняет закоммиченный fallback, если `.env` отсутствует. Для loopback-стенда
   принято как есть (`.env.example` теперь несёт явное dev-значение); при
   появлении внешнего доступа (BL-047, V5) — перейти на `${…:?}`/секрет.
3. `docs/observability.md` §2.3 — таблица метрик перечисляет серии
   `validator_rejects{class=join|step}` и `cache_hits{result=…}` как контракт,
   но эмитентов у них нет (сноска есть). При feat-016 сверить таблицу с фактом.
4. `composition/trace_finalizer_runner.py` — `_paused_runs` (`thread_id →
   (trace_id, user_id)`) не ограничен TTL: запись брошенной clarify-сессии живёт
   до терминала. OTel-sweep чистит только спаны; в долгоживущем `agent-api`
   медленный рост. Добавить TTL-чистку рядом с политикой `OtelTelemetry`
   (финальное ревью S18 Minor-5).
5. `src/tests/integration/test_observability.py` — при `OBSERVABILITY_ALERTS=1`
   модульная autouse-фикстура всё ещё делает `pytest.skip`, если упала базовая
   плоскость (jaeger/prometheus/grafana): enforced-гейт может «молча позеленеть».
   В реальном сценарии `make infra-obs-alerts-up` вернёт non-zero, поэтому
   не блокер. При флаге — `pytest.fail` на отсутствующие базовые порты.
6. `src/tests/unit/test_otel_tracer.py` — `paused_monotonic` вычитается без
   проверки Optional (`float | None`): добавить `assert ... is not None` перед
   арифметикой (задел под static type-check).
7. `infrastructure/observability/otel.py` — `_RunState.started_monotonic` после
   перехода TTL на `paused_monotonic` участвует только в тест-сценарии «долгий
   прогон»: пометить комментарием либо убрать из production-датакласса.

## Почему вне скоупа S18

Пункт 1 требует решения «генерация vs документация» (не менять канон до V5);
пункты 2–3 — договорные допущения, зафиксированные в S18 (loopback-only стенд,
эмиссия кэша — feat-016).

## Закрытие (S63, 2026-12-05)

1. **Ruling:** порт `8000` — инвариант топологии compose, не копия настройки:
   `agent-api.API_PORT` закреплён `"8000"` (вместе с healthcheck), `API_PORT` из
   `.env` действует только вне compose; комментарии в `docker-compose.yml` и
   `prometheus.yml`, факт — docs/observability §2.3 (v1.14). Смена порта больше
   не может молча сломать скрейп.
2. **Ruling:** fallback пароля Grafana сохранён — стенд loopback-only, внешнего
   доступа нет (security §5); при публикации наружу (BL-047) — `${…:?}`.
3. Таблица §2.3 сверена: серии без эмитентов помечены (S18: `join|step`,
   `cache_hits` — до feat-016); эмитентов не появилось — изменений нет.
4. `_paused_runs` — retention 2×`clarify_session_ttl_s` (больше TTL чекпойнта,
   иначе sweep снимал identity в окне позднего resume — S63 review I-1), sweep
   на старте run/resume; тесты «поздний resume», «снятие после retention».
5. Integration alerts-гейт: при `OBSERVABILITY_ALERTS=1` отсутствие базовой
   плоскости — `pytest.fail`, не `skip` (skip остался только без флага).
6. `test_otel_tracer`: `assert paused_at is not None` до арифметики.
7. `_RunState.started_monotonic` помечен комментарием: читается только
   тест-сценарием долгого прогона.
