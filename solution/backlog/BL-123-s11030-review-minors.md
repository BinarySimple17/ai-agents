# BL-123 — S11030 review Minor: фильтры reload, tie-break тест, AdminActionError в GET /admin/proposals

- **Статус:** открыт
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

## Закрытие (заполняется при закрытии)

Поправить в волне S11031 или следующей итерации админ-контура.
