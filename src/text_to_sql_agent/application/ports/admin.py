"""Порты админ-контура (S11025, ADR-015).

`AdminDirectory` — членство в `agent_admins` (platform_admin — не бизнес-роль);
проверяется на каждый админ-запрос по verified `user_id`, fail-closed (сбой БД —
`AdminUnavailableError`, не тихий `False`).

`AdminAuditLog` — append-only журнал административных действий
(`agent_admin_audit_log`): запись `record(...)` и чтение последних записей
`list_recent(limit)` (просмотр в `/admin/audit`). Секреты, пароли/хэши и DSN в
аудит не передаются — ответственность вызывающего кода.

Ошибки стыка типизированы (прецедент `EdgeProposalError`/`VectorStoreError`):
`AdminUnavailableError` — сбой control-БД (соединение/права/запрос) с коротким
безопасным сообщением; нарушение контракта вызова — `ValueError`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Protocol, runtime_checkable

# Лимит просмотра журнала действий: 50 — рабочий экран, 200 — потолок запроса
# (защита от вытягивания всей таблицы одним GET; ADR-015 §4 п.5).
ADMIN_AUDIT_LIMIT_DEFAULT = 50
ADMIN_AUDIT_LIMIT_MAX = 200

# Валидация полей админ-контура (S11026): длины — как у входа (RFC 5321 для
# user_id/email, парольная фраза 1024); роль — имя в agent_permissions.
ADMIN_USER_ID_MAX_CHARS = 320
ADMIN_PASSWORD_MAX_CHARS = 1024
ADMIN_ROLE_MAX_CHARS = 128
# Bare-идентификатор роли (без `/`, пробелов и `:`): единый формат для
# application-валидации и адаптеров (BL-119; S11032).
ADMIN_ROLE_IDENTIFIER_RE = re.compile(r"^[A-Za-z0-9_.-]+$")
ADMIN_TABLE_NAME_MAX_CHARS = 128
ADMIN_PERMISSION_COLUMNS_MAX_CHARS = 4096

# Литералы audit/event actions админ-контура (единый источник для адаптеров и
# apps; SoT имён — observability.md v1.29).
ADMIN_ACTION_USER_ROLE_ASSIGN = "user_role.assign"
ADMIN_ACTION_USER_ROLE_UNASSIGN = "user_role.unassign"
ADMIN_ACTION_PERMISSION_UPSERT = "permission.upsert"
ADMIN_ACTION_PERMISSION_DELETE = "permission.delete"
ADMIN_OBJECT_TYPE_PERMISSION = "permission"
ADMIN_ACTION_CATALOG_UPDATE = "catalog.update"
ADMIN_ACTION_CATALOG_ADD = "catalog.add"
ADMIN_ACTION_CATALOG_DELETE = "catalog.delete"
ADMIN_ACTION_REFRESH_START = "refresh.start"
ADMIN_OBJECT_TYPE_CATALOG = "catalog"
ADMIN_OBJECT_TYPE_REFRESH_JOB = "refresh_job"

# Реестр связей (S11029, ADR-006 §4.1–4.2, ADR-015 §4 п.8): статусы жизненного
# цикла, действия аудита/события `admin.mutation` и границы полей. Семейство
# `admin.relationship.*` не вводится — только actions в `admin.mutation`.
ADMIN_RELATIONSHIP_STATUS_DRAFT = "draft"
ADMIN_RELATIONSHIP_STATUS_ACTIVE = "active"
ADMIN_RELATIONSHIP_STATUS_DEPRECATED = "deprecated"
ADMIN_RELATIONSHIP_STATUSES = frozenset(
    {
        ADMIN_RELATIONSHIP_STATUS_DRAFT,
        ADMIN_RELATIONSHIP_STATUS_ACTIVE,
        ADMIN_RELATIONSHIP_STATUS_DEPRECATED,
    }
)
ADMIN_ACTION_RELATIONSHIP_CREATE = "relationship.create"
ADMIN_ACTION_RELATIONSHIP_UPDATE = "relationship.update"
ADMIN_ACTION_RELATIONSHIP_REPLACE = "relationship.replace"
ADMIN_ACTION_RELATIONSHIP_ACTIVATE = "relationship.activate"
ADMIN_ACTION_RELATIONSHIP_DEPRECATE = "relationship.deprecate"
ADMIN_OBJECT_TYPE_RELATIONSHIP = "relationship"

# Пределы полей ребра (S11029): контракт v1 — тексты/идентификаторы ограничены,
# чтобы админ-API не раздул JSONB/UI и не сохранял невалидное ребро. 128 — длина
# идентификаторов/колонок каталога (как ADMIN_TABLE_NAME_MAX_CHARS); 1024/2048 —
# смысл/заметка; 32 — число тегов/предикатов; 4096 — размер JSONB; 1e6 — верхняя
# граница weight (защита от бессмысленных весов и NaN/Inf, OpenAPI maximum).
ADMIN_EDGE_ID_MAX_CHARS = 128
ADMIN_RELATIONSHIP_COLUMN_MAX_CHARS = 128
ADMIN_RELATIONSHIP_TEXT_MAX_CHARS = 1024
ADMIN_RELATIONSHIP_NOTE_MAX_CHARS = 2048
ADMIN_RELATIONSHIP_TAG_MAX_CHARS = 64
ADMIN_RELATIONSHIP_TAGS_MAX_COUNT = 32
ADMIN_RELATIONSHIP_KEY_COLUMNS_MAX_COUNT = 16
ADMIN_RELATIONSHIP_PREDICATES_MAX_COUNT = 32
ADMIN_RELATIONSHIP_PREDICATE_KEY_MAX_CHARS = 256
ADMIN_RELATIONSHIP_TEMPORAL_KEY_MAX_CHARS = 128
ADMIN_RELATIONSHIP_PREDICATE_VALUE_MAX_CHARS = 512
ADMIN_RELATIONSHIP_JSON_MAX_CHARS = 4096
ADMIN_RELATIONSHIP_WEIGHT_MAX = 1_000_000.0
# Отложенный CI-протокол MVP-гейта активации (ADR-015 §4 п.8, BL-026).
RELATIONSHIP_CI_REPORT_DEFERRED = {"deferred": "BL-026"}

# Очередь заявок (S11030, ADR-006 §4.4, ADR-015 §4 п.8): dismiss = UPDATE
# status='rejected' (словарь ADR-006), без DELETE; семейство `admin.proposal.*`
# не вводится — только action `proposal.dismiss` в `admin.mutation`.
ADMIN_PROPOSAL_STATUS_OPEN = "open"
ADMIN_PROPOSAL_STATUS_REJECTED = "rejected"
ADMIN_ACTION_PROPOSAL_DISMISS = "proposal.dismiss"
ADMIN_OBJECT_TYPE_PROPOSAL = "proposal"
# Лимит выдачи очереди: 50 — рабочий экран, 200 — потолок запроса (защита от
# вытягивания всей очереди одним GET; прецедент ADMIN_AUDIT_LIMIT_*).
ADMIN_PROPOSALS_LIMIT_DEFAULT = 50
ADMIN_PROPOSALS_LIMIT_MAX = 200

# Валидация метаданных каталога (S11028): длины ограничены, чтобы админ-API
# не мог раздуть JSONB/UI одним полем; алиасы — список коротких строк.
ADMIN_CATALOG_NAME_MAX_CHARS = 256
ADMIN_CATALOG_DESCRIPTION_MAX_CHARS = 2048
ADMIN_CATALOG_ALIAS_MAX_CHARS = 128
ADMIN_CATALOG_ALIASES_MAX_COUNT = 64

# Refresh-job (S11028, ADR-015 §4 п.7): единая цепочка шагов и её имена —
# SoT для стартового JSONB steps, сервиса-оркестратора и UI.
REFRESH_JOB_STATUS_RUNNING = "running"
REFRESH_JOB_STATUS_DONE = "done"
REFRESH_JOB_STATUS_FAILED = "failed"
REFRESH_JOB_ERROR_INTERRUPTED = "interrupted"
REFRESH_STEP_INGEST = "ingest_schema_snapshot"
REFRESH_STEP_INDEX = "index_knowledge"
REFRESH_STEP_SYNC = "sync_graph"
REFRESH_STEP_NAMES = (REFRESH_STEP_INGEST, REFRESH_STEP_INDEX, REFRESH_STEP_SYNC)
REFRESH_STEPS_INITIAL = tuple({"name": name, "status": "pending"} for name in REFRESH_STEP_NAMES)
ADMIN_REFRESH_JOBS_LIMIT_DEFAULT = 20
ADMIN_REFRESH_JOBS_LIMIT_MAX = 100
# Максимальная длина безопасного текста ошибки шага/опроса в БД/API/UI.
ADMIN_REFRESH_ERROR_MAX_CHARS = 300
# Ключ pg_advisory_xact_lock для сериализации проверки «последний админ»
# при деактивации администратора (ASCII 'ADMI' = 0x41444D49; константа, не
# литерал в SQL — правка ключа должна быть осознанной).
ADMIN_ADMINS_LOCK_KEY = 0x41444D49


class AdminUnavailableError(Exception):
    """Сбой control-БД админ-контура: человекочитаемое безопасное сообщение."""


class AdminActionError(Exception):
    """Бизнес-отказ админ-действия (безопасный фиксированный текст для 4xx).

    Сообщения адаптеров — константные строки без пользовательского ввода,
    секретов и DSN; HTTP-слой отдаёт их в `message` как есть (BL-118).
    """


class AdminValidationError(AdminActionError):
    """Невалидные входные данные/роль/пользователь (422)."""


class AdminNotFoundError(AdminActionError):
    """Объект админ-действия не найден (404)."""


class AdminConflictError(AdminActionError):
    """Конфликт состояния (дубль/повтор, 409)."""


class AdminLastAdminError(AdminConflictError):
    """Нельзя деактивировать последнего активного администратора (409 last_admin)."""


class RefreshActiveError(AdminConflictError):
    """Ручной refresh при активном running-job (409 с `job_id` активного, ADR-015)."""

    def __init__(self, job_id: int) -> None:
        super().__init__("обновление схемы уже выполняется")
        self.job_id = job_id


def validate_role(role: str) -> str:
    """Проверить роль как bare-идентификатор (общий контракт application/adapters)."""
    if (
        not isinstance(role, str)
        or not role
        or len(role) > ADMIN_ROLE_MAX_CHARS
        or not ADMIN_ROLE_IDENTIFIER_RE.fullmatch(role)
    ):
        raise AdminValidationError("некорректная роль")
    return role


@dataclass(frozen=True, slots=True)
class AdminUser:
    """Пользователь `auth.auth_users` в админ-API (без хэша/пароля)."""

    user_id: str
    is_active: bool
    is_admin: bool = False


@dataclass(frozen=True, slots=True)
class PermissionEntry:
    """Право роли на таблицу (`agent_permissions`, schema `public`, S11027)."""

    role: str
    table_name: str
    columns: str
    updated_by: str | None
    updated_at: datetime | None


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """Запись `agent_admin_audit_log` для чтения/API."""

    log_id: int
    actor_user_id: str
    action: str
    object_type: str
    object_id: str | None
    before: Any
    after: Any
    created_at: datetime | None


@runtime_checkable
class AdminDirectory(Protocol):
    """Членство в `agent_admins` (platform_admin)."""

    def is_admin(self, user_id: str) -> bool:
        """True — пользователь администратор; сбой БД → `AdminUnavailableError`."""
        ...


@runtime_checkable
class AdminUserRoles(Protocol):
    """Привязка бизнес-ролей пользователям (`agent_user_roles`, S11026).

    Запись и аудит — в одной транзакции на одном соединении; роль обязана
    существовать в `agent_permissions` (таблица `agent_user_roles` без FK) и
    проходить `validate_role` (bare-идентификатор — единый формат S11032/BL-119).
    Существование `user_id` в `auth` здесь не проверяется — `agent-api` не
    читает схему `auth` (граница ADR-015 §4 п.3).
    """

    def list_roles(self) -> list[str]: ...

    def list_user_roles(self, user_id: str) -> list[str]: ...

    def assign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]: ...

    def unassign_role(self, *, actor_user_id: str, user_id: str, role: str) -> list[str]: ...

    def unassign_all_roles(self, *, actor_user_id: str, user_id: str) -> list[str]: ...


@runtime_checkable
class AdminPermissions(Protocol):
    """Матрица прав `agent_permissions` (`registry_writer`, S11027).

    Адаптер читает каталог `agent_data_sources` и пишет строки прав/аудит в
    одной транзакции на одном соединении. Валидация значений по снимку —
    зона `AdminPermissionsService` (снимок читает `SchemaSnapshotStore`).
    """

    def list_permissions(self, role: str | None = None) -> list[PermissionEntry]: ...

    def catalog_tables(self) -> frozenset[str]: ...

    def upsert_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
        columns: str,
    ) -> PermissionEntry: ...

    def delete_permission(
        self,
        *,
        actor_user_id: str,
        role: str,
        table_name: str,
    ) -> PermissionEntry: ...


@dataclass(frozen=True, slots=True)
class CatalogMetadata:
    """Метаданные каталога `agent_data_sources` (S11028; без секретов)."""

    table_name: str
    ds_id: str
    protocol: str
    display_name: str | None
    description: str | None
    aliases: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class CatalogColumn:
    """Колонка таблицы из снимка схемы (S11028)."""

    name: str
    data_type: str
    nullable: bool | None
    description: str | None


@dataclass(frozen=True, slots=True)
class CatalogTable:
    """Строка экрана каталога: таблица снимка и/или каталога (различимы флагами)."""

    table_name: str
    in_snapshot: bool
    in_catalog: bool
    snapshot_description: str | None
    columns: tuple[CatalogColumn, ...]
    metadata: CatalogMetadata | None


@dataclass(frozen=True, slots=True)
class CatalogView:
    """Ответ `GET /admin/catalog`: union таблиц снимка и каталога + состояние снимка."""

    tables: list[CatalogTable]
    snapshot_present: bool
    revision_hash: str | None
    taken_at: datetime | None


@dataclass(frozen=True, slots=True)
class CatalogMutationResult:
    """Результат мутации каталога: метаданные + постановка refresh в той же транзакции."""

    metadata: CatalogMetadata
    refresh_job_id: int | None = None
    rerun_requested: bool = False


@dataclass(frozen=True, slots=True)
class SchemaStatus:
    """Статус свежести снимка схемы vs живой fingerprint (S11028)."""

    status: str  # fresh | stale | missing | unavailable
    fresh: bool | None
    snapshot_revision_hash: str | None
    live_revision_hash: str | None
    tables_count: int
    columns_count: int
    taken_at: datetime | None
    live_error: str | None
    last_job: RefreshJob | None


@dataclass(frozen=True, slots=True)
class RefreshJob:
    """Фоновая refresh-задача (`agent_refresh_jobs`, S11028)."""

    job_id: int
    status: str
    steps: list[dict[str, Any]]
    error: str | None
    started_by: str
    started_at: datetime | None
    finished_at: datetime | None
    rerun_requested: bool


@runtime_checkable
class RefreshJobStore(Protocol):
    """Порт хранилища refresh-job (`agent_refresh_jobs`, `registry_writer`)."""

    def create_running(self, *, started_by: str) -> RefreshJob: ...

    def get_job(self, job_id: int) -> RefreshJob: ...

    def list_jobs(self, limit: int = ADMIN_REFRESH_JOBS_LIMIT_DEFAULT) -> list[RefreshJob]: ...

    def latest_job(self) -> RefreshJob | None: ...

    def update_steps(self, job_id: int, steps: list[dict[str, Any]]) -> None: ...

    def finish(self, job_id: int, *, status: str, error: str | None = None) -> None:
        """Завершить running-job без постановки следующего (fail-start пути)."""
        ...

    def complete_job(self, job_id: int, *, status: str, error: str | None = None) -> int | None:
        """Атомарно завершить job и поставить следующий прогон при `rerun_requested`.

        Одна транзакция: UPDATE running → конечный статус; если у job стоял
        `rerun_requested` — сброс флага и (при отсутствии другого running-job)
        INSERT нового `running`-job. Возвращает id нового job или `None`.
        """
        ...

    def mark_interrupted(self) -> int: ...


@runtime_checkable
class AdminCatalog(Protocol):
    """Каталог `agent_data_sources` (`registry_writer`, S11028).

    Мутации выполняются в одной транзакции с аудитом и постановкой refresh
    (INSERT running или `rerun_requested=true`) — ADR-015 §4 п.7.
    """

    def list_metadata(self) -> list[CatalogMetadata]: ...

    def update_metadata(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        display_name: str | None,
        description: str | None,
        aliases: tuple[str, ...],
    ) -> CatalogMutationResult: ...

    def add_table(
        self,
        *,
        actor_user_id: str,
        table_name: str,
        ds_id: str,
        protocol: str,
        display_name: str | None,
        description: str | None,
        aliases: tuple[str, ...],
    ) -> CatalogMutationResult: ...

    def delete_table(self, *, actor_user_id: str, table_name: str) -> CatalogMutationResult: ...


@runtime_checkable
class AdminAuditLog(Protocol):
    """Append-only журнал действий администраторов."""

    def record(
        self,
        *,
        actor_user_id: str,
        action: str,
        object_type: str,
        object_id: str | None = None,
        before: Any = None,
        after: Any = None,
    ) -> None:
        """INSERT записи аудита; пустой return — успех."""
        ...

    def list_recent(self, limit: int = ADMIN_AUDIT_LIMIT_DEFAULT) -> list[AuditEntry]:
        """Последние записи по `created_at DESC` (новые первыми)."""
        ...


@dataclass(frozen=True, slots=True)
class RelationshipFields:
    """Валидированные редактируемые поля ребра `agent_relationships` (S11029)."""

    left_table: str
    left_columns: tuple[str, ...]
    right_table: str
    right_columns: tuple[str, ...]
    join_operator: str
    join_type: str
    cardinality: str
    fanout_guard: bool
    mandatory_predicates: dict[str, Any]
    temporal: dict[str, Any] | None
    meaning: str
    intent_tags: tuple[str, ...]
    usage_notes: str | None
    weight: float
    domain: str
    owner: str


@dataclass(frozen=True, slots=True)
class Relationship:
    """Строка реестра `agent_relationships` любого статуса (S11029, ADR-006 §4.1)."""

    edge_id: str
    version: int
    status: str
    replaced_by: str | None
    fields: RelationshipFields
    reviewed_at: datetime | None
    ci_report: dict[str, Any] | None
    created_at: datetime | None


@dataclass(frozen=True, slots=True)
class RelationshipMutationResult:
    """Результат мутации ребра: запись + постановка refresh в той же транзакции."""

    relationship: Relationship
    replaced_edge_id: str | None = None
    refresh_job_id: int | None = None
    rerun_requested: bool = False


@runtime_checkable
class AdminRelationships(Protocol):
    """Реестр связей `agent_relationships` (`registry_writer`, S11029).

    Чтение всех статусов (не только active-вьюхи), запись без DELETE; мутация,
    аудит и постановка refresh — в одной транзакции на одном соединении.
    Валидация полей по каталогу/снимку — зона `AdminRelationshipsService`.
    """

    def list_relationships(
        self,
        *,
        status: str | None = None,
        table: str | None = None,
        domain: str | None = None,
    ) -> list[Relationship]: ...

    def get_relationship(self, edge_id: str) -> Relationship: ...

    def create_draft(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult: ...

    def update_draft(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult: ...

    def replace_active(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        new_edge_id: str,
        fields: RelationshipFields,
    ) -> RelationshipMutationResult: ...

    def activate(self, *, actor_user_id: str, edge_id: str) -> RelationshipMutationResult: ...

    def deprecate(
        self,
        *,
        actor_user_id: str,
        edge_id: str,
        replaced_by: str | None = None,
    ) -> RelationshipMutationResult: ...


@dataclass(frozen=True, slots=True)
class AdminProposal:
    """Open-заявка очереди `agent_edge_proposals` (S11030).

    `hits` — вычисленная частота пары: COUNT(*) open-строк этой пары
    (`agent_planner` пишет по строке на случай, колонка `hits` не инкрементится).
    """

    proposal_id: int
    left_table: str
    right_table: str
    question_sample: str
    hits: int
    status: str
    created_at: datetime | None


@runtime_checkable
class AdminProposals(Protocol):
    """Очередь заявок `agent_edge_proposals` (`registry_writer`, S11030).

    Только чтение open-заявок и dismiss (UPDATE status='rejected', без DELETE);
    аудит и изменение — в одной транзакции. `EdgeProposalStore` планировщика
    (INSERT под `agent_planner`) не затрагивается.
    """

    def list_open(self, *, limit: int = ADMIN_PROPOSALS_LIMIT_DEFAULT) -> list[AdminProposal]: ...

    def dismiss(self, *, actor_user_id: str, proposal_id: int) -> None: ...
