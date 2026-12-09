"""Единственная точка чтения окружения (S00 правила 4/6; AGENTS.md Architecture Boundaries).

Всё из `.env.example`, кроме compose-обвязки (POSTGRES_DB/POSTGRES_USER/POSTGRES_PASSWORD —
читает docker-compose, Python их не использует). Секреты — SecretStr без дефолтов в коде
(fail-fast на старте, S00 правило 4); опциональные с дефолтом — только не-секретные
операционные параметры (базовый URL шлюза — локальный LM Studio при пустом, D-020;
таймаут шлюза, путь трейса).

Бизнес-код читает env только через Settings: `os.environ`/`os.getenv` вне этого модуля
запрещены (S00 «Запрещено», самопроверка grep).
"""

from pathlib import Path
from typing import Literal
from urllib.parse import urlsplit

from pydantic import (
    Field,
    SecretStr,
    ValidationError,
    ValidationInfo,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict

# Дефолт пустого LLM_BASE_URL (решение владельца D-020): локальный OpenAI-совместимый
# шлюз LM Studio. Путь — именно /v1 (OpenAI-совместимый API); /api/v1 у LM Studio —
# собственный REST, на нём chat/completions отвечает 404 (проверено живым вызовом
# 2026-11-18). Хост — 127.0.0.1, НЕ localhost: тот же Windows-овощ, что в DSN-правиле
# S02 — IPv6 ::1 резолвится первым и молча дропается (+60s на коннект).
LOCAL_LLM_BASE_URL = "http://127.0.0.1:1234/v1"

# Верхний предел bound'а пробы capability-check = канон SQL-канала
# (`application.ports.sql_executor.STATEMENT_TIMEOUT_S`, 30 s): проба не может
# ждать дольше обычного statement. Копия, а не импорт — config не зависит от
# application (границы слоёв S30); равенство пинит unit-тест BL-097(3).
CAPABILITY_TIMEOUT_MAX_S = 30

# libpq-порт по умолчанию: DSN без явного порта — тот же инстанс, что с 5432.
# Ключ endpoint в валидаторе топологии (BL-067 1.1; ADR-013 §4a.1).
DEFAULT_POSTGRES_PORT = 5432

# Каналы карты DSN (ADR-013 §4; security §2.2). Control plane — сервисный
# владелец, права/каталог, трейс, аналитика отчёта и auth; data plane —
# единственный канал исполнения пользовательского SQL (`agent_ro`).
CONTROL_DSN_FIELDS = (
    "postgres_dsn",
    "agent_planner_dsn",
    "agent_trace_dsn",
    "agent_analytics_dsn",
    "auth_owner_dsn",
    # S84/BL-067 3.2 (ADR-013 §4a.10, R3): канал владельца реестра рёбер —
    # только операторская команда активации; в control plane, не в runtime.
    "registry_writer_dsn",
)
DATA_DSN_FIELD = "agent_ro_dsn"
# CI-пробы активации рёбер (S83/BL-067 3.1; ADR-013 §4a.9, R3): отдельная
# read-only роль agent_ci_probe того же data plane. Опциональный канал: пусто ⇒
# гейт не собирается (CLI отказывает), остальной контур работает на старом .env.
# Плоскость канала сверяется с исполнителем в composition/edge_ci при сборке гейта.
PROBE_DSN_FIELD = "agent_ci_dsn"
DATA_PLANE_DSN_FIELDS = (DATA_DSN_FIELD, PROBE_DSN_FIELD)
# Пустой обязательный DSN — отказ старта (не дефолт с секретом, S00 правило 4).
REQUIRED_DSN_FIELDS = frozenset(
    {"postgres_dsn", "agent_ro_dsn", "agent_planner_dsn", "agent_trace_dsn"}
)


def _dsn_endpoint(raw: str, field_name: str) -> tuple[tuple[str, int, str], str]:
    """``(host, port, db)`` и учётка DSN для проверки топологии (только чтение URL).

    DSN не конструируется и не нормализуется (ADR-013 §4a.1: различия топологий —
    исключительно карта DSN). Порт входит в ключ: split-стенд делит тот же host,
    различаясь портом (5433). ``ValueError`` от ``urlsplit``/``.port``
    перевыбрасывается без текста stdlib — при неэкранированном ``#``/``@`` в
    пароле он содержит фрагмент секрета (canon-check S72 R2).
    """
    try:
        parts = urlsplit(raw)
        hostname = parts.hostname
        port = parts.port or DEFAULT_POSTGRES_PORT
        user = parts.username
    except ValueError:
        raise ValueError(
            f"{field_name}: DSN не разобран как URL (проверьте percent-encoding пароля)"
        ) from None
    database = parts.path.lstrip("/")
    if not hostname:
        raise ValueError(f"{field_name}: DSN без host")
    if not user:
        raise ValueError(f"{field_name}: DSN без учётной записи канала")
    if not database:
        raise ValueError(f"{field_name}: DSN без имени БД")
    return (hostname.lower(), port, database), user


def _parse_secret_pairs(raw: SecretStr, env_name: str) -> dict[str, str]:
    """``"ключ:значение,…"`` → dict; мусор и дубликаты — ValueError (fail-fast).

    Общий парсер dev-токенов и демо-паролей auth: опечатка в конфигурации
    аутентификации не должна молча превращаться в fail-closed-отказ в рантайме.
    """
    pairs: dict[str, str] = {}
    value = raw.get_secret_value().strip()
    if not value:
        return {}
    for entry in value.split(","):
        key, sep, secret = entry.strip().partition(":")
        if not sep or not key or not secret:
            raise ValueError(f"{env_name}: ожидается 'ключ:значение' — обе части непусты")
        if key in pairs:
            raise ValueError(f"{env_name}: дубликат ключа '{key}'")
        pairs[key] = secret
    return pairs


class Settings(BaseSettings):
    """Все параметры приложения; валидация обязательных — при первом создании.

    DSN-строки — SecretStr: внутри пароль, repr/redaction не должен его утечь
    (ревью S03 Important-3). Значение — через `.get_secret_value()`.
    hide_input_in_errors: ValidationError не печатает сырое значение поля —
    иначе fail-fast на кривом ключе напечатал бы сам секрет (REVIEW-GATE D-020).
    """

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
        hide_input_in_errors=True,  # секрет не попадает в текст ValidationError
    )

    # --- LLM-шлюз (OpenAI-совместимый: облако routerai.ru или локальный LM Studio) ---
    # Пусто или не задано → локальный LM Studio (D-020): dev-контур без облака.
    llm_base_url: str = ""
    llm_api_key: SecretStr  # LM Studio ключ не проверяет — любой непустой ASCII-плейсхолдер
    # Правило 9 (S00): потенциально зависающий LLM-вызов — только с таймаутом.
    # Таймаут — отказ узла, НЕ сбой breaker (ARCH-GATE S03 W2, ADR-007 §4.3).
    llm_request_timeout_s: float = Field(default=15.0, gt=0)
    # Гашение reasoning-канала шлюза (S25/feat-020, layer-3): qwen3.8-9b (D-020)
    # с тула́ми нередко не закрывает think-блок — весь ответ уходит в
    # reasoning_content и стримится ОДНИМ фолбэк-чанком (D-021/W4 S19), что
    # убивает потоковый вывод ДЗ-03. Значение из словаря reasoning_effort шлюза
    # ("none"/"low"/"medium"/"high" — LM Studio принимает "none"); пусто — не
    # отправлять вовсе (облачные шлюзы, где параметр нестандартный)
    llm_reasoning_effort: str = ""

    @field_validator("llm_base_url", "embedding_base_url")
    @classmethod
    def _base_url_default_or_http(cls, value: str, info: ValidationInfo) -> str:
        # Один паттерн для обоих OpenAI-совместимых шлюзов (D-020/D-025): пусто →
        # локальный LM Studio; эмбеддер ходит в тот же endpoint по умолчанию.
        url = value.strip()
        if not url:
            return LOCAL_LLM_BASE_URL
        if not url.lower().startswith(("http://", "https://")):
            raise ValueError(
                f"{info.field_name} должен начинаться с http:// или https:// "
                "(или быть пустым — тогда используется локальный LM Studio)"
            )
        url = url.rstrip("/")  # хвостовой «/» дал бы «//chat/completions» у SDK
        if not urlsplit(url).netloc:
            raise ValueError(
                f"{info.field_name} без хоста: {url!r} (пример: https://routerai.ru/api/v1)"
            )
        return url

    @field_validator("llm_api_key")
    @classmethod
    def _api_key_is_header_safe(cls, value: SecretStr) -> SecretStr:
        # Заголовок Authorization кодируется ASCII: кириллица падала не на старте,
        # а UnicodeEncodeError'ом при сборке HTTP-запроса (живой smoke D-020).
        raw = value.get_secret_value().strip()
        if not raw:
            raise ValueError(
                "llm_api_key не должен быть пустым "
                "(LM Studio ключ не проверяет — годится любой непустой ASCII-плейсхолдер)"
            )
        try:
            raw.encode("ascii")
        except UnicodeEncodeError:
            raise ValueError(
                "llm_api_key должен быть ASCII-строкой: кириллица в ключе ломает "
                "заголовок Authorization (для локального LM Studio — плейсхолдер, "
                "например sk-local)"
            ) from None
        if any(ord(ch) < 32 or ord(ch) == 127 for ch in raw):
            raise ValueError(
                "llm_api_key содержит управляющие символы — не годится для заголовка Authorization"
            )
        return SecretStr(raw)

    @field_validator("world_schema")
    @classmethod
    def _world_schema_normalized(cls, value: str) -> str:
        # SQL-идентификатор сравнивается без регистра (sqlglot приводит имена к lower);
        # пустое значение — опечатка конфигурации, а не «схема по умолчанию».
        normalized = value.strip().lower()
        if not normalized:
            raise ValueError("world_schema не должен быть пустым")
        return normalized

    @field_validator("llm_reasoning_effort")
    @classmethod
    def _reasoning_effort_canonical(cls, value: str) -> str:
        # Fail-fast, как соседние валидаторы: опечатка/хвостовой пробел в .env
        # иначе дали бы HTTP 400 на КАЖДОМ вызове (400 не ретраится) — деградацию
        # с невнятной причиной (ревью S25 re-review I2). Allowlist — канонический
        # набор SDK ReasoningEffort; LM Studio дополнительно знает "on"/"off",
        # их "off" соответствует "none" (ревью владельцем настройки шлюза)
        normalized = value.strip().lower()
        if not normalized:
            return ""  # пусто — параметр не отправляется (дефолт)
        allowed = {"none", "minimal", "low", "medium", "high", "xhigh"}
        if normalized not in allowed:
            raise ValueError(
                f"llm_reasoning_effort={value!r} вне канонического набора {sorted(allowed)} "
                "(или пусто — параметр не отправляется)"
            )
        return normalized

    # --- Роли моделей (ADR-007 §4): имя модели — только из Settings, не хардкод ---
    model_cheap: str
    model_mid: str
    model_strong: str

    # --- Бюджет (ADR-007 §4.3): жёсткий кап на один запрос пользователя, ₽ ---
    budget_per_request_rub: float = Field(gt=0)

    # --- Глобальные капы FSM-прогона (S04/feat-004; state-agent v1.5, hw-01 §6) ---
    # Все три капы задаёт код, модель их не переопределяет (ADR-002 §4).
    # ≤ 8 LLM-вызовов на прогон: каждый ретрай генерации = 1 вызов (политика M1,
    # D-016 — до 3 попыток на узел) + содержательные узлы (clarify/plan_joins/
    # generate/diagnose/interpret); 8 — канонная верхняя граница нормального
    # прогона, теснее recursion_limit и срабатывает раньше по построению.
    fsm_max_llm_calls: int = Field(default=8, gt=0)
    # Дедлайн прогона 90 s (hw-01 §6): общий дедлайн «вопрос → ответ» (внутри —
    # 30 s на SQL-канал и таймаут шлюза из Settings.llm_request_timeout_s);
    # проверяет гвард на рёбрах перед узлами с LLM (routing.llm_guard)
    fsm_deadline_s: float = Field(default=90.0, gt=0)
    # recursion_limit LangGraph — второй уровень предохранителей (ADR-002 §4):
    # страховка от комбинаций ветвлений, которые наузловые лимиты не покрывают.
    # Почему 50: happy path ≈ 12 супер-шагов (11 узлов + терминал); топологический
    # худший случай с циклом перепланирования (S34: plan→skeleton→generate→validate
    # →check_cost→execute→diagnose ×3 план-визита + гейты) ≈ 63 — ВЫШЕ лимита, и
    # 50 сознательно не поднимается: реальный (более тесный) предел —
    # fsm_max_llm_calls = 8, каждый содержательный ретрай платит вызовом
    # (plan_joins ≥ 1/визит + generate ≥ 1; semantics-разбор diagnose — код,
    # 0 вызовов) → кап обрезает прогон в районе ~32 супер-шагов, до recursion
    # не доходя. 50 — страховка от сломанных счётчиков fuse; границу пинит тест
    # (test_graph.py: цикл перепланирования завершается fuse/капом, не рекурсией).
    fsm_recursion_limit: int = Field(default=50, gt=0)

    # --- Сессия уточнения (S08/feat-008; S00 стык 1, ruling R2 ARCH-GATE) ---
    # TTL сессии interrupt/resume в Valkey (чекпоинты clarify-прогона). Канон —
    # 10 мин: брошенная сессия исчезает сама, ответ после истечения — валидный
    # clarification-исход (ruling R3), не исключение. Инъекция короткого
    # значения — integration-тесты (Ловушка 5 S08: не спать 10 минут).
    clarify_session_ttl_s: int = Field(default=600, gt=0)

    # --- HTTP-вход agent-api (S50/feat-027, ADR-012) ---
    # Bind 127.0.0.1, НЕ localhost: Windows-IPv6-ловушка (как DSN-правило S02) —
    # наружу сервис не публикуется, перед ним Envoy (S54).
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, gt=0, lt=65536)
    # Heartbeat SSE-комментарий (`: keep-alive`) в секундах: длинный прогон
    # (до fsm_deadline_s = 90) не должен рваться idle-таймаутом прокси. 15 s —
    # заметно чаще типового 60-секундного idle, но не создаёт лишний трафик.
    api_sse_heartbeat_s: float = Field(default=15.0, gt=0)
    # Retry-After при занятом слоте прогона (один прогон на процесс, ADR-012 R2):
    # 5 s — прогон обычно короче десятков секунд; клиенту есть что подождать.
    api_run_retry_after_s: int = Field(default=5, gt=0)

    # --- HTTP-вход frontend (S52/feat-029; BL-047 этап 2, ADR-012 v1.2) ---
    # Отдельный процесс страниц (FastAPI + NiceGUI), один worker: страницы и
    # серверные сессии живут в памяти процесса — несколько воркеров сломали бы
    # WebSocket-сессии NiceGUI (canon-check S52 R5). Наружу не публикуется.
    frontend_host: str = "127.0.0.1"
    frontend_port: int = Field(default=8080, gt=0, lt=65536)
    # Режим входа (R3): dev — выбор dev-пользователя из AGENT_DEV_TOKENS
    # (токен только на сервере); auth — cookie `auth_token` пасс-тру (сервис auth,
    # S53; в S52 — заглушка-отказ, НЕ откат в dev).
    frontend_login_mode: Literal["dev", "auth"] = "dev"
    # TTL серверной сессии страницы: 8 часов — рабочая смена; просрочка — повторный
    # вход. Cookie — непрозрачный id (не токен), живёт на сервере (R3).
    frontend_session_ttl_s: int = Field(default=8 * 3600, gt=0)
    # Secure-флаг cookie серверной сессии. Локальный контур (compose/gateway)
    # ходит по http к Envoy, поэтому по умолчанию False — как auth_cookie_secure;
    # за TLS-дверью выставить true. Настройки отображения (S58) живут в этой
    # сессии, и без cookie в auth-режиме они не пережили бы перезагрузку.
    frontend_cookie_secure: bool = False

    # --- Сервис auth (S53/feat-030; BL-047 этап 3, ADR-005) ---
    # Bind 127.0.0.1: наружу — только Envoy (S54), как у agent-api/frontend.
    auth_host: str = "127.0.0.1"
    auth_port: int = Field(default=8001, gt=0, lt=65536)
    # Bind не-loopback допустим только явным флагом (S54, R1a): это compose-профиль
    # gateway — сервис слушает 0.0.0.0 ВНУТРИ internal-сети, порт наружу не
    # опубликован, ingress — только Envoy. На хосте с true сервис был бы доступен
    # из LAN: настройку включать только для контейнеров (fail-closed по умолчанию).
    service_bind_private_net: bool = False
    # Режим проверки токена агентом: dev — AGENT_DEV_TOKENS (CLI/ДЗ), jwt —
    # подпись публичным ключом сервиса auth (production-контур, BL-047).
    auth_provider: Literal["dev", "jwt"] = "dev"
    # JWT: алгоритм фиксирован конфигом и НЕ берётся из токена (BL-047 п.4;
    # RS256 — асимметричная подпись: токены выпускает только auth).
    auth_jwt_algorithm: Literal["RS256"] = "RS256"
    # Пути ключей задаются явно (.env): пусто — jwt-контур не стартует
    # (fail-fast, без автогенерации и дефолтных путей к секретам — R5 S53).
    auth_jwt_private_key_path: Path | None = None
    auth_jwt_public_key_path: Path | None = None
    # kid — идентификатор ключа в JWKS: потребители выбирают ключ по нему
    # (ротации в v1 нет — один ключ).
    auth_jwt_kid: str = "auth-1"
    # iss/aud — обязательные claims (BL-047 п.4: проверяются оба).
    auth_jwt_issuer: str = "text-to-sql-auth"
    auth_jwt_audience: str = "agent-api"
    # Срок жизни токена: 8 ч — рабочая смена; refresh-токенов в v1 нет
    # (BL-047 п.6: отзыв — снятием роли в таблицах прав, со следующего запроса).
    auth_token_ttl_s: int = Field(default=8 * 3600, gt=0)
    # Cookie токена: HttpOnly + SameSite=Lax; Secure включается за TLS (Envoy):
    # на локальном http браузер Secure-cookie не отправит (ловушка 5 плана S53).
    auth_cookie_name: str = "auth_token"
    auth_cookie_secure: bool = False
    # Лимит попыток входа (security §3, BL-047 п.3): два независимых бакета —
    # по адресу (отсекает перебор по многим именам) и по логину (точечно).
    # 20/мин и 5/мин — порядок величины RATE_LIMIT_USER=10 у /ask (решение S53 R4).
    auth_login_rate_per_min_ip: int = Field(default=20, gt=0)
    auth_login_rate_per_min_login: int = Field(default=5, gt=0)
    # Демо-пароли "user_id:password,..." для идемпотентного сида при старте auth
    # (в git не попадают; пусто — сидов нет; существующий хэш не перезаписывается).
    auth_demo_users: SecretStr = SecretStr("")
    # Пароль роли auth_owner (создаёт миграция 0014). Пусто — auth не стартует
    # (fail-fast в AuthRuntime.build; SecretStr без дефолта-секрета — S00 правило 4).
    auth_owner_password: SecretStr = SecretStr("")

    # --- Guardrails времени выполнения (S51/feat-028; security §3) ---
    # I1: максимум символов вопроса — кодовых точек, не байтов (кириллица —
    # 2 байта/символ). 8000 — канон security §3; считается по тексту ПОСЛЕ
    # санитайзера (I2), чтобы zero-width не съедали бюджет легитимной фразы.
    guard_max_input_chars: int = Field(default=8000, gt=0)
    # Rate limit per user (security §3: `RATE_LIMIT_USER`, «напр. 10 запросов/мин»):
    # одна ручка — и восполнение (1 токен в 60/лимит секунд), и ёмкость бакета
    # (burst = минутный лимит). В памяти процесса: одна реплика = один бакет
    # (граница этапа ADR-012; общее хранилище — вне v1).
    rate_limit_user: int = Field(default=10, gt=0)

    # --- Цены ролей (₽/1М токенов, вход/выход; model-card; дрейф цен — R-C1) ---
    model_cheap_price_in: float = Field(ge=0)
    model_cheap_price_out: float = Field(ge=0)
    model_mid_price_in: float = Field(ge=0)
    model_mid_price_out: float = Field(ge=0)
    model_strong_price_in: float = Field(ge=0)
    model_strong_price_out: float = Field(ge=0)

    # --- Эмбеддер (model-card; реализация — S06) ---
    # Endpoint эмбеддера — по паттерну D-020/D-025: пусто → локальный LM Studio
    # (bge-m3); авторизация — общий LLM_API_KEY, отдельный секрет не вводится.
    embedding_base_url: str = ""
    embedding_model: str

    # --- Схема мира агента (BL-067 волна 0, п. 0.1; ADR-005 §4) ---
    # Единственный источник имени схемы: домен env не читает — валидатор и адаптеры
    # получают значение аргументом через composition. Дефолт `public` — контракт мира
    # агента (domain.sql_validation.PUBLIC_SCHEMA). Непубличное значение до волны,
    # которая квалифицирует исполнителя (search_path/квалификация таблиц), отвергается
    # сборкой composition (canon-check S70: иначе валидация проверит X.t, а исполнится
    # public.t — расхождение мира прав и мира исполнения).
    world_schema: str = "public"

    # --- PostgreSQL: карта DSN (BL-067 1.1; ADR-013 §4/§4a; security §2.2) ---
    # Каждый канал — явный DSN (`SecretStr`: внутри пароль), без сборки из другого
    # DSN и подстановки логина/пароля. После split `agent_ro` указывает на
    # business-PG, control-каналы — на control-PG; кодовые пути общие (§4a.1).
    postgres_dsn: SecretStr
    agent_ro_dsn: SecretStr
    # CI-пробы активации рёбер (S83, R3): роль agent_ci_probe того же data plane —
    # пробы читают данные вне пользовательского запроса, подмена scope agent_ro
    # недопустима. Пусто ⇒ CLI гейта отказывает до соединений (опционально до S84).
    agent_ci_dsn: SecretStr = SecretStr("")
    agent_planner_dsn: SecretStr
    agent_trace_dsn: SecretStr
    # Пусто ⇒ аналитический канал отчёта eval не собран (S55: eval-раннер требует
    # читателя явно; остальной контур работает).
    agent_analytics_dsn: SecretStr = SecretStr("")
    # Реальная точка подключения сервиса auth (S53); пусто ⇒ auth не стартует
    # (fail-fast в composition/auth_runtime — проверка по DSN).
    auth_owner_dsn: SecretStr = SecretStr("")
    # Канал владельца реестра рёбер (S84/BL-067 3.2; ADR-013 §4a.10, R3): только
    # операторская команда активации `make activate-edge` — в runtime агента и
    # контейнеры не передаётся (контейнерного DSN нет). Пусто ⇒ команда активации
    # отказывает до соединения (fail-fast в composition), остальной контур живёт.
    # Плоскость — control: endpoint и уникальность учётки проверяет общий валидатор.
    registry_writer_dsn: SecretStr = SecretStr("")
    # Cutover S86 (D-054, ADR-013 §4a.12): дефолт — split (control-PG + business-PG),
    # различия только в карте DSN. single (co-located, обе истории на одном PG) —
    # явный профиль якорей ДЗ и однотопологического прогона (`.env.single`).
    db_topology: Literal["single", "split"] = "split"
    valkey_url: str

    # --- Capability-check источника (S76/BL-067 1.5; ADR-013 §4.4, R7) ---
    # Проба рубежа 5 на data-канале (`agent_ro`) при старте и периодически.
    # Выключение — явный opt-out для стендов без внешнего источника; в проде
    # True: иначе дрейф role-default/GRANT остаётся тихим (onboarding-kit §2).
    capability_check_enabled: bool = True
    # Период: 1800 s (30 мин) — дрейф role-default/GRANT это человеческое
    # изменение, минутная точность не нужна и даёт лишние соединения
    # planner/data; нижний предел 10 s защищает от случайного нуля и шторма
    # проб (R2 canon-check S76; решение владельца 2026-12-07).
    capability_check_interval_s: int = Field(default=1800, ge=10)
    # Предел самой пробы (statement_timeout её сессии), не канон SQL-канала:
    # 5 s < 30 s (`STATEMENT_TIMEOUT_S`) — проба дешевле запроса и не держит
    # `close()` дольше connect_timeout (R5).
    capability_check_timeout_s: float = Field(default=5.0, gt=0, le=CAPABILITY_TIMEOUT_MAX_S)

    # --- CI-гейт активации рёбер (S83/BL-067 3.1; ADR-013 §4a.9, R8/R9) ---
    # Предел строк одной таблицы в пробах: выше — cost_guard_refused (error),
    # полный скан без предела не запускается. 200 000 — демо-масштаб с запасом
    # под внешний источник. Верхняя граница 1 000 000 (S84/R4): bounded-count
    # стоит O(cap) при любом размере, но конфиг не должен превращать пробу в
    # полный скан; `reltuples` — информативная оценка, не условие запуска (W6).
    edge_ci_max_scan_rows: int = Field(default=200_000, ge=1, le=1_000_000)
    # Детерминированная выборка ключей для value-overlap (порядок ORDER BY, не
    # случайный sample): 1000 значений достаточно для «пересечение не пусто»;
    # наружу уходит только пара целых sampled/matched (PII-инвариант R9).
    edge_ci_overlap_rows: int = Field(default=1000, ge=1)
    # Предел одной пробы (SET LOCAL statement_timeout): 5 s < 30 s SQL-канала —
    # тот же довод, что у capability_check_timeout_s (R5 S76).
    edge_ci_probe_timeout_s: float = Field(default=5.0, gt=0, le=30)
    # Предел draft-рёбер на прогон без EDGE (S84/R4, cost-guard): каждое ребро —
    # ~11 проб на источнике; 50 — демо-масштаб с запасом (draft на стенде ≤ 10),
    # верх 500 — больший набор не «прогон», а миграция реестра: частями с EDGE.
    edge_ci_max_edges_per_run: int = Field(default=50, ge=1, le=500)
    # Предел open-кандидатов на прогон `--fk-candidates` (S90/R5, cost-guard):
    # кандидат — 2 пробы (overlap + join) после bounded-count, дешевле ребра;
    # 100 — демо-очередь с запасом, верх 1000 — больший набор закрывают
    # решениями владельца, а не одним прогоном (отдельный предел от рёбер:
    # перегружать `EDGE_CI_MAX_EDGES_PER_RUN` нельзя — R5 canon-check S90).
    edge_ci_max_candidates_per_run: int = Field(default=100, ge=1, le=1000)

    # --- Свежесть снимка каталога источника (S82/BL-067 2.7–2.8; ADR-013 §4a.8, R4) ---
    # Снимок старше порога — pre-flight отказ до LLM/SQL (не «продолжим на старом»,
    # ADR-013 §4.3/R5). 86400 s (24 ч) — ритм ручного ingest на демо/eval-стенде;
    # низ 600 s (10 мин) — не меньше цепочки ingest → index → smoke/eval, иначе
    # гейт ломает штатный прогон; верх 604800 s (7 сут) — большее значение равно
    # отключению гейта конфигом (R4 canon-check S82, решение владельца 2026-12-07).
    source_snapshot_max_age_s: int = Field(default=86400, ge=600, le=604800)

    # --- Neo4j (граф связей, ADR-003) ---
    neo4j_uri: str
    neo4j_user: str
    neo4j_password: SecretStr

    # --- Пароли ролей БД (создаёт миграция S02; соединения — S13/S15; FIX-007) ---
    # Приложением не читаются (с BL-067 1.1 каждый DSN — явный): нужны Alembic
    # (`os.environ` в миграциях ролей/GRANT) и compose (`x-app-env` собирает DSN).
    # Оставлены обязательными — .env.example ведёт их как единый источник ролей.
    agent_ro_password: SecretStr
    agent_planner_password: SecretStr
    agent_trace_password: SecretStr
    registry_writer_password: SecretStr
    # Аналитическая роль представлений (S49/0013, S55/0015): пароль роли читает
    # миграция как env; канал отчёта включается непустым AGENT_ANALYTICS_DSN.
    # Пусто — eval-раннер не собирает DB-канал отчёта (метрики трейса недоступны).
    agent_analytics_password: SecretStr = SecretStr("")

    # --- Dev-аутентификация (S05, ruling R4 ARCH-GATE; ADR-005:114-117) ---
    # Токены демо-пользователей "user_id:token,user_id:token" (сидированные
    # u_analyst/u_logist/u_hr — миграция 0003); секрет — в .env, не в коде.
    # SecretStr (ревью S05 Important-2): как пароли — иначе token попадает в
    # repr(Settings) мимо гварда test_secret_never_leaks_into_repr.
    # Production — JwtAuthProvider (AUTH_PROVIDER=jwt, S53) за тем же портом.
    # Пусто — DevTokenAuth отклоняет любой токен (fail-closed); CLI --fsm требует
    # --token (сырой --user verify не проходит).
    agent_dev_tokens: SecretStr = SecretStr("")

    # Токен по умолчанию для SQL-контуров CLI (S31/Task 3: identity — проверенный
    # токен для ЛЮБОГО контура, исполняющего SQL, не только --fsm). Значение —
    # одна из пар AGENT_DEV_TOKENS (секрет .env, SecretStr по той же причине);
    # CLI --token имеет приоритет, пусто → без --token отказ до LLM-вызова
    # (fail-closed). make dev берёт отсюда — быстрый старт без аргументов.
    dev_token: SecretStr = SecretStr("")

    # --- Трейс (FR-11): JSONL вне git; дефолт — канонный путь наблюдаемости ---
    trace_jsonl_path: Path = Path(".harness/traces/trace.jsonl")
    # Писатель query_trace/agent_audit (S49/feat-026): DB-канал включается по
    # умолчанию (FR-11 — строка на каждый прогон), выключается для юнит-тестов
    # без БД. Сбой записи при True — fail-open (security §2.2), не отказ прогона.
    trace_db_enabled: bool = True

    # --- Наблюдаемость live (S18/feat-018, ADR-010 §4) ---
    # OTLP/HTTP-эндпоинт спанов: для HTTP — ПОЛНЫЙ URL `/v1/traces`, не host:4318
    # (протоколоспецифично; ловушка 1 S18). Jaeger all-in-one принимает 4318.
    otel_traces_endpoint: str = "http://127.0.0.1:4318/v1/traces"
    # Экспорт включён по умолчанию (канон §2.3: live-контур); выключается для
    # стендов без плоскости телеметрии — fail-open иначе пишет ошибки экспорта.
    otel_enabled: bool = True
    # Формат логов (R3 ARCH-GATE S18): `auto` → json у agent-api, console у CLI
    # (резолвит composition; CLI-контур уже рендерит этапы в stderr, D-022).
    log_format: Literal["console", "json", "auto"] = "auto"
    # URL'ы плоскости наблюдаемости локального стенда (127.0.0.1): адресация
    # оператора и интеграционных тестов; сервисы публикуют только loopback.
    # Дашборд Grafana адресует datasource внутренними именами compose.
    jaeger_url: str = "http://127.0.0.1:16686"
    prometheus_url: str = "http://127.0.0.1:9090"
    grafana_url: str = "http://127.0.0.1:3000"
    # Пароль администратора Grafana (R4: `.env`, анонимный доступ выключен);
    # нужен интеграционному тесту datasource-health. Пусто — тест берёт
    # документированный локальный fallback compose.
    grafana_admin_password: SecretStr = SecretStr("")

    @model_validator(mode="after")
    def _dsn_map_is_consistent(self) -> "Settings":
        """Карта DSN согласована с топологией (BL-067 1.1; ADR-013 §4a.1).

        ``single``: все непустые каналы — один endpoint ``(host, port, db)``;
        ``split``: control-группа равна между собой, ``agent_ro`` — на отдельном
        data plane (R9: один инстанс, роли различаются DSN; канал каталога удалён
        S81/R3 — интроспекция под ролью исполнителя). Опциональный
        ``agent_ci_dsn`` (S83) разбирается и участвует в проверке уникальности
        учёток; плоскость канала проб сверяет composition/edge_ci при сборке
        гейта — он нужен одному потребителю и не должен ломать герметичные тесты.
        Учётные записи непустых каналов попарно различны в рамках endpoint'а:
        одно имя роли на двух инстансах (planner control/business) легально —
        иначе канал прав или трейса тихо получил бы чужие привилегии (S72 R2).
        """
        endpoints: dict[str, tuple[str, int, str]] = {}
        accounts: dict[str, str] = {}
        for name in (*CONTROL_DSN_FIELDS, *DATA_PLANE_DSN_FIELDS):
            raw = getattr(self, name).get_secret_value().strip()
            if not raw:
                if name in REQUIRED_DSN_FIELDS:
                    raise ValueError(f"{name}: обязательный DSN не задан")
                continue
            endpoints[name], accounts[name] = _dsn_endpoint(raw, name)

        control_names = [name for name in CONTROL_DSN_FIELDS if name in endpoints]
        control_endpoint = endpoints[control_names[0]]
        for name in control_names[1:]:
            if endpoints[name] != control_endpoint:
                raise ValueError(
                    f"карта DSN: control-каналы {control_names[0]} и {name} "
                    "указывают на разные endpoint'ы (host, port, db) — "
                    "control plane должен быть одним инстансом (ADR-013 §4.1)"
                )
        # Плоскость определяет канал исполнителя; опциональный канал проб
        # (`agent_ci_dsn`) сверяется с ним в composition/edge_ci при сборке гейта:
        # он не нужен остальному контуру и не должен ломать герметичные Settings-тесты.
        data_endpoint = endpoints[DATA_DSN_FIELD]
        data_label = DATA_DSN_FIELD
        if self.db_topology == "single":
            if data_endpoint != control_endpoint:
                raise ValueError(
                    f"DB_TOPOLOGY=single: {data_label} и control-каналы "
                    "указывают на разные endpoint'ы (host, port, db) — "
                    "для двух PG задайте DB_TOPOLOGY=split (S75)"
                )
        elif data_endpoint == control_endpoint:
            raise ValueError(
                f"DB_TOPOLOGY=split: {data_label} совпадает с control-каналами "
                "по endpoint'у (host, port, db) — data plane должен быть отдельным "
                "инстансом (ADR-013 §4a.1)"
            )

        seen: dict[tuple[tuple[str, int, str], str], str] = {}
        for name, account in accounts.items():
            key = (endpoints[name], account)
            if key in seen:
                raise ValueError(
                    f"карта DSN: учётная запись '{account}' используется каналами "
                    f"{seen[key]} и {name} на одном endpoint'е — у каждого канала своя роль"
                )
            seen[key] = name

        return self

    @property
    def dev_token_map(self) -> dict[str, str]:
        """``AGENT_DEV_TOKENS`` "user_id:token,…" → {user_id: token} (fail-fast на мусоре).

        Мусорная запись (нет ':', пустые части) и дубликат user_id — ValueError:
        конфигурация аутентификации не прощает опечаток — молча пропущенная пара
        означала бы fail-closed-отказ в рантайме там, где нужна демонстрация
        (fail-fast на старте процесса).
        """
        return _parse_secret_pairs(self.agent_dev_tokens, "AGENT_DEV_TOKENS")

    @property
    def auth_demo_map(self) -> dict[str, str]:
        """``AUTH_DEMO_USERS`` "user_id:password,…" → {user_id: password}.

        Демо-пароли локального стенда (в git не попадают): идемпотентный сид при
        старте сервиса auth; пусто — сидов нет (прод заводит пользователей вручную).
        """
        return _parse_secret_pairs(self.auth_demo_users, "AUTH_DEMO_USERS")


def load_settings() -> Settings:
    """Фабрика Settings с внятной ошибкой fail-fast на отсутствующих переменных.

    Неверные ЗНАЧЕНИЯ (не missing) отдаются как есть — ValidationError с локом поля.
    """
    try:
        return Settings()
    except ValidationError as exc:
        missing = sorted(
            {str(err["loc"][0]).upper() for err in exc.errors() if err["type"] == "missing"}
        )
        if not missing:
            raise
        raise RuntimeError(
            "Settings: отсутствуют обязательные переменные окружения: "
            + ", ".join(missing)
            + ". Скопируйте .env.example в .env и заполните значения."
        ) from exc
