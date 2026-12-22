#!/usr/bin/env python3
"""Bounded, read-only HTTP downloads for Launchpad review utilities."""

from __future__ import annotations

import http.client
import json
import socket
import time
import urllib.error
import urllib.parse
import urllib.request

DEFAULT_HOSTS = frozenset(
    {
        "api.launchpad.net",
        "code.launchpad.net",
        "launchpad.net",
        "launchpadlibrarian.net",
        "autopkgtest.ubuntu.com",
    }
)
RETRY_DELAYS = (0, 5, 30, 120)
MAX_RETRY_AFTER = 120
DEFAULT_TIMEOUT = 30
DEFAULT_LIMIT = 8 * 1024 * 1024
MAX_PAGES = 50


class DownloadError(Exception):
    def __init__(
        self,
        message,
        *,
        url=None,
        category="fetch",
        status=None,
        attempts=1,
        retry_after=None,
    ):
        super().__init__(message)
        self.url = url
        self.category = category
        self.status = status
        self.attempts = attempts
        self.retry_after = retry_after


class CollectionResult(list):
    def __init__(self, entries, complete: bool):
        super().__init__(entries)
        self.complete = complete


def validate_url(url: str, allowed_hosts) -> None:
    parsed = urllib.parse.urlsplit(url)
    if (
        parsed.scheme != "https"
        or parsed.username
        or parsed.password
        or parsed.hostname not in allowed_hosts
    ):
        raise DownloadError(
            f"refusing unexpected download URL: {url}",
            url=url,
            category="policy",
        )


class SafeRedirectHandler(urllib.request.HTTPRedirectHandler):
    def __init__(self, allowed_hosts):
        self.allowed_hosts = allowed_hosts

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        validate_url(newurl, self.allowed_hosts)
        return super().redirect_request(req, fp, code, msg, headers, newurl)


class DownloadClient:
    def __init__(
        self,
        opener=None,
        *,
        allowed_hosts=DEFAULT_HOSTS,
        timeout=DEFAULT_TIMEOUT,
        max_bytes=DEFAULT_LIMIT,
        sleep=time.sleep,
        retry_delays=RETRY_DELAYS,
    ):
        self.allowed_hosts = frozenset(allowed_hosts)
        self.timeout = timeout
        self.max_bytes = max_bytes
        self.sleep = sleep
        self.retry_delays = tuple(retry_delays)
        self.opener = opener or urllib.request.build_opener(
            SafeRedirectHandler(self.allowed_hosts)
        ).open
        self.errors: list[dict] = []

    def error(self, stage, url, exc: Exception) -> None:
        error = {
            "kind": "helper_fetch",
            "stage": stage,
            "url": url,
            "error": str(exc)[:1000],
        }
        if isinstance(exc, DownloadError):
            error.update(
                category=exc.category,
                status=exc.status,
                attempts=exc.attempts,
            )
            if exc.retry_after is not None:
                error["retry_after"] = exc.retry_after
        self.errors.append(error)

    def _failure(self, exc, url, attempts, retry_after=None):
        if isinstance(exc, urllib.error.HTTPError):
            status = exc.code
            category = "access_denied" if status in (401, 403) else "not_found" if status == 404 else "http"
        elif isinstance(exc, DownloadError):
            status = exc.status
            category = exc.category
        else:
            status = None
            category = "transient_exhausted"
        message = str(exc)
        if attempts > 1:
            message = f"{message} (after {attempts} attempts)"
        return DownloadError(
            message,
            url=url,
            category=category,
            status=status,
            attempts=attempts,
            retry_after=retry_after,
        )

    def get_bytes(self, url: str, limit: int | None = None) -> bytes:
        validate_url(url, self.allowed_hosts)
        limit = self.max_bytes if limit is None else limit
        attempts = 0
        for attempt_index in range(len(self.retry_delays) + 1):
            attempts = attempt_index + 1
            request = urllib.request.Request(
                url, headers={"User-Agent": "launchpad-download/1"}, method="GET"
            )
            try:
                with self.opener(request, timeout=self.timeout) as response:
                    raw = response.read(limit + 1)
            except urllib.error.HTTPError as exc:
                retry_after = exc.headers.get("Retry-After") if exc.headers else None
                retryable = exc.code == 408 or exc.code == 429 or 500 <= exc.code <= 599
                if not retryable or attempt_index >= len(self.retry_delays):
                    raise self._failure(exc, url, attempts, retry_after) from exc
                delay = self.retry_delays[attempt_index]
                if retry_after is not None:
                    try:
                        requested = float(retry_after)
                        if requested < 0 or requested != requested:
                            raise ValueError("invalid Retry-After")
                    except (TypeError, ValueError):
                        requested = None
                    if requested is not None:
                        if requested > MAX_RETRY_AFTER:
                            raise DownloadError(
                                f"server requested retry after {requested:g} seconds: {url}",
                                url=url,
                                category="retry_later",
                                status=exc.code,
                                attempts=attempts,
                                retry_after=requested,
                            ) from exc
                        delay = max(delay, requested)
                self.sleep(delay)
                continue
            except (
                urllib.error.URLError,
                http.client.HTTPException,
                http.client.IncompleteRead,
                ConnectionError,
                socket.timeout,
                TimeoutError,
                OSError,
            ) as exc:
                if attempt_index >= len(self.retry_delays):
                    raise self._failure(exc, url, attempts) from exc
                self.sleep(self.retry_delays[attempt_index])
                continue
            if len(raw) > limit:
                raise DownloadError(
                    f"download exceeds {limit} bytes: {url}",
                    url=url,
                    category="policy",
                    attempts=attempts,
                )
            return raw
        raise AssertionError("retry loop exhausted without result")

    def json(self, url: str):
        raw = self.get_bytes(url)
        try:
            return json.loads(raw.decode("utf-8"))
        except (UnicodeError, json.JSONDecodeError) as exc:
            raise DownloadError(
                f"invalid JSON: {exc}",
                url=url,
                category="content",
            ) from exc

    def optional_json(self, url, stage):
        if not url:
            return None
        try:
            return self.json(url)
        except (DownloadError, ValueError, TypeError) as exc:
            self.error(stage, url, exc)
            return None

    def text(self, url):
        raw = self.get_bytes(url)
        try:
            return raw.decode("utf-8")
        except UnicodeError as exc:
            raise DownloadError(f"invalid UTF-8: {exc}", url=url, category="content") from exc

    def optional_text(self, url, stage):
        if not url:
            return None
        try:
            return self.text(url)
        except (DownloadError, ValueError, TypeError) as exc:
            self.error(stage, url, exc)
            return None

    def optional_bytes(self, url, stage):
        if not url:
            return None
        try:
            return self.get_bytes(url)
        except (DownloadError, ValueError, TypeError) as exc:
            self.error(stage, url, exc)
            return None

    def collection(self, url, stage):
        entries = []
        complete = True
        if not url:
            self.error(stage, url, DownloadError("collection URL is missing", url=url, category="missing"))
            return CollectionResult([], False)
        seen = set()
        for _ in range(MAX_PAGES):
            if url in seen:
                self.error(stage, url, DownloadError("pagination loop", url=url, category="content"))
                complete = False
                break
            seen.add(url)
            page = self.optional_json(url, stage)
            if page is None:
                complete = False
                break
            if not isinstance(page, dict) or not isinstance(page.get("entries"), list):
                self.error(stage, url, DownloadError("collection has no entries list", url=url, category="content"))
                complete = False
                break
            if any(not isinstance(item, dict) for item in page["entries"]):
                self.error(stage, url, DownloadError("collection contains a non-object entry", url=url, category="content"))
                complete = False
                break
            entries.extend(page["entries"])
            next_url = page.get("next_collection_link")
            if not next_url:
                return CollectionResult(entries, complete)
            url = next_url
        else:
            self.error(stage, url, DownloadError(f"pagination exceeds {MAX_PAGES} pages", url=url, category="content"))
            complete = False
        return CollectionResult(entries, complete)


if __name__ == "__main__":
    import argparse
    import sys

    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("url", help="HTTPS resource to download")
    args = parser.parse_args()
    try:
        sys.stdout.buffer.write(DownloadClient().get_bytes(args.url))
    except DownloadError as exc:
        parser.exit(2, f"error: {exc}\n")
