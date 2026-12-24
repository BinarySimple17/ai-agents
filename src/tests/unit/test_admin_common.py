"""Юнит-тесты общего CSRF/Origin-чека админ-контура (S11026, ADR-015 v1.1).

Проверяется чистая `csrf_allowed`: same-origin `Origin`, `Origin: null` → отказ,
fallback на `Referer`, обязательный `X-Admin-CSRF: 1`, GET/HEAD без требования.
"""

from __future__ import annotations

import pytest

from apps.admin_common import ADMIN_CSRF_VALUE, csrf_allowed


@pytest.mark.parametrize("method", ["GET", "HEAD"])
def test_safe_methods_do_not_require_csrf(method: str) -> None:
    assert csrf_allowed(
        method=method,
        csrf_header=None,
        origin=None,
        referer=None,
        expected_origin_value="http://127.0.0.1:8088",
    )


def test_mutation_requires_header_and_same_origin() -> None:
    expected = "http://127.0.0.1:8088"
    assert csrf_allowed(
        method="POST",
        csrf_header=ADMIN_CSRF_VALUE,
        origin="http://127.0.0.1:8088",
        referer=None,
        expected_origin_value=expected,
    )
    assert not csrf_allowed(
        method="POST",
        csrf_header=None,
        origin=expected,
        referer=None,
        expected_origin_value=expected,
    )
    assert not csrf_allowed(
        method="POST",
        csrf_header=ADMIN_CSRF_VALUE,
        origin="http://evil.example",
        referer=None,
        expected_origin_value=expected,
    )


def test_null_and_missing_origin_rejected() -> None:
    expected = "http://127.0.0.1:8088"
    for origin in ("null", "NULL", "", "   "):
        assert not csrf_allowed(
            method="POST",
            csrf_header=ADMIN_CSRF_VALUE,
            origin=origin,
            referer=None,
            expected_origin_value=expected,
        )
    assert not csrf_allowed(
        method="POST",
        csrf_header=ADMIN_CSRF_VALUE,
        origin=None,
        referer=None,
        expected_origin_value=expected,
    )


def test_referer_fallback_normalized_to_scheme_host() -> None:
    expected = "http://127.0.0.1:8088"
    assert csrf_allowed(
        method="DELETE",
        csrf_header=ADMIN_CSRF_VALUE,
        origin=None,
        referer="http://127.0.0.1:8088/admin?tab=users",
        expected_origin_value=expected,
    )
    assert not csrf_allowed(
        method="DELETE",
        csrf_header=ADMIN_CSRF_VALUE,
        origin=None,
        referer="http://evil.example/admin",
        expected_origin_value=expected,
    )


def test_case_insensitive_host_and_missing_expected_origin() -> None:
    assert csrf_allowed(
        method="POST",
        csrf_header=ADMIN_CSRF_VALUE,
        origin="HTTP://Example.TEST",
        referer=None,
        expected_origin_value="http://example.test",
    )
    assert not csrf_allowed(
        method="POST",
        csrf_header=ADMIN_CSRF_VALUE,
        origin="http://example.test",
        referer=None,
        expected_origin_value=None,
    )
