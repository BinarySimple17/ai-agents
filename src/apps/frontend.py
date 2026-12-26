"""Сервис frontend: страница входа, страница агента и каркас админки (S52/feat-029; BL-047 этап 2).

Презентационный слой (ADR-012 v1.5): FastAPI + NiceGUI, один процесс/один worker.
Страницы — NiceGUI (`@ui.page`: `/login`, `/`, `/admin` — каркас админ-контура
ADR-015), сборка — `composition.frontend_runtime.FrontendRuntime`
(граница apps → composition); `infrastructure` приложение не импортирует.

С S58 (feat-033) `/` — живая консоль прогона: слева дерево этапов FSM (состояния,
тайминги, дуга ретрая), в центре вопрос/уточнение/ответ, справа инспектор с
переключателями и панелями. Данные процесса приходят кадром `step` по белому
списку (composition.run_events); переключатели живут в серверной сессии.

С S54 (feat-031) серверный прокси `/api/*` снят (ADR-012 §3.6): браузер ходит
`fetch` + ReadStream по тому же origin, `/api/*` маршрутизирует Envoy на agent-api;
identity — cookie `auth_token`, которую выставляет сервис auth и проверяют Envoy
и agent-api. Токен в браузер не попадает как data-поле: это HttpOnly-cookie.

XSS: поля контракта рендерятся только текстовыми свойствами NiceGUI
(`ui.label`, `ui.expansion`); HTML/Markdown для данных не используются (тест
статически запрещает `ui.html`/`ui.markdown`/`innerHTML` для полей контракта).
JS — только транспорт SSE (`fetch` + ReadStream) и статическая дуга ретрая:
ни один скрипт не строит DOM из данных.

Запуск: `python -m apps.frontend` (bind `FRONTEND_HOST`/`FRONTEND_PORT`).
"""

from __future__ import annotations

import json
import logging
import math
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

import uvicorn
from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from nicegui import app as nicegui_app
from nicegui import ui
from nicegui.elements.mixins.text_element import TextElement
from starlette.exceptions import HTTPException as StarletteHTTPException

from apps.admin_common import ADMIN_CSRF_HEADER, ADMIN_CSRF_VALUE
from apps.frontend_view import (
    FAILED_OUTCOMES,
    STAGE_DONE,
    STAGE_IDLE,
    STAGE_ORDER,
    STAGE_RETRY,
    answer_blocks,
    cost_text,
    duration_text,
    flags_text,
    outcome_text,
    stage_rows,
    stage_text,
)
from text_to_sql_agent.composition.frontend_runtime import (
    LOGIN_MODE_AUTH,
    LOGIN_MODE_DEV,
    FrontendRuntime,
)

_LOGGER = logging.getLogger(__name__)

# Cookie: id серверной сессии (не токен!); cookie токена сервиса auth — имя из
# Settings (AUTH_COOKIE_NAME), одна настройка для auth и frontend (I-6 ревью S53).
COOKIE_SESSION = "frontend_session"
COOKIE_PATH = "/"

# Фиксированные пользовательские тексты (S9/security §3: без деталей инфраструктуры).
VALIDATION_MESSAGE = "тело запроса не соответствует контракту"
UPSTREAM_UNAVAILABLE_MESSAGE = "сервис агента недоступен — повторите запрос позже"
INTERNAL_ERROR_MESSAGE = "внутренняя ошибка сервиса"
NOT_FOUND_MESSAGE = "запрошенный ресурс не найден"

# Имена событий/пути — одни и те же в Python и в JS-транспорте (шаблон ниже).
# Пути same-origin: за дверью их маршрутизирует Envoy на agent-api (S54).
EVENT_AGENT = "agent_event"
API_ASK_PATH = "/api/ask"
API_RESUME_PREFIX = "/api/ask/"

# Админ-контур (S11025/ADR-015): каркас страницы `/admin`. Доступ к данным —
# только через API (same-origin через дверь Envoy): браузер запрашивает
# `/api/admin/whoami`, Python переключает «Доступ запрещён»/разделы текстом.
EVENT_ADMIN_WHOAMI = "admin_whoami"
EVENT_ADMIN_RESULT = "admin_result"
API_ADMIN_WHOAMI_PATH = "/api/admin/whoami"
API_ADMIN_USERS_PATH = "/auth/admin/users"
API_ADMIN_ROLES_PATH = "/api/admin/roles"
API_ADMIN_PERMISSIONS_PATH = "/api/admin/permissions"
API_ADMIN_CATALOG_PATH = "/api/admin/catalog"
API_ADMIN_SCHEMA_STATUS_PATH = "/api/admin/schema/status"
API_ADMIN_REFRESH_PATH = "/api/admin/refresh"
API_ADMIN_REFRESH_JOBS_PATH = "/api/admin/refresh/jobs"
API_ADMIN_RELATIONSHIPS_PATH = "/api/admin/relationships"
API_ADMIN_PROPOSALS_PATH = "/api/admin/proposals"
API_ADMIN_API_USERS_PREFIX = "/api/admin/users/"
API_ADMIN_AUTH_USERS_PREFIX = "/auth/admin/users/"
ADMIN_TITLE = "Администрирование"
ADMIN_SUBTITLE = "Пользователи, права, каталог и связи"
ADMIN_NAV_TITLE = "Разделы"
ADMIN_USER_ADMIN_BADGE = "администратор"
ADMIN_USERS_SECTION = "Пользователи"
ADMIN_PERMISSIONS_SECTION = "Роли и права"
ADMIN_CATALOG_SECTION = "Каталог и схема"
ADMIN_RELATIONSHIPS_SECTION = "Бизнес-связи"
ADMIN_PROPOSALS_SECTION = "Очередь заявок"
ADMIN_CHECKING_MESSAGE = "Проверка доступа…"
ADMIN_FORBIDDEN_MESSAGE = "Доступ запрещён"
ADMIN_UNAVAILABLE_MESSAGE = "Сервис администрирования недоступен — повторите позже"
ADMIN_LOADING_MESSAGE = "Загрузка данных…"
ADMIN_STUB_MESSAGE = "Раздел в разработке"
ADMIN_USERS_LOAD_ERROR_MESSAGE = "Не удалось загрузить пользователей"
ADMIN_ROLES_LOAD_ERROR_MESSAGE = "Не удалось загрузить роли"
ADMIN_PERMISSIONS_LOAD_ERROR_MESSAGE = "Не удалось загрузить права"
ADMIN_OPERATION_ERROR_MESSAGE = "Операция не выполнена"
ADMIN_OPERATION_OK_MESSAGE = "Операция выполнена"
ADMIN_USER_CREATED_MESSAGE = "Пользователь создан"
ADMIN_PASSWORD_RESET_MESSAGE = "Пароль изменён"
ADMIN_DEACTIVATED_MESSAGE = "Пользователь деактивирован"
ADMIN_ACTIVATED_MESSAGE = "Пользователь активирован"
ADMIN_FIELDS_REQUIRED_MESSAGE = "Укажите логин и пароль"
ADMIN_PASSWORD_REQUIRED_MESSAGE = "Укажите новый пароль"
ADMIN_ROLE_REQUIRED_MESSAGE = "Выберите роль"
ADMIN_NO_USERS_MESSAGE = "Пользователей пока нет"
ADMIN_ROLES_UNKNOWN_TEXT = "не загружены"
ADMIN_USER_ACTIVE_TEXT = "активен"
ADMIN_USER_INACTIVE_TEXT = "неактивен"
ADMIN_USER_LOGIN_LABEL = "Логин"
ADMIN_USER_PASSWORD_LABEL = "Пароль"
ADMIN_NEW_PASSWORD_LABEL = "Новый пароль"
ADMIN_CREATE_USER_BUTTON = "Создать"
ADMIN_RESET_PASSWORD_BUTTON = "Сбросить пароль"
ADMIN_ASSIGN_ROLE_BUTTON = "Назначить роль"
ADMIN_UNASSIGN_ROLE_BUTTON = "Снять роль"
ADMIN_DEACTIVATE_BUTTON = "Деактивировать"
ADMIN_ACTIVATE_BUTTON = "Активировать"
ADMIN_LAST_ADMIN_BLOCKED_MESSAGE = "Нельзя деактивировать последнего администратора"
ADMIN_ROLE_SELECT_LABEL = "Роль"
ADMIN_PERMISSION_SAVED_MESSAGE = "Право сохранено"
ADMIN_PERMISSION_DELETED_MESSAGE = "Право удалено"
ADMIN_PERMISSION_FIELDS_REQUIRED_MESSAGE = "Укажите роль, таблицу и колонки"
ADMIN_NO_PERMISSIONS_MESSAGE = "Прав пока нет"
ADMIN_PERMISSIONS_ROLES_PREFIX = "Роли: "
ADMIN_PERMISSION_HINT = "Колонки: * — все колонки; иначе список через запятую"
ADMIN_PERMISSION_ROLE_LABEL = "Роль"
ADMIN_PERMISSION_TABLE_LABEL = "Таблица"
ADMIN_PERMISSION_COLUMNS_LABEL = "Колонки"
ADMIN_PERMISSION_SAVE_BUTTON = "Сохранить право"
ADMIN_PERMISSION_EDIT_BUTTON = "Изменить"
ADMIN_PERMISSION_DELETE_BUTTON = "Удалить право"
ADMIN_CATALOG_LOAD_ERROR_MESSAGE = "Не удалось загрузить каталог"
ADMIN_SCHEMA_LOAD_ERROR_MESSAGE = "Не удалось загрузить статус схемы"
ADMIN_REFRESH_LOAD_ERROR_MESSAGE = "Не удалось загрузить задачи обновления"
ADMIN_CATALOG_SAVED_MESSAGE = "Метаданные сохранены"
ADMIN_CATALOG_ADDED_MESSAGE = "Таблица добавлена в каталог"
ADMIN_CATALOG_DELETED_MESSAGE = "Таблица удалена из каталога"
ADMIN_CATALOG_FIELDS_REQUIRED_MESSAGE = "Укажите имя таблицы"
ADMIN_CATALOG_REFRESH_STARTED_MESSAGE = "Обновление запущено"
ADMIN_CATALOG_REFRESH_RUNNING_MESSAGE = "Обновление уже выполняется"
ADMIN_CATALOG_ADD_HINT = "Укажите метаданные и нажмите «Добавить таблицу»"
ADMIN_CATALOG_NO_TABLES_MESSAGE = "Таблиц пока нет"
ADMIN_NO_REFRESH_JOBS_MESSAGE = "Задач обновления пока нет"
ADMIN_CATALOG_EDIT_BUTTON = "Изменить метаданные"
ADMIN_CATALOG_SAVE_BUTTON = "Сохранить метаданные"
ADMIN_CATALOG_ADD_TABLE_BUTTON = "Добавить таблицу"
ADMIN_CATALOG_PICK_ADD_BUTTON = "Добавить в каталог"
ADMIN_CATALOG_DELETE_BUTTON = "Удалить из каталога"
ADMIN_CATALOG_REFRESH_BUTTON = "Обновить схему"
ADMIN_CATALOG_TABLE_LABEL = "Таблица"
ADMIN_CATALOG_DISPLAY_NAME_LABEL = "Название"
ADMIN_CATALOG_DESCRIPTION_LABEL = "Описание"
ADMIN_CATALOG_ALIASES_LABEL = "Алиасы (через запятую)"
ADMIN_CATALOG_OUT_OF_CATALOG_SUFFIX = " (нет в каталоге)"
ADMIN_CATALOG_OUT_OF_SNAPSHOT_SUFFIX = " (нет в снимке)"
ADMIN_CATALOG_COLUMNS_PREFIX = "Колонки: "
ADMIN_CATALOG_METADATA_PREFIX = "Метаданные: "
ADMIN_CATALOG_ALIASES_PREFIX = "Алиасы: "
ADMIN_SCHEMA_FRESH_TEXT = "Снимок актуален"
ADMIN_SCHEMA_STALE_TEXT = "Снимок устарел"
ADMIN_SCHEMA_MISSING_TEXT = "Снимка нет"
ADMIN_SCHEMA_UNAVAILABLE_TEXT = "Свежесть недоступна"
ADMIN_SCHEMA_STATUS_PREFIX = "Схема: "
ADMIN_REFRESH_LABEL_PREFIX = "Обновление: "
ADMIN_REFRESH_STEP_SUFFIX = " — "
ADMIN_REFRESH_STATUS_NAMES = {
    "running": "выполняется",
    "done": "завершено",
    "failed": "ошибка",
    "pending": "ожидает",
}
ADMIN_REFRESH_POLL_MS = 1500
# Сколько последних refresh-job показываем в карточках UI (остальные — в API).
ADMIN_REFRESH_JOBS_SHOWN = 5
ADMIN_ERROR_MAX_CHARS = 300
ADMIN_RELATIONSHIPS_LOAD_ERROR_MESSAGE = "Не удалось загрузить связи"
ADMIN_RELATIONSHIPS_CREATED_MESSAGE = "Черновик связи создан"
ADMIN_RELATIONSHIPS_SAVED_MESSAGE = "Связь сохранена"
ADMIN_RELATIONSHIPS_REPLACED_MESSAGE = "Замена оформлена: новая версия — черновик"
ADMIN_RELATIONSHIPS_ACTIVATED_MESSAGE = "Связь активирована"
ADMIN_RELATIONSHIPS_DEPRECATED_MESSAGE = "Связь выведена из эксплуатации"
ADMIN_RELATIONSHIPS_EDGE_REQUIRED_MESSAGE = "Укажите edge_id"
ADMIN_RELATIONSHIPS_NEW_EDGE_REQUIRED_MESSAGE = "Укажите new_edge_id для замены активного ребра"
ADMIN_RELATIONSHIPS_WEIGHT_INVALID_MESSAGE = "Укажите вес числом"
ADMIN_RELATIONSHIPS_PREDICATES_JSON_MESSAGE = "Некорректный JSON в mandatory_predicates"
ADMIN_RELATIONSHIPS_TEMPORAL_JSON_MESSAGE = "Некорректный JSON в temporal"
ADMIN_RELATIONSHIPS_NO_ITEMS_MESSAGE = "Связей пока нет"
ADMIN_RELATIONSHIPS_FILTERS_RESET_MESSAGE = "Фильтры очищены"
ADMIN_RELATIONSHIPS_REPLACE_WARNING = (
    "Внимание: при замене активного ребра старая версия сразу исчезает из active-вьюхи "
    "до активации новой — после замены активируйте созданный черновик."
)
ADMIN_RELATIONSHIPS_REFRESH_HINT = "Авто-обновление схемы: статус — в разделе «Каталог и схема»"
ADMIN_RELATIONSHIPS_REFRESH_STATUS_PREFIX = "Авто-обновление схемы: "
ADMIN_RELATIONSHIPS_REFRESH_STATUS_SUFFIX = " — подробности в разделе «Каталог и схема»"
ADMIN_RELATIONSHIPS_PREFILL_MESSAGE = "Форма заполнена по заявке"
ADMIN_RELATIONSHIPS_PREFILL_SUFFIX = " — укажите edge_id и остальные поля; заявка остаётся open"
ADMIN_RELATIONSHIPS_FORM_TITLE = "Черновик / новая версия связи"
ADMIN_RELATIONSHIPS_FILTER_STATUS_LABEL = "Статус"
ADMIN_RELATIONSHIPS_FILTER_TABLE_LABEL = "Таблица"
ADMIN_RELATIONSHIPS_FILTER_DOMAIN_LABEL = "Домен"
ADMIN_RELATIONSHIPS_FILTER_BUTTON = "Применить фильтры"
ADMIN_RELATIONSHIPS_FILTER_RESET_BUTTON = "Сбросить фильтры"
ADMIN_RELATIONSHIPS_EDGE_ID_LABEL = "edge_id"
ADMIN_RELATIONSHIPS_NEW_EDGE_ID_LABEL = "new_edge_id (для замены активного)"
ADMIN_RELATIONSHIPS_LEFT_TABLE_LABEL = "Левая таблица"
ADMIN_RELATIONSHIPS_LEFT_COLUMNS_LABEL = "Колонки слева (через запятую)"
ADMIN_RELATIONSHIPS_RIGHT_TABLE_LABEL = "Правая таблица"
ADMIN_RELATIONSHIPS_RIGHT_COLUMNS_LABEL = "Колонки справа (через запятую)"
ADMIN_RELATIONSHIPS_JOIN_OPERATOR_LABEL = "join_operator"
ADMIN_RELATIONSHIPS_JOIN_TYPE_LABEL = "join_type"
ADMIN_RELATIONSHIPS_CARDINALITY_LABEL = "cardinality"
ADMIN_RELATIONSHIPS_FANOUT_LABEL = "fanout_guard"
ADMIN_RELATIONSHIPS_PREDICATES_LABEL = "mandatory_predicates (JSON)"
ADMIN_RELATIONSHIPS_TEMPORAL_LABEL = "temporal (JSON)"
ADMIN_RELATIONSHIPS_MEANING_LABEL = "meaning"
ADMIN_RELATIONSHIPS_TAGS_LABEL = "intent_tags (через запятую)"
ADMIN_RELATIONSHIPS_NOTES_LABEL = "usage_notes"
ADMIN_RELATIONSHIPS_WEIGHT_LABEL = "weight"
ADMIN_RELATIONSHIPS_DOMAIN_LABEL = "domain"
ADMIN_RELATIONSHIPS_OWNER_LABEL = "owner"
ADMIN_RELATIONSHIPS_REPLACED_BY_LABEL = "replaced_by (при выводе, опционально)"
ADMIN_RELATIONSHIPS_CREATE_BUTTON = "Создать черновик"
ADMIN_RELATIONSHIPS_SAVE_BUTTON = "Сохранить черновик"
ADMIN_RELATIONSHIPS_REPLACE_SAVE_BUTTON = "Заменить активное ребро"
ADMIN_RELATIONSHIPS_RESET_FORM_BUTTON = "Очистить форму"
ADMIN_RELATIONSHIPS_EDIT_BUTTON = "Редактировать"
ADMIN_RELATIONSHIPS_REPLACE_PREPARE_BUTTON = "Заменить"
ADMIN_RELATIONSHIPS_ACTIVATE_BUTTON = "Активировать"
ADMIN_RELATIONSHIPS_DEPRECATE_BUTTON = "Вывести"
ADMIN_RELATIONSHIP_STATUS_LABELS = {
    "draft": "черновик",
    "active": "активна",
    "deprecated": "выведена",
}
ADMIN_RELATIONSHIP_STATUS_FILTER_OPTIONS = ("", "draft", "active", "deprecated")
ADMIN_RELATIONSHIP_JOIN_TYPE_OPTIONS = ("inner", "left")
ADMIN_RELATIONSHIP_CARDINALITY_OPTIONS = ("1:1", "1:n", "n:1", "n:m")
ADMIN_PROPOSALS_LOAD_ERROR_MESSAGE = "Не удалось загрузить заявки"
ADMIN_PROPOSALS_DISMISSED_MESSAGE = "Заявка отклонена"
ADMIN_PROPOSALS_NO_ITEMS_MESSAGE = "Open-заявок нет"
ADMIN_PROPOSALS_DISMISS_BUTTON = "Отклонить"
ADMIN_PROPOSALS_CREATE_RELATION_BUTTON = "Создать связь по заявке"
ADMIN_PROPOSALS_HITS_PREFIX = "Частота: "
ADMIN_PROPOSALS_CREATED_PREFIX = "Создана: "
ADMIN_CATALOG_IN_CATALOG_BADGE = "в каталоге"
ADMIN_CATALOG_OUT_OF_CATALOG_BADGE = "нет в каталоге"
ADMIN_CATALOG_IN_SNAPSHOT_BADGE = "в снимке"
ADMIN_CATALOG_OUT_OF_SNAPSHOT_BADGE = "нет в снимке"
ADMIN_RELATIONSHIPS_DETAILS_LABEL = "Детали"
ADMIN_RELATIONSHIPS_FILTERS_TITLE = "Фильтры"
ADMIN_RELATIONSHIPS_GROUP_EDGE = "Ребро"
ADMIN_RELATIONSHIPS_GROUP_TABLES = "Таблицы и колонки"
ADMIN_RELATIONSHIPS_GROUP_JOIN = "Соединение"
ADMIN_RELATIONSHIPS_GROUP_MEANING = "Смысл и ограничения"
ADMIN_RELATIONSHIPS_GROUP_META = "Метаданные"
ADMIN_CATALOG_FORM_TITLE = "Метаданные таблицы"
ADMIN_REFRESH_TITLE = "Обновление схемы"
ADMIN_USERS_TABLE_HEADERS = ("Пользователь", "Роли", "Назначить роль", "Пароль", "Доступ")
ADMIN_PERMISSIONS_TABLE_HEADERS = ("Роль", "Таблица", "Колонки", "Изменено", "Действия")
ADMIN_CATALOG_TABLE_HEADERS = ("Таблица", "Состояние", "Метаданные", "Колонки", "Действия")
ADMIN_REFRESH_TABLE_HEADERS = ("Задача", "Статус", "Этапы", "Ошибка")
ADMIN_RELATIONSHIPS_TABLE_HEADERS = (
    "Связь",
    "Статус",
    "Соединение",
    "Правила",
    "Домен / владелец",
    "Смысл",
    "Действия",
)
ADMIN_PROPOSALS_TABLE_HEADERS = ("Заявка", "Отношение", "Частота", "Создана", "Вопрос", "Действия")
ADMIN_BUTTON_PRIMARY = "primary"
ADMIN_BUTTON_DANGER = "danger"
ADMIN_REFRESH_STATUS_TONES = {
    "running": "accent",
    "done": "ok",
    "failed": "bad",
    "pending": "warn",
}
ADMIN_RELATIONSHIP_STATUS_TONES = {"draft": "warn", "active": "ok", "deprecated": ""}
ADMIN_SECTIONS = (
    ADMIN_USERS_SECTION,
    ADMIN_PERMISSIONS_SECTION,
    ADMIN_CATALOG_SECTION,
    ADMIN_RELATIONSHIPS_SECTION,
    ADMIN_PROPOSALS_SECTION,
    "Журнал действий",
)
# Задержка перед fetch whoami: странице нужно успеть дорисоваться до клиента.
ADMIN_WHOAMI_DELAY_S = 0.1
# Коды whoami-транспорта: 401 обрабатывает JS-редиректом, 200/403 — Python-экран,
# 0 — сетевой сбой fetch (в браузере код 0, не HTTP-статус).
HTTP_UNAUTHORIZED = 401
ADMIN_HTTP_OK = 200
ADMIN_HTTP_FORBIDDEN = 403
ADMIN_NETWORK_ERROR_STATUS = 0

_ADMIN_SCRIPT_TEMPLATE = """
async function checkAdmin() {
  let response;
  try {
    response = await fetch(__WHOAMI_PATH__, {credentials: 'same-origin'});
  } catch (error) {
    emitEvent(__EVENT__, {status: __NETWORK_ERROR_STATUS__});
    return;
  }
  if (response.status === __UNAUTHORIZED__) {
    window.location.assign('/login');
    return;
  }
  emitEvent(__EVENT__, {status: response.status});
  if (response.status === __HTTP_OK__) {
    adminLoadData();
  }
}
async function adminFetch(method, path, body) {
  const options = {method: method, credentials: 'same-origin', headers: {}};
  if (body !== null && body !== undefined) {
    options.headers['Content-Type'] = 'application/json';
    options.body = JSON.stringify(body);
  }
  if (method !== 'GET' && method !== 'HEAD') {
    options.headers[__CSRF_HEADER__] = __CSRF_VALUE__;
  }
  let response;
  try {
    response = await fetch(path, options);
  } catch (error) {
    return {status: __NETWORK_ERROR_STATUS__, data: null};
  }
  if (response.status === __UNAUTHORIZED__) {
    window.location.assign('/login');
    return {status: __UNAUTHORIZED__, data: null};
  }
  let data = null;
  try {
    data = await response.json();
  } catch (error) {
    data = null;
  }
  return {status: response.status, data: data};
}
async function adminEmitResult(kind, result, userId) {
  if (result.status === __UNAUTHORIZED__) { return; }
  emitEvent(__RESULT_EVENT__, {
    kind: kind,
    status: result.status,
    data: result.data,
    user_id: userId || null
  });
}
async function adminLoadRoles() {
  const result = await adminFetch('GET', __ROLES_PATH__, null);
  await adminEmitResult('roles', result, null);
}
async function adminLoadPermissions() {
  const result = await adminFetch('GET', __PERMISSIONS_PATH__, null);
  await adminEmitResult('permissions', result, null);
}
async function adminLoadUserRoles(userId) {
  const path = __API_USERS_PREFIX__
    + encodeURIComponent(userId) + '/roles';
  const result = await adminFetch('GET', path, null);
  await adminEmitResult('user_roles', result, userId);
}
async function adminLoadUsers() {
  const result = await adminFetch('GET', __USERS_PATH__, null);
  await adminEmitResult('users', result, null);
  return result;
}
async function adminLoadCatalog() {
  const result = await adminFetch('GET', __CATALOG_PATH__, null);
  await adminEmitResult('catalog', result, null);
}
async function adminLoadSchemaStatus() {
  const result = await adminFetch('GET', __SCHEMA_STATUS_PATH__, null);
  await adminEmitResult('schema_status', result, null);
}
async function adminLoadRefreshJobs() {
  const result = await adminFetch('GET', __REFRESH_JOBS_PATH__, null);
  await adminEmitResult('refresh_jobs', result, null);
  return result;
}
async function adminSaveCatalog(tableName, displayName, description, aliases) {
  const path = __CATALOG_PATH__ + '/' + encodeURIComponent(tableName);
  const result = await adminFetch(
    'PUT', path, {display_name: displayName, description: description, aliases: aliases}
  );
  await adminEmitResult('catalog_save', result, null);
}
async function adminAddCatalog(tableName, displayName, description, aliases) {
  const result = await adminFetch(
    'POST', __CATALOG_PATH__,
    {table_name: tableName, display_name: displayName, description: description, aliases: aliases}
  );
  await adminEmitResult('catalog_add', result, null);
}
async function adminDeleteCatalog(tableName) {
  const path = __CATALOG_PATH__ + '/' + encodeURIComponent(tableName);
  const result = await adminFetch('DELETE', path, null);
  await adminEmitResult('catalog_delete', result, null);
}
async function adminStartRefresh() {
  const result = await adminFetch('POST', __REFRESH_PATH__, {});
  await adminEmitResult('refresh_start', result, null);
}
let adminRefreshTimer = null;
function adminPollRefresh() {
  if (adminRefreshTimer !== null) { clearTimeout(adminRefreshTimer); }
  adminRefreshTimer = setTimeout(function() {
    adminRefreshTimer = null;
    adminLoadRefreshJobs();
  }, __POLL_MS__);
}
async function adminLoadData() {
  await adminLoadRoles();
  await adminLoadPermissions();
  const usersResult = await adminLoadUsers();
  if (usersResult.status === __HTTP_OK__ && usersResult.data
      && Array.isArray(usersResult.data.users)) {
    for (const user of usersResult.data.users) {
      if (!user || typeof user.user_id !== 'string') { continue; }
      await adminLoadUserRoles(user.user_id);
    }
  }
  await adminLoadCatalog();
  await adminLoadSchemaStatus();
  await adminLoadRefreshJobs();
  await adminLoadRelationships();
  await adminLoadProposals();
}
async function adminCreateUser(userId, password) {
  const result = await adminFetch(
    'POST', __USERS_PATH__, {user_id: userId, password: password}
  );
  await adminEmitResult('create_user', result, userId);
}
async function adminResetPassword(userId, password) {
  const path = __AUTH_USERS_PREFIX__
    + encodeURIComponent(userId) + '/password';
  const result = await adminFetch('POST', path, {password: password});
  await adminEmitResult('reset_password', result, userId);
}
async function adminSetActive(userId, active) {
  if (!active) {
    await adminDeactivateUser(userId);
    return;
  }
  const path = __AUTH_USERS_PREFIX__
    + encodeURIComponent(userId) + '/active';
  const result = await adminFetch('POST', path, {active: true});
  await adminEmitResult('activate', result, userId);
}
async function adminAssignRole(userId, role) {
  const path = __API_USERS_PREFIX__
    + encodeURIComponent(userId) + '/roles';
  const result = await adminFetch('POST', path, {role: role});
  await adminEmitResult('assign_role', result, userId);
}
async function adminUnassignRole(userId, role) {
  const path = __API_USERS_PREFIX__
    + encodeURIComponent(userId) + '/roles/'
    + encodeURIComponent(role);
  const result = await adminFetch('DELETE', path, null);
  await adminEmitResult('unassign_role', result, userId);
}
async function adminSavePermission(role, tableName, columns) {
  const result = await adminFetch(
    'PUT', __PERMISSIONS_PATH__, {role: role, table_name: tableName, columns: columns}
  );
  await adminEmitResult('permission_save', result, null);
}
async function adminDeletePermission(role, tableName) {
  const path = __PERMISSIONS_PATH__ + '/'
    + encodeURIComponent(role) + '/' + encodeURIComponent(tableName);
  const result = await adminFetch('DELETE', path, null);
  await adminEmitResult('permission_delete', result, null);
}
async function adminLoadRelationships(status, table, domain) {
  const params = new URLSearchParams();
  if (status) { params.set('status', status); }
  if (table) { params.set('table', table); }
  if (domain) { params.set('domain', domain); }
  const query = params.toString();
  const path = __RELATIONSHIPS_PATH__ + (query ? '?' + query : '');
  const result = await adminFetch('GET', path, null);
  await adminEmitResult('relationships', result, null);
}
async function adminCreateRelationship(edgeId, fields) {
  const body = Object.assign({}, fields);
  body.edge_id = edgeId;
  const result = await adminFetch('POST', __RELATIONSHIPS_PATH__, body);
  await adminEmitResult('relationship_create', result, null);
}
async function adminUpdateRelationship(edgeId, newEdgeId, fields) {
  const body = Object.assign({}, fields);
  if (newEdgeId) { body.new_edge_id = newEdgeId; }
  const path = __RELATIONSHIPS_PATH__ + '/' + encodeURIComponent(edgeId);
  const result = await adminFetch('PUT', path, body);
  await adminEmitResult('relationship_update', result, null);
}
async function adminActivateRelationship(edgeId) {
  const path = __RELATIONSHIPS_PATH__ + '/' + encodeURIComponent(edgeId) + '/activate';
  const result = await adminFetch('POST', path, {});
  await adminEmitResult('relationship_activate', result, null);
}
async function adminDeprecateRelationship(edgeId, replacedBy) {
  const body = replacedBy ? {replaced_by: replacedBy} : {};
  const path = __RELATIONSHIPS_PATH__ + '/' + encodeURIComponent(edgeId) + '/deprecate';
  const result = await adminFetch('POST', path, body);
  await adminEmitResult('relationship_deprecate', result, null);
}
async function adminLoadProposals() {
  const result = await adminFetch('GET', __PROPOSALS_PATH__, null);
  await adminEmitResult('proposals', result, null);
}
async function adminDismissProposal(proposalId) {
  const path = __PROPOSALS_PATH__ + '/' + encodeURIComponent(proposalId) + '/dismiss';
  const result = await adminFetch('POST', path, {});
  await adminEmitResult('proposal_dismiss', result, null);
}
async function adminDeactivateUser(userId) {
  const rolesPath = __API_USERS_PREFIX__
    + encodeURIComponent(userId) + '/roles';
  const cleared = await adminFetch('DELETE', rolesPath, null);
  if (cleared.status === __UNAUTHORIZED__) { return; }
  if (cleared.status < 200 || cleared.status >= 300) {
    await adminEmitResult('deactivate', cleared, userId);
    return;
  }
  const activePath = __AUTH_USERS_PREFIX__
    + encodeURIComponent(userId) + '/active';
  const result = await adminFetch('POST', activePath, {active: false});
  await adminEmitResult('deactivate', result, userId);
}
"""

# JS — транспорт SSE (R4). Рендера данных здесь нет: события уходят в Python
# (`emitEvent` → `ui.on`), элементы строит NiceGUI текстом (XSS-граница).
# Подставляются только доверенные константы (имя события, фиксированный текст,
# пути) — данные контракта в шаблон не попадают (json-экранирование значений).
_STREAM_SCRIPT_TEMPLATE = """
async function agentStream(url, body) {
  let response;
  try {
    response = await fetch(url, {
      method: 'POST',
      credentials: 'same-origin',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify(body),
    });
  } catch (error) {
    emitEvent(__EVENT__, {type: 'error', payload: {message: __UNAVAILABLE__}});
    return;
  }
  // 401 двери (jwt_authn) приходит plain-text без {code,message} — сессия
  // истекла; показывать «недоступно» неверно, нужен повторный вход (BL-077 п.4).
  if (response.status === 401) {
    window.location.assign('/login');
    return;
  }
  const contentType = response.headers.get('content-type') || '';
  if (!response.ok || !contentType.includes('text/event-stream')) {
    let data = {};
    try { data = await response.json(); } catch (error) { data = {}; }
    emitEvent(__EVENT__, {type: 'error', payload: data});
    return;
  }
  // Флаг терминального кадра: обрыв потока без result/clarify/error — это сбой,
  // а не «конец ответа»; иначе UI навсегда остался бы в «ждём этапы» (I2 ревью).
  let terminal = false;
  const emit = (event, data) => {
    if (event === 'result' || event === 'clarify' || event === 'error') { terminal = true; }
    emitEvent(__EVENT__, {type: event, payload: data});
  };
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  try {
    for (;;) {
      const {done, value} = await reader.read();
      if (done) { break; }
      buffer += decoder.decode(value, {stream: true});
      // Кадры SSE разделены пустой строкой; parser tolerates CRLF (M8 ревью).
      let match;
      const boundary = /\\r?\\n\\r?\\n/;
      while ((match = buffer.match(boundary)) !== null) {
        const frame = buffer.slice(0, match.index);
        buffer = buffer.slice(match.index + match[0].length);
        let event = 'message';
        let data = null;
        for (const line of frame.split(/\\r?\\n/)) {
          if (line.startsWith('event: ')) { event = line.slice(7); }
          else if (line.startsWith('data: ')) {
            try { data = JSON.parse(line.slice(6)); } catch (error) { data = null; }
          }
        }
        if (data) { emit(event, data); }
      }
    }
  } catch (error) {
    // Обрыв чтения: terminal сохраняет факт уже показанного терминального кадра —
    // иначе error затрёт полученный результат (finally ниже).
  } finally {
    if (!terminal) {
      emitEvent(__EVENT__, {type: 'error', payload: {message: __UNAVAILABLE__}});
    }
  }
}
function askAgent(question) { agentStream(__ASK_PATH__, {question: question}); }
function resumeAgent(threadId, answer) {
  agentStream(__RESUME_PREFIX__ + encodeURIComponent(threadId) + '/resume', {answer: answer});
}
"""


def _admin_script() -> str:
    """JS-транспорт админ-контура: whoami + fetch-вызовы пользователей/ролей."""
    script = _ADMIN_SCRIPT_TEMPLATE
    for placeholder, value in {
        "__EVENT__": json.dumps(EVENT_ADMIN_WHOAMI),
        "__RESULT_EVENT__": json.dumps(EVENT_ADMIN_RESULT),
        "__WHOAMI_PATH__": json.dumps(API_ADMIN_WHOAMI_PATH),
        "__USERS_PATH__": json.dumps(API_ADMIN_USERS_PATH),
        "__ROLES_PATH__": json.dumps(API_ADMIN_ROLES_PATH),
        "__PERMISSIONS_PATH__": json.dumps(API_ADMIN_PERMISSIONS_PATH),
        "__CATALOG_PATH__": json.dumps(API_ADMIN_CATALOG_PATH),
        "__SCHEMA_STATUS_PATH__": json.dumps(API_ADMIN_SCHEMA_STATUS_PATH),
        "__REFRESH_PATH__": json.dumps(API_ADMIN_REFRESH_PATH),
        "__REFRESH_JOBS_PATH__": json.dumps(API_ADMIN_REFRESH_JOBS_PATH),
        "__RELATIONSHIPS_PATH__": json.dumps(API_ADMIN_RELATIONSHIPS_PATH),
        "__PROPOSALS_PATH__": json.dumps(API_ADMIN_PROPOSALS_PATH),
        "__POLL_MS__": str(ADMIN_REFRESH_POLL_MS),
        "__API_USERS_PREFIX__": json.dumps(API_ADMIN_API_USERS_PREFIX),
        "__AUTH_USERS_PREFIX__": json.dumps(API_ADMIN_AUTH_USERS_PREFIX),
        "__CSRF_HEADER__": json.dumps(ADMIN_CSRF_HEADER),
        "__CSRF_VALUE__": json.dumps(ADMIN_CSRF_VALUE),
        "__UNAUTHORIZED__": str(HTTP_UNAUTHORIZED),
        "__NETWORK_ERROR_STATUS__": str(ADMIN_NETWORK_ERROR_STATUS),
        "__HTTP_OK__": str(ADMIN_HTTP_OK),
    }.items():
        script = script.replace(placeholder, value)
    return script


def _stream_script() -> str:
    """Собрать JS-транспорт: доверенные константы, подставляемые как JS-литералы.

    json.dumps для КАЖДОГО значения (C-new ревью): имя события без кавычек —
    ReferenceError в момент первого события; путь без кавычек (`agentStream(/api/ask)`)
    — SyntaxError, скрипт не парсится вовсе.
    """
    substitutions = {
        "__EVENT__": json.dumps(EVENT_AGENT),
        "__UNAVAILABLE__": json.dumps(UPSTREAM_UNAVAILABLE_MESSAGE, ensure_ascii=False),
        "__ASK_PATH__": json.dumps(API_ASK_PATH),
        "__RESUME_PREFIX__": json.dumps(API_RESUME_PREFIX),
    }
    script = _STREAM_SCRIPT_TEMPLATE
    for placeholder, value in substitutions.items():
        script = script.replace(placeholder, value)
    return script


# Разделы правого инспектора (S58/feat-033): ключ → подпись. Значения — статическая
# конфигурация страницы, не данные контракта; «дерево» скрывает левую колонку,
# остальные — свои панели. Выключенный раздел убирается из раскладки
# (`set_visibility`), а не оставляет пустое место.
INSPECTOR_SECTIONS: tuple[tuple[str, str], ...] = (
    ("tree", "Дерево этапов"),
    ("log", "Лог"),
    # BL-083.1: панель показывает answer.usage_notes («Смысл связей»), как и
    # блок в центре; подпись соответствует содержимому (реальный поток полей
    # с ACL — отдельный BL, мини-волна его не заводит)
    ("fields", "Смысл связей"),
    ("decisions", "Решения"),
    ("cost", "Стоимость"),
)

# Блок «Маршруты» дерева (S59): ключ → подпись. Один источник ключей для разметки
# и `_StageTree._set_route` — расхождение ключей не должно проходить молча.
ROUTE_ROWS: tuple[tuple[str, str], ...] = (
    ("escalation", "эскалация → пользователь"),
    ("cycle", "цикл ReAct"),
    ("stop", "аварийный стоп"),
)
ROUTE_ESCALATION, ROUTE_CYCLE, ROUTE_STOP = (key for key, _ in ROUTE_ROWS)

# Акцент прототипа = primary Quasar: кнопка, тумблеры и фокус полей берут тот же
# коричневый, что и токен --accent в CSS (иначе Quasar рисует их синим).
ACCENT_COLOR = "#b45309"

# Короткие бизнес-подписи исхода для чипа карточки ответа (не сырые коды контракта).
OUTCOME_CHIP_LABELS: dict[str, str] = {
    "done": "полные данные",
    "degrade": "доступ ограничен",
    "short_circuit": "данных нет",
    "overflow": "нужно сузить",
    "degraded_out": "нужно сузить",
    "fail": "ошибка",
    "rejected": "нет доступа",
    "budget_stop": "лимит стоимости",
    "clarification": "нужно уточнение",
}

# Иконки узлов (Material, доступны в NiceGUI/Quasar): ближайшие по смыслу
# к lucide-набору прототипа; точка узла остаётся той же, меняется только глиф.
STAGE_ICONS: dict[str, str] = {
    "resolve_access": "shield",
    "clarify": "help_outline",
    "reason": "psychology",
    "act": "build",
    "interpret": "chat",
}

# Общий визуальный язык страниц (`/` и `/admin`): токены light-dark, оболочка
# NiceGUI, топбар, типографика, чипы статусов, ссылки. Без консольных селекторов.
_BASE_STYLE = """
  #ac {
    --bg: light-dark(#f2f0eb, #0f1215);
    --panel: light-dark(#fbfaf7, #161a1f);
    --panel2: light-dark(#f0eee8, #1b2027);
    --ink: light-dark(#1c1e21, #e9e7e2);
    --ink2: light-dark(#5c6066, #979ea7);
    --line: light-dark(#dedad1, #262c33);
    --line2: light-dark(#c9c4b8, #39414a);
    --accent: light-dark(#b45309, #f2a44c);
    --accent-ink: light-dark(#fff7ed, #1b1206);
    --ok: light-dark(#15803d, #4ade80);
    --bad: light-dark(#b91c1c, #f87171);
    --warn: light-dark(#b45309, #fbbf24);
    --soft: light-dark(rgba(180, 83, 9, 0.09), rgba(242, 164, 76, 0.12));
    --mono: ui-monospace, SFMono-Regular, Menlo, Consolas, "Liberation Mono", monospace;
    color-scheme: light dark;
    font-family: -apple-system, "Segoe UI", Roboto, "Helvetica Neue", Arial, sans-serif;
    font-size: 14px;
    line-height: 1.45;
    color: var(--ink);
    background: var(--bg);
    border: 1px solid var(--line2);
    border-radius: 16px;
    overflow: hidden;
    min-width: 0;
  }
  #ac *, #ac *::before, #ac *::after { box-sizing: border-box; }
  #ac [hidden] { display: none !important; }

  /* ---------- top bar ---------- */
  .topbar {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 14px;
    flex-wrap: wrap;
    padding: 10px 16px;
    background: var(--panel);
    border-bottom: 1px solid var(--line);
  }
  .brand { display: flex; align-items: center; gap: 10px; min-width: 0; }
  .brand-mark {
    display: grid;
    place-items: center;
    width: 34px;
    height: 34px;
    flex: none;
    border-radius: 10px;
    border: 1px solid var(--line2);
    background: var(--soft);
    color: var(--accent);
  }
  .brand-title { font-size: 15px; font-weight: 500; letter-spacing: -0.01em; }
  .brand-sub { font-size: 11px; color: var(--ink2); }
  .topbar-meta { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
  .logout { font-size: 12px; color: var(--ink2);
    text-decoration: underline dotted; white-space: nowrap; }

  /* NiceGUI-адаптеры страницы: shell на всю ширину/высоту, без отступов контента. */
  html, body { color-scheme: light dark; }
  body { margin: 0; background: light-dark(#f2f0eb, #0f1215); }
  .nicegui-content { width: 100%; align-items: stretch !important;
    padding: 0 !important; gap: 0 !important; }
  #ac { border: 0; border-radius: 0; min-height: 100vh; width: 100%;
    display: flex; flex-direction: column; }
"""

# Статические стили страницы агента (без подстановки данных). Палитра и каркас —
# по прототипу владельца `.reference/REF-agent-runtime-console.html`: рейлы с фоном,
# дерево на вертикальном спайне с точками состояний, компактные переключатели,
# ответ-карточка, моно-лог. Классы `run-tree`/`run-main`/`run-inspector` — якоря
# раскладки для тестов и `set_visibility` (S58), переименовывать нельзя.
_PAGE_STYLE = (
    _BASE_STYLE
    + """
  /* ---------- console controls (agent page) ---------- */
  .costbar { display: flex; align-items: center; gap: 7px; }
  .cost-label { font-size: 11px; color: var(--ink2); }
  .cost-value { font-family: var(--mono); font-size: 11.5px; }
  .cost-track { width: 56px; height: 4px; border-radius: 99px;
    background: var(--panel2); overflow: hidden; }
  .cost-fill { height: 100%; width: 0; background: var(--accent); transition: width 0.5s ease; }
  .cost-cap { font-size: 11px; color: var(--ink2); font-family: var(--mono); }
  #ac.hide-cost .costbar { display: none; }
  .chip-status {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    padding: 3px 9px;
    border-radius: 99px;
    border: 1px solid var(--line2);
    background: var(--panel2);
    font-size: 11px;
    color: var(--ink2);
    white-space: nowrap;
  }
  .chip-status .dot { width: 6px; height: 6px; border-radius: 50%; background: var(--ink2); }
  .chip-status[data-status="run"] { color: var(--accent); border-color: var(--accent); }
  .chip-status[data-status="run"] .dot { background: var(--accent);
    animation: blink 1.1s ease-in-out infinite; }
  .chip-status[data-status="wait"] { color: var(--warn); border-color: var(--warn); }
  .chip-status[data-status="wait"] .dot { background: var(--warn);
    animation: blink 0.9s ease-in-out infinite; }
  .chip-status[data-status="done"] { color: var(--ok); border-color: var(--ok); }
  .chip-status[data-status="done"] .dot { background: var(--ok); }
  .chip-status[data-status="fail"] { color: var(--bad); border-color: var(--bad); }
  .chip-status[data-status="fail"] .dot { background: var(--bad); }
  @keyframes blink { 0%, 100% { opacity: 1; } 50% { opacity: 0.25; } }
  .btn-icon {
    display: grid;
    place-items: center;
    width: 30px;
    height: 30px;
    border-radius: 8px;
    border: 1px solid var(--line2);
    background: var(--panel);
    color: var(--ink2);
    cursor: pointer;
  }
  .btn-icon:hover { color: var(--ink); border-color: var(--accent); }

  /* ---------- workspace ---------- */
  .workspace { display: grid; grid-template-columns: 300px minmax(0, 1fr) 322px;
    align-items: stretch; }
  #ac.hide-tree .workspace { grid-template-columns: minmax(0, 1fr) 322px; }
  #ac.hide-tree .rail-left { display: none; }
  .rail-left {
    padding: 14px 13px 14px 10px;
    background: var(--panel);
    border-right: 1px solid var(--line);
    min-width: 0;
  }
  .rail-right {
    padding: 14px;
    background: var(--panel);
    border-left: 1px solid var(--line);
    min-width: 0;
  }
  .conversation { padding: 18px 20px 20px; min-width: 0; }

  .panel-head {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 8px;
    font-size: 11px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ink2);
    padding: 0 4px;
  }
  .panel-sub { font-family: var(--mono); font-size: 11px; letter-spacing: 0; text-transform: none; }

  /* ---------- tree ---------- */
  .stages { position: relative; margin-top: 12px; }
  .stages::before {
    content: "";
    position: absolute;
    left: 27px;
    top: 16px;
    bottom: 18px;
    width: 1px;
    background: var(--line);
  }
  .loops { position: absolute; inset: 0; overflow: visible; pointer-events: none; z-index: 0; }
  .loop-path {
    fill: none;
    stroke: var(--accent);
    stroke-width: 1.4;
    stroke-dasharray: 3 3;
    opacity: 0.9;
    animation: dash 1.2s linear infinite;
  }
  @keyframes dash { to { stroke-dashoffset: -12; } }
  .loop-head { fill: none; stroke: var(--accent); stroke-width: 1.4; }
  .stage {
    position: relative;
    z-index: 1;
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    column-gap: 8px;
    padding: 7px 4px 7px 44px;
    border-radius: 9px;
    min-height: 44px;
    transition: background 0.2s ease;
  }
  .stage-dot {
    position: absolute;
    left: 15px;
    top: 8px;
    display: grid;
    place-items: center;
    width: 25px;
    height: 25px;
    border-radius: 50%;
    border: 1px solid var(--line2);
    background: var(--panel);
    color: var(--ink2);
    transition: color 0.2s ease, border-color 0.2s ease, background 0.2s ease;
  }
  .stage[data-state="idle"] { opacity: 0.52; }
  .stage[data-state="active"] { background: linear-gradient(90deg, var(--soft), transparent 78%); }
  .stage[data-state="active"] .stage-dot {
    color: var(--accent);
    border-color: var(--accent);
    background: var(--soft);
  }
  .stage[data-state="active"] .stage-dot::after {
    content: "";
    position: absolute;
    inset: -4px;
    border-radius: 50%;
    border: 1px solid var(--accent);
    animation: ring 1.4s ease-out infinite;
  }
  @keyframes ring {
    0% { transform: scale(0.72); opacity: 0.75; }
    100% { transform: scale(1.55); opacity: 0; }
  }
  .stage[data-state="done"] .stage-dot { color: var(--ok); border-color: var(--ok); }
  .stage[data-state="fail"] .stage-dot { color: var(--bad); border-color: var(--bad); }
  .stage[data-state="fail"] .stage-name { color: var(--bad); }
  .stage[data-state="escalated"] {
    background: var(--soft);
    box-shadow: inset 2px 0 0 var(--accent);
  }
  .stage[data-state="escalated"] .stage-dot { color: var(--accent); border-color: var(--accent); }
  .stage[data-state="retry"] .stage-dot { color: var(--accent);
    border-color: var(--accent); border-style: dashed; }
  .stage-name {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 13px;
    font-weight: 500;
    color: var(--ink);
    min-width: 0;
  }
  .stage-label { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .stage-badge {
    flex: none;
    font-family: var(--mono);
    font-size: 11px;
    padding: 1px 5px;
    border-radius: 4px;
    background: var(--soft);
    color: var(--accent);
    border: 1px solid var(--accent);
  }
  .stage-time { font-family: var(--mono); font-size: 11px;
    color: var(--ink2); white-space: nowrap; }
  .stage-detail {
    grid-column: 1 / -1;
    font-size: 11.5px;
    color: var(--ink2);
    min-height: 14px;
  }
  .stage[data-state="active"] .stage-detail { color: var(--accent); }
  .stage[data-state="fail"] .stage-detail { color: var(--bad); }

  /* ---------- routes ---------- */
  .routes { margin-top: 12px; padding: 10px 4px 0; border-top: 1px solid var(--line); }
  .routes-head {
    font-size: 11px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ink2);
    margin-bottom: 4px;
  }
  .route {
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 4px 0;
    font-size: 11.5px;
    color: var(--ink2);
  }
  .route svg { flex: none; opacity: 0.8; }
  .route span { flex: 1; min-width: 0; overflow: hidden;
    text-overflow: ellipsis; white-space: nowrap; }
  .route b {
    font-family: var(--mono);
    font-size: 11px;
    font-weight: 400;
    min-width: 16px;
    text-align: right;
  }
  .route.on { color: var(--accent); }
  .route.on b { color: var(--accent); }

  /* ---------- conversation ---------- */
  .thread { display: flex; flex-direction: column; gap: 12px; }
  .msg-user {
    align-self: flex-end;
    max-width: 92%;
    padding: 10px 14px;
    border-radius: 14px 14px 4px 14px;
    background: var(--panel2);
    border: 1px solid var(--line);
    font-size: 13.5px;
  }
  .composer { display: flex; gap: 8px; align-items: center; }
  .composer input {
    flex: 1;
    min-width: 0;
    height: 38px;
    padding: 0 12px;
    border-radius: 10px;
    border: 1px solid var(--line2);
    background: var(--panel);
    color: var(--ink);
    font: inherit;
    font-size: 13px;
  }
  .composer input:focus { outline: 2px solid var(--accent); outline-offset: -1px; }
  .btn-ask {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    height: 38px;
    padding: 0 15px;
    border-radius: 10px;
    border: 1px solid var(--accent);
    background: var(--accent);
    color: var(--accent-ink);
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    white-space: nowrap;
  }
  .btn-ask:hover { filter: brightness(1.05); }
  .runline {
    display: flex;
    justify-content: space-between;
    gap: 10px;
    font-size: 11.5px;
    color: var(--ink2);
    padding: 0 2px;
  }
  .elapsed { font-family: var(--mono); white-space: nowrap; }

  .clarify {
    border: 1px solid var(--line2);
    border-left: 3px solid var(--accent);
    background: var(--soft);
    border-radius: 12px;
    padding: 12px 14px;
    display: flex;
    flex-direction: column;
    gap: 9px;
  }
  .clarify-tag {
    display: flex;
    align-items: center;
    gap: 6px;
    font-size: 11px;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--accent);
  }
  .clarify p { margin: 0; font-size: 13.5px; }
  .clarify-actions { display: flex; flex-wrap: wrap; gap: 8px; }
  .opt {
    padding: 7px 12px;
    border-radius: 8px;
    border: 1px solid var(--line2);
    background: var(--panel);
    color: var(--ink);
    font: inherit;
    font-size: 12.5px;
    cursor: pointer;
  }
  .opt:hover { border-color: var(--accent); color: var(--accent); }
  .opt.primary { background: var(--accent); color: var(--accent-ink); border-color: var(--accent); }
  .clarify-hint { font-size: 11px; color: var(--ink2); }

  .answer {
    border: 1px solid var(--line);
    background: var(--panel);
    border-radius: 14px;
    padding: 15px 17px 13px;
  }
  .answer-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    margin-bottom: 8px;
  }
  .answer-label {
    font-size: 11px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ink2);
  }
  .answer-text { font-size: 14.5px; line-height: 1.55; margin: 0 0 10px; }
  .answer-meta {
    display: flex;
    flex-wrap: wrap;
    gap: 12px;
    font-family: var(--mono);
    font-size: 11px;
    color: var(--ink2);
    padding-bottom: 4px;
  }
  .block { border-top: 1px solid var(--line); }
  .block summary {
    padding: 8px 0 6px;
    font-size: 12px;
    color: var(--ink2);
    cursor: pointer;
    user-select: none;
  }
  .block summary:hover { color: var(--ink); }
  .block summary::marker { color: var(--accent); }
  .block pre {
    margin: 0 0 8px;
    padding: 10px 12px;
    border-radius: 8px;
    background: var(--panel2);
    border: 1px solid var(--line);
    font-family: var(--mono);
    font-size: 11.5px;
    line-height: 1.5;
    white-space: pre-wrap;
    word-break: break-word;
    overflow-wrap: anywhere;
  }
  .block ul { margin: 0 0 8px; padding-left: 18px; font-size: 12.5px; }
  .block li { margin: 2px 0; }
  .answer-foot {
    display: flex;
    justify-content: space-between;
    gap: 10px;
    flex-wrap: wrap;
    border-top: 1px solid var(--line);
    margin-top: 4px;
    padding-top: 8px;
    font-size: 11.5px;
    color: var(--ink2);
  }
  .answer-foot .cost-final { font-family: var(--mono); color: var(--ink); }
  #ac.hide-cost .cost-inline { display: none; }

  /* ---------- inspector ---------- */
  .switches { margin-top: 10px; }
  .switch {
    display: flex;
    align-items: center;
    gap: 9px;
    padding: 4px 2px;
    cursor: pointer;
    user-select: none;
    font-size: 12.5px;
  }
  .switch.master { font-weight: 500; }
  .switch input { position: absolute; opacity: 0; width: 0; height: 0; }
  .track {
    position: relative;
    flex: none;
    width: 30px;
    height: 17px;
    border-radius: 99px;
    border: 1px solid var(--line2);
    background: var(--panel2);
    transition: background 0.15s ease, border-color 0.15s ease;
  }
  .thumb {
    position: absolute;
    top: 2px;
    left: 2px;
    width: 11px;
    height: 11px;
    border-radius: 50%;
    background: var(--ink2);
    transition: transform 0.15s ease, background 0.15s ease;
  }
  .switch input:checked + .track { background: var(--accent); border-color: var(--accent); }
  .switch input:checked + .track .thumb { transform: translateX(13px);
    background: var(--accent-ink); }
  .switch input:focus-visible + .track { outline: 2px solid var(--accent); outline-offset: 2px; }
  .sw-label { min-width: 0; }
  .switches hr { border: 0; border-top: 1px solid var(--line); margin: 8px 0; }

  .panel { margin-top: 12px; padding-top: 11px; border-top: 1px solid var(--line); }
  .mini-head {
    display: flex;
    align-items: center;
    gap: 7px;
    font-size: 11px;
    letter-spacing: 0.07em;
    text-transform: uppercase;
    color: var(--ink2);
  }
  .mini-head svg { opacity: 0.85; }
  .mini-count { margin-left: auto; font-family: var(--mono); font-size: 11px; letter-spacing: 0; }

  .log { margin-top: 8px; display: flex; flex-direction: column; gap: 3px; }
  .log-line {
    display: flex;
    gap: 7px;
    font-family: var(--mono);
    font-size: 11px;
    line-height: 1.4;
    min-width: 0;
  }
  .log-time { flex: none; color: var(--ink2); opacity: 0.75; min-width: 32px; }
  .log-txt { flex: 1; min-width: 0; overflow: hidden;
    text-overflow: ellipsis; white-space: nowrap; }
  .log-line.info .log-txt { color: var(--ink2); }
  .log-line.warn .log-txt { color: var(--warn); }
  .log-line.error .log-txt { color: var(--bad); }
  .log-line.ok .log-txt { color: var(--ok); }

  .fields { margin-top: 6px; }
  .field {
    display: flex;
    align-items: baseline;
    justify-content: space-between;
    gap: 10px;
    padding: 2.5px 0;
    font-size: 11.5px;
  }
  .field code { font-family: var(--mono); font-size: 11px; color: var(--ink); }
  .field span { color: var(--ink2); text-align: right; min-width: 0; }

  .decisions { margin-top: 4px; }
  .decision {
    border-left: 2px solid var(--line2);
    padding: 5px 0 5px 9px;
    margin-top: 7px;
  }
  .decision.warn { border-left-color: var(--accent); }
  .decision.bad { border-left-color: var(--bad); }
  .decision.ok { border-left-color: var(--ok); }
  .d-stage {
    font-size: 11px;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--ink2);
  }
  .decision p { margin: 2px 0 0; font-size: 11.5px; line-height: 1.45; }

  @media (max-width: 1120px) {
    .workspace { grid-template-columns: minmax(0, 1fr); }
    #ac.hide-tree .workspace { grid-template-columns: minmax(0, 1fr); }
    .rail-left { order: 2; border-right: 0; border-top: 1px solid var(--line); }
    .conversation { order: 1; }
    .rail-right { order: 3; border-left: 0; border-top: 1px solid var(--line); }
    .stages { max-width: 420px; }
  }
  @media (max-width: 560px) {
    .topbar { padding: 10px 12px; }
    .conversation { padding: 14px 12px 16px; }
    .composer { flex-wrap: wrap; }
    .composer input { flex-basis: 100%; }
    .composer .btn-ask { width: 100%; justify-content: center; }
    .stage-time { display: none; }
  }
  @media (prefers-reduced-motion: reduce) {
    #ac *, #ac *::before, #ac *::after { animation: none !important; transition: none !important; }
  }

/* --- NiceGUI adapters (S59): каркас 1:1 из прототипа, контролы — Quasar. --- */
#ac .workspace { width: 100%; flex: 1; }
#ac .q-toggle { font-size: 28px; min-height: 0; padding: 2px 0; }
#ac .q-toggle__inner { font-size: 28px; }
#ac .q-toggle__label { font-size: 12.5px; color: var(--ink); margin-left: 9px; }
#ac .q-toggle__track { opacity: 1 !important; background: var(--panel2) !important;
  border: 1px solid var(--line2); }
#ac .q-toggle__inner--truthy .q-toggle__track { background: var(--accent) !important;
  border-color: var(--accent); }
#ac .q-toggle__thumb { color: var(--accent-ink) !important; }
#ac .switch-master .q-toggle__label { font-weight: 500; }
#ac .switch-sep { border: 0; border-top: 1px solid var(--line); margin: 8px 0; width: 100%; }
#ac .composer .q-field { flex: 1; min-width: 0; }
#ac .composer input { border: 0 !important; border-radius: 0 !important;
  height: auto !important; padding: 0 !important; background: transparent !important;
  box-shadow: none !important; }
#ac .composer .q-field__control { height: 38px; border-radius: 10px; background: var(--panel); }
#ac .composer .q-field--outlined .q-field__control:before { border-color: var(--line2); }
#ac .btn-ask { display: inline-flex; align-items: center; justify-content: center;
  min-height: 38px; height: 38px; padding: 0 15px !important;
  background: var(--accent) !important; color: var(--accent-ink) !important;
  border-radius: 10px !important; }
#ac .btn-ask .q-btn__content { display: flex; align-items: center;
  justify-content: center; line-height: 1; }
#ac .btn-ask .q-focus-helper, #ac .btn-ask .q-ripple,
#ac .btn-ask .q-icon { display: none !important; }
#ac .btn-ask::before, #ac .btn-ask::after,
#ac .btn-ask *::before, #ac .btn-ask *::after { content: none !important;
  display: none !important; }
#ac .btn-ask, #ac .btn-ask * { border: 0 !important; box-shadow: none !important;
  background-image: none !important; text-decoration: none !important; }
#ac .btn-ask:focus, #ac .btn-ask:focus-visible { outline: none !important; }
#ac .rail-left, #ac .rail-right { display: flex; flex-direction: column; }
#ac .inspector-body { display: flex; flex-direction: column; gap: 2px;
  align-items: stretch; }
#ac .mini-head { width: 100%; }
#ac .mini-count { margin-left: auto; font-family: var(--mono); font-size: 11px;
  letter-spacing: 0; color: var(--ink2); }
#ac .log { width: 100%; }
#ac .log-line { width: 100%; }
#ac .log-txt { min-width: 0; }
#ac .route-label { flex: 1; min-width: 0; overflow: hidden;
  text-overflow: ellipsis; white-space: nowrap; }
#ac .route-count { font-family: var(--mono); font-size: 11px; min-width: 16px;
  text-align: right; }
#ac .inspector-line { font-size: 11.5px; }
#ac .inspector-line.font-mono { font-family: var(--mono); white-space: nowrap;
  overflow: hidden; text-overflow: ellipsis; }
#ac .inspector-empty { color: var(--ink2); font-size: 11.5px; }
#ac .stage-row { cursor: default; }
#ac .retry-arc { position: absolute; inset: 0; width: 100%; height: 100%;
  overflow: visible; pointer-events: none; z-index: 0; }
#ac .retry-path { fill: none; stroke: var(--accent); stroke-width: 1.4;
  stroke-dasharray: 3 3; opacity: 0.9; animation: dash 1.2s linear infinite; }
#ac .retry-head { fill: none; stroke: var(--accent); stroke-width: 1.4; }
"""
)

# Стили страницы `/admin` (S11033): тот же визуальный язык, что и `/` (base-токены,
# топбар, типографика), плюс админ-раскладка: боковая навигация по разделам,
# таблицы с действиями, плотные формы. Селекторы — только под `#ac`.
_ADMIN_STYLE = (
    _BASE_STYLE
    + """
  #ac .admin-status {
    padding: 11px 18px;
    color: var(--ink2);
    font-size: 12.5px;
    border-bottom: 1px solid var(--line);
    background: var(--panel);
  }
  #ac .admin-layout {
    display: grid;
    grid-template-columns: 220px minmax(0, 1fr);
    align-items: stretch;
    flex: 1;
    min-width: 0;
  }
  #ac .admin-nav {
    display: flex;
    flex-direction: column;
    gap: 2px;
    padding: 14px 10px;
    background: var(--panel);
    border-right: 1px solid var(--line);
    min-width: 0;
  }
  #ac .admin-nav-title {
    font-size: 11px;
    letter-spacing: 0.08em;
    text-transform: uppercase;
    color: var(--ink2);
    padding: 2px 8px 8px;
  }
  #ac .q-btn.admin-nav-btn {
    width: 100%;
    justify-content: flex-start;
    text-align: left;
    min-height: 34px;
    padding: 6px 10px;
    border-radius: 8px;
    color: var(--ink2) !important;
    font-size: 13px;
    font-weight: 400;
    letter-spacing: 0;
    text-transform: none;
    background: transparent !important;
    box-shadow: none !important;
  }
  #ac .q-btn.admin-nav-btn:hover {
    color: var(--ink) !important;
    background: var(--panel2) !important;
  }
  #ac .q-btn.admin-nav-btn.active {
    color: var(--accent) !important;
    background: var(--soft) !important;
    box-shadow: inset 2px 0 0 var(--accent) !important;
  }
  #ac .admin-content {
    display: flex;
    flex-direction: column;
    gap: 14px;
    padding: 18px 20px 26px;
    min-width: 0;
  }
  #ac .admin-panel { display: flex; flex-direction: column; gap: 12px; min-width: 0; }
  #ac .admin-section-title {
    font-size: 18px;
    font-weight: 600;
    letter-spacing: -0.01em;
    margin: 0;
  }
  #ac .admin-panel-head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 12px;
    flex-wrap: wrap;
  }
  #ac .admin-panel-head-main {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    min-width: 0;
  }
  #ac .admin-group {
    display: flex;
    flex-direction: column;
    gap: 10px;
    padding: 12px 14px;
    border: 1px solid var(--line);
    border-radius: 12px;
    background: var(--panel);
    min-width: 0;
  }
  #ac .admin-group-title { font-size: 12px; font-weight: 500; color: var(--ink); margin: 0; }
  #ac .admin-group-hint { font-size: 11px; color: var(--ink2); }
  #ac .admin-warning { font-size: 11.5px; color: var(--warn); }
  #ac .admin-message { min-height: 18px; font-size: 12.5px; color: var(--ink2); }
  #ac .admin-checkbox .q-checkbox__label { font-size: 12.5px; color: var(--ink); }
  #ac .admin-form-grid {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(180px, 1fr));
    gap: 10px 12px;
    align-items: start;
  }
  #ac .admin-form-row {
    display: flex;
    flex-wrap: wrap;
    gap: 8px;
    align-items: flex-end;
  }
  #ac .admin-form-actions { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  #ac .q-btn.admin-btn {
    min-height: 30px;
    padding: 0 11px !important;
    border-radius: 8px;
    border: 1px solid var(--line2);
    background: var(--panel) !important;
    color: var(--ink) !important;
    font-size: 12.5px;
    font-weight: 500;
    letter-spacing: 0;
    text-transform: none;
    box-shadow: none !important;
    white-space: nowrap;
  }
  #ac .q-btn.admin-btn:hover { border-color: var(--accent); color: var(--accent) !important; }
  #ac .q-btn.admin-btn.primary {
    background: var(--accent) !important;
    border-color: var(--accent);
    color: var(--accent-ink) !important;
  }
  #ac .q-btn.admin-btn.primary:hover {
    filter: brightness(1.05);
    color: var(--accent-ink) !important;
  }
  #ac .q-btn.admin-btn.danger { color: var(--bad) !important; border-color: var(--bad); }
  #ac .q-btn.admin-btn.danger:hover { background: var(--bad) !important; color: #fff !important; }
  #ac .q-btn.admin-btn .q-focus-helper, #ac .q-btn.admin-btn .q-ripple { display: none !important; }
  #ac .admin-field { min-width: 150px; }
  #ac .admin-field .q-field__control {
    height: 34px;
    min-height: 34px;
    border-radius: 8px;
    background: var(--panel);
  }
  #ac .admin-field.q-field--outlined .q-field__control:before { border-color: var(--line2); }
  #ac .admin-field.q-field--outlined.q-field--highlighted .q-field__control:after {
    border-color: var(--accent);
  }
  #ac .admin-field .q-field__native, #ac .admin-field .q-field__input,
  #ac .admin-field .q-field__prefix, #ac .admin-field .q-field__suffix {
    font-size: 12.5px;
    color: var(--ink);
  }
  #ac .admin-field .q-field__label { font-size: 12px; color: var(--ink2); }
  #ac .admin-field.q-field--dense .q-field__control { padding: 0 10px; }
  #ac .admin-field.q-field--dense .q-field__native { padding-top: 0; padding-bottom: 0; }
  #ac .admin-table-wrap {
    width: 100%;
    overflow-x: auto;
    border: 1px solid var(--line);
    border-radius: 12px;
    background: var(--panel);
  }
  #ac .admin-table {
    width: 100%;
    border-collapse: collapse;
    font-size: 12.5px;
    line-height: 1.4;
  }
  #ac .admin-table th {
    text-align: left;
    font-size: 10.5px;
    font-weight: 500;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--ink2);
    padding: 9px 12px;
    border-bottom: 1px solid var(--line2);
    background: var(--panel2);
    white-space: nowrap;
  }
  #ac .admin-table td {
    padding: 9px 12px;
    border-bottom: 1px solid var(--line);
    vertical-align: top;
    color: var(--ink);
    min-width: 0;
  }
  #ac .admin-table tbody tr:last-child td { border-bottom: 0; }
  #ac .admin-table tr.admin-row-details td { padding-top: 0; border-top: 0; }
  #ac .admin-table tbody tr:hover > td { background: var(--panel2); }
  #ac .admin-table tbody tr.admin-row-details:hover > td { background: transparent; }
  #ac .admin-cell-stack {
    display: flex;
    flex-direction: column;
    gap: 4px;
    align-items: flex-start;
    min-width: 0;
  }
  #ac .admin-cell-actions { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  #ac .admin-strong { font-weight: 500; overflow-wrap: anywhere; }
  #ac .admin-nowrap { white-space: nowrap; overflow-wrap: normal; }
  #ac .admin-mono { font-family: var(--mono); font-size: 11.5px; overflow-wrap: anywhere; }
  #ac .admin-muted { color: var(--ink2); font-size: 11.5px; overflow-wrap: anywhere; }
  #ac .admin-empty { color: var(--ink2); font-size: 12.5px; padding: 6px 2px; }
  #ac .admin-badge {
    display: inline-flex;
    align-items: center;
    padding: 2px 8px;
    border-radius: 99px;
    border: 1px solid var(--line2);
    background: var(--panel2);
    color: var(--ink2);
    font-size: 11px;
    white-space: nowrap;
  }
  #ac .admin-badge.ok { color: var(--ok); border-color: var(--ok); }
  #ac .admin-badge.warn { color: var(--warn); border-color: var(--warn); }
  #ac .admin-badge.bad { color: var(--bad); border-color: var(--bad); }
  #ac .admin-badge.accent { color: var(--accent); border-color: var(--accent); }
  #ac .admin-details summary {
    cursor: pointer;
    list-style: none;
    color: var(--ink2);
    font-size: 11.5px;
    user-select: none;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  #ac .admin-details summary::-webkit-details-marker { display: none; }
  #ac .admin-details summary::before { content: "\\25B8"; color: var(--accent); }
  #ac .admin-details[open] summary::before { content: "\\25BE"; }
  #ac .admin-details summary:hover { color: var(--ink); }
  #ac .admin-details-body {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(220px, 1fr));
    gap: 5px 16px;
    padding: 8px 0 2px;
  }
  #ac .admin-details-line { font-size: 11.5px; color: var(--ink2); overflow-wrap: anywhere; }
  #ac .admin-users, #ac .admin-permissions, #ac .admin-catalog,
  #ac .admin-refresh-jobs, #ac .admin-relationships, #ac .admin-proposals {
    width: 100%;
    gap: 0;
    align-items: stretch;
  }
  @media (max-width: 860px) {
    #ac .admin-layout { grid-template-columns: minmax(0, 1fr); }
    #ac .admin-nav {
      flex-direction: row;
      align-items: center;
      gap: 4px;
      overflow-x: auto;
      border-right: 0;
      border-bottom: 1px solid var(--line);
      padding: 8px 10px;
    }
    #ac .admin-nav-title { display: none; }
    #ac .q-btn.admin-nav-btn {
      width: auto;
      height: 30px;
      min-height: 30px;
      white-space: nowrap;
      padding: 0 10px;
      align-self: center;
    }
    #ac .q-btn.admin-nav-btn.active { box-shadow: inset 0 -2px 0 var(--accent) !important; }
    #ac .admin-content { padding: 14px 12px 22px; }
  }
"""
)

# Дуга цикла ReAct `act → reason`: статический скрипт (без данных)
# считает координаты строк и рисует SVG-путь справа от дерева. Перерисовка — на
# resize и по вызову из Python после каждого обновления дерева; DOM-данные
# контракта здесь не участвуют (только id строк-констант).
_RETRY_ARC_SCRIPT = """
(function () {
  var SVG_NS = 'http://www.w3.org/2000/svg';
  var HOST_ID = 'run-tree';
  var FROM_ID = 'stage-act';
  var TO_ID = 'stage-reason';
  var DOT_X = 15;
  var OUT_X = 5;
  var HEAD = 6;
  // Повторная отрисовка после первой раскладки NiceGUI (шрифты/ширины).
  var INITIAL_DELAYS_MS = [50, 300, 900, 1800];
  function element(svg, cls) {
    var node = svg.getElementsByClassName(cls)[0];
    if (!node) {
      node = document.createElementNS(SVG_NS, 'path');
      node.setAttribute('class', cls);
      svg.appendChild(node);
    }
    return node;
  }
  function drawRetryArc() {
    var host = document.getElementById(HOST_ID);
    var from = document.getElementById(FROM_ID);
    var to = document.getElementById(TO_ID);
    if (!host || !from || !to) { return; }
    var box = host.getBoundingClientRect();
    if (!box.height) { return; }
    var svg = document.getElementById('retry-arc');
    if (!svg) {
      svg = document.createElementNS(SVG_NS, 'svg');
      svg.setAttribute('id', 'retry-arc');
      svg.setAttribute('class', 'retry-arc');
      svg.setAttribute('aria-hidden', 'true');
      host.appendChild(svg);
    }
    var a = from.getBoundingClientRect();
    var b = to.getBoundingClientRect();
    var y1 = a.top - box.top + a.height / 2;
    var y2 = b.top - box.top + b.height / 2;
    element(svg, 'retry-path').setAttribute(
      'd',
      'M ' + DOT_X + ' ' + y1 +
      ' C ' + OUT_X + ' ' + y1 + ', ' + OUT_X + ' ' + y2 + ', ' + DOT_X + ' ' + y2
    );
    element(svg, 'retry-head').setAttribute(
      'd',
      'M ' + (DOT_X - HEAD) + ' ' + (y2 - 4) + ' L ' + DOT_X + ' ' + y2 +
      ' L ' + (DOT_X - HEAD) + ' ' + (y2 + 4)
    );
  }
  window.__drawRetryArc = drawRetryArc;
  INITIAL_DELAYS_MS.forEach(function (delay) { setTimeout(drawRetryArc, delay); });
  window.addEventListener('resize', drawRetryArc);
})();
"""


def create_app(*, runtime: FrontendRuntime | None = None) -> FastAPI:
    """Собрать приложение; `runtime=None` — production-сборка из Settings.

    Один процесс — одно приложение: NiceGUI монтируется в него глобально
    (`ui.run_with`), страницы регистрируются один раз (R5).
    """
    active = runtime or FrontendRuntime.build()

    app = FastAPI(
        title="Text-to-SQL Agent Frontend",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
    )
    app.state.runtime = active
    # Страницы NiceGUI читают рантайм из своего app (mount "/" — это core.app).
    nicegui_app.state.runtime = active

    @app.exception_handler(RequestValidationError)
    async def _on_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
        return JSONResponse(
            status_code=422,
            content={"code": "validation_error", "message": VALIDATION_MESSAGE},
        )

    @app.exception_handler(StarletteHTTPException)
    async def _on_http_error(request: Request, exc: StarletteHTTPException) -> JSONResponse:
        """Тела отказов — фиксированные, без англ. detail FastAPI.

        Битый UTF-8 в теле FastAPI превращает в `HTTPException(400)` с английским
        текстом («There was an error parsing the body») — наружу он не идёт.
        """
        if exc.status_code == 400:
            message, code = VALIDATION_MESSAGE, "validation_error"
        elif exc.status_code in {404, 405}:
            message, code = NOT_FOUND_MESSAGE, "not_found"
        else:
            message, code = INTERNAL_ERROR_MESSAGE, "internal_error"
        return JSONResponse(
            status_code=exc.status_code,
            content={"code": code, "message": message},
            headers=exc.headers,
        )

    @app.exception_handler(Exception)
    async def _on_unhandled(request: Request, exc: Exception) -> JSONResponse:
        _LOGGER.exception("frontend: необработанная ошибка на %s", request.url.path)
        return JSONResponse(
            status_code=500,
            content={"code": "internal_error", "message": INTERNAL_ERROR_MESSAGE},
        )

    @app.middleware("http")
    async def _settings_session(request: Request, call_next: Any) -> Response:
        """auth-режим (S58, ruling Q3): ленивая сессия настроек для `/`.

        Cookie `frontend_session` ставится при наличии identity (`auth_token`):
        в сессии живут только переключатели страницы, токен не сохраняется.
        В dev-режиме сессию создаёт сам вход (`/auth/dev`) — здесь ничего.
        """
        runtime: FrontendRuntime = request.app.state.runtime
        sid: str | None = None
        if (
            runtime.login_mode == LOGIN_MODE_AUTH
            and request.method == "GET"
            and request.url.path == "/"
            and _auth_cookie(request)
            and runtime.sessions.get(request.cookies.get(COOKIE_SESSION)) is None
        ):
            sid = runtime.sessions.create(user_id="", token="")
            # Страница этого запроса читает sid из state: cookie приедет с ответом.
            request.state.frontend_settings_sid = sid
        response = await call_next(request)
        if sid is not None:
            response.set_cookie(
                COOKIE_SESSION,
                sid,
                max_age=runtime.settings.frontend_session_ttl_s,
                path=COOKIE_PATH,
                httponly=True,
                samesite="lax",
                secure=runtime.settings.frontend_cookie_secure,
            )
        return response

    # --- вход (R3) ---

    @app.get("/auth/dev")
    async def dev_login(request: Request, user: str = "") -> Response:
        """Dev-вход: выбранный из списка пользователь → серверная сессия.

        GET осознанно: это dev-режим на loopback (R3); сервис auth (S53) придёт
        POST-формой с паролем. Пользователя по умолчанию нет — без `user` отказ.
        """
        host_runtime = _runtime(request)
        if host_runtime.login_mode != LOGIN_MODE_DEV:
            return RedirectResponse("/login?error=mode", status_code=303)
        sid = host_runtime.create_dev_session(user)
        if sid is None:
            return RedirectResponse("/login?error=user", status_code=303)
        response = RedirectResponse("/", status_code=303)
        response.set_cookie(
            COOKIE_SESSION,
            sid,
            max_age=host_runtime.settings.frontend_session_ttl_s,
            path=COOKIE_PATH,
            httponly=True,
            samesite="lax",
            # Одна cookie — один механизм флага (S58): настройка Settings, а не
            # производная от bind-хоста (иначе dev и auth ставят флаг по-разному).
            secure=host_runtime.settings.frontend_cookie_secure,
        )
        return response

    @app.get("/auth/logout")
    async def logout(request: Request) -> Response:
        runtime = _runtime(request)
        runtime.revoke_session(request.cookies.get(COOKIE_SESSION))
        response = RedirectResponse("/login", status_code=303)
        response.delete_cookie(COOKIE_SESSION, path=COOKIE_PATH)
        # Режим auth (S53): cookie токена тоже снимается — иначе «Выйти» не выходит.
        response.delete_cookie(runtime.settings.auth_cookie_name, path=COOKIE_PATH)
        return response

    # --- страницы NiceGUI (после маршрутов: mount "/" не должен их проглотить) ---

    _register_pages()
    ui.run_with(
        app,
        mount_path="/",
        title="Агент-аналитик",
        show_welcome_message=False,
    )
    return app


def _register_pages() -> None:
    """Страницы регистрируются на глобальном core.app — один раз на процесс (R5)."""
    if getattr(_register_pages, "_done", False):
        return
    _register_pages._done = True  # type: ignore[attr-defined]

    @ui.page("/login")
    def login_page(request: Request) -> Any:
        ui.add_head_html(f"<script>{_stream_script()}</script>")
        host_runtime = _runtime(request)
        if host_runtime.login_mode == LOGIN_MODE_AUTH:
            # Форма входа сервиса auth (S54): нативный POST form-encoded через
            # дверь (Envoy → /auth/login); auth ставит cookie auth_token и
            # редиректит на `/`. Разметка — элементами NiceGUI (XSS-граница:
            # никаких ui.html/динамической разметки для данных контракта).
            with ui.card().classes("mx-auto mt-24"):
                ui.label("Вход").classes("text-2xl")
                if request.query_params.get("error") == "invalid":
                    ui.label("Неверный логин или пароль").classes("text-negative")
                with ui.element("form").props("method=post action=/auth/login"):
                    ui.element("input").props(
                        "name=username type=text placeholder=Логин autocomplete=username required"
                    ).classes("w-full p-2 border rounded")
                    ui.element("input").props(
                        "name=password type=password placeholder=Пароль "
                        "autocomplete=current-password required"
                    ).classes("w-full p-2 border rounded mt-2")
                    ui.button("Войти").props("type=submit").classes("mt-4")
            return None
        if host_runtime.session_user(_session_id(request)) is not None:
            return RedirectResponse("/", status_code=303)
        with ui.card().classes("mx-auto mt-24"):
            ui.label("Вход").classes("text-2xl")
            if request.query_params.get("error") in {"user", "mode"}:
                ui.label("Пользователь не найден или режим входа недоступен").classes(
                    "text-negative"
                )
            users = host_runtime.dev_users
            if not users:
                ui.label("Вход недоступен: dev-токены не настроены (AGENT_DEV_TOKENS пуст).")
                return None
            ui.label("Выберите пользователя (режим dev):")
            for user in users:
                ui.link(user, f"/auth/dev?user={quote(user)}")
        return None

    @ui.page("/")
    def agent_page(request: Request) -> Any:
        ui.add_head_html(f"<script>{_stream_script()}</script>")
        ui.add_head_html(f"<style>{_PAGE_STYLE}</style>")
        ui.add_head_html(f"<script>{_RETRY_ARC_SCRIPT}</script>")
        host_runtime = _runtime(request)
        sid = _session_id(request) or getattr(request.state, "frontend_settings_sid", None)
        if host_runtime.identity_token(session_id=sid, auth_cookie=_auth_cookie(request)) is None:
            return RedirectResponse("/login", status_code=303)
        _build_agent_ui(
            host_runtime,
            user=host_runtime.session_user(sid) or "пользователь",
            session_id=sid,
            settings=host_runtime.sessions.settings_for(sid),
        )
        return None

    @ui.page("/admin")
    def admin_page(request: Request) -> Any:
        """Каркас админки (S11025/ADR-015): вход — как у `/`, доступ — по API."""
        host_runtime = _runtime(request)
        sid = _session_id(request) or getattr(request.state, "frontend_settings_sid", None)
        if host_runtime.identity_token(session_id=sid, auth_cookie=_auth_cookie(request)) is None:
            return RedirectResponse("/login", status_code=303)
        _build_admin_ui()
        return None


def _build_agent_ui(
    runtime: FrontendRuntime,
    *,
    user: str,
    session_id: str | None = None,
    settings: dict[str, bool] | None = None,
) -> None:
    """Страница агента: дерево этапов слева, ответ в центре, инспектор справа.

    Рендер — текстом (XSS-граница): метки, состояния и тайминги идут текстовыми
    свойствами NiceGUI; HTML — только статические стили и скрипт дуги.
    Переключатели читаются из серверной сессии и пишутся в неё по изменению
    (S58): настройки переживают перезагрузку в пределах TTL сессии.
    """
    saved = settings or {}

    def enabled(key: str) -> bool:
        return bool(saved.get(key, True))

    ui.colors(primary=ACCENT_COLOR)
    with ui.element("div").props("id=ac") as shell:
        with ui.element("header").classes("topbar"):
            with ui.element("div").classes("brand"):
                with ui.element("span").classes("brand-mark"):
                    ui.icon("insights")
                with ui.element("div"):
                    ui.label("Агент-аналитик данных").classes("brand-title")
                    ui.label("Text-to-SQL · живая схема прогона").classes("brand-sub")
            with ui.element("div").classes("topbar-meta"):
                with ui.element("div").classes("costbar"):
                    ui.label("стоимость").classes("cost-label")
                    cost_label = ui.label("0,0000 ₽").classes("cost-value")
                chip = ui.element("span").classes("chip-status")
                chip.props("data-status=idle aria-live=polite")
                with chip:
                    ui.element("span").classes("dot")
                    status = ui.label("ожидание")
                ui.link(f"Выйти ({user})", "/auth/logout").classes("logout")
        with ui.element("div").classes("workspace"):
            tree_col = ui.element("aside").classes("rail-left run-tree")
            with tree_col:
                with ui.element("div").classes("panel-head"):
                    ui.label("Двигатель прогона")
                    tree_counter = ui.label(f"0 / {len(STAGE_ORDER)}").classes("panel-sub")
                with ui.element("div").classes("stages run-tree-rows") as tree_rows:
                    tree_rows.props("id=run-tree")
                    rows: dict[str, _StageRowUi] = {}
                    for node in STAGE_ORDER:
                        rows[node] = _create_stage_row(node)
                with ui.element("div").classes("routes"):
                    ui.label("Маршруты").classes("routes-head")
                    route_rows: dict[str, _RouteRow] = {}
                    for route_key, route_label in ROUTE_ROWS:
                        route_rows[route_key] = _create_route_row(route_label)
            with ui.element("main").classes("conversation run-main"):
                with ui.element("div").classes("thread"):
                    bubble = ui.label("").classes("msg-user")
                    bubble.set_visibility(False)
                    with ui.element("div").classes("composer"):
                        question = ui.input(placeholder="Вопрос агенту")
                        question.props("outlined dense")
                        send = ui.button("Спросить").props("unelevated no-caps").classes("btn-ask")
                    with ui.element("div").classes("runline"):
                        run_status = ui.label("ожидание")
                        elapsed = ui.label("0,0 с").classes("elapsed")
                    clarify = ui.column().classes("clarify w-full gap-2")
                    clarify.props("aria-live=polite")
                    clarify.set_visibility(False)
                    result = ui.column().classes("answer w-full gap-0")
                    result.props("aria-live=polite")
                    result.set_visibility(False)
            with ui.element("aside").classes("rail-right run-inspector"):
                ui.label("Отображение").classes("panel-head")
                full_mode = (
                    ui.switch(
                        "Полный режим",
                        value=all(enabled(key) for key, _ in INSPECTOR_SECTIONS),
                    )
                    .classes("switch-master")
                    .props("dense")
                )
                ui.element("hr").classes("switch-sep")
                inspector_switches: dict[str, Any] = {}
                for key, title in INSPECTOR_SECTIONS:
                    inspector_switches[key] = ui.switch(title, value=enabled(key)).props("dense")
                panel_bodies: dict[str, Any] = {}
                panel_counts: dict[str, Any] = {}
                panels: dict[str, Any] = {}
                for key, title in INSPECTOR_SECTIONS:
                    if key == "tree":
                        continue
                    panel = ui.column().classes("panel w-full gap-0")
                    with panel:
                        with ui.element("div").classes("mini-head"):
                            ui.label(title)
                            panel_counts[key] = ui.label("0").classes("mini-count")
                        body = ui.column().classes("inspector-body w-full")
                        with body:
                            ui.label("—").classes("inspector-empty")
                    panels[key] = panel
                    panel_bodies[key] = body

    def persist(key: str, value: bool) -> None:
        if session_id:
            runtime.sessions.set_setting(session_id, key, value)

    def apply_section(key: str, visible: bool) -> None:
        target = tree_col if key == "tree" else panels[key]
        target.set_visibility(visible)
        if key == "tree":
            shell.classes(add="hide-tree") if not visible else shell.classes(remove="hide-tree")
        if key == "cost":
            cost_label.set_visibility(visible)
            shell.classes(add="hide-cost") if not visible else shell.classes(remove="hide-cost")

    # Защита от обратной связи: full_mode — индикатор «все включены», его
    # программное обновление не должно каскадом гасить/включать все разделы.
    syncing = {"busy": False}

    def toggle(key: str, value: bool) -> None:
        apply_section(key, value)
        persist(key, value)
        if not syncing["busy"]:
            syncing["busy"] = True
            try:
                full_mode.set_value(all(sw.value for sw in inspector_switches.values()))
            finally:
                syncing["busy"] = False

    def apply_all(value: bool) -> None:
        # set_value меняет значение каждого switch → его обработчик сам скроет
        # панель и запишет настройку; повторное значение события не порождает.
        if syncing["busy"]:
            return
        for switch in inspector_switches.values():
            switch.set_value(value)

    for key, switch in inspector_switches.items():
        switch.on_value_change(lambda event, k=key: toggle(k, bool(event.value)))
    full_mode.on_value_change(lambda event: apply_all(bool(event.value)))
    for key, _ in INSPECTOR_SECTIONS:
        apply_section(key, enabled(key))

    tree = _StageTree(
        rows=rows,
        container=tree_rows,
        counter=tree_counter,
        route_counts=route_rows,
    )
    panels_ui = _Panels(bodies=panel_bodies, counts=panel_counts)
    page = _PageUi(
        status=status,
        result=result,
        clarify=clarify,
        send=send,
        tree=tree,
        panels=panels_ui,
        cost_label=cost_label,
        chip=chip,
        runline=run_status,
        elapsed=elapsed,
    )
    client = ui.context.client
    # Слушатель — на layout ЭТОГО клиента (C1 ревью): `ui.on` вне клиентского
    # контекста (startup/import) цепляется к фантомному script-клиенту, и события
    # браузера до Python не доходят. Регистрация в контексте страницы — одна на
    # клиента; реконнект тот же клиент — слушатель переживает обрыв.
    ui.on(EVENT_AGENT, _on_agent_event)
    _PAGE_UI[client.id] = page
    # on_delete (финальный teardown), не on_disconnect: disconnect срабатывает и
    # при кратком обрыве с реконнектом — запись исчезла бы, а билдер не повторится.
    client.on_delete(lambda: _PAGE_UI.pop(client.id, None))

    def submit() -> None:
        text = (question.value or "").strip()
        if not text:
            status.set_text("Введите вопрос")
            return
        bubble.set_text(text)
        bubble.set_visibility(True)
        question.set_value("")
        page.start_run()
        ui.run_javascript(f"askAgent({json.dumps(text, ensure_ascii=True)})")

    send.on_click(submit)


@dataclass(slots=True)
class _StageRowUi:
    """Строка дерева: элемент строки, тайминг, деталь и бейдж повтора."""

    row: Any
    timing: Any
    detail: Any
    badge: Any


def _create_stage_row(node: str) -> _StageRowUi:
    with (
        ui.element("div")
        .classes("stage stage-row state-idle")
        .props(f"id=stage-{node} data-state={STAGE_IDLE}") as row
    ):
        with ui.element("span").classes("stage-dot"):
            ui.icon(STAGE_ICONS.get(node, "circle"), size="13px")
        with ui.element("span").classes("stage-name"):
            ui.label(stage_text(node)).classes("stage-label")
            badge = ui.label("").classes("stage-badge")
            badge.set_visibility(False)
        timing = ui.label("").classes("stage-time")
        detail = ui.label("").classes("stage-detail")
    return _StageRowUi(row=row, timing=timing, detail=detail, badge=badge)


@dataclass(slots=True)
class _RouteRow:
    """Строка «Маршрутов»: контейнер (класс `on`) и счётчик."""

    row: Any
    count: Any


def _create_route_row(label: str) -> _RouteRow:
    """Строка блока «Маршруты»: подпись и счётчик."""
    with ui.row().classes("route w-full") as row:
        ui.label(label).classes("route-label")
        count = ui.label("0").classes("route-count")
    return _RouteRow(row=row, count=count)


def _step_line(step: dict[str, Any]) -> str:
    """Строка журнала прогона: бизнес-этап и коды кадра, без сырых данных."""
    node = step.get("node")
    if not isinstance(node, str) or not node:
        cost = step.get("cost_rub")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            return f"стоимость +{float(cost):.4f} ₽"
        return ""
    parts = [stage_text(node)]
    phase = step.get("phase")
    if phase == "enter":
        parts.append("вход")
    elif phase == "exit":
        parts.append("выход")
    verdict = step.get("verdict")
    if isinstance(verdict, str) and verdict:
        parts.append(verdict)
    duration = step.get("duration_ms")
    if isinstance(duration, int):
        parts.append(duration_text(duration / 1000))
    return " · ".join(parts)


@dataclass(slots=True)
class _StageTree:
    """Дерево этапов клиента: визиты, тайминги, состояния строк.

    Данных контракта не хранит — только имена узлов из кадров `step` и время.
    Неизвестный узел получает строку «как есть»: карта не теряет визит.
    """

    rows: dict[str, _StageRowUi]
    container: Any
    clock: Callable[[], float] = time.monotonic
    visits: list[str] = field(default_factory=list)
    entered: dict[str, float] = field(default_factory=dict)
    active: str | None = None
    failed: str | None = None
    escalated: str | None = None
    # Факты панелей инспектора (Task 3): только белый список кадра `step`.
    decisions: list[tuple[str, str]] = field(default_factory=list)
    log_lines: list[str] = field(default_factory=list)
    cost_rub: float = 0.0
    run_started: float | None = None
    # Шапка дерева и блок «Маршруты» (S59): счётчик выполненных узлов и
    # счётчики маршрутов — те же факты визитов, не данные контракта.
    counter: Any | None = None
    route_counts: dict[str, _RouteRow] = field(default_factory=dict)
    escalations: int = 0
    stops: int = 0
    # attempt из solve.step (M1/SQL-повторы) — число циклов ReAct: максимум
    # по узлам; кадр-факт несёт счётчик повторов, не сырую историю визитов.
    attempts: dict[str, int] = field(default_factory=dict)

    def apply_step(self, step: dict[str, Any]) -> None:
        """Кадр `step` → строки дерева, тайминги, детали и факты панелей."""
        node = step.get("node")
        phase = step.get("phase")
        if isinstance(node, str) and node and phase == "enter":
            self.enter(node)
        elif isinstance(node, str) and node and phase == "exit":
            self._exit(node, step)
        elif isinstance(node, str) and node:
            # Кадр-факт вердикта: узел уже в дереве, обновляем деталь/решения.
            self._row(node)
            verdict = step.get("verdict")
            if isinstance(verdict, str) and verdict:
                self.rows[node].detail.set_text(verdict)
                self.decisions.append((node, verdict))
            self._apply_attempt(node, step)
            self._render()
        self._remember(step)

    def enter(self, node: str) -> None:
        """Содержательный узел вошёл: закрыть предыдущий, отметить новый."""
        now = self.clock()
        if self.active is not None:
            self._stop(self.active, now)
        self.failed = None
        if node == self.escalated:
            self.escalated = None  # пауза снята резюмом — узел снова в работе
        self.visits.append(node)
        self.entered[node] = now
        self.active = node
        self._row(node)
        self._render()

    def finish(self, *, failed: bool = False) -> None:
        """Терминальный кадр: закрыть визит; провал — отметка `fail`.

        К терминалу последний узел обычно уже закрыт кадром `exit`: строку
        провала помечаем по последнему визиту (иначе `fail`/`rejected`/
        `budget_stop`/`clarification` не оставляли бы следа в дереве).
        """
        now = self.clock()
        node: str | None = None
        if self.active is not None:
            node = self.active
            self._stop(node, now)
        elif self.visits:
            node = self.visits[-1]
        if failed and node is not None:
            self.failed = node
            self.stops = 1
        self.active = None
        self._render()

    def reset(self) -> None:
        """Новый прогон: карта снова пустая (неизвестные строки удаляются)."""
        for node in list(self.rows):
            if node not in STAGE_ORDER:
                self.rows.pop(node).row.delete()
        self.visits.clear()
        self.entered.clear()
        self.active = None
        self.failed = None
        self.escalated = None
        self.decisions.clear()
        self.log_lines.clear()
        self.cost_rub = 0.0
        self.run_started = None
        self.escalations = 0
        self.stops = 0
        self.attempts.clear()
        for row in self.rows.values():
            row.row.classes(replace="stage stage-row state-idle")
            row.row.props(f"data-state={STAGE_IDLE}")
            row.timing.set_text("")
            row.detail.set_text("")
            row.badge.set_text("")
            row.badge.set_visibility(False)
        self._render()

    def _exit(self, node: str, step: dict[str, Any]) -> None:
        """Выход узла: тайминг из duration_ms, исход; paused — не «done»."""
        row = self._row(node)
        if self.active == node:
            self._stop(node, self.clock())
            self.active = None
        duration = step.get("duration_ms")
        if isinstance(duration, int) and duration >= 0:
            row.timing.set_text(duration_text(duration / 1000))
        verdict = step.get("verdict")
        extras: list[str] = []
        if isinstance(verdict, str) and verdict and verdict != "ok":
            extras.append(verdict)
        self._apply_attempt(node, step)
        if extras:
            current = row.detail.text
            row.detail.set_text(" · ".join([current, *extras]) if current else " · ".join(extras))
        if verdict == "paused":
            self.escalated = node  # пауза clarify — единственная эскалация канона
            self.escalations += 1
        elif verdict == "error":
            self.failed = node
            self.stops = 1
        self._render()

    def _apply_attempt(self, node: str, step: dict[str, Any]) -> None:
        """Повтор шага ReAct из solve.step: бейдж «повтор N» и счётчик цикла."""
        attempt = step.get("attempt")
        if isinstance(attempt, int) and attempt > 0:
            self.attempts[node] = max(self.attempts.get(node, 0), attempt)
            row = self._row(node)
            row.badge.set_text(f"повтор {attempt}")
            row.badge.set_visibility(True)

    def _remember(self, step: dict[str, Any]) -> None:
        """Накопить факты панелей: стоимость и журнал (белый список кадра)."""
        cost = step.get("cost_rub")
        if isinstance(cost, (int, float)) and not isinstance(cost, bool):
            self.cost_rub += float(cost)
        line = _step_line(step)
        if line:
            if self.run_started is None:
                self.run_started = self.clock()
            self.log_lines.append(f"{self._stamp()}	{line}")

    def elapsed_s(self) -> float:
        """Секунды прогона для строки состояния (0, если ещё не стартовал)."""
        if self.run_started is None:
            return 0.0
        return self.clock() - self.run_started

    def _stamp(self) -> str:
        """Секунды от старта прогона — колонка времени журнала (как в макете)."""
        elapsed = self.clock() - (self.run_started or self.clock())
        return f"{elapsed:4.1f}".replace(".", ",")

    def _row(self, node: str) -> _StageRowUi:
        row = self.rows.get(node)
        if row is None:
            with self.container:
                row = _create_stage_row(node)
            self.rows[node] = row
        return row

    def _stop(self, node: str, now: float) -> None:
        started = self.entered.pop(node, now)
        self.rows[node].timing.set_text(duration_text(now - started))

    def _render(self) -> None:
        stages = stage_rows(
            self.visits,
            active=self.active,
            failed=self.failed,
            escalated=self.escalated,
        )
        for stage in stages:
            row = self.rows.get(stage.node)
            if row is not None:
                row.row.classes(replace=f"stage stage-row state-{stage.state}")
                row.row.props(f"data-state={stage.state}")
        done = sum(1 for stage in stages if stage.state in {STAGE_DONE, STAGE_RETRY})
        if self.counter is not None:
            self.counter.set_text(f"{done} / {len(stages)}")
        self._set_route(ROUTE_ESCALATION, self.escalations)
        self._set_route(ROUTE_CYCLE, self._cycle_count())
        self._set_route(ROUTE_STOP, self.stops)
        self._redraw_arc()

    def _cycle_count(self) -> int:
        """Циклы ReAct = максимальный attempt (M1/SQL-повтор) из solve.step.

        Кадр-факт solve.step несёт route (retry/continue/finish) и счётчик
        повторов; маршрут показывает число повторов, не сырую историю визитов.
        """
        return max(self.attempts.values(), default=0)

    def _set_route(self, key: str, value: int) -> None:
        route = self.route_counts.get(key)
        if route is None:
            return
        route.count.set_text(str(value))
        if value:
            route.row.classes(add="on")
        else:
            route.row.classes(remove="on")

    def _redraw_arc(self) -> None:
        # Геометрия строк могла сдвинуться (появился узел) — дуга перерисовывается
        # статическим скриптом страницы; данные контракта в вызов не попадают.
        ui.run_javascript("window.__drawRetryArc && window.__drawRetryArc()")


def _decision_lines(decisions: list[tuple[str, str]], outcome: str | None) -> list[str]:
    """Решения узлов (коды вердиктов) и итоговый исход прогона."""
    lines = [f"{stage_text(node)}: {verdict}" for node, verdict in decisions]
    if outcome:
        lines.append(f"Исход: {outcome}")
    return lines


def _cost_lines(cost: float) -> list[str]:
    return [f"Накоплено: {cost:.4f} ₽"] if cost else []


@dataclass(slots=True)
class _Panels:
    """Панели правого инспектора: только факты кадра `step` и контракта ответа.

    Пустая панель показывает «—» и остаётся в раскладке: место панели
    предсказуемо, скрывает её только переключатель раздела.
    """

    bodies: dict[str, Any]
    counts: dict[str, Any] = field(default_factory=dict)
    # 12 строк — обозримый хвост журнала: панель читается без прокрутки.
    max_log_lines: int = 12

    def refresh(self, tree: _StageTree, *, outcome: str | None = None) -> None:
        self._fill_log(tree.log_lines)
        self._fill("decisions", _decision_lines(tree.decisions, outcome))
        self._fill("cost", _cost_lines(tree.cost_rub))

    def _empty(self, body: Any) -> None:
        with body:
            ui.label("—").classes("inspector-empty")

    def _count(self, key: str, value: int) -> None:
        label = self.counts.get(key)
        if label is not None:
            label.set_text(str(value))

    def _fill_log(self, lines: list[str]) -> None:
        """Журнал как в макете: секунда от старта, отступ, обрезаемый текст."""
        body = self.bodies.get("log")
        if body is None:
            return
        body.clear()
        self._count("log", len(lines))
        lines = lines[-self.max_log_lines :]
        if not lines:
            self._empty(body)
            return
        with body:
            with ui.element("div").classes("log"):
                for raw in lines:
                    stamp, _, text = raw.partition("	")
                    with ui.element("div").classes("log-line info"):
                        ui.label(stamp).classes("log-time")
                        ui.label(text).classes("log-txt")

    def reset(self, tree: _StageTree) -> None:
        """Новый прогон: все панели (включая «Смысл связей») — снова пустые."""
        self.refresh(tree)
        self._fill("fields", [])

    def show_result(
        self,
        tree: _StageTree,
        answer: dict[str, Any] | None,
        *,
        outcome: str | None = None,
    ) -> None:
        """Итог: обновить факты и «Смысл связей» — смысл рёбер плана из контракта."""
        self.refresh(tree, outcome=outcome)
        notes = [
            line.strip()
            for line in (answer or {}).get("usage_notes") or []
            if isinstance(line, str) and line.strip()
        ]
        self._fill("fields", notes)

    def _fill(self, key: str, lines: list[str]) -> None:
        body = self.bodies.get(key)
        if body is None:
            return
        body.clear()
        self._count(key, len(lines))
        with body:
            if not lines:
                ui.label("—").classes("inspector-empty")
                return
            for line in lines:
                ui.label(line).classes("inspector-line")


@dataclass(slots=True)
class _PageUi:
    """Элементы страницы одного клиента: события приходят с его client id."""

    status: Any
    result: Any
    clarify: Any
    send: Any
    tree: _StageTree
    panels: _Panels
    cost_label: Any
    chip: Any | None = None
    runline: Any | None = None
    elapsed: Any | None = None

    def start_run(self) -> None:
        self.result.clear()
        self.result.set_visibility(False)
        self.clarify.clear()
        self.clarify.set_visibility(False)
        self.tree.reset()
        self.panels.reset(self.tree)
        self.cost_label.set_text("0,0000 ₽")
        self.send.set_enabled(False)
        self._state("Выполняется", "Запрос отправлен — ждём этапы прогона…", "run")
        self._tick()

    def _state(self, chip_text: str, detail: str = "", chip_state: str | None = None) -> None:
        """Короткий текст в чипе топбара, подробности — в строке прогона."""
        self.status.set_text(chip_text)
        if self.runline is not None:
            self.runline.set_text(detail)
        if chip_state is not None:
            self._set_chip(chip_state)

    def _tick(self) -> None:
        if self.elapsed is not None:
            self.elapsed.set_text(f"{self.tree.elapsed_s():.1f} с".replace(".", ","))

    def _set_chip(self, state: str) -> None:
        if self.chip is not None:
            self.chip.props(f"data-status={state}")

    def _show_cost(self) -> None:
        cost = self.tree.cost_rub
        value = f"{cost:.4f}".replace(".", ",") if cost else "0,0000"
        self.cost_label.set_text(f"{value} ₽")

    def handle(self, event: dict[str, Any]) -> None:
        event_type = str(event.get("type") or "")
        payload = event.get("payload")
        payload = payload if isinstance(payload, dict) else {}
        if event_type == "status":
            node = str(payload.get("node") or "")
            if node:
                self._state("Выполняется", stage_text(node), "run")
                self._tick()
        elif event_type == "step":
            # Дерево питается только `step` (ruling Q5): `status` остался
            # строкой прогресса и контрактом прежних клиентов.
            self.tree.apply_step(payload)
            self.panels.refresh(self.tree)
            self._show_cost()
            self._tick()
        elif event_type == "clarify":
            self.show_clarify(payload)
        elif event_type == "result":
            self.show_result(payload)
        elif event_type == "error":
            self.show_error(payload)
        else:
            self.status.set_text("Неизвестное событие прогона")

    def show_clarify(self, payload: dict[str, Any]) -> None:
        """Форма уточнения → resume ТОГО ЖЕ прогона (thread_id из события)."""
        thread_id = str(payload.get("thread_id") or "")
        self.send.set_enabled(True)
        self._state("Нужен ответ", "Нужно уточнение — ответьте на вопрос ниже", "wait")
        self.clarify.clear()
        self.clarify.set_visibility(True)
        with self.clarify:
            ui.label("эскалация · нужен ответ").classes("clarify-tag")
            ui.label(str(payload.get("question") or "")).classes("text-lg whitespace-pre-wrap")
            answer = ui.input("Ответ").props("outlined").classes("w-full")
            submit = ui.button("Ответить")

            def resume() -> None:
                text = (answer.value or "").strip()
                if not text or not thread_id:
                    return
                submit.set_enabled(False)
                self.resume_run(thread_id, text)

            submit.on_click(resume)

    def resume_run(self, thread_id: str, text: str) -> None:
        """Ответ на уточнение: тот же прогон, короткий чип + подробность в runline."""
        self._state("Выполняется", "Ответ отправлен — ждём продолжение прогона…", "run")
        self._tick()
        ui.run_javascript(
            f"resumeAgent({json.dumps(thread_id, ensure_ascii=True)}, "
            f"{json.dumps(text, ensure_ascii=True)})"
        )

    def show_result(self, payload: dict[str, Any]) -> None:
        """Терминальный контракт: ответ, SQL, допущения, флаги, стоимость."""
        outcome = payload.get("outcome")
        failed = isinstance(outcome, str) and outcome in FAILED_OUTCOMES
        self.tree.finish(failed=failed)
        self.send.set_enabled(True)
        if failed:
            self._state("Ошибка", "Прогон завершён с отказом", "fail")
        else:
            done = outcome == "done"
            self._state("Готово", "Прогон завершён", "done" if done else "wait")
        self._tick()
        self.clarify.clear()
        self.clarify.set_visibility(False)
        self.result.clear()
        self.result.set_visibility(True)
        answer = payload.get("answer")
        answer = answer if isinstance(answer, dict) else None
        error = payload.get("error")
        error = error if isinstance(error, dict) else None
        chip_state = "fail" if failed else ("done" if outcome == "done" else "wait")
        with self.result:
            with ui.element("div").classes("answer-head"):
                ui.label("Ответ").classes("answer-label")
                with ui.element("span").classes("chip-status").props(f"data-status={chip_state}"):
                    ui.element("span").classes("dot")
                    ui.label(OUTCOME_CHIP_LABELS.get(str(outcome), str(outcome or "результат")))
            text = outcome_text(payload.get("outcome"), answer, error)
            if text:
                ui.label(text).classes("answer-text")
            for block in answer_blocks(answer):
                with ui.expansion(block.title).classes("block w-full"):
                    text_class = "whitespace-pre-wrap"
                    if block.kind == "sql":
                        text_class += " font-mono"
                    ui.label(block.text).classes(text_class)
            flags = flags_text(answer)
            if flags:
                ui.label(f"Флаги: {flags}").classes("answer-meta")
            with ui.element("div").classes("answer-foot"):
                with ui.element("span").classes("cost-inline"):
                    ui.label(cost_text(answer) or "стоимость прогона").classes("cost-final")
        # Панели и стоимость: итог из контракта ответа, иначе — накопленное.
        self.panels.show_result(
            self.tree,
            answer,
            outcome=str(outcome) if isinstance(outcome, str) else None,
        )
        raw_cost = (answer or {}).get("cost_rub")
        if isinstance(raw_cost, (int, float)) and not isinstance(raw_cost, bool):
            self.cost_label.set_text(f"{float(raw_cost):.4f}".replace(".", ",") + " ₽")
        else:
            self._show_cost()

    def show_error(self, payload: dict[str, Any]) -> None:
        """Отказ границы (401/422/429/503/502): текст API — уже бизнес-формулировка."""
        self.tree.finish(failed=True)
        self.panels.refresh(self.tree)
        self._show_cost()
        self.send.set_enabled(True)
        self._state("Ошибка", "Запрос не выполнен", "fail")
        self.clarify.clear()
        self.clarify.set_visibility(False)
        self.result.clear()
        self.result.set_visibility(True)
        message = payload.get("message")
        with self.result:
            ui.label(str(message) if message else UPSTREAM_UNAVAILABLE_MESSAGE).classes(
                "text-negative"
            )


@dataclass(slots=True)
class _AdminUi:
    """Экран `/admin` одного клиента: статус, пользователи и матрица прав."""

    status: Any
    sections: Any
    message: Any = None
    users_box: Any = None
    create_user: Any = None
    create_password: Any = None
    users: list[dict[str, Any]] = field(default_factory=list)
    roles: list[str] = field(default_factory=list)
    user_roles: dict[str, list[str] | None] = field(default_factory=dict)
    user_role_selects: list[Any] = field(default_factory=list)
    permissions_message: Any = None
    permissions_roles_label: Any = None
    permissions_box: Any = None
    permission_role: Any = None
    permission_table: Any = None
    permission_columns: Any = None
    permissions: list[dict[str, Any]] = field(default_factory=list)
    catalog_message: Any = None
    catalog_badge: Any = None
    schema_details: Any = None
    catalog_box: Any = None
    catalog_table: Any = None
    catalog_display_name: Any = None
    catalog_description: Any = None
    catalog_aliases: Any = None
    refresh_message: Any = None
    refresh_box: Any = None
    catalog_tables: list[dict[str, Any]] = field(default_factory=list)
    schema_status: dict[str, Any] | None = None
    refresh_jobs: list[dict[str, Any]] = field(default_factory=list)
    relationship_message: Any = None
    relationship_refresh_status: Any = None
    relationships_box: Any = None
    relationship_filter_status: Any = None
    relationship_filter_table: Any = None
    relationship_filter_domain: Any = None
    relationship_edge_id: Any = None
    relationship_new_edge_id: Any = None
    relationship_left_table: Any = None
    relationship_left_columns: Any = None
    relationship_right_table: Any = None
    relationship_right_columns: Any = None
    relationship_join_operator: Any = None
    relationship_join_type: Any = None
    relationship_cardinality: Any = None
    relationship_fanout_guard: Any = None
    relationship_mandatory_predicates: Any = None
    relationship_temporal: Any = None
    relationship_meaning: Any = None
    relationship_intent_tags: Any = None
    relationship_usage_notes: Any = None
    relationship_weight: Any = None
    relationship_domain: Any = None
    relationship_owner: Any = None
    relationship_replaced_by: Any = None
    relationship_save_button: Any = None
    relationships: list[dict[str, Any]] = field(default_factory=list)
    relationship_editing_edge_id: str | None = None
    relationship_editing_status: str | None = None
    proposals_message: Any = None
    proposals_box: Any = None
    proposals: list[dict[str, Any]] = field(default_factory=list)
    panels: dict[str, Any] = field(default_factory=dict)
    section_buttons: list[tuple[str, Any]] = field(default_factory=list)
    active_section: str = ADMIN_SECTIONS[0]

    def show_section(self, name: str) -> None:
        """Переключить видимый раздел админки (клиентская навигация)."""
        if name not in self.panels:
            return
        self.active_section = name
        for key, panel in self.panels.items():
            panel.set_visibility(key == name)
        for key, button in self.section_buttons:
            if key == name:
                button.classes(add="active")
                button.props(add="aria-current=page")
            else:
                button.classes(remove="active")
                button.props(remove="aria-current")

    def show_forbidden(self) -> None:
        self.status.set_text(ADMIN_FORBIDDEN_MESSAGE)
        self.status.set_visibility(True)
        self.sections.set_visibility(False)

    def show_unavailable(self) -> None:
        self.status.set_text(ADMIN_UNAVAILABLE_MESSAGE)
        self.status.set_visibility(True)
        self.sections.set_visibility(False)

    def show_admin(self) -> None:
        self.status.set_visibility(False)
        self.sections.set_visibility(True)
        if self.panels:
            self.show_section(self.active_section)
        self.set_message(ADMIN_LOADING_MESSAGE)
        self.set_permissions_message(ADMIN_LOADING_MESSAGE)
        self.set_catalog_message(ADMIN_LOADING_MESSAGE)
        self.set_relationship_message(ADMIN_LOADING_MESSAGE)
        self.set_proposals_message(ADMIN_LOADING_MESSAGE)

    def set_message(self, text: str) -> None:
        if self.message is None:
            return
        self.message.set_text(text)
        self.message.set_visibility(bool(text))

    def set_permissions_message(self, text: str) -> None:
        if self.permissions_message is None:
            return
        self.permissions_message.set_text(text)
        self.permissions_message.set_visibility(bool(text))

    def set_catalog_message(self, text: str) -> None:
        if self.catalog_message is None:
            return
        self.catalog_message.set_text(text)
        self.catalog_message.set_visibility(bool(text))

    def set_refresh_message(self, text: str) -> None:
        if self.refresh_message is None:
            return
        self.refresh_message.set_text(text)
        self.refresh_message.set_visibility(bool(text))

    def set_relationship_message(self, text: str) -> None:
        if self.relationship_message is None:
            return
        self.relationship_message.set_text(text)
        self.relationship_message.set_visibility(bool(text))

    def set_proposals_message(self, text: str) -> None:
        if self.proposals_message is None:
            return
        self.proposals_message.set_text(text)
        self.proposals_message.set_visibility(bool(text))

    def handle_result(self, payload: dict[str, Any]) -> str | None:
        """Обработать результат fetch из браузера; вернуть JS-команду обновления."""
        kind = payload.get("kind")
        status = payload.get("status")
        data = payload.get("data")
        user_id = payload.get("user_id") if isinstance(payload.get("user_id"), str) else None
        if kind == "users":
            if (
                status == ADMIN_HTTP_OK
                and isinstance(data, dict)
                and isinstance(data.get("users"), list)
            ):
                self.users = _normalize_admin_users(data["users"])
                self.user_roles = {
                    user["user_id"]: self.user_roles.get(user["user_id"]) for user in self.users
                }
                self._rebuild_users()
                self._clear_loading_message()
            else:
                self.set_message(_admin_error_message(data, ADMIN_USERS_LOAD_ERROR_MESSAGE, status))
            return None
        if kind == "roles":
            if (
                status == ADMIN_HTTP_OK
                and isinstance(data, dict)
                and isinstance(data.get("roles"), list)
            ):
                self.roles = sorted(
                    {str(role) for role in data["roles"] if isinstance(role, str) and role}
                )
                self._update_permissions_roles_label()
                self._refresh_user_role_selects()
                self._clear_loading_message()
            else:
                self.set_message(_admin_error_message(data, ADMIN_ROLES_LOAD_ERROR_MESSAGE, status))
            return None
        if kind == "permissions":
            if (
                status == ADMIN_HTTP_OK
                and isinstance(data, dict)
                and isinstance(data.get("permissions"), list)
            ):
                self.permissions = _normalize_admin_permissions(data["permissions"])
                self._rebuild_permissions()
                self._clear_permissions_loading_message()
            else:
                self.set_permissions_message(
                    _admin_error_message(data, ADMIN_PERMISSIONS_LOAD_ERROR_MESSAGE, status)
                )
            return None
        if kind == "user_roles":
            if (
                status == ADMIN_HTTP_OK
                and user_id is not None
                and isinstance(data, dict)
                and isinstance(data.get("roles"), list)
            ):
                self.user_roles[user_id] = [
                    str(role) for role in data["roles"] if isinstance(role, str)
                ]
                self._rebuild_users()
            elif status != ADMIN_HTTP_OK:
                self.set_message(_admin_error_message(data, ADMIN_OPERATION_ERROR_MESSAGE, status))
            return None

        if kind in {"permission_save", "permission_delete"}:
            if isinstance(status, int) and 200 <= status < 300:
                self.set_permissions_message(
                    ADMIN_PERMISSION_SAVED_MESSAGE
                    if kind == "permission_save"
                    else ADMIN_PERMISSION_DELETED_MESSAGE
                )
            else:
                self.set_permissions_message(
                    _admin_error_message(data, ADMIN_OPERATION_ERROR_MESSAGE, status)
                )
            return "adminLoadRoles(); adminLoadPermissions()"

        if kind == "catalog":
            if (
                status == ADMIN_HTTP_OK
                and isinstance(data, dict)
                and isinstance(data.get("tables"), list)
            ):
                self.catalog_tables = _normalize_catalog_tables(data["tables"])
                self._rebuild_catalog()
                self._clear_catalog_loading_message()
            else:
                self.set_catalog_message(
                    _admin_error_message(data, ADMIN_CATALOG_LOAD_ERROR_MESSAGE, status)
                )
            return None
        if kind == "schema_status":
            if status == ADMIN_HTTP_OK and isinstance(data, dict):
                self.schema_status = _normalize_schema_status(data)
                self._update_schema_badge()
                self._rebuild_refresh()
                self._clear_catalog_loading_message()
            else:
                self.set_catalog_message(
                    _admin_error_message(data, ADMIN_SCHEMA_LOAD_ERROR_MESSAGE, status)
                )
            return None
        if kind == "refresh_jobs":
            if (
                status == ADMIN_HTTP_OK
                and isinstance(data, dict)
                and isinstance(data.get("jobs"), list)
            ):
                self.refresh_jobs = _normalize_refresh_jobs(data["jobs"])
                self._rebuild_refresh()
                if self._has_running_refresh():
                    return "adminPollRefresh()"
            else:
                self.set_refresh_message(
                    _admin_error_message(data, ADMIN_REFRESH_LOAD_ERROR_MESSAGE, status)
                )
            return None
        if kind in {"catalog_save", "catalog_add", "catalog_delete"}:
            if isinstance(status, int) and 200 <= status < 300:
                message = {
                    "catalog_save": ADMIN_CATALOG_SAVED_MESSAGE,
                    "catalog_add": ADMIN_CATALOG_ADDED_MESSAGE,
                    "catalog_delete": ADMIN_CATALOG_DELETED_MESSAGE,
                }[kind]
                self.set_catalog_message(message)
            else:
                self.set_catalog_message(
                    _admin_error_message(data, ADMIN_OPERATION_ERROR_MESSAGE, status)
                )
            return "adminLoadCatalog(); adminLoadSchemaStatus(); adminLoadRefreshJobs()"
        if kind == "refresh_start":
            if isinstance(status, int) and 200 <= status < 300:
                self.set_refresh_message(ADMIN_CATALOG_REFRESH_STARTED_MESSAGE)
                return "adminLoadRefreshJobs(); adminLoadSchemaStatus(); adminPollRefresh()"
            if status == 409:
                self.set_refresh_message(
                    _admin_error_message(data, ADMIN_CATALOG_REFRESH_RUNNING_MESSAGE, status)
                )
                return "adminLoadRefreshJobs(); adminPollRefresh()"
            self.set_refresh_message(
                _admin_error_message(data, ADMIN_OPERATION_ERROR_MESSAGE, status)
            )
            return "adminLoadRefreshJobs()"
        if kind == "relationships":
            if (
                status == ADMIN_HTTP_OK
                and isinstance(data, dict)
                and isinstance(data.get("relationships"), list)
            ):
                self.relationships = _normalize_relationships(data["relationships"])
                self._rebuild_relationships()
                self._update_relationship_refresh_status()
                self._clear_relationship_loading_message()
            else:
                self.set_relationship_message(
                    _admin_error_message(data, ADMIN_RELATIONSHIPS_LOAD_ERROR_MESSAGE, status)
                )
            return None
        if kind == "proposals":
            if (
                status == ADMIN_HTTP_OK
                and isinstance(data, dict)
                and isinstance(data.get("proposals"), list)
            ):
                self.proposals = _normalize_proposals(data["proposals"])
                self._rebuild_proposals()
                self._clear_proposals_loading_message()
            else:
                self.set_proposals_message(
                    _admin_error_message(data, ADMIN_PROPOSALS_LOAD_ERROR_MESSAGE, status)
                )
            return None
        if kind in {
            "relationship_create",
            "relationship_update",
            "relationship_activate",
            "relationship_deprecate",
        }:
            filters = self._relationship_filters()
            if isinstance(status, int) and 200 <= status < 300:
                self._reset_relationship_form()
                self.set_relationship_message(_relationship_success_message(kind, data))
                return _relationship_reload_command(data, filters)
            self.set_relationship_message(
                _admin_error_message(data, ADMIN_OPERATION_ERROR_MESSAGE, status)
            )
            return _relationship_reload_call(filters)
        if kind == "proposal_dismiss":
            if isinstance(status, int) and 200 <= status < 300:
                self.set_proposals_message(ADMIN_PROPOSALS_DISMISSED_MESSAGE)
            else:
                self.set_proposals_message(
                    _admin_error_message(data, ADMIN_OPERATION_ERROR_MESSAGE, status)
                )
            return "adminLoadProposals()"

        # Мутации (create_user/reset_password/activate/assign/unassign/deactivate).
        if isinstance(status, int) and 200 <= status < 300:
            if kind == "create_user":
                self.set_message(ADMIN_USER_CREATED_MESSAGE)
                self._clear_password_inputs()
            elif kind == "reset_password":
                self.set_message(ADMIN_PASSWORD_RESET_MESSAGE)
            elif kind == "deactivate":
                self.set_message(ADMIN_DEACTIVATED_MESSAGE)
            elif kind == "activate":
                self.set_message(ADMIN_ACTIVATED_MESSAGE)
            else:
                self.set_message(ADMIN_OPERATION_OK_MESSAGE)
            return "adminLoadData()"
        self.set_message(_admin_error_message(data, ADMIN_OPERATION_ERROR_MESSAGE, status))
        return "adminLoadData()"

    def _clear_loading_message(self) -> None:
        if (
            self.message is not None
            and getattr(self.message, "text", None) == ADMIN_LOADING_MESSAGE
        ):
            self.set_message("")

    def _clear_permissions_loading_message(self) -> None:
        if (
            self.permissions_message is not None
            and getattr(self.permissions_message, "text", None) == ADMIN_LOADING_MESSAGE
        ):
            self.set_permissions_message("")

    def _clear_password_inputs(self) -> None:
        if self.create_password is not None and hasattr(self.create_password, "set_value"):
            self.create_password.set_value("")

    def _create_user(self) -> None:
        user_id = (self.create_user.value or "").strip() if self.create_user is not None else ""
        password = self.create_password.value or "" if self.create_password is not None else ""
        if not user_id or not password:
            self.set_message(ADMIN_FIELDS_REQUIRED_MESSAGE)
            return
        _admin_run_js("adminCreateUser", user_id, password)

    def _reset_password(self, user_id: str, password_input: Any) -> None:
        password = password_input.value or ""
        if not password:
            self.set_message(ADMIN_PASSWORD_REQUIRED_MESSAGE)
            return
        _admin_run_js("adminResetPassword", user_id, password)

    def _assign_role(self, user_id: str, role_select: Any) -> None:
        role = role_select.value
        if not role:
            self.set_message(ADMIN_ROLE_REQUIRED_MESSAGE)
            return
        _admin_run_js("adminAssignRole", user_id, role)

    def _unassign_role(self, user_id: str, role_select: Any) -> None:
        role = role_select.value
        if not role:
            self.set_message(ADMIN_ROLE_REQUIRED_MESSAGE)
            return
        _admin_run_js("adminUnassignRole", user_id, role)

    def _deactivate_user(self, user_id: str) -> None:
        target = next((user for user in self.users if user["user_id"] == user_id), None)
        if (
            target is not None
            and target.get("is_admin")
            and target.get("is_active")
            and sum(1 for user in self.users if user.get("is_admin") and user.get("is_active")) <= 1
        ):
            # Фаза 1 (снятие ролей) не должна выполняться для последнего админа:
            # шаг 2 вернёт 409 last_admin, а роли уже были бы удалены.
            self.set_message(ADMIN_LAST_ADMIN_BLOCKED_MESSAGE)
            return
        _admin_run_js("adminDeactivateUser", user_id)

    def _activate_user(self, user_id: str) -> None:
        _admin_run_js("adminSetActive", user_id, True)

    def _update_permissions_roles_label(self) -> None:
        if self.permission_role is not None and hasattr(self.permission_role, "set_options"):
            self.permission_role.set_options(list(self.roles))
        if self.permissions_roles_label is None:
            return
        text = (
            f"{ADMIN_PERMISSIONS_ROLES_PREFIX}{', '.join(self.roles)}"
            if self.roles
            else f"{ADMIN_PERMISSIONS_ROLES_PREFIX}—"
        )
        self.permissions_roles_label.set_text(text)

    def _refresh_user_role_selects(self) -> None:
        """Обновить опции селектов ролей без пересборки карточек пользователей (BL-120)."""
        if self.users and not self.user_role_selects:
            if self.roles:
                # Карточки были собраны без селектов (роли были пусты) — нужна пересборка.
                self._rebuild_users()
            return
        for select in self.user_role_selects:
            setter = getattr(select, "set_options", None)
            if callable(setter):
                setter(list(self.roles))

    def _save_permission(self) -> None:
        role = (
            (self.permission_role.value or "").strip() if self.permission_role is not None else ""
        )
        table_name = (
            (self.permission_table.value or "").strip() if self.permission_table is not None else ""
        )
        columns = (
            (self.permission_columns.value or "").strip()
            if self.permission_columns is not None
            else ""
        )
        if not role or not table_name or not columns:
            self.set_permissions_message(ADMIN_PERMISSION_FIELDS_REQUIRED_MESSAGE)
            return
        _admin_run_js("adminSavePermission", role, table_name, columns)

    def _delete_permission(self, role: str, table_name: str) -> None:
        _admin_run_js("adminDeletePermission", role, table_name)

    def _edit_permission(self, role: str, table_name: str, columns: str) -> None:
        for input_field, value in (
            (self.permission_role, role),
            (self.permission_table, table_name),
            (self.permission_columns, columns),
        ):
            if input_field is not None and hasattr(input_field, "set_value"):
                input_field.set_value(value)

    # --- каталог и схема (S11028) ---

    def _clear_catalog_loading_message(self) -> None:
        if (
            self.catalog_message is not None
            and getattr(self.catalog_message, "text", None) == ADMIN_LOADING_MESSAGE
        ):
            self.set_catalog_message("")

    def _has_running_refresh(self) -> bool:
        return any(job.get("status") == "running" for job in self.refresh_jobs)

    def _catalog_form_values(self) -> tuple[str, str, str, list[str]] | None:
        table_name = (
            (self.catalog_table.value or "").strip() if self.catalog_table is not None else ""
        )
        if not table_name:
            self.set_catalog_message(ADMIN_CATALOG_FIELDS_REQUIRED_MESSAGE)
            return None
        display_name = (
            (self.catalog_display_name.value or "").strip()
            if self.catalog_display_name is not None
            else ""
        )
        description = (
            (self.catalog_description.value or "").strip()
            if self.catalog_description is not None
            else ""
        )
        raw_aliases = self.catalog_aliases.value or "" if self.catalog_aliases is not None else ""
        return table_name, display_name, description, _split_aliases(raw_aliases)

    def _save_catalog(self) -> None:
        values = self._catalog_form_values()
        if values is None:
            return
        table_name, display_name, description, aliases = values
        _admin_run_js("adminSaveCatalog", table_name, display_name, description, aliases)

    def _add_catalog(self) -> None:
        values = self._catalog_form_values()
        if values is None:
            return
        table_name, display_name, description, aliases = values
        _admin_run_js("adminAddCatalog", table_name, display_name, description, aliases)

    def _delete_catalog(self, table_name: str) -> None:
        _admin_run_js("adminDeleteCatalog", table_name)

    def _start_refresh(self) -> None:
        _admin_run_js("adminStartRefresh")

    def _pick_catalog_add(self, table_name: str) -> None:
        if self.catalog_table is not None and hasattr(self.catalog_table, "set_value"):
            self.catalog_table.set_value(table_name)
        self.set_catalog_message(ADMIN_CATALOG_ADD_HINT)

    def _fill_catalog_form(self, entry: dict[str, Any]) -> None:
        metadata = entry.get("metadata")
        if not isinstance(metadata, dict):
            metadata = {}
        aliases = metadata.get("aliases")
        aliases_text = ", ".join(aliases) if isinstance(aliases, list) else ""
        for input_field, value in (
            (self.catalog_table, str(entry.get("table_name", ""))),
            (self.catalog_display_name, str(metadata.get("display_name") or "")),
            (self.catalog_description, str(metadata.get("description") or "")),
            (self.catalog_aliases, aliases_text),
        ):
            if input_field is not None and hasattr(input_field, "set_value"):
                input_field.set_value(value)

    def _update_schema_badge(self) -> None:
        status = self.schema_status
        if self.catalog_badge is not None:
            if status is None:
                self.catalog_badge.set_visibility(False)
            else:
                text = {
                    "fresh": ADMIN_SCHEMA_FRESH_TEXT,
                    "stale": ADMIN_SCHEMA_STALE_TEXT,
                    "missing": ADMIN_SCHEMA_MISSING_TEXT,
                    "unavailable": ADMIN_SCHEMA_UNAVAILABLE_TEXT,
                }.get(status["status"], ADMIN_SCHEMA_UNAVAILABLE_TEXT)
                self.catalog_badge.set_text(f"{ADMIN_SCHEMA_STATUS_PREFIX}{text}")
                self.catalog_badge.set_visibility(True)
        if self.schema_details is not None:
            if status is None:
                self.schema_details.set_visibility(False)
            else:
                details: list[str] = []
                if status["tables_count"] or status["columns_count"]:
                    details.append(
                        f"таблиц: {status['tables_count']}, колонок: {status['columns_count']}"
                    )
                if status["taken_at"]:
                    details.append(f"снимок: {status['taken_at']}")
                if status["live_error"]:
                    details.append(f"причина: {status['live_error']}")
                self.schema_details.set_text("; ".join(details))
                self.schema_details.set_visibility(bool(details))

    def _rebuild_catalog(self) -> None:
        if self.catalog_box is None:
            return
        self.catalog_box.clear()
        with self.catalog_box:
            if not self.catalog_tables:
                ui.label(ADMIN_CATALOG_NO_TABLES_MESSAGE).classes("admin-empty")
                return
            with ui.element("div").classes("admin-table-wrap"):
                with ui.element("table").classes("admin-table"):
                    _admin_table_head(ADMIN_CATALOG_TABLE_HEADERS)
                    with ui.element("tbody"):
                        for entry in self.catalog_tables:
                            table_name = entry["table_name"]
                            with ui.element("tr"):
                                with ui.element("td"):
                                    ui.label(table_name).classes("admin-strong")
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-actions"):
                                        _admin_badge(
                                            ADMIN_CATALOG_IN_CATALOG_BADGE
                                            if entry["in_catalog"]
                                            else ADMIN_CATALOG_OUT_OF_CATALOG_BADGE,
                                            "ok" if entry["in_catalog"] else "",
                                        )
                                        _admin_badge(
                                            ADMIN_CATALOG_IN_SNAPSHOT_BADGE
                                            if entry["in_snapshot"]
                                            else ADMIN_CATALOG_OUT_OF_SNAPSHOT_BADGE,
                                            "ok" if entry["in_snapshot"] else "",
                                        )
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-stack"):
                                        meta = entry["metadata"]
                                        if meta is not None:
                                            ui.label(
                                                f"{ADMIN_CATALOG_METADATA_PREFIX}"
                                                f"{meta['display_name'] or '—'}; "
                                                f"ds_id={meta['ds_id']}; "
                                                f"protocol={meta['protocol']}"
                                            )
                                            if meta["description"]:
                                                ui.label(meta["description"])
                                            if meta["aliases"]:
                                                ui.label(
                                                    f"{ADMIN_CATALOG_ALIASES_PREFIX}"
                                                    f"{', '.join(meta['aliases'])}"
                                                ).classes("admin-muted")
                                        if entry["snapshot_description"]:
                                            ui.label(entry["snapshot_description"]).classes(
                                                "admin-muted"
                                            )
                                        if meta is None and not entry["snapshot_description"]:
                                            ui.label("—").classes("admin-muted")
                                with ui.element("td"):
                                    if entry["columns"]:
                                        with ui.element("details").classes("admin-details"):
                                            _admin_summary(
                                                f"{ADMIN_CATALOG_COLUMNS_PREFIX}"
                                                f"{len(entry['columns'])}"
                                            )
                                            with ui.element("div").classes("admin-details-body"):
                                                for column in entry["columns"]:
                                                    parts = [column["name"], column["data_type"]]
                                                    if column["nullable"] is False:
                                                        parts.append("NOT NULL")
                                                    text = " ".join(part for part in parts if part)
                                                    if column["description"]:
                                                        text += f" — {column['description']}"
                                                    ui.label(text).classes("admin-details-line")
                                    else:
                                        ui.label("—").classes("admin-muted")
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-actions"):
                                        if entry["in_catalog"]:
                                            _admin_button(
                                                ADMIN_CATALOG_EDIT_BUTTON,
                                                lambda e=entry: self._fill_catalog_form(e),
                                            )
                                            _admin_button(
                                                ADMIN_CATALOG_DELETE_BUTTON,
                                                lambda t=table_name: self._delete_catalog(t),
                                                ADMIN_BUTTON_DANGER,
                                            )
                                        if entry["in_snapshot"] and not entry["in_catalog"]:
                                            _admin_button(
                                                ADMIN_CATALOG_PICK_ADD_BUTTON,
                                                lambda t=table_name: self._pick_catalog_add(t),
                                            )

    def _rebuild_refresh(self) -> None:
        self._update_relationship_refresh_status()
        if self.refresh_box is None:
            return
        self.refresh_box.clear()
        with self.refresh_box:
            if not self.refresh_jobs:
                ui.label(ADMIN_NO_REFRESH_JOBS_MESSAGE).classes("admin-empty")
                return
            with ui.element("div").classes("admin-table-wrap"):
                with ui.element("table").classes("admin-table"):
                    _admin_table_head(ADMIN_REFRESH_TABLE_HEADERS)
                    with ui.element("tbody"):
                        for job in self.refresh_jobs[:ADMIN_REFRESH_JOBS_SHOWN]:
                            status_name = ADMIN_REFRESH_STATUS_NAMES.get(
                                job["status"], job["status"]
                            )
                            with ui.element("tr"):
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-stack"):
                                        ui.label(
                                            f"{ADMIN_REFRESH_LABEL_PREFIX}{job['job_id']}"
                                        ).classes("admin-strong")
                                        started_meta = [
                                            f"начато: {job['started_at']}"
                                            if job["started_at"]
                                            else "",
                                            f"автор: {job['started_by']}"
                                            if job["started_by"]
                                            else "",
                                        ]
                                        meta_text = "; ".join(part for part in started_meta if part)
                                        if meta_text:
                                            ui.label(meta_text).classes("admin-muted")
                                        if job["rerun_requested"]:
                                            ui.label("запрошен повторный запуск").classes(
                                                "admin-muted"
                                            )
                                with ui.element("td"):
                                    tone = ADMIN_REFRESH_STATUS_TONES.get(job["status"], "")
                                    _admin_badge(status_name, tone)
                                with ui.element("td"):
                                    if job["steps"]:
                                        with ui.element("div").classes("admin-cell-stack"):
                                            for step in job["steps"]:
                                                step_status = ADMIN_REFRESH_STATUS_NAMES.get(
                                                    step["status"], step["status"]
                                                )
                                                line = (
                                                    f"{step['name']}"
                                                    f"{ADMIN_REFRESH_STEP_SUFFIX}"
                                                    f"{step_status}"
                                                )
                                                if step["detail"]:
                                                    line += f": {step['detail']}"
                                                ui.label(line).classes("admin-muted")
                                    else:
                                        ui.label("—").classes("admin-muted")
                                with ui.element("td"):
                                    if job["error"]:
                                        ui.label(f"ошибка: {job['error']}").classes(
                                            "admin-details-line"
                                        )
                                    else:
                                        ui.label("—").classes("admin-muted")

    def _clear_relationship_loading_message(self) -> None:
        if (
            self.relationship_message is not None
            and getattr(self.relationship_message, "text", None) == ADMIN_LOADING_MESSAGE
        ):
            self.set_relationship_message("")

    def _clear_proposals_loading_message(self) -> None:
        if (
            self.proposals_message is not None
            and getattr(self.proposals_message, "text", None) == ADMIN_LOADING_MESSAGE
        ):
            self.set_proposals_message("")

    def _update_relationship_refresh_status(self) -> None:
        if self.relationship_refresh_status is None:
            return
        if not self.refresh_jobs:
            self.relationship_refresh_status.set_text(ADMIN_RELATIONSHIPS_REFRESH_HINT)
            return
        job = self.refresh_jobs[0]
        status_name = ADMIN_REFRESH_STATUS_NAMES.get(job["status"], job["status"])
        self.relationship_refresh_status.set_text(
            f"{ADMIN_RELATIONSHIPS_REFRESH_STATUS_PREFIX}задача {job['job_id']} — {status_name}"
            f"{ADMIN_RELATIONSHIPS_REFRESH_STATUS_SUFFIX}"
        )

    def _relationship_filters(self) -> tuple[str | None, str | None, str | None]:
        return (
            _input_text(self.relationship_filter_status) or None,
            _input_text(self.relationship_filter_table) or None,
            _input_text(self.relationship_filter_domain) or None,
        )

    def _apply_relationship_filters(self) -> None:
        status, table, domain = self._relationship_filters()
        _admin_run_js("adminLoadRelationships", status, table, domain)

    def _clear_relationship_filters(self) -> None:
        _set_admin_value(self.relationship_filter_status, "")
        _set_admin_value(self.relationship_filter_table, "")
        _set_admin_value(self.relationship_filter_domain, "")
        self.set_relationship_message(ADMIN_RELATIONSHIPS_FILTERS_RESET_MESSAGE)
        self._apply_relationship_filters()

    def _rebuild_relationships(self) -> None:
        if self.relationships_box is None:
            return
        self.relationships_box.clear()
        with self.relationships_box:
            if not self.relationships:
                ui.label(ADMIN_RELATIONSHIPS_NO_ITEMS_MESSAGE).classes("admin-empty")
                return
            with ui.element("div").classes("admin-table-wrap"):
                with ui.element("table").classes("admin-table"):
                    _admin_table_head(ADMIN_RELATIONSHIPS_TABLE_HEADERS)
                    with ui.element("tbody"):
                        for entry in self.relationships:
                            edge_id = entry["edge_id"]
                            status = entry["status"]
                            status_label = ADMIN_RELATIONSHIP_STATUS_LABELS.get(status, status)
                            status_tone = ADMIN_RELATIONSHIP_STATUS_TONES.get(status, "")
                            with ui.element("tr"):
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-stack"):
                                        ui.label(edge_id).classes("admin-strong admin-nowrap")
                                        ui.label(f"v{entry['version']}").classes("admin-muted")
                                with ui.element("td"):
                                    _admin_badge(status_label, status_tone)
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-stack"):
                                        ui.label(
                                            f"{entry['left_table']} "
                                            f"({', '.join(entry['left_columns'])})"
                                        )
                                        ui.label(
                                            f"→ {entry['right_table']} "
                                            f"({', '.join(entry['right_columns'])})"
                                        )
                                with ui.element("td"):
                                    ui.label(
                                        f"join: {entry['join_operator']} {entry['join_type']}; "
                                        f"cardinality={entry['cardinality']}; "
                                        f"fanout_guard={entry['fanout_guard']}; "
                                        f"weight={entry['weight']}"
                                    ).classes("admin-muted")
                                with ui.element("td"):
                                    ui.label(
                                        f"domain: {entry['domain']}; owner: {entry['owner']}"
                                    ).classes("admin-muted")
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-stack"):
                                        ui.label(entry["meaning"])
                                        if entry["intent_tags"]:
                                            ui.label(
                                                f"intent_tags: {', '.join(entry['intent_tags'])}"
                                            ).classes("admin-muted")
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-actions"):
                                        if status == "draft":
                                            _admin_button(
                                                ADMIN_RELATIONSHIPS_EDIT_BUTTON,
                                                lambda e=entry: self._fill_relationship_form(e),
                                                ADMIN_BUTTON_PRIMARY,
                                            )
                                            _admin_button(
                                                ADMIN_RELATIONSHIPS_ACTIVATE_BUTTON,
                                                lambda i=edge_id: self._activate_relationship(i),
                                            )
                                            _admin_button(
                                                ADMIN_RELATIONSHIPS_DEPRECATE_BUTTON,
                                                lambda i=edge_id: self._deprecate_relationship(i),
                                                ADMIN_BUTTON_DANGER,
                                            )
                                        elif status == "active":
                                            _admin_button(
                                                ADMIN_RELATIONSHIPS_REPLACE_PREPARE_BUTTON,
                                                lambda e=entry: self._fill_relationship_form(e),
                                                ADMIN_BUTTON_PRIMARY,
                                            )
                                            _admin_button(
                                                ADMIN_RELATIONSHIPS_DEPRECATE_BUTTON,
                                                lambda i=edge_id: self._deprecate_relationship(i),
                                                ADMIN_BUTTON_DANGER,
                                            )
                            details_lines: list[str] = [
                                "mandatory_predicates: "
                                f"{json.dumps(entry['mandatory_predicates'], ensure_ascii=False)}"
                            ]
                            if entry["temporal"] is not None:
                                details_lines.append(
                                    f"temporal: {json.dumps(entry['temporal'], ensure_ascii=False)}"
                                )
                            if entry["usage_notes"]:
                                details_lines.append(f"usage_notes: {entry['usage_notes']}")
                            if entry["replaced_by"]:
                                details_lines.append(f"replaced_by: {entry['replaced_by']}")
                            if entry["reviewed_at"]:
                                details_lines.append(f"reviewed_at: {entry['reviewed_at']}")
                            if entry["ci_report"] is not None:
                                details_lines.append(
                                    "ci_report: "
                                    f"{json.dumps(entry['ci_report'], ensure_ascii=False)}"
                                )
                            with ui.element("tr").classes("admin-row-details"):
                                with ui.element("td").props(
                                    f"colspan={len(ADMIN_RELATIONSHIPS_TABLE_HEADERS)}"
                                ):
                                    _admin_details(details_lines)

    def _rebuild_proposals(self) -> None:
        if self.proposals_box is None:
            return
        self.proposals_box.clear()
        with self.proposals_box:
            if not self.proposals:
                ui.label(ADMIN_PROPOSALS_NO_ITEMS_MESSAGE).classes("admin-empty")
                return
            with ui.element("div").classes("admin-table-wrap"):
                with ui.element("table").classes("admin-table"):
                    _admin_table_head(ADMIN_PROPOSALS_TABLE_HEADERS)
                    with ui.element("tbody"):
                        for entry in self.proposals:
                            with ui.element("tr"):
                                with ui.element("td"):
                                    ui.label(f"Заявка {entry['proposal_id']}").classes(
                                        "admin-strong"
                                    )
                                with ui.element("td"):
                                    ui.label(f"{entry['left_table']} → {entry['right_table']}")
                                with ui.element("td"):
                                    ui.label(f"{ADMIN_PROPOSALS_HITS_PREFIX}{entry['hits']}")
                                with ui.element("td"):
                                    if entry["created_at"]:
                                        ui.label(
                                            f"{ADMIN_PROPOSALS_CREATED_PREFIX}{entry['created_at']}"
                                        ).classes("admin-muted")
                                    else:
                                        ui.label("—").classes("admin-muted")
                                with ui.element("td"):
                                    ui.label(entry["question_sample"])
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-actions"):
                                        _admin_button(
                                            ADMIN_PROPOSALS_DISMISS_BUTTON,
                                            lambda i=entry["proposal_id"]: self._dismiss_proposal(
                                                i
                                            ),
                                            ADMIN_BUTTON_DANGER,
                                        )
                                        _admin_button(
                                            ADMIN_PROPOSALS_CREATE_RELATION_BUTTON,
                                            lambda e=entry: self._fill_relationship_from_proposal(
                                                e
                                            ),
                                            ADMIN_BUTTON_PRIMARY,
                                        )

    def _dismiss_proposal(self, proposal_id: int) -> None:
        _admin_run_js("adminDismissProposal", proposal_id)

    def _form_fields_payload(self) -> dict[str, Any] | None:
        try:
            weight = float(_input_text(self.relationship_weight))
        except ValueError:
            self.set_relationship_message(ADMIN_RELATIONSHIPS_WEIGHT_INVALID_MESSAGE)
            return None
        if not math.isfinite(weight):
            self.set_relationship_message(ADMIN_RELATIONSHIPS_WEIGHT_INVALID_MESSAGE)
            return None
        predicates_text = _input_text(self.relationship_mandatory_predicates) or "{}"
        try:
            predicates = json.loads(predicates_text)
        except json.JSONDecodeError:
            self.set_relationship_message(ADMIN_RELATIONSHIPS_PREDICATES_JSON_MESSAGE)
            return None
        if not isinstance(predicates, dict):
            self.set_relationship_message(ADMIN_RELATIONSHIPS_PREDICATES_JSON_MESSAGE)
            return None
        try:
            json.dumps(predicates, ensure_ascii=False, allow_nan=False)
        except (TypeError, ValueError):
            self.set_relationship_message(ADMIN_RELATIONSHIPS_PREDICATES_JSON_MESSAGE)
            return None
        temporal_text = _input_text(self.relationship_temporal) or "null"
        try:
            temporal = json.loads(temporal_text)
        except json.JSONDecodeError:
            self.set_relationship_message(ADMIN_RELATIONSHIPS_TEMPORAL_JSON_MESSAGE)
            return None
        if temporal is not None and not isinstance(temporal, dict):
            self.set_relationship_message(ADMIN_RELATIONSHIPS_TEMPORAL_JSON_MESSAGE)
            return None
        if temporal is not None:
            try:
                json.dumps(temporal, ensure_ascii=False, allow_nan=False)
            except (TypeError, ValueError):
                self.set_relationship_message(ADMIN_RELATIONSHIPS_TEMPORAL_JSON_MESSAGE)
                return None
        return {
            "left_table": _input_text(self.relationship_left_table),
            "left_columns": _split_csv(_input_text(self.relationship_left_columns)),
            "right_table": _input_text(self.relationship_right_table),
            "right_columns": _split_csv(_input_text(self.relationship_right_columns)),
            "join_operator": _input_text(self.relationship_join_operator),
            "join_type": _input_text(self.relationship_join_type),
            "cardinality": _input_text(self.relationship_cardinality),
            "fanout_guard": bool(getattr(self.relationship_fanout_guard, "value", False)),
            "mandatory_predicates": predicates,
            "temporal": temporal,
            "meaning": _input_text(self.relationship_meaning),
            "intent_tags": _split_csv(_input_text(self.relationship_intent_tags)),
            "usage_notes": _input_text(self.relationship_usage_notes) or None,
            "weight": weight,
            "domain": _input_text(self.relationship_domain),
            "owner": _input_text(self.relationship_owner),
        }

    def _save_relationship(self) -> None:
        fields = self._form_fields_payload()
        if fields is None:
            return
        if self.relationship_editing_edge_id is not None:
            edge_id = self.relationship_editing_edge_id
            if self.relationship_editing_status == "active":
                new_edge_id = _input_text(self.relationship_new_edge_id)
                if not new_edge_id:
                    self.set_relationship_message(ADMIN_RELATIONSHIPS_NEW_EDGE_REQUIRED_MESSAGE)
                    return
                _admin_run_js("adminUpdateRelationship", edge_id, new_edge_id, fields)
            else:
                _admin_run_js("adminUpdateRelationship", edge_id, None, fields)
            return
        edge_id = _input_text(self.relationship_edge_id)
        if not edge_id:
            self.set_relationship_message(ADMIN_RELATIONSHIPS_EDGE_REQUIRED_MESSAGE)
            return
        _admin_run_js("adminCreateRelationship", edge_id, fields)

    def _fill_relationship_form(self, entry: dict[str, Any]) -> None:
        self.relationship_editing_edge_id = entry["edge_id"]
        self.relationship_editing_status = entry["status"]
        _set_admin_value(self.relationship_edge_id, entry["edge_id"])
        _set_admin_value(self.relationship_new_edge_id, "")
        _set_admin_value(self.relationship_left_table, entry["left_table"])
        _set_admin_value(self.relationship_left_columns, ", ".join(entry["left_columns"]))
        _set_admin_value(self.relationship_right_table, entry["right_table"])
        _set_admin_value(self.relationship_right_columns, ", ".join(entry["right_columns"]))
        _set_admin_value(self.relationship_join_operator, entry["join_operator"])
        _set_admin_value(self.relationship_join_type, entry["join_type"])
        _set_admin_value(self.relationship_cardinality, entry["cardinality"])
        _set_admin_value(self.relationship_fanout_guard, entry["fanout_guard"])
        _set_admin_value(
            self.relationship_mandatory_predicates,
            json.dumps(entry["mandatory_predicates"], ensure_ascii=False),
        )
        temporal = entry["temporal"]
        _set_admin_value(
            self.relationship_temporal,
            json.dumps(temporal, ensure_ascii=False) if temporal is not None else "null",
        )
        _set_admin_value(self.relationship_meaning, entry["meaning"])
        _set_admin_value(self.relationship_intent_tags, ", ".join(entry["intent_tags"]))
        _set_admin_value(self.relationship_usage_notes, entry["usage_notes"] or "")
        _set_admin_value(self.relationship_weight, str(entry["weight"]))
        _set_admin_value(self.relationship_domain, entry["domain"])
        _set_admin_value(self.relationship_owner, entry["owner"])
        _set_admin_value(self.relationship_replaced_by, "")
        self.set_relationship_message(
            ADMIN_RELATIONSHIPS_REPLACE_WARNING if entry["status"] == "active" else ""
        )
        self._update_relationship_save_button()

    def _fill_relationship_from_proposal(self, entry: dict[str, Any]) -> None:
        self._reset_relationship_form()
        _set_admin_value(self.relationship_left_table, entry["left_table"])
        _set_admin_value(self.relationship_right_table, entry["right_table"])
        self.set_relationship_message(
            f"{ADMIN_RELATIONSHIPS_PREFILL_MESSAGE} {entry['proposal_id']}"
            f"{ADMIN_RELATIONSHIPS_PREFILL_SUFFIX}"
        )

    def _reset_relationship_form(self) -> None:
        self.relationship_editing_edge_id = None
        self.relationship_editing_status = None
        defaults = (
            (self.relationship_edge_id, ""),
            (self.relationship_new_edge_id, ""),
            (self.relationship_left_table, ""),
            (self.relationship_left_columns, ""),
            (self.relationship_right_table, ""),
            (self.relationship_right_columns, ""),
            (self.relationship_join_operator, "="),
            (self.relationship_join_type, "inner"),
            (self.relationship_cardinality, "n:1"),
            (self.relationship_fanout_guard, False),
            (self.relationship_mandatory_predicates, "{}"),
            (self.relationship_temporal, "null"),
            (self.relationship_meaning, ""),
            (self.relationship_intent_tags, ""),
            (self.relationship_usage_notes, ""),
            (self.relationship_weight, "1.0"),
            (self.relationship_domain, ""),
            (self.relationship_owner, ""),
            (self.relationship_replaced_by, ""),
        )
        for element, value in defaults:
            _set_admin_value(element, value)
        self.set_relationship_message("")
        self._update_relationship_save_button()

    def _update_relationship_save_button(self) -> None:
        if self.relationship_save_button is None:
            return
        if self.relationship_editing_status == "active":
            label = ADMIN_RELATIONSHIPS_REPLACE_SAVE_BUTTON
        elif self.relationship_editing_status == "draft":
            label = ADMIN_RELATIONSHIPS_SAVE_BUTTON
        else:
            label = ADMIN_RELATIONSHIPS_CREATE_BUTTON
        setter = getattr(self.relationship_save_button, "set_text", None)
        if callable(setter):
            setter(label)
        else:
            self.relationship_save_button.text = label

    def _activate_relationship(self, edge_id: str) -> None:
        _admin_run_js("adminActivateRelationship", edge_id)

    def _deprecate_relationship(self, edge_id: str) -> None:
        replaced_by = _input_text(self.relationship_replaced_by) or None
        _admin_run_js("adminDeprecateRelationship", edge_id, replaced_by)

    def _rebuild_permissions(self) -> None:
        if self.permissions_box is None:
            return
        self.permissions_box.clear()
        with self.permissions_box:
            if not self.permissions:
                ui.label(ADMIN_NO_PERMISSIONS_MESSAGE).classes("admin-empty")
                return
            with ui.element("div").classes("admin-table-wrap"):
                with ui.element("table").classes("admin-table"):
                    _admin_table_head(ADMIN_PERMISSIONS_TABLE_HEADERS)
                    with ui.element("tbody"):
                        for entry in self.permissions:
                            role = entry["role"]
                            table_name = entry["table_name"]
                            columns = entry["columns"]
                            with ui.element("tr"):
                                with ui.element("td"):
                                    ui.label(role).classes("admin-strong")
                                with ui.element("td"):
                                    ui.label(table_name).classes("admin-mono")
                                with ui.element("td"):
                                    ui.label(columns).classes("admin-mono")
                                with ui.element("td"):
                                    meta_parts = [
                                        f"изменил: {entry['updated_by']}"
                                        if entry.get("updated_by")
                                        else "",
                                        f"обновлено: {entry['updated_at']}"
                                        if entry.get("updated_at")
                                        else "",
                                    ]
                                    meta = "; ".join(part for part in meta_parts if part)
                                    ui.label(meta or "—").classes("admin-muted")
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-actions"):
                                        _admin_button(
                                            ADMIN_PERMISSION_EDIT_BUTTON,
                                            lambda r=role, t=table_name, c=columns: (
                                                self._edit_permission(r, t, c)
                                            ),
                                        )
                                        _admin_button(
                                            ADMIN_PERMISSION_DELETE_BUTTON,
                                            lambda r=role, t=table_name: self._delete_permission(
                                                r, t
                                            ),
                                            ADMIN_BUTTON_DANGER,
                                        )

    def _rebuild_users(self) -> None:
        if self.users_box is None:
            return
        self.user_role_selects = []
        self.users_box.clear()
        with self.users_box:
            if not self.users:
                ui.label(ADMIN_NO_USERS_MESSAGE).classes("admin-empty")
                return
            with ui.element("div").classes("admin-table-wrap"):
                with ui.element("table").classes("admin-table"):
                    _admin_table_head(ADMIN_USERS_TABLE_HEADERS)
                    with ui.element("tbody"):
                        for user in self.users:
                            user_id = user["user_id"]
                            is_active = bool(user["is_active"])
                            with ui.element("tr"):
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-stack"):
                                        ui.label(user_id).classes("admin-strong")
                                        with ui.element("div").classes("admin-cell-actions"):
                                            _admin_badge(
                                                ADMIN_USER_ACTIVE_TEXT
                                                if is_active
                                                else ADMIN_USER_INACTIVE_TEXT,
                                                "ok" if is_active else "",
                                            )
                                            if user.get("is_admin"):
                                                _admin_badge(ADMIN_USER_ADMIN_BADGE, "accent")
                                with ui.element("td"):
                                    roles = self.user_roles.get(user_id)
                                    roles_text = (
                                        ", ".join(roles)
                                        if roles
                                        else (ADMIN_ROLES_UNKNOWN_TEXT if roles is None else "нет")
                                    )
                                    ui.label(roles_text).classes("admin-muted")
                                with ui.element("td"):
                                    if self.roles:
                                        role_select = _admin_field_select(
                                            list(self.roles), label=ADMIN_ROLE_SELECT_LABEL
                                        )
                                        self.user_role_selects.append(role_select)
                                        with ui.element("div").classes("admin-cell-actions"):
                                            _admin_button(
                                                ADMIN_ASSIGN_ROLE_BUTTON,
                                                lambda u=user_id, s=role_select: self._assign_role(
                                                    u, s
                                                ),
                                            )
                                            _admin_button(
                                                ADMIN_UNASSIGN_ROLE_BUTTON,
                                                lambda u=user_id, s=role_select: (
                                                    self._unassign_role(u, s)
                                                ),
                                            )
                                    else:
                                        ui.label(ADMIN_ROLES_UNKNOWN_TEXT).classes("admin-muted")
                                with ui.element("td"):
                                    with ui.element("div").classes("admin-cell-stack"):
                                        reset_input = _admin_field_input(
                                            ADMIN_NEW_PASSWORD_LABEL, password=True
                                        )
                                        _admin_button(
                                            ADMIN_RESET_PASSWORD_BUTTON,
                                            lambda u=user_id, field=reset_input: (
                                                self._reset_password(u, field)
                                            ),
                                        )
                                with ui.element("td"):
                                    if is_active:
                                        _admin_button(
                                            ADMIN_DEACTIVATE_BUTTON,
                                            lambda u=user_id: self._deactivate_user(u),
                                            ADMIN_BUTTON_DANGER,
                                        )
                                    else:
                                        _admin_button(
                                            ADMIN_ACTIVATE_BUTTON,
                                            lambda u=user_id: self._activate_user(u),
                                        )


def _normalize_admin_users(raw_users: list[Any]) -> list[dict[str, Any]]:
    """Не доверять форме JSON: оставить только user_id/is_active/is_admin."""
    normalized: list[dict[str, Any]] = []
    for raw in raw_users:
        if not isinstance(raw, dict):
            continue
        user_id = raw.get("user_id")
        if not isinstance(user_id, str) or not user_id.strip():
            continue
        normalized.append(
            {
                "user_id": user_id,
                "is_active": bool(raw.get("is_active")),
                "is_admin": bool(raw.get("is_admin")),
            }
        )
    return normalized


def _normalize_admin_permissions(raw_permissions: list[Any]) -> list[dict[str, Any]]:
    """Не доверять форме JSON: role/table_name/columns + метаданные строками."""
    normalized: list[dict[str, Any]] = []
    for raw in raw_permissions:
        if not isinstance(raw, dict):
            continue
        role = raw.get("role")
        table_name = raw.get("table_name")
        columns = raw.get("columns")
        if not all(isinstance(value, str) and value for value in (role, table_name, columns)):
            continue
        updated_by = raw.get("updated_by")
        updated_at = raw.get("updated_at")
        normalized.append(
            {
                "role": role,
                "table_name": table_name,
                "columns": columns,
                "updated_by": updated_by if isinstance(updated_by, str) else None,
                "updated_at": updated_at if isinstance(updated_at, str) else None,
            }
        )
    return normalized


def _split_aliases(text: str) -> list[str]:
    return [part.strip() for part in text.split(",") if part.strip()]


def _str_or_none(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _int_or_zero(value: Any) -> int:
    if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
        return value
    return 0


def _normalize_catalog_metadata(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    table_name = raw.get("table_name")
    ds_id = raw.get("ds_id")
    protocol = raw.get("protocol")
    if not all(isinstance(value, str) and value for value in (table_name, ds_id, protocol)):
        return None
    raw_aliases = raw.get("aliases")
    aliases = (
        [alias for alias in raw_aliases if isinstance(alias, str) and alias]
        if isinstance(raw_aliases, list)
        else []
    )
    return {
        "table_name": table_name,
        "ds_id": ds_id,
        "protocol": protocol,
        "display_name": _str_or_none(raw.get("display_name")),
        "description": _str_or_none(raw.get("description")),
        "aliases": aliases,
    }


def _normalize_catalog_tables(raw_tables: list[Any]) -> list[dict[str, Any]]:
    """Не доверять форме JSON: только строки/флаги/колонки (XSS-граница)."""
    normalized: list[dict[str, Any]] = []
    for raw in raw_tables:
        if not isinstance(raw, dict):
            continue
        table_name = raw.get("table_name")
        if not isinstance(table_name, str) or not table_name.strip():
            continue
        columns: list[dict[str, Any]] = []
        raw_columns = raw.get("columns")
        if isinstance(raw_columns, list):
            for column in raw_columns:
                if not isinstance(column, dict):
                    continue
                name = column.get("name")
                if not isinstance(name, str) or not name.strip():
                    continue
                data_type = column.get("data_type")
                nullable = column.get("nullable")
                columns.append(
                    {
                        "name": name,
                        "data_type": data_type if isinstance(data_type, str) else "",
                        "nullable": nullable if isinstance(nullable, bool) else None,
                        "description": _str_or_none(column.get("description")),
                    }
                )
        normalized.append(
            {
                "table_name": table_name,
                "in_snapshot": bool(raw.get("in_snapshot")),
                "in_catalog": bool(raw.get("in_catalog")),
                "snapshot_description": _str_or_none(raw.get("snapshot_description")),
                "columns": columns,
                "metadata": _normalize_catalog_metadata(raw.get("metadata")),
            }
        )
    return normalized


def _normalize_refresh_job(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, dict):
        return None
    job_id = raw.get("job_id")
    if not isinstance(job_id, int) or isinstance(job_id, bool):
        return None
    status = raw.get("status")
    steps: list[dict[str, Any]] = []
    raw_steps = raw.get("steps")
    if isinstance(raw_steps, list):
        for step in raw_steps:
            if not isinstance(step, dict):
                continue
            name = step.get("name")
            if not isinstance(name, str) or not name:
                continue
            step_status = step.get("status")
            steps.append(
                {
                    "name": name,
                    "status": step_status if isinstance(step_status, str) else "pending",
                    "detail": _str_or_none(step.get("detail")),
                }
            )
    started_by = raw.get("started_by")
    return {
        "job_id": job_id,
        "status": status if isinstance(status, str) else "failed",
        "steps": steps,
        "error": _str_or_none(raw.get("error")),
        "started_by": started_by if isinstance(started_by, str) else "",
        "started_at": _str_or_none(raw.get("started_at")),
        "finished_at": _str_or_none(raw.get("finished_at")),
        "rerun_requested": bool(raw.get("rerun_requested")),
    }


def _normalize_refresh_jobs(raw_jobs: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for raw in raw_jobs:
        job = _normalize_refresh_job(raw)
        if job is not None:
            normalized.append(job)
    return normalized


def _input_text(element: Any) -> str:
    value = getattr(element, "value", "") if element is not None else ""
    return value.strip() if isinstance(value, str) else ""


def _set_admin_value(element: Any, value: Any) -> None:
    if element is None:
        return
    setter = getattr(element, "set_value", None)
    if callable(setter):
        setter(value)
    else:
        element.value = value


def _split_csv(value: str) -> list[str]:
    return [part.strip() for part in value.split(",") if part.strip()]


def _str_list(raw: Any) -> list[str]:
    if not isinstance(raw, list):
        return []
    return [item for item in raw if isinstance(item, str) and item]


def _normalize_relationship(raw: Any) -> dict[str, Any] | None:
    """Не доверять форме JSON связи: только строки/числа/простые JSON-объекты."""
    if not isinstance(raw, dict):
        return None
    edge_id = raw.get("edge_id")
    left_table = raw.get("left_table")
    right_table = raw.get("right_table")
    status = raw.get("status")
    if (
        not isinstance(edge_id, str)
        or not edge_id.strip()
        or not isinstance(left_table, str)
        or not isinstance(right_table, str)
        or not isinstance(status, str)
        or status not in ADMIN_RELATIONSHIP_STATUS_LABELS
    ):
        return None
    version = raw.get("version")
    weight = raw.get("weight")
    mandatory_predicates = raw.get("mandatory_predicates")
    temporal = raw.get("temporal")
    ci_report = raw.get("ci_report")
    intents = _str_list(raw.get("intent_tags"))
    return {
        "edge_id": edge_id,
        "version": version if isinstance(version, int) and not isinstance(version, bool) else 1,
        "status": status,
        "replaced_by": _str_or_none(raw.get("replaced_by")),
        "left_table": left_table,
        "left_columns": _str_list(raw.get("left_columns")),
        "right_table": right_table,
        "right_columns": _str_list(raw.get("right_columns")),
        "join_operator": raw.get("join_operator")
        if isinstance(raw.get("join_operator"), str)
        else "=",
        "join_type": raw.get("join_type") if isinstance(raw.get("join_type"), str) else "",
        "cardinality": raw.get("cardinality") if isinstance(raw.get("cardinality"), str) else "",
        "fanout_guard": bool(raw.get("fanout_guard")),
        "mandatory_predicates": dict(mandatory_predicates)
        if isinstance(mandatory_predicates, dict)
        else {},
        "temporal": dict(temporal) if isinstance(temporal, dict) else None,
        "meaning": raw.get("meaning") if isinstance(raw.get("meaning"), str) else "",
        "intent_tags": intents,
        "usage_notes": _str_or_none(raw.get("usage_notes")),
        "weight": float(weight)
        if isinstance(weight, (int, float)) and not isinstance(weight, bool)
        else 0.0,
        "domain": raw.get("domain") if isinstance(raw.get("domain"), str) else "",
        "owner": raw.get("owner") if isinstance(raw.get("owner"), str) else "",
        "reviewed_at": _str_or_none(raw.get("reviewed_at")),
        "ci_report": dict(ci_report) if isinstance(ci_report, dict) else None,
        "created_at": _str_or_none(raw.get("created_at")),
    }


def _normalize_relationships(raw_relationships: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for raw in raw_relationships:
        entry = _normalize_relationship(raw)
        if entry is not None:
            normalized.append(entry)
    return normalized


def _normalize_proposal(raw: Any) -> dict[str, Any] | None:
    """Не доверять форме JSON заявки: question_sample — только текст (XSS)."""
    if not isinstance(raw, dict):
        return None
    proposal_id = raw.get("proposal_id")
    left_table = raw.get("left_table")
    right_table = raw.get("right_table")
    question_sample = raw.get("question_sample")
    status = raw.get("status")
    if (
        not isinstance(proposal_id, int)
        or isinstance(proposal_id, bool)
        or proposal_id < 1
        or not isinstance(left_table, str)
        or not isinstance(right_table, str)
        or not isinstance(question_sample, str)
        or not isinstance(status, str)
    ):
        return None
    hits = raw.get("hits")
    return {
        "proposal_id": proposal_id,
        "left_table": left_table,
        "right_table": right_table,
        "question_sample": question_sample,
        "hits": hits if isinstance(hits, int) and not isinstance(hits, bool) else 0,
        "status": status,
        "created_at": _str_or_none(raw.get("created_at")),
    }


def _normalize_proposals(raw_proposals: list[Any]) -> list[dict[str, Any]]:
    normalized: list[dict[str, Any]] = []
    for raw in raw_proposals:
        entry = _normalize_proposal(raw)
        if entry is not None:
            normalized.append(entry)
    return normalized


def _relationship_success_message(kind: str, data: Any) -> str:
    base = {
        "relationship_create": ADMIN_RELATIONSHIPS_CREATED_MESSAGE,
        "relationship_update": ADMIN_RELATIONSHIPS_SAVED_MESSAGE,
        "relationship_activate": ADMIN_RELATIONSHIPS_ACTIVATED_MESSAGE,
        "relationship_deprecate": ADMIN_RELATIONSHIPS_DEPRECATED_MESSAGE,
    }[kind]
    if not isinstance(data, dict):
        return base
    extras: list[str] = []
    job_id = data.get("refresh_job_id")
    if isinstance(job_id, int) and not isinstance(job_id, bool):
        extras.append(f"обновление: задача {job_id}")
    if data.get("rerun_requested") is True:
        extras.append("запрошен повторный запуск")
    if extras:
        return f"{base} ({'; '.join(extras)})"
    return base


def _relationship_reload_call(
    filters: tuple[str | None, str | None, str | None] = (None, None, None),
) -> str:
    """JS-вызов списка связей с текущими фильтрами (пустые — прежний вызов без args)."""
    if any(value is not None for value in filters):
        args = ", ".join(json.dumps(value, ensure_ascii=True) for value in filters)
        return f"adminLoadRelationships({args})"
    return "adminLoadRelationships()"


def _relationship_reload_command(
    data: Any,
    filters: tuple[str | None, str | None, str | None] = (None, None, None),
) -> str:
    command = (
        f"{_relationship_reload_call(filters)}; adminLoadSchemaStatus(); adminLoadRefreshJobs()"
    )
    if isinstance(data, dict) and (
        data.get("refresh_job_id") is not None or data.get("rerun_requested") is True
    ):
        command += "; adminPollRefresh()"
    return command


def _normalize_schema_status(raw: dict[str, Any]) -> dict[str, Any]:
    fresh = raw.get("fresh")
    status = raw.get("status")
    return {
        "status": status if isinstance(status, str) else "unavailable",
        "fresh": fresh if isinstance(fresh, bool) else None,
        "snapshot_revision_hash": _str_or_none(raw.get("snapshot_revision_hash")),
        "live_revision_hash": _str_or_none(raw.get("live_revision_hash")),
        "tables_count": _int_or_zero(raw.get("tables_count")),
        "columns_count": _int_or_zero(raw.get("columns_count")),
        "taken_at": _str_or_none(raw.get("taken_at")),
        "live_error": _str_or_none(raw.get("live_error")),
        "last_job": _normalize_refresh_job(raw.get("last_job")),
    }


def _admin_error_message(data: Any, fallback: str, status: Any) -> str:
    if status == ADMIN_NETWORK_ERROR_STATUS:
        return ADMIN_UNAVAILABLE_MESSAGE
    if isinstance(data, dict):
        message = data.get("message")
        if isinstance(message, str) and message.strip():
            return message.strip()[:ADMIN_ERROR_MAX_CHARS]
    return fallback


def _admin_run_js(function: str, *args: Any) -> None:
    """Вызвать доверенную JS-функцию с экранированными аргументами."""
    encoded = ", ".join(json.dumps(arg, ensure_ascii=True) for arg in args)
    ui.run_javascript(f"{function}({encoded})")


_ADMIN_UI: dict[str, _AdminUi] = {}


def _admin_table_head(headers: tuple[str, ...]) -> None:
    """Шапка таблицы раздела (thead/tr/th; тексты — NiceGUI-лейблами)."""
    with ui.element("thead"):
        with ui.element("tr"):
            for header in headers:
                with ui.element("th"):
                    ui.label(header)


def _admin_badge(text: str, tone: str = "") -> None:
    """Бейдж статуса в общей палитре страницы."""
    ui.label(text).classes(f"admin-badge {tone}".strip())


def _admin_button(text: str, on_click: Any, kind: str = "") -> Any:
    """Компактная кнопка действия админки (`kind`: primary | danger | пусто)."""
    return (
        ui.button(text, on_click=on_click, color=None)
        .props("unelevated no-caps")
        .classes(f"admin-btn {kind}".strip())
    )


def _admin_field_input(label: str, *, password: bool = False, value: str | None = None) -> Any:
    """Плотное текстовое поле админки в общей палитре страницы."""
    kwargs: dict[str, Any] = {"label": label}
    if password:
        kwargs["password"] = True
    if value is not None:
        kwargs["value"] = value
    return ui.input(**kwargs).props("outlined dense").classes("admin-field")


def _admin_field_select(options: list[Any], *, label: str, value: Any = None) -> Any:
    """Плотный селект админки; `value` передаётся, только когда задан."""
    kwargs: dict[str, Any] = {"label": label}
    if value is not None:
        kwargs["value"] = value
    return ui.select(options, **kwargs).props("outlined dense").classes("admin-field")


class _AdminSummaryText(TextElement):
    """Текст `<summary>` — phrasing-контент (не div, как у `ui.label`)."""

    def __init__(self, text: str) -> None:
        super().__init__(tag="summary", text=text)


def _admin_summary(text: str) -> None:
    """Заголовок раскрывающегося блока `<details>`."""
    _AdminSummaryText(text)


def _admin_details(lines: list[str]) -> None:
    """Раскрывающийся блок «Детали» строки таблицы (текстом, без HTML)."""
    if not lines:
        return
    with ui.element("details").classes("admin-details"):
        _admin_summary(ADMIN_RELATIONSHIPS_DETAILS_LABEL)
        with ui.element("div").classes("admin-details-body"):
            for line in lines:
                ui.label(line).classes("admin-details-line")


def _build_admin_ui() -> None:
    """Страница `/admin`: одностраничная админка с навигацией по разделам.

    Доступ проверяет API; данные — только через `fetch` same-origin (cookie-JWT
    за дверью, мутации с `X-Admin-CSRF: 1`). Тексты/видимость — только NiceGUI
    (XSS-граница: никаких html/markdown-вставок и ручного DOM-рендера).
    Раскладка — общий визуальный язык `/` (`_BASE_STYLE`): боковая навигация,
    таблицы с действиями, плотные формы; активный раздел один за раз.
    """
    ui.add_head_html(f"<script>{_admin_script()}</script>")
    ui.add_head_html(f"<style>{_ADMIN_STYLE}</style>")
    ui.colors(primary=ACCENT_COLOR)
    message = None
    users_box = None
    create_user = None
    create_password = None
    permissions_message = None
    permissions_roles_label = None
    permissions_box = None
    permission_role = None
    permission_table = None
    permission_columns = None
    catalog_message = None
    catalog_badge = None
    schema_details = None
    catalog_box = None
    catalog_table = None
    catalog_display_name = None
    catalog_description = None
    catalog_aliases = None
    refresh_message = None
    refresh_box = None
    relationship_message = None
    relationship_refresh_status = None
    relationships_box = None
    relationship_filter_status = None
    relationship_filter_table = None
    relationship_filter_domain = None
    relationship_edge_id = None
    relationship_new_edge_id = None
    relationship_left_table = None
    relationship_left_columns = None
    relationship_right_table = None
    relationship_right_columns = None
    relationship_join_operator = None
    relationship_join_type = None
    relationship_cardinality = None
    relationship_fanout_guard = None
    relationship_mandatory_predicates = None
    relationship_temporal = None
    relationship_meaning = None
    relationship_intent_tags = None
    relationship_usage_notes = None
    relationship_weight = None
    relationship_domain = None
    relationship_owner = None
    relationship_replaced_by = None
    relationship_save_button = None
    proposals_message = None
    proposals_box = None
    holder: dict[str, _AdminUi] = {}
    panels: dict[str, Any] = {}
    section_buttons: list[tuple[str, Any]] = []
    with ui.element("div").classes("admin-page").props("id=ac"):
        with ui.element("header").classes("topbar"):
            with ui.element("div").classes("brand"):
                with ui.element("span").classes("brand-mark"):
                    ui.icon("admin_panel_settings")
                with ui.element("div"):
                    ui.label(ADMIN_TITLE).classes("brand-title")
                    ui.label(ADMIN_SUBTITLE).classes("brand-sub")
            with ui.element("div").classes("topbar-meta"):
                ui.link("К агенту", "/").classes("logout")
        status = ui.label(ADMIN_CHECKING_MESSAGE).classes("admin-status")
        status.props("aria-live=polite")
        with ui.element("div").classes("admin-layout") as sections:
            with ui.element("nav").classes("admin-nav"):
                ui.label(ADMIN_NAV_TITLE).classes("admin-nav-title")
                for name in ADMIN_SECTIONS:
                    section_buttons.append(
                        (
                            name,
                            ui.button(
                                name,
                                on_click=lambda n=name: holder["page"].show_section(n),
                                color=None,
                            )
                            .props("flat no-caps")
                            .classes(
                                "admin-nav-btn" + (" active" if name == ADMIN_SECTIONS[0] else "")
                            ),
                        )
                    )
            with ui.element("div").classes("admin-content"):
                for name in ADMIN_SECTIONS:
                    with ui.element("section").classes("admin-panel") as panel:
                        panels[name] = panel
                        panel.set_visibility(name == ADMIN_SECTIONS[0])
                        ui.label(name).classes("admin-section-title")
                        if name == ADMIN_USERS_SECTION:
                            message = ui.label().classes("admin-message")
                            message.set_visibility(False)
                            with ui.element("div").classes("admin-form-row"):
                                create_user = _admin_field_input(ADMIN_USER_LOGIN_LABEL)
                                create_password = _admin_field_input(
                                    ADMIN_USER_PASSWORD_LABEL, password=True
                                )
                                _admin_button(
                                    ADMIN_CREATE_USER_BUTTON,
                                    lambda: holder["page"]._create_user(),
                                    ADMIN_BUTTON_PRIMARY,
                                )
                            users_box = ui.column().classes("w-full admin-users")
                        elif name == ADMIN_PERMISSIONS_SECTION:
                            permissions_message = ui.label().classes("admin-message")
                            permissions_message.set_visibility(False)
                            permissions_roles_label = ui.label().classes("admin-muted")
                            ui.label(ADMIN_PERMISSION_HINT).classes("admin-muted")
                            with ui.element("div").classes("admin-form-row"):
                                permission_role = _admin_field_select(
                                    [], label=ADMIN_PERMISSION_ROLE_LABEL
                                )
                                permission_table = _admin_field_input(ADMIN_PERMISSION_TABLE_LABEL)
                                permission_columns = _admin_field_input(
                                    ADMIN_PERMISSION_COLUMNS_LABEL
                                )
                                _admin_button(
                                    ADMIN_PERMISSION_SAVE_BUTTON,
                                    lambda: holder["page"]._save_permission(),
                                    ADMIN_BUTTON_PRIMARY,
                                )
                            permissions_box = ui.column().classes("w-full admin-permissions")
                        elif name == ADMIN_CATALOG_SECTION:
                            with ui.element("div").classes("admin-panel-head"):
                                with ui.element("div").classes("admin-panel-head-main"):
                                    catalog_badge = ui.label().classes("admin-badge")
                                    catalog_badge.set_visibility(False)
                                    schema_details = ui.label().classes("admin-muted")
                                    schema_details.set_visibility(False)
                                _admin_button(
                                    ADMIN_CATALOG_REFRESH_BUTTON,
                                    lambda: holder["page"]._start_refresh(),
                                    ADMIN_BUTTON_PRIMARY,
                                )
                            ui.label(ADMIN_REFRESH_TITLE).classes("admin-group-title")
                            refresh_message = ui.label().classes("admin-message")
                            refresh_message.set_visibility(False)
                            refresh_box = ui.column().classes("w-full admin-refresh-jobs")
                            catalog_message = ui.label().classes("admin-message")
                            catalog_message.set_visibility(False)
                            with ui.element("div").classes("admin-group"):
                                ui.label(ADMIN_CATALOG_FORM_TITLE).classes("admin-group-title")
                                ui.label(ADMIN_CATALOG_ADD_HINT).classes("admin-group-hint")
                                with ui.element("div").classes("admin-form-grid"):
                                    catalog_table = _admin_field_input(ADMIN_CATALOG_TABLE_LABEL)
                                    catalog_display_name = _admin_field_input(
                                        ADMIN_CATALOG_DISPLAY_NAME_LABEL
                                    )
                                    catalog_description = _admin_field_input(
                                        ADMIN_CATALOG_DESCRIPTION_LABEL
                                    )
                                    catalog_aliases = _admin_field_input(
                                        ADMIN_CATALOG_ALIASES_LABEL
                                    )
                                with ui.element("div").classes("admin-form-actions"):
                                    _admin_button(
                                        ADMIN_CATALOG_SAVE_BUTTON,
                                        lambda: holder["page"]._save_catalog(),
                                        ADMIN_BUTTON_PRIMARY,
                                    )
                                    _admin_button(
                                        ADMIN_CATALOG_ADD_TABLE_BUTTON,
                                        lambda: holder["page"]._add_catalog(),
                                    )
                            catalog_box = ui.column().classes("w-full admin-catalog")
                        elif name == ADMIN_RELATIONSHIPS_SECTION:
                            relationship_message = ui.label().classes("admin-message")
                            relationship_message.set_visibility(False)
                            relationship_refresh_status = ui.label(
                                ADMIN_RELATIONSHIPS_REFRESH_HINT
                            ).classes("admin-muted")
                            with ui.element("div").classes("admin-group"):
                                ui.label(ADMIN_RELATIONSHIPS_FILTERS_TITLE).classes(
                                    "admin-group-title"
                                )
                                with ui.element("div").classes("admin-form-row"):
                                    relationship_filter_status = _admin_field_select(
                                        list(ADMIN_RELATIONSHIP_STATUS_FILTER_OPTIONS),
                                        value="",
                                        label=ADMIN_RELATIONSHIPS_FILTER_STATUS_LABEL,
                                    )
                                    relationship_filter_table = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_FILTER_TABLE_LABEL
                                    )
                                    relationship_filter_domain = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_FILTER_DOMAIN_LABEL
                                    )
                                    with ui.element("div").classes("admin-form-actions"):
                                        _admin_button(
                                            ADMIN_RELATIONSHIPS_FILTER_BUTTON,
                                            lambda: holder["page"]._apply_relationship_filters(),
                                            ADMIN_BUTTON_PRIMARY,
                                        )
                                        _admin_button(
                                            ADMIN_RELATIONSHIPS_FILTER_RESET_BUTTON,
                                            lambda: holder["page"]._clear_relationship_filters(),
                                        )
                            relationships_box = ui.column().classes("w-full admin-relationships")
                            with ui.element("div").classes("admin-group"):
                                ui.label(ADMIN_RELATIONSHIPS_FORM_TITLE).classes(
                                    "admin-group-title"
                                )
                                ui.label(ADMIN_RELATIONSHIPS_REPLACE_WARNING).classes(
                                    "admin-warning"
                                )
                                ui.label(ADMIN_RELATIONSHIPS_GROUP_EDGE).classes(
                                    "admin-group-title"
                                )
                                with ui.element("div").classes("admin-form-grid"):
                                    relationship_edge_id = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_EDGE_ID_LABEL
                                    )
                                    relationship_new_edge_id = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_NEW_EDGE_ID_LABEL
                                    )
                                ui.label(ADMIN_RELATIONSHIPS_GROUP_TABLES).classes(
                                    "admin-group-title"
                                )
                                with ui.element("div").classes("admin-form-grid"):
                                    relationship_left_table = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_LEFT_TABLE_LABEL
                                    )
                                    relationship_left_columns = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_LEFT_COLUMNS_LABEL
                                    )
                                    relationship_right_table = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_RIGHT_TABLE_LABEL
                                    )
                                    relationship_right_columns = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_RIGHT_COLUMNS_LABEL
                                    )
                                ui.label(ADMIN_RELATIONSHIPS_GROUP_JOIN).classes(
                                    "admin-group-title"
                                )
                                with ui.element("div").classes("admin-form-grid"):
                                    relationship_join_operator = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_JOIN_OPERATOR_LABEL, value="="
                                    )
                                    relationship_join_type = _admin_field_select(
                                        list(ADMIN_RELATIONSHIP_JOIN_TYPE_OPTIONS),
                                        value="inner",
                                        label=ADMIN_RELATIONSHIPS_JOIN_TYPE_LABEL,
                                    )
                                    relationship_cardinality = _admin_field_select(
                                        list(ADMIN_RELATIONSHIP_CARDINALITY_OPTIONS),
                                        value="n:1",
                                        label=ADMIN_RELATIONSHIPS_CARDINALITY_LABEL,
                                    )
                                    relationship_fanout_guard = ui.checkbox(
                                        ADMIN_RELATIONSHIPS_FANOUT_LABEL
                                    ).classes("admin-checkbox")
                                ui.label(ADMIN_RELATIONSHIPS_GROUP_MEANING).classes(
                                    "admin-group-title"
                                )
                                with ui.element("div").classes("admin-form-grid"):
                                    relationship_mandatory_predicates = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_PREDICATES_LABEL, value="{}"
                                    )
                                    relationship_temporal = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_TEMPORAL_LABEL, value="null"
                                    )
                                    relationship_meaning = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_MEANING_LABEL
                                    )
                                    relationship_intent_tags = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_TAGS_LABEL
                                    )
                                    relationship_usage_notes = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_NOTES_LABEL
                                    )
                                ui.label(ADMIN_RELATIONSHIPS_GROUP_META).classes(
                                    "admin-group-title"
                                )
                                with ui.element("div").classes("admin-form-grid"):
                                    relationship_weight = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_WEIGHT_LABEL, value="1.0"
                                    )
                                    relationship_domain = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_DOMAIN_LABEL
                                    )
                                    relationship_owner = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_OWNER_LABEL
                                    )
                                    relationship_replaced_by = _admin_field_input(
                                        ADMIN_RELATIONSHIPS_REPLACED_BY_LABEL
                                    )
                                with ui.element("div").classes("admin-form-actions"):
                                    relationship_save_button = _admin_button(
                                        ADMIN_RELATIONSHIPS_CREATE_BUTTON,
                                        lambda: holder["page"]._save_relationship(),
                                        ADMIN_BUTTON_PRIMARY,
                                    )
                                    _admin_button(
                                        ADMIN_RELATIONSHIPS_RESET_FORM_BUTTON,
                                        lambda: holder["page"]._reset_relationship_form(),
                                    )
                        elif name == ADMIN_PROPOSALS_SECTION:
                            proposals_message = ui.label().classes("admin-message")
                            proposals_message.set_visibility(False)
                            proposals_box = ui.column().classes("w-full admin-proposals")
                        else:
                            ui.label(ADMIN_STUB_MESSAGE).classes("admin-empty")
        sections.set_visibility(False)
    page = _AdminUi(
        status=status,
        sections=sections,
        message=message,
        users_box=users_box,
        create_user=create_user,
        create_password=create_password,
        permissions_message=permissions_message,
        permissions_roles_label=permissions_roles_label,
        permissions_box=permissions_box,
        permission_role=permission_role,
        permission_table=permission_table,
        permission_columns=permission_columns,
        catalog_message=catalog_message,
        catalog_badge=catalog_badge,
        schema_details=schema_details,
        catalog_box=catalog_box,
        catalog_table=catalog_table,
        catalog_display_name=catalog_display_name,
        catalog_description=catalog_description,
        catalog_aliases=catalog_aliases,
        refresh_message=refresh_message,
        refresh_box=refresh_box,
        relationship_message=relationship_message,
        relationship_refresh_status=relationship_refresh_status,
        relationships_box=relationships_box,
        relationship_filter_status=relationship_filter_status,
        relationship_filter_table=relationship_filter_table,
        relationship_filter_domain=relationship_filter_domain,
        relationship_edge_id=relationship_edge_id,
        relationship_new_edge_id=relationship_new_edge_id,
        relationship_left_table=relationship_left_table,
        relationship_left_columns=relationship_left_columns,
        relationship_right_table=relationship_right_table,
        relationship_right_columns=relationship_right_columns,
        relationship_join_operator=relationship_join_operator,
        relationship_join_type=relationship_join_type,
        relationship_cardinality=relationship_cardinality,
        relationship_fanout_guard=relationship_fanout_guard,
        relationship_mandatory_predicates=relationship_mandatory_predicates,
        relationship_temporal=relationship_temporal,
        relationship_meaning=relationship_meaning,
        relationship_intent_tags=relationship_intent_tags,
        relationship_usage_notes=relationship_usage_notes,
        relationship_weight=relationship_weight,
        relationship_domain=relationship_domain,
        relationship_owner=relationship_owner,
        relationship_replaced_by=relationship_replaced_by,
        relationship_save_button=relationship_save_button,
        proposals_message=proposals_message,
        proposals_box=proposals_box,
        panels=panels,
        section_buttons=section_buttons,
    )
    holder["page"] = page
    client = ui.context.client
    ui.on(EVENT_ADMIN_WHOAMI, _on_admin_whoami)
    ui.on(EVENT_ADMIN_RESULT, _on_admin_result)
    _ADMIN_UI[client.id] = page
    client.on_delete(lambda: _ADMIN_UI.pop(client.id, None))
    ui.timer(ADMIN_WHOAMI_DELAY_S, lambda: ui.run_javascript("checkAdmin()"), once=True)


def _on_admin_whoami(event: Any) -> None:
    """Результат `GET /api/admin/whoami` из браузера → экран каркаса."""
    client = ui.context.client
    page = _ADMIN_UI.get(client.id)
    if page is None:
        return
    args = getattr(event, "args", None)
    if isinstance(args, list) and args:
        args = args[0]
    status = args.get("status") if isinstance(args, dict) else ADMIN_NETWORK_ERROR_STATUS
    if status == ADMIN_HTTP_OK:
        page.show_admin()
    elif status == ADMIN_HTTP_FORBIDDEN:
        page.show_forbidden()
    else:
        page.show_unavailable()


def _on_admin_result(event: Any) -> None:
    """Результат fetch админ-раздела из браузера → обновление состояния/экрана."""
    client = ui.context.client
    page = _ADMIN_UI.get(client.id)
    if page is None:
        return
    args = getattr(event, "args", None)
    if isinstance(args, list) and args:
        args = args[0]
    if not isinstance(args, dict):
        return
    command = page.handle_result(args)
    if command:
        ui.run_javascript(command)


def _on_agent_event(event: Any) -> None:
    """Единый обработчик событий браузера: диспетчеризация по client id."""
    client = ui.context.client
    page = _PAGE_UI.get(client.id)
    if page is None:
        return
    args = getattr(event, "args", None)
    if isinstance(args, list) and args:
        args = args[0]
    if isinstance(args, dict):
        page.handle(args)


_PAGE_UI: dict[str, _PageUi] = {}


def _runtime(request: Request) -> FrontendRuntime:
    return request.app.state.runtime


def _session_id(request: Request) -> str | None:
    return request.cookies.get(COOKIE_SESSION)


def _auth_cookie(request: Request) -> str | None:
    # Имя — из Settings (AUTH_COOKIE_NAME): та же настройка, что у сервиса auth.
    return request.cookies.get(_runtime(request).settings.auth_cookie_name)


def main() -> int:
    """`python -m apps.frontend` — один worker (R5): сессии и страницы в памяти."""
    runtime = FrontendRuntime.build()
    app = create_app(runtime=runtime)
    uvicorn.run(
        app,
        host=runtime.settings.frontend_host,
        port=runtime.settings.frontend_port,
        log_config=None,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
