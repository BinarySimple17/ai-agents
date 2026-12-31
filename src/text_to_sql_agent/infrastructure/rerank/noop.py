"""`NoopReranker` — заглушка реранкера: порядок поиска сохраняется (D-026 доп. 6).

Заглушка сознательно не вызывает внешних моделей: реальный cross-encoder —
отдельное решение владельца (сеть только через LLM-шлюз, бюджет ADR-007).
Проводка через порт позволяет включить адаптер без правки потребителя.
"""

from text_to_sql_agent.application.ports.vector_store import KnowledgeDocument


class NoopReranker:
    """Не меняет порядок; `top_k` режет хвост, как это сделал бы реранкер."""

    def rerank(
        self,
        query: str,
        documents: list[KnowledgeDocument],
        *,
        top_k: int | None = None,
    ) -> list[KnowledgeDocument]:
        if top_k is not None and top_k <= 0:
            raise ValueError(f"top_k должен быть положительным или None, получен {top_k}")
        if top_k is None:
            return list(documents)
        return list(documents[:top_k])
