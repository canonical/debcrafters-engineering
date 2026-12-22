---
name: util-lp-merge-proposal-comments
description: Read all comments on a Launchpad merge proposal, including inline (diff) comments and review votes, and map the proposal to the local branch that produced it. Use when asked to read, summarise, or act on the comments of a Launchpad merge proposal (MP), code review, or "+merge" URL, or to find which local branch a merge proposal corresponds to.
---

# Launchpad merge proposal comments

## Persona & Role

**Role:** You are a thorough reviewer's assistant: you need the complete record of a code review on a Launchpad merge proposal before acting on it, summarising it, or deciding whether earlier feedback has been addressed.

Launchpad stores a review in two places. General comments appear in the conversation on the proposal page. Inline comments are attached to lines of the diff and the page only loads them when the reader opens the diff. A comment that was posted only as inline text shows up in the conversation with an empty body, so a reader who looks only at the conversation misses the substantive part of the review.

## Prerequisites

- `python3` (standard library only; no Launchpad credentials needed for public proposals).
- The script at `scripts/lp_mp_comments.py`, next to this file.
- `util-launchpad-download` for bounded retries on API and preview-diff downloads.

## Inputs

A merge proposal URL. Both forms work:

- the web URL, for example `https://code.launchpad.net/~user/ubuntu/+source/pkg/+git/pkg/+merge/123456`
- the API URL, `https://api.launchpad.net/devel/.../+merge/123456`

## Workflow

### 1. Fetch everything

```bash
python3 <skill-dir>/scripts/lp_mp_comments.py '<merge-proposal-url>'
```

The script prints the proposal header and description, the review votes, every general comment with its vote, and every inline comment grouped by preview diff and diff line. Pass `--json` if the result is to be processed further.

*Criterion: The output shows a header, a vote list, a general comment list, and at least one preview diff section.*

### 2. Check for signs of missing content

Look at the output before trusting it.

- A general comment with the text `(empty body; content is probably inline)` means the comment was posted as inline text. Read the inline section for its content.
- If the inline section prints `error fetching inline comments`, the proposal may be private or the preview diff may be stale. Report that; do not describe the review as complete.
- If there are no inline comments at all, say so. Do not invent a discussion that is not there.
- A preview diff heading marked `STALE` means Launchpad detected a source or target change; it does not necessarily mean the source was superseded. Compare the embedded source and target revisions to distinguish them. Inline comments still record what reviewers asked for at the time, but line numbers refer to that preview diff. Map those lines with that diff's id, not the newest one, and say which diff a comment came from.

*Criterion: Every empty-body general comment has been matched to inline text, or the gap is reported.*

### 3. Map lines to files

Inline comments are keyed by the line number of the preview diff, not by file and line in the source. To find the file a comment refers to, download the diff and locate that line:

```bash
python3 <skill-dir>/../util-launchpad-download/scripts/lp_download.py \
  '<web-url>/+preview-diff/<id>/+files/preview.diff' | sed -n '<line>p'
```

The id is in the inline section heading (`preview diff 1148484`). The last `+++ b/<path>` header before that line gives the file:

```bash
python3 <skill-dir>/../util-launchpad-download/scripts/lp_download.py \
  '<web-url>/+preview-diff/<id>/+files/preview.diff' \
  | head -n <line> | rg '^\+\+\+ ' | tail -1
```

A `+` or `-` prefix on the line itself tells whether the comment sits on an added or a removed line.

*Criterion: Each inline comment is reported with the file it belongs to.*

### 4. Map a local branch to its merge proposal

Given a local checkout, find the merge proposal (if any) whose source is this repository. The proposal page lists the repository and branch; the reverse lookup needs one query, which the script does:

```bash
python3 <skill-dir>/scripts/lp_mp_comments.py --mps-for "$(git remote get-url <remote>)"
```

It derives the source package from the remote URL and asks the package for all its merge proposals, then keeps those whose source repository is this one. Each result shows the proposal URL, its queue status, and the source and target branches. Match the branch:

- The source branch (`refs/heads/<name>`) is the one the proposal was opened from. If it equals the local branch's upstream, that is the proposal.
- More than one result means several branches of this repository have proposals. Pick the one whose source branch matches.

To check that the local branch still *is* the reviewed state, compare commits rather than names. The preview diff header in the script's MP output (`8419a5a into 3675cb5`) gives the source revision the reviewers saw; `source_revision_id` in the `--json` output carries the same value in full. Then:

```bash
git merge-base --is-ancestor <source-revision> <local-branch> && echo "local is at or ahead of the reviewed state"
```

A branch at or descended from the reviewed revision may already contain fixes for the comments; one that has diverged does not match the review.

*Criterion: Each local branch has been matched to a proposal by source repository and branch name, or reported as having none.*

### 5. Establish the order of the discussion

Inline comments carry a timestamp but not a parent comment id, so the API does not say which comment a reply answers. Treat the list as chronological. When two reviewers disagree on one line, the timestamp order shows who said what last.

*Criterion: The summary keeps the chronological order and names the reviewer for each statement.*

### 6. Report

Write a summary with these parts:

1. Proposal: source and target, status, who proposed it, a one-line statement of what it does.
2. Votes: who voted, and what the current verdict of each reviewer is. Actual vote-bearing comments determine the latest completed verdict. A pending request newer than that verdict means the review is pending again; older requests do not hide the completed vote. Earlier votes are history.
3. General comments: each request or objection, with its author, and whether a later comment answered it.
4. Inline comments, by file and line: the point raised, the discussion, and the outcome (agreed, withdrawn, or open).
5. Open items: anything a reviewer asked for that no later comment shows as done.

Quote the reviewers where the exact wording matters. Keep the names that Launchpad shows, since the reader will see the same names on the proposal page.

*Criterion: A reader who has not opened the proposal can tell what was asked, by whom, and what is still outstanding.*

## Tests

Run the offline regression tests from this skill directory:

```bash
PYTHONDONTWRITEBYTECODE=1 python3 -m unittest discover -s scripts/tests -v
```

The tests cover paginated comment, vote, and preview-diff collection so long review histories are not silently truncated.

## Limitations

- Only git-backed merge proposals are covered. Bazaar branch MPs are out of scope.
- `--mps-for` derives the repository from a `~owner/ubuntu/+source/<pkg>` remote URL. The main Ubuntu repository (`git.launchpad.net/ubuntu/+source/<pkg>`) has a different API path that does not follow from its URL; pass the API URL `https://api.launchpad.net/devel/~git-ubuntu-import/ubuntu/+source/<pkg>/+git/<pkg>` for that one.
- Private merge proposals need authentication. The script reads anonymously and will fail on them; use an authenticated `launchpadlib` session in that case.
- Inline comments are listed by diff line. The API does not expose which `code_review_comment` they belong to, so an inline thread cannot be linked to the empty general comment it produced.
- `getInlineComments` returns comments on one preview diff. The script lists each preview with its stale flag and source/target revisions in text and JSON. A stale preview may have a current source and moved target; compare both rather than assuming only the newest preview matches the current branch.
- Draft inline comments (unpublished, visible only to their author) are not included.
