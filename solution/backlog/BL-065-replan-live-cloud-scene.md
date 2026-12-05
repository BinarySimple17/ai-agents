# BL-065 — Живая сцена перепланирования (S34): прогон на облачном шлюзе + инструментированная проба

- **Статус:** открыт
- **Дата:** 2026-11-28
- **Сессия-источник:** S34 (Task 6)
- **Приоритет:** P3
- **Назначение:** при доступности облачного шлюза с разными тирами (на локальном стенде эскалация M1 фиктивна)

**Откуда:** сессия S34 (Task 6). Ребро `diagnose_error → plan_joins` (правило v1) пинят
юнит/интеграционные тесты и проба на реальных компонентах, но живой FSM-прогон на
локальном стенде естественный триггер не воспроизвёл (5 прогонов, 7 вариантов вопросов).

**Почему стенд не снимает сцену:** в LM Studio все три тира бьют в одну модель
(`MODEL_CHEAP=MODEL_MID=MODEL_STRONG=qwen3.8-9b`) — эскалация M1 на попытке 3 фиктивна.
Модель 9b при плане `{campaigns, orders}` (вопрос «Сколько клиентов из каждой страны
пришло из рекламы?») трижды пишет несуществующий алиас (`c.`) → форм-отказ
«квалификатор 'c' не резолвится» — объект не извлекается, реплан корректно
fail-closed (probe3, обёртки ValidateSqlService/DiagnoseService печатают входы правила).

**Что уже доказано (пробы Z:\temp\s34_probe*.py, вне репо — техника ниже):** на
реальных валидаторе и diagnose-сервисе оба извлекаемых замечания дают `replan=true`:
«таблица customers вне плана …» (JOIN вне плана) и «колонка country отсутствует в мире
агента — у campaigns доступные: …» (bare-колонка). Цепочка живая — блокер только в
поведении модели.

**Что сделать (облачный прогон):**
1. Вписать реальный ключ routerai.ru в `.env` (`LLM_API_KEY=...`, сейчас плейсхолдер `sk-local`);
2. Прогон без правки `.env` — process env побеждает `--env-file` (проверено):
   `LLM_BASE_URL=https://routerai.ru/api/v1 MODEL_CHEAP=qwen/qwen3.7-flash MODEL_MID=deepseek/deepseek-v4.1-flash-1017 MODEL_STRONG=z-ai/glm-5.3-prime LLM_REASONING_EFFORT= uv run --env-file .env python -m apps.cli "Сколько клиентов из каждой страны пришло из рекламы?" --fsm --token dev-logist-token > hw-05/fsm-replan-stdout.txt 2> hw-05/fsm-replan-stderr.txt`
   (тройка и 5 шагов — `.env.example`; цены MODEL_*_PRICE_* оставить 0 — «Стоимость: 0.00₽» косметика);
3. Проба-диагностика при неудаче: обёртки классов перед build_container —
   `ValidateSqlService.validate` (печать `verdict.issues`) и `DiagnoseService.replan_decision`
   (печать plan_tables/issues/detail/decision) — тексты замечаний в JSONL-трейс не пишутся
   (trace-minimum D-019), живые issues видны только так;
4. Приёмка сцены: `grep -c "узел plan_joins" hw-05/fsm-replan-stderr.txt` ≥ 2,
   `grep -c "технической неполадки" hw-05/fsm-replan-stdout.txt` = 0, сцена в
   hw-05/README.md переписывается с живым трейсом вместо честной пометки.

**Критерий закрытия:** живой трейс с ≥ 2 визитами планёра и честным исходом
(replan → success или replan → plan_repeat → plan_exhausted), сцена переснята.
