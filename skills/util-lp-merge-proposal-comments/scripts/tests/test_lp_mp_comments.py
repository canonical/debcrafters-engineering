"""Offline tests for Launchpad MP comment collection."""

from __future__ import annotations

import json
import sys
import unittest
import urllib.parse
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import lp_mp_comments as M  # noqa: E402


class CollectionTests(unittest.TestCase):
    def test_get_collection_follows_every_page(self) -> None:
        pages = {
            "https://api.launchpad.net/devel/comments": {
                "entries": [{"id": 1}],
                "next_collection_link": "https://api.launchpad.net/devel/comments?page=2",
            },
            "https://api.launchpad.net/devel/comments?page=2": {
                "entries": [{"id": 2}],
                "next_collection_link": None,
            },
        }
        with patch.object(M, "get", side_effect=lambda url: pages[url]) as get:
            entries = M.get_collection("https://api.launchpad.net/devel/comments")
        self.assertEqual(entries, [{"id": 1}, {"id": 2}])
        self.assertEqual(get.call_count, 2)

    def test_optional_404_is_an_exception_not_process_exit(self) -> None:
        with (
            patch.object(M, "DownloadClient") as factory,
            self.assertRaises(M.OptionalGetError),
        ):
            factory.return_value.json.side_effect = M.DownloadError(
                "not found", status=404
            )
            M.get("https://api.launchpad.net/devel/optional", allow_404=True)

    def test_fetch_uses_complete_comment_vote_and_preview_collections(self) -> None:
        mp_url = "https://api.launchpad.net/devel/~u/ubuntu/+source/p/+git/p/+merge/1"
        mp = {
            "all_comments_collection_link": mp_url + "/comments",
            "votes_collection_link": mp_url + "/votes",
            "preview_diffs_collection_link": mp_url + "/previews",
        }
        preview = {"id": 7}
        collections = {
            mp["all_comments_collection_link"]: [{"id": "comment"}],
            mp["votes_collection_link"]: [{"id": "vote"}],
            mp["preview_diffs_collection_link"]: [preview],
        }

        def fake_get(url, **_kwargs):
            if url == mp_url:
                return mp
            if "ws.op=getInlineComments" in url:
                return []
            raise AssertionError(f"unexpected URL: {url}")

        with (
            patch.object(M, "get", side_effect=fake_get),
            patch.object(M, "get_collection", side_effect=lambda url: collections[url]) as collection,
        ):
            comments, votes, inline = M.fetch(mp_url)[1:]
        self.assertEqual(comments, [{"id": "comment"}])
        self.assertEqual(votes, [{"id": "vote"}])
        self.assertEqual(inline, [(preview, [])])
        self.assertEqual(collection.call_count, 3)


    def test_actual_comment_vote_overrides_pending_request(self) -> None:
        reviewer = M.API_ROOT + "~reviewer"
        mp = {
            "web_link": "https://code.launchpad.net/~u/ubuntu/+source/p/+git/p/+merge/1",
            "queue_status": "Needs review",
            "date_created": "2026-01-01T00:00:00Z",
            "date_merged": None,
            "description": "test",
        }
        comments = [
            {
                "self_link": "comment:1",
                "id": 1,
                "owner_link": reviewer,
                "date_created": "2026-01-02T00:00:00Z",
                "vote": "Approve",
                "content": "initial",
            },
            {
                "self_link": "comment:2",
                "id": 2,
                "owner_link": reviewer,
                "date_created": "2026-01-03T00:00:00Z",
                "vote": "Needs Fixing",
                "content": "later",
            },
        ]
        votes = [
            {"reviewer_link": reviewer, "is_pending": True, "date_created": "2026-01-01T00:00:00Z"},
            {"reviewer_link": reviewer, "is_pending": True, "date_created": "2026-01-02T00:00:00Z"},
        ]
        with redirect_stdout(output := StringIO()):
            M.print_text(mp, comments, votes, [])
        self.assertIn("Needs Fixing", output.getvalue())
        self.assertNotIn("pending request", output.getvalue())

        votes.append({"reviewer_link": reviewer, "is_pending": True, "date_created": "2026-01-04T00:00:00Z"})
        with redirect_stdout(reopened := StringIO()):
            M.print_text(mp, comments, votes, [])
        self.assertIn("pending request", reopened.getvalue())
        self.assertNotIn("Approve\n", reopened.getvalue())

    def test_json_preserves_preview_identity_and_staleness(self) -> None:
        mp_url = M.API_ROOT + "~u/ubuntu/+source/p/+git/p/+merge/1"
        preview = {
            "id": 7,
            "title": "source into target",
            "stale": True,
            "source_revision_id": "a" * 40,
            "target_revision_id": "b" * 40,
        }
        with (
            patch.object(M, "fetch", return_value=({"self_link": mp_url}, [], [], [(preview, [])])),
            redirect_stdout(output := StringIO()),
        ):
            M.main(["lp_mp_comments.py", mp_url, "--json"])
        rendered = json.loads(output.getvalue())["inline"][0]
        self.assertEqual(rendered["preview_diff_id"], 7)
        self.assertTrue(rendered["stale"])
        self.assertEqual(rendered["source_revision_id"], "a" * 40)
        self.assertEqual(rendered["target_revision_id"], "b" * 40)

    def test_list_mps_includes_superseded_and_other_terminal_states(self) -> None:
        repo_api = M.API_ROOT + "~u/ubuntu/+source/p/+git/p"
        mp = {
            "source_git_repository_link": repo_api,
            "self_link": repo_api + "/+merge/1",
            "web_link": "https://code.launchpad.net/~u/ubuntu/+source/p/+git/p/+merge/1",
            "queue_status": "Superseded",
            "source_git_path": "refs/heads/fix",
            "target_git_path": "refs/heads/ubuntu/devel",
            "date_created": "2026-01-01T00:00:00Z",
        }

        def collection(url):
            status = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["status"][0]
            return [mp] if status == "Superseded" else []

        with (
            patch.object(M, "get", return_value={"owner_link": M.API_ROOT + "~u"}),
            patch.object(M, "get_collection", side_effect=collection) as get_collection,
            redirect_stdout(output := StringIO()),
        ):
            M.list_mps(repo_api)
        statuses = {
            urllib.parse.parse_qs(urllib.parse.urlsplit(call.args[0]).query)["status"][0]
            for call in get_collection.call_args_list
        }
        self.assertEqual(
            statuses,
            {
                "Needs review",
                "Work in progress",
                "Approved",
                "Rejected",
                "Merged",
                "Code failed to merge",
                "Queued",
                "Superseded",
            },
        )
        self.assertIn(mp["web_link"], output.getvalue())
        self.assertNotIn("no merge proposals", output.getvalue())


if __name__ == "__main__":
    unittest.main()
