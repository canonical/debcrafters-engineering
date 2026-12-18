#!/usr/bin/env python3
"""Deterministic policy for triaging Ubuntu packages stuck in -proposed.

One self-contained, stdlib-only script: no network, no clock, no files
written. The orchestrator fetches data and calls it through the CLI at the
bottom; people and agents run the same commands by hand. JSON in on stdin,
JSON out on stdout:

    proposed_migration.py classify   {"entry": ExcuseEntry, "config": Config, "scope"?: Scope}
                                                                                -> Classification
    proposed_migration.py assess     {"entry", "classification", "evidence": {id: ...}, "config"}
                                                                                -> Assessment
        (an Assessment may ask for investigations: agent work, answered as more
        evidence; see references/investigations.md)
    proposed_migration.py finalize   {"draft": BugDraft}                       -> BugDraft (text to file)
    proposed_migration.py dedup      {"draft", "lp_bugs": LpBugs, "config"}    -> Dedup
    proposed_migration.py render     ReportInput            -> {"markdown", "summary", "drafts"}
    proposed_migration.py parse-adt-history --package P --series S --arch A [--trigger SRC/VER]
                                               < history page HTML -> AdtHistory
    proposed_migration.py parse-adt-log        < autopkgtest log   -> AdtFailure
    proposed_migration.py parse-build-log      < build log         -> {reason, reason_kind, snippet, binaries}
    proposed_migration.py contract                                 -> {"version": N}

Exit codes: 0 ok; 64 invalid input (bad JSON, missing field); 70 internal
error (a bug here). Both non-zero codes are permanent: re-running with the
same input gives the same result.

Sections, in pipeline order: data model, parsing evidence, classify, assess
(judge / draft / dedup), render, CLI.
"""

from __future__ import annotations

import argparse
import hashlib
import html
import json
import re
import sys
import traceback
import urllib.parse
from collections import defaultdict
from dataclasses import asdict, dataclass, field, fields, is_dataclass
from typing import Any, TypeVar, get_args, get_origin, get_type_hints

###############################################################################
# DATA MODEL
#
# Data contract for the proposed-migration triage scripts.
#
# Everything crosses the script boundary as JSON. These dataclasses define the
# shapes and are the single place to look for field meanings. ``from_dict``
# ignores unknown keys so producers (the orchestrator) can add fields without
# breaking older scripts.
#
# Stdlib only: the scripts must run under any python3 >= 3.10 without a venv.
###############################################################################

T = TypeVar("T")


def from_dict(cls: type[T], data: dict[str, Any] | None) -> T:
    """Build dataclass ``cls`` from a dict, recursing into nested dataclasses
    (including ``list[X]``, ``dict[str, X]`` and ``X | None``)."""
    data = data or {}
    hints = get_type_hints(cls)
    kwargs: dict[str, Any] = {}
    for f in fields(cls):  # type: ignore[arg-type]
        if f.name not in data:
            continue
        kwargs[f.name] = _convert(hints[f.name], data[f.name])
    return cls(**kwargs)


def _convert(tp: Any, value: Any) -> Any:
    if value is None:
        return None
    origin, args = get_origin(tp), get_args(tp)
    if origin in (list, tuple) and args:
        return [_convert(args[0], v) for v in value]
    if origin is dict and len(args) == 2:
        return {k: _convert(args[1], v) for k, v in value.items()}
    if args and type(None) in args:  # Optional / X | None
        inner = [a for a in args if a is not type(None)]
        return _convert(inner[0], value) if len(inner) == 1 else value
    if is_dataclass(tp) and isinstance(value, dict):
        return from_dict(tp, value)
    return value


def to_dict(obj: Any) -> Any:
    return asdict(obj) if is_dataclass(obj) else obj


# --------------------------------------------------------------------------- input
@dataclass
class AdtResult:
    package: str  # whose TEST ran
    version: str  # tested version; "" when Britney says "unknown"
    arch: str
    state: str  # REGRESSION | RUNNING-REFERENCE | IGNORE-FAIL | RUNNING (own test only)
    log_url: str = ""
    retry_url: str = ""  # Britney's request.cgi link: a retry with the upload's trigger


@dataclass
class ExcuseEntry:
    """One source version in -proposed (produced by the orchestrator from Britney's data)."""

    source: str
    new_version: str
    old_version: str = ""
    verdict: str = ""
    is_candidate: bool = False
    age_days: float | None = None
    reasons: list[str] = field(default_factory=list)
    missing_builds: list[str] = field(default_factory=list)
    missing_builds_unimportant: list[str] = field(default_factory=list)
    blocked_by: list[str] = field(default_factory=list)
    migrate_after: list[str] = field(default_factory=list)
    component_mismatch: list[str] = field(default_factory=list)
    update_excuse_bugs: list[str] = field(default_factory=list)
    autopkgtest: list[AdtResult] = field(default_factory=list)
    adt_counts: dict[str, int] = field(default_factory=dict)
    adt_running: list[str] = field(default_factory=list)
    issues: list[str] = field(default_factory=list)
    maintainer: str = ""
    hash: str = ""


@dataclass
class Config:
    series: str
    bot: str = ""  # LP login of the bot: recognises bugs the bot filed
    owner_team: str = "canonical-debcrafters"
    max_adt_arches_own: int = 1  # evidence budget: arches probed per own-test finding
    max_adt_arches_rdep: int = 2  # ... per blocker finding
    max_rdep_probed: int = (
        6  # blocker findings probed per entry (sphinx has ~60 blockers)
    )
    recheck_hours_default: float = 24.0
    max_same_retries: int = (
        2  # retries with the upload's own triggers, per test/version/arch
    )
    bulk_retry_threshold: int = 5  # this many failing tests: retry them all
    max_retry_candidates: int = (
        3  # more packages that may fix a test: all-proposed=1 instead
    )


# -------------------------------------------------------------------- classification
FINDING_KINDS = (
    "own_test",
    "build",
    "component",
    "depends",
    "rdep_test",
    "blocked_by",
    "waiting",
    "unrecognised",
)
PRIORITY = {
    "own_test": 1,
    "build": 1,
    "component": 1,
    "depends": 1,
    "rdep_test": 2,
    "blocked_by": 3,
    "waiting": 3,
    "unrecognised": 3,
}


@dataclass
class Finding:
    """One thing standing between this upload and the release pocket."""

    id: str  # stable within an entry: "own_test", "rdep:<pkg>/<ver>", "build", ...
    kind: str  # one of FINDING_KINDS
    priority: int  # 1 needs action | 2 another package's test | 3 nothing to do here
    package: str  # whose problem it is (the upload's source, or the blocker)
    version: str  # the version that fails (for tests: the TESTED version)
    arches: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)  # the excuse facts behind it
    log_urls: dict[str, str] = field(
        default_factory=dict
    )  # arch -> latest log Britney links
    retry_urls: dict[str, str] = field(default_factory=dict)  # arch -> Britney's retry
    out_of_scope: bool = False  # outside the Scope: reported, not probed or acted on


@dataclass
class EvidenceRequest:
    """Something the orchestrator must fetch before assessment. ``id`` is the
    key the result must be returned under."""

    id: str
    kind: str  # adt_history | builds | debian_bugs | lp_bugs | proposed_versions
    params: dict[str, Any] = field(default_factory=dict)


@dataclass
class Scope:
    """What to triage of an upload. An upload from outside the team is triaged
    only for what is in the way of the team's: all of it when a team upload
    waits for it, only the team's packages' tests when those hold it up."""

    tests_of: list[str] | None = None  # None: everything; else only these tests


@dataclass
class Classification:
    source: str
    version: str
    status: str  # needs-action | blocked-by-others | waiting | candidate
    findings: list[Finding] = field(default_factory=list)
    requests: list[EvidenceRequest] = field(default_factory=list)


# --------------------------------------------------------------------------- evidence
@dataclass
class AdtRun:
    version: str
    triggers: str
    date: str
    result: str  # pass | fail | tmpfail | error | neutral
    log_url: str = ""
    requester: str = ""


@dataclass
class AdtFailure:
    reason: str = ""
    failing: list[str] = field(default_factory=list)  # failing subtest names
    snippet: list[str] = field(default_factory=list)
    infra: str = ""  # matched infra signature, "" if none
    stderr_only: list[str] = field(
        default_factory=list
    )  # failing only because of stderr output


@dataclass
class AdtHistory:
    """Result of an ``adt_history`` request (history page + newest failing log).
    Every field has a default: unavailable evidence arrives as ``{"error": ...}``."""

    package: str = ""
    series: str = ""
    arch: str = ""
    runs: list[AdtRun] = field(default_factory=list)  # newest first, capped
    log_to_fetch: str = ""  # set by parse-adt-history: the newest failing run's log
    failure: AdtFailure | None = None
    error: str = ""  # fetch/parse problem: the evidence is unavailable


@dataclass
class BuildInfo:
    state: str = ""
    date: str = ""
    web_link: str = ""
    log_url: str = ""
    reason: str = ""
    reason_kind: str = (
        ""  # compiler | build-deps | test-suite | other (parse-build-log)
    )
    snippet: list[str] = field(default_factory=list)


@dataclass
class OtherSource:
    source: str
    version: str
    pocket: str


@dataclass
class Builds:
    """Result of a ``builds`` request (Launchpad build records for one source version)."""

    source: str = ""
    version: str = ""
    arches: dict[str, BuildInfo] = field(default_factory=dict)
    binaries: list[str] = field(default_factory=list)  # from a successful build log
    superseded_by: list[OtherSource] = field(
        default_factory=list
    )  # other sources publishing them
    error: str = ""


@dataclass
class DebianBug:
    id: str
    package: str = ""  # the source name the bug was found under (renames: may differ)
    severity: str = ""
    subject: str = ""
    date: str = ""
    tags: list[str] = field(default_factory=list)
    forwarded: str = ""
    pending: str = ""
    found: list[str] = field(default_factory=list)
    url: str = ""


@dataclass
class DebianBugs:
    packages: list[str] = field(
        default_factory=list
    )  # names queried (renamed sources: several)
    bugs: list[DebianBug] = field(default_factory=list)
    error: str = ""


@dataclass
class LpBug:
    id: str
    title: str = ""
    description: str = ""
    owner: str = ""
    tags: list[str] = field(default_factory=list)
    statuses: list[str] = field(default_factory=list)
    url: str = ""
    error: str = ""


@dataclass
class LpBugs:
    target: str = ""
    bugs: list[LpBug] = field(default_factory=list)
    error: str = ""


@dataclass
class ProposedVersions:
    """Result of a ``proposed_versions`` request: the versions of one source
    published in the series' -proposed pocket."""

    source: str = ""
    versions: list[str] = field(default_factory=list)
    error: str = ""


EVIDENCE_TYPES = {
    "proposed_versions": ProposedVersions,
    "adt_history": AdtHistory,
    "builds": Builds,
    "debian_bugs": DebianBugs,
    "lp_bugs": LpBugs,
}


# -------------------------------------------------------------------------- assessment
ACTIONS = ("file_bug", "no_action", "wait", "retry")
RETRY_KINDS = ("same", "with-trigger", "reference")
REQUEST_CGI = "https://autopkgtest.ubuntu.com/request.cgi"


@dataclass
class RetryRequest:
    """A test run to request (request.cgi). The orchestrator runs the gate:
    ``reference`` and ``all_proposed`` requests always need a person's approval,
    because a failing reference run makes the test's baseline red."""

    id: str  # "retry:<digest>": the same request has the same id
    kind: str  # same | with-trigger | reference
    package: str  # whose test
    version: str  # the tested version the retry is about
    arch: str
    series: str
    triggers: list[str] = field(default_factory=list)  # ["src/ver", ...]
    all_proposed: bool = False  # all-proposed=1: no apt pinning to the triggers
    why: str = ""
    url: str = ""  # request.cgi URL: a person can also just open it
    finding_id: str = ""
    bulk: bool = False  # part of the upload's bulk round (approved as one)


@dataclass
class BugDraft:
    target: str  # source package the bug is filed against
    version: str  # version named in the title (tested version for tests)
    title: str
    description: str
    tags: list[str] = field(default_factory=list)
    blocked: dict[str, str] = field(
        default_factory=dict
    )  # upload in -proposed -> version held up (blocker bugs)
    debian_source: str = ""  # add a Debian/<source> task: a matching Debian bug exists
    debian_bug: str = ""  # that Debian bug: the task is linked to it (no bug, no task)
    kind: str = ""  # test | build | component | depends  (part of the bug's identity)


@dataclass
class Dedup:
    action: str  # create | skip-own | skip-existing | defer
    why: str
    existing: list[str] = field(default_factory=list)


@dataclass
class Verdict:
    finding_id: str
    action: str  # file_bug | no_action | wait
    reason: str  # one sentence, markdown
    heading: str  # the report's "### ..." line
    arches: list[str] = field(default_factory=list)
    logs: dict[str, str] = field(default_factory=dict)  # label -> url
    facts: list[str] = field(default_factory=list)
    recheck_hours: float | None = None
    draft: BugDraft | None = None
    dedup: Dedup | None = None
    evidence: str = (
        "ok"  # ok | unavailable | unprobed | no-run (no run with the upload as trigger seen)
    )
    evidence_error: str = ""  # error type when unavailable (e.g. SourceBlocked)
    attribution: str = (
        ""  # caused-by-upload: the upload in -proposed is what breaks this (rdep) test
    )
    retries: list[RetryRequest] = field(default_factory=list)  # action "retry"
    basis: str = (
        ""  # reference-fail: a bug because a reference run of the version fails
    )


INVESTIGATION_KINDS = ("failure-line", "blocker")


@dataclass
class InvestigationRequest:
    """Something only an agent can work out, asked for by ``assess``. The
    orchestrator runs it (references/investigations.md says how) and passes the
    answer back as evidence under ``id``. The id changes only when the thing to
    look at changes (another log, other excuse lines), so each is run once."""

    id: str  # "inv:<kind>:<digest>"
    kind: str  # failure-line | blocker
    finding_id: str
    source: str  # the upload in -proposed
    version: str
    series: str
    package: str = ""  # whose log (failure-line)
    arch: str = ""
    log_url: str = ""  # the log to read (failure-line)
    lines: list[str] = field(default_factory=list)  # Britney's lines (blocker)


@dataclass
class Investigation:
    """An agent's answer to an InvestigationRequest. The agent fills the first
    fields; the orchestrator sets ``verified`` (every excerpt line and failing
    test name occurs verbatim in the log), ``error`` (no valid answer) and
    ``run`` (which agent run, for the record).

    What an answer may change is deliberately small: a verified excerpt replaces
    the quoted log lines, and a verified testbed problem stops a draft. An
    answer never creates a bug that the scripts would not have drafted."""

    found: bool = False
    summary: str = ""  # one sentence, the agent's own words (never put in a bug)
    failing: list[str] = field(default_factory=list)  # failing test names
    excerpt: list[str] = field(default_factory=list)  # verbatim lines from the log
    infra: bool = False  # the run failed because of the testbed, not the test
    sources: list[str] = field(default_factory=list)  # URLs read (blocker)
    verified: bool = False
    error: str = ""
    run: str = ""


@dataclass
class Assessment:
    source: str
    version: str
    status: str
    verdicts: list[Verdict] = field(default_factory=list)
    recheck_hours: float | None = None  # earliest useful re-assessment
    debian_line: str = ""
    links: dict[str, str] = field(default_factory=dict)
    investigations: list[InvestigationRequest] = field(
        default_factory=list
    )  # still to run
    retries: list[RetryRequest] = field(default_factory=list)  # all verdicts' retries
    requests: list[EvidenceRequest] = field(
        default_factory=list
    )  # more evidence wanted: fetch it and assess again


# ----------------------------------------------------------------------------- report
@dataclass
class BugOutcome:
    """State of a bug-filing workflow, as reported back to the item."""

    key: str
    target: str
    version: str
    title: str
    state: (
        str  # pending | would-create | awaiting-approval | created | skipped | failed
    )
    bug_id: str = ""
    url: str = ""
    detail: str = ""


@dataclass
class Follow:
    """Why an upload is triaged (the orchestrator's view). An upload from
    outside the team has team False and a reason in blocks or held_up_by."""

    team: bool = False  # one of the team's own uploads
    blocks: list[str] = field(
        default_factory=list
    )  # "src/ver" of uploads that wait for this one (blocked by / migrate after)
    held_up_by: list[str] = field(
        default_factory=list
    )  # the team's packages whose tests hold this upload up
    scope: Scope | None = None


@dataclass
class ItemReport:
    source: str
    new_version: str
    old_version: str = ""
    age_days: float | None = None
    state: str = ""  # too-new | assessed | error | ...
    update_excuse_bugs: list[str] = field(default_factory=list)
    assessment: Assessment | None = None
    bugs: list[BugOutcome] = field(default_factory=list)
    error: str = ""
    follow: Follow | None = None  # None: one of the team's uploads
    retry_states: dict[str, str] = field(
        default_factory=dict
    )  # RetryRequest.id -> what the orchestrator did with it (one line)


@dataclass
class ReportInput:
    series: str
    team: str
    generated: str  # data timestamp (Last-Modified of the excuses file)
    now: str
    mode: str  # filing mode: off | dry-run | approval | auto
    min_age_days: float
    items: list[ItemReport] = field(default_factory=list)
    regressing_other: int = 0
    skills_sha: str = ""
    followed_capped: bool = (
        False  # the orchestrator's limit on followed uploads was hit
    )


###############################################################################
# PARSING EVIDENCE
#
# Parsers for raw evidence the orchestrator fetched: autopkgtest history pages,
# autopkgtest logs and Launchpad build logs. Pure text -> dataclass.
#
# The orchestrator never interprets these documents itself; tuning *what counts
# as the failure line* happens here, in the shared skill.
###############################################################################

MAX_RUNS = (
    40  # busy packages run often; the run triggered by the upload must stay in view
)
SUMMARY = "@@@@@@@@@@@@@@@@@@@@ summary"
# Signatures of a testbed/infrastructure abort (not a failure of the package).
INFRA = (
    "eof from the virtualisation server",
    "testbed failure",
    "no output received",
    "failed to mount",
    "cannot allocate memory",
    "connection timed out",
    "temporary failure resolving",
)
_TAG = re.compile(r"<[^>]+>")
_COMMENT = re.compile(r"<!--.*?-->", re.S)
# "autopkgtest [hh:mm:ss]: test <name>: -----------------------]" ends a test's output.
# Capture the name as [^:]+ -- "autopkgtest" itself contains "test".
_TEST_END = re.compile(r"test\s+([^:]+):\s*-{5,}\]")
# Summary lines: "<elapsed>s <name> <RESULT> [detail]". The elapsed time is
# right-aligned, so short runs have leading spaces (" 91s compile-and-execute FAIL ...").
_SUMMARY_LINE = re.compile(
    r"^\s*\S+\s+(?:\d+/\d+\s+)?(.+?)\s+(FAIL|ERROR|PASS|SKIP|FLAKY)\b\s*(.*)$"
)
# autopkgtest's own errors: the test never produced a result.
_ADT_ERROR = re.compile(r"autopkgtest \[[\d:]+\]: ERROR: (.+)")
_ERRORISH = re.compile(r"(error:|\*\*\*|Error \d|command not found|fatal)")
# A compiler-style diagnostic: "file.ext:line[:col]: [fatal ]error: ..."
COMPILER_ERROR = re.compile(r"(?:^|\s)[\w./+-]+\.\w+:\d+(?::\d+)?: (?:fatal )?error: ")
_BUILD_STOP = re.compile(
    r"(^make(\[\d+\])?: \*\*\*|^dh_\w+: error|^dpkg-buildpackage: error)"
)
_BUILD_DEPS = re.compile(
    r"^E: (Package build dependencies not satisfied|Unable to satisfy dependencies"
    r"|Package installation failed)"
)
_AUTOMAKE_FAILS = re.compile(r"^# (FAIL|ERROR):\s+(\d+)")
_AUTOMAKE_FAIL_NAME = re.compile(r"^(?:FAIL|ERROR): (\S+?)(?:\.sh|\.py|\.test)?$")
_TEST_HINT = re.compile(
    r"(Assertion .* failed|^FAIL\b|\bFAILED\b|Segmentation fault|core dumped)"
)
_BUILT_PACKAGE = re.compile(r"building package '([^']+)'")


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", s))).strip()


def _tidy(line: str, width: int = 160) -> str:
    return re.sub(r"\s+", " ", line.strip())[:width]


# ------------------------------------------------------------------ history page
def parse_adt_history(
    page: str, package: str, series: str, arch: str, trigger: str = ""
) -> AdtHistory:
    """``https://autopkgtest.ubuntu.com/packages/<p>/<pkg>/<series>/<arch>``:
    a table of runs, newest first: version, triggers, env, date, duration,
    requester, result, links.

    ``log_to_fetch`` is the log worth reading for ``trigger`` (an upload,
    "<source>/<version>"): its newest *failing* run, else its newest *error*
    run (to tell why there is no result). Without a trigger, the newest
    failing/error run of any trigger set. Never another upload's log.
    """
    page = _COMMENT.sub(
        "", page
    )  # the page keeps a commented-out copy of the log links
    runs: list[AdtRun] = []
    for row in re.findall(r"<tr[^>]*>(.*?)</tr>", page, re.S):
        cells = re.findall(r"<td[^>]*>(.*?)</td>", row, re.S)
        if len(cells) < 7:
            continue
        result = _clean(cells[6]).lower()
        result = next(
            (
                w
                for w in ("pass", "fail", "tmpfail", "error", "neutral")
                if re.search(rf"\b{w}\b", result)
            ),
            "",
        )
        if not result:
            continue
        m = re.search(r'href="([^"]*log\.gz)"', row)
        runs.append(
            AdtRun(
                version=_clean(cells[0]),
                triggers=_clean(cells[1]),
                date=_clean(cells[3]),
                result=result,
                log_url=m.group(1) if m else "",
                requester=_clean(cells[5]),
            )
        )
        if len(runs) >= MAX_RUNS:
            break
    return AdtHistory(package, series, arch, runs, log_to_read(runs, trigger))


def log_to_read(runs: list[AdtRun], trigger: str = "") -> str:
    mine = [r for r in runs if trigger in r.triggers.split()] if trigger else runs
    pick = next((r for r in mine if r.result == "fail"), None) or next(
        (r for r in mine if r.result == "error"), None
    )
    return pick.log_url if pick else ""


# ----------------------------------------------------------------- autopkgtest log
NO_FAILURE_LINE = "(no obvious failure line)"  # assess asks an agent to look


def parse_adt_log(text: str) -> AdtFailure:
    """Failure reason + a SHORT snippet, read the way a person reads these logs:
    the summary block at the bottom names the failing tests; for each, the
    ``test <name>: ---]`` marker ENDS its output, so the ~10 lines before it are
    the real failure context. At most two tests, then the summary block.

    A log with no failing test in its summary but an ``autopkgtest ... ERROR:``
    line is autopkgtest failing to run the tests at all (testbed setup, apt,
    cleanup): ``infra`` carries that message.
    """
    lines = text.splitlines()
    low_tail = text[-60000:].lower()
    infra = next((k for k in INFRA if k in low_tail), "")
    failing: list[str] = []
    stderr_only: list[str] = []
    snippet: list[str] = []
    reason = ""
    idx = text.rfind(SUMMARY)
    if idx > -1:
        block = text[idx:].splitlines()[1:]
        for line in block:
            m = _SUMMARY_LINE.match(line)
            if m and m.group(2) in ("FAIL", "ERROR") and len(failing) < 6:
                name = m.group(1).strip()
                failing.append(name)
                if m.group(3).startswith("stderr:"):
                    stderr_only.append(name)
        if failing:
            reason = "summary FAIL: " + ", ".join(failing[:3])
            if stderr_only and set(stderr_only) == set(failing):
                reason += " (only because of output on stderr)"
        errors: list[str] = []
        for name in failing[:2]:
            hits = [
                i
                for i, ln in enumerate(lines)
                if (mm := _TEST_END.search(ln)) and mm.group(1).strip() == name
            ]
            if not hits:
                continue
            j = hits[-1]
            ctx = [_tidy(x) for x in lines[max(0, j - 10) : j + 2] if x.strip()]
            errors += [c for c in ctx if _ERRORISH.search(c)]
            snippet += ctx + [""]
        snippet += [_tidy(x) for x in text[idx:].splitlines() if x.strip()][:8]
        if errors:
            reason = f"{reason} — {errors[-1][:110]}"
    if not failing:
        adt_errors = [
            (i, m.group(1))
            for i, ln in enumerate(lines)
            if (m := _ADT_ERROR.search(ln))
        ]
        if adt_errors:
            i, msg = adt_errors[-1]
            infra = infra or msg.strip()[:120]
            reason = f"autopkgtest error: {msg.strip()[:150]}"
            snippet = [_tidy(x) for x in lines[max(0, i - 6) : i + 1] if x.strip()]
    if not reason:
        for i in range(len(lines) - 1, -1, -1):
            if re.search(
                r"(FAIL|ERROR|error:|Error \d|fatal:|not found|No such file)", lines[i]
            ):
                reason = lines[i].strip()[:180]
                snippet = [_tidy(x) for x in lines[max(0, i - 5) : i + 2] if x.strip()]
                break
    if not snippet:
        snippet = [_tidy(x) for x in lines[-6:] if x.strip()]
    if infra and not failing and not reason.startswith("autopkgtest error"):
        reason = f"infra: {infra}" + (f" (also {reason})" if reason else "")
    return AdtFailure(
        reason=reason or NO_FAILURE_LINE,
        failing=failing,
        snippet=snippet,
        infra=infra if not failing else "",
        stderr_only=stderr_only,
    )


# --------------------------------------------------------------------- build log
def parse_build_log(text: str) -> dict:
    """Why a build failed, as a person would say it, and the binary packages a
    successful build produced (``dpkg-deb: building package 'X'``).

    ``reason_kind``, in order of preference:
      compiler    the first ``file:line: error:`` diagnostic
      build-deps  sbuild could not install the build dependencies (not a code failure)
      test-suite  the build stopped in its test suite: the automake summary
                  (``# FAIL: N`` + names), else the assertion/FAIL line just before
                  the first ``make: ***``
      other       the first line that stopped the build
    """
    lines = text.splitlines()
    out: dict = {
        "reason": "",
        "reason_kind": "",
        "reason_line": 0,
        "snippet": [],
        "binaries": [],
    }

    def ctx(i: int, before: int = 6, after: int = 2) -> list[str]:
        return [_tidy(x) for x in lines[max(0, i - before) : i + after] if x.strip()]

    def found(kind: str, i: int, reason: str, snippet: list[str]) -> dict:
        out.update(
            reason=_tidy(reason, 200),
            reason_kind=kind,
            reason_line=i + 1,
            snippet=snippet,
        )
        return out

    def finish() -> dict:
        out["binaries"] = sorted(
            {
                n
                for n in _BUILT_PACKAGE.findall(text)
                if not n.endswith("-dbgsym")
                and not n.startswith("sbuild-build-depends")
            }
        )
        return out

    for i, line in enumerate(lines):
        if COMPILER_ERROR.search(line):
            found("compiler", i, line, ctx(i))
            return finish()
    for i, line in enumerate(lines):
        if _BUILD_DEPS.match(line):
            first = next(
                (
                    j
                    for j, ln in enumerate(lines)
                    if ln.startswith("E: Unable to satisfy")
                ),
                i,
            )
            found(
                "build-deps",
                first,
                "build dependencies cannot be installed",
                [_tidy(x) for x in lines[first : first + 10] if x.strip()],
            )
            return finish()
    stop = next((i for i, ln in enumerate(lines) if _BUILD_STOP.search(ln)), None)
    if stop is None:
        out["snippet"] = [_tidy(x) for x in [y for y in lines if y.strip()][-6:]]
        return finish()
    in_tests = any(
        re.search(r"(dh_auto_test|\btest\b|\bcheck\b)", ln)
        for ln in lines[stop : stop + 12]
    )
    if in_tests:
        summary = next(
            (
                i
                for i in range(stop, -1, -1)
                if _AUTOMAKE_FAILS.match(lines[i])
                and int(_AUTOMAKE_FAILS.match(lines[i]).group(2)) > 0
            ),
            None,
        )
        if summary is not None:
            total = sum(
                int(m.group(2))
                for ln in lines[max(0, summary - 8) : summary + 4]
                if (m := _AUTOMAKE_FAILS.match(ln))
            )
            names = list(
                dict.fromkeys(
                    m.group(1)
                    for ln in lines[:summary]
                    if (m := _AUTOMAKE_FAIL_NAME.match(ln))
                )
            )
            block_start = max(0, summary - 6)
            snippet = [_tidy(x) for x in lines[block_start : summary + 3] if x.strip()]
            snippet += [f"FAIL: {n}" for n in names[:8]]
            return (
                found(
                    "test-suite",
                    summary,
                    f"test suite: {total} failed"
                    + (
                        f" ({', '.join(names[:4])}{', …' if len(names) > 4 else ''})"
                        if names
                        else ""
                    ),
                    snippet,
                )
                and finish()
            )
        hint = next(
            (
                i
                for i in range(stop - 1, max(-1, stop - 30), -1)
                if _TEST_HINT.search(lines[i])
            ),
            None,
        )
        if hint is not None:
            return (
                found(
                    "test-suite",
                    hint,
                    lines[hint],
                    ctx(stop, before=max(6, stop - hint + 2)),
                )
                and finish()
            )
    found("other", stop, lines[stop], ctx(stop))
    return finish()


###############################################################################
# CLASSIFY
#
# Classify an excuse entry into findings, and say what evidence to fetch.
#
# Works only from Britney's structured fields (see references/excuses-data.md);
# the free-text ``issues`` lines are used only for the blockers that have no
# structured form (impossible depends, "no binaries").
###############################################################################

_DEPENDS = re.compile(r"^(impossible depends|unsatisfiable depend)", re.I)
_NO_BINARIES = ("has no binaries", "no binaries on any arch")
_NOT_BUILT = ("not built yet",)


def _base_name(pkg: str) -> str:
    """A renamed source often only differs by a trailing number (libgweather4 -> libgweather)."""
    m = re.match(r"^(.*?[a-z])\d+$", pkg)
    return m.group(1) if m else ""


def classify(
    entry: ExcuseEntry, cfg: Config, scope: Scope | None = None
) -> Classification:
    src, ver = entry.source, entry.new_version
    findings: list[Finding] = []

    if entry.verdict == "PASS":
        return Classification(src, ver, "candidate")

    # --- autopkgtest results, grouped by (tested package, tested version) -------------
    regress: dict[tuple[str, str], list] = {}
    own_running: list[str] = []
    reference_running: list[str] = []
    for r in entry.autopkgtest:
        if r.state == "REGRESSION":
            regress.setdefault((r.package, r.version), []).append(r)
        elif r.state == "RUNNING" and r.package == src:
            own_running.append(r.arch)
        elif r.state == "RUNNING-REFERENCE":
            reference_running.append(f"{r.package}/{r.arch}")

    for (pkg, tver), rs in sorted(regress.items()):
        own = pkg == src
        kind = "own_test" if own else "rdep_test"
        fid = "own_test" if own else f"rdep:{pkg}/{tver or 'unknown'}"
        arches = sorted({r.arch for r in rs})
        findings.append(
            Finding(
                id=fid,
                kind=kind,
                priority=PRIORITY[kind],
                package=pkg,
                version=tver or (ver if own else ""),
                arches=arches,
                lines=[
                    f"autopkgtest for {pkg}/{tver or 'unknown'}: {', '.join(arches)}: Regression"
                ],
                log_urls={r.arch: r.log_url for r in rs if r.log_url},
                retry_urls={r.arch: r.retry_url for r in rs if r.retry_url},
            )
        )

    # --- builds ----------------------------------------------------------------------
    issues_l = [i.lower() for i in entry.issues]
    no_bins = [
        i
        for i, low in zip(entry.issues, issues_l)
        if any(h in low for h in _NO_BINARIES)
    ]
    not_built = [
        i for i, low in zip(entry.issues, issues_l) if any(h in low for h in _NOT_BUILT)
    ]
    if entry.missing_builds or no_bins:
        findings.append(
            Finding(
                id="build",
                kind="build",
                priority=PRIORITY["build"],
                package=src,
                version=ver,
                arches=list(entry.missing_builds),
                lines=[f"missing build on {', '.join(entry.missing_builds)}"]
                * bool(entry.missing_builds)
                + no_bins,
            )
        )

    deps = [i for i in entry.issues if _DEPENDS.match(i)]
    if entry.component_mismatch:
        # A component mismatch also shows up as "Impossible Depends" lines: one cause,
        # one finding, one bug.
        findings.append(
            Finding(
                id="component",
                kind="component",
                priority=PRIORITY["component"],
                package=src,
                version=ver,
                lines=list(entry.component_mismatch) + deps,
            )
        )
    elif deps:
        findings.append(
            Finding(
                id="depends",
                kind="depends",
                priority=PRIORITY["depends"],
                package=src,
                version=ver,
                lines=deps,
            )
        )

    if entry.blocked_by or entry.migrate_after:
        lines = [f"blocked by {', '.join(entry.blocked_by)}"] * bool(entry.blocked_by)
        lines += [f"must migrate after {', '.join(entry.migrate_after)}"] * bool(
            entry.migrate_after
        )
        findings.append(
            Finding(
                id="blocked_by",
                kind="blocked_by",
                priority=PRIORITY["blocked_by"],
                package=src,
                version=ver,
                lines=lines,
            )
        )

    waiting: list[str] = []
    if own_running:
        waiting.append(f"own test still running on {', '.join(sorted(own_running))}")
    if reference_running:
        waiting.append(
            f"reference runs in progress: {', '.join(sorted(reference_running)[:5])}"
        )
    if not_built and "build" not in {f.id for f in findings}:
        waiting += not_built
    others_running = [p for p in entry.adt_running if p != src]
    if others_running and not regress:
        waiting.append(
            f"{len(others_running)} reverse-dependency test(s) still running"
        )
    if not findings and not waiting:
        # Nothing we recognise: say what Britney says rather than inventing a cause,
        # and ask for an investigation (assess).
        findings.append(
            Finding(
                id="unrecognised",
                kind="unrecognised",
                priority=PRIORITY["unrecognised"],
                package=src,
                version=ver,
                lines=[f"verdict: {entry.verdict or '(none)'}"]
                + [f"reason: {r}" for r in entry.reasons[:5]]
                + list(entry.issues[:8]),
            )
        )
    if waiting:
        findings.append(
            Finding(
                id="waiting",
                kind="waiting",
                priority=PRIORITY["waiting"],
                package=src,
                version=ver,
                lines=waiting,
            )
        )

    findings.sort(key=lambda f: (f.priority, f.id))
    if scope is not None and scope.tests_of is not None:
        for f in findings:
            f.out_of_scope = not (
                f.kind in ("own_test", "rdep_test") and f.package in scope.tests_of
            )
    inside = [f for f in findings if not f.out_of_scope]
    return Classification(
        src, ver, _status(inside), findings, _requests(entry, inside, cfg)
    )


def _status(findings: list[Finding]) -> str:
    best = min((f.priority for f in findings), default=3)
    return {1: "needs-action", 2: "blocked-by-others"}.get(best, "waiting")


def _requests(
    entry: ExcuseEntry, findings: list[Finding], cfg: Config
) -> list[EvidenceRequest]:
    reqs: dict[str, EvidenceRequest] = {}
    # Probe the blockers that fail on the most arches first; the rest are reported unprobed.
    rdeps = sorted(
        (f for f in findings if f.kind == "rdep_test"),
        key=lambda f: (-len(f.arches), f.id),
    )
    probed_rdeps = {f.id for f in rdeps[: cfg.max_rdep_probed]}

    def add(rid: str, kind: str, **params) -> None:
        reqs.setdefault(rid, EvidenceRequest(rid, kind, params))

    def debian(pkg: str) -> None:
        names = [pkg] + ([b] if (b := _base_name(pkg)) else [])
        add(f"debian:{pkg}", "debian_bugs", packages=names)

    for f in findings:
        if f.kind == "rdep_test" and f.id not in probed_rdeps:
            continue
        if f.kind in ("own_test", "rdep_test"):
            limit = (
                cfg.max_adt_arches_own
                if f.kind == "own_test"
                else cfg.max_adt_arches_rdep
            )
            for arch in f.arches[:limit]:
                # trigger: the log read is the newest failing run WITH this upload, not any run
                add(
                    f"adt:{f.package}/{arch}",
                    "adt_history",
                    package=f.package,
                    series=cfg.series,
                    arch=arch,
                    trigger=f"{entry.source}/{entry.new_version}",
                )
            debian(f.package)
            add(
                f"lp:{f.package}",
                "lp_bugs",
                target=f.package,
                ids=entry.update_excuse_bugs if f.package == entry.source else [],
            )
            if f.kind == "rdep_test":  # a newer version in -proposed may fix its test
                add(
                    f"proposed:{f.package}",
                    "proposed_versions",
                    source=f.package,
                    series=cfg.series,
                )
        elif f.kind == "build":
            add(
                f"builds:{f.package}/{f.version}",
                "builds",
                source=f.package,
                version=f.version,
                series=cfg.series,
            )
            debian(f.package)
            add(
                f"lp:{f.package}",
                "lp_bugs",
                target=f.package,
                ids=entry.update_excuse_bugs,
            )
        elif f.kind in ("component", "depends"):
            add(
                f"lp:{f.package}",
                "lp_bugs",
                target=f.package,
                ids=entry.update_excuse_bugs,
            )
    return sorted(reqs.values(), key=lambda r: r.id)


###############################################################################
# ASSESS: judge, draft, dedup
#
# Judge each finding from its evidence, draft the update-excuse bug where the
# failure is real, and decide whether that bug already exists.
#
# Output is structured (``Verdict.action`` is an enum-like string). Nothing
# downstream ever parses rendered text to find out what was decided.
#
# Bug-writing rules (see references/bug-style.md): facts only, no remediation,
# no process text, title ``<package>: <version> <brief description>``, the
# failure snippet + ONE log link, never mention migration-reference/0 in a bug.
###############################################################################

ADT_PKG = "https://autopkgtest.ubuntu.com/packages/{p0}/{p}/{s}"
ADT_ARCH = "https://autopkgtest.ubuntu.com/packages/{p0}/{p}/{s}/{a}"
LP_SRC = "https://launchpad.net/ubuntu/+source/{p}"
LP_SRC_VER = "https://launchpad.net/ubuntu/+source/{p}/{v}"
EXCUSES_HTML = (
    "https://ubuntu-archive-team.ubuntu.com/proposed-migration/{s}/update_excuses.html"
)
LP_BUG = "https://bugs.launchpad.net/bugs/{b}"
HELD_UP = (
    "@@HELD_UP@@"  # replaced by finalize() with the packages a blocker bug holds up
)
REFERENCE = "migration-reference/0"
# A bug in one of these states is settled; anything else is open.
SETTLED = {
    "Fix Released",
    "Fix Committed",
    "Invalid",
    "Won't Fix",
    "Expired",
    "Opinion",
}


def _pfx(p: str) -> str:
    return p[:4] if p.startswith("lib") else p[:1]


# =============================================================== autopkgtest facts
@dataclass
class AdtFacts:
    arch: str
    probed: bool = False
    error: str = ""
    latest_result: str = ""
    latest_date: str = ""
    failure_version: str = ""
    failure_date: str = ""
    failure_log: str = ""
    reason: str = ""
    failing_tests: list[str] = field(default_factory=list)
    snippet: list[str] = field(default_factory=list)
    infra: str = ""
    n_fail: int = 0
    n_pass: int = 0
    n_runs: int = 0
    flaky: bool = False
    other_trigger_failures: int = 0
    co_triggers: list[str] = field(default_factory=list)
    reference: str = ""  # result of the newest migration-reference/0 run, "" if none
    stderr_only: bool = False  # the failing tests fail only because of output on stderr
    other_trigger_passes: int = (
        0  # same tested version passing with triggers that do not include the upload
    )
    upload_alone_fail: int = 0  # failing runs triggered by the upload ALONE
    upload_first_date: str = ""  # oldest run of this version with the upload in view
    without_pass: int = (
        0  # same version passing in runs without the upload (incl. reference)
    )
    other_breakers: list[str] = field(
        default_factory=list
    )  # other triggers whose runs of this version failed
    attribution: str = ""  # caused-by-upload | unclear  (see attribute())
    trigger: str = (
        ""  # "<source>/<version>" of the upload in -proposed whose migration this judges
    )
    upload_runs: int = (
        0  # runs in the history window whose triggers include ``trigger``
    )
    latest_any: str = (
        ""  # newest run of any trigger set (context only, never a verdict)
    )
    # for retries (see propose_retries)
    fail_triggers: list[str] = field(default_factory=list)  # of the failure judged
    same_trigger_runs: int = 0  # runs of this version with exactly those triggers
    tried: list[list[str]] = field(
        default_factory=list
    )  # trigger sets of this version run since the failure judged, or that failed
    pass_any: int = 0  # passing runs of this version, any triggers
    pass_cotriggers: list[str] = field(
        default_factory=list
    )  # other "src/ver" in passing runs of this version that include the upload
    ref_after_failure: bool = False  # a reference run of this version is newer
    latest_cotriggers: list[str] = field(
        default_factory=list
    )  # the newest run with the upload: its other triggers


def adt_facts(
    h: AdtHistory | None, arch: str, version: str, trigger: str = ""
) -> AdtFacts:
    """Summarise one arch's history for ONE tested version, as it bears on ONE
    upload (``trigger``, "<source>/<version>").

    Only runs whose trigger set includes the upload say anything about ITS
    migration: Britney keeps the regression until a run *triggered by it*
    passes. Runs with other triggers are context (intermittency, corroboration),
    never a settlement.

    Only ``fail`` is a test failure. ``error`` means autopkgtest itself could not
    produce a result (testbed setup, apt, cleanup): treated as infrastructure.
    The quoted log must be the run being judged: details of the parsed log are
    used only when it is that run's log.
    """
    f = AdtFacts(arch, trigger=trigger)
    if h is None:
        return f
    if h.error:
        f.error = h.error
        return f
    f.probed = True
    mine = (lambda r: trigger in r.triggers.split()) if trigger else (lambda r: True)
    runs = [r for r in h.runs if mine(r)]
    f.upload_runs = len(runs)
    if h.runs:
        f.latest_any = f"{h.runs[0].result} ({h.runs[0].date[:16]}, triggers {h.runs[0].triggers[:60]})"
    if runs:
        f.latest_result, f.latest_date = runs[0].result, runs[0].date
        f.latest_cotriggers = _others(runs[0], h.package, trigger)
    fails = [r for r in runs if r.result == "fail"]
    errors = [r for r in runs if r.result == "error"]
    newest = fails[0] if fails else (errors[0] if errors else None)
    if newest is None:
        return f
    f.failure_version, f.failure_date, f.failure_log = (
        newest.version,
        newest.date,
        newest.log_url,
    )
    if h.failure and h.log_to_fetch and h.log_to_fetch == newest.log_url:
        f.reason, f.failing_tests = h.failure.reason, list(h.failure.failing)
        f.snippet, f.infra = list(h.failure.snippet), h.failure.infra
        f.stderr_only = bool(h.failure.failing) and set(h.failure.stderr_only) == set(
            h.failure.failing
        )
    if not fails:  # only errors: the test never produced a result with this upload
        f.infra = f.infra or "autopkgtest error (no test result)"
    ver = version or ("" if newest.version == "unknown" else newest.version)
    ref = (
        next(
            (
                r
                for r in h.runs
                if REFERENCE in r.triggers.split()
                and r.version == ver
                and r.result in ("pass", "fail")
            ),
            None,
        )
        if ver
        else None
    )
    f.reference = ref.result if ref else ""
    same_all = [r for r in h.runs if r.version == ver] if ver else []
    same = [r for r in runs if r.version == ver] if ver else []
    f.n_runs = len(same)
    f.n_fail = sum(1 for r in same if r.result == "fail")
    f.n_pass = sum(1 for r in same if r.result == "pass")
    by_trig: dict[str, set[str]] = {}
    for r in same:
        by_trig.setdefault(r.triggers, set()).add(r.result)
    f.flaky = any({"pass", "fail"} <= res for res in by_trig.values())
    others = (
        [r for r in same_all if not mine(r) and REFERENCE not in r.triggers.split()]
        if trigger
        else [r for r in same_all if r.triggers != newest.triggers]
    )
    f.other_trigger_failures = sum(1 for r in others if r.result == "fail")
    f.other_trigger_passes = sum(1 for r in others if r.result == "pass")
    f.co_triggers = [
        t
        for t in newest.triggers.split()
        if "/" in t
        and "=" not in t
        and not t.startswith(h.package + "/")
        and t != trigger
    ]
    if trigger and same:
        f.upload_alone_fail = sum(
            1 for r in same if r.result == "fail" and r.triggers.split() == [trigger]
        )
        f.upload_first_date = same[-1].date
        without = [r for r in same_all if not mine(r)]
        f.without_pass = sum(1 for r in without if r.result == "pass")
        breakers: list[str] = []
        for r in without:
            if r.result == "fail":
                t = " ".join(
                    x for x in r.triggers.split() if not x.startswith(h.package + "/")
                )
                if t and t not in breakers:
                    breakers.append(t)
        f.other_breakers = breakers
        f.attribution = attribute(f)
    f.fail_triggers = sorted(newest.triggers.split())
    if ver:
        f.same_trigger_runs = sum(
            1 for r in same_all if sorted(r.triggers.split()) == f.fail_triggers
        )
        passes = [r for r in same_all if r.result == "pass"]
        f.pass_any = len(passes)
        # Only runs WITH the upload: a run without it passing says nothing about
        # what fixes the test, only that the upload may be the cause.
        f.pass_cotriggers = list(
            dict.fromkeys(
                t for r in passes if mine(r) for t in _others(r, h.package, trigger)
            )
        )
        at = next(i for i, r in enumerate(h.runs) if r is newest)
        # ran since the failure judged, or failed with that set at any time
        f.tried = [
            sorted(r.triggers.split())
            for i, r in enumerate(h.runs)
            if r.version == ver and (i < at or r.result == "fail")
        ]
        f.ref_after_failure = any(
            REFERENCE in r.triggers.split() and r.version == ver for r in h.runs[:at]
        )
    return f


def _others(run: AdtRun, tested: str, upload: str) -> list[str]:
    """The "src/ver" triggers of a run other than the upload, the reference
    marker and the tested package at the version it tested (a newer version of
    the tested package is a co-trigger like any other)."""
    return [
        t
        for t in run.triggers.split()
        if "/" in t
        and "=" not in t
        and t not in (upload, REFERENCE, f"{tested}/{run.version}")
    ]


def attribute(f: AdtFacts) -> str:
    """Does the upload in -proposed break this test? Facts only, no blame:

    caused-by-upload  every run of this version with the upload failed (at least
                      twice), at least once with the upload as the ONLY trigger,
                      and the same version passes in runs without it.
    unclear           anything else (failures without the upload are reported
                      as other_breakers: other uploads may break it too).
    """
    if (
        f.n_fail >= 2
        and f.n_pass == 0
        and f.upload_alone_fail >= 1
        and f.without_pass >= 1
    ):
        return "caused-by-upload"
    return "unclear"


def attribution_line(f: AdtFacts, pkg: str, version: str) -> str:
    """The factual sentence a bug carries when the upload in -proposed is the common factor."""
    line = (
        f"It fails in every run triggered by {f.trigger} since {f.upload_first_date[:10]} on {f.arch} "
        f"({f.n_fail} runs, {f.upload_alone_fail} of them with {f.trigger} as the only trigger); "
        f"{pkg} {version} passes in {f.without_pass} run(s) without it"
        + (
            ", including a baseline run with nothing from -proposed"
            if f.reference == "pass"
            else ""
        )
        + "."
    )
    if f.other_breakers:
        more = len(f.other_breakers) - 3
        line += (
            " It has also failed in runs triggered by: "
            + ", ".join(f.other_breakers[:3])
            + (f" and {more} other trigger set(s)" if more > 0 else "")
            + "."
        )
    return line


def error_type(err: str) -> str:
    """'SourceBlocked: long message' -> 'SourceBlocked'."""
    return (err or "").split(":", 1)[0].strip()[:40] or "error"


def adt_fact_line(pkg: str, f: AdtFacts) -> str:
    if f.error:
        return f"- {f.arch}: test history unavailable ({error_type(f.error)})"
    if not f.probed:
        return f"- {f.arch}: not probed (evidence budget); Britney lists it as a regression"
    if f.trigger and not f.upload_runs:
        return (
            f"- {f.arch}: no run with `{f.trigger}` among the newest runs on record "
            f"(newest of any trigger: {f.latest_any or '?'})"
        )
    if not f.failure_version:
        return f"- {f.arch}: no failing run with this upload on record (newest: {f.latest_result or '?'} {f.latest_date})"
    if f.infra and not f.n_fail:
        return (
            f"- {f.arch}: the run with this upload ended in an autopkgtest error at {f.failure_date} "
            f'("{f.infra[:90]}"): no test result'
        )
    bits = [f"`{pkg}` {f.failure_version} failed at {f.failure_date}"]
    if f.reason:
        bits.append(f'log: "{f.reason[:90]}"')
    bits.append(
        f"{f.n_fail} failing run(s) for that version"
        + (f", {f.n_pass} passing" if f.n_pass else "")
        + (", retried at least once" if f.n_runs >= 2 else ", not retried yet")
    )
    if f.co_triggers:
        bits.append(
            "co-triggers: "
            + ", ".join(f"`{c}`" for c in f.co_triggers[:4])
            + (f" (+{len(f.co_triggers) - 4})" if len(f.co_triggers) > 4 else "")
        )
    if f.infra:
        bits.append(f"no test result: {f.infra[:80]}")
    bits.append(
        f"{REFERENCE} of that version: {f.reference or 'none on file'}"
        + (" — its baseline is already red" if f.reference == "fail" else "")
    )
    if f.latest_result == "pass":
        bits.append("the newest run with this upload now PASSES")
    if f.attribution == "caused-by-upload":
        bits.append(
            f"**fails in every run with `{f.trigger}`** ({f.upload_alone_fail} with it alone) and passes "
            f"in {f.without_pass} run(s) without it"
        )
    elif f.other_breakers:
        bits.append(
            "also fails with: " + ", ".join(f"`{t}`" for t in f.other_breakers[:3])
        )
    return f"- {f.arch}: " + "; ".join(bits)


REFERENCE_FAIL = f"**Bug** — the {REFERENCE} run"  # judge_adt's reason; Verdict.basis


def judge_adt(
    finding: Finding, facts: list[AdtFacts], cfg: Config
) -> tuple[str, str, float | None]:
    """Is this failing autopkgtest REAL? -> (action, reason, recheck_hours).

    Real = it cannot be explained away (not settled, not an infra abort, not
    flaky with the same trigger set) AND it is corroborated (reproduced for this
    version, fails on more than one arch, the reference run passes, or it failed
    with several trigger sets). A failing reference run is real too: the test is
    broken on its own. No retry is ever proposed.
    """
    pkg, tested = finding.package, finding.version
    probed = [f for f in facts if f.probed]
    if not probed:
        errs = [f.error for f in facts if f.error]
        why = (
            f"the test history could not be read ({error_type(errs[0])})"
            if errs
            else "the test history was not probed"
        )
        return "wait", f"**Recheck later** — {why}.", 12.0
    if all(f.trigger and not f.upload_runs for f in probed):
        return (
            "wait",
            "**Recheck later** — no run triggered by this upload is in the test history on record, "
            "so its failure cannot be judged yet.",
            cfg.recheck_hours_default,
        )
    seen = {f.failure_version for f in probed} - {"", "unknown"}
    if tested and seen and tested not in seen:
        return (
            "no_action",
            f"**No action** — the newest failing run of `{pkg}` is version "
            f"{', '.join(sorted(seen))}, not the {tested} the excuse names, so this failure could not be verified.",
            None,
        )
    seen_ours = [f for f in probed if f.latest_result]
    if seen_ours and all(f.latest_result == "pass" for f in seen_ours):
        return (
            "no_action",
            "**No action** — the newest run with this upload now passes on every failing arch "
            "checked, so the failure looks settled.",
            None,
        )
    # Judge only the arches that still fail with this upload.
    probed = [f for f in probed if f.latest_result != "pass"]
    real = [f for f in probed if not f.infra]
    if probed and not real:
        why = probed[0].infra
        return (
            "wait",
            f"**Recheck later** — the runs with this upload ended in autopkgtest/testbed errors "
            f'("{why[:80]}"), not test results; it needs a retry before it can be judged.',
            cfg.recheck_hours_default,
        )
    probed = real
    if any(f.flaky for f in probed):
        return (
            "no_action",
            "**No action** — this version both fails and passes its test with the same "
            "trigger set, so it looks flaky.",
            None,
        )
    version = tested or next(iter(sorted(seen)), "")
    if not version:
        return (
            "wait",
            "**Recheck later** — the tested version of the failing run is unknown, so nothing "
            "can be filed against it yet.",
            cfg.recheck_hours_default,
        )
    if any(f.reference == "fail" for f in probed):
        return (
            "file_bug",
            f"{REFERENCE_FAIL} of `{pkg}` {version} fails too, so the test is "
            "broken on its own and the baseline is already red.",
            None,
        )
    n_fail = sum(f.n_fail for f in probed)
    if n_fail == 0:
        return (
            "wait",
            "**Recheck later** — no failing run of this version is on record yet "
            "(only in-progress/tmpfail runs).",
            cfg.recheck_hours_default,
        )
    ref_pass = any(f.reference == "pass" for f in probed)
    multi = any(f.other_trigger_failures for f in probed)
    single = n_fail == 1 and len(finding.arches) == 1
    if single and multi and any(f.other_trigger_passes for f in probed):
        return (
            "wait",
            f"**Recheck later** — `{pkg}` {version} fails intermittently (it both passes and fails "
            "with other triggers) and has failed only once with this upload, so the failure cannot be "
            "attributed yet.",
            cfg.recheck_hours_default,
        )
    if n_fail >= 2 or len(finding.arches) >= 2 or ref_pass or multi:
        why = [f"{n_fail} failing run(s) for this version"]
        if len(finding.arches) >= 2:
            why.append(f"failing on {len(finding.arches)} arches")
        if ref_pass:
            why.append(f"a passing {REFERENCE} run of this version")
        if multi:
            why.append("failures with other trigger sets too")
        return "file_bug", f"**Bug** — the failure looks real ({', '.join(why)}).", None
    return (
        "wait",
        "**Recheck later** — a single failing run with nothing corroborating it is too early "
        "to call a real failure.",
        cfg.recheck_hours_default,
    )


# ==================================================================== build facts
def _states(b: Builds) -> dict[str, str]:
    return {a: (i.state or "").lower() for a, i in b.arches.items()}


def judge_build(
    finding: Finding, b: Builds | None, cfg: Config, waits_on: list[str] | None = None
) -> tuple[str, str, float | None]:
    if b is None or b.error:
        why = f" ({error_type(b.error)})" if b and b.error else ""
        return (
            "wait",
            f"**Recheck later** — the Launchpad build records could not be read{why}.",
            12.0,
        )
    st = _states(b)
    failed = sorted(a for a, s in st.items() if "fail" in s)
    deps_failed = [a for a in failed if b.arches[a].reason_kind == "build-deps"]
    dep_wait = sorted(a for a, s in st.items() if "dependency wait" in s)
    with_reason = [a for a in failed if b.arches[a].reason and a not in deps_failed]
    if (dep_wait or deps_failed) and not with_reason:
        parts = [f"{', '.join(dep_wait)} in \"Dependency wait\""] * bool(dep_wait)
        parts += [
            f"{', '.join(deps_failed)} could not install its build dependencies"
        ] * bool(deps_failed)
        after = (
            f"; this upload must migrate after {', '.join(waits_on)}"
            if waits_on
            else ""
        )
        return (
            "wait",
            f"**Recheck later** — the builds are blocked on dependencies ({'; '.join(parts)}{after}), "
            "not on a code failure.",
            cfg.recheck_hours_default,
        )
    if with_reason:
        r = b.arches[with_reason[0]].reason
        return (
            "file_bug",
            f"**Bug** — the build fails on {', '.join(with_reason)} with a real error "
            f'("{r[:90]}").',
            None,
        )
    if failed:
        return (
            "no_action",
            f"**Rebuild needed** — the {', '.join(failed)} build failed but its log has no error "
            "line the patterns match (often a killed/OOM build); a rebuild is the first step.",
            None,
        )
    if any("dependency wait" in s for s in st.values()):
        return (
            "wait",
            '**Recheck later** — a build is in "Dependency wait": it cannot start until its '
            "build-dependencies are published.",
            cfg.recheck_hours_default,
        )
    if any(
        ("building" in s or "uploading" in s or "needs building" in s)
        for s in st.values()
    ):
        return "wait", "**Recheck later** — builds are still running or queued.", 12.0
    if any("cancel" in s for s in st.values()):
        return (
            "no_action",
            "**Rebuild needed** — a build was cancelled (infrastructure), not a compile "
            "failure.",
            None,
        )
    if st and all("success" in s for s in st.values()):
        return (
            "file_bug",
            "**Bug** — Launchpad records the builds completing successfully, yet no binaries "
            "are published for this version.",
            None,
        )
    if not st and not finding.arches:
        return (
            "file_bug",
            "**Bug** — no binaries are published on any arch and there is no build record.",
            None,
        )
    return (
        "wait",
        "**Recheck later** — there is no build record for this version yet (usually a builder "
        "backlog).",
        cfg.recheck_hours_default,
    )


# ========================================================================= drafts
def _short(text: str, limit: int = 70) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    t = re.sub(r"^\d+s\s+", "", t)
    t = re.sub(r"^autopkgtest \[[\d:]+\]:\s*", "", t)
    if "error:" in t:
        t = t.split("error:", 1)[1].strip()
    t = (
        re.split(r";\s*did you mean", t)[0]
        .strip(" ;:.")
        .replace("\u2018", "'")
        .replace("\u2019", "'")
    )
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "\u2026"


def _title_err(line: str) -> str:
    """Only a compiler diagnostic (``file:line[:col]: error:``) is worth a title;
    make, test-runner and cargo noise ("error: test failed, to rerun ...") is not."""
    t = str(line or "")
    return t if COMPILER_ERROR.search(t) else ""


def _arch_phrase(arches: list[str], attempted: list[str] | None = None) -> str:
    if attempted and len(attempted) > 1 and set(arches) >= set(attempted):
        return "all architectures"
    return ", ".join(arches[:3]) + (f" (+{len(arches) - 3})" if len(arches) > 3 else "")


def bug_title(pkg: str, version: str, desc: str) -> str:
    return f"{pkg}: {version} {desc}".strip()


def _snippet_block(lines: list[str]) -> list[str]:
    return [("  " + ln) if ln.strip() else "" for ln in lines]


def draft_test(
    finding: Finding, facts: list[AdtFacts], own: bool, blocked: dict[str, str]
) -> BugDraft:
    pkg, ver, arches = finding.package, finding.version or "", finding.arches
    first = next((f for f in facts if f.probed and f.failure_version), None)
    ver = ver or (first.failure_version if first else "?")
    tests = first.failing_tests if first else []
    desc = (
        (
            "autopkgtest "
            + ", ".join(tests[:2])
            + (" fails" if len(tests) == 1 else " fail")
        )
        if tests
        else "autopkgtest fails"
    )
    desc += f" on {_arch_phrase(arches)}"
    if first and first.stderr_only:
        desc += " (output on stderr)"
    err = _title_err((first.reason if first else "").partition(" \u2014 ")[2])
    if err and len(desc) < 60:
        desc += f": {_short(err, 90 - len(desc))}"
    body: list[str] = []
    if own:
        body += [
            f"{pkg} {ver} fails its own DEP-8 test on {', '.join(arches)}, which blocks its migration "
            "from -proposed.",
            "",
        ]
    else:
        body += [
            f"The DEP-8 test of {pkg} {ver} fails on {', '.join(arches)}.",
            "",
            HELD_UP,
            "",
        ]
        caused = next((x for x in facts if x.attribution == "caused-by-upload"), None)
        if caused:
            body += [attribution_line(caused, pkg, ver), ""]
    if first:
        body += (
            [f"Failure on {first.arch} ({first.failure_date}):", ""]
            + _snippet_block(first.snippet)
            + [""]
        )
        if first.failure_log:
            body += [f"Log: {first.failure_log}", ""]
    if any(x.reference == "fail" for x in facts if x.probed):
        body += [
            f"A baseline run of {pkg} {ver} with nothing from -proposed fails too.",
            "",
        ]
    if len(arches) > 1:
        body.append("Affected: " + ", ".join(arches))
    if not own and not blocked:
        raise ValueError(
            f"a bug for {pkg}'s test must name the upload it holds up (it needs that task "
            "to appear on the update-excuses page)"
        )
    return BugDraft(
        target=pkg,
        version=ver,
        title=bug_title(pkg, ver, desc),
        description="\n".join(body).rstrip(),
        tags=["update-excuse"],
        blocked=dict(blocked),
        kind="test",
    )


def draft_build(finding: Finding, b: Builds, series: str) -> BugDraft:
    pkg, ver = finding.package, finding.version
    failed = sorted(a for a, s in _states(b).items() if "fail" in s)
    attempted = sorted(b.arches)
    where_list = failed or list(finding.arches)
    where = ", ".join(where_list) if where_list else "all architectures"
    body: list[str] = []
    tags = ["update-excuse"]
    if failed:
        tags.append("ftbfs")
        reason = next((b.arches[a].reason for a in failed if b.arches[a].reason), "")
        kind = next((b.arches[a].reason_kind for a in failed if b.arches[a].reason), "")
        desc = f"FTBFS on {_arch_phrase(failed, attempted)}"
        if _title_err(reason):
            desc += f": {_short(reason, 95 - len(desc))}"
        elif kind == "test-suite":
            desc += ": test suite fails"
        body += [
            f"{pkg} {ver} fails to build ({where}), so it cannot migrate from -proposed.",
            "",
        ]
        # Arches failing with the same error are one failure: quote it once (amd64
        # preferred), naming the arches; distinct errors each get their own block.
        groups: dict[str, list[str]] = {}
        for a in failed:
            groups.setdefault(b.arches[a].reason or f"(no error line: {a})", []).append(
                a
            )
        for arches_ in list(groups.values())[:5]:
            ex = "amd64" if "amd64" in arches_ else arches_[0]
            info = b.arches[ex]
            if not (info.snippet or info.log_url):
                continue
            if set(arches_) == set(attempted) and len(attempted) > 1:
                head = (
                    f"The build fails on every architecture it was tried on ({', '.join(attempted)}); "
                    f"{ex} shown as the example:"
                )
            elif len(arches_) > 1:
                head = f"Failure on {', '.join(arches_)} (the same error; {ex} shown):"
            else:
                head = f"Failure on {ex}:"
            body += [head, ""] + _snippet_block(info.snippet) + [""]
            if info.log_url:
                body += [f"Log ({ex}): {info.log_url}", ""]
        if len(where_list) > 1:
            body.append("Affected: " + where)
    else:
        other = b.superseded_by[0] if b.superseded_by else None
        desc = (
            f"has no published binaries (superseded by {other.source} {other.version})"
            if other
            else "has no published binaries"
            + (f" on {_arch_phrase(finding.arches)}" if finding.arches else "")
        )
        body += [
            f"{pkg} {ver} has no published binaries ({where}), so it cannot migrate from -proposed.",
            "",
        ]
        ok = sorted(a for a, s in _states(b).items() if "success" in s)
        dates = sorted({i.date for i in b.arches.values() if i.date})
        if ok:
            body += [
                "Launchpad records the builds for this version completing successfully "
                f"({', '.join(ok)})"
                + (f" on {dates[0][:10]}" if dates else "")
                + "; there is no failing build log to quote.",
                "",
            ]
        if other:
            bins = ", ".join(b.binaries) or "its binary packages"
            body += [
                f"The binaries for this source are superseded by source {other.source} {other.version}, "
                f"which publishes them ({bins}) in {series}-{other.pocket.lower()}.",
                "",
            ]
    return BugDraft(
        target=pkg,
        version=ver,
        title=bug_title(pkg, ver, desc),
        description="\n".join(body).rstrip(),
        tags=tags,
        kind="build",
    )


def draft_rule(finding: Finding) -> BugDraft:
    pkg, ver = finding.package, finding.version
    detail = finding.lines[0] if finding.lines else "dependency problem"
    detail = re.sub(rf"^{re.escape(pkg)}/", "", detail)
    cm = re.search(r"(\S+?)(?:/\S+)? in (\w+) cannot depend on (\S+) in (\w+)", detail)
    if cm:
        desc = f"component mismatch: {cm.group(1)} in {cm.group(2)} depends on {cm.group(3)} in {cm.group(4)}"
    elif finding.kind == "depends":
        desc = f"dependency problem: {_short(detail, 70)}"
    else:
        desc = "component mismatch"
    lines = list(dict.fromkeys(finding.lines))
    body = [f"{pkg} {ver} cannot migrate from -proposed:", ""] + [
        f"  {ln}" for ln in lines[:12]
    ]
    if len(lines) > 12:
        body.append(f"  (+{len(lines) - 12} more)")
    return BugDraft(
        target=pkg,
        version=ver,
        title=bug_title(pkg, ver, desc),
        description="\n".join(body),
        tags=["update-excuse"],
        kind=finding.kind,
    )


# ========================================================================== debian
def debian_matches(d: DebianBugs | None, version: str) -> list:
    """Open Debian bugs found in (or naming) the same version: usually the same problem."""
    if not d or d.error or not version:
        return []
    out = []
    for b in d.bugs:
        text = f"{b.subject} {' '.join(b.tags)} {' '.join(b.found)}"
        if re.search(rf"(?<![0-9A-Za-z.~+:]){re.escape(version)}(?![0-9A-Za-z])", text):
            out.append(b)
    return out


def debian_line(pkg: str, d: DebianBugs | None, version: str) -> str:
    if d is None:
        return ""
    if d.error:
        return f"Debian BTS: query failed ({d.error[:60]})"
    if not d.bugs:
        return f"Debian BTS (`{', '.join(d.packages) or pkg}`): no open bugs"
    m = debian_matches(d, version)
    if m:
        b = m[0]
        line = (
            f'Debian BTS: likely the same problem — [#{b.id}]({b.url}) "{b.subject[:90]}"'
            + (" _(fix pending there)_" if b.pending else "")
        )
        return line + (f" · forwarded: {b.forwarded}" if b.forwarded else "")
    pend = [b for b in d.bugs if b.pending]
    return (
        f"Debian BTS (`{', '.join(d.packages) or pkg}`): {len(d.bugs)} open bug(s), none matching {version}"
        + (f"; {len(pend)} with a pending fix" if pend else "")
    )


def add_debian(draft: BugDraft, d: DebianBugs | None) -> None:
    m = debian_matches(d, draft.version)
    if not m:
        return
    b = m[0]
    draft.description += (
        f"\n\nDebian bug #{b.id} reports the same failure for "
        f"{', '.join(b.found[:2]) or draft.version}"
        + (" — a fix for it is pending in Debian." if b.pending else ".")
    )
    if b.forwarded:
        draft.description += f"\nForwarded upstream: {b.forwarded}"
    draft.debian_source = b.package or (d.packages[0] if d and d.packages else "")
    draft.debian_bug = str(b.id).lstrip("#")


# ========================================================================== dedup
def version_in_text(text: str, version: str) -> bool:
    if not version:
        return False
    return (
        re.search(
            rf"(?<![0-9A-Za-z.~+:]){re.escape(version)}(?![0-9A-Za-z])", text or ""
        )
        is not None
    )


def dedup(draft: BugDraft, lp: LpBugs | None, bot: str) -> Dedup:
    """Does an update-excuse bug for this target+version already exist?

    * a bug filed by the bot that names this version -> skip-own
    * an open bug that names this version          -> skip-existing
    * existing bugs could not be read               -> defer (never file blind)
    * otherwise                                     -> create
    Scoped to the VERSION: a newer upload of the same package is triaged afresh.
    """
    if lp is None or lp.error:
        return Dedup(
            "defer",
            "existing update-excuse bugs could not be read"
            + (f" ({lp.error[:80]})" if lp and lp.error else ""),
        )
    ids = [b.id for b in lp.bugs]
    unreadable = [b.id for b in lp.bugs if b.error]
    for b in lp.bugs:
        if b.error:
            continue
        text = f"{b.title}\n{b.description}"
        names_version = version_in_text(text, draft.version)
        if bot and b.owner == bot and names_version:
            return Dedup(
                "skip-own", f"#{b.id} was filed by the bot for {draft.version}", ids
            )
        is_open = (not b.statuses) or any(s not in SETTLED for s in b.statuses)
        if is_open and names_version:
            return Dedup(
                "skip-existing",
                f"open bug #{b.id} already covers {draft.version} ({b.title[:70]})",
                ids,
            )
    if unreadable:
        return Dedup(
            "defer", "could not read " + ", ".join(f"#{u}" for u in unreadable), ids
        )
    if ids:
        return Dedup(
            "create",
            f"{len(ids)} existing bug(s) are settled or do not name {draft.version}",
            ids,
        )
    return Dedup(
        "create", f"no update-excuse bug exists for {draft.target} {draft.version}", ids
    )


def finalize(draft: BugDraft) -> BugDraft:
    """Final text for filing: fill in the packages a blocker bug holds up."""
    held = ", ".join(f"{p} {v}" for p, v in sorted(draft.blocked.items()))
    line = f"Held up in -proposed by this failure: {held}." if held else ""
    desc = draft.description.replace(HELD_UP, line)
    desc = re.sub(r"\n{3,}", "\n\n", desc).strip()
    return BugDraft(**{**draft.__dict__, "description": desc})


# ========================================================================= assess
def _links(entry: ExcuseEntry, cfg: Config) -> dict[str, str]:
    p = entry.source
    out = {
        "Launchpad": LP_SRC.format(p=p),
        "test results": ADT_PKG.format(p0=_pfx(p), p=p, s=cfg.series),
        "migration status": EXCUSES_HTML.format(s=cfg.series),
    }
    for b in entry.update_excuse_bugs[:3]:
        out[f"bug {b}"] = LP_BUG.format(b=b)
    return out


# =================================================================== retries
def retry_request(
    kind: str,
    f: Finding,
    x: AdtFacts,
    cfg: Config,
    triggers: list[str],
    why: str,
    all_proposed: bool = False,
    failure: str = "",
) -> RetryRequest:
    """``failure`` (the failing run's log) is part of the id for retries with
    the same triggers: retrying a newer failure is a new request, the same
    failure again is not."""
    q = [("release", cfg.series), ("arch", x.arch), ("package", f.package)]
    q += [("trigger", t) for t in triggers] + [("all-proposed", "1")] * all_proposed
    return RetryRequest(
        id="retry:"
        + _digest(
            cfg.series,
            f.package,
            f.version,
            x.arch,
            *triggers,
            str(all_proposed),
            failure,
        ),
        kind=kind,
        package=f.package,
        version=f.version,
        arch=x.arch,
        series=cfg.series,
        triggers=list(triggers),
        all_proposed=all_proposed,
        why=why,
        url=f"{REQUEST_CGI}?{urllib.parse.urlencode(q)}",
        finding_id=f.id,
    )


def britney_triggers(url: str) -> list[str]:
    """The triggers of Britney's retry link (request.cgi?...&trigger=...)."""
    q = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)
    return list(q.get("trigger", []))


def retry_candidates(
    f: Finding, x: AdtFacts, evidence: dict, upload: str
) -> tuple[list[str], list[str]]:
    """Packages in -proposed that may fix this test -> (["src/ver", ...], source
    names whose -proposed versions are still to be looked up).

    A candidate is a newer version of the tested package in -proposed (Britney
    tests the release version), or another trigger of a passing run of the
    tested version together with the upload, still in -proposed."""
    cands: list[str] = []
    lookup: list[str] = []

    def versions(pkg: str) -> list[str] | None:
        pv = evidence.get(f"proposed:{pkg}")
        if pv is None:
            lookup.append(pkg)
            return None
        return None if pv.error else pv.versions

    if f.package != upload.split("/", 1)[0]:
        cands += [
            f"{f.package}/{v}" for v in versions(f.package) or [] if v != f.version
        ]
    for t in x.pass_cotriggers[:10]:
        pkg, _, ver = t.partition("/")
        if ver in (versions(pkg) or []):
            cands.append(t)
    return list(dict.fromkeys(cands)), lookup


def propose_retries(
    f: Finding,
    facts: list[AdtFacts],
    action: str,
    evidence: dict,
    upload: str,
    cfg: Config,
) -> tuple[list[RetryRequest], list[str]]:
    """Which test runs to request instead of (or before) a verdict ->
    (retries, source names to look up in -proposed first).

    Per failing arch, in order of preference:
      with-trigger  packages in -proposed may fix the test: retry together with
                    them (all-proposed=1 when there are many). A pass means the
                    upload must migrate with them.
      reference     the failure looks like the test's own: the version fails with
                    several unrelated trigger sets, never passed, and the upload
                    is not the common factor. migration-reference/0 shows whether
                    it fails without anything from -proposed; if it does, the
                    baseline turns red and the test needs a bug (judge_adt files
                    it). Never proposed while a lookup is pending.
      same          flaky, intermittent or a testbed error: retry with the same
                    triggers, at most cfg.max_same_retries times.
    Never a run whose trigger set already ran after the failure judged."""
    out: list[RetryRequest] = []
    lookup: list[str] = []
    if action not in ("file_bug", "wait", "no_action"):
        return out, lookup
    for x in facts:
        if not (x.probed and x.failure_version and x.upload_runs):
            continue
        if x.latest_result not in ("fail", "error"):  # settled, or still running
            continue
        if f.version and x.failure_version not in (f.version, "unknown"):
            continue  # judged as "could not be verified"
        infra = bool(x.infra) and not x.n_fail
        cands, more = retry_candidates(f, x, evidence, upload)
        lookup += more
        if cands and not infra and action in ("file_bug", "wait"):
            many = len(cands) > cfg.max_retry_candidates
            trig = [upload] if many else [upload, *cands]
            if many or not any(set(trig) <= set(t) for t in x.tried):
                out.append(
                    retry_request(
                        "with-trigger",
                        f,
                        x,
                        cfg,
                        trig,
                        (
                            f"{len(cands)} packages in -proposed may fix it; test with "
                            "all of -proposed"
                            if many
                            else f"may pass together with {', '.join(cands)} from -proposed"
                        ),
                        all_proposed=many,
                    )
                )
                continue
        if (
            action == "file_bug"
            and not more
            and x.attribution != "caused-by-upload"
            and len(x.other_breakers) >= 2
            and x.pass_any == 0
            and x.reference != "fail"
            and not x.ref_after_failure
        ):
            out.append(
                retry_request(
                    "reference",
                    f,
                    x,
                    cfg,
                    [REFERENCE],
                    f"fails with {len(x.other_breakers)} unrelated trigger sets and has "
                    "not passed: check whether it fails without anything from -proposed",
                )
            )
            continue
        unsure = (action == "wait" and (x.n_fail >= 1 or infra)) or (
            action == "no_action" and x.flaky
        )
        if unsure and x.same_trigger_runs < 1 + cfg.max_same_retries:
            trig = britney_triggers(f.retry_urls.get(x.arch, "")) or x.fail_triggers
            why = (
                "the run ended in a testbed error"
                if infra
                else (
                    "it both passes and fails with the same triggers"
                    if x.flaky
                    else "a single failure, not corroborated yet"
                )
            )
            out.append(
                retry_request(
                    "same",
                    f,
                    x,
                    cfg,
                    trig,
                    f"{why} (retry {x.same_trigger_runs} of {cfg.max_same_retries})",
                    failure=x.failure_log,
                )
            )
    return out, list(dict.fromkeys(lookup))


def bulk_retries(
    tests: list[tuple[Finding, list[AdtFacts], Verdict]], cfg: Config
) -> list[RetryRequest]:
    """With many failing tests, retry them all: the infrastructure and many
    tests are unreliable, and what is left after a round is what to look at.

    Counts each failing (test, tested version, arch) Britney lists, history
    read or not; at or above cfg.bulk_retry_threshold, proposes a retry with
    Britney's triggers for each, except where a read history already decided:
    a bug is drafted, the upload breaks the test, another retry kind is
    proposed for that arch, the newest run with the upload passes, or the
    same-trigger retries are used up. Same-trigger retries already proposed
    for a test join the round. Never a reference run."""
    if sum(len(f.arches) for f, _, _ in tests) < cfg.bulk_retry_threshold:
        return []
    out: list[RetryRequest] = []
    for f, facts, v in tests:
        if v.action == "file_bug" or v.attribution == "caused-by-upload":
            continue
        by_arch = {x.arch: x for x in facts}
        for arch in f.arches:
            mine = [r for r in v.retries if r.arch == arch]
            if any(r.kind != "same" for r in mine):
                continue
            if mine:
                for r in mine:
                    r.bulk = True
                out += mine
                continue
            x = by_arch.get(arch) or AdtFacts(arch)
            if x.probed and (
                x.latest_result == "pass"
                or x.same_trigger_runs >= 1 + cfg.max_same_retries
            ):
                continue
            trig = britney_triggers(f.retry_urls.get(arch, "")) or x.fail_triggers
            if not trig:
                continue
            r = retry_request(
                "same",
                f,
                x,
                cfg,
                trig,
                "one of many failing tests: retried in a bulk round",
                failure=x.failure_log or f.log_urls.get(arch, ""),
            )
            r.bulk = True
            out.append(r)
    return out


RETRY_REASON = {
    "same": "**Retry** — the failure is not settled; retry it with the same triggers.",
    "with-trigger": "**Retry** — packages in -proposed may fix this test; retry it together "
    "with them. If it passes, the upload must migrate with them.",
    "reference": "**Retry against the release pocket** — the failure looks like the test's "
    "own; a run without anything from -proposed shows it. Needs a person's approval: if "
    "it fails, the baseline turns red and the test needs a bug.",
}


# ============================================================ investigations
def _digest(*parts: str) -> str:
    return hashlib.sha256("\n".join(parts).encode()).hexdigest()[:16]


def _clip(text: str, limit: int) -> str:
    t = re.sub(r"\s+", " ", str(text or "")).strip()
    return t if len(t) <= limit else t[: limit - 1].rstrip() + "\u2026"


def failure_line_request(
    f: Finding, x: AdtFacts, entry: ExcuseEntry, cfg: Config
) -> InvestigationRequest:
    return InvestigationRequest(
        id=f"inv:failure-line:{_digest(x.failure_log)}",
        kind="failure-line",
        finding_id=f.id,
        source=entry.source,
        version=entry.new_version,
        series=cfg.series,
        package=f.package,
        arch=x.arch,
        log_url=x.failure_log,
    )


def blocker_request(
    f: Finding, entry: ExcuseEntry, cfg: Config
) -> InvestigationRequest:
    return InvestigationRequest(
        id=f"inv:blocker:{_digest(entry.source, entry.new_version, *f.lines)}",
        kind="blocker",
        finding_id=f.id,
        source=entry.source,
        version=entry.new_version,
        series=cfg.series,
        package=entry.source,
        lines=list(f.lines),
    )


def _by(inv: Investigation) -> str:
    return f" (agent run {inv.run})" if inv.run else ""


def use_failure_investigation(x: AdtFacts, inv: Investigation) -> tuple[str, bool]:
    """Apply an answer about a log with no recognisable failure line to the
    facts the draft quotes. -> (report line, is a testbed problem).

    Only a verified answer changes anything: its excerpt and failing test
    names replace the parser's, and a testbed problem stops the draft. The
    agent's summary goes in the report, never in the bug."""
    if inv.error:
        return (
            f"- the investigation of the log failed: {_clip(inv.error, 150)}{_by(inv)}",
            False,
        )
    if not inv.found:
        return (
            f"- an investigation found no failure line in the log either{_by(inv)}",
            False,
        )
    if not inv.verified:
        return (
            f"- an investigation's excerpt is not verbatim in the log, so it is not used{_by(inv)}",
            False,
        )
    if inv.infra:
        return (
            f"- an investigation found a testbed problem, not a test failure: "
            f"{_clip(inv.summary, 200)}{_by(inv)}",
            True,
        )
    x.snippet = [_tidy(ln) for ln in inv.excerpt[:15]]
    x.failing_tests = list(inv.failing[:6]) or x.failing_tests
    x.reason = "failure lines picked out by an investigation"
    return (
        f"- the quoted failure lines were picked out of the log by an investigation: "
        f"{_clip(inv.summary, 200)}{_by(inv)}",
        False,
    )


def assess(
    entry: ExcuseEntry, cls: Classification, evidence: dict, cfg: Config
) -> Assessment:
    """``evidence`` maps request id -> parsed evidence dataclass (or None)."""
    verdicts: list[Verdict] = []
    tests: list[tuple[Finding, list[AdtFacts], Verdict]] = []
    lookups: list[str] = []
    requests: list[InvestigationRequest] = []
    pending: set[str] = set()  # findings whose draft waits for an investigation
    src = entry.source
    for f in cls.findings:
        if f.out_of_scope:
            v = Verdict(
                f.id,
                "no_action",
                "**Not followed** — not in the way of the team's uploads.",
                "Not followed:",
                list(f.arches),
                {},
                [f"- {ln}" for ln in f.lines[:3]],
            )
            v.evidence = "out-of-scope"
            verdicts.append(v)
            continue
        if f.kind in ("own_test", "rdep_test"):
            trigger = f"{src}/{entry.new_version}"
            facts = [
                adt_facts(evidence.get(f"adt:{f.package}/{a}"), a, f.version, trigger)
                for a in f.arches
            ]
            action, reason, recheck = judge_adt(f, facts, cfg)
            # The draft quotes the first probed failing run; if its log has no
            # recognisable failure line, an agent reads it before anything is filed.
            inv_line = ""
            first = next((x for x in facts if x.probed and x.failure_version), None)
            if (
                action == "file_bug"
                and first
                and first.reason == NO_FAILURE_LINE
                and first.failure_log
            ):
                req = failure_line_request(f, first, entry, cfg)
                inv = evidence.get(req.id)
                if inv is None:
                    requests.append(req)
                    pending.add(f.id)
                else:
                    inv_line, infra = use_failure_investigation(first, inv)
                    if infra:
                        action, reason, recheck = (
                            "wait",
                            "**Recheck later** — an investigation of the log found a testbed "
                            "problem, not a test failure; it needs a retry before it can be judged.",
                            cfg.recheck_hours_default,
                        )
            own = f.kind == "own_test"
            caused = [x.arch for x in facts if x.attribution == "caused-by-upload"]
            if own:
                heading = f"Own dep8 test failing on {', '.join(f.arches)}:"
            elif caused and action == "file_bug":
                heading = (
                    f"The upload in -proposed breaks `{f.package}` {f.version}'s test on {', '.join(caused)}"
                    + (
                        f" (also listed: {', '.join(a for a in f.arches if a not in caused)})"
                        if set(f.arches) - set(caused)
                        else ""
                    )
                    + ":"
                )
            else:
                heading = f"Blocked by `{f.package}` {f.version or '(unknown version)'} on {', '.join(f.arches)}:"
            logs = {}
            for x in facts:
                url = x.failure_log or f.log_urls.get(x.arch, "")
                logs[f"{x.arch} log" if url else f"{x.arch} results"] = (
                    url
                    or ADT_ARCH.format(
                        p0=_pfx(f.package), p=f.package, s=cfg.series, a=x.arch
                    )
                )
            lines = [adt_fact_line(f.package, x) for x in facts[:2]]
            if len(facts) > 2:
                lines.append(f"- (+{len(facts) - 2} more arches)")
            if inv_line:
                lines.append(inv_line)
            for x in facts:
                if x.latest_result == "pass" and x.latest_cotriggers:
                    lines.append(
                        f"- {x.arch}: the newest run with this upload passes together with "
                        + ", ".join(f"`{t}`" for t in x.latest_cotriggers[:4])
                        + ": the upload needs to migrate with them"
                    )
            retries, more = propose_retries(f, facts, action, evidence, trigger, cfg)
            lookups += more
            if retries:
                action, recheck = "retry", 12.0
                kinds = list(dict.fromkeys(r.kind for r in retries))
                reason = RETRY_REASON[kinds[0]]
            v = Verdict(
                f.id, action, reason, heading, list(f.arches), logs, lines, recheck
            )
            if caused and action == "file_bug" and not own:
                v.attribution = "caused-by-upload"
            v.retries = retries
            if action == "file_bug" and reason.startswith(REFERENCE_FAIL):
                v.basis = "reference-fail"
            tests.append((f, facts, v))
            if not any(x.probed for x in facts):
                errs = [x.error for x in facts if x.error]
                v.evidence, v.evidence_error = (
                    ("unavailable", error_type(errs[0])) if errs else ("unprobed", "")
                )
            elif all(x.trigger and not x.upload_runs for x in facts if x.probed):
                v.evidence = "no-run"
            if action == "file_bug":
                v.draft = draft_test(
                    f, facts, own, {} if own else {src: entry.new_version}
                )
        elif f.kind == "build":
            b = evidence.get(f"builds:{f.package}/{f.version}")
            action, reason, recheck = judge_build(
                f, b, cfg, entry.migrate_after + entry.blocked_by
            )
            failed = (
                sorted(a for a, s in _states(b).items() if "fail" in s)
                if b and not b.error
                else []
            )
            heading = (
                f"Build failure on {', '.join(failed)}:"
                if failed
                else f"No published build on {', '.join(f.arches) or 'any arch'}:"
            )
            logs = {}
            if b and not b.error:
                for a in (failed or sorted(b.arches))[:4]:
                    i = b.arches[a]
                    if i.log_url or i.web_link:
                        logs[f"{a} build"] = i.log_url or i.web_link
            facts_l = []
            if b and not b.error:
                for a, i in sorted(b.arches.items()):
                    facts_l.append(
                        f"- {a}: {i.state}"
                        + (f" ({i.date[:10]})" if i.date else "")
                        + (f' — "{i.reason[:120]}"' if i.reason else "")
                    )
                for o in b.superseded_by[:2]:
                    facts_l.append(
                        f"- binaries now published by source `{o.source}` {o.version} "
                        f"({cfg.series}-{o.pocket.lower()}): a rename/transition"
                    )
            v = Verdict(
                f.id,
                action,
                reason,
                heading,
                failed or list(f.arches),
                logs,
                facts_l[:8],
                recheck,
            )
            if b is None or b.error:
                v.evidence, v.evidence_error = "unavailable", error_type(
                    b.error if b else ""
                )
            if action == "file_bug" and b and not b.error:
                v.draft = draft_build(f, b, cfg.series)
            elif action == "no_action" and b and not b.error:
                v.logs.update(
                    {
                        f"{a} build page": b.arches[a].web_link
                        for a in failed[:3]
                        if b.arches[a].web_link
                    }
                )
        elif f.kind in ("component", "depends"):
            heading = (
                "Blocked by a "
                + ("component" if f.kind == "component" else "dependency")
                + " rule:"
            )
            v = Verdict(
                f.id,
                "file_bug",
                "**Bug** — a component/dependency rule cannot be cleared by "
                "re-running anything; the facts belong in a bug.",
                heading,
                [],
                {},
                [f"- {ln}" for ln in list(dict.fromkeys(f.lines))[:8]],
            )
            v.draft = draft_rule(f)
        elif f.kind == "blocked_by":
            v = Verdict(
                f.id,
                "no_action",
                "**No action on this package** — it waits for another upload; what "
                "holds that one up is triaged with it.",
                "Waiting on another item:",
                [],
                {},
                [f"- {ln}" for ln in f.lines],
            )
        elif f.kind == "unrecognised":
            req = blocker_request(f, entry, cfg)
            inv = evidence.get(req.id)
            facts_l = [f"- {ln}" for ln in f.lines]
            if inv is None:
                requests.append(req)
                why = "an investigation is pending"
            elif inv.error:
                why = f"the investigation failed ({error_type(inv.error)})"
            elif not inv.found:
                why = "an investigation did not find the cause either"
            else:
                why = "below is an agent's reading of it, unverified: check it"
                facts_l.append(f"- investigation: {_clip(inv.summary, 400)}")
                facts_l += [f"- read: {u}" for u in inv.sources[:3]]
            if inv is not None and inv.run:
                facts_l.append(f"- agent run: {inv.run}")
            v = Verdict(
                f.id,
                "wait",
                f"**Not recognised** — the scripts do not recognise what blocks this "
                f"upload; {why}.",
                "Not recognised:",
                [],
                {},
                facts_l,
                cfg.recheck_hours_default,
            )
        else:  # waiting
            v = Verdict(
                f.id,
                "wait",
                "**Recheck later** — Britney is still working on it.",
                "Waiting:",
                [],
                {},
                [f"- {ln}" for ln in f.lines],
                cfg.recheck_hours_default,
            )

        if v.draft is not None:
            add_debian(v.draft, evidence.get(f"debian:{f.package}"))
            v.dedup = dedup(v.draft, evidence.get(f"lp:{f.package}"), cfg.bot)
            if f.id in pending and v.dedup.action == "create":
                v.dedup = Dedup(
                    "defer",
                    "the log has no recognisable failure line; an investigation of it is pending",
                )
            if v.dedup.action == "defer":
                v.recheck_hours = 12.0
        verdicts.append(v)

    bulk = bulk_retries(tests, cfg)
    rechecks = [v.recheck_hours for v in verdicts if v.recheck_hours]
    if bulk:
        rechecks.append(12.0)
    own_deb = evidence.get(f"debian:{src}")
    return Assessment(
        source=src,
        version=entry.new_version,
        # The upload breaking another package's test is what needs acting on.
        status=(
            "needs-action"
            if any(v.attribution == "caused-by-upload" for v in verdicts)
            else cls.status
        ),
        verdicts=verdicts,
        recheck_hours=min(rechecks) if rechecks else None,
        debian_line=(
            debian_line(src, own_deb, entry.new_version) if own_deb is not None else ""
        ),
        links=_links(entry, cfg),
        investigations=requests,
        retries=[r for v in verdicts for r in v.retries if not r.bulk] + bulk,
        requests=[
            EvidenceRequest(
                f"proposed:{n}",
                "proposed_versions",
                {"source": n, "series": cfg.series},
            )
            for n in dict.fromkeys(lookups)
        ],
    )


###############################################################################
# RENDER the report
#
# Render the triage report: a co-worker briefing, not a data dump.
#
# Shape:
# * header states scope, data freshness, filing mode and report-wide rules ONCE;
# * one ``## <package>`` per BLOCKED package (never per blocker), all of its
#   blockers as ``### ...:`` subsections: log links, facts, then the verdict;
# * group labels are bold lines, so every ``##`` is a package (except the
#   trailing list sections);
# * shared causes become a one-line note inside each affected section;
# * the team's packages blocking another upload (``regressing-other``) is one aside.
###############################################################################

BUG_STATE_TEXT = {
    "would-create": "would be filed (dry run)",
    "awaiting-approval": "waiting for approval",
    "created": "filed",
    "skipped": "not filed",
    "pending": "pending",
    "failed": "filing FAILED",
    "off": "filing disabled",
}


def _md_links(d: dict[str, str]) -> str:
    return " · ".join(f"[{k}]({v})" for k, v in d.items() if v)


def _bug_line(v: Verdict, outcomes: dict[str, BugOutcome]) -> str:
    if v.draft is None:
        return ""
    d, dd = v.draft, v.dedup
    o = outcomes.get(d.title)
    if dd and dd.action in ("skip-own", "skip-existing"):
        return f"Bug: `{d.title}` — already covered: {dd.why}."
    if dd and dd.action == "defer":
        return f"Bug: `{d.title}` — deferred: {dd.why}."
    if o:
        state = BUG_STATE_TEXT.get(o.state, o.state)
        ref = f" [#{o.bug_id}]({o.url})" if o.bug_id else ""
        return (
            f"Bug: `{d.title}` — {state}{ref}"
            + (f" ({o.detail})" if o.detail else "")
            + "."
        )
    return f"Bug: `{d.title}` — drafted below."


def _cluster_notes(items: list[ItemReport]) -> dict[str, list[str]]:
    notes: dict[str, list[str]] = defaultdict(list)
    one_arch: dict[str, list[str]] = defaultdict(list)
    one_build: dict[str, list[str]] = defaultdict(list)
    blockers: dict[str, list[str]] = defaultdict(list)
    for it in items:
        a = it.assessment
        if not a:
            continue
        for v in a.verdicts:
            if v.evidence == "out-of-scope":
                continue
            fid = v.finding_id
            if fid == "own_test" and len(v.arches) == 1:
                one_arch[v.arches[0]].append(it.source)
            if fid == "build" and len(v.arches) == 1:
                one_build[v.arches[0]].append(it.source)
            if fid.startswith("rdep:"):
                blockers[fid[5:]].append(it.source)
    for arch, pkgs in one_arch.items():
        if len(pkgs) >= 3:
            for p in pkgs:
                others = ", ".join(f"`{o}`" for o in pkgs if o != p)
                notes[p].append(
                    f"Same shape as {others}: all fail their own test only on {arch}, which usually "
                    f"means one shared cause (the {arch} runner or a common dependency)."
                )
    for arch, pkgs in one_build.items():
        if len(pkgs) >= 2:
            for p in pkgs:
                others = ", ".join(f"`{o}`" for o in pkgs if o != p)
                notes[p].append(
                    f"Also missing only the {arch} build: {others} — one {arch} builder problem "
                    "would explain all of them."
                )
    for blk, pkgs in blockers.items():
        if len(pkgs) >= 2:
            for p in pkgs:
                others = ", ".join(f"`{o}`" for o in sorted(set(pkgs)) if o != p)
                notes[p].append(f"`{blk}` also holds up {others}.")
    return notes


def _bulk_lines(
    bulk: list[RetryRequest], level: str = "###", states: dict[str, str] | None = None
) -> list[str]:
    """One upload's bulk round: tests grouped by package, a link per arch."""
    states = states or {}
    out = [
        f"{level} Bulk retry: {len(bulk)} failing test run(s), retried with Britney's "
        "triggers (approved as one round):",
        "",
    ]
    by_pkg: dict[tuple[str, str], list[RetryRequest]] = defaultdict(list)
    for rr in bulk:
        by_pkg[(rr.package, rr.version)].append(rr)
    for (pkg, ver), rs in sorted(by_pkg.items()):
        links = ", ".join(
            f"[{rr.arch}]({rr.url})"
            + (f" ({states[rr.id]})" if rr.id in states else "")
            for rr in sorted(rs, key=lambda x: x.arch)
        )
        out.append(f"- `{pkg}` {ver or '(unknown version)'}: {links}")
    return out + [""]


def render(r: ReportInput) -> tuple[str, str, str]:
    """-> (report markdown, one-paragraph summary for chat, bug drafts markdown)."""
    # The team's own uploads; the others are followed because they are in the
    # way of one (r.items carries both; see Follow).
    team = [i for i in r.items if i.follow is None or i.follow.team]
    followed = [i for i in r.items if i.follow is not None and not i.follow.team]
    too_new = [i for i in team if i.state == "too-new"]
    errored = [i for i in team if i.state == "error"]
    assessed = [i for i in team if i.assessment is not None and i.state != "too-new"]
    assessed_all = assessed + [i for i in followed if i.assessment is not None]
    groups: dict[str, list[ItemReport]] = defaultdict(list)
    for it in assessed:
        groups[it.assessment.status].append(it)
    for g in groups.values():
        g.sort(key=lambda i: i.source)
    notes = _cluster_notes(assessed_all)
    outcomes = {b.title: b for it in r.items for b in it.bugs}

    mode_text = {
        "off": "**Filing: off** — nothing is filed and no drafts are offered for filing.",
        "dry-run": "**Filing: dry run** — nothing was changed anywhere; bugs are drafts.",
        "approval": "**Filing: approval** — each new bug waits for a human approval before it is filed.",
        "auto": "**Filing: automatic** — new bugs are filed as soon as they are judged.",
    }.get(r.mode, f"**Filing: {r.mode}**")
    out = [
        f"# -proposed triage — {r.team} — {r.series} — {r.now}",
        "",
        f"**Scope:** {len(assessed)} package(s) of `{r.team}` in -proposed for {r.series} "
        f"({len(too_new)} more younger than {r.min_age_days:g} days, not triaged). "
        f"**Data:** excuses generated {r.generated or 'unknown'}. {mode_text}"
        + (f" **Skills:** `{r.skills_sha[:12]}`." if r.skills_sha else ""),
        "",
        "A failing autopkgtest is judged from its history: when the failure looks real an `update-excuse` "
        "bug is drafted (that tag makes Britney link it from the excuses page); when it is not settled, a "
        "retry is proposed (with a request link); otherwise the finding says why nothing is done. A failure "
        "in another package's test is filed against THAT package, with a task for each upload in -proposed "
        "it holds up. Uploads from outside the team that are in the way of the team's uploads are triaged "
        "too, for what is in the way only, under the upload they hold up.",
        "",
    ]

    unjudged_total: dict[str, int] = defaultdict(int)
    for it in assessed_all:
        for v in it.assessment.verdicts:
            if v.evidence == "unavailable":
                unjudged_total[v.evidence_error or "error"] += 1
    if r.followed_capped:
        out.extend(
            [
                "**Not all uploads in the way of the team's are triaged:** the limit on "
                "followed uploads was reached.",
                "",
            ]
        )
    if unjudged_total:
        out.extend(
            [
                "**Evidence gaps:** "
                + ", ".join(
                    f"{n} finding(s) could not be judged ({e})"
                    for e, n in sorted(unjudged_total.items())
                )
                + ". They are listed under their package without a verdict and re-checked automatically.",
                "",
            ]
        )

    def section(it: ItemReport, depth: int = 0, title: str = "") -> None:
        a = it.assessment
        h, h2 = "#" * (2 + depth), "#" * (3 + depth)
        age = (
            f", in -proposed {it.age_days:.1f} days" if it.age_days is not None else ""
        )
        out.extend(
            [
                f"{h} {title or it.source}",
                "",
                f"Versions `{it.old_version}` → `{it.new_version}`{age}. {_md_links(a.links)}",
                "",
            ]
        )
        ours = [v for v in a.verdicts if v.evidence == "out-of-scope"]
        # Another package's test we could not judge: one line, not a subsection each (sphinx has ~60).
        unjudged = [
            v
            for v in a.verdicts
            if v.finding_id.startswith("rdep:")
            and v.action == "wait"
            and v.evidence in ("unavailable", "unprobed")
        ]
        # Another package's test judged not actionable: one line each, not a subsection
        # (the report is for what needs attention; these are context).
        quiet = [
            v
            for v in a.verdicts
            if v.finding_id.startswith("rdep:")
            and v not in unjudged
            and v not in ours
            and (
                v.action == "no_action"
                or (v.action == "wait" and v.evidence == "no-run")
            )
        ]
        for v in a.verdicts:
            if v in unjudged or v in quiet or v in ours:
                continue
            out.extend([f"{h2} {v.heading}", ""])
            if v.logs:
                out.extend([_md_links(v.logs), ""])
            if v.facts:
                out.extend(v.facts + [""])
            out.extend([v.reason, ""])
            for rr in v.retries:
                if rr.bulk:
                    out.extend([f"Retried in the bulk round below ({rr.arch}).", ""])
                    continue
                label = rr.kind + (", all of -proposed" if rr.all_proposed else "")
                out.extend(
                    [
                        f"Retry ({label}) on {rr.arch}, triggers "
                        + ", ".join(f"`{t}`" for t in rr.triggers)
                        + f": {rr.why}. [request]({rr.url})"
                        + (
                            f" — {it.retry_states[rr.id]}"
                            if rr.id in it.retry_states
                            else ""
                        ),
                        "",
                    ]
                )
            bl = _bug_line(v, outcomes)
            if bl:
                out.extend([bl, ""])
        if quiet:
            out.extend(
                [
                    f"{h2} Also blocked by {len(quiet)} other failing test(s), judged not actionable now:",
                    "",
                ]
            )
            for v in quiet:
                why = re.sub(r"^\*\*[^*]+\*\* — ", "", v.reason).rstrip(".")
                link = next(iter(v.logs.values()), "")
                out.append(
                    f"- `{v.finding_id[5:]}` ({', '.join(v.arches)}): {why}"
                    + (f" · [log]({link})" if link else "")
                )
            out.append("")
        if unjudged:
            names = [
                f"`{v.finding_id[5:].rsplit('/', 1)[0]}` ({', '.join(v.arches)})"
                for v in unjudged
            ]
            n_unav = sum(1 for v in unjudged if v.evidence == "unavailable")
            out.extend(
                [
                    f"{h2} Also blocked by {len(unjudged)} other failing test(s), not judged"
                    f" ({n_unav} history unavailable, {len(unjudged) - n_unav} beyond the evidence budget):",
                    "",
                    ", ".join(names[:20])
                    + (f", … (+{len(names) - 20})" if len(names) > 20 else ""),
                    "",
                ]
            )
            only: dict[str, int] = defaultdict(int)
            for v in unjudged:
                if len(v.arches) == 1:
                    only[v.arches[0]] += 1
            arch, n = max(only.items(), key=lambda kv: kv[1], default=("", 0))
            if n >= 5 and n * 10 >= len(unjudged) * 6:
                out.extend(
                    [
                        f"_{n} of these {len(unjudged)} fail only on {arch}: that usually means one shared cause "
                        f"(the {arch} runner or a common dependency), not {n} separate regressions._",
                        "",
                    ]
                )
        if ours:
            out.extend(
                [
                    "Also blocked by (not followed: not in the way of the team's uploads): "
                    + "; ".join(
                        v.facts[0][2:80] if v.facts else v.finding_id for v in ours
                    ),
                    "",
                ]
            )
        bulk = [rr for rr in a.retries if rr.bulk]
        if bulk:
            out.extend(_bulk_lines(bulk, h2, it.retry_states))
        for n in notes.get(it.source, []):
            out.extend([f"_{n}_", ""])
        if a.debian_line:
            out.extend([a.debian_line, ""])

    def blockers_of(it: ItemReport) -> list[ItemReport]:
        k = f"{it.source}/{it.new_version}"
        return sorted(
            (f for f in followed if k in f.follow.blocks), key=lambda f: f.source
        )

    def show(it: ItemReport, depth: int = 0, title: str = "", seen=()) -> None:
        """An item, then the uploads it waits for, nested (at most 3 levels)."""
        if it.assessment is None:
            why = it.error or (
                "not assessed yet" if it.state != "too-new" else "too new"
            )
            out.extend([f"{'#' * (2 + depth)} {title or it.source}", "", why, ""])
        else:
            section(it, depth, title)
        if depth >= 3:
            return
        for b in blockers_of(it):
            if b.source in seen:
                continue
            show(
                b,
                depth + 1,
                f"Waits for `{b.source}` {b.new_version}",
                (*seen, it.source),
            )

    labels = (
        ("needs-action", "Needs attention"),
        ("blocked-by-others", "Blocked by another package's failing test"),
    )
    for status, label in labels:
        out.extend([f"**{label} ({len(groups[status])})**", ""])
        if not groups[status]:
            out.extend(["Nothing.", ""])
        for it in groups[status]:
            show(it)
    waits = [i for i in groups["waiting"] if blockers_of(i)]
    if waits:
        out.extend([f"**Waiting for other uploads ({len(waits)})**", ""])
        for it in waits:
            show(it)

    # Drafts: one per bug identity, merging the packages a blocker holds up.
    drafts: dict[tuple, BugDraft] = {}
    for it in assessed_all:
        for v in it.assessment.verdicts:
            d = v.draft
            if d is None or not v.dedup or v.dedup.action != "create":
                continue
            key = (d.target, d.version, d.kind)
            if key in drafts:
                drafts[key].blocked.update(d.blocked)
            else:
                drafts[key] = BugDraft(**{**d.__dict__, "blocked": dict(d.blocked)})
    # The report lists drafts one per line; their full text is a separate document
    # (a reader triages from the report, a filer reviews the drafts).
    doc: list[str] = []
    if drafts:
        out.extend(
            [
                f"## Bugs to file ({len(drafts)})",
                "",
                "Full titles, tags and descriptions are in the drafts document that comes with this report.",
                "",
            ]
        )
        doc.extend(
            [f"# Bug drafts — {r.team} — {r.series} — {r.now}", "", mode_text, ""]
        )
        for d in sorted(drafts.values(), key=lambda d: d.title):
            f = finalize(d)
            o = outcomes.get(d.title)
            state = BUG_STATE_TEXT.get(o.state, o.state) if o else "draft"
            extra = [f"also {', '.join(sorted(d.blocked))}"] * bool(d.blocked)
            extra += [f"Debian task `{d.debian_source}`"] * bool(d.debian_source)
            out.append(
                f"- `{f.title}` — {state}" + (f" ({'; '.join(extra)})" if extra else "")
            )
            doc.extend(
                [
                    f"## {f.title}",
                    "",
                    f"**State:** {state} · **Target:** `{d.target}`"
                    + (
                        " · **Also targets:** "
                        + ", ".join(f"`{p}`" for p in sorted(d.blocked))
                        if d.blocked
                        else ""
                    )
                    + (
                        f" · **Debian task:** `{d.debian_source}`, linked to "
                        f"[#{d.debian_bug}](https://bugs.debian.org/{d.debian_bug})"
                        if d.debian_source
                        else ""
                    ),
                    "",
                    "**Tags:** " + ", ".join(f"`{t}`" for t in f.tags),
                    "",
                ]
            )
            doc.extend(
                [("    " + ln) if ln else "" for ln in f.description.splitlines()]
                + [""]
            )
        out.append("")

    for status, label in (
        ("waiting", "Waiting (no action now)"),
        ("candidate", "Ready to migrate"),
    ):
        listed = [i for i in groups[status] if i not in waits]
        if listed:
            out.extend([f"## {label} ({len(listed)})", ""])
            out.append(
                ", ".join(
                    f"`{i.source}`"
                    + (
                        f" ({i.assessment.verdicts[0].facts[0][2:60]})"
                        if i.assessment.verdicts and i.assessment.verdicts[0].facts
                        else ""
                    )
                    for i in listed
                )
            )
            out.append("")
    if too_new:
        out.extend(
            [
                f"## Too new to triage ({len(too_new)})",
                "",
                ", ".join(
                    f"`{i.source}` ({i.age_days:.1f}d)"
                    for i in sorted(too_new, key=lambda i: i.age_days or 0)
                ),
                "",
            ]
        )
    if errored:
        out.extend([f"## Could not be assessed ({len(errored)})", ""])
        out.extend(
            [f"- `{i.source}` {i.new_version}: {i.error[:160]}" for i in errored] + [""]
        )
    held = sorted((i for i in followed if i.follow.held_up_by), key=lambda i: i.source)
    if held:
        out.extend([f"## The team's tests holding up other uploads ({len(held)})", ""])
        for it in held:
            show(
                it,
                1,
                f"`{it.source}` {it.new_version}, held up by the test of "
                + ", ".join(f"`{p}`" for p in it.follow.held_up_by),
            )
    elif r.regressing_other:
        out.extend(
            [
                f"_Aside (the other direction): {r.regressing_other} item(s) name this team's packages as the "
                "blocker of another upload's migration (`regressing-other`). Listed for awareness, not triaged._",
                "",
            ]
        )

    n_new = len(drafts)
    retries = [rr for it in r.items if it.assessment for rr in it.assessment.retries]
    single = [rr for rr in retries if not rr.bulk]
    n_bulk_items = sum(
        1
        for it in r.items
        if it.assessment and any(rr.bulk for rr in it.assessment.retries)
    )
    summary = (
        f"-proposed triage {r.series}/{r.team}: {len(groups['needs-action'])} need attention, "
        f"{len(groups['blocked-by-others'])} blocked by other packages' tests, {len(groups['waiting'])} waiting, "
        f"{len(groups['candidate'])} ready, {len(too_new)} too new"
        + (f", {len(errored)} errors" if errored else "")
        + (
            f"; {len(followed)} upload(s) from outside the team followed"
            if followed
            else ""
        )
        + f". {n_new} bug draft(s) ({r.mode})"
        + (
            f", {len(single)} test retr{'y' if len(single) == 1 else 'ies'} proposed "
            f"({sum(1 for x in single if x.kind == 'reference')} against the release pocket)"
            if single
            else ""
        )
        + (
            f", bulk retries for {n_bulk_items} upload(s) ({len(retries) - len(single)} runs)"
            if n_bulk_items
            else ""
        )
        + "."
    )
    return (
        "\n".join(out).rstrip() + "\n",
        summary,
        ("\n".join(doc).rstrip() + "\n") if doc else "",
    )


###############################################################################
# CLI
###############################################################################

CONTRACT_VERSION = 1
EX_DATAERR, EX_SOFTWARE = 64, 70
_PREFIX = {
    "adt": AdtHistory,
    "builds": Builds,
    "debian": DebianBugs,
    "lp": LpBugs,
    "inv": Investigation,
    "proposed": ProposedVersions,
}


class InputError(Exception):
    pass


def _evidence(raw: dict) -> dict:
    out = {}
    for rid, val in (raw or {}).items():
        cls = _PREFIX.get(rid.split(":", 1)[0])
        if cls is None:
            raise InputError(f"unknown evidence id {rid!r}")
        out[rid] = from_dict(cls, val) if val is not None else None
    return out


def run(cmd: str, args: argparse.Namespace, stdin: str) -> object:
    if cmd == "contract":
        return {"version": CONTRACT_VERSION}
    if cmd == "parse-adt-history":
        return parse_adt_history(
            stdin, args.package, args.series, args.arch, args.trigger
        )
    if cmd == "parse-adt-log":
        return parse_adt_log(stdin)
    if cmd == "parse-build-log":
        return parse_build_log(stdin)
    try:
        data = json.loads(stdin)
    except json.JSONDecodeError as e:
        raise InputError(f"stdin is not JSON: {e}") from e
    try:
        if cmd == "classify":
            scope = data.get("scope")
            return classify(
                from_dict(ExcuseEntry, data["entry"]),
                from_dict(Config, data["config"]),
                from_dict(Scope, scope) if scope is not None else None,
            )
        if cmd == "assess":
            return assess(
                from_dict(ExcuseEntry, data["entry"]),
                from_dict(Classification, data["classification"]),
                _evidence(data.get("evidence") or {}),
                from_dict(Config, data["config"]),
            )
        if cmd == "finalize":
            return finalize(from_dict(BugDraft, data["draft"]))
        if cmd == "dedup":
            lp = data.get("lp_bugs")
            return dedup(
                from_dict(BugDraft, data["draft"]),
                from_dict(LpBugs, lp) if lp is not None else None,
                from_dict(Config, data["config"]).bot,
            )
        if cmd == "render":
            md, summary, drafts = render(from_dict(ReportInput, data))
            return {"markdown": md, "summary": summary, "drafts": drafts}
    except (KeyError, TypeError) as e:
        raise InputError(f"invalid input for {cmd}: {type(e).__name__}: {e}") from e
    raise InputError(f"unknown command {cmd!r}")


def main(argv: list[str] | None = None) -> int:
    p = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    p.add_argument("cmd")
    p.add_argument("--package", default="")
    p.add_argument("--series", default="")
    p.add_argument("--arch", default="")
    p.add_argument(
        "--trigger",
        default="",
        help="parse-adt-history: pick the log of this upload's runs",
    )
    args = p.parse_args(argv)
    stdin = sys.stdin.read() if args.cmd != "contract" else ""
    try:
        result = run(args.cmd, args, stdin)
    except InputError as e:
        print(str(e), file=sys.stderr)
        return EX_DATAERR
    except Exception:  # noqa: BLE001
        traceback.print_exc()
        return EX_SOFTWARE
    json.dump(to_dict(result), sys.stdout, ensure_ascii=False)
    sys.stdout.write("\n")
    return 0


if __name__ == "__main__":
    sys.exit(main())
