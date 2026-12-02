Принято: **порядок 1 — B → A-lite**, волна 0 (синхронизация канона) остаётся блокером перед ARCH-GATE для B.

# План сессий: волна 0 → B → A-lite

Оценки часов — рабочие, не календарные; ARCH-GATE может сдвинуть скоуп (рулинги R1/R3 меняют пины). Старт каждой — по команде владельца.

---

## Волна 0 — синхронизация канона (S, ~2–3 ч, docs-only)

| Ч | Задача |
|---|---|
| 0.5 | Инвентаризация расхождений: grep по `docs/` на «тул-контур», `RunSqlTool`, «оба контура», `run_sql` |
| 1.0 | `prd.md` → v1.9: FR-2/FR-4 один контур; матрица §9 строки FR-2/FR-4 |
| 0.5 | `ADR-002` → v1.8: убрать §5 «ДВА ребра»/критерий произведения; **добавить ребро S34 `diagnose_error → plan_joins` + правило v1 + контракт формулировок issue** |
| 0.5 | `c4-l3` → v1.7 (ребро DG→PJ, убрать `run_sql` из «Инструменты»), `state-agent.md`, `hw-01` §2.1/§3.1 |
| 0.5 | `make check`, grep-самопроверка, DECISIONS/D-запись |

**Критерий:** ARCH-GATE для B видит один контур и ребро replan; иначе рулинг R4 (контракт формулировок) без нормативного якоря.

---

## Сессия B — existence-aware классификация колонок (M, ~11–14 ч)

**Ветка:** `feat-024-existence-resolution` от `inter/hw05-hw06` после волны 0.

### Pre-flight (обязательно до кода, 0.5 ч)

Проверить, что `agent_planner` видит колонки **всех 7** бизнес-таблиц. После R1 шов вызывается по всем таблицам плана → если planning-роль без GRANT на какой-то таблице, **каждый explicit-grant-запрос станет degrade**. Опора: существующий интеграционный инвариант S33 «каталог покрывает `data_catalog` непусто» — прогнать его первым; красный → стоп, GRANT-миграция владельцем до B.

### Задачи

| Ч | Задача | Артефакт |
|---|---|---|
| 1.5 | **Корпус + тесты до реализации** (красные): дыра 1, дыра 2, fallback, грант-фильтр, паритет S34 | `test_validate_sql.py`, `test_diagnose.py` |
| 1.0 | Доменный `granted_columns` (промоушен `_granted_columns`), diagnose → импорт; пины S33 I-1 зелёные без смены семантики | `domain/sql_validation.py`, `diagnose_error_service.py` |
| 2.5 | `_check_columns`: ветка существования (`existing`/`permitted`), legacy-путь при `cte/sub`; `ColumnsCatalogMissError` расширен на непокрытую таблицу плана | домен |
| 1.0 | Узел: `plan_tables` вместо `star_tables` (bare-нормализация `.split(".",1)[-1]`), снять неиспользуемый `has_star_grant`-импорт | `validate_sql_node.py` |
| 1.5 | Node/diagnose-пины: покрытие шва, R2-маршрут, replan на новой фактуре, 0 LLM | `test_validate_sql_node.py`, `test_diagnose.py` |
| 1.0 | Прогон корпусов S32/S33 без правок (регресс-контроль), байт-в-байт исполненного SQL | отчёт |
| 1.5 | Docs-in-same-commit | ADR-005, prd FR-5, security §3, ADR-002, observability, RISKS, quality-document, BL-062 |
| 1.0 | Bite-прогон: stash → красные на до-фиксовом → pop → зелёные; `make check` | Evidence |
| 1.0 | REVIEW-GATE + fix-волна (резерв) | вердикт |

### Заготовки тест-имён

**`test_validate_sql.py`**
```
test_unqualified_column_ambiguous_in_db_but_permitted_in_one_is_hallucination   # дыра 1
test_ambiguity_hint_names_only_permitted_tables                                # NFR-4
test_explicit_grant_nonexistent_column_is_hallucination_not_denied             # BL-062
test_absent_column_issue_keeps_s34_prefix                                      # R4
test_existing_column_outside_grant_stays_denied                                # FR-5
test_cte_candidate_keeps_conservative_classification                           # R6
test_subquery_candidate_keeps_conservative_classification                      # R6
test_plan_table_missing_from_catalog_raises_columns_catalog_miss               # R2
test_executed_sql_unchanged_by_existence_resolution                            # байт-в-байт
test_whole_row_still_requires_star_grant                                       # не-регресс
```

**`test_validate_sql_node.py`**
```
test_columns_catalog_seam_called_with_plan_tables                              # R1
test_columns_catalog_seam_called_for_explicit_grants_too                       # переворот S33 R2-пина
test_explicit_plan_table_catalog_miss_routes_degrade_without_retry             # R2 на узле
test_catalog_unavailable_still_defects                                         # не-регресс
```

**`test_diagnose.py`**
```
test_replan_fires_for_column_missing_in_explicit_grant_table                   # S34 обогащение
test_ambiguity_issue_yields_no_replan                                          # R4
test_extract_missing_object_parses_new_absence_issue                           # паритет
test_ambiguity_diagnosis_costs_zero_llm_calls                                  # шпион
test_granted_columns_promoted_to_domain_keeps_semantics                        # дедуп
test_semantics_hint_still_suppresses_catalog_when_issues_present               # не-регресс
```

**Без правок, прогнать:** `test_fanout_guard.py`, `test_plan_joins.py`, `test_llm_call_budget.py` (services не тронут → входы `_check_fanout` идентичны).

### Ловушки (в план сессии)

1. Хинт называет неразрешённую таблицу → ACL-leak.
2. Переформулировал «отсутствует в мире агента» → S34 умер молча.
3. Ambiguity-issue сматчился regex'ом replan → ложное перепланирование.
4. `existing = ∅` сведено к «вне прав» → вернулся ложный denied.
5. Нет fallback при `cte/sub` → ложная галлюцинация на CTE-проекции.
6. Непокрытая таблица плана тихо ушла в legacy → дыра 2 вернулась.
7. Правка services «заодно» → регресс S32 + байт-неравенство.
8. **Pre-flight пропущен** → explicit-grant-сцены массово в degrade.

---

## Сессия A-lite — кэш каталога колонок (S, ~5–7 ч)

**Ветка:** `feat-025-columns-catalog-cache`, deps: B закрыта.

**Порт `CatalogRevision` заведён до A-lite** (0.4 — R6 «до A-lite — только пункт 0.4», S47):
ключ кэша — `CatalogRevision.revision()` (A′, R5/§7 db-separation.md), не alembic head
(alembic не отражает GRANT-дрейфт и требует GRANT на `alembic_version`).

| Ч | Задача |
|---|---|
| 0.5 | ARCH-GATE: R1 (кэш в сервисе per R3 S05), R2 (два режима свежести), R3 (probe: `CatalogRevision` A′ — порт 0.4/S47; TTL — только ограничитель частоты, R5/вариант E §7 db-separation.md), R4 (fail-closed), R5 (процесс-локальный, не Valkey) |
| 1.0 | Тесты до реализации (список ниже) |
| 1.5 | `ColumnsCatalogCache` (application/services): `{rev: {table: cols}}`, добор недостающих, сброс по rev, probe-сбой → `RightsUnavailableError` наружу |
| 0.5 | Адаптер A′ порта `CatalogRevision` (порт заведён 0.4/S47 — R6): хэш `information_schema.columns` в скоупе под ролью каталога (GRANT-дрейфт меняет хэш); TTL — только ограничитель частоты пробы (вариант E, §7 db-separation.md) |
| 1.0 | Composition: обёртка в узел и в `DiagnoseService`; wiring-тест общего экземпляра |
| 1.0 | Docs + bite + `make check` + REVIEW-GATE |

```
test_columns_catalog_cache_scans_once_per_catalog_revision
test_columns_catalog_cache_refetches_on_revision_change
test_columns_catalog_cache_probe_failure_is_fail_closed
test_absent_table_not_cached_as_absent                       # GRANT-дрейф переспрашивается
test_rights_update_effective_next_query_with_cached_catalog  # NFR-5
test_data_catalog_not_cached_by_catalog_revision             # стык 3
test_three_seams_share_one_catalog_cache                     # wiring
test_cached_catalog_hints_remain_grant_filtered              # NFR-4
test_catalog_revision_hash_changes_on_grant_revoke           # 0.4-пин: GRANT отозван → хэш изменился (R5/§9 db-separation.md)
test_catalog_revision_empty_scope_is_fail_closed             # 0 строк в скоупе → RightsUnavailableError, не md5('')
```

---

## Сводка

| Волна | Часы | DDL | Канон | Риск |
|---|---|---|---|---|
| 0 | 2–3 | нет | prd/ADR-002/c4-l3/state-agent/hw-01 | низкий |
| B | 11–14 | нет | ADR-005/prd FR-5/security/ADR-002/RISKS | средний: переворот двух пинов + pre-flight |
| A-lite | 5–7 | нет (порт A′ `CatalogRevision` — 0.4/S47; GRANT-миграция не нужна) | ADR-005/ADR-009/ER/observability | низкий |

**Что решает владелец до старта B:** подтвердить R1 (переворот S33 R2-пина), R3 (BL-062), R4 (контракт формулировок S34); назначить номера фич/сессий и SHA ветвления. **~~До A-lite: выбрать probe-fork (alembic+GRANT vs TTL) и носитель миграции.~~** — решено: probe-fork — A′ (`CatalogRevision`, R5/§7 db-separation.md; порт заведён 0.4/S47), GRANT-миграция `alembic_version` не нужна.

Скажите «стартуй волну 0» — и я разверну её в файл сессии по вашему шаблону (шапка ◐, критерии приёмки, ARCH-GATE-строка, docs-список).