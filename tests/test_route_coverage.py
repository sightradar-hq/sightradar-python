"""Wire-format tests for the routes added in 1.2.0.

Each test captures the outgoing request and asserts the method, path, query
string and JSON body against what the gateway's OpenAPI spec defines
(https://api.sightradar.com/openapi.json). No network access is needed.
"""

from __future__ import annotations

import io
import json
from unittest import mock
from urllib import error as urlerror
from urllib.parse import parse_qs, urlparse

import pytest

import sightradar
from sightradar import (
    BatchList,
    RequeuePreview,
    RequeueResult,
    SightRadar,
    SightRadarError,
    SubjectDeletion,
    WebhookDeadLetter,
)


class _Resp:
    def __init__(self, status, payload):
        self.status = status
        self._body = json.dumps(payload).encode()

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _capture(payload, status=200):
    seen = {"calls": 0}

    def _side_effect(req, *a, **k):
        seen["calls"] += 1
        seen["method"] = req.get_method()
        u = urlparse(req.full_url)
        seen["path"] = u.path
        seen["query"] = parse_qs(u.query, keep_blank_values=True)
        seen["headers"] = {k.lower(): v for k, v in req.header_items()}
        seen["body"] = req.data
        return _Resp(status, payload)

    return seen, mock.patch("sightradar.client.urlrequest.urlopen", side_effect=_side_effect)


def _client(**kw):
    return SightRadar(api_key="frs_test", **kw)


# -- version ----------------------------------------------------------------


def test_user_agent_reports_the_package_version():
    """1.1.2 shipped with a second, stale version string in client.py, so the
    User-Agent said 1.1.1. There is one value now."""
    from sightradar import _version, client

    assert sightradar.__version__ == _version.__version__ == client.__version__
    seen, patch = _capture({"balance_credits": 1})
    with patch:
        _client().wallet()
    assert seen["headers"]["user-agent"] == f"sightradar-python/{sightradar.__version__}"


# -- collections ------------------------------------------------------------


def test_recreate_collection_posts_without_a_body():
    seen, patch = _capture({"collection_id": "event-2026", "status": "active",
                            "photo_count": 0, "face_count": 0, "selfie_count": 0})
    with patch:
        c = _client().recreate_collection("event-2026")
    assert (seen["method"], seen["path"]) == ("POST", "/v1/collections/event-2026/recreate")
    assert seen["query"] == {} and seen["body"] is None
    assert c.status == "active" and c.face_count == 0


def test_describe_and_metrics_send_verify_only_when_asked():
    sr = _client()
    payload = {"collection_id": "c", "status": "active", "face_count": 3,
               "counts_source": "engine"}
    for call, path in (
        (sr.describe_collection, "/v1/collections/c"),
        (sr.collection_metrics, "/v1/collections/c/metrics"),
    ):
        seen, patch = _capture(payload)
        with patch:
            call("c")
        assert (seen["method"], seen["path"], seen["query"]) == ("GET", path, {})
        seen, patch = _capture(payload)
        with patch:
            got = call("c", verify=True)
        assert seen["path"] == path and seen["query"] == {"verify": ["true"]}
        assert got.counts_source == "engine" and got.face_count == 3


def test_collection_reads_purge_after():
    seen, patch = _capture({"collection_id": "c", "status": "deletion_pending",
                            "purge_after": "2026-12-10T00:00:00Z"})
    with patch:
        c = _client().describe_collection("c")
    assert c.purge_after == "2026-12-10T00:00:00Z" and c.counts_source is None


# -- selfie and user deletes ------------------------------------------------

_SUBJECT = {
    "collection_id": "c", "selfie_id": "s1", "user_id": "u1",
    "deleted": ["p1", "p2"], "deleted_selfie_ids": ["s1"], "deleted_user_ids": ["u1"],
    "unsuccessful": [], "deleted_count": 2, "mode": "immediate",
    "compliance": True, "verified": True, "restorable": False,
}


def test_delete_selfie_path_and_default_query():
    seen, patch = _capture(_SUBJECT)
    with patch:
        r = _client().delete_selfie("c", "selfie 1")
    assert (seen["method"], seen["path"]) == ("DELETE", "/v1/collections/c/selfies/selfie%201")
    assert seen["query"] == {} and seen["body"] is None
    assert isinstance(r, SubjectDeletion)
    assert r.deleted == ["p1", "p2"] and r.deleted_count == 2
    assert r.deleted_selfie_ids == ["s1"] and r.deleted_user_ids == ["u1"]
    assert r.mode == "immediate" and r.verified and not r.restorable
    assert r.unsuccessful == []  # in the spec's response; always empty on a 200


def test_delete_selfie_sends_userId_and_compliance():
    seen, patch = _capture(_SUBJECT)
    with patch:
        r = _client().delete_selfie("c", "s1", user_id="u1", compliance=True)
    assert seen["query"] == {"userId": ["u1"], "compliance": ["true"]}
    assert r.compliance is True


@pytest.mark.parametrize("bad", ["", "   ", ".", ".."])
def test_delete_selfie_rejects_empty_and_dot_ids_before_any_request(bad):
    """An empty userId must never widen the delete to every user's copy, and a
    dot segment must never reach the wire where it could become another route."""
    seen, patch = _capture(_SUBJECT)
    sr = _client()
    with patch:
        with pytest.raises(SightRadarError):
            sr.delete_selfie("c", bad)
        with pytest.raises(SightRadarError):
            sr.delete_selfie("c", "s1", user_id=bad)
        with pytest.raises(SightRadarError):
            sr.delete_user_selfies("c", bad)
    assert seen["calls"] == 0


def test_delete_user_selfies_path_and_compliance():
    seen, patch = _capture({**_SUBJECT, "selfie_id": None})
    sr = _client()
    with patch:
        sr.delete_user_selfies("c", "user/42")
    assert (seen["method"], seen["path"]) == ("DELETE", "/v1/collections/c/users/user%2F42")
    assert seen["query"] == {}
    with patch:
        r = sr.delete_user_selfies("c", "u1", compliance=True)
    assert seen["query"] == {"compliance": ["true"]}
    assert r.deleted_selfie_ids == ["s1"]


def test_subject_deletion_tolerates_nothing_stored():
    seen, patch = _capture({"collection_id": "c", "deleted": [], "deleted_selfie_ids": [],
                            "deleted_user_ids": [], "unsuccessful": [], "deleted_count": 0,
                            "mode": "immediate", "compliance": False, "verified": True,
                            "restorable": False})
    with patch:
        r = _client().delete_user_selfies("c", "nobody")
    assert r.deleted == [] and r.deleted_count == 0 and r.verified


# -- usage ------------------------------------------------------------------


def test_usage_daily_window_parameters():
    sr = _client()
    seen, patch = _capture({"days": 30, "dates": [], "ops": []})
    with patch:
        sr.usage_daily()
    assert (seen["method"], seen["path"], seen["query"]) == ("GET", "/v1/usage/daily", {})
    with patch:
        sr.usage_daily(7)
    assert seen["query"] == {"days": ["7"]}
    with patch:
        d = sr.usage_daily(from_="2026-11-01", to="2026-11-30")
    assert seen["query"] == {"from": ["2026-11-01"], "to": ["2026-11-30"]}
    assert d["days"] == 30


def test_usage_storage_days():
    sr = _client()
    seen, patch = _capture({"days": 90, "series": [], "total_credits": 0})
    with patch:
        sr.usage_storage()
    assert (seen["method"], seen["path"], seen["query"]) == ("GET", "/v1/usage/storage", {})
    with patch:
        d = sr.usage_storage(365)
    assert seen["query"] == {"days": ["365"]}
    assert d["series"] == []


# -- batches ----------------------------------------------------------------


def test_list_batches_sends_cursor_and_returns_the_next_one():
    sr = _client()
    seen, patch = _capture({
        "batches": [{"batch_id": "b2", "status": "completed", "total_photos": 1, "succeeded": 1}],
        "has_more": True,
        "next_before_created": "2026-11-30T10:00:00.123456Z",
        "next_before_id": "0b0e7a52-1111-4222-8333-444455556666",
    })
    with patch:
        page = sr.list_batches(limit=1)
    assert seen["path"] == "/v1/batches" and seen["query"] == {"limit": ["1"]}
    # Still a plain list of Batch, as in 1.1.x ...
    assert isinstance(page, list) and isinstance(page, BatchList)
    assert len(page) == 1 and page[0].batch_id == "b2" and page[0].done
    # ... that also carries the cursor.
    assert page.has_more is True
    assert page.next_before_created == "2026-11-30T10:00:00.123456Z"

    with patch:
        sr.list_batches(limit=1, before_created=page.next_before_created,
                        before_id=page.next_before_id)
    assert seen["query"] == {
        "limit": ["1"],
        "before_created": ["2026-11-30T10:00:00.123456Z"],
        "before_id": ["0b0e7a52-1111-4222-8333-444455556666"],
    }


def test_list_batches_last_page_has_no_cursor():
    seen, patch = _capture({"batches": [], "has_more": False})
    with patch:
        page = _client().list_batches()
    assert page == [] and page.has_more is False
    assert page.next_before_created is None and page.next_before_id is None
    assert seen["query"] == {}


def test_batch_statuses_posts_batch_ids():
    ids = ["bb237a15-86a2-41d6-af78-a19d4b8f970b", "8c6d8f5d-c8cc-42d2-b04b-4ed45bcebe5e"]
    seen, patch = _capture({"batches": [
        {"batch_id": ids[0], "collection_id": "c", "op": "index", "status": "processing",
         "total_photos": 5, "succeeded": 2, "failed": 0, "pending": 3, "claimed": 0,
         "created_at": "2026-11-30T10:00:00Z"},
    ]})
    with patch:
        out = _client().batch_statuses(ids)
    assert (seen["method"], seen["path"]) == ("POST", "/v1/batches/statuses")
    assert json.loads(seen["body"]) == {"batch_ids": ids}
    assert len(out) == 1 and out[0].pending == 3 and not out[0].done


def test_batch_statuses_of_nothing_is_empty_without_a_request():
    """A retry can requeue nothing (``batch_ids == []``). Polling that result,
    as the README shows, must not raise and must not send the 400-bound body."""
    seen, patch = _capture({"batches": []})
    with patch:
        assert _client().batch_statuses([]) == []
        r = RequeueResult.from_dict({"preview_id": "p", "requeued": 0, "batch_ids": []})
        assert _client().batch_statuses(r.batch_ids) == []
    assert seen["calls"] == 0


def test_list_failed_batch_photos_query():
    sr = _client()
    seen, patch = _capture({
        "photos": [{"batch_id": "b1", "collection_id": "c", "external_id": "img-1",
                    "photo_index": 0, "op": "index", "image_url": "https://x/1.jpg",
                    "reason_code": "image_fetch_failed",
                    "created_at": "2026-11-30T10:00:00Z", "failed_at": "2026-11-30T10:00:04Z"}],
        "has_more": True,
        "next_after_created": "2026-11-30T10:00:00Z",
        "next_after_id": "0b0e7a52-1111-4222-8333-444455556666",
    })
    with patch:
        page = sr.list_failed_batch_photos("image_fetch_failed")
    assert (seen["method"], seen["path"]) == ("GET", "/v1/batches/failed")
    assert seen["query"] == {"reason_code": ["image_fetch_failed"]}
    assert page["photos"][0]["external_id"] == "img-1" and page["has_more"]

    with patch:
        sr.list_failed_batch_photos(
            "image_fetch_failed",
            created_after="2026-11-01T00:00:00Z",
            created_before="2026-12-01T00:00:00Z",
            limit=1000,
            after_created=page["next_after_created"],
            after_id=page["next_after_id"],
        )
    assert seen["query"] == {
        "reason_code": ["image_fetch_failed"],
        "created_after": ["2026-11-01T00:00:00Z"],
        "created_before": ["2026-12-01T00:00:00Z"],
        "limit": ["1000"],
        "after_created": ["2026-11-30T10:00:00Z"],
        "after_id": ["0b0e7a52-1111-4222-8333-444455556666"],
    }
    # JSON only: the SDK never asks for the CSV form.
    assert "format" not in seen["query"]


def test_list_failed_batch_photos_requires_reason_code():
    with pytest.raises(TypeError):
        _client().list_failed_batch_photos()  # type: ignore[call-arg]


def test_empty_reason_code_fails_before_any_request():
    seen, patch = _capture({})
    sr = _client()
    with patch:
        with pytest.raises(SightRadarError):
            sr.list_failed_batch_photos("")
        with pytest.raises(SightRadarError):
            sr.preview_failed_batch_requeue("")
    assert seen["calls"] == 0


_PREVIEW = {
    "preview_id": "8c6d8f5d-c8cc-42d2-b04b-4ed45bcebe5e",
    "preview_expires_at": "2026-12-03T12:10:00Z",
    "reason_code": "insufficient_credits", "selected": 500, "limit": 500,
    "stagger_seconds": 1, "execute": False, "credits_per_photo": 62,
    "estimated_credits": 31000, "balance_credits": 5000000,
    "has_estimated_balance": True,
}


def test_requeue_preview_body_minimal_and_full():
    sr = _client()
    seen, patch = _capture(_PREVIEW)
    with patch:
        p = sr.preview_failed_batch_requeue("insufficient_credits")
    assert (seen["method"], seen["path"]) == ("POST", "/v1/batches/failed/requeue")
    # The gateway rejects unknown fields, so the body must be exactly this.
    assert json.loads(seen["body"]) == {"reason_code": "insufficient_credits", "execute": False}
    assert isinstance(p, RequeuePreview)
    assert p.preview_id == _PREVIEW["preview_id"] and p.selected == 500
    assert p.estimated_credits == 31000 and p.credits_per_photo == 62
    assert p.has_estimated_balance is True

    with patch:
        sr.preview_failed_batch_requeue(
            "retry_exhausted", limit=200, created_after="2026-11-01T00:00:00Z",
            created_before="2026-12-01T00:00:00Z", stagger_seconds=0,
        )
    assert json.loads(seen["body"]) == {
        "reason_code": "retry_exhausted", "execute": False, "limit": 200,
        "created_after": "2026-11-01T00:00:00Z",
        "created_before": "2026-12-01T00:00:00Z",
        "stagger_seconds": 0,  # 0 is a real value and must be sent
    }


def test_requeue_execute_sends_only_preview_id_and_execute():
    """The gateway answers 400 if the execute step carries any scope field."""
    seen, patch = _capture({
        "preview_id": _PREVIEW["preview_id"], "reason_code": "insufficient_credits",
        "preview_selected": 500, "requeued": 497,
        "batch_ids": ["bb237a15-86a2-41d6-af78-a19d4b8f970b"], "execute": True,
    })
    with patch:
        r = _client().execute_failed_batch_requeue(_PREVIEW["preview_id"])
    assert (seen["method"], seen["path"]) == ("POST", "/v1/batches/failed/requeue")
    assert json.loads(seen["body"]) == {"preview_id": _PREVIEW["preview_id"], "execute": True}
    assert "idempotency-key" not in seen["headers"]
    assert isinstance(r, RequeueResult)
    assert (r.preview_selected, r.requeued) == (500, 497)
    assert r.batch_ids == ["bb237a15-86a2-41d6-af78-a19d4b8f970b"]


def test_requeue_execute_needs_a_preview_id():
    seen, patch = _capture({})
    with patch, pytest.raises(SightRadarError):
        _client().execute_failed_batch_requeue("")
    assert seen["calls"] == 0


# -- webhook dead letters ---------------------------------------------------


def test_list_webhook_dead_letters():
    sr = _client()
    seen, patch = _capture({"dead_letters": [{
        "delivery_id": "d1", "webhook_endpoint_id": "we1", "url": "https://h/x",
        "idempotency_key": "k1", "attempts": 8, "failed_at": "2026-11-30T10:00:00Z",
        "last_status_code": 500, "last_error": "http 500",
    }]})
    with patch:
        out = sr.list_webhook_dead_letters()
    assert (seen["method"], seen["path"], seen["query"]) == ("GET", "/v1/webhooks/dead-letters", {})
    assert isinstance(out[0], WebhookDeadLetter)
    assert (out[0].delivery_id, out[0].attempts, out[0].last_status_code) == ("d1", 8, 500)
    with patch:
        sr.list_webhook_dead_letters(limit=200)
    assert seen["query"] == {"limit": ["200"]}


def test_replay_webhook_dead_letters_selected_all_and_none():
    sr = _client()
    seen, patch = _capture({"requeued": 2})
    with patch:
        n = sr.replay_webhook_dead_letters(["d1", "d2"])
    assert (seen["method"], seen["path"]) == ("POST", "/v1/webhooks/dead-letters/replay")
    assert json.loads(seen["body"]) == {"delivery_ids": ["d1", "d2"]}
    assert n == 2

    # No argument: no delivery_ids key at all, which the gateway reads as "all".
    with patch:
        sr.replay_webhook_dead_letters()
    assert json.loads(seen["body"]) == {}

    # An empty list is not "all": the key is sent and nothing is replayed.
    seen, patch = _capture({"requeued": 0})
    with patch:
        n = sr.replay_webhook_dead_letters([])
    assert json.loads(seen["body"]) == {"delivery_ids": []}
    assert n == 0


# -- path encoding ----------------------------------------------------------


def test_new_paths_percent_encode_ids():
    from urllib.parse import quote

    cid = "événement 😀/2026?x"
    enc = quote(cid, safe="")
    sr = _client()
    calls = [
        (lambda: sr.recreate_collection(cid), f"/v1/collections/{enc}/recreate"),
        (lambda: sr.delete_selfie(cid, "s/1"), f"/v1/collections/{enc}/selfies/s%2F1"),
        (lambda: sr.delete_user_selfies(cid, "u?1"), f"/v1/collections/{enc}/users/u%3F1"),
    ]
    for fn, want in calls:
        seen, patch = _capture({})
        with patch:
            fn()
        assert seen["path"] == want, (seen["path"], want)


# -- retry rule -------------------------------------------------------------


def _http_error(code=503):
    return urlerror.HTTPError(
        "https://api.sightradar.com/v1/x", code, "err", hdrs=None,
        fp=io.BytesIO(b'{"error":"busy"}'),
    )


@pytest.mark.parametrize("call", [
    lambda sr: sr.recreate_collection("c"),
    lambda sr: sr.delete_selfie("c", "s1"),
    lambda sr: sr.delete_user_selfies("c", "u1"),
    lambda sr: sr.batch_statuses(["bb237a15-86a2-41d6-af78-a19d4b8f970b"]),
    lambda sr: sr.preview_failed_batch_requeue("internal_error"),
    lambda sr: sr.execute_failed_batch_requeue("8c6d8f5d-c8cc-42d2-b04b-4ed45bcebe5e"),
    lambda sr: sr.replay_webhook_dead_letters(["d1"]),
])
def test_new_mutating_calls_are_never_retried(call):
    """Only GETs and calls with an Idempotency-Key are retried. None of the new
    POST/DELETE calls carries a key, so a 503 must surface after ONE attempt."""
    def _always_503(*a, **k):
        raise _http_error()

    sr = _client(max_retries=3)
    with mock.patch("sightradar.client.time.sleep") as slept, mock.patch(
        "sightradar.client.urlrequest.urlopen", side_effect=_always_503
    ) as opened:
        with pytest.raises(SightRadarError):
            call(sr)
    assert opened.call_count == 1
    slept.assert_not_called()


@pytest.mark.parametrize("call", [
    lambda sr: sr.usage_daily(7),
    lambda sr: sr.usage_storage(),
    lambda sr: sr.list_batches(before_created="2026-11-30T10:00:00Z", before_id="b1"),
    lambda sr: sr.list_failed_batch_photos("image_fetch_failed"),
    lambda sr: sr.list_webhook_dead_letters(),
    lambda sr: sr.describe_collection("c", verify=True),
])
def test_new_reads_are_retried(call):
    seq = [_http_error(), _Resp(200, {})]

    def _side_effect(*a, **k):
        item = seq.pop(0)
        if isinstance(item, Exception):
            raise item
        return item

    sr = _client(max_retries=2)
    with mock.patch("sightradar.client.time.sleep"), mock.patch(
        "sightradar.client.urlrequest.urlopen", side_effect=_side_effect
    ) as opened:
        call(sr)
    assert opened.call_count == 2
