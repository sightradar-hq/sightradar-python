<p align="center">
  <a href="https://sightradar.com">
    <picture>
      <source media="(prefers-color-scheme: dark)" srcset="https://assets.sightradar.com/brand/sightradar-logo-lockup-dark.png">
      <img src="https://assets.sightradar.com/brand/sightradar-logo-lockup.png" alt="SightRadar — Face Recognition API" width="360">
    </picture>
  </a>
</p>

<h1 align="center">SightRadar — Face Recognition API for Python</h1>

<p align="center">
  <strong>A high-accuracy face recognition API and an AWS Rekognition alternative.</strong><br>
  Official Python client for the <a href="https://sightradar.com">SightRadar</a> facial recognition API — face detection, 1:1 verification, and 1:N face search with zero runtime dependencies.
</p>

<p align="center">
  <a href="https://pypi.org/project/sightradar/"><img src="https://img.shields.io/pypi/v/sightradar?color=ff3b2f&label=pypi" alt="PyPI version"></a>
  <a href="https://pypi.org/project/sightradar/"><img src="https://img.shields.io/pypi/pyversions/sightradar" alt="Python versions"></a>
  <a href="https://github.com/sightradar-hq/sightradar-python/blob/main/LICENSE"><img src="https://img.shields.io/pypi/l/sightradar?color=1b1712" alt="License: MIT"></a>
  <a href="https://sightradar.com/docs"><img src="https://img.shields.io/badge/docs-sightradar.com-ffce4a" alt="Documentation"></a>
</p>

---

## What is SightRadar?

**SightRadar** is a fast, accurate, and affordable **face recognition API** for developers. This is the official **Python SDK** — a thin, fully-typed wrapper over the [SightRadar facial recognition API](https://sightradar.com) that lets you add **face detection**, **face matching**, **1:1 face verification**, and **1:N face search** to any application in minutes.

If you are looking for an **AWS Rekognition alternative** with **high-accuracy face recognition**, simpler pricing, and a cleaner API, SightRadar is built for you. The SDK has **zero runtime dependencies** (built entirely on the Python standard library), supports Python 3.8+, and ships typed responses for every endpoint.

- 🎯 **High-accuracy facial recognition** — state-of-the-art embeddings with quality gating for reliable matches
- ⚡ **Fast face search** — index millions of faces and search a collection with a single selfie
- 🔁 **AWS Rekognition alternative** — familiar `index` / `search` / `detect` / `compare` operations; boto3 call sites can move with the separate [Rekognition shim](https://pypi.org/project/sightradar-rekognition-shim/)
- 💸 **Transparent, usage-based pricing** — pay per call, no minimums ([see pricing](https://sightradar.com/pricing))
- 🪶 **Zero dependencies** — pure standard-library client, easy to audit and vendor

> Get a free API key at **[sightradar.com](https://sightradar.com/login)** and start building.

## SightRadar vs. AWS Rekognition

Already wrote code against **AWS Rekognition**? SightRadar offers the operations you know — `IndexFaces`, `SearchFacesByImage`, `DetectFaces`, `CompareFaces` — through its own REST API. It does not speak the AWS protocol, so pointing boto3 at a new `endpoint_url` does not work. To keep boto3-style call sites, use the [`sightradar-rekognition-shim`](https://pypi.org/project/sightradar-rekognition-shim/) package; otherwise switch the calls to this SDK. See the [migration guide](https://sightradar.com/migrate).

| | SightRadar | AWS Rekognition |
|---|---|---|
| Face detection API | ✅ | ✅ |
| 1:1 face verification (compare) | ✅ | ✅ |
| 1:N face search (collections) | ✅ | ✅ |
| Selfie / liveness-style registration | ✅ | ⚠️ limited |
| Zero-dependency SDK | ✅ | ❌ (boto3) |
| Transparent per-call pricing | ✅ | ⚠️ complex tiers |
| Free API key to start | ✅ | ⚠️ AWS account required |

## Install

```bash
pip install sightradar
```

## Authenticate

Create an API key in the [console](https://sightradar.com/login), then pass it
directly or via the `SIGHTRADAR_API_KEY` environment variable.

```python
from sightradar import SightRadar

sr = SightRadar(api_key="frs_...")   # or: SightRadar() with SIGHTRADAR_API_KEY set
```

## Core workflow — index and search faces

```python
# 1. Create a collection to hold faces.
sr.create_collection("event-2026")

# 2. Index faces from photos (URL, GCS key, or a local file). Give each photo
#    your own photo_id: it is the id you delete it by later. (For a file the
#    default is a hash of its bytes; ids must not contain "/".)
sr.index("event-2026", url="https://example.com/group.jpg", photo_id="img-41")
sr.index("event-2026", file="/path/to/photo.jpg", photo_id="img-42")

# 3. Search the collection with one selfie.
result = sr.search("event-2026", url="https://example.com/selfie.jpg")
if result.found:
    for m in result.matches:
        print(m.photo_id, round(m.score, 3))
else:
    print("no match:", result.reason)
```

## Stateless operations (nothing stored)

```python
# Detect + quality-gate faces in an image.
det = sr.detect(url="https://example.com/photo.jpg")
print(det.detected_face_count, det.gated_face_count)

# 1:1 face verification between two faces.
cmp = sr.compare(
    source_url="https://example.com/a.jpg",
    target_url="https://example.com/b.jpg",
)
print(cmp.match, cmp.similarity)
```

## Selfies and search by id

Register one selfie per person, then search with the returned ``point_id``
instead of re-uploading an image (cheaper: the search-by-id tier). Search by
id works with selfie point ids only, not with the point ids `index` returns.

```python
reg = sr.register_selfie("event-2026", "user-42", url="https://example.com/selfie.jpg")
if reg.face_found:
    hits = sr.search_by_id("event-2026", reg.point_id, limit=20)
else:
    print("no usable face:", reg.reason)
```

## Deleting (soft by default, restorable)

```python
# Soft delete: out of search and the API now. Undo with restore until
# purge_after (7 days by default); after that it can never be restored.
receipt = sr.delete_collection("event-2026")     # receipt.restorable is True
sr.restore_collection("event-2026")

# One photo's faces only.
sr.delete_photo("event-2026", "img-42")
restored = sr.restore_photo("event-2026", "img-42")  # restored["restored_faces"]: faces back in search

# Immediate delete — NOT restorable. Once it has fully completed, the same
# id can be started again, empty.
sr.delete_collection("event-2026", immediate=True)
status = sr.deletion_status("event-2026")        # status.erased -> phase completed + verified_zero
sr.recreate_collection("event-2026")             # after status.erased

# Compliance (GDPR / BIPA) delete — NOT restorable, audited. A collection
# deleted this way cannot be recreated under the same id.
sr.delete_collection("old-event", compliance=True)
```

Deleted faces and selfies disappear from search and from the API at once. The
encrypted files behind them stay in SightRadar's private storage for now: the step that erases
them permanently is not running yet.
`status.erased`
means the faces and selfies were counted again and none can be found; it does
not cover those stored files yet. See
[deleting data](https://sightradar.com/docs/guides/deleting-data).

Selfie deletes are immediate and NOT restorable. They remove registered
selfies only; photo faces stay until you call `delete_photo`.

```python
# One selfie, by the selfie_id you registered it with.
r = sr.delete_selfie("event-2026", "selfie-7")
# Only one user's copy, recorded as a compliance request.
sr.delete_selfie("event-2026", "selfie-7", user_id="user-42", compliance=True)
# Every selfie of one user.
r = sr.delete_user_selfies("event-2026", "user-42")
print(r.deleted_selfie_ids, r.deleted_count)
```

Counts come from a fast registry. Pass `verify=True` for a live read. If the
live read fails, `describe_collection` still answers with the registry counts,
so check `counts_source` (`collection_metrics` raises instead):

```python
sr.describe_collection("event-2026", verify=True).counts_source   # "engine" when live
sr.collection_metrics("event-2026", verify=True)
```

## Batches and webhooks

```python
wh = sr.register_webhook("https://your.app/sightradar")
# wh.secret is returned ONCE — store it.

batch = sr.submit_batch(
    "event-2026", "index",                       # or "match"
    [{"url": "https://example.com/1.jpg", "external_id": "img-1"}],
    webhook_endpoint_id=wh.webhook_endpoint_id,
)
status = sr.get_batch(batch.batch_id)            # .succeeded / .failed / .pending / .done
page = sr.get_batch_photos(batch.batch_id)       # per-photo results, paginated
many = sr.batch_statuses([batch.batch_id])       # up to 5,000 batches in one call

# All your batches, newest first, page by page.
batches = sr.list_batches(limit=100)
while batches.has_more:
    batches = sr.list_batches(
        limit=100,
        before_created=batches.next_before_created,
        before_id=batches.next_before_id,
    )

# In your webhook handler (raw body, not parsed JSON):
from sightradar import verify_webhook_signature
ok = verify_webhook_signature(
    stored_secret,
    request.headers["X-SightRadar-Timestamp"],
    request.get_data(),                          # raw bytes
    request.headers["X-SightRadar-Signature"],
)
```

## Failed batch photos

```python
# Photos that failed and were not charged, for one reason, across all batches.
page = sr.list_failed_batch_photos("image_fetch_failed")
for p in page["photos"]:
    print(p["batch_id"], p["external_id"], p["image_url"])
# Next page: after_created=page["next_after_created"], after_id=page["next_after_id"]

# Retry photos that failed for insufficient_credits, internal_error or
# retry_exhausted. Two steps: a free preview, then the run (billable).
preview = sr.preview_failed_batch_requeue("insufficient_credits", limit=500)
print(preview.selected, preview.estimated_credits)   # check before you run it
result = sr.execute_failed_batch_requeue(preview.preview_id)
print(result.requeued, sr.batch_statuses(result.batch_ids))
```

Photos that failed with `image_fetch_failed` cannot be retried this way:
submit them again in a new batch once your image host answers.

## Failed webhook deliveries

```python
for d in sr.list_webhook_dead_letters(limit=50):
    print(d.delivery_id, d.attempts, d.last_status_code)
sr.replay_webhook_dead_letters(["delivery-1"])   # these ones
sr.replay_webhook_dead_letters()                 # every failed delivery
```

## Retries and idempotency

Retries are off by default. Pass ``max_retries`` to retry 429/502/503/504,
timeouts and dropped connections with backoff (honouring ``Retry-After``).
Only GETs and calls that carry a non-blank ``idempotency_key`` are retried, so
a retry is never charged twice. A keyed call that timed out may already have
run; its retry is answered from the key (a selfie replay returns the stored
result, other calls may answer 409). Deletes, the failed-photo retry and the
webhook replay are never retried for you.

```python
sr = SightRadar(api_key="frs_...", max_retries=3)
sr.index("event-2026", url="https://example.com/a.jpg", idempotency_key="photo-a-v1")
```

## Account

```python
print(sr.wallet().balance_credits)
print(sr.usage(days=30))
daily = sr.usage_daily(from_="2026-11-01", to="2026-11-30")   # chart series
print(daily["dates"], daily["total_credits"])
print(sr.usage_storage(days=90)["series"])                    # storage charges per day
```

## Errors

Every non-2xx response raises a typed exception:

```python
from sightradar import (
    SightRadarError,            # base
    AuthenticationError,        # 401
    InsufficientCreditsError,   # 402
    NotFoundError,              # 404
    RateLimitError,             # 429
)

try:
    sr.describe_collection("missing")
except NotFoundError as e:
    print(e.status_code, e.message)
```

Every error also carries `e.code` (the API's `error_code`, for example
`"index_in_progress"`, which is worth retrying after `e.retry_after` seconds,
versus `"already_indexed"`, which is final), `e.docs_url` (a link to that code
on [sightradar.com/docs/errors](https://sightradar.com/docs/errors), when
sent), `e.retry_after` and `e.body`. Branch on `e.code`, not `e.message`,
which may change.

`restore_photo` raises `NotFoundError` with `e.code == "photo_not_found"` when
there is nothing to restore: the photo id was never indexed in the collection,
it was already restored, or the grace window has ended. So
repeating a successful restore raises this way. A missing or inactive
collection is also a 404, without that code.
Timeouts and dropped connections raise `SightRadarError` with
`status_code` `None`.

## Image inputs

Index / search / detect / register_selfie accept exactly one image source (register_selfie also needs ``user_id``):

- `url=` — a public image URL
- `gcs_key=` — a Google Cloud Storage object key
- `file=` — a local path, `bytes`, or a file-like object (uploaded as multipart)

`search` additionally accepts `embedding=` (a 512-d vector).

## Resources

- 🌐 **Website:** [sightradar.com](https://sightradar.com)
- 📚 **API documentation:** [sightradar.com/docs](https://sightradar.com/docs)
- 🔑 **Get an API key:** [sightradar.com/login](https://sightradar.com/login)
- 💸 **Pricing:** [sightradar.com/pricing](https://sightradar.com/pricing)
- 🔄 **Migrate from AWS Rekognition:** [sightradar.com/migrate](https://sightradar.com/migrate)
- 📦 **Node.js / TypeScript SDK:** [npmjs.com/package/sightradar](https://www.npmjs.com/package/sightradar)

## License

MIT © [SightRadar](https://sightradar.com)

---

<p align="center">
  <sub>
    SightRadar — high-accuracy <a href="https://sightradar.com">face recognition API</a> and <a href="https://sightradar.com/migrate">AWS Rekognition alternative</a>.
    Face detection, facial recognition, 1:1 verification, and 1:N face search for developers.
  </sub>
</p>
