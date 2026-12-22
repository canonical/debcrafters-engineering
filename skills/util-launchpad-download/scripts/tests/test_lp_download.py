"""Offline tests for bounded Launchpad downloads."""

from __future__ import annotations

import unittest
import urllib.error
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lp_download as M  # noqa: E402


class Response:
    def __init__(self, data=b""):
        self.data = data

    def __enter__(self):
        return self

    def __exit__(self, *_):
        return None

    def read(self, _limit):
        return self.data


def sequence_client(results, hosts=None):
    calls = []
    sleeps = []

    def opener(request, timeout):
        calls.append(request.full_url)
        result = results[min(len(calls) - 1, len(results) - 1)]
        if isinstance(result, Exception):
            raise result
        return Response(result)

    client = M.DownloadClient(
        opener=opener,
        allowed_hosts=hosts or M.DEFAULT_HOSTS,
        sleep=sleeps.append,
    )
    return client, calls, sleeps


class DownloadTests(unittest.TestCase):
    def test_retry_schedule_and_success(self):
        client, calls, sleeps = sequence_client(
            [
                urllib.error.HTTPError("https://api.launchpad.net/devel/x", 429, "rate", {}, None),
                urllib.error.HTTPError("https://api.launchpad.net/devel/x", 500, "server", {}, None),
                TimeoutError("timeout"),
                b"ok",
            ]
        )
        self.assertEqual(client.get_bytes("https://api.launchpad.net/devel/x"), b"ok")
        self.assertEqual(len(calls), 4)
        self.assertEqual(sleeps, [0, 5, 30])
        self.assertEqual(client.errors, [])

    def test_transient_exhaustion_reports_attempts_only_on_failure(self):
        client, calls, sleeps = sequence_client(
            [TimeoutError("timeout")] * 5
        )
        with self.assertRaises(M.DownloadError) as caught:
            client.get_bytes("https://api.launchpad.net/devel/x")
        self.assertEqual(caught.exception.attempts, 5)
        self.assertEqual(caught.exception.category, "transient_exhausted")
        self.assertEqual(sleeps, [0, 5, 30, 120])
        self.assertIn("after 5 attempts", str(caught.exception))

    def test_permanent_403_is_not_retried(self):
        client, calls, sleeps = sequence_client(
            [urllib.error.HTTPError("https://api.launchpad.net/devel/x", 403, "forbidden", {}, None)]
        )
        with self.assertRaises(M.DownloadError) as caught:
            client.get_bytes("https://api.launchpad.net/devel/x")
        self.assertEqual(caught.exception.category, "access_denied")
        self.assertEqual(caught.exception.status, 403)
        self.assertEqual(caught.exception.attempts, 1)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_large_retry_after_stops_instead_of_waiting(self):
        client, calls, sleeps = sequence_client(
            [urllib.error.HTTPError("https://api.launchpad.net/devel/x", 429, "rate", {"Retry-After": "999"}, None)]
        )
        with self.assertRaises(M.DownloadError) as caught:
            client.get_bytes("https://api.launchpad.net/devel/x")
        self.assertEqual(caught.exception.category, "retry_later")
        self.assertEqual(caught.exception.retry_after, 999)
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_successful_empty_bytes_are_not_failure(self):
        client, _, _ = sequence_client([b""])
        self.assertEqual(client.get_bytes("https://api.launchpad.net/devel/x"), b"")

    def test_invalid_json_is_not_retried(self):
        client, calls, sleeps = sequence_client([b"not-json"])
        with self.assertRaises(M.DownloadError) as caught:
            client.json("https://api.launchpad.net/devel/x")
        self.assertEqual(caught.exception.category, "content")
        self.assertEqual(len(calls), 1)
        self.assertEqual(sleeps, [])

    def test_valid_empty_collection_is_complete(self):
        client, _, _ = sequence_client([b'{"entries": [], "next_collection_link": null}'])
        result = client.collection("https://api.launchpad.net/devel/x", "test")
        self.assertTrue(result.complete)
        self.assertEqual(result, [])
        self.assertEqual(client.errors, [])

    def test_partial_collection_is_not_confirmed_empty_or_complete(self):
        second = "https://api.launchpad.net/devel/x?page=2"
        client, _, _ = sequence_client(
            [
                ('{"entries": [{"id": 1}], "next_collection_link": "' + second + '"}').encode(),
                urllib.error.HTTPError(second, 500, "server", {}, None),
            ]
        )
        result = client.collection("https://api.launchpad.net/devel/x", "test")
        self.assertFalse(result.complete)
        self.assertEqual(result, [{"id": 1}])
        self.assertTrue(client.errors)

    def test_non_object_collection_entry_is_incomplete(self):
        client, _, _ = sequence_client([b'{"entries": [null]}'])
        result = client.collection("https://api.launchpad.net/devel/x", "test")
        self.assertFalse(result.complete)
        self.assertEqual(result, [])
        self.assertEqual(client.errors[0]["category"], "content")

    def test_missing_collection_url_is_incomplete(self):
        client, _, _ = sequence_client([])
        result = client.collection(None, "test")
        self.assertFalse(result.complete)
        self.assertEqual(result, [])
        self.assertEqual(client.errors[0]["category"], "missing")

    def test_redirect_host_policy_is_enforced(self):
        client, _, _ = sequence_client([])
        with self.assertRaises(M.DownloadError) as caught:
            client.get_bytes("https://example.com/file")
        self.assertEqual(caught.exception.category, "policy")


if __name__ == "__main__":
    unittest.main()
