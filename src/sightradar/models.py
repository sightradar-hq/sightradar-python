"""Typed response models.

These are lightweight dataclasses built from the JSON the API returns. Each has
a ``from_dict`` constructor that is tolerant of unknown/extra fields (forward
compatible) and exposes the raw payload via ``.raw`` for anything not modelled.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class Collection:
    collection_id: str
    status: str
    photo_count: int = 0
    face_count: int = 0
    selfie_count: int = 0
    created_at: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)
    # Where the counts came from: "postgres" (the gateway's count registry) or
    # "engine" (a live read, for example with ``verify=True``).
    counts_source: Optional[str] = None
    # Set on ``deletion_pending`` collections: when the soft delete can no longer be undone.
    purge_after: Optional[str] = None

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Collection":
        return cls(
            collection_id=d.get("collection_id", ""),
            status=d.get("status", ""),
            photo_count=d.get("photo_count", 0) or 0,
            face_count=d.get("face_count", 0) or 0,
            selfie_count=d.get("selfie_count", 0) or 0,
            created_at=d.get("created_at"),
            raw=d,
            counts_source=d.get("counts_source"),
            purge_after=d.get("purge_after"),
        )


@dataclass
class Match:
    photo_id: Optional[str] = None
    score: Optional[float] = None
    similarity: Optional[float] = None
    point_id: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Match":
        # The engine returns cosine similarity as ``score``; older/other shapes
        # may send ``similarity``. Populate both so ``.score`` is primary and
        # ``.similarity`` stays valid for back-compat.
        score = d.get("score", d.get("similarity"))
        return cls(
            photo_id=d.get("photo_id") or d.get("photoId"),
            score=score,
            similarity=score,
            point_id=d.get("point_id") or d.get("id"),
            raw=d,
        )


@dataclass
class SearchResult:
    collection_id: str = ""
    matches: List[Match] = field(default_factory=list)
    photo_ids: List[str] = field(default_factory=list)
    reason: Optional[str] = None
    model_version: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def found(self) -> bool:
        """True when at least one match was returned."""
        return len(self.matches) > 0

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SearchResult":
        return cls(
            collection_id=d.get("collection_id", ""),
            matches=[Match.from_dict(m) for m in d.get("matches", []) or []],
            photo_ids=list(d.get("photo_ids", []) or []),
            reason=d.get("reason"),
            model_version=d.get("model_version"),
            raw=d,
        )


@dataclass
class IndexResult:
    collection_id: str = ""
    photo_id: Optional[str] = None
    indexed: int = 0
    detected_face_count: int = 0
    rejected_face_count: int = 0
    faces: List[Dict[str, Any]] = field(default_factory=list)
    model_version: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "IndexResult":
        return cls(
            collection_id=d.get("collection_id", ""),
            photo_id=d.get("photo_id") or d.get("photoId"),
            indexed=d.get("indexed", 0) or 0,
            detected_face_count=d.get("detected_face_count", 0) or 0,
            rejected_face_count=d.get("rejected_face_count", 0) or 0,
            faces=list(d.get("faces", []) or []),
            model_version=d.get("model_version"),
            raw=d,
        )


@dataclass
class CompareResult:
    face_found: bool = False
    similarity: Optional[float] = None
    match: bool = False
    threshold: Optional[float] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "CompareResult":
        return cls(
            face_found=bool(d.get("face_found", False)),
            similarity=d.get("similarity"),
            match=bool(d.get("match", False)),
            threshold=d.get("threshold"),
            raw=d,
        )


@dataclass
class DetectResult:
    detected_face_count: int = 0
    gated_face_count: int = 0
    faces: List[Dict[str, Any]] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "DetectResult":
        return cls(
            detected_face_count=d.get("detected_face_count", 0) or 0,
            gated_face_count=d.get("gated_face_count", 0) or 0,
            faces=list(d.get("faces", []) or []),
            raw=d,
        )


@dataclass
class Wallet:
    balance_credits: int = 0
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Wallet":
        return cls(balance_credits=d.get("balance_credits", 0) or 0, raw=d)


@dataclass
class Batch:
    """A batch job as returned by submit / get / list.

    ``total_photos``, ``succeeded``, ``failed``, ``pending`` and ``claimed`` are
    the gateway's per-status counts. ``submit_batch`` only returns
    ``batch_id``, ``total_photos``, ``status`` and ``message``; poll
    :meth:`~sightradar.SightRadar.get_batch` for the rest.
    """

    batch_id: Optional[str] = None
    collection_id: str = ""
    op: Optional[str] = None
    status: Optional[str] = None
    total_photos: int = 0
    succeeded: int = 0
    failed: int = 0
    pending: int = 0
    claimed: int = 0
    message: Optional[str] = None
    created_at: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def done(self) -> bool:
        """True once every photo has a terminal outcome."""
        return self.total_photos > 0 and self.succeeded + self.failed >= self.total_photos

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Batch":
        return cls(
            batch_id=d.get("batch_id") or d.get("id"),
            collection_id=d.get("collection_id", ""),
            op=d.get("op"),
            status=d.get("status"),
            total_photos=d.get("total_photos", 0) or 0,
            succeeded=d.get("succeeded", 0) or 0,
            failed=d.get("failed", 0) or 0,
            pending=d.get("pending", 0) or 0,
            claimed=d.get("claimed", 0) or 0,
            message=d.get("message"),
            created_at=d.get("created_at"),
            raw=d,
        )


@dataclass
class Webhook:
    """A registered webhook endpoint. ``secret`` is present ONLY in the
    register response when the server generated it — store it then."""

    webhook_endpoint_id: Optional[str] = None
    url: Optional[str] = None
    status: Optional[str] = None
    secret: Optional[str] = None
    created_at: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def webhook_id(self) -> Optional[str]:
        """Back-compat alias for ``webhook_endpoint_id``."""
        return self.webhook_endpoint_id

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Webhook":
        return cls(
            webhook_endpoint_id=d.get("webhook_endpoint_id") or d.get("id"),
            url=d.get("url"),
            status=d.get("status"),
            secret=d.get("secret"),
            created_at=d.get("created_at"),
            raw=d,
        )


@dataclass
class SelfieResult:
    """Result of registering a selfie. ``point_id`` is the id you pass to
    ``search_by_id``. On an idempotent replay the volatile fields
    (embedding, det_score, quality_passed, model_version) are absent."""

    face_found: bool = False
    reason: Optional[str] = None
    collection_id: str = ""
    user_id: Optional[str] = None
    selfie_id: Optional[str] = None
    point_id: Optional[str] = None
    embedding: Optional[List[float]] = None
    det_score: Optional[float] = None
    quality_passed: Optional[bool] = None
    model_version: Optional[str] = None
    replayed: bool = False
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SelfieResult":
        return cls(
            face_found=bool(d.get("face_found", False)),
            reason=d.get("reason"),
            collection_id=d.get("collection_id", ""),
            user_id=d.get("user_id"),
            selfie_id=d.get("selfie_id"),
            point_id=d.get("point_id"),
            embedding=d.get("embedding"),
            det_score=d.get("det_score"),
            quality_passed=d.get("quality_passed"),
            model_version=d.get("model_version"),
            replayed=bool(d.get("replayed", False)),
            raw=d,
        )


@dataclass
class DeletionReceipt:
    """202 body from ``delete_collection``. ``restorable`` is True for a soft
    delete; ``purge_after`` is when it can no longer be undone."""

    status: str = ""
    mode: Optional[str] = None
    workflow_id: Optional[str] = None
    restorable: bool = False
    purge_after: Optional[str] = None
    message: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "DeletionReceipt":
        return cls(
            status=d.get("status", ""),
            mode=d.get("mode"),
            workflow_id=d.get("workflow_id"),
            restorable=bool(d.get("restorable", False)),
            purge_after=d.get("purge_after"),
            message=d.get("message"),
            raw=d,
        )


@dataclass
class DeletionStatus:
    """Authoritative lifecycle of a collection deletion. The delete is
    complete only when ``phase == "completed"`` and ``verified_zero`` is True."""

    collection_id: str = ""
    phase: str = ""
    collection_status: str = ""
    verified_zero: bool = False
    attempts: int = 0
    deletion_class: Optional[str] = None
    workflow_id: Optional[str] = None
    workflow_status: Optional[str] = None
    purge_after: Optional[str] = None
    requested_at: Optional[str] = None
    completed_at: Optional[str] = None
    last_error: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @property
    def erased(self) -> bool:
        """True once the delete is complete: the faces and selfies were counted
        again, and none can be found by search or through the API. It does not
        cover the encrypted stored files yet."""
        return self.phase == "completed" and self.verified_zero

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "DeletionStatus":
        return cls(
            collection_id=d.get("collection_id", ""),
            phase=d.get("phase", ""),
            collection_status=d.get("collection_status", ""),
            verified_zero=bool(d.get("verified_zero", False)),
            attempts=d.get("attempts", 0) or 0,
            deletion_class=d.get("deletion_class"),
            workflow_id=d.get("workflow_id"),
            workflow_status=d.get("workflow_status"),
            purge_after=d.get("purge_after"),
            requested_at=d.get("requested_at"),
            completed_at=d.get("completed_at"),
            last_error=d.get("last_error"),
            raw=d,
        )


class BatchList(List[Batch]):
    """One page of batches from ``list_batches``: a list of :class:`Batch`
    that also carries the cursor for the next page.

    While ``has_more`` is true, pass ``next_before_created`` and
    ``next_before_id`` back to ``list_batches`` as ``before_created`` and
    ``before_id``.
    """

    has_more: bool = False
    next_before_created: Optional[str] = None
    next_before_id: Optional[str] = None

    @classmethod
    def from_response(cls, d: Any) -> "BatchList":
        items = d.get("batches", []) if isinstance(d, dict) else d
        page = cls(Batch.from_dict(b) for b in (items or []))
        if isinstance(d, dict):
            page.has_more = bool(d.get("has_more", False))
            page.next_before_created = d.get("next_before_created")
            page.next_before_id = d.get("next_before_id")
        return page


@dataclass
class SubjectDeletion:
    """Result of ``delete_selfie`` or ``delete_user_selfies``.

    ``deleted`` holds the point ids of the removed selfies (the ``point_id``
    returned at registration) and is empty when nothing was stored. These
    deletes are always immediate, so ``restorable`` is False. ``unsuccessful``
    is always empty: a delete that cannot be completed raises (503) instead of
    returning a partial result.
    """

    collection_id: str = ""
    selfie_id: Optional[str] = None
    user_id: Optional[str] = None
    deleted: List[str] = field(default_factory=list)
    deleted_selfie_ids: List[str] = field(default_factory=list)
    deleted_user_ids: List[str] = field(default_factory=list)
    unsuccessful: List[Dict[str, Any]] = field(default_factory=list)
    deleted_count: int = 0
    mode: Optional[str] = None
    compliance: bool = False
    verified: bool = False
    restorable: bool = False
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "SubjectDeletion":
        return cls(
            collection_id=d.get("collection_id", ""),
            selfie_id=d.get("selfie_id"),
            user_id=d.get("user_id"),
            deleted=list(d.get("deleted", []) or []),
            deleted_selfie_ids=list(d.get("deleted_selfie_ids", []) or []),
            deleted_user_ids=list(d.get("deleted_user_ids", []) or []),
            unsuccessful=list(d.get("unsuccessful", []) or []),
            deleted_count=d.get("deleted_count", 0) or 0,
            mode=d.get("mode"),
            compliance=bool(d.get("compliance", False)),
            verified=bool(d.get("verified", False)),
            restorable=bool(d.get("restorable", False)),
            raw=d,
        )


@dataclass
class RequeuePreview:
    """Result of ``preview_failed_batch_requeue``. Nothing has been retried or
    charged. ``preview_id`` is valid until ``preview_expires_at`` and usable
    once. ``balance_credits`` and ``has_estimated_balance`` are a snapshot,
    not a reservation."""

    preview_id: Optional[str] = None
    preview_expires_at: Optional[str] = None
    reason_code: Optional[str] = None
    selected: int = 0
    limit: Optional[int] = None
    stagger_seconds: Optional[int] = None
    credits_per_photo: int = 0
    estimated_credits: int = 0
    balance_credits: int = 0
    has_estimated_balance: bool = False
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RequeuePreview":
        return cls(
            preview_id=d.get("preview_id"),
            preview_expires_at=d.get("preview_expires_at"),
            reason_code=d.get("reason_code"),
            selected=d.get("selected", 0) or 0,
            limit=d.get("limit"),
            stagger_seconds=d.get("stagger_seconds"),
            credits_per_photo=d.get("credits_per_photo", 0) or 0,
            estimated_credits=d.get("estimated_credits", 0) or 0,
            balance_credits=d.get("balance_credits", 0) or 0,
            has_estimated_balance=bool(d.get("has_estimated_balance", False)),
            raw=d,
        )


@dataclass
class RequeueResult:
    """Result of ``execute_failed_batch_requeue``. ``requeued`` can be lower
    than ``preview_selected``. ``batch_ids`` are the batches that were
    reopened; poll them with ``batch_statuses``."""

    preview_id: Optional[str] = None
    reason_code: Optional[str] = None
    preview_selected: int = 0
    requeued: int = 0
    batch_ids: List[str] = field(default_factory=list)
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "RequeueResult":
        return cls(
            preview_id=d.get("preview_id"),
            reason_code=d.get("reason_code"),
            preview_selected=d.get("preview_selected", 0) or 0,
            requeued=d.get("requeued", 0) or 0,
            batch_ids=list(d.get("batch_ids", []) or []),
            raw=d,
        )


@dataclass
class WebhookDeadLetter:
    """A webhook delivery that used up its retry budget. Metadata only: the
    payload and the signing secret are never returned."""

    delivery_id: Optional[str] = None
    webhook_endpoint_id: Optional[str] = None
    url: Optional[str] = None
    idempotency_key: Optional[str] = None
    attempts: int = 0
    failed_at: Optional[str] = None
    last_status_code: Optional[int] = None
    last_error: Optional[str] = None
    raw: Dict[str, Any] = field(default_factory=dict, repr=False)

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "WebhookDeadLetter":
        return cls(
            delivery_id=d.get("delivery_id"),
            webhook_endpoint_id=d.get("webhook_endpoint_id"),
            url=d.get("url"),
            idempotency_key=d.get("idempotency_key"),
            attempts=d.get("attempts", 0) or 0,
            failed_at=d.get("failed_at"),
            last_status_code=d.get("last_status_code"),
            last_error=d.get("last_error"),
            raw=d,
        )
