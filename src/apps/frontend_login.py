"""Страница входа frontend: `/login` (dev-выбор пользователя и форма сервиса auth)."""

from __future__ import annotations

from typing import Any
from urllib.parse import quote

from fastapi import Request
from fastapi.responses import RedirectResponse
from nicegui import ui

from apps.frontend_common import _runtime, _session_id, _stream_script
from text_to_sql_agent.composition.frontend_runtime import LOGIN_MODE_AUTH


def register_login_page() -> None:
    """Регистрирует `/login` (вызывается один раз из `frontend._register_pages`)."""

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
