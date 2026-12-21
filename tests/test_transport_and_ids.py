"""Transport failures, retries, idempotency keys, error fields and default ids."""

from __future__ import annotations

import hashlib
import http.client
import io
import json
from email.message import Message
from unittest import mock
from urllib import error as urlerror

import pytest

from sightradar import NotFoundError, SightRadar, SightRadarError
from sightradar import client as client_mod


class _Resp:
    def __init__(self, payload, status=200):
        self.status = status
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _http_error(status, payload, headers=None):
    msg = Message()
    for k, v in (headers or {}).items():
        msg[k] = v
    return urlerror.HTTPError(
        "https://api.sightradar.com/x", status, "err", msg,
        io.BytesIO(json.dumps(payload).encode()),
    )


def _script(*outcomes):
    """urlopen stand-in: each call takes the next outcome (raise or return)."""
    calls = {"n": 0, "reqs": []}

    def fake(req, timeout=None):
        calls["reqs"].append(req)
        out = outcomes[min(calls["n"], len(outcomes) - 1)]
        calls["n"] += 1
        if isinstance(out, BaseException):
            raise out
        return out

    return calls, mock.patch("sightradar.client.urlrequest.urlopen", fake)


@pytest.fixture(autouse=True)
def _no_sleep():
    with mock.patch("sightradar.client.time.sleep"):
        yield


# -- transport failures ---------------------------------------------------------


@pytest.mark.parametrize(
    "exc",
    [
        TimeoutError("timed out"),
        ConnectionResetError("reset"),
        http.client.RemoteDisconnected("closed"),
        http.client.IncompleteRead(b"x", 10),
        urlerror.URLError("dns"),
    ],
)
def test_transport_failure_is_a_sightradar_error(exc):
    calls, patch = _script(exc)
    with patch, pytest.raises(SightRadarError) as info:
        SightRadar(api_key="frs_test").wallet()
    assert info.value.status_code is None
    assert calls["n"] == 1  # retries are off by default


def test_get_retries_a_read_timeout():
    calls, patch = _script(TimeoutError("timed out"), _Resp({"balance_usd": 5}))
    with patch:
        SightRadar(api_key="frs_test", max_retries=2).wallet()
    assert calls["n"] == 2


def test_keyed_post_retries_a_dropped_connection_with_the_same_key():
    calls, patch = _script(
        http.client.RemoteDisconnected("closed"),
        _Resp({"collection_id": "c", "indexed": 1}),
    )
    with patch:
        SightRadar(api_key="frs_test", max_retries=1).index(
            "c", url="https://x/a.jpg", photo_id="p1", idempotency_key="k-1"
        )
    assert calls["n"] == 2
    keys = [r.get_header("Idempotency-key") for r in calls["reqs"]]
    assert keys == ["k-1", "k-1"]


def test_unkeyed_post_is_not_retried_after_a_timeout():
    calls, patch = _script(TimeoutError("timed out"), _Resp({}))
    with patch, pytest.raises(SightRadarError):
        SightRadar(api_key="frs_test", max_retries=3).index(
            "c", url="https://x/a.jpg", photo_id="p1"
        )
    assert calls["n"] == 1


def test_504_is_retried_for_a_get():
    calls, patch = _script(_http_error(504, {"error": "engine timeout"}), _Resp({}))
    with patch:
        SightRadar(api_key="frs_test", max_retries=1).wallet()
    assert calls["n"] == 2


# -- idempotency keys ---------------------------------------------------------------


@pytest.mark.parametrize("blank", ["", "   ", "\t"])
def test_blank_key_sends_no_header_and_turns_on_no_retries(blank):
    calls, patch = _script(_http_error(503, {"error": "busy"}), _Resp({}))
    with patch, pytest.raises(SightRadarError):
        SightRadar(api_key="frs_test", max_retries=3).index(
            "c", url="https://x/a.jpg", photo_id="p1", idempotency_key=blank
        )
    assert calls["n"] == 1
    assert calls["reqs"][0].get_header("Idempotency-key") is None


def test_key_is_trimmed():
    calls, patch = _script(_Resp({}))
    with patch:
        SightRadar(api_key="frs_test").index(
            "c", url="https://x/a.jpg", photo_id="p1", idempotency_key="  k-2 "
        )
    assert calls["reqs"][0].get_header("Idempotency-key") == "k-2"


# -- error fields -----------------------------------------------------------------


def test_error_carries_code_retry_after_and_body():
    payload = {"error": "photo is being indexed", "error_code": "index_in_progress"}
    calls, patch = _script(_http_error(409, payload, {"Retry-After": "2"}))
    with patch, pytest.raises(SightRadarError) as info:
        SightRadar(api_key="frs_test").index("c", url="https://x/a.jpg", photo_id="p1")
    e = info.value
    assert (e.status_code, e.code, e.retry_after) == (409, "index_in_progress", 2.0)
    assert e.message == "photo is being indexed"
    assert e.body == payload


def test_error_code_falls_back_to_error_detail_and_detail_message():
    payload = {"detail": "bad field", "error_detail": {"code": "invalid_request"}}
    calls, patch = _script(_http_error(422, payload))
    with patch, pytest.raises(SightRadarError) as info:
        SightRadar(api_key="frs_test").wallet()
    assert info.value.code == "invalid_request"
    assert info.value.message == "bad field"


def test_error_code_falls_back_to_top_level_code_for_the_two_409s():
    payload = {"error": "collection is not writable", "code": "collection_not_writable"}
    calls, patch = _script(_http_error(409, payload))
    with patch, pytest.raises(SightRadarError) as info:
        SightRadar(api_key="frs_test").index("c", url="https://x/a.jpg", photo_id="p1")
    assert info.value.code == "collection_not_writable"
    assert info.value.docs_url is None


def test_error_carries_docs_url_and_ignores_empty_codes():
    payload = {
        "error": "no photo to restore",
        "error_code": "",
        "error_detail": {
            "code": "photo_not_found",
            "docs_url": "https://sightradar.com/docs/errors#photo_not_found",
        },
    }
    calls, patch = _script(_http_error(404, payload))
    with patch, pytest.raises(NotFoundError) as info:
        SightRadar(api_key="frs_test").restore_photo("c", "p1")
    assert info.value.code == "photo_not_found"
    assert info.value.docs_url == "https://sightradar.com/docs/errors#photo_not_found"


# -- default ids and multipart --------------------------------------------------------


def _field(body: bytes, name: str) -> bytes:
    marker = f'name="{name}"\r\n\r\n'.encode()
    start = body.index(marker) + len(marker)
    return body[start:body.index(b"\r\n", start)]


def test_file_index_sends_the_engine_content_id_and_a_stable_body():
    image = b"\xff\xd8 some jpeg bytes"
    calls, patch = _script(_Resp({"collection_id": "c", "indexed": 1}))
    sr = SightRadar(api_key="frs_test")
    with patch:
        sr.index("c", file=image)
        sr.index("c", file=image)
    a, b = (r.data for r in calls["reqs"])
    assert _field(a, "photoId") == hashlib.sha256(image).hexdigest()[:32].encode()
    # Same file -> byte-identical body (no random boundary).
    assert a == b
    assert calls["reqs"][0].get_header("Content-type") == calls["reqs"][1].get_header(
        "Content-type"
    )


def test_explicit_photo_id_wins():
    calls, patch = _script(_Resp({}))
    with patch:
        SightRadar(api_key="frs_test").index("c", file=b"img", photo_id="mine")
    assert _field(calls["reqs"][0].data, "photoId") == b"mine"


@pytest.mark.parametrize(
    "call",
    [
        lambda sr: sr.index("c", url="https://x/a.jpg", photo_id="album/1.jpg"),
        lambda sr: sr.index("c", file=b"img", photo_id="a/b"),
        lambda sr: sr.register_selfie("c", "u/1", url="https://x/a.jpg"),
        lambda sr: sr.register_selfie("c", "u1", file=b"img", selfie_id="s/1"),
    ],
)
def test_new_ids_with_a_slash_are_refused_before_upload(call):
    calls, patch = _script(_Resp({}))
    with patch, pytest.raises(SightRadarError, match="must not contain '/'"):
        call(SightRadar(api_key="frs_test"))
    assert calls["n"] == 0


def test_multipart_filename_cannot_break_the_header():
    body, _ = client_mod._multipart_body('a"b\r\nX-Evil: 1.jpg', b"img", None)
    assert b"\r\nX-Evil" not in body
    assert b'filename="a%22bX-Evil: 1.jpg"' in body
