"""Errors keep the gateway's stable error code and docs link, and photo restore
answers 404 photo_not_found when there is nothing to restore."""

from __future__ import annotations

import io
import json
from unittest import mock
from urllib import error as urlerror

import pytest

from sightradar import (
    AuthenticationError,
    InsufficientCreditsError,
    NotFoundError,
    SightRadar,
    SightRadarError,
)

from test_wire_format import _capture


def _http_error(status, body):
    raw = body if isinstance(body, bytes) else json.dumps(body).encode()
    return urlerror.HTTPError(
        "https://api.sightradar.com/x", status, "err", hdrs=None, fp=io.BytesIO(raw)
    )


def _fail_with(status, body):
    return mock.patch(
        "sightradar.client.urlrequest.urlopen",
        side_effect=lambda *a, **k: (_ for _ in ()).throw(_http_error(status, body)),
    )


def test_error_keeps_error_code_and_docs_url():
    body = {
        "error": "insufficient credits",
        "error_code": "insufficient_credits",
        "error_detail": {
            "code": "insufficient_credits",
            "message": "insufficient credits",
            "docs_url": "https://sightradar.com/docs/errors#insufficient_credits",
        },
    }
    sr = SightRadar(api_key="frs_test")
    with _fail_with(402, body), pytest.raises(InsufficientCreditsError) as ei:
        sr.wallet()
    e = ei.value
    assert e.message == "insufficient credits"
    assert e.status_code == 402
    assert e.error_code == "insufficient_credits"
    assert e.docs_url == "https://sightradar.com/docs/errors#insufficient_credits"
    assert str(e) == "[402] insufficient credits"


def test_error_code_falls_back_to_detail_then_top_level_code():
    sr = SightRadar(api_key="frs_test")
    with _fail_with(502, {"error": "x", "error_detail": {"code": "engine_unavailable"}}), pytest.raises(SightRadarError) as ei:
        sr.wallet()
    assert ei.value.error_code == "engine_unavailable"
    assert ei.value.docs_url is None

    with _fail_with(409, {"error": "collection has photos", "code": "confirmation_required"}), pytest.raises(SightRadarError) as ei:
        sr.delete_collection("c")
    assert ei.value.status_code == 409
    assert ei.value.error_code == "confirmation_required"

    # error_code wins when the fields disagree.
    with _fail_with(400, {"error": "x", "error_code": "a", "error_detail": {"code": "b"}, "code": "c"}), pytest.raises(SightRadarError) as ei:
        sr.wallet()
    assert ei.value.error_code == "a"


def test_error_without_code_leaves_attributes_none():
    sr = SightRadar(api_key="frs_test")
    with _fail_with(401, {"error": "invalid api key"}), pytest.raises(AuthenticationError) as ei:
        sr.wallet()
    assert ei.value.message == "invalid api key"
    assert ei.value.error_code is None and ei.value.docs_url is None

    with _fail_with(502, b"<html>bad gateway</html>"), pytest.raises(SightRadarError) as ei:
        sr.wallet()
    assert ei.value.status_code == 502
    assert ei.value.message == "<html>bad gateway</html>"
    assert ei.value.error_code is None


def test_existing_positional_constructor_still_works():
    e = NotFoundError("gone", 404)
    assert e.status_code == 404 and e.error_code is None and e.docs_url is None


def test_restore_photo_success_returns_restored_faces():
    seen, patch = _capture(
        {"restored": True, "collection_id": "c", "photo_id": "p1", "found": True, "restored_faces": 3}
    )
    sr = SightRadar(api_key="frs_test")
    with patch:
        r = sr.restore_photo("c", "p1")
    assert seen["method"] == "POST"
    assert seen["path"] == "/v1/collections/c/photos/p1/restore"
    assert r["restored"] is True and r["found"] is True and r["restored_faces"] == 3


def test_restore_photo_nothing_to_restore_raises_photo_not_found():
    body = {
        "error": "nothing to restore for this photo",
        "error_code": "photo_not_found",
        "error_detail": {
            "code": "photo_not_found",
            "message": "nothing to restore for this photo",
            "docs_url": "https://sightradar.com/docs/errors#photo_not_found",
        },
        "found": False,
        "collection_id": "c",
        "photo_id": "p1",
    }
    sr = SightRadar(api_key="frs_test")
    with _fail_with(404, body), pytest.raises(NotFoundError) as ei:
        sr.restore_photo("c", "p1")
    assert ei.value.status_code == 404
    assert ei.value.error_code == "photo_not_found"
    assert ei.value.docs_url == "https://sightradar.com/docs/errors#photo_not_found"

    # A missing collection is also a 404, told apart by the code.
    with _fail_with(404, {"error": "collection not found"}), pytest.raises(NotFoundError) as ei:
        sr.restore_photo("c", "p1")
    assert ei.value.message == "collection not found"
    assert ei.value.error_code != "photo_not_found"
