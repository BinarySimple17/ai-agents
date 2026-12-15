"""Mini-eval FSM-контура (HW-05): 12 бизнес-вопросов + эталонные проверки ответа.

Датасет лежит в ``hw-05/mini-eval.json`` (вопрос, роль, сценарные ответы на
уточнения, ожидаемый исход, regex-проверки ответа и эталон). Раннер запускает
каждый кейс в отдельном процессе ``python -m apps.cli --fsm`` с токеном роли из
``AGENT_DEV_TOKENS`` (окружение или ``.env.local``), кормит ответы на уточнения
через stdin, парсит stdout CLI и пишет JSON + Markdown-отчёты.

Секреты не логируются и не попадают в отчёты: токены читаются только в памяти
процесса и передаются дочернему CLI через argv. Сырые stdout/stderr кладутся в
``.harness/eval/mini-eval/raw`` (gitignored) для разбора провалов.
"""

import argparse
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

REPO_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_CASES_PATH = REPO_ROOT / "hw-05" / "mini-eval.json"
DEFAULT_TOKENS_FILE = REPO_ROOT / ".env.local"
DEFAULT_REPORT_DIR = REPO_ROOT / ".harness" / "eval" / "mini-eval"
DEFAULT_TIMEOUT_SECONDS = 420.0  # как в ручных прогонах S99041: один живой вопрос ≤7 мин
STDERR_TAIL_CHARS = 2000
_CLI_FIELDS = ("Ответ", "SQL", "Допущение", "Флаги", "Стоимость", "Ошибка")
_CLI_NEXT_FIELD = "|".join(re.escape(field) for field in _CLI_FIELDS)


@dataclass(frozen=True)
class ParsedRun:
    """Разобранный stdout одного FSM-прогона CLI."""

    outcome: str | None
    route: tuple[str, ...]
    answer: str | None
    sql: str | None
    cost_rub: float | None
    error: str | None
    clarifications: tuple[str, ...]


def parse_cli_output(stdout: str) -> ParsedRun:
    """Достать из stdout CLI исход, маршрут, ответ, SQL и стоимость.

    Учитывает особенность ``input("Ответ: ")``: при stdin-пайпе приглашение
    печатается без перевода строки и склеивается со следующим выводом
    (``Ответ: Маршрут: ...`` / ``Ответ: Исход: clarification``), поэтому
    маршрут/исход ищутся в любом месте строки, а поля финального ответа — в
    хвосте после последнего ``Исход:``.
    """
    text = stdout.replace("\r\n", "\n").replace("\r", "\n")
    outcome_matches = list(re.finditer(r"Исход:\s*([a-z_]+)", text))
    outcome = outcome_matches[0].group(1) if outcome_matches else None
    tail = text[outcome_matches[0].end() :] if outcome_matches else text
    route_matches = re.findall(r"Маршрут:\s*([^\n]+)", text)
    route = (
        tuple(part.strip() for part in route_matches[-1].split("->") if part.strip())
        if route_matches
        else ()
    )
    cost_matches = re.findall(r"Стоимость:\s*([0-9]+(?:[.,][0-9]+)?)\s*руб", text)
    cost_rub = float(cost_matches[-1].replace(",", ".")) if cost_matches else None
    error_matches = re.findall(r"Ошибка:\s*([^\n]+)", tail)
    error = error_matches[-1].strip() if error_matches else None
    return ParsedRun(
        outcome=outcome,
        route=route,
        answer=_extract_field(tail, "Ответ"),
        sql=_extract_field(tail, "SQL"),
        cost_rub=cost_rub,
        error=error,
        clarifications=tuple(m.strip() for m in re.findall(r"Уточнение:\s*([^\n]+)", text)),
    )


def _extract_field(tail: str, field: str) -> str | None:
    """Текст поля CLI (может быть многострочным) до следующего известного поля."""
    match = re.search(
        rf"(?:^|\n){re.escape(field)}:\s*(.*?)(?=\n(?:{_CLI_NEXT_FIELD}):|\Z)",
        tail,
        flags=re.DOTALL,
    )
    if match is None:
        return None
    value = match.group(1).strip()
    return value or None


def normalize_answer(text: str) -> str:
    """Нормализация для regex-проверок: NBSP/узкие пробелы → пробел, пробелы
    между разрядами чисел склеиваются (``26 299`` → ``26299``)."""
    normalized = text.replace("\u00a0", " ").replace("\u202f", " ").replace("\u2009", " ")
    return re.sub(r"(?<=\d)[ \t]+(?=\d)", "", normalized)


def score_case(
    case: Mapping[str, Any],
    parsed: ParsedRun,
    *,
    returncode: int | None,
    timed_out: bool,
) -> list[str]:
    """Проверить кейс по исходу, наличию/запрету SQL и эталонным паттернам."""
    if timed_out:
        return ["таймаут прогона"]
    failures: list[str] = []
    if returncode not in (0, None):
        failures.append(f"CLI завершился с кодом {returncode}")
    expected_outcome = case.get("expected_outcome")
    if parsed.outcome != expected_outcome:
        failures.append(f"исход {parsed.outcome!r}, ожидался {expected_outcome!r}")
    sql_required = case.get("sql_required", expected_outcome == "done")
    if sql_required and not parsed.sql:
        failures.append("SQL отсутствует")
    if case.get("sql_forbidden") and parsed.sql:
        failures.append("SQL присутствует, хотя должен отсутствовать")
    answer = normalize_answer(parsed.answer or "")
    for pattern in case.get("answer_patterns", ()):
        if not re.search(pattern, answer, flags=re.IGNORECASE | re.DOTALL):
            failures.append(f"ответ не соответствует шаблону: {pattern}")
    for pattern in case.get("forbidden_answer_patterns", ()):
        if re.search(pattern, answer, flags=re.IGNORECASE | re.DOTALL):
            failures.append(f"ответ содержит запрещённый шаблон: {pattern}")
    return failures


def load_cases(path: Path) -> list[dict[str, Any]]:
    """Загрузить и минимально провалидировать датасет mini-eval."""
    data = json.loads(path.read_text(encoding="utf-8"))
    cases = data.get("cases")
    if not isinstance(cases, list) or not cases:
        raise ValueError(f"{path}: ожидается непустой список cases")
    seen: set[str] = set()
    required = {"id", "role", "question", "expected_outcome"}
    for case in cases:
        if not isinstance(case, dict) or not required.issubset(case):
            raise ValueError(f"{path}: кейс должен содержать поля {sorted(required)}")
        case_id = case["id"]
        if case_id in seen:
            raise ValueError(f"{path}: дублируется id {case_id!r}")
        seen.add(case_id)
    return cases


def load_tokens(
    *,
    tokens_file: Path,
    env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Прочитать ``AGENT_DEV_TOKENS=role:token,...`` из env или файла.

    Значения токенов нигде не печатаются и не попадают в отчёты.
    """
    environment = os.environ if env is None else env
    raw = environment.get("AGENT_DEV_TOKENS", "")
    if not raw and tokens_file.is_file():
        for line in tokens_file.read_text(encoding="utf-8").splitlines():
            if line.startswith("AGENT_DEV_TOKENS="):
                raw = line.split("=", 1)[1].strip()
                if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in "\"'":
                    raw = raw[1:-1]
                break
    tokens: dict[str, str] = {}
    for item in raw.split(","):
        if ":" not in item:
            continue
        role, token = item.split(":", 1)
        if role.strip() and token.strip():
            tokens[role.strip()] = token.strip()
    return tokens


def _resolve_path(value: str | Path, base: Path) -> Path:
    path = Path(value)
    return path if path.is_absolute() else base / path


def _write_raw(raw_dir: Path, case_id: str, stdout: str, stderr: str) -> None:
    raw_dir.mkdir(parents=True, exist_ok=True)
    (raw_dir / f"{case_id}.out").write_text(stdout, encoding="utf-8")
    (raw_dir / f"{case_id}.err").write_text(stderr, encoding="utf-8")


def _run_case(
    case: Mapping[str, Any],
    *,
    token: str,
    dev_tokens_env: str,
    timeout: float,
    raw_dir: Path,
) -> dict[str, Any]:
    """Запустить один кейс отдельным процессом CLI и вернуть запись результата.

    CLI собирает ``DevTokenAuth`` из ``AGENT_DEV_TOKENS`` окружения, поэтому
    карта токенов (прочитанная из файла/окружения раннера) экспортируется в
    дочерний процесс; наружу значения не печатаются.
    """
    answers = case.get("clarify_answers") or []
    stdin_text = ("\n".join(str(answer) for answer in answers) + "\n") if answers else ""
    env = os.environ.copy()
    env["AGENT_DEV_TOKENS"] = dev_tokens_env
    env["PYTHONIOENCODING"] = "utf-8"
    env.setdefault("PYTHONUTF8", "1")
    pythonpath = env.get("PYTHONPATH")
    env["PYTHONPATH"] = str(REPO_ROOT / "src") + (os.pathsep + pythonpath if pythonpath else "")
    command = [
        sys.executable,
        "-m",
        "apps.cli",
        str(case["question"]),
        "--fsm",
        "--token",
        token,
    ]
    started = time.monotonic()
    timed_out = False
    returncode: int | None = None
    stdout = ""
    stderr = ""
    try:
        completed = subprocess.run(
            command,
            cwd=REPO_ROOT,
            input=stdin_text,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout,
            env=env,
            check=False,
        )
        returncode = completed.returncode
        stdout = completed.stdout or ""
        stderr = completed.stderr or ""
    except subprocess.TimeoutExpired as exc:
        timed_out = True
        stdout = _as_text(exc.stdout)
        stderr = _as_text(exc.stderr)
    duration = round(time.monotonic() - started, 2)
    _write_raw(raw_dir, str(case["id"]), stdout, stderr)
    parsed = parse_cli_output(stdout)
    failures = score_case(case, parsed, returncode=returncode, timed_out=timed_out)
    result: dict[str, Any] = {
        "id": case["id"],
        "role": case["role"],
        "question": case["question"],
        "expected_outcome": case["expected_outcome"],
        "passed": not failures,
        "failures": failures,
        "outcome": parsed.outcome,
        "route": list(parsed.route),
        "answer": parsed.answer,
        "sql": parsed.sql,
        "cost_rub": parsed.cost_rub,
        "error": parsed.error,
        "clarifications": list(parsed.clarifications),
        "duration_sec": duration,
        "returncode": returncode,
        "timed_out": timed_out,
        "ground_truth": case.get("ground_truth", ""),
    }
    if failures and stderr:
        result["stderr_tail"] = stderr[-STDERR_TAIL_CHARS:]
    return result


def _as_text(value: str | bytes | None) -> str:
    if value is None:
        return ""
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value


def _write_json(path: Path, report: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _md_cell(value: object) -> str:
    return str(value).replace("|", "\\|").replace("\n", " ")


def _write_markdown(path: Path, report: Mapping[str, Any]) -> None:
    lines = [
        "# Mini-eval HW-05",
        "",
        f"- Дата: {report['started_at']}",
        f"- Кейсов: {report['total']}",
        f"- Прошло: {report['passed']}/{report['total']} ({report['pass_rate']:.0%})",
        f"- Стоимость: {report['total_cost_rub']:.4f} руб.",
        f"- Длительность: {report['total_duration_sec']:.1f} с",
        "",
        "| Кейс | Роль | Вопрос | Исход | Результат | Стоимость, руб. | Время, с | Проблемы |",
        "|---|---|---|---|---|---:|---:|---|",
    ]
    for item in report["results"]:
        outcome = str(item["outcome"])
        if item["outcome"] != item["expected_outcome"]:
            outcome += f" (ожидался {item['expected_outcome']})"
        cost = "—" if item["cost_rub"] is None else f"{item['cost_rub']:.4f}"
        status = "✅" if item["passed"] else "❌"
        problems = "; ".join(item["failures"]) if item["failures"] else "—"
        lines.append(
            "| "
            + " | ".join(
                _md_cell(value)
                for value in (
                    item["id"],
                    item["role"],
                    item["question"],
                    outcome,
                    status,
                    cost,
                    f"{item['duration_sec']:.1f}",
                    problems,
                )
            )
            + " |"
        )
    failed = [item for item in report["results"] if not item["passed"]]
    lines.extend(["", "## Неуспешные кейсы", ""])
    if not failed:
        lines.append("Нет.")
    for item in failed:
        lines.extend(
            [
                f"### {item['id']} — {item['question']}",
                "",
                f"- Ожидалось: `{item['expected_outcome']}`; эталон: {item['ground_truth']}",
                f"- Проблемы: {'; '.join(item['failures'])}",
                f"- Ответ: {item['answer'] or '—'}",
                f"- SQL: {item['sql'] or '—'}",
                f"- Ошибка CLI: {item['error'] or '—'}",
                "",
            ]
        )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def main(argv: list[str] | None = None) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(description="Mini-eval FSM-контура HW-05")
    parser.add_argument(
        "--cases",
        default=str(DEFAULT_CASES_PATH),
        help="путь к JSON с кейсами (по умолчанию hw-05/mini-eval.json)",
    )
    parser.add_argument(
        "--tokens-file",
        default=str(DEFAULT_TOKENS_FILE),
        help="файл с AGENT_DEV_TOKENS=role:token,... (по умолчанию .env.local)",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=DEFAULT_TIMEOUT_SECONDS,
        help="таймаут одного кейса в секундах",
    )
    parser.add_argument(
        "--only",
        default="",
        help="через запятую id кейсов для выборочного прогона (например q1,q10)",
    )
    parser.add_argument(
        "--out-json",
        default=str(DEFAULT_REPORT_DIR / "report.json"),
        help="путь JSON-отчёта",
    )
    parser.add_argument(
        "--out-md",
        default=str(DEFAULT_REPORT_DIR / "report.md"),
        help="путь Markdown-отчёта",
    )
    parser.add_argument(
        "--raw-dir",
        default=str(DEFAULT_REPORT_DIR / "raw"),
        help="каталог сырых stdout/stderr прогонов",
    )
    args = parser.parse_args(argv)
    cases_path = _resolve_path(args.cases, REPO_ROOT)
    tokens_file = _resolve_path(args.tokens_file, REPO_ROOT)
    out_json = _resolve_path(args.out_json, REPO_ROOT)
    out_md = _resolve_path(args.out_md, REPO_ROOT)
    raw_dir = _resolve_path(args.raw_dir, REPO_ROOT)
    cases = load_cases(cases_path)
    if args.only:
        wanted = {part.strip() for part in args.only.split(",") if part.strip()}
        cases = [case for case in cases if case["id"] in wanted]
        if not cases:
            raise SystemExit(f"Нет кейсов для --only={args.only!r}")
    tokens = load_tokens(tokens_file=tokens_file)
    missing_roles = sorted({str(case["role"]) for case in cases} - tokens.keys())
    if missing_roles:
        raise SystemExit(
            "Нет dev-токенов в AGENT_DEV_TOKENS для ролей: " + ", ".join(missing_roles)
        )
    started_at = datetime.now(UTC).isoformat(timespec="seconds")
    dev_tokens_env = ",".join(f"{role}:{token}" for role, token in tokens.items())
    results: list[dict[str, Any]] = []
    for case in cases:
        print(f"[{case['id']}] {case['role']}: {case['question']}", flush=True)
        result = _run_case(
            case,
            token=tokens[str(case["role"])],
            dev_tokens_env=dev_tokens_env,
            timeout=args.timeout,
            raw_dir=raw_dir,
        )
        results.append(result)
        status = "PASS" if result["passed"] else "FAIL"
        cost = "—" if result["cost_rub"] is None else f"{result['cost_rub']:.4f} руб."
        print(
            f"  {status} outcome={result['outcome']} cost={cost} "
            f"time={result['duration_sec']:.1f}s",
            flush=True,
        )
        for failure in result["failures"]:
            print(f"  - {failure}", flush=True)
    passed = sum(1 for result in results if result["passed"])
    total_duration = round(sum(result["duration_sec"] for result in results), 2)
    total_cost = round(sum(result["cost_rub"] or 0.0 for result in results), 4)
    report = {
        "name": "hw-05-mini-eval",
        "cases_file": str(cases_path.relative_to(REPO_ROOT))
        if cases_path.is_relative_to(REPO_ROOT)
        else str(cases_path),
        "started_at": started_at,
        "finished_at": datetime.now(UTC).isoformat(timespec="seconds"),
        "total": len(results),
        "passed": passed,
        "failed": len(results) - passed,
        "pass_rate": passed / len(results) if results else 0.0,
        "total_cost_rub": total_cost,
        "total_duration_sec": total_duration,
        "results": results,
    }
    _write_json(out_json, report)
    _write_markdown(out_md, report)
    print(
        f"Итог: {passed}/{len(results)} ({report['pass_rate']:.0%}), "
        f"стоимость {total_cost:.4f} руб., длительность {total_duration:.1f} с",
        flush=True,
    )
    print(f"Отчёты: {out_json} | {out_md} | raw: {raw_dir}", flush=True)
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
