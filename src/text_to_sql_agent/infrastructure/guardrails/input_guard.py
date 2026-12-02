"""Guardrails входа I1/I2 (S51/feat-028; security §3): длина и санитайзер.

Чистая логика без IO (infrastructure/guardrails — заготовка S00): доменной
логики нет, порт не заводится (граничная техника; порт — при смене хранилища
бакета, ruling R2 canon-check S51).

Санитайзер снимает невидимые символы, которыми прячут инструкции от глаза и
рендера: категории Unicode `Cc` (кроме легитимных `\\t`, `\\n`, `\\r`) и `Cf`
(zero-width, bidi-переопределения, LRM/RLM, tag-символы). Категории, а не
ручные диапазоны: диапазонный план S51 пропускал DEL U+007F, C1 U+0080–009F,
U+200E–F, U+061C, U+E0020–E007F (R3 canon-check). NFC/NFKC не применяется —
второй нормализатор разошёлся бы с retrieval-нормализацией S26.
"""

import unicodedata
from dataclasses import dataclass

# Легитимные разделители: табуляция и переводы строк — часть нормального текста
# вопроса; всё остальное из Cc (включая DEL U+007F) — невидимый мусор.
_ALLOWED_CONTROL = frozenset({"\t", "\n", "\r"})

# Скрытые категории: Cc — управляющие, Cf — форматирующие (zero-width/bidi/tags).
_HIDDEN_CATEGORIES = frozenset({"Cc", "Cf"})


def _is_hidden(ch: str) -> bool:
    """Скрытый символ? U+0301 (`Mn`) не скрытый — его снимает S26, не мы."""
    if ch in _ALLOWED_CONTROL:
        return False
    return unicodedata.category(ch) in _HIDDEN_CATEGORIES


def sanitize_text(text: str) -> str:
    """I2: вычистить control/zero-width/bidi-символы, не трогая буквы и `Mn`."""
    return "".join(ch for ch in text if not _is_hidden(ch))


@dataclass(frozen=True, slots=True)
class InputGuard:
    """I1: лимит длины в кодовых точках по тексту ПОСЛЕ санитайзера."""

    max_chars: int

    def sanitize(self, text: str) -> str:
        return sanitize_text(text)

    def within_limit(self, text: str) -> bool:
        # len(str) — кодовые точки: кириллица (2 байта/символ) не наказывается.
        return len(text) <= self.max_chars
