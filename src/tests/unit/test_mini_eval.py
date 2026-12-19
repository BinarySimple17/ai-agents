"""Юнит-тесты mini-eval HW-05: разбор stdout CLI, нормализация и скоринг."""

from pathlib import Path

from apps.mini_eval import (
    DEFAULT_CASES_PATH,
    ParsedRun,
    load_cases,
    load_tokens,
    normalize_answer,
    parse_cli_output,
    score_case,
)


def test_parse_cli_output_done_with_stdin_prompt_prefix() -> None:
    stdout = (
        "Уточнение: Считать ли только paid/shipped?\n"
        "Ответ: Маршрут: resolve_access -> clarify -> plan_joins -> execute_sql\n"
        "Исход: done\n"
        "Ответ: Всего 400 заказов.\n"
        "Вторая строка ответа.\n"
        "SQL: SELECT COUNT(*) AS orders_count FROM orders LIMIT 1000\n"
        "Стоимость: 0.0653 руб.\n"
    )
    parsed = parse_cli_output(stdout)
    assert parsed.outcome == "done"
    assert parsed.route == ("resolve_access", "clarify", "plan_joins", "execute_sql")
    assert parsed.answer == "Всего 400 заказов.\nВторая строка ответа."
    assert parsed.sql == "SELECT COUNT(*) AS orders_count FROM orders LIMIT 1000"
    assert parsed.cost_rub == 0.0653
    assert parsed.error is None
    assert parsed.clarifications == ("Считать ли только paid/shipped?",)


def test_parse_cli_output_clarification_ttl() -> None:
    stdout = (
        "Уточнение: Уточните, о каких сущностях речь?\n"
        "Ответ: Уточнение: Уточните, ноябрь какого года?\n"
        "Ответ: Исход: clarification\n"
        "Ошибка: ответ на уточняющий вопрос не получен — сессия истечёт по TTL\n"
    )
    parsed = parse_cli_output(stdout)
    assert parsed.outcome == "clarification"
    assert parsed.answer is None
    assert parsed.sql is None
    assert parsed.error is not None
    assert "TTL" in parsed.error
    assert len(parsed.clarifications) == 2


def test_parse_cli_output_degrade_keeps_answer_and_error() -> None:
    stdout = (
        "Маршрут: generate_sql -> diagnose_error -> degrade\n"
        "Исход: degrade\n"
        "Ответ: Не удалось построить корректный SQL.\n"
        "Ошибка: попытки исчерпаны\n"
        "Стоимость: 0.25 руб.\n"
    )
    parsed = parse_cli_output(stdout)
    assert parsed.outcome == "degrade"
    assert parsed.answer == "Не удалось построить корректный SQL."
    assert parsed.sql is None
    assert parsed.error == "попытки исчерпаны"
    assert parsed.cost_rub == 0.25


def test_normalize_answer_removes_digit_group_spaces() -> None:
    raw = "Выручка 26\u00a0299 ₽, итого 259 898 руб. и 91\u202f427."
    assert normalize_answer(raw) == "Выручка 26299 ₽, итого 259898 руб. и 91427."


def test_score_case_accepts_matching_answer_and_rejects_wrong_numbers() -> None:
    case = {
        "expected_outcome": "done",
        "sql_required": True,
        "answer_patterns": [r"\b400\b"],
    }
    good = ParsedRun(
        outcome="done",
        route=(),
        answer="В базе 400 заказов.",
        sql="SELECT COUNT(*) FROM orders",
        cost_rub=0.1,
        error=None,
        clarifications=(),
    )
    assert score_case(case, good, returncode=0, timed_out=False) == []
    bad = ParsedRun(
        outcome="done",
        route=(),
        answer="В базе 401 заказ.",
        sql="SELECT COUNT(*) FROM orders",
        cost_rub=0.1,
        error=None,
        clarifications=(),
    )
    failures = score_case(case, bad, returncode=0, timed_out=False)
    assert failures == ["ответ не соответствует шаблону: \\b400\\b"]


def test_score_case_checks_required_and_forbidden_sql() -> None:
    done_without_sql = ParsedRun(
        outcome="done",
        route=(),
        answer="400",
        sql=None,
        cost_rub=None,
        error=None,
        clarifications=(),
    )
    failures = score_case(
        {"expected_outcome": "done", "sql_required": True, "answer_patterns": [r"\b400\b"]},
        done_without_sql,
        returncode=0,
        timed_out=False,
    )
    assert "SQL отсутствует" in failures

    clarification_with_sql = ParsedRun(
        outcome="clarification",
        route=(),
        answer=None,
        sql="SELECT * FROM orders LIMIT 1",
        cost_rub=None,
        error=None,
        clarifications=(),
    )
    failures = score_case(
        {
            "expected_outcome": "clarification",
            "sql_required": False,
            "sql_forbidden": True,
            "answer_patterns": [],
        },
        clarification_with_sql,
        returncode=0,
        timed_out=False,
    )
    assert "SQL присутствует, хотя должен отсутствовать" in failures


def test_score_case_reports_timeout_only() -> None:
    parsed = ParsedRun(None, (), None, None, None, None, ())
    assert score_case({}, parsed, returncode=None, timed_out=True) == ["таймаут прогона"]


def test_load_tokens_prefers_env_and_parses_pairs(tmp_path: Path) -> None:
    tokens_file = tmp_path / ".env.local"
    tokens_file.write_text("AGENT_DEV_TOKENS=u_logist:file-token,u_hr:hr-token\n", encoding="utf-8")
    from_file = load_tokens(tokens_file=tokens_file, env={})
    assert from_file == {"u_logist": "file-token", "u_hr": "hr-token"}
    from_env = load_tokens(
        tokens_file=tokens_file,
        env={"AGENT_DEV_TOKENS": "u_analyst:env-token"},
    )
    assert from_env == {"u_analyst": "env-token"}


def test_default_dataset_has_12_cases_with_unique_ids() -> None:
    cases = load_cases(DEFAULT_CASES_PATH)
    assert [case["id"] for case in cases] == [f"q{i}" for i in range(1, 13)]
    assert {case["expected_outcome"] for case in cases} == {"done", "clarification"}


def test_parse_target_cli_output_fields_and_route() -> None:
    """S11011: целевой runtime печатает Маршрут/Исход/Ответ/SQL/Допущение/Флаги/Стоимость."""
    stdout = (
        "Маршрут: resolve_access -> clarify -> solve -> reason -> act -> "
        "reason -> act -> interpret\n"
        "Исход: done\n"
        "Ответ: Всего 400 заказов.\n"
        "SQL: SELECT count(*) AS orders_count FROM orders LIMIT 1000\n"
        "Допущение: Учитывались только доставленные заказы.\n"
        "Допущение: Период — весь доступный.\n"
        "Флаги: усечение, неполный\n"
        "Стоимость: 0.1234 руб.\n"
    )
    parsed = parse_cli_output(stdout)
    assert parsed.outcome == "done"
    assert parsed.route == (
        "resolve_access",
        "clarify",
        "solve",
        "reason",
        "act",
        "reason",
        "act",
        "interpret",
    )
    assert parsed.answer == "Всего 400 заказов."
    assert parsed.sql == "SELECT count(*) AS orders_count FROM orders LIMIT 1000"
    assert parsed.cost_rub == 0.1234
    assert parsed.error is None
    assert parsed.clarifications == ()


def test_parse_target_cli_clarification_pause() -> None:
    stdout = (
        "Уточнение: Уточните период анализа?\n"
        "Ответ: За 2025 год\n"
        "Маршрут: resolve_access -> clarify -> solve -> reason -> act -> interpret\n"
        "Исход: done\n"
        "Ответ: Всего 400 заказов.\n"
        "SQL: SELECT count(*) AS orders_count FROM orders LIMIT 1000\n"
        "Стоимость: 0.05 руб.\n"
    )
    parsed = parse_cli_output(stdout)
    assert parsed.outcome == "done"
    assert parsed.clarifications == ("Уточните период анализа?",)
    assert parsed.route[-1] == "interpret"
    assert parsed.answer == "Всего 400 заказов."
