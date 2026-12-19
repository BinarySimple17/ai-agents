"""Общий контракт уточнения clarify (D-049; S11009).

Единый источник потолка раундов, имён error-классов и безопасных текстов
для V5 `clarify_node` и целевого target clarify-узла: значения не дублируются
между контурами, поведение/тексты не разъезжаются. Без IO/LLM/движка.
"""

from __future__ import annotations

# Потолок завершённых раундов уточнения (D-049): раунд — заданный вопрос с
# полученным ответом; 2 раунда — предел терпения, третий вопрос даёт терминал.
MAX_CLARIFY_ROUNDS = 2
# Кодовый флаг маршрута clarify → terminal_clarification (импортируется
# orchestration/react_routing.FLAG_CLARIFICATION_NEEDED; гвардится тестом).
CLARIFICATION_NEEDED_FLAG = "clarification_needed"
CLARIFY_ROUNDS_EXHAUSTED_CLASS = "clarify_rounds_exhausted"
CLARIFY_ROUNDS_EXHAUSTED_MESSAGE = (
    f"уточнение не удалось за {MAX_CLARIFY_ROUNDS} раунда — переформулируйте вопрос"
)
CLARIFY_EMPTY_ANSWER_CLASS = "clarify_empty_answer"
CLARIFY_EMPTY_ANSWER_MESSAGE = "ответ на уточняющий вопрос пуст — запрос отклонён (fail-closed)"
CLARIFY_EMPTY_QUESTION_CLASS = "clarify_empty_question"
CLARIFY_EMPTY_QUESTION_MESSAGE = "вопрос пуст — сформулируйте его подробнее"
CLARIFY_SESSION_EXPIRED_CLASS = "clarify_session_expired"
CLARIFY_SESSION_EXPIRED_MESSAGE = (
    "сессия уточнения истекла — начните новый вопрос: ответ на предыдущий не сохранён"
)
# Ответ пользователя — недоверенный ввод (R11 S11009): длинное сообщение
# обрезается до 1000 символов после снятия ANSI/управляющих (бизнес-ответ
# уточнения короткий; ограничение защищает state/чекпоинт/промпт).
MAX_CLARIFY_ANSWER_CHARS = 1000
