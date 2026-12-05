# BL-075 — `USER_SAFE_ERROR_CLASSES` во фронтенде: allowlist недостижим, тест M9 — синтетический

- **Статус:** закрыт (2026-12-05, S66: мёртвая ветка удалена)
- **Дата:** 2026-12-03
- **Сессия-источник:** S52/feat-029 (re-review-4, Minor)
- **Приоритет:** P3
- **Назначение:** вместе с BL-074 (сессия контракта ответа) или S56 (канон-волна)

## Что обнаружено

`src/apps/frontend_view.py:92`:

```python
USER_SAFE_ERROR_CLASSES = frozenset({API_FAIL_CLASS})  # {"api_boundary_error"}
```

`outcome_text` показывает `error.message` только для исхода `fail` и класса из
этого набора. Но в интеграционном пути такого класса не бывает:

- `src/apps/agent_api.py:415` строит терминальный `result fail` через
  `build_fail_contract(..., error_class=type(error).__name__)` — классом становится
  имя исключения (`RuntimeError`, `TimeoutError`, ...), а не `api_boundary_error`;
- `composition/answer_contract.py:56` при этом оставляет `message` фиксированным
  (`API_FAIL_MESSAGE`).

Следствия:

1. Ветка allowlist недостижима: безопасный фиксированный текст catch-all
   заменяется общим фолбэком «прогон прерван — повторите запрос позже». Утечки нет
   (фолбэк безопаснее), но комментарий «(`build_fail_contract` границы API)»
   вводит в заблуждение.
2. M9 (`test_frontend.py:455`) проверяет синтетический payload с
   `class=api_boundary_error`, которого продюсеры не эмитят, — тест не отражает
   реального пути.

## Варианты

1. **Убрать «спасательную» ветку** до решения BL-074 (KISS: всегда фолбэк) —
   минус поле `USER_SAFE_ERROR_CLASSES`, минус M9, обновить docstring.
2. **Синхронизировать allowlist с итогом BL-074** (если продюсеры начнут класть
   фиксированный текст с собственным классом) и добавить интеграционный тест
   `result fail` с реалистичным payload через `_PageUi.show_result`.

Решение — вместе с BL-074, чтобы не менять политику дважды.

## Закрытие

S66, вариант 1 (KISS): `USER_SAFE_ERROR_CLASSES` и ветка показа `error.message`
удалены — `outcome_text` всегда отдаёт `answer.text` либо фиксированный фолбэк
исхода. Синтетический M9 заменён реальным кейсом: `fail` с техническим текстом
(`RuntimeError` + URL шлюза) → фолбэк, утечки нет. Проверено: все вызовы
`build_fail_contract` передают класс явно (`agent_api.py:445,451,468`), `fail`
с `api_boundary_error` не эмитится. Политика `error.message` на стороне
продюсеров — BL-074 (открыт).
