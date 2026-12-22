#!/usr/bin/env python3
"""Dump every comment on a Launchpad merge proposal as text.

Usage:
    lp_mp_comments.py <merge-proposal-url-or-api-url> [--json]
    lp_mp_comments.py --mps-for <git-remote-url-or-api-repo-url>

The first form accepts the web URL (.../+merge/514766) or an
api.launchpad.net URL. Prints, in this order:

  1. the proposal header (source, target, status, description, votes);
  2. the general comments, oldest first, with any vote attached;
  3. the inline comments grouped by preview diff and diff line.

Only the Python standard library is used. Comments are read anonymously, so
private merge proposals are not supported.

Inline comments are fetched with the getInlineComments operation, which the
Launchpad web UI calls lazily when it renders the diff. The API does not tie an
inline comment back to the code_review_comment that carries it, so inline
comments are listed by line rather than by comment id. A general comment with
an empty body is usually one whose content is only inline text.
"""

import json
import sys
import urllib.parse
from pathlib import Path

sys.path.insert(
    0,
    str(
        Path(__file__).resolve().parents[2]
        / "util-launchpad-download"
        / "scripts"
    ),
)
from lp_download import DownloadClient, DownloadError  # noqa: E402

API_ROOT = "https://api.launchpad.net/devel/"


class OptionalGetError(Exception):
    """An optional Launchpad resource was unavailable."""


def get(url, allow_404=False):
    try:
        return DownloadClient().json(url)
    except DownloadError as exc:
        if exc.status == 404 and allow_404:
            raise OptionalGetError(f"not found on Launchpad: {url}") from exc
        if exc.status == 404:
            sys.exit(f"not found on Launchpad: {url}")
        sys.exit(str(exc))


def get_collection(url):
    """Return every entry in a Launchpad collection, following pagination."""
    entries = []
    seen = set()
    for _ in range(50):
        if url in seen:
            sys.exit(f"pagination loop on Launchpad: {url}")
        seen.add(url)
        page = get(url)
        entries.extend(page.get("entries", []))
        url = page.get("next_collection_link")
        if not url:
            return entries
    sys.exit("too many Launchpad collection pages")


def to_api_url(url):
    url = url.strip().rstrip("/")
    if url.startswith(API_ROOT):
        return url
    # Web URL: https://code.launchpad.net/<context>/+merge/<id>
    if "code.launchpad.net/" not in url or "/+merge/" not in url:
        sys.exit(f"not a Launchpad merge proposal URL: {url}")
    path = url.split("code.launchpad.net/", 1)[1]
    if "/+merge/" in path and path.rstrip("/").endswith(("+" + "diff", "/+diff")):
        path = path[: path.index("/+diff")]
    return API_ROOT + path.lstrip("/")


def name(person_link):
    return person_link.rstrip("/").rsplit("/", 1)[-1].lstrip("~")


def repo_label(mp, side):
    """Describe the source or target side: repository path plus git path.

    For git MPs the API gives a repository URL such as
    .../~user/ubuntu/+source/pam/+git/pam. Only git MPs are supported; the
    branch fallback merely avoids a crash on an unexpected MP shape.
    """
    repo = mp.get(f"{side}_git_repository_link") or mp.get(f"{side}_branch_link")
    if repo is None:
        return "(unknown)"
    parts = repo.rstrip("/").split("/")
    label = "/".join(parts[-3:]) if parts[-1] == "+git" else parts[-1]
    git_path = mp.get(f"{side}_git_path") or ""
    return f"{label} {git_path}".rstrip()


def remote_to_api_repo(url):
    """Turn a git.launchpad.net remote URL into the API URL of the repository.

    https://git.launchpad.net/~user/ubuntu/+source/pkg
    becomes https://api.launchpad.net/devel/~user/ubuntu/+source/pkg/+git/pkg.
    The +git/<name> suffix is how Launchpad names a git repository inside a
    source package. The rule holds for contributor repositories
    (~user/ubuntu/+source/pkg). It does not hold for the git-ubuntu-import
    repository whose canonical clone URL is git.launchpad.net/ubuntu/+source/pkg;
    that one has no API path that follows from its clone URL, so pass its
    API URL instead (see list_mps).
    """
    url = url.strip().rstrip("/")
    if url.startswith(API_ROOT) and "/+git/" in url:
        return url
    for prefix in ("https://git.launchpad.net/", "https://code.launchpad.net/"):
        if url.startswith(prefix):
            path = url[len(prefix):]
            break
    else:
        sys.exit(f"not a Launchpad git repository URL: {url}")
    # The path may already end in /+git/<name>; otherwise add it.
    if "/+git/" not in path:
        if "/+source/" not in path:
            sys.exit(f"cannot infer the repository from the URL: {url}")
        path = path + "/+git/" + path.split("/+source/", 1)[1].split("/", 1)[0]
    return API_ROOT + path


def fetch(mp_url):
    mp = get(mp_url)
    comments = get_collection(mp["all_comments_collection_link"])
    votes = get_collection(mp["votes_collection_link"])
    previews = get_collection(mp["preview_diffs_collection_link"])
    inline = []
    for pd in previews:
        op = (
            mp_url
            + "?ws.op=getInlineComments&previewdiff_id="
            + str(pd["id"])
        )
        try:
            items = get(op, allow_404=True)
        except Exception as exc:  # noqa: BLE001 - report and keep going
            items = [{"error": str(exc)}]
        inline.append((pd, items))
    return mp, comments, votes, inline


def print_text(mp, comments, votes, inline):
    print("=== Merge proposal ===")
    print(f"URL:      {mp['web_link']}")
    print(f"Status:   {mp['queue_status']}")
    print(f"Source:   {repo_label(mp, 'source')}")
    print(f"Target:   {repo_label(mp, 'target')}")
    src_repo = mp.get("source_git_repository_link")
    if src_repo:
        # Resolve the repository to its clone URL once; the MP only carries
        # the API link of the repository, not its https://git.launchpad.net URL.
        try:
            print(f"Clone URL: {get(src_repo, allow_404=True)['git_https_url']}")
        except Exception as exc:  # noqa: BLE001
            print(f"Clone URL: (not resolved: {exc})")
    print(f"Created:  {mp['date_created'][:10]}")
    print(f"Merged:   {(mp.get('date_merged') or 'not merged')[:10]}")
    print("\n--- Description ---")
    print(mp.get("description") or "(no description)")

    print("\n--- Review votes (latest per reviewer) ---")
    latest = {}
    pending = {}
    for v in votes:
        if v["is_pending"] and (
            v["reviewer_link"] not in pending
            or v["date_created"] > pending[v["reviewer_link"]]["date_created"]
        ):
            pending[v["reviewer_link"]] = v
    # The comment carries both the actual verdict and its creation time. A
    # vote request can remain pending even after that reviewer has commented.
    for c in comments:
        if c.get("vote") and (
            c["owner_link"] not in latest
            or c["date_created"] > latest[c["owner_link"]]["date_created"]
        ):
            latest[c["owner_link"]] = c
    for reviewer in sorted(set(pending) | set(latest), key=name):
        request = pending.get(reviewer)
        actual = latest.get(reviewer)
        if request and (
            not actual or request["date_created"] > actual["date_created"]
        ):
            print(f"{name(reviewer):<25} pending request")
        elif actual:
            print(f"{name(reviewer):<25} {actual['vote']}")
        else:
            print(f"{name(reviewer):<25} pending request")
    if not latest and not pending:
        print("(none)")

    print("\n=== General comments ===")
    for c in sorted(comments, key=lambda c: c["date_created"]):
        vote = f"  [vote: {c['vote']}]" if c.get("vote") else ""
        print(
            f"\n##### comment {c['id']}  {name(c['owner_link'])}  "
            f"{c['date_created'][:16]}{vote}"
        )
        print(c.get("content") or "(empty body; content is probably inline)")

    for pd, items in inline:
        state = "STALE: source or target moved; compare revisions" if pd.get("stale") else "current"
        print(
            f"\n=== Inline comments on preview diff {pd['id']} "
            f"({pd['title']}; {state}) ==="
        )
        if not items:
            print("(none)")
        for it in items:
            if "error" in it:
                print(f"error fetching inline comments: {it['error']}")
                continue
            print(
                f"\n##### line {it['line_number']}  {name(it['person']['self_link'])}  "
                f"{it['date'][:16]}"
            )
            print(it["text"])


def list_mps(repo_api_url):
    """Print every merge proposal whose source is the given repository.

    The distribution source package (ubuntu/+source/<pkg>) exposes
    getMergeProposals, which covers all contributors. Filter by source
    repository, since the proposal's own object has no such operation.
    """
    repo = get(repo_api_url)
    owner = name(repo["owner_link"]).lstrip("~")
    # The target's distribution/source package: derive from the repository's
    # project path (~user/ubuntu/+source/pkg/+git/pkg -> ubuntu/+source/pkg).
    parts = repo_api_url.split("/devel/", 1)[1].split("/")
    # ~user/ubuntu/+source/pkg/+git/pkg
    distro = parts[1]
    source = parts[3]
    pkg_url = f"{API_ROOT}{distro}/+source/{source}"
    rows = []
    # Merged proposals are not in the default listing; ask for each status
    # in turn so the result is complete.
    for status in (
        "Needs review",
        "Work in progress",
        "Approved",
        "Rejected",
        "Merged",
        "Code failed to merge",
        "Queued",
        "Superseded",
    ):
        url = pkg_url + "?ws.op=getMergeProposals&status=" + urllib.parse.quote(status)
        rows.extend(get_collection(url))
    seen = set()
    for mp in sorted(rows, key=lambda m: m["date_created"], reverse=True):
        if mp["source_git_repository_link"] != repo_api_url:
            continue
        if mp["self_link"] in seen:
            continue
        seen.add(mp["self_link"])
        label = f"{owner}/{source}"
        print(
            f"{mp['web_link']}  [{mp['queue_status']}]  "
            f"{mp['source_git_path']} -> {mp.get('target_git_path') or '?'}"
        )
    if not seen:
        print(f"(no merge proposals with {repo_api_url} as source)")


def main(argv):
    if len(argv) < 2:
        sys.exit(__doc__)
    if argv[1] == "--mps-for":
        if len(argv) != 3:
            sys.exit("--mps-for needs exactly one repository URL")
        list_mps(remote_to_api_repo(argv[2]))
        return
    args = [a for a in argv[1:] if not a.startswith("--")]
    as_json = "--json" in argv
    if len(args) != 1:
        sys.exit(__doc__)
    mp, comments, votes, inline = fetch(to_api_url(args[0]))
    if as_json:
        print(
            json.dumps(
                {
                    "mp": mp,
                    "comments": comments,
                    "votes": votes,
                    "inline": [
                        {
                            "preview_diff_id": pd["id"],
                            "title": pd["title"],
                            "stale": pd.get("stale"),
                            "source_revision_id": pd.get("source_revision_id"),
                            "target_revision_id": pd.get("target_revision_id"),
                            "comments": items,
                        }
                        for pd, items in inline
                    ],
                },
                indent=2,
            )
        )
    else:
        print_text(mp, comments, votes, inline)


if __name__ == "__main__":
    main(sys.argv)
