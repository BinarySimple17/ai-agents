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
from urllib.parse import quote, urlsplit, urlunsplit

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

_DSN_SCHEMES = frozenset({"postgresql", "postgres"})
_DEFAULT_POSTGRES_PORT = 5432
# Loopback-алиасы одной машины (BL-100/п.2): split-валидация сравнивает endpoint'ы
# по нормализованному хосту, иначе localhost vs 127.0.0.1 выглядели бы разными
# плоскостями/каналами при одном и том же кластере. Не-loopback хосты не трогаем.
_LOOPBACK_HOST_ALIASES = frozenset({"localhost", "127.0.0.1", "::1"})
_LOOPBACK_CANONICAL_HOST = "loopback"


def _dsn_endpoint(dsn: SecretStr, field_name: str) -> tuple[str, int, str]:
    """``(host, port, db)`` из DSN для split-валидации; ошибки не раскрывают секрет.

    Сообщения содержат только имя поля: DSN несёт пароль, и текст ``ValueError``
    не должен попадать в трейс/лог с сырым значением.
    """
    raw = dsn.get_secret_value()
    try:
        parts = urlsplit(raw)
        port = parts.port
    except ValueError:
        raise ValueError(
            f"{field_name}: некорректный DSN — не удалось разобрать host/port"
        ) from None
    if parts.scheme not in _DSN_SCHEMES:
        raise ValueError(f"{field_name}: схема DSN должна быть postgresql:// или postgres://")
    host = (parts.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"{field_name}: в DSN не указан host")
    if host in _LOOPBACK_HOST_ALIASES:
        host = _LOOPBACK_CANONICAL_HOST
    database = parts.path.lstrip("/").strip()
    if not database:
        raise ValueError(f"{field_name}: в DSN не указана база данных")
    return host, port or _DEFAULT_POSTGRES_PORT, database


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

    # --- Глобальные капы FSM-прогона (S04/feat-004; state-agent v1.9, D-050) ---
    # Все три капы задаёт код, модель их не переопределяет (ADR-002 §4).
    # ≤ 10 LLM-вызовов на прогон: наблюдаемый потолок нормального ретрай-прогона =
    # clarify 1 + plan_joins 1 + generate 3 + diagnose 2 + interpret 2 = 9; запас 1 —
    # лишний визит планера или degrade. Прежние 8 верны для «одна попытка на визит» и
    # обрезали нормальные прогоны (q6: 9 вызовов при капе 8). Все пять LLM-узлов
    # с внутренними M1-циклами ограничены остатком капа (D-050/D-053) — факт ≤ кап.
    fsm_max_llm_calls: int = Field(default=10, gt=0)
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
    # fsm_max_llm_calls = 10, каждый содержательный ретрай платит вызовом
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
    # Модель задаётся EMBEDDING_MODEL: любая OpenAI-совместимая с вектором 1024
    # (размерность схемы agent_knowledge фиксирована; смена модели = переиндексация).
    embedding_base_url: str = ""
    embedding_model: str

    @field_validator("embedding_model")
    @classmethod
    def _embedding_model_non_empty(cls, value: str) -> str:
        # Пусто/пробелы в EMBEDDING_MODEL не должны доходить до шлюза как model=""
        normalized = value.strip()
        if not normalized:
            raise ValueError(
                "embedding_model не должен быть пустым — укажите EMBEDDING_MODEL в .env "
                "(модель с размерностью вектора 1024)"
            )
        return normalized

    # --- PostgreSQL: две плоскости (ADR-013 v2 — split единственная топология) ---
    # control plane: права, знания, trace/audit, auth (POSTGRES_DSN, AGENT_TRACE_DSN
    # и производные свойства agent_planner_dsn/agent_analytics_dsn/auth_owner_dsn).
    postgres_dsn: SecretStr
    agent_trace_dsn: SecretStr
    # business plane: демо-данные; владелец/миграции (BUSINESS_POSTGRES_DSN) и
    # read-only исполнитель (AGENT_RO_DSN) — на одном business-endpoint'е.
    business_postgres_dsn: SecretStr
    agent_ro_dsn: SecretStr
    valkey_url: str

    @model_validator(mode="after")
    def _validate_split_dsn_map(self) -> "Settings":
        """Fail-fast карта DSN: две плоскости на разных host:port.

        Внутри плоскости все каналы должны указывать на один endpoint (host, port, db);
        control и business должны отличаться host:port (разные БД в одном кластере —
        роли/владелец/домен сбоя общие, это де-факто single — ADR-013).
        """
        control = {
            "postgres_dsn": _dsn_endpoint(self.postgres_dsn, "postgres_dsn"),
            "agent_trace_dsn": _dsn_endpoint(self.agent_trace_dsn, "agent_trace_dsn"),
        }
        business = {
            "agent_ro_dsn": _dsn_endpoint(self.agent_ro_dsn, "agent_ro_dsn"),
            "business_postgres_dsn": _dsn_endpoint(
                self.business_postgres_dsn, "business_postgres_dsn"
            ),
        }
        if len(set(control.values())) != 1:
            raise ValueError(
                "split-карта DSN: control-каналы (postgres_dsn, agent_trace_dsn) "
                "должны указывать на один endpoint (host, port, db)"
            )
        if len(set(business.values())) != 1:
            raise ValueError(
                "split-карта DSN: business-каналы (agent_ro_dsn, business_postgres_dsn) "
                "должны указывать на один endpoint (host, port, db)"
            )
        control_netlocs = {(host, port) for host, port, _ in control.values()}
        business_netlocs = {(host, port) for host, port, _ in business.values()}
        if control_netlocs & business_netlocs:
            raise ValueError(
                "split-карта DSN: control и business должны быть на разных host:port "
                "(разные БД в одном кластере — де-факто single)"
            )
        return self

    # --- Neo4j (граф связей, ADR-003) ---
    neo4j_uri: str
    neo4j_user: str
    neo4j_password: SecretStr

    # --- Пароли ролей БД (создаёт миграция S02; соединения — S13/S15; FIX-007) ---
    agent_ro_password: SecretStr
    agent_planner_password: SecretStr
    agent_trace_password: SecretStr
    registry_writer_password: SecretStr
    # Аналитическая роль представлений (S49/0013, S55/0015): пароль уже в .env;
    # DSN собирается свойством (один источник с AGENT_ANALYTICS_PASSWORD).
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

    @property
    def agent_analytics_dsn(self) -> str:
        """DSN аналитического слоя (S55/feat-032): учётка POSTGRES_DSN →
        agent_analytics/AGENT_ANALYTICS_PASSWORD.

        Роль читает только представления `v_metrics_*`/`v_eval_runs` (миграции
        0013/0015); базовая `query_trace` ей не выдана (security §2.2). Пустой
        пароль → пустая строка (канал отчёта не собран). Возвращает str с
        паролем — не логировать/repr-ить (правило секретов модуля).
        """
        password = self.agent_analytics_password.get_secret_value().strip()
        if not password:
            return ""
        parts = urlsplit(self.postgres_dsn.get_secret_value())
        password = quote(password, safe="")
        netloc = f"agent_analytics:{password}@{parts.netloc.rpartition('@')[2]}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))

    @property
    def agent_planner_dsn(self) -> str:
        """DSN канала retrieval (ruling W1 ARCH-GATE S06): учётка POSTGRES_DSN →
        agent_planner/AGENT_PLANNER_PASSWORD.

        c4-l2 v1.8: «пул agent_planner: retrieval, настройки, EXPLAIN» — не
        сервисный DSN и не agent_ro (роль чтения прав). Пароль хранится отдельно
        (SecretStr), в DSN — только подстановка; спецсимволы URL-экранируются.
        Возвращает str с паролем внутри (DSN-строка для psycopg.connect) — не
        логировать/repr-ить: правило секретов модуля (ревью S06 Minor-8).
        """
        parts = urlsplit(self.postgres_dsn.get_secret_value())
        password = quote(self.agent_planner_password.get_secret_value(), safe="")
        netloc = f"agent_planner:{password}@{parts.netloc.rpartition('@')[2]}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))

    @property
    def auth_owner_dsn(self) -> str:
        """DSN сервиса auth: учётка POSTGRES_DSN → auth_owner/AUTH_OWNER_PASSWORD.

        Отдельная роль-владелец схемы `auth` (ADR-005: агент не прикасается к
        паролям; миграция 0014). Пароль — SecretStr, в DSN только подстановка;
        спецсимволы URL-экранируются. Возвращает str с паролем — не логировать.
        """
        parts = urlsplit(self.postgres_dsn.get_secret_value())
        password = quote(self.auth_owner_password.get_secret_value(), safe="")
        netloc = f"auth_owner:{password}@{parts.netloc.rpartition('@')[2]}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))

    @property
    def registry_writer_dsn(self) -> str:
        """DSN админ-контура: учётка POSTGRES_DSN → registry_writer/REGISTRY_WRITER_PASSWORD.

        Единая роль записи control-плоскости (ADR-015 §4 п.4): гранты расширены
        в ctrl_0003 (без новой роли admin_writer); пустой пароль — fail-fast при
        сборке админ-контура (`composition/admin_runtime.py`). Возвращает str с
        паролем — не логировать/repr-ить (правило секретов модуля).
        """
        parts = urlsplit(self.postgres_dsn.get_secret_value())
        password = quote(self.registry_writer_password.get_secret_value(), safe="")
        netloc = f"registry_writer:{password}@{parts.netloc.rpartition('@')[2]}"
        return urlunsplit((parts.scheme, netloc, parts.path, parts.query, parts.fragment))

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
