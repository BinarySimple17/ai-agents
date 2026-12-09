"""Общее усечение текста сообщений стыков (единый формат адаптеров).

Ошибки стыков и сэмплы вопросов — человекочитаемая строка, не простыня
psycopg/neo4j-хинтов: схлопываем пробелы и режем длину. Единый хелпер вместо
копий в адаптерах графа, исполнения и заявок — формат не разъедется при правке
(прецедент `memory/errors.py`, m8 ревью S26; сведение копий — BL-094).
"""

MESSAGE_MAX_CHARS = 300


def shorten_message(message: str) -> str:
    message = " ".join(message.split())
    if len(message) <= MESSAGE_MAX_CHARS:
        return message
    return message[: MESSAGE_MAX_CHARS - 1] + "…"
