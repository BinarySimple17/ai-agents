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

from text_to_sql_agent.infrastructure.memory.knowledge_sources import SECTION_RE
from text_to_sql_agent.infrastructure.memory.text_normalizer import normalize_text

# Строка-маркер блока синонимов: формат задокументирован в docs/glossary.md.
# Блок может переноситься по строкам (кураторские списки длинные) — продолжение
# читается до пустой строки/заголовка; `(.+)$` с MULTILINE тут терял бы хвост
# (ревью S61 Critical-1: обёрнутые списки молча игнорировались).
_ALIASES_MARKER_RE = re.compile(r"^Синонимы:\s*(.*)$", re.IGNORECASE)
# Минимальный общий префикс токена: короче — совпадением словоформ не считаем
# (иначе «по» матчило бы «покажи»); русское окончание снимается хвостом префикса.
_MIN_PREFIX = 4
# Максимальная разница длин словоформ: русское окончание — до 3 символов, но
# продолжение основы длиннее превращает наречие в синоним («отдел»→«отдельно»,
# «штат»→«штатный» — ревью S61 Important-2); больше 2 — не словоформа.
_MAX_WORD_FORM_TAIL = 2
# Токены: буквы/цифры, нормализованный текст в нижнем регистре (normalize_text
# регистр не трогает — FTS приводит лексемы сам, а сравнение словоформ — здесь).
_TOKEN_RE = re.compile(r"[a-zа-я0-9]+")


def _tokens(text: str) -> list[str]:
    return _TOKEN_RE.findall(normalize_text(text).lower())


def _split_phrases(text: str) -> list[str]:
    # Хвостовая пунктуация — часть предложения, не фразы («…товаров.»)
    return [phrase for part in text.split(",") if (phrase := part.strip(" .;:"))]


def glossary_aliases(content: str) -> tuple[str, ...]:
    """Термин раздела + блок `Синонимы:` → плоский список фраз (дубли убраны).

    Блок — маркер и строки-продолжения до пустой строки/заголовка (кураторские
    списки переносятся). Карта остаётся данными: таблицы фразы — заголовок раздела
    и `referenced_tables` документа (их уже отфильтровал SQL прав до слияния,
    D-026/Ловушки-2).
    """
    aliases: list[str] = [match.group(1).strip() for match in SECTION_RE.finditer(content)]
    collecting = False
    for raw_line in content.splitlines():
        line = raw_line.strip()
        if collecting:
            if not line or line.startswith("#"):
                break
            aliases.extend(_split_phrases(line))
            continue
        match = _ALIASES_MARKER_RE.match(line)
        if match:
            collecting = True
            if match.group(1):
                aliases.extend(_split_phrases(match.group(1)))
    return tuple(dict.fromkeys(alias for alias in aliases if alias))


def _token_matches(alias_token: str, question_token: str) -> bool:
    """Словоформы одного слова: равно или общий префикс ≥ min(длин)−1 и ≥ _MIN_PREFIX.

    Хвост длиннее `_MAX_WORD_FORM_TAIL` — уже другая основа (наречие/прилагательное
    от того же корня), не словоформа.
    """
    if alias_token == question_token:
        return True
    if abs(len(alias_token) - len(question_token)) > _MAX_WORD_FORM_TAIL:
        return False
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


def matches_glossary_content(
    content: str, question: str, *, aliases: Sequence[str] | None = None
) -> bool:
    """Есть ли в glossary-документе фраза, названная в вопросе (детерминированно)."""
    phrases = aliases if aliases is not None else glossary_aliases(content)
    return any(alias_matches_question(phrase, question) for phrase in phrases)
