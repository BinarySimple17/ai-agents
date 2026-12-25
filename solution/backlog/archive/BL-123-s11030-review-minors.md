# BL-123 — S11030 review Minor: фильтры reload, tie-break тест, AdminActionError в GET /admin/proposals

- **Статус:** закрыт (2026-12-25: reload связей с фильтрами; тест tie-break; AdminActionError в GET /admin/proposals)
- **Дата:** 2026-12-25
- **Сессия-источник:** S11030 (code-reviewer `b345ba9..4e8cd89`, Minor 1–3)
- **Приоритет:** P3

## Что обнаружено

1. `src/apps/frontend.py` (`_relationship_reload_command`, вызов после мутаций):
   reload вызывает `adminLoadRelationships()` без текущих значений фильтров, хотя
   поля фильтров в UI остаются заполненными — список после мутации перестаёт
   соответствовать видимым фильтрам. Вариант: передавать фильтры в reload или
   сбрасывать UI-фильтры.
2. `src/tests/integration/test_admin_proposals_db.py`: проверены `hits DESC` и
   `created_at DESC`, но не tie-break `proposal_id DESC` — у строк разные
   `created_at` (10:00/11:00/12:00). Добавить две open-строки одной пары с
   одинаковым `created_at`.
3. `src/apps/agent_api.py::admin_list_proposals`: ловится только
   `AdminUnavailableError`, без `AdminActionError` (в отличие от
   `GET /admin/relationships`). Сейчас недостижимо (`Query` 1..200, адаптер
   бросает `ValueError`), но при расширении контракта несмаппленный бизнес-отказ
   станет 500.

## Почему вне скоупа сессии

Ревью S11030 — вердикт `Ready to merge? Yes`, Critical/Important отсутствуют;
Minor не блокируют приёмку и переносятся в беклог по правилу AGENTS.md.

## Закрытие

2026-12-25, S11032 (ветка `harness/admin-backlog-minors`, коммит `0fc5241`):
1. `_relationship_reload_call`/`_relationship_reload_command` получают текущие фильтры
   из `_AdminUi._relationship_filters()` (JSON-экранирование, пустые — прежний вызов);
   reload после успеха и ошибки сохраняет фильтры; тест в `test_admin_relationships_and_proposals_handle_result`.
2. Тест `test_list_open_tie_break_proposal_id_desc` в `test_admin_proposals_db.py`:
   две open-строки одной пары с одинаковым `created_at` → `proposal_id DESC`.
3. `GET /admin/proposals` ловит `AdminActionError` → `business_error_response` (422/404/409,
   `None` → re-raise); тест `test_list_maps_admin_action_error`.
