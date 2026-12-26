# BL-128 — S11033 review Minor: полировка демо-ленты

- **Статус:** открыт
- **Дата:** 2026-12-26
- **Сессия-источник:** S11033 (`code-reviewer` `3b634de..2a149c5`, verdict Ready to merge? Yes, Minor 1–5)
- **Приоритет:** P3

## Что обнаружено

1. `_demo_list` (`src/apps/frontend_agent.py`) понимает только `str` и списки строк,
   а схема `tables`/`join_edges` в openapi — списки объектов; ветки также
   недостижимы текущими целевыми кадрами (`build_step_event` их не отдаёт).
   Убрать legacy-ветки или форматировать по схеме и покрыть тестом.
2. Формат рублей `f"{...:.4f}".replace(".", ",")` теперь продублирован в `_demo_rub`,
   `_show_cost` и `show_result` — свести в один хелпер.
3. Нет теста на вид `DEMO_STEP` (кадр `solve.step` с `node` без tool/attempt/error)
   и на поля-списки (`fields`, `tables`, `join_edges`).
4. `test_admin_field_css_leaves_room_for_floating_label`: срез CSS между маркерами
   молча пустеет, если порядок блоков изменится; проверять `end > start`.
5. `_demo_result` при отсутствии `outcome` даёт «исход: результат» — нейтральная
   формулировка или без префикса.

## Почему вне скоупа сессии

Minor-находки ревью S11033; функциональность и границы XSS/контракта соблюдены.

## Закрытие (заполняется при закрытии)

Внести правки в `frontend_agent.py` и `test_frontend.py` при следующей правке
демо-ленты/UI-тестов; прогнать `pytest src/tests/integration/test_frontend.py` и
`make check`.
