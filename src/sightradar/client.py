"""The synchronous SightRadar API client.

Zero hard dependencies — built on the Python standard library (``urllib``) so it
installs clean anywhere. File uploads use multipart/form-data; URL/GCS-key inputs
use JSON.
"""

from __future__ import annotations

import hashlib
import hmac
import http.client
import io
import json
import mimetypes
import os
import random
import time
from typing import Any, BinaryIO, Dict, List, Optional, Union
from urllib import error as urlerror
from urllib import request as urlrequest
from urllib.parse import quote, urlencode

from ._version import __version__
from .errors import SightRadarError, error_for_status
from .models import (
    Batch,
    BatchList,
    Collection,
    CompareResult,
    DeletionReceipt,
    DeletionStatus,
    DetectResult,
    IndexResult,
    RequeuePreview,
    RequeueResult,
    SearchResult,
    SelfieResult,
    SubjectDeletion,
    Wallet,
    Webhook,
    WebhookDeadLetter,
)

# HTTP statuses that are safe to retry when retries are enabled. A 504 is an
# engine timeout the API refunds, so a retry with the same key is charged once.
_RETRYABLE_STATUSES = frozenset({429, 502, 503, 504})

DEFAULT_BASE_URL = "https://api.sightradar.com"

# A path-or-file the SDK can read bytes from for an upload.
FileLike = Union[str, bytes, BinaryIO, io.IOBase]


class SightRadar:
    """Client for the SightRadar face recognition API.

    Args:
        api_key: Your ``frs_<prefix>_<secret>`` key. Falls back to the
            ``SIGHTRADAR_API_KEY`` environment variable.
        base_url: Override the API base (defaults to the production gateway).
        timeout: Per-request timeout in seconds.
    """

    def __init__(
        self,
        api_key: Optional[str] = None,
        base_url: str = DEFAULT_BASE_URL,
        timeout: float = 30.0,
        max_retries: int = 0,
    ):
        key = api_key or os.environ.get("SIGHTRADAR_API_KEY")
        if not key:
            raise SightRadarError(
                "No API key. Pass api_key=... or set SIGHTRADAR_API_KEY."
            )
        self.api_key = key
        self.base_url = base_url.rstrip("/")
        self.timeout = timeout
        # Opt-in retries: when > 0, retry 429/502/503/504 and transport
        # failures (timeouts, dropped connections) with exponential backoff
        # + jitter, honoring Retry-After. Off (0) by default.
        self.max_retries = max(0, int(max_retries))

    # -- transport ----------------------------------------------------------

    def _headers(self) -> Dict[str, str]:
        return {
            "Authorization": f"Bearer {self.api_key}",
            "User-Agent": f"sightradar-python/{__version__}",
            "Accept": "application/json",
        }

    def _request(
        self,
        method: str,
        path: str,
        *,
        json_body: Optional[Dict[str, Any]] = None,
        raw_body: Optional[bytes] = None,
        content_type: Optional[str] = None,
        query: Optional[Dict[str, Any]] = None,
        idempotency_key: Optional[str] = None,
    ) -> Any:
        url = f"{self.base_url}{path}"
        if query:
            params = {k: v for k, v in query.items() if v is not None}
            if params:
                url = f"{url}?{urlencode(params)}"

        headers = self._headers()
        # A blank key would be sent as an empty header (or not at all), which
        # the API treats as "no key": never let one turn on retries.
        idempotency_key = _clean_key(idempotency_key)
        if idempotency_key is not None:
            headers["Idempotency-Key"] = idempotency_key
        data: Optional[bytes] = None
        if json_body is not None:
            data = json.dumps(json_body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        elif raw_body is not None:
            data = raw_body
            if content_type:
                headers["Content-Type"] = content_type

        # Only retry when it is SAFE: a GET (idempotent by definition) or a
        # mutating call that carries an Idempotency-Key, so a retry can never
        # double-charge or duplicate a resource. Mirrors the Node SDK.
        retryable = self.max_retries > 0 and (
            method == "GET" or idempotency_key is not None
        )
        max_retries = self.max_retries if retryable else 0

        attempt = 0
        while True:
            req = urlrequest.Request(
                url, data=data, method=method, headers=headers
            )
            try:
                with urlrequest.urlopen(req, timeout=self.timeout) as resp:
                    status, body = resp.status, resp.read()
            except urlerror.HTTPError as e:
                # Retry only the designated transient statuses, and only when
                # retries are enabled and attempts remain.
                if e.code in _RETRYABLE_STATUSES and attempt < max_retries:
                    retry_after = _parse_retry_after(
                        e.headers.get("Retry-After") if e.headers else None
                    )
                    # Release the abandoned response's socket before waiting.
                    e.close()
                    time.sleep(_backoff_delay(attempt, retry_after))
                    attempt += 1
                    continue
                try:
                    err_body = e.read()
                except (OSError, http.client.HTTPException):
                    err_body = b""
                self._raise(e.code, err_body, e.headers)
            except (OSError, http.client.HTTPException) as e:
                # URLError (DNS, TLS, refused) and the failures urllib raises
                # outside it: a read timeout while waiting for the answer
                # (TimeoutError), a dropped connection (RemoteDisconnected,
                # ConnectionResetError) or a cut-off body (IncompleteRead).
                # Same retry rule as a 503: a keyed POST that timed out may
                # already have run, and its retry is answered from the key.
                if attempt < max_retries:
                    time.sleep(_backoff_delay(attempt, None))
                    attempt += 1
                    continue
                reason = e.reason if isinstance(e, urlerror.URLError) else repr(e)
                raise SightRadarError(f"request failed: {reason}") from e
            return self._parse(status, body)

    @staticmethod
    def _parse(status: int, body: bytes) -> Any:
        if not body:
            return {}
        try:
            return json.loads(body)
        except json.JSONDecodeError:
            raise SightRadarError(
                f"non-JSON response (status {status})", status
            )

    @staticmethod
    def _raise(status: int, body: bytes, headers: Any = None) -> None:
        message = f"request failed ({status})"
        code: Optional[str] = None
        docs_url: Optional[str] = None
        parsed: Any = None
        try:
            parsed = json.loads(body)
        except (json.JSONDecodeError, ValueError):
            if body:
                message = body.decode("utf-8", "replace")[:300]
        if isinstance(parsed, dict):
            for key in ("error", "detail", "message"):
                if parsed.get(key):
                    message = str(parsed[key])
                    break
            detail = parsed.get("error_detail")
            if not isinstance(detail, dict):
                detail = {}
            # Most errors send error_code; two 409s (confirmation_required,
            # collection_not_writable) send a top-level "code" instead.
            for candidate in (parsed.get("error_code"), detail.get("code"), parsed.get("code")):
                if isinstance(candidate, str) and candidate:
                    code = candidate
                    break
            url = detail.get("docs_url")
            if isinstance(url, str) and url:
                docs_url = url
        retry_after = _parse_retry_after(
            headers.get("Retry-After") if headers is not None else None
        )
        raise error_for_status(
            status,
            message,
            code=code,
            docs_url=docs_url,
            retry_after=retry_after,
            body=parsed if parsed is not None else None,
        )

    # -- multipart ----------------------------------------------------------

    def _multipart(
        self, file: FileLike, fields: Optional[Dict[str, Any]] = None
    ) -> tuple[bytes, str]:
        """Build a multipart/form-data body from a file + optional fields."""
        filename, content = _read_file(file)
        return _multipart_body(filename, content, fields)

    # -- collections --------------------------------------------------------


    def create_collection(self, collection_id: str) -> Collection:
        """Create a collection. Idempotent-ish: a duplicate raises (409)."""
        d = self._request(
            "POST", "/v1/collections", json_body={"collection_id": collection_id}
        )
        return Collection.from_dict(d)

    def list_collections(
        self, *, q: Optional[str] = None, limit: int = 50, offset: int = 0
    ) -> List[Collection]:
        """List your collections (server-side searchable via ``q``)."""
        d = self._request(
            "GET",
            "/v1/collections",
            query={"q": q, "limit": limit, "offset": offset},
        )
        items = d.get("collections", d) if isinstance(d, dict) else d
        return [Collection.from_dict(c) for c in (items or [])]

    def describe_collection(
        self, collection_id: str, *, verify: bool = False
    ) -> Collection:
        """Describe a collection with its photo, face and selfie counts.

        ``verify=True`` forces a live engine read of the counts instead of the
        gateway's count registry (``counts_source`` becomes ``"engine"``).
        """
        d = self._request(
            "GET",
            f"/v1/collections/{_seg(collection_id)}",
            query={"verify": "true"} if verify else None,
        )
        return Collection.from_dict(d)

    def delete_collection(
        self,
        collection_id: str,
        *,
        immediate: bool = False,
        compliance: bool = False,
        intent: Optional[str] = None,
    ) -> DeletionReceipt:
        """Schedule an asynchronous cascade delete of a collection.

        By default this is a SOFT delete: its faces disappear from
        search and from the API at once, and :meth:`restore_collection` undoes
        it until ``purge_after`` (7 days by default); after that it can never be
        restored. Pass ``immediate=True`` to skip the grace
        window (not restorable), or ``compliance=True`` to also record the
        GDPR/BIPA request in your audit trail (implies immediate). The
        encrypted files behind deleted faces are not erased yet. Pass ``intent="erase"`` to
        confirm a plain delete of a non-empty collection when the account has
        the destructive-intent guard enforced. Returns 202 with a workflow id;
        poll :meth:`deletion_status` for authoritative progress.
        """
        query: Dict[str, Any] = {}
        if immediate:
            query["immediate"] = "true"
        if compliance:
            query["compliance"] = "true"
        if intent:
            query["intent"] = intent
        d = self._request(
            "DELETE", f"/v1/collections/{_seg(collection_id)}", query=query or None
        )
        return DeletionReceipt.from_dict(d)

    def restore_collection(self, collection_id: str) -> Dict[str, Any]:
        """Undo a soft delete while the collection is still in its grace window."""
        return self._request("POST", f"/v1/collections/{_seg(collection_id)}/restore")

    def recreate_collection(self, collection_id: str) -> Collection:
        """Bring back a fully deleted collection as a new, empty one under the same id.

        Works only once the deletion has completed (``status == "deleted"``).
        Nothing from before the delete comes back: index the photos you still
        need again. Raises (409) while the collection is active, still being
        deleted, was deleted as compliance-class, or has earlier work still
        queued. For a soft delete in its grace window use
        :meth:`restore_collection` instead. Free.
        """
        d = self._request("POST", f"/v1/collections/{_seg(collection_id)}/recreate")
        return Collection.from_dict(d)

    def deletion_status(self, collection_id: str) -> DeletionStatus:
        """Authoritative status of an asynchronous collection deletion.

        Poll until ``phase == "completed"`` and ``verified_zero`` is true before
        treating the delete as complete: the faces and selfies were counted
        again, and none can be found by search or through the API. It does not
        cover the encrypted stored files yet.
        """
        d = self._request("GET", f"/v1/collections/{_seg(collection_id)}/deletion")
        return DeletionStatus.from_dict(d)

    def collection_metrics(
        self, collection_id: str, *, verify: bool = False
    ) -> Collection:
        """Photo, face and selfie counts for one collection.

        The counts come from the gateway's count registry. ``verify=True``
        forces a live engine read instead (``counts_source`` becomes
        ``"engine"``).
        """
        d = self._request(
            "GET",
            f"/v1/collections/{_seg(collection_id)}/metrics",
            query={"verify": "true"} if verify else None,
        )
        return Collection.from_dict(d)

    def delete_photo(
        self,
        collection_id: str,
        photo_id: str,
        *,
        immediate: bool = False,
        compliance: bool = False,
    ) -> Dict[str, Any]:
        """Delete the faceprints indexed from one photo (soft by default, restorable)."""
        query: Dict[str, Any] = {}
        if immediate:
            query["immediate"] = "true"
        if compliance:
            query["compliance"] = "true"
        return self._request(
            "DELETE",
            f"/v1/collections/{_seg(collection_id)}/photos/{_seg(photo_id)}",
            query=query or None,
        )

    def restore_photo(self, collection_id: str, photo_id: str) -> Dict[str, Any]:
        """Undo a soft photo delete during its grace window.

        Returns ``restored``, ``collection_id``, ``photo_id`` and, when the
        engine reports it, ``restored_faces`` (faces searchable again).

        Raises :class:`NotFoundError` with ``code == "photo_not_found"`` when
        there is nothing to restore: the photo id was never indexed in the
        collection, it was already restored, or the grace window has
        ended. A missing or inactive collection is also a 404, without
        that code.
        """
        return self._request(
            "POST",
            f"/v1/collections/{_seg(collection_id)}/photos/{_seg(photo_id)}/restore",
        )

    def delete_selfie(
        self,
        collection_id: str,
        selfie_id: str,
        *,
        user_id: Optional[str] = None,
        compliance: bool = False,
    ) -> SubjectDeletion:
        """Delete one registered selfie by the ``selfie_id`` you registered it with.

        Immediate and NOT restorable: no stored version of that selfie can
        be found or used once the call returns. An unknown or already deleted
        ``selfie_id`` succeeds with an empty ``deleted`` list. Photo faces are
        not touched; use :meth:`delete_photo` for those.

        If the same ``selfie_id`` was registered under several users, pass
        ``user_id`` to delete only that user's copy. ``compliance=True`` records
        the delete as compliance-class in your audit trail. Free.

        This call is never retried automatically. It is safe to call again
        yourself after a 503: the delete converges.
        """
        sid = _subject_id(selfie_id, "selfie_id")
        query: Dict[str, Any] = {}
        if user_id is not None:
            # An empty user_id must never widen the delete to every user's copy.
            query["userId"] = _subject_id(user_id, "user_id")
        if compliance:
            query["compliance"] = "true"
        d = self._request(
            "DELETE",
            f"/v1/collections/{_seg(collection_id)}/selfies/{_seg(sid)}",
            query=query or None,
        )
        return SubjectDeletion.from_dict(d)

    def delete_user_selfies(
        self,
        collection_id: str,
        user_id: str,
        *,
        compliance: bool = False,
    ) -> SubjectDeletion:
        """Delete every selfie registered under ``user_id`` in the collection.

        Immediate and NOT restorable. An unknown ``user_id`` succeeds with an
        empty ``deleted`` list. ``deleted_selfie_ids`` lists what was removed.
        Photo faces are not touched: there is no link between a photo face and
        a user, so use :meth:`delete_photo` to remove a person from indexed
        photos. Free.

        This call is never retried automatically. It is safe to call again
        yourself after a 503: the delete converges.
        """
        uid = _subject_id(user_id, "user_id")
        d = self._request(
            "DELETE",
            f"/v1/collections/{_seg(collection_id)}/users/{_seg(uid)}",
            query={"compliance": "true"} if compliance else None,
        )
        return SubjectDeletion.from_dict(d)

    # -- index / search -----------------------------------------------------

    def index(
        self,
        collection_id: str,
        *,
        url: Optional[str] = None,
        gcs_key: Optional[str] = None,
        photo_id: Optional[str] = None,
        file: Optional[FileLike] = None,
        idempotency_key: Optional[str] = None,
    ) -> IndexResult:
        """Detect, embed, and store every face in a photo.

        Provide exactly one image source: ``url``, ``gcs_key``, or ``file``.
        Pass ``idempotency_key`` so a retried call is never charged twice.

        ``photo_id`` is the id you later delete or restore the photo by. For a
        ``file`` it defaults to the first 32 hex characters of the file's
        SHA-256, so the same file always gets the same id. For a ``url`` or
        ``gcs_key``, pass your own ``photo_id``: the default there is chosen by
        the server and is not returned in a form you can rely on for deletes.
        An id must not contain ``/`` (the API cannot address it later).
        """
        path = f"/v1/collections/{_seg(collection_id)}/index"
        _check_new_id(photo_id, "photo_id")
        if file is not None:
            filename, content = _read_file(file)
            if photo_id is None:
                photo_id = _content_id(content)
            body, ctype = _multipart_body(filename, content, {"photoId": photo_id})
            d = self._request(
                "POST", path, raw_body=body, content_type=ctype,
                idempotency_key=idempotency_key,
            )
        else:
            d = self._request(
                "POST", path, json_body=_image_body(url, gcs_key, photo_id),
                idempotency_key=idempotency_key,
            )
        return IndexResult.from_dict(d)

    def search(
        self,
        collection_id: str,
        *,
        url: Optional[str] = None,
        gcs_key: Optional[str] = None,
        embedding: Optional[List[float]] = None,
        file: Optional[FileLike] = None,
        threshold: Optional[float] = None,
        limit: Optional[int] = None,
    ) -> SearchResult:
        """Find every stored photo a person appears in, from one selfie.

        Provide one of ``url``, ``gcs_key``, ``embedding``, or ``file``.
        """
        path = f"/v1/collections/{_seg(collection_id)}/search"
        if file is not None:
            body, ctype = self._multipart(
                file, {"threshold": threshold, "limit": limit}
            )
            d = self._request("POST", path, raw_body=body, content_type=ctype)
        else:
            payload: Dict[str, Any] = {}
            if embedding is not None:
                payload["embedding"] = embedding
            elif url is not None:
                payload["url"] = url
            elif gcs_key is not None:
                payload["gcsKey"] = gcs_key
            else:
                raise SightRadarError(
                    "search needs one of: url, gcs_key, embedding, or file"
                )
            if threshold is not None:
                payload["threshold"] = threshold
            if limit is not None:
                payload["limit"] = limit
            d = self._request("POST", path, json_body=payload)
        return SearchResult.from_dict(d)

    def search_by_id(
        self,
        collection_id: str,
        point_id: str,
        *,
        threshold: Optional[float] = None,
        limit: Optional[int] = None,
    ) -> SearchResult:
        """Search using a previously-stored selfie ``point_id``.

        The engine reads the id from the ``pointId`` field; it must be a UUID or
        an unsigned integer as returned by :meth:`register_selfie`. Only selfie
        point ids work today: a ``point_id`` from :meth:`index` returns no
        matches with ``reason == "point_not_found"``.
        """
        payload: Dict[str, Any] = {"pointId": point_id}
        if threshold is not None:
            payload["threshold"] = threshold
        if limit is not None:
            payload["limit"] = limit
        d = self._request(
            "POST", f"/v1/collections/{_seg(collection_id)}/search-by-id", json_body=payload
        )
        return SearchResult.from_dict(d)

    def register_selfie(
        self,
        collection_id: str,
        user_id: str,
        *,
        url: Optional[str] = None,
        gcs_key: Optional[str] = None,
        file: Optional[FileLike] = None,
        selfie_id: Optional[str] = None,
        idempotency_key: Optional[str] = None,
    ) -> SelfieResult:
        """Register a single-face selfie you can later search by ``point_id``.

        ``user_id`` is required by the API (it is the Rekognition ``UserId``
        analog). ``selfie_id`` is optional. For a ``file`` it defaults to the
        first 32 hex characters of the file's SHA-256 (the id the engine would
        pick), sent explicitly so a retry with the same ``idempotency_key`` is
        recognised as the same selfie. For a ``url`` or ``gcs_key``, pass your
        own ``selfie_id`` if you may retry. Ids must not contain ``/``.
        Billable (real-time tier).
        """
        if not user_id:
            raise SightRadarError("register_selfie requires a non-empty user_id")
        _check_new_id(user_id, "user_id")
        _check_new_id(selfie_id, "selfie_id")
        path = f"/v1/collections/{_seg(collection_id)}/selfies"
        if file is not None:
            filename, content = _read_file(file)
            if selfie_id is None:
                selfie_id = _content_id(content)
            body, ctype = _multipart_body(
                filename, content, {"userId": user_id, "selfieId": selfie_id}
            )
            d = self._request(
                "POST", path, raw_body=body, content_type=ctype,
                idempotency_key=idempotency_key,
            )
        else:
            payload = _image_body(url, gcs_key)
            payload["userId"] = user_id
            if selfie_id:
                payload["selfieId"] = selfie_id
            d = self._request(
                "POST", path, json_body=payload, idempotency_key=idempotency_key
            )
        return SelfieResult.from_dict(d)

    # -- stateless ops ------------------------------------------------------

    def detect(
        self,
        *,
        url: Optional[str] = None,
        gcs_key: Optional[str] = None,
        file: Optional[FileLike] = None,
    ) -> DetectResult:
        """Locate and quality-gate faces in an image. Nothing is stored."""
        if file is not None:
            body, ctype = self._multipart(file)
            d = self._request("POST", "/v1/detect", raw_body=body, content_type=ctype)
        else:
            d = self._request("POST", "/v1/detect", json_body=_image_body(url, gcs_key))
        return DetectResult.from_dict(d)

    def compare(
        self,
        *,
        source_url: Optional[str] = None,
        target_url: Optional[str] = None,
        source_gcs_key: Optional[str] = None,
        target_gcs_key: Optional[str] = None,
        source_embedding: Optional[List[float]] = None,
        target_embedding: Optional[List[float]] = None,
    ) -> CompareResult:
        """1:1 similarity / verification between two faces. Nothing is stored."""
        payload: Dict[str, Any] = {}
        if source_url:
            payload["sourceUrl"] = source_url
        if target_url:
            payload["targetUrl"] = target_url
        if source_gcs_key:
            payload["sourceGcsKey"] = source_gcs_key
        if target_gcs_key:
            payload["targetGcsKey"] = target_gcs_key
        if source_embedding is not None:
            payload["source_embedding"] = source_embedding
        if target_embedding is not None:
            payload["target_embedding"] = target_embedding
        d = self._request("POST", "/v1/compare", json_body=payload)
        return CompareResult.from_dict(d)

    # -- account ------------------------------------------------------------

    def wallet(self) -> Wallet:
        """Get the current credit balance."""
        return Wallet.from_dict(self._request("GET", "/v1/wallet"))

    def usage(self, days: int = 30) -> Dict[str, Any]:
        """Usage report aggregated from the ledger."""
        return self._request("GET", "/v1/usage", query={"days": days})

    def usage_daily(
        self,
        days: Optional[int] = None,
        *,
        from_: Optional[str] = None,
        to: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Daily spend series for charting.

        Returns one ``dates`` axis (UTC days, oldest first) and series aligned
        to it: ``ops`` (one entry per operation with ``calls`` and ``credits``
        arrays), ``ops_total_credits``, ``ops_total_calls``, ``storage`` and
        ``total_credits``. Days with no activity are present with ``0``.

        The window is the last ``days`` days (default 30, max 365), or a custom
        range when both ``from_`` (inclusive) and ``to`` (exclusive) are given,
        as ``YYYY-MM-DD`` or RFC 3339. A bare ``to`` date includes that whole
        day. Free.
        """
        return self._request(
            "GET", "/v1/usage/daily", query={"days": days, "from": from_, "to": to}
        )

    def usage_storage(self, days: Optional[int] = None) -> Dict[str, Any]:
        """Daily face-vector storage charges, newest first.

        Covers the last ``days`` days (default 90, max 365). Each ``series``
        entry has ``billing_date``, ``vector_count``, ``credits`` (debited),
        ``credits_owed`` (the full charge) and ``dry_run`` (a projection that
        was never billed). Free.
        """
        return self._request("GET", "/v1/usage/storage", query={"days": days})

    # -- batches ------------------------------------------------------------

    def submit_batch(
        self,
        collection_id: str,
        op: str,
        photos: List[Dict[str, Any]],
        *,
        webhook_endpoint_id: Optional[str] = None,
    ) -> Batch:
        """Submit an async batch job over up to 1,000 URL-only photos.

        Args:
            collection_id: Target collection.
            op: Batch operation — ``"index"`` or ``"match"``.
            photos: List of ``{"url": ..., "external_id": ...}`` descriptors.
                ``external_id`` is optional and is echoed back per photo.
            webhook_endpoint_id: Optional endpoint id from :meth:`register_webhook`.
        """
        if op not in ("index", "match"):
            raise SightRadarError("batch op must be 'index' or 'match'")
        payload: Dict[str, Any] = {
            "collection_id": collection_id,
            "op": op,
            "photos": photos,
        }
        if webhook_endpoint_id is not None:
            payload["webhook_endpoint_id"] = webhook_endpoint_id
        d = self._request("POST", "/v1/batches", json_body=payload)
        return Batch.from_dict(d)

    def get_batch(self, batch_id: str) -> Batch:
        """Get the status of a batch job."""
        d = self._request("GET", f"/v1/batches/{_seg(batch_id)}")
        return Batch.from_dict(d)

    def list_batches(
        self,
        *,
        limit: Optional[int] = None,
        before_created: Optional[str] = None,
        before_id: Optional[str] = None,
    ) -> BatchList:
        """List batch jobs (most recent first, max 100 per call).

        The result is a list of :class:`Batch` that also carries the cursor for
        the next page. While ``has_more`` is true, pass ``next_before_created``
        and ``next_before_id`` back as ``before_created`` and ``before_id``
        (always both, exactly as returned)::

            page = sr.list_batches(limit=100)
            while page.has_more:
                page = sr.list_batches(
                    limit=100,
                    before_created=page.next_before_created,
                    before_id=page.next_before_id,
                )
        """
        d = self._request(
            "GET",
            "/v1/batches",
            query={
                "limit": limit,
                "before_created": before_created,
                "before_id": before_id,
            },
        )
        return BatchList.from_response(d)

    def batch_statuses(self, batch_ids: List[str]) -> List[Batch]:
        """Status and per-status counts for up to 5,000 batches in one call.

        Batches you do not own, and ids that do not exist, are left out of the
        result. The order follows ``batch_ids``. Useful for polling the batches
        reopened by :meth:`execute_failed_batch_requeue`. Free.

        An empty ``batch_ids`` returns an empty list without a request, so the
        ``batch_ids`` of a retry that requeued nothing can be passed straight in.
        """
        ids = list(batch_ids)
        if not ids:
            return []
        d = self._request("POST", "/v1/batches/statuses", json_body={"batch_ids": ids})
        items = d.get("batches", d) if isinstance(d, dict) else d
        return [Batch.from_dict(b) for b in (items or [])]

    def get_batch_photos(
        self,
        batch_id: str,
        *,
        limit: Optional[int] = None,
        after_index: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Per-photo outcomes for a batch, keyset-paginated by ``photo_index``.

        Follow ``next_after_index`` while ``has_more`` is true. This is the
        authoritative pull fallback when a webhook delivery is lost.
        """
        return self._request(
            "GET",
            f"/v1/batches/{_seg(batch_id)}/photos",
            query={"limit": limit, "after_index": after_index},
        )

    def list_failed_batch_photos(
        self,
        reason_code: str,
        *,
        created_after: Optional[str] = None,
        created_before: Optional[str] = None,
        limit: Optional[int] = None,
        after_created: Optional[str] = None,
        after_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Batch photos that ended ``failed`` and were not charged, across all batches.

        ``reason_code`` is required, for example ``"image_fetch_failed"``.
        ``created_after`` (inclusive) and ``created_before`` (exclusive) bound
        when the photo was submitted (RFC 3339). Rows come oldest first, up to
        1,000 per page (default 500). While ``has_more`` is true, pass
        ``next_after_created`` and ``next_after_id`` back as ``after_created``
        and ``after_id`` (always both, exactly as returned).

        Each entry in ``photos`` has ``batch_id``, ``collection_id``,
        ``external_id``, ``photo_index``, ``op``, ``image_url``,
        ``reason_code``, ``created_at`` and ``failed_at``. Read-only and free.
        """
        if not reason_code:
            raise SightRadarError("list_failed_batch_photos requires a reason_code")
        return self._request(
            "GET",
            "/v1/batches/failed",
            query={
                "reason_code": reason_code,
                "created_after": created_after,
                "created_before": created_before,
                "limit": limit,
                "after_created": after_created,
                "after_id": after_id,
            },
        )

    def preview_failed_batch_requeue(
        self,
        reason_code: str,
        *,
        limit: Optional[int] = None,
        created_after: Optional[str] = None,
        created_before: Optional[str] = None,
        stagger_seconds: Optional[int] = None,
    ) -> RequeuePreview:
        """Step 1 of retrying failed batch photos: preview what would be retried.

        ``reason_code`` must be ``"insufficient_credits"``, ``"internal_error"``
        or ``"retry_exhausted"``. Photos that failed with ``image_fetch_failed``
        are not retryable here: submit them again in a new batch.

        Nothing is retried, reserved or charged by a preview. It returns how
        many photos were ``selected``, the ``estimated_credits`` and a
        ``preview_id`` that is valid for ten minutes and usable once. Pass it
        to :meth:`execute_failed_batch_requeue` to run the retry.
        """
        if not reason_code:
            raise SightRadarError(
                "preview_failed_batch_requeue requires a reason_code"
            )
        payload: Dict[str, Any] = {"reason_code": reason_code, "execute": False}
        if limit is not None:
            payload["limit"] = limit
        if created_after is not None:
            payload["created_after"] = created_after
        if created_before is not None:
            payload["created_before"] = created_before
        if stagger_seconds is not None:
            payload["stagger_seconds"] = stagger_seconds
        d = self._request("POST", "/v1/batches/failed/requeue", json_body=payload)
        return RequeuePreview.from_dict(d)

    def execute_failed_batch_requeue(self, preview_id: str) -> RequeueResult:
        """Step 2: run the retry described by a preview. Billable.

        Retried photos are charged when they are processed. Fewer photos than
        the preview selected may be requeued if some stopped being eligible,
        down to none (``requeued == 0`` with an empty ``batch_ids``). That is
        still a successful, used-up execute. ``batch_ids`` lists the batches
        that were reopened; poll them with :meth:`batch_statuses`.

        A preview can be executed once. This call is never retried
        automatically: after an error, check :meth:`batch_statuses` or make a
        new preview before trying again. A second execute of the same preview
        raises (409).
        """
        if not preview_id:
            raise SightRadarError(
                "execute_failed_batch_requeue needs the preview_id from a preview"
            )
        d = self._request(
            "POST",
            "/v1/batches/failed/requeue",
            json_body={"preview_id": preview_id, "execute": True},
        )
        return RequeueResult.from_dict(d)

    # -- webhooks -----------------------------------------------------------

    def register_webhook(
        self, url: str, *, secret: Optional[str] = None
    ) -> Webhook:
        """Register a webhook endpoint to receive event callbacks."""
        payload: Dict[str, Any] = {"url": url}
        if secret is not None:
            payload["secret"] = secret
        d = self._request("POST", "/v1/webhooks", json_body=payload)
        return Webhook.from_dict(d)

    def list_webhooks(self) -> List[Webhook]:
        """List registered webhook endpoints."""
        d = self._request("GET", "/v1/webhooks")
        items = d.get("webhooks", d) if isinstance(d, dict) else d
        return [Webhook.from_dict(w) for w in (items or [])]

    def delete_webhook(self, webhook_id: str) -> Dict[str, Any]:
        """Delete a webhook endpoint."""
        return self._request("DELETE", f"/v1/webhooks/{_seg(webhook_id)}")

    def list_webhook_dead_letters(
        self, *, limit: Optional[int] = None
    ) -> List[WebhookDeadLetter]:
        """Webhook deliveries that used up their retry budget.

        Returns delivery metadata only (never payloads or signing secrets), up
        to ``limit`` entries (default 50, max 200). Fix your endpoint, then
        send them again with :meth:`replay_webhook_dead_letters`.
        """
        d = self._request("GET", "/v1/webhooks/dead-letters", query={"limit": limit})
        items = d.get("dead_letters", d) if isinstance(d, dict) else d
        return [WebhookDeadLetter.from_dict(x) for x in (items or [])]

    def replay_webhook_dead_letters(
        self, delivery_ids: Optional[List[str]] = None
    ) -> int:
        """Queue dead-lettered webhook deliveries to be sent again.

        Pass ``delivery_ids`` to replay only those deliveries. Called with no
        argument it replays EVERY dead-lettered delivery of your account. An
        empty list replays nothing. Each delivery keeps its idempotency key, so
        a handler that already processed it can skip the duplicate.

        Returns how many deliveries were requeued.
        """
        payload: Dict[str, Any] = {}
        if delivery_ids is not None:
            payload["delivery_ids"] = list(delivery_ids)
        d = self._request(
            "POST", "/v1/webhooks/dead-letters/replay", json_body=payload
        )
        return int(d.get("requeued", 0) or 0) if isinstance(d, dict) else 0


# -- webhook signature verification -----------------------------------------


def verify_webhook_signature(
    secret: str,
    timestamp: Union[str, int],
    body: Union[str, bytes],
    signature: str,
    tolerance_sec: int = 300,
) -> bool:
    """Verify a SightRadar webhook signature.

    The gateway signs each delivery with
    ``X-SightRadar-Signature = hex(HMAC-SHA256(secret, f"{timestamp}.{body}"))``
    and sends the ``timestamp`` in a companion header. This recomputes the HMAC
    in constant time and rejects deliveries whose timestamp is older than
    ``tolerance_sec`` (replay protection).

    Args:
        secret: The endpoint's signing secret.
        timestamp: The delivery timestamp (unix seconds) from the header.
        body: The exact raw request body (str or bytes).
        signature: The received hex signature.
        tolerance_sec: Max allowed clock skew / age, in seconds.

    Returns:
        ``True`` when the signature is valid and fresh, else ``False``.
    """
    try:
        ts = int(timestamp)
    except (TypeError, ValueError):
        return False

    # Reject stale timestamps beyond tolerance (guards against replay).
    if tolerance_sec >= 0 and abs(time.time() - ts) > tolerance_sec:
        return False

    body_bytes = body.encode("utf-8") if isinstance(body, str) else bytes(body)
    signed = str(ts).encode("utf-8") + b"." + body_bytes
    expected = hmac.new(
        secret.encode("utf-8"), signed, hashlib.sha256
    ).hexdigest()
    return hmac.compare_digest(expected, signature or "")


# -- helpers ----------------------------------------------------------------


def _seg(value: str) -> str:
    """Percent-encode one path segment (collection / photo / batch / webhook id).

    urllib refuses to send a non-ASCII request line, and an unencoded "/" or
    "?" would change the route, so every id we splice into a path goes through
    here. An id containing "/" still cannot be addressed: the API answers 400
    for an encoded "/" in a path, which is why new ids with "/" are refused
    before upload (see :func:`_check_new_id`).
    """
    return quote(str(value), safe="")


def _check_new_id(value: Optional[str], name: str) -> None:
    """Refuse a new photo, selfie or user id the API could not delete later.

    An id with "/" is accepted at upload but every per-id delete and restore
    route answers 400 for it, so the record could never be deleted by id.
    """
    if value is not None and "/" in str(value):
        raise SightRadarError(
            f"{name} must not contain '/': the API cannot delete or restore "
            "a record by such an id"
        )


def _content_id(content: bytes) -> str:
    """The default photo or selfie id for uploaded bytes: the first 32 hex
    characters of their SHA-256, the same rule the engine uses."""
    return hashlib.sha256(content).hexdigest()[:32]


def _clean_key(key: Optional[str]) -> Optional[str]:
    """An idempotency key with surrounding whitespace removed, or ``None``
    when it is missing or blank."""
    if key is None:
        return None
    key = str(key).strip()
    return key or None


def _multipart_body(
    filename: str, content: bytes, fields: Optional[Dict[str, Any]] = None
) -> tuple[bytes, str]:
    """Build a multipart/form-data body.

    The boundary is derived from the content, not random, so the same file and
    fields always give the same bytes: the API's request fingerprint (used for
    default ids and for matching a retry to the first attempt) stays stable.
    """
    digest = hashlib.sha256()
    digest.update(content)
    for k, v in sorted((fields or {}).items()):
        if v is not None:
            digest.update(f"\0{k}\0{v}".encode("utf-8"))
    boundary = f"----sightradar{digest.hexdigest()[:32]}"
    # No CR/LF or quote may break out of the Content-Disposition value.
    safe_name = (
        filename.replace("\r", "").replace("\n", "").replace('"', "%22")
    ) or "upload.jpg"
    ctype = mimetypes.guess_type(safe_name)[0] or "application/octet-stream"
    buf = io.BytesIO()

    def w(s: str) -> None:
        buf.write(s.encode("utf-8"))

    for k, v in (fields or {}).items():
        if v is None:
            continue
        w(f"--{boundary}\r\n")
        w(f'Content-Disposition: form-data; name="{k}"\r\n\r\n')
        w(f"{v}\r\n")

    w(f"--{boundary}\r\n")
    w(f'Content-Disposition: form-data; name="file"; filename="{safe_name}"\r\n')
    w(f"Content-Type: {ctype}\r\n\r\n")
    buf.write(content)
    w(f"\r\n--{boundary}--\r\n")
    return buf.getvalue(), f"multipart/form-data; boundary={boundary}"


def _subject_id(value: Optional[str], name: str) -> str:
    """Check a selfie or user id before it goes into a delete request.

    The API answers an empty id, "." and ".." with a 400. Failing here, before
    any request, keeps a dot segment from being collapsed into a different
    route on the way, and keeps an empty ``user_id`` from widening a delete.
    """
    v = "" if value is None else str(value)
    if v.strip() in ("", ".", ".."):
        raise SightRadarError(
            f"{name} must be a non-empty id other than '.' or '..'"
        )
    return v


def _parse_retry_after(value: Optional[str]) -> Optional[float]:
    """Parse a ``Retry-After`` header (seconds form) into a float, if present."""
    if not value:
        return None
    try:
        secs = float(value.strip())
        return secs if secs >= 0 else None
    except (TypeError, ValueError):
        # HTTP-date form is not honored here; fall back to computed backoff.
        return None


def _backoff_delay(attempt: int, retry_after: Optional[float]) -> float:
    """Exponential backoff with jitter, capped; honors ``Retry-After``.

    A small jitter rides on top of ``Retry-After`` too, so workers refused at
    the same moment do not all come back at the same moment."""
    if retry_after is not None:
        wait = min(retry_after, 60.0)
        return wait + random.uniform(0, max(wait, 0.1) * 0.25)
    base = min(2.0 ** attempt, 30.0)
    return base + random.uniform(0, base * 0.25)


def _image_body(
    url: Optional[str], gcs_key: Optional[str], photo_id: Optional[str] = None
) -> Dict[str, Any]:
    body: Dict[str, Any] = {}
    if url:
        body["url"] = url
    elif gcs_key:
        body["gcsKey"] = gcs_key
    else:
        raise SightRadarError("provide one of: url, gcs_key, or file")
    if photo_id:
        body["photoId"] = photo_id
    return body


def _read_file(file: FileLike) -> tuple[str, bytes]:
    """Resolve a path / bytes / file-object into (filename, content_bytes)."""
    if isinstance(file, str):
        with open(file, "rb") as fh:
            return os.path.basename(file), fh.read()
    if isinstance(file, (bytes, bytearray)):
        return "upload.jpg", bytes(file)
    # file-like object
    name = getattr(file, "name", "upload.jpg")
    content = file.read()
    if isinstance(content, str):
        content = content.encode("utf-8")
    return os.path.basename(str(name)), content
