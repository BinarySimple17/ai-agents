"""Юнит-тесты лексической ноги retrieval (S61/BL-085).

Карта «сущность → таблица» — кураторские данные glossary-документа: термин из
заголовка раздела и необязательная строка `Синонимы:`. Здесь проверяется только
детерминированный разбор/сравнение (без БД и LLM): словоформы русских окончаний
(«единицы»/«единиц», «премии»/«премий»), отсутствие ложных срабатываний на
коротких токенах и негативные вопросы.
"""

import pytest

from text_to_sql_agent.infrastructure.memory.lexical_entities import (
    alias_matches_question,
    glossary_aliases,
    matches_glossary_content,
)

_CONTENT = (
    "## [термин: позиция заказа] — таблицы order_items, products\n"
    "\n"
    "Синонимы: единицы товаров, штуки товаров, количество товаров.\n"
    "\n"
    "Заказ состоит из позиций.\n"
)


def test_glossary_aliases_reads_header_and_synonyms_line() -> None:
    assert glossary_aliases(_CONTENT) == (
        "позиция заказа",
        "единицы товаров",
        "штуки товаров",
        "количество товаров",
    )


def test_glossary_aliases_reads_wrapped_synonyms_block() -> None:
    """Регресс S61 Critical-1: кураторский список переносится по строкам.

    До фикса `(.+)$` с MULTILINE брал только первую физическую строку — половина
    синонимов («количество товаров», «проданные единицы») молча игнорировалась.
    """
    content = (
        "## [термин: позиция заказа] — таблицы order_items, products\n"
        "\n"
        "Синонимы: единицы товаров, штуки товаров,\n"
        "количество товаров, проданные единицы,\n"
        "позиции заказа.\n"
        "\n"
        "Тело раздела.\n"
    )
    assert glossary_aliases(content) == (
        "позиция заказа",
        "единицы товаров",
        "штуки товаров",
        "количество товаров",
        "проданные единицы",
        "позиции заказа",
    )


def test_glossary_aliases_stops_at_blank_line() -> None:
    content = (
        "## [термин: заказ] — таблица orders\n"
        "Синонимы: заказы, заказов.\n"
        "\n"
        "Следующий абзац не синоним.\n"
    )
    assert glossary_aliases(content) == ("заказ", "заказы", "заказов")


def test_glossary_aliases_without_synonyms_line_is_header_only() -> None:
    content = "## [термин: выручка] — таблицы orders, order_items, products\nВыручка.\n"
    assert glossary_aliases(content) == ("выручка",)


@pytest.mark.parametrize(
    ("alias", "question"),
    [
        ("единицы товаров", "Сколько единиц товаров купили клиенты из Германии?"),
        ("штуки товаров", "Сколько штук товаров продано?"),
        ("премии", "Покажи сумму премий по отделам"),
        ("премии по отделам", "Покажи сумму премий по отделам"),
        ("сотрудники", "Сколько сотрудников работает в отделе sales?"),
        ("отдел", "Сколько сотрудников работает в отделе sales?"),
        ("позиция заказа", "Сколько позиций заказов в базе?"),
    ],
)
def test_alias_matches_russian_word_forms(alias: str, question: str) -> None:
    assert alias_matches_question(alias, question)


@pytest.mark.parametrize(
    ("alias", "question"),
    [
        ("единицы товаров", "Покажи выручку по рекламным кампаниям"),
        ("премии", "Сколько всего заказов в базе?"),
        ("сотрудники", "Из чего состоит позиция заказа?"),
        # Регресс S61 Important-2: наречие с той же основой — не словоформа
        ("отдел", "Покажи выручку отдельно по клиентам"),
        ("отдел", "Разбей отдельные заказы по клиентам"),
        ("штат", "Штатный сотрудник оформляет заказ"),
        # Короткий токен не матчится по префиксу («по» не должно матчить «покажи»)
        ("по", "Покажи сумму премий"),
    ],
)
def test_alias_does_not_match_unrelated_question(alias: str, question: str) -> None:
    assert not alias_matches_question(alias, question)


def test_matches_glossary_content_uses_declared_aliases() -> None:
    question = "Сколько единиц товаров купили клиенты из Германии?"
    assert matches_glossary_content(_CONTENT, question)
    # Без строки синонимов заголовок «позиция заказа» вопрос не покрывает
    assert not matches_glossary_content(
        "## [термин: позиция заказа] — таблицы order_items\nЗаказ состоит из позиций.\n",
        question,
    )
