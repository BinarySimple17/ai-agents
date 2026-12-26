"""Страница админки frontend: `/admin` — разделы пользователей, прав, каталога, связей, заявок."""

from __future__ import annotations

import json
import math
from dataclasses import dataclass, field
from typing import Any

from fastapi import Request
from fastapi.responses import RedirectResponse
from nicegui import ui
from nicegui.elements.mixins.text_element import TextElement

from apps.admin_common import ADMIN_CSRF_HEADER, ADMIN_CSRF_VALUE
from apps.frontend_common import _BASE_STYLE, ACCENT_COLOR, _auth_cookie, _runtime, _session_id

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


def register_admin_page() -> None:
    """Регистрирует `/admin` (вызывается один раз из `frontend._register_pages`)."""

    @ui.page("/admin")
    def admin_page(request: Request) -> Any:
        """Каркас админки (S11025/ADR-015): вход — как у `/`, доступ — по API."""
        host_runtime = _runtime(request)
        sid = _session_id(request) or getattr(request.state, "frontend_settings_sid", None)
        if host_runtime.identity_token(session_id=sid, auth_cookie=_auth_cookie(request)) is None:
            return RedirectResponse("/login", status_code=303)
        _build_admin_ui()
        return None
