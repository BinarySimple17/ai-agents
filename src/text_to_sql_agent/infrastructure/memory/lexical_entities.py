"""Лексическая нога retrieval: термин/синонимы глоссария в тексте вопроса (S61/BL-085).

Карта «бизнес-сущность → таблица» — кураторские **данные** глоссария (ADR-003 §4),
не словарь в коде (ruling R1 canon-check S61): такая карта в `src` обходила бы
SQL-фильтр прав и становилась оракулом существования чужих таблиц (prd.md:85).
Здесь только **механизм**: разбор уже проиндексированного glossary-документа
(`## [термин: <имя>] — таблица|таблицы …` + необязательная строка `Синонимы: a, b`)
и детерминированное сравнение с вопросом — без LLM и без изменения порта/`top_k`/α.

Почему лексика поверх dense+FTS: вопрос «Сколько единиц товаров…» не совпадает
с заголовком «позиция заказа» ни семантически устойчиво (шум вытесняет из top-8),
ни термом FTS; синонимы — знание куратора, и литеральное совпадение с ними —
самый сильный сигнал релевантности.

Сравнение словоформ — общий префикс (русские окончания: «единицы»/«единиц»,
«премии»/«премий», «сотрудники»/«сотрудников»): совпадение, если токены равны
или их общий префикс не короче `min(длин) − 1` и не короче `_MIN_PREFIX`. Это
детерминированно; морфологический словарь/стеммер не тянем (зависимость ради
одной ноги не оправдана). Ложные срабатывания гасятся кураторским списком
синонимов (короткие общие слова в него не попадают).
"""

import re
from collections.abc import Sequence

from text_to_sql_agent.infrastructure.memory.text_normalizer import normalize_text

# Заголовок glossary-раздела: имя термина — якорь смысла (формат knowledge_sources)
_HEADER_RE = re.compile(r"^##\s*\[термин:\s*([^\]]+)\]", re.MULTILINE)
# Строка синонимов в теле раздела: данные куратора, формат задокументирован в
# docs/glossary.md («Синонимы: единицы товаров, штуки, количество товаров»)
_ALIASES_RE = re.compile(r"^Синонимы:\s*(.+)$", re.MULTILINE | re.IGNORECASE)
# Минимальный общий префикс токена: короче — совпадением словоформ не считаем
# (иначе «по» матчило бы «покажи»); русское окончание снимается хвостом префикса.
_MIN_PREFIX = 4
# Токены: буквы/цифры, нормализованный текст в нижнем регистре (normalize_text
# регистр не трогает — FTS приводит лексемы сам, а сравнение словоформ — здесь).
_TOKEN_RE = re.compile(r"[a-zа-я0-9]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(normalize_text(text).lower())


def glossary_aliases(content: str) -> tuple[str, ...]:
    """Термин раздела + строки `Синонимы:` → плоский список фраз (дубли убраны).

    Карта остаётся данными: таблицы фразы — заголовок раздела и `referenced_tables`
    документа (их уже отфильтровал SQL прав до слияния, D-026/Ловушки-2).
    """
    aliases: list[str] = [match.group(1).strip() for match in _HEADER_RE.finditer(content)]
    for match in _ALIASES_RE.finditer(content):
        # Хвостовая пунктуация — часть предложения, не фразы («…товаров.»)
        aliases.extend(
            phrase for part in match.group(1).split(",") if (phrase := part.strip(" .;:"))
        )
    return tuple(dict.fromkeys(alias for alias in aliases if alias))


def _token_matches(alias_token: str, question_token: str) -> bool:
    """Словоформы одного слова: равно или общий префикс ≥ min(длин)−1 и ≥ _MIN_PREFIX."""
    if alias_token == question_token:
        return True
    common = 0
    for left, right in zip(alias_token, question_token, strict=False):
        if left != right:
            break
        common += 1
    return common >= _MIN_PREFIX and common >= min(len(alias_token), len(question_token)) - 1


def alias_matches_question(alias: str, question: str) -> bool:
    """Фраза-синоним целиком присутствует в вопросе (каждый токен — словоформа)."""
    alias_tokens = _tokens(alias)
    if not alias_tokens:
        return False
    question_tokens = _tokens(question)
    return all(
        any(_token_matches(alias_token, question_token) for question_token in question_tokens)
        for alias_token in alias_tokens
    )


def matches_glossary_content(content: str, question: str, *, aliases: Sequence[str] | None = None):
    """Есть ли в glossary-документе фраза, названная в вопросе (детерминированно)."""
    phrases = aliases if aliases is not None else glossary_aliases(content)
    return any(alias_matches_question(phrase, question) for phrase in phrases)
