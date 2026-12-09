"""Общее усечение текста сообщений стыков (единый формат адаптеров).

Ошибки стыков и сэмплы вопросов — человекочитаемая строка, не простыня
psycopg/neo4j-хинтов: схлопываем пробелы и режем длину. Единый хелпер вместо
копий в адаптерах графа, исполнения и заявок — формат не разъедется при правке
(прецедент `memory/errors.py`, m8 ревью S26; сведение копий — BL-094).
"""

MESSAGE_MAX_CHARS = 300
# Минимум для осмысленного усечения: 1 символ + многоточие.
_MIN_MAX_CHARS = 2


def shorten_message(message: str, max_chars: int = MESSAGE_MAX_CHARS) -> str:
    """Схлопнуть пробелы и усечь до `max_chars` (границей — многоточие).

    `max_chars` параметром, а не одной глобальной ручкой: диагностика стыка и
    приватность сэмпла вопроса (`question_sample`) — разные политики, сейчас
    совпадают по значению (review S87 M4).
    """
    if max_chars < _MIN_MAX_CHARS:
        raise ValueError(f"max_chars должен быть ≥ {_MIN_MAX_CHARS}: иначе усечение удлиняет текст")
    message = " ".join(message.split())
    if len(message) <= max_chars:
        return message
    return message[: max_chars - 1] + "…"
