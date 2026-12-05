# BL-081 — Устаревшие комментарии в коде: «CLI/Streamlit читают» (Streamlit не строится)

- **Статус:** закрыт (2026-12-05, S66: комментарии обновлены)
- **Дата:** 2026-12-04
- **Сессия-источник:** S56 (канон-волна V5; FIX-025)
- **Приоритет:** P3 (комментарии, поведение не затронуто)
- **Назначение:** ближайшая сессия, трогающая `interpret_result_node.py` / `domain/entities.py`

## Что обнаружено

`src/text_to_sql_agent/application/services/interpret_result_node.py:5` и
`src/text_to_sql_agent/domain/entities.py:155` описывают читателя `final_answer` как
«CLI/Streamlit»; Streamlit-демо не строится (D-040), читатели — CLI и HTTP-контур
(`agent-api`/`frontend`). Расхождение «код ↔ канон» найдено при синке S56.

## Почему вне скоупа сессии

S56 — документальная сессия («без кода продукта»); правка комментариев в `src/` — кодовая
правка с ревью-контуром. Поведение не затронуто, приёмка V5 не зависит.

## Закрытие

S66: `interpret_result_node.py` (docstring) и `domain/entities.py` (`final_answer`)
описывают читателя как «CLI / HTTP-контур (agent-api, frontend)»; упоминание
Streamlit удалено (D-040).
