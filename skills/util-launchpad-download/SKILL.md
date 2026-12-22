---
name: util-launchpad-download
description: Fetch Launchpad and autopkgtest resources read-only with bounded retries, safe redirects, structured errors, and complete/empty/unavailable distinctions. Use for Launchpad API, merge proposal, bug attachment, Librarian, build log, and test artifact downloads.
---

# Bounded Launchpad downloads

## Purpose

Provide a small standard-library HTTP client for review utilities. It performs anonymous HTTPS GET requests only; it never posts, uploads, retries jobs, or mutates Launchpad.

Use it for normal Launchpad, Librarian, and autopkgtest resources. Do not add guessed mirrors, alternate candidates, or access-control workarounds.

## Policy

Each URL gets at most five attempts: initial request, immediate retry, then delays of 5, 30, and 120 seconds. Stop after the final failure without another delay.

Retry HTTP 408, 429, 5xx responses, timeouts, resets, and incomplete reads. A valid `Retry-After` extends the scheduled delay up to 120 seconds; a longer request produces `retry_later` instead of an unbounded sleep.

Do not retry 401/403/404 or other ordinary 4xx responses, invalid JSON/content, rejected URLs/redirects, or oversize downloads.

Successful empty bytes are valid retrieval results. A valid `entries: []` is confirmed empty; failed, malformed, or missing entries are incomplete, never confirmed empty. Final errors include category, URL, status when available, and attempts only when failing.

## CLI and Python API

```bash
python3 <skill-dir>/scripts/lp_download.py '<url>'
```

The CLI writes retrieved bytes to stdout and returns exit 2 with the final error on failure. It is suitable for direct attachment, preview-diff, and log downloads.

```python
from lp_download import DownloadClient, DownloadError

client = DownloadClient()
raw = client.get_bytes(url)
obj = client.json(url)
result = client.collection(url, "stage")
```

`CollectionResult.complete` distinguishes a complete result from partial/incomplete evidence. Optional fetches use `optional_json`, `optional_bytes`, and `optional_text`; they append structured entries to `client.errors` with `kind=helper_fetch`.

`get_text` is a plain UTF-8 convenience method. The validation utility retains its specialized gzip/log decoding.

The default allowlist covers Launchpad web/API, Librarian, and `autopkgtest.ubuntu.com`. Redirects are checked against the same allowlist. Callers can supply a narrower host set or an opener for offline tests.

## Failure categories

- `access_denied`: 401/403; request public/exported content, not a bypass.
- `not_found`: 404; resource is absent for this URL, not a global no-candidate result.
- `transient_exhausted`: bounded retries failed; try again later.
- `retry_later`: the server requested a longer delay than the bounded policy permits.
- `content`: malformed JSON, collection, or other content.
- `missing`: a required collection URL was not supplied.
- `policy`: host, redirect, or size-limit rejection.

No retry history is added for successful requests.

## Tests

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -v
```

Tests cover the full delay schedule, exhaustion, permanent errors, `Retry-After`, empty bytes, valid and partial collections, invalid JSON, and redirect policy. They use no network.
