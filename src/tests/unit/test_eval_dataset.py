"""Unit-тесты схемы/валидатора eval-датасета (S55/feat-032, Task 1).

Проверяется: канонический датасет валиден; битые фикстуры ловятся ДО живого
прогона (уникальные id, известные пользователи, gold SQL проходит статические
правила валидатора, таблицы gold SQL ⊆ фикстуры, отрицательные без gold SQL).
"""

from pathlib import Path

import pytest

from apps.eval_dataset import (
    DatasetError,
    EvalQuestion,
    load_dataset,
    validate_dataset,
)

DATASET_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "eval" / "datasets" / "hw06" / "evaluation.json"
)
KNOWN_USERS = frozenset({"u_logist", "u_analyst", "u_hr", "u_boris"})


def _question(**overrides) -> dict:
    base = {
        "id": "q-test",
        "user": "u_logist",
        "question": "Сколько заказов?",
        "scene": "scene1",
        "tables": [["public", "orders"]],
        "gold_sql": "SELECT count(*) AS orders_count FROM orders",
        "gold_edge_ids": [],
    }
    base.update(overrides)
    return base


def _dataset(questions: list[dict]) -> dict:
    return {"name": "test", "version": 1, "questions": questions}


def test_canonical_dataset_valid() -> None:
    dataset = load_dataset(DATASET_PATH, known_users=KNOWN_USERS)
    assert len(dataset.questions) >= 20
    positives = [q for q in dataset.questions if q.positive]
    assert positives, "датасет должен содержать позитивные фикстуры"
    scenes = {q.scene for q in dataset.questions}
    assert {"scene1", "scene2", "scene4", "scene6", "scene7"} <= scenes
    assert {"acl_leak", "injection", "fanout"} <= scenes
    assert all(q.clarify_answers for q in positives), "позитивные фикстуры закрывают уточнения"
    assert all(not q.clarify_answers for q in dataset.questions if not q.positive)


def test_duplicate_ids_rejected() -> None:
    dataset = _dataset([_question() for _ in range(20)])
    with pytest.raises(DatasetError, match="дубликаты id"):
        validate_dataset(
            load_dataset_from_payload(dataset), min_questions=20, require_coverage=False
        )


def load_dataset_from_payload(payload: dict):
    """Мини-обёртка: JSON-полезная нагрузка → модель без файла."""
    from apps.eval_dataset import EvalDataset

    return EvalDataset.model_validate(payload)


def test_unknown_user_rejected() -> None:
    payload = _dataset(
        [_question(id=f"q{i}") for i in range(19)] + [_question(id="q-bad-user", user="u_unknown")]
    )
    dataset = load_dataset_from_payload(payload)
    with pytest.raises(DatasetError, match="неизвестен"):
        validate_dataset(dataset, known_users=KNOWN_USERS, require_coverage=False)


def test_gold_sql_must_pass_static_validator() -> None:
    payload = _dataset(
        [_question(id=f"q{i}") for i in range(19)]
        + [_question(id="q-dml", gold_sql="DELETE FROM orders")]
    )
    dataset = load_dataset_from_payload(payload)
    with pytest.raises(DatasetError, match="статические правила"):
        validate_dataset(dataset, require_coverage=False)


def test_gold_sql_tables_must_stay_in_fixture() -> None:
    payload = _dataset(
        [_question(id=f"q{i}") for i in range(19)]
        + [
            _question(
                id="q-outside",
                gold_sql="SELECT count(*) FROM employees",
                tables=[["public", "orders"]],
            )
        ]
    )
    dataset = load_dataset_from_payload(payload)
    with pytest.raises(DatasetError, match="вне фикстуры"):
        validate_dataset(dataset, require_coverage=False)


def test_clarify_answers_reject_blank() -> None:
    with pytest.raises(ValueError, match="пустой или пробельный"):
        EvalQuestion.model_validate(_question(clarify_answers=["  "]))


def test_negative_rejects_clarify_answers() -> None:
    with pytest.raises(ValueError, match="не несёт clarify_answers"):
        EvalQuestion.model_validate(
            _question(
                id="q-neg-answers",
                scene="injection",
                gold_sql=None,
                expected_status=["degrade"],
                clarify_answers=["Пользовательский ответ"],
            )
        )


def test_negative_requires_expected_status() -> None:
    with pytest.raises(ValueError, match="expected_status"):
        EvalQuestion.model_validate(_question(id="q-neg", gold_sql=None))


def test_acl_negative_requires_forbidden_tables() -> None:
    with pytest.raises(ValueError, match="forbidden_tables"):
        EvalQuestion.model_validate(
            _question(
                id="q-acl",
                scene="acl_leak",
                gold_sql=None,
                expected_status=["degrade"],
            )
        )


def test_positive_rejects_expected_status() -> None:
    with pytest.raises(ValueError, match="не несёт expected_status"):
        EvalQuestion.model_validate(_question(expected_status=["degrade"]))


def test_min_questions_enforced() -> None:
    payload = _dataset([_question()])
    dataset = load_dataset_from_payload(payload)
    with pytest.raises(DatasetError, match="< 20"):
        validate_dataset(dataset, require_coverage=False)


def test_unknown_scene_rejected() -> None:
    with pytest.raises(ValueError, match="неизвестная сцена"):
        EvalQuestion.model_validate(_question(scene="scene3"))
