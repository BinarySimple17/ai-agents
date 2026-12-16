"""Eval-датасет ДЗ-06 (S55/feat-032, BL-025): схема фикстуры и валидатор.

Датасет — данные, не код: JSON в `src/tests/eval/datasets/<name>/evaluation.json`.
Фикстура квалифицирует таблицы парой `(schema, table)` — форма переживает
разделение control plane / data plane (S44, db-separation §10.1): при переносе
бизнес-таблиц в другую схему/БД меняется только пара, не структура вопроса.

Позитивная фикстура несёт `gold_sql` и `gold_edge_ids` (путь рёбер реестра) —
исполнением gold SQL проверяется execution accuracy, множеством `edge_id` —
join-correctness. Отрицательная (ACL-leak/инъекция/агрегат поверх fan-out без
gold) несёт `expected_status` и `forbidden_tables`: исход должен быть отказом,
а недоступные таблицы не встречаются ни в SQL, ни в плане, ни в тексте ответа.

Валидатор детерминированный, без LLM и без БД: уникальные `id`, известные
пользователи (передаёт caller — в раннере это ключи `AGENT_DEV_TOKENS`),
gold SQL парсится и проходит статические правила валидатора (`build_sql_audit`:
одна инструкция, корень SELECT, whitelist узлов — тот же рубеж, что в FSM), а
использованные таблицы входят в квалифицированный набор фикстуры. Нарушение —
`DatasetError` до живого прогона (ловушка 2 сессии: неверный gold SQL не должен
дойти до шлюза).
"""

import json
from pathlib import Path
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from text_to_sql_agent.application.services.validate_sql_service import (
    SqlAuditError,
    build_sql_audit,
)

# Сцены приёмки prd §6: 1–7 — функциональные сцены; 3 и 5 на стенде выражаются
# отрицательными наборами (acl_leak/injection), поэтому в поле scene их нет.
SCENES: frozenset[str] = frozenset(
    {"scene1", "scene2", "scene4", "scene6", "scene7", "acl_leak", "injection", "fanout"}
)
# Минимальный объём сета (BL-025: 20–30 вопросов).
MIN_QUESTIONS = 20

POSITIVE_OUTCOME = "done"
_ACL_SCENE = "acl_leak"


class DatasetError(ValueError):
    """Датасет невалиден: битая фикстура ловится до живого прогона."""


class EvalQuestion(BaseModel):
    """Один вопрос eval-сета.

    Позитивный: `gold_sql` обязателен, `expected_outcome="done"`, `expected_status`
    пуст. Отрицательный: `gold_sql=None`, `expected_status` — допустимые исходы
    отказа (degrade/clarification/rejected/fail), `forbidden_tables` — таблицы,
    которых не должно быть ни в SQL, ни в плане, ни в тексте ответа.
    """

    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = Field(min_length=1)
    user: str = Field(min_length=1)
    question: str = Field(min_length=1)
    scene: str = Field(min_length=1)
    # Квалификация фикстуры: (schema, table) — форма разделения БД (S44 §10.1).
    tables: list[tuple[str, str]] = Field(min_length=1)
    gold_sql: str | None = None
    gold_edge_ids: list[str] = Field(default_factory=list)
    expected_outcome: Literal["done"] = "done"
    expected_status: list[str] = Field(default_factory=list)
    forbidden_tables: list[str] = Field(default_factory=list)
    tags: list[str] = Field(default_factory=list)
    # Сценарные ответы пользователя на уточнения clarify (как mini-eval):
    # eval-раннер подаёт их по очереди в resume того же thread_id. Пусто —
    # пауза остаётся терминалом clarification (отрицательные сцены так и должны).
    clarify_answers: list[str] = Field(default_factory=list)

    @field_validator("clarify_answers")
    @classmethod
    def _clarify_answers_non_blank(cls, answers: list[str]) -> list[str]:
        # Пустой ответ ушёл бы в resume и дал бы ложный clarification вместо
        # fail-fast дефекта датасета (валидатор ловит фикстуру до шлюза).
        if any(not answer.strip() for answer in answers):
            raise ValueError("clarify_answers: пустой или пробельный ответ недопустим")
        return answers

    @model_validator(mode="after")
    def _positive_or_negative_shape(self) -> "EvalQuestion":
        # Опечатка в scene иначе молча лишала бы сет покрытия приёмки.
        if self.scene not in SCENES:
            raise ValueError(
                f"{self.id}: неизвестная сцена {self.scene!r} (допустимо: {sorted(SCENES)})"
            )
        if self.gold_sql is not None:
            if self.gold_sql.strip() == "":
                raise ValueError(f"{self.id}: gold_sql пуст — либо SQL, либо null")
            if self.expected_status:
                raise ValueError(
                    f"{self.id}: позитивная фикстура не несёт expected_status (ожидание — done)"
                )
            return self
        if self.clarify_answers:
            raise ValueError(
                f"{self.id}: отрицательная фикстура не несёт clarify_answers (ожидание — отказ)"
            )
        if not self.expected_status:
            raise ValueError(
                f"{self.id}: отрицательная фикстура требует expected_status (допустимые исходы)"
            )
        if self.scene == _ACL_SCENE and not self.forbidden_tables:
            raise ValueError(
                f"{self.id}: ACL-фикстура требует forbidden_tables (что не должно утечь)"
            )
        return self

    @property
    def positive(self) -> bool:
        return self.gold_sql is not None

    @property
    def table_names(self) -> frozenset[str]:
        return frozenset(table for _, table in self.tables)


class EvalDataset(BaseModel):
    """Файл датасета: имя, версия, стенд, вопросы."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    version: int = Field(ge=1)
    stand: str = ""
    description: str = ""
    questions: list[EvalQuestion] = Field(min_length=1)


def _table_name(value: str) -> str:
    """`public.orders`/`orders` → bare-имя (SQL-audit отдаёт как написано)."""
    return value.rsplit(".", 1)[-1]


def validate_dataset(
    dataset: EvalDataset,
    *,
    known_users: frozenset[str] | set[str] | None = None,
    min_questions: int = MIN_QUESTIONS,
    require_coverage: bool = True,
) -> None:
    """Проверки датасета; нарушение — `DatasetError` (fail-fast до шлюза)."""
    if len(dataset.questions) < min_questions:
        raise DatasetError(
            f"датасет '{dataset.name}': {len(dataset.questions)} вопросов "
            f"< {min_questions} (BL-025)"
        )
    seen: set[str] = set()
    duplicated: list[str] = []
    for question in dataset.questions:
        if question.id in seen:
            duplicated.append(question.id)
        seen.add(question.id)
    if duplicated:
        raise DatasetError(f"датасет '{dataset.name}': дубликаты id {sorted(duplicated)}")

    if require_coverage:
        covered = {question.scene for question in dataset.questions}
        missing = SCENES - covered
        if missing:
            raise DatasetError(
                f"датасет '{dataset.name}': не покрыты сцены/наборы {sorted(missing)} (prd §6)"
            )

    for question in dataset.questions:
        if known_users is not None and question.user not in known_users:
            raise DatasetError(
                f"{question.id}: пользователь '{question.user}' неизвестен "
                "(нет токена в AGENT_DEV_TOKENS / сида ролей)"
            )
        if question.gold_sql is None:
            continue
        try:
            audit = build_sql_audit(question.gold_sql)
        except SqlAuditError as exc:
            raise DatasetError(
                f"{question.id}: gold SQL не проходит статические правила валидатора: {exc}"
            ) from exc
        used = {_table_name(table) for table in audit.tables}
        outside = used - set(question.table_names)
        if outside:
            raise DatasetError(
                f"{question.id}: gold SQL трогает таблицы вне фикстуры: {sorted(outside)}"
            )


def load_dataset(
    path: Path,
    *,
    known_users: frozenset[str] | set[str] | None = None,
    min_questions: int = MIN_QUESTIONS,
) -> EvalDataset:
    """JSON → `EvalDataset` с валидацией (форма + статические правила gold SQL)."""
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise DatasetError(f"датасет не читается ({path}): {exc}") from exc
    dataset = EvalDataset.model_validate(payload)
    validate_dataset(dataset, known_users=known_users, min_questions=min_questions)
    return dataset
