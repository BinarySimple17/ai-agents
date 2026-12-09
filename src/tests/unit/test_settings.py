"""Юнит-тесты Settings (S03 Task 1): fail-fast на обязательных, дефолты, секреты.

Тесты герметичны: окружение чистится от всех переменных Settings (conftest
подгружает реальный .env в os.environ), .env-файл исключается chdir'ом во
временную папку / явным `_env_file=None`.
"""

import traceback
from pathlib import Path

import pytest
from pydantic import ValidationError

from text_to_sql_agent.config.settings import LOCAL_LLM_BASE_URL, Settings, load_settings

# Полный перечень env-переменных Settings (синхрон с .env.example, без compose-блока)
ENV_NAMES = (
    "LLM_BASE_URL",
    "LLM_API_KEY",
    "LLM_REQUEST_TIMEOUT_S",
    "LLM_REASONING_EFFORT",
    "EMBEDDING_BASE_URL",
    "MODEL_CHEAP",
    "MODEL_MID",
    "MODEL_STRONG",
    "BUDGET_PER_REQUEST_RUB",
    "MODEL_CHEAP_PRICE_IN",
    "MODEL_CHEAP_PRICE_OUT",
    "MODEL_MID_PRICE_IN",
    "MODEL_MID_PRICE_OUT",
    "MODEL_STRONG_PRICE_IN",
    "MODEL_STRONG_PRICE_OUT",
    "EMBEDDING_MODEL",
    "WORLD_SCHEMA",
    "DB_TOPOLOGY",
    "POSTGRES_DSN",
    "AGENT_RO_DSN",
    "AGENT_CI_DSN",
    "AGENT_PLANNER_DSN",
    "AGENT_TRACE_DSN",
    "AGENT_ANALYTICS_DSN",
    "AUTH_OWNER_DSN",
    "REGISTRY_WRITER_DSN",
    "VALKEY_URL",
    "NEO4J_URI",
    "NEO4J_USER",
    "NEO4J_PASSWORD",
    "AGENT_RO_PASSWORD",
    "AGENT_PLANNER_PASSWORD",
    "AGENT_TRACE_PASSWORD",
    "REGISTRY_WRITER_PASSWORD",
    "TRACE_JSONL_PATH",
    # S53: auth — секреты и операционные настройки (иначе .env разработчика
    # протекает в load_settings-тесты)
    "AUTH_OWNER_PASSWORD",
    "AUTH_HOST",
    "AUTH_PORT",
    "AUTH_PROVIDER",
    "AUTH_JWT_PRIVATE_KEY_PATH",
    "AUTH_JWT_PUBLIC_KEY_PATH",
    "AUTH_JWT_ALGORITHM",
    "AUTH_JWT_KID",
    "AUTH_JWT_ISSUER",
    "AUTH_JWT_AUDIENCE",
    "AUTH_TOKEN_TTL_S",
    "AUTH_COOKIE_NAME",
    "AUTH_COOKIE_SECURE",
    "AUTH_LOGIN_RATE_PER_MIN_IP",
    "AUTH_LOGIN_RATE_PER_MIN_LOGIN",
    "AUTH_DEMO_USERS",
    # S76: capability-check (иначе локальный .env уронит герметичные тесты)
    "CAPABILITY_CHECK_ENABLED",
    "CAPABILITY_CHECK_INTERVAL_S",
    "CAPABILITY_CHECK_TIMEOUT_S",
    # S83: CI-гейт (иначе локальный .env уронит герметичные тесты)
    "EDGE_CI_MAX_SCAN_ROWS",
    "EDGE_CI_OVERLAP_ROWS",
    "EDGE_CI_PROBE_TIMEOUT_S",
    "EDGE_CI_MAX_EDGES_PER_RUN",
    # S90: evidence очереди FK-кандидатов (отдельный предел прогона)
    "EDGE_CI_MAX_CANDIDATES_PER_RUN",
)

REQUIRED_ENV = {
    "LLM_BASE_URL": "https://gateway.test/api/v1",
    "LLM_API_KEY": "sk-test",
    "MODEL_CHEAP": "cheap-1",
    "MODEL_MID": "mid-1",
    "MODEL_STRONG": "strong-1",
    "BUDGET_PER_REQUEST_RUB": "2",
    "MODEL_CHEAP_PRICE_IN": "3.2",
    "MODEL_CHEAP_PRICE_OUT": "13",
    "MODEL_MID_PRICE_IN": "8",
    "MODEL_MID_PRICE_OUT": "12",
    "MODEL_STRONG_PRICE_IN": "299",
    "MODEL_STRONG_PRICE_OUT": "939",
    "EMBEDDING_MODEL": "embed-1",
    # S86: фикстура — co-located карта; топология задаётся явно, чтобы дефолт
    # split (cutover) не ломал герметичные тесты «одного endpoint'а».
    "DB_TOPOLOGY": "single",
    "POSTGRES_DSN": "postgresql://postgres:postgres@127.0.0.1:5432/agent",
    "AGENT_RO_DSN": "postgresql://agent_ro:agent_ro@127.0.0.1:5432/agent",
    "AGENT_CI_DSN": "postgresql://agent_ci_probe:agent_ci_probe@127.0.0.1:5432/agent",
    "AGENT_PLANNER_DSN": "postgresql://agent_planner:agent_planner@127.0.0.1:5432/agent",
    "AGENT_TRACE_DSN": "postgresql://agent_trace:agent_trace@127.0.0.1:5432/agent",
    "VALKEY_URL": "redis://127.0.0.1:6379/0",
    "NEO4J_URI": "bolt://127.0.0.1:7687",
    "NEO4J_USER": "neo4j",
    "NEO4J_PASSWORD": "neo4j-pw",
    "AGENT_RO_PASSWORD": "agent_ro",
    "AGENT_PLANNER_PASSWORD": "agent_planner",
    "AGENT_TRACE_PASSWORD": "agent_trace",
    "REGISTRY_WRITER_PASSWORD": "registry_writer",
}


@pytest.fixture()
def clean_env(monkeypatch, tmp_path):
    """Герметичное окружение: без .env-файла и без переменных Settings."""
    for name in ENV_NAMES:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.chdir(tmp_path)  # Settings(env_file=".env") не находит файл
    return monkeypatch


def _set_required(monkeypatch, **overrides: str) -> None:
    values = {**REQUIRED_ENV, **overrides}
    for key, value in values.items():
        monkeypatch.setenv(key, value)


def test_fail_fast_lists_missing_vars(clean_env):
    with pytest.raises(RuntimeError) as exc:
        load_settings()
    message = str(exc.value)
    assert "LLM_API_KEY" in message
    assert "MODEL_CHEAP" in message
    assert ".env.example" in message  # внятная подсказка, не сырой ValidationError


def test_load_ok_defaults_and_mapping(clean_env):
    _set_required(clean_env)
    settings = load_settings()
    assert settings.model_cheap == "cheap-1"  # MODEL_CHEAP → model_cheap
    assert settings.budget_per_request_rub == 2.0
    assert settings.llm_api_key.get_secret_value() == "sk-test"
    # Не-секретные операционные параметры — единственные с дефолтом в коде
    assert settings.llm_request_timeout_s == 15.0
    assert settings.trace_jsonl_path == Path(".harness/traces/trace.jsonl")
    # S76/BL-067 1.5: проба источника включена, период 30 мин, предел пробы 5 s
    assert settings.capability_check_enabled is True
    assert settings.capability_check_interval_s == 1800
    assert settings.capability_check_timeout_s == 5.0
    # S82/BL-067 2.8 (R4): порог свежести снимка — 24 ч, границы 10 мин..7 сут
    assert settings.source_snapshot_max_age_s == 86400


def test_capability_check_bounds(clean_env):
    """R2/R5: период не меньше 10 s, предел пробы не выше канона SQL-канала (30 s)."""
    _set_required(clean_env, CAPABILITY_CHECK_INTERVAL_S="5")
    with pytest.raises(ValidationError, match="capability_check_interval_s"):
        load_settings()
    _set_required(clean_env, CAPABILITY_CHECK_TIMEOUT_S="31")
    with pytest.raises(ValidationError, match="capability_check_timeout_s"):
        load_settings()


def test_source_snapshot_max_age_bounds(clean_env):
    """R4: низ 600 s (не меньше цепочки ingest→index→smoke), верх 604800 s."""
    _set_required(clean_env, SOURCE_SNAPSHOT_MAX_AGE_S="599")
    with pytest.raises(ValidationError, match="source_snapshot_max_age_s"):
        load_settings()
    _set_required(clean_env, SOURCE_SNAPSHOT_MAX_AGE_S="604801")
    with pytest.raises(ValidationError, match="source_snapshot_max_age_s"):
        load_settings()


def test_edge_ci_cost_guard_bounds(clean_env):
    """S84/R4: полного скана и прогона без cap нет — границы Settings."""
    _set_required(clean_env, EDGE_CI_MAX_SCAN_ROWS="1000001")
    with pytest.raises(ValidationError, match="edge_ci_max_scan_rows"):
        load_settings()
    _set_required(clean_env, EDGE_CI_MAX_EDGES_PER_RUN="501")
    with pytest.raises(ValidationError, match="edge_ci_max_edges_per_run"):
        load_settings()
    _set_required(clean_env, EDGE_CI_MAX_EDGES_PER_RUN="0")
    with pytest.raises(ValidationError, match="edge_ci_max_edges_per_run"):
        load_settings()
    # S90/BL-105: предел кандидатов — 1..1000 (отдельно от рёбер).
    _set_required(clean_env, EDGE_CI_MAX_CANDIDATES_PER_RUN="1001")
    with pytest.raises(ValidationError, match="edge_ci_max_candidates_per_run"):
        load_settings()
    _set_required(clean_env, EDGE_CI_MAX_CANDIDATES_PER_RUN="0")
    with pytest.raises(ValidationError, match="edge_ci_max_candidates_per_run"):
        load_settings()


def test_secret_never_leaks_into_repr(clean_env):
    _set_required(clean_env)
    settings = load_settings()
    assert "sk-test" not in repr(settings)
    assert "sk-test" not in str(settings)
    assert "neo4j-pw" not in repr(settings)
    # DSN содержат пароль — тоже SecretStr (ревью S03 Important-3)
    assert "postgres:postgres@" not in repr(settings)
    assert "agent_ro:agent_ro@" not in repr(settings)


def test_dev_tokens_never_leak_into_repr(clean_env):
    # Регрессия (ревью S05 Important-2): dev-токены — credential как пароли,
    # SecretStr; до фикса field был plain str и repr(Settings) печатал токен
    _set_required(clean_env, AGENT_DEV_TOKENS="u_analyst:super-secret-token")
    settings = load_settings()
    assert "super-secret-token" not in repr(settings)
    assert "super-secret-token" not in str(settings)
    # Функциональность сохранена: парсер читает через get_secret_value()
    assert settings.dev_token_map == {"u_analyst": "super-secret-token"}


def test_auth_secrets_never_leak_into_repr(clean_env):
    """S53: демо-пароли и пароль роли auth_owner — SecretStr (как пароли БД)."""
    _set_required(
        clean_env,
        AUTH_OWNER_PASSWORD="auth-owner-secret-pw",
        AUTH_DEMO_USERS="u_analyst:demo-secret-pw",
    )
    settings = load_settings()
    assert "auth-owner-secret-pw" not in repr(settings)
    assert "demo-secret-pw" not in str(settings)
    assert settings.auth_demo_map == {"u_analyst": "demo-secret-pw"}


def test_compose_only_vars_ignored(clean_env):
    _set_required(clean_env)
    clean_env.setenv("POSTGRES_DB", "agent")
    clean_env.setenv("POSTGRES_USER", "postgres")
    clean_env.setenv("POSTGRES_PASSWORD", "postgres")
    settings = load_settings()  # extra="ignore" — compose-блок не ломает Settings
    assert settings.postgres_dsn.get_secret_value().endswith("/agent")


def test_non_positive_budget_rejected(clean_env):
    _set_required(clean_env, BUDGET_PER_REQUEST_RUB="0")
    with pytest.raises(ValidationError):
        load_settings()


def test_agent_planner_dsn_is_explicit_field(clean_env):
    """S72/BL-067 1.1: DSN канала — явное поле, значение берётся как есть.

    Подстановки учётки/пароля из POSTGRES_DSN больше нет: planner-DSN не содержит
    сервисный пароль и не собирается из другого DSN.
    """
    _set_required(
        clean_env,
        POSTGRES_DSN="postgresql://postgres:service-pw@dbhost:5432/agentdb",
        AGENT_PLANNER_DSN="postgresql://agent_planner:pl%40nner%3Apw@dbhost:5432/agentdb",
        AGENT_RO_DSN="postgresql://agent_ro:agent_ro@dbhost:5432/agentdb",
        AGENT_CI_DSN="postgresql://agent_ci_probe:agent_ci_probe@dbhost:5432/agentdb",
        AGENT_TRACE_DSN="postgresql://agent_trace:agent_trace@dbhost:5432/agentdb",
    )
    settings = load_settings()
    dsn = settings.agent_planner_dsn.get_secret_value()
    assert dsn == "postgresql://agent_planner:pl%40nner%3Apw@dbhost:5432/agentdb"
    assert "service-pw" not in dsn
    assert settings.db_topology == "single"  # явный профиль фикстуры (не дефолт)


def test_default_topology_is_split(clean_env):
    """S86 cutover (R4): без DB_TOPOLOGY дефолт — split, split-карта валидна."""
    _set_required(
        clean_env,
        AGENT_RO_DSN="postgresql://agent_ro:agent_ro@127.0.0.1:5433/agent",
        AGENT_CI_DSN="postgresql://agent_ci_probe:agent_ci_probe@127.0.0.1:5433/agent",
    )
    clean_env.delenv("DB_TOPOLOGY", raising=False)
    settings = load_settings()
    assert settings.db_topology == "split"


def test_empty_required_dsn_rejected(clean_env):
    """Пустой обязательный DSN — отказ конфигурации, не дефолт с секретом."""
    _set_required(clean_env, AGENT_PLANNER_DSN="   ")
    with pytest.raises(ValidationError, match="agent_planner_dsn"):
        load_settings()


def test_single_topology_rejects_separate_endpoint(clean_env):
    """single: data и control — один endpoint (host, port, db); иначе — ошибка."""
    _set_required(
        clean_env,
        AGENT_RO_DSN="postgresql://agent_ro:agent_ro@127.0.0.1:5433/agent",
        AGENT_CI_DSN="postgresql://agent_ci_probe:agent_ci_probe@127.0.0.1:5433/agent",
    )
    with pytest.raises(ValidationError, match="DB_TOPOLOGY=single"):
        load_settings()


def test_single_topology_rejects_control_group_divergence(clean_env):
    """single: расхождение внутри control-группы — ошибка конфигурации."""
    _set_required(
        clean_env,
        AGENT_TRACE_DSN="postgresql://agent_trace:agent_trace@127.0.0.1:5433/agent",
    )
    with pytest.raises(ValidationError, match="control-каналы"):
        load_settings()


def test_split_topology_requires_separate_data_plane(clean_env):
    """split: data plane отличается endpoint'ом (порт входит в ключ, ADR-013 §4a.1)."""
    _set_required(
        clean_env,
        DB_TOPOLOGY="split",
        AGENT_RO_DSN="postgresql://agent_ro:agent_ro@127.0.0.1:5433/agent",
        AGENT_CI_DSN="postgresql://agent_ci_probe:agent_ci_probe@127.0.0.1:5433/agent",
    )
    assert load_settings().db_topology == "split"
    # co-located (тот же endpoint) в split — не топология разделения
    _set_required(clean_env, DB_TOPOLOGY="split")
    with pytest.raises(ValidationError, match="DB_TOPOLOGY=split"):
        load_settings()


def test_dsn_channels_must_not_share_role(clean_env):
    """Один DSN допустим, одна учётка на двух каналах — нет (R2 canon-check S72)."""
    _set_required(
        clean_env,
        AGENT_PLANNER_DSN="postgresql://postgres:agent_planner@127.0.0.1:5432/agent",
    )
    with pytest.raises(ValidationError, match="учётная запись 'postgres'"):
        load_settings()


def test_dsn_parse_error_never_echoes_secret(clean_env):
    """R2 canon-check S72: сообщение разбора DSN не содержит фрагмент пароля.

    Пин на будущее: правка `_dsn_endpoint`, интерполирующая сырой DSN в текст
    ошибки, провалит тест — иначе секрет попал бы в fail-fast вывод старта.
    Цепочка `from exc` здесь непроверяема: pydantic снимает cause/context
    (`__cause__`/`__context__` = None) при обёртке ValueError в ValidationError.
    """
    _set_required(
        clean_env,
        AGENT_TRACE_DSN="postgresql://agent_trace:TOPSECRET@127.0.0.1:notaport/agent",
    )
    with pytest.raises(ValidationError) as exc:
        load_settings()
    rendered = str(exc.value) + repr(exc.value) + "".join(traceback.format_exception(exc.value))
    assert "TOPSECRET" not in rendered


def test_optional_dsn_channels_may_be_empty(clean_env):
    """analytics/auth_owner/registry_writer опциональны: пусто ⇒ канал не собран."""
    _set_required(clean_env, AGENT_ANALYTICS_DSN="", AUTH_OWNER_DSN="", REGISTRY_WRITER_DSN="")
    settings = load_settings()
    assert settings.agent_analytics_dsn.get_secret_value() == ""
    assert settings.auth_owner_dsn.get_secret_value() == ""
    assert settings.registry_writer_dsn.get_secret_value() == ""


def test_registry_writer_dsn_is_control_channel(clean_env):
    """S84/R3: канал владельца реестра — control plane; учётка своя, не общая.

    Канал нужен одной операторской команде активации; пусто — не ошибка сборки
    runtime (fail-fast только в composition активатора).
    """
    _set_required(
        clean_env,
        REGISTRY_WRITER_DSN="postgresql://registry_writer:registry_writer@127.0.0.1:5432/agent",
    )
    assert load_settings().registry_writer_dsn.get_secret_value().startswith("postgresql://")
    # data plane в single — тот же endpoint, но роль канала чужая → отказ
    _set_required(
        clean_env,
        REGISTRY_WRITER_DSN="postgresql://agent_planner:agent_planner@127.0.0.1:5432/agent",
    )
    with pytest.raises(ValidationError, match="учётная запись 'agent_planner'"):
        load_settings()
    # control-канал на data-endpoint в single — расхождение control-группы
    _set_required(
        clean_env,
        REGISTRY_WRITER_DSN="postgresql://registry_writer:registry_writer@127.0.0.1:5433/agent",
    )
    with pytest.raises(ValidationError, match="control-каналы"):
        load_settings()


def test_non_positive_timeout_rejected(clean_env):
    _set_required(clean_env, LLM_REQUEST_TIMEOUT_S="0")
    with pytest.raises(ValidationError):
        load_settings()


def test_base_url_must_be_http(clean_env):
    _set_required(clean_env, LLM_BASE_URL="routerai.ru/api/v1")
    with pytest.raises(ValidationError):
        load_settings()


def test_base_url_empty_falls_back_to_local_lm_studio(clean_env):
    # D-020: пустой LLM_BASE_URL → локальный OpenAI-совместимый шлюз LM Studio
    _set_required(clean_env, LLM_BASE_URL="")
    assert load_settings().llm_base_url == LOCAL_LLM_BASE_URL


def test_base_url_missing_falls_back_to_local_lm_studio(clean_env):
    for key, value in REQUIRED_ENV.items():
        if key != "LLM_BASE_URL":
            clean_env.setenv(key, value)
    assert load_settings().llm_base_url == LOCAL_LLM_BASE_URL


def test_base_url_trailing_slash_stripped(clean_env):
    _set_required(clean_env, LLM_BASE_URL="https://routerai.ru/api/v1/")
    assert load_settings().llm_base_url == "https://routerai.ru/api/v1"


def test_embedding_base_url_empty_falls_back_to_local(clean_env):
    # D-025: пустой EMBEDDING_BASE_URL → локальный LM Studio (bge-m3, S06)
    _set_required(clean_env, EMBEDDING_BASE_URL="")
    assert load_settings().embedding_base_url == LOCAL_LLM_BASE_URL


def test_embedding_base_url_trailing_slash_stripped(clean_env):
    _set_required(clean_env, EMBEDDING_BASE_URL="https://routerai.ru/api/v1/")
    assert load_settings().embedding_base_url == "https://routerai.ru/api/v1"


def test_embedding_base_url_must_be_http(clean_env):
    _set_required(clean_env, EMBEDDING_BASE_URL="routerai.ru/api/v1")
    with pytest.raises(ValidationError):
        load_settings()


def test_embedding_base_url_without_host_rejected(clean_env):
    _set_required(clean_env, EMBEDDING_BASE_URL="https:///api/v1")
    with pytest.raises(ValidationError):
        load_settings()


def test_non_ascii_api_key_rejected(clean_env):
    # Заголовок Authorization — ASCII: кириллический плейсхолдер должен падать
    # на старте, а не UnicodeEncodeError'ом при сборке HTTP-запроса (smoke D-020)
    _set_required(clean_env, LLM_API_KEY="ЗАПОЛНИТЬ")
    with pytest.raises(ValidationError):
        load_settings()


def test_empty_api_key_rejected(clean_env):
    _set_required(clean_env, LLM_API_KEY="")
    with pytest.raises(ValidationError):
        load_settings()


def test_whitespace_only_api_key_rejected(clean_env):
    _set_required(clean_env, LLM_API_KEY="   ")
    with pytest.raises(ValidationError):
        load_settings()


def test_control_char_api_key_rejected(clean_env):
    # Управляющие байты в заголовке Authorization недопустимы — fail-fast на старте
    _set_required(clean_env, LLM_API_KEY="sk\x01bad")
    with pytest.raises(ValidationError):
        load_settings()


def test_api_key_never_leaks_into_validation_error(clean_env):
    # hide_input_in_errors: текст ValidationError не печатает сырой ключ (REVIEW-GATE D-020)
    _set_required(clean_env, LLM_API_KEY="НЕСЕКРЕТНЫЙ-КЛЮЧ-12345")
    with pytest.raises(ValidationError) as exc:
        load_settings()
    assert "НЕСЕКРЕТНЫЙ-КЛЮЧ-12345" not in str(exc.value)


def test_whitespace_only_base_url_falls_back_to_local(clean_env):
    _set_required(clean_env, LLM_BASE_URL="   ")
    assert load_settings().llm_base_url == LOCAL_LLM_BASE_URL


def test_timeout_override_applies(clean_env):
    _set_required(clean_env, LLM_REQUEST_TIMEOUT_S="30")
    assert load_settings().llm_request_timeout_s == 30.0


def test_explicit_kwargs_win_over_env(clean_env):
    _set_required(clean_env, MODEL_MID="mid-from-env")
    overrides = {k.lower(): v for k, v in REQUIRED_ENV.items()} | {"model_mid": "mid-explicit"}
    settings = Settings(_env_file=None, **overrides)
    assert settings.model_mid == "mid-explicit"


def test_reasoning_effort_normalized_and_allowed() -> None:
    # Re-review S25 I2: нормализация strip().lower() — «none » из .env не даёт
    # HTTP 400 на каждом вызове; канонический набор SDK пропускается
    settings = Settings(**REQUIRED_ENV, _env_file=None, llm_reasoning_effort=" none ")
    assert settings.llm_reasoning_effort == "none"
    settings = Settings(**REQUIRED_ENV, _env_file=None, llm_reasoning_effort="HIGH")
    assert settings.llm_reasoning_effort == "high"
    settings = Settings(**REQUIRED_ENV, _env_file=None, llm_reasoning_effort="  ")
    assert settings.llm_reasoning_effort == ""  # пусто — параметр не отправляется


def test_reasoning_effort_typo_fails_fast() -> None:
    # Опечатка падает на загрузке Settings, а не на первом запросе шлюза
    # (HTTP 400 не ретраится — деградация с невнятной причиной)
    with pytest.raises(ValidationError, match="канонического набора"):
        Settings(**REQUIRED_ENV, _env_file=None, llm_reasoning_effort="non")


def test_reasoning_effort_env_binding() -> None:
    env = {**REQUIRED_ENV, "LLM_REASONING_EFFORT": "low"}
    settings = Settings(_env_file=None, **env)
    assert settings.llm_reasoning_effort == "low"


def test_fsm_caps_defaults_are_canon() -> None:
    # Глобальные капы FSM-прогона (S04, state-agent v1.5): ≤ 8 вызовов / ≤ 90 s;
    # recursion_limit — запас над худшими ретраями (обоснование — settings.py)
    settings = Settings(**REQUIRED_ENV, _env_file=None)
    assert settings.fsm_max_llm_calls == 8
    assert settings.fsm_deadline_s == 90.0
    assert settings.fsm_recursion_limit == 50


def test_fsm_caps_reject_nonpositive() -> None:
    # Капы — предохранители: ноль/отрицательное сделали бы гвард неработающим
    with pytest.raises(ValidationError):
        Settings(**REQUIRED_ENV, _env_file=None, fsm_max_llm_calls=0)
    with pytest.raises(ValidationError):
        Settings(**REQUIRED_ENV, _env_file=None, fsm_deadline_s=-1)
    with pytest.raises(ValidationError):
        Settings(**REQUIRED_ENV, _env_file=None, fsm_recursion_limit=0)


def test_clarify_session_ttl_default_is_canon() -> None:
    # S08/feat-008: TTL сессии interrupt в Valkey — канон 10 мин (S00 стык 1);
    # инъекция короткого значения — integration-тесты (Ловушка 5 S08)
    settings = Settings(**REQUIRED_ENV, _env_file=None)
    assert settings.clarify_session_ttl_s == 600
    with pytest.raises(ValidationError):
        Settings(**REQUIRED_ENV, _env_file=None, clarify_session_ttl_s=0)


def test_world_schema_defaults_public() -> None:
    # S70/0.1: дефолт — контракт мира агента (domain.sql_validation.PUBLIC_SCHEMA)
    settings = Settings(**REQUIRED_ENV, _env_file=None)
    assert settings.world_schema == "public"


def test_world_schema_normalized_lower() -> None:
    # Сравнение валидатора и SQL-идентификаторов — без регистра (sqlglot lower)
    settings = Settings(**REQUIRED_ENV, _env_file=None, world_schema=" Analytics ")
    assert settings.world_schema == "analytics"


def test_empty_world_schema_rejected() -> None:
    # Пустое имя — опечатка конфигурации, а не «схема по умолчанию»
    with pytest.raises(ValidationError):
        Settings(**REQUIRED_ENV, _env_file=None, world_schema="   ")
