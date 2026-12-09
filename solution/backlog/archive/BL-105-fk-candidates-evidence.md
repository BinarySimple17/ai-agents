# BL-105 — CI-пробы как evidence и ранжирование очереди FK-кандидатов (I-1, режим `--fk-candidates`)

- **Статус:** закрыт (S90, feat-040)
- **Дата:** 2026-12-08
- **Сессия-источник:** S83 (ARCH-GATE canon-check, warning W8; план S83 Task 4)
- **Приоритет:** P3
- **Назначение:** после S85 (закрытие feat-038) — отдельной волной/по решению владельца

## Что обнаружено

План S83 Task 4 допускал режим `--fk-candidates`: тем же адаптером проб (value-overlap
+ join-probe) обогащать очередь `agent_fk_candidates` evidence и ранжировать её (сейчас
владелец видит только содержимое кандидата). Canon-check W8 признал режим
необязательным для сессии 2,0 номинала и разрешил парковку: S83 его не реализует.

## Почему вне скоупа S83

Приёмка S83 не зависит от режима: гейт проверяет рёбра `draft`, а очередь
FK-кандидатов — вход владельца (`agent_fk_candidates`, статус меняет только он).
Расширение внутри S83 тянуло бы выход CLI, формат evidence очереди и правку ADR-006
§4.4; риск срыва волны 3 важнее.

## Что делать

1. Вынести общий измеряющий шаг (`PgEdgeCiProbe.measure`) за пределы gate runner —
   потребитель «очередь кандидатов» читает `agent_fk_candidates` (control).
2. Режим CLI `--fk-candidates`: для open-кандидатов — value-overlap/join-probe по
   тем же правилам (allowlist, отдельная роль `agent_ci_probe`, агрегаты без PII),
   evidence в stdout/`.harness/`, запись в очередь **не** меняет `status`.
3. Канон: ADR-006 §4.4 (evidence кандидата), onboarding-kit §5 — порядок операций
   «ingest → CI кандидатов → решение владельца».
4. Тесты: нулевое пересечение → кандидат не подтверждён; int↔text → cast-retry;
   не-allowlist → отказ без запроса.

## Закрытие (заполняется при закрытии)

Закрыт S90/feat-040 (коммит `05c4cab`): append-only `agent_fk_candidate_evidence`
(`ctrl_0011`, `UNIQUE (candidate_id, snapshot_revision, fingerprint)`, триггер),
общий `PgEdgeCiProbe.measure_candidate` (`_begin_probe`/`_bounded_rows`), чистая
`domain.rank_candidates`, режим `make edge-ci-gate FK_CANDIDATES=1`
(`EDGE_CI_MAX_CANDIDATES_PER_RUN`), события `fk_candidate.run|verdict`; статус
кандидата/ребра не меняется. Тесты: нулевой overlap → `failing`, cast-retry
(`types=cast_required`), не-allowlist → `error` без пробы, повтор → `unchanged`;
канон — ADR-006 §4.4 v1.19, ADR-013 §4a.14, onboarding §6. Коллизия имени
колонки вынесена в BL-110.
