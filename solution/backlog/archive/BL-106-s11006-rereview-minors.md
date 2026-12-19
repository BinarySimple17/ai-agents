# BL-106 — Minor повторного ревью S11006 (маркер finish, OSC, тесты, импорты)

- **Статус:** закрыт (2026-12-19)
- **Дата:** 2026-12-18
- **Сессия-источник:** S11006 (повторное ревью fix-волны `cb2df68..b610b6c`, вердикт «Ready to merge? Yes», 4 Minor)
- **Приоритет:** P3

## Что обнаружено

1. `src/text_to_sql_agent/application/services/react_solve_nodes.py:151` — `FINISH` (`"finish"`) в `_INTERNAL_SUMMARY_MARKERS` матчится как подстрока: легитимный английский summary «The query finished…» уйдёт в fallback-шаблон; нужен word-boundary/`tool=`-паттерн или убрать голый `finish` (оставив `finish_gate_failed`/`solve.step`).
2. `react_solve_nodes.py:161` — `_ANSI_ESCAPE_RE` покрывает только CSI (`\x1b[`); OSC (`\x1b]0;title\x07`) после снятия ESC/BEL оставляет видимый остаток `]0;title`; расширить regex на OSC.
3. `src/tests/unit/test_interpret.py:1249-1258` — mismatch-тест покрывает только `row_count`; ветки `truncated`/`incomplete` и путь «summary стал пустым после санитизации → fallback» не покрыты.
4. `src/tests/unit/test_react_solve_e2e.py:325-329` — локальные импорты (`TestClient`, `apps.agent_api`, `AppRuntime`, `SseSinkTracer`) внутри теста вместо уровня модуля (стиль как в `test_agent_api_unit.py`).

## Почему вне скоупа S11006

Повторное ревью fix-волны пришло после закрытия фичи; находки — Minor (не блокируют merge/приёмку), Critical/Important отсутствуют. Код fix-волны `b610b6c` заморожен в закрытии сессии.

## Критерий закрытия

Пункты 1–4 закрыты (regex/маркер уточнены, тесты добавлены, импорты вынесены) либо явно отклонены с обоснованием.

## Закрытие

2026-12-19, волна `harness/backlog-minors-100-104-106`:
- п.1 — `FINISH` убран из подстрочных `_INTERNAL_SUMMARY_MARKERS` и проверяется по word-boundary (`_INTERNAL_SUMMARY_BOUNDARY_MARKERS`); «The query finished…» больше не уходит в fallback (`test_english_finished_is_not_internal_finish_marker`);
- п.2 — `_ANSI_ESCAPE_RE` покрывает CSI и OSC (`\x1b]...\x07`/ST) целиком (`test_osc_escape_sequence_removed_cleanly`);
- п.3 — добавлены регрессии: пустой после санитизации summary → fallback (`test_empty_after_sanitization_falls_back`), mismatch `truncated`/`incomplete` → `terminal_fail` (`test_interpret_rejects_mismatched_truncated_flag`/`..._incomplete_flag`);
- п.4 — импорты `TestClient`/`create_app`/`AppRuntime`/`SseSinkTracer` в `test_react_solve_e2e.py` вынесены на уровень модуля.