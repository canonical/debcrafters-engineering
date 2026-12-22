#!/usr/bin/env python3
"""Collect read-only build/autopkgtest evidence for a Launchpad git MP.

Usage: python3 scripts/lp_mp_validation.py '<MP web/API URL>' [--json]

Only anonymous HTTPS GET requests are made. The report intentionally has no
overall pass/sponsoring verdict: labels describe individual observations.
"""

from __future__ import annotations

import argparse
import datetime as dt
import gzip
import html
import io
import json
import re
import sys
import tarfile
import urllib.error
import zlib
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
from lp_download import CollectionResult, DownloadClient, DownloadError  # noqa: E402

API_ROOT = "https://api.launchpad.net/devel/"
MAX_DOWNLOAD = 8 * 1024 * 1024
MAX_TEXT = 32 * 1024 * 1024
MAX_PAGES = 50
MAX_MANUAL_LOGS = 40
MAX_MANUAL_PPAS = 20
LABEL_ORDER = (
    "passed",
    "test_failed",
    "setup_or_network_error",
    "pending",
    "not_reported",
    "no_tests_defined",
    "all_tests_skipped",
    "wrong_or_mixed_version",
    "wrong_source_package",
    "version_unknown",
    "artifact_unavailable",
    "stale",
    "source_build_succeeded",
    "source_build_failed",
    "source_upload_failed",
    "binary_build_succeeded",
    "binary_build_failed",
    "build_cancelled",
    "build_superseded",
    "build_blocked",
    "preview_unavailable",
    "validation_unavailable",
    "evidence_conflict",
)
URL_RE = re.compile(r"https?://[^\s<>\"']+")
LOG_LINE_RE = re.compile(r"^\s*(?:\d+(?:\.\d+)?s\s+)?(.*)$")
OUTCOME_RE = re.compile(r"^(\S+)\s+(PASS|FAIL|SKIP|FLAKY)(?:\s+(.*))?$")
SUMMARY_RE = re.compile(
    r"^\s*(?:\d+(?:\.\d+)?s\s+)?(?:autopkgtest(?:\s+\[[^]]+\])?:\s+)?@@@@+\s*summary\s*$",
    re.MULTILINE,
)


FetchError = DownloadError


def labels(values) -> list[str]:
    values = set(values)
    return [name for name in LABEL_ORDER if name in values]


def clean_url(value: str) -> str:
    return html.unescape(value).rstrip(".,;:!?)`]}")


def to_api_url(value: str) -> str:
    """Accept only a public code.launchpad.net or devel API git MP URL."""
    parsed = urllib.parse.urlsplit(value.strip())
    if parsed.scheme != "https" or parsed.username or parsed.password:
        raise ValueError("MP URL must be an HTTPS Launchpad web/API URL")
    if parsed.hostname == "code.launchpad.net":
        path = parsed.path
    elif parsed.hostname == "api.launchpad.net" and parsed.path.startswith("/devel/"):
        path = parsed.path[len("/devel/") :]
    else:
        raise ValueError("not a code.launchpad.net or api.launchpad.net/devel URL")
    path = path.split("/+diff", 1)[0].rstrip("/")
    if not re.search(r"/\+merge/\d+$", path):
        raise ValueError("not a Launchpad merge proposal URL")
    return API_ROOT + path.lstrip("/")


def web_to_api(value: str | None) -> str | None:
    if not value:
        return None
    parsed = urllib.parse.urlsplit(value)
    if parsed.hostname == "api.launchpad.net" and parsed.path.startswith("/devel/"):
        return value
    if parsed.hostname not in ("launchpad.net", "code.launchpad.net"):
        return None
    return API_ROOT + parsed.path.lstrip("/")


def link_name(value: str | None) -> str | None:
    if not value:
        return None
    return value.rstrip("/").rsplit("/", 1)[-1].lstrip("~")


def source_name_from_repo(value: str | None) -> str | None:
    if not value or "/+source/" not in value:
        return None
    tail = value.split("/+source/", 1)[1]
    return urllib.parse.unquote(tail.split("/", 1)[0])


def bounded_gzip(raw: bytes, limit: int | None = None) -> bytes:
    if limit is None:
        limit = MAX_TEXT
    try:
        with gzip.GzipFile(fileobj=io.BytesIO(raw)) as stream:
            data = stream.read(limit + 1)
    except (OSError, EOFError, zlib.error) as exc:
        raise FetchError(f"invalid or truncated gzip data: {exc}") from exc
    if len(data) > limit:
        raise FetchError(f"decompressed data exceeds {limit} bytes")
    return data


def decode_download(raw: bytes, force_gzip: bool = False) -> str:
    if raw[:2] == b"\x1f\x8b":
        raw = bounded_gzip(raw)
    try:
        text = raw.decode("utf-8", "strict")
    except UnicodeError:
        if not force_gzip:
            raise FetchError("invalid UTF-8 or binary log content")
        try:
            text = bounded_gzip(raw).decode("utf-8", "strict")
        except (FetchError, UnicodeError) as exc:
            raise FetchError(f"invalid gzip data or binary log content: {exc}") from exc
    if not text or any(not char.isprintable() and char not in "\r\n\t" for char in text):
        raise FetchError("invalid gzip data or binary log content")
    return text


class Client(DownloadClient):
    def text(self, url: str) -> str:
        force_gzip = urllib.parse.urlsplit(url).path.endswith(".gz")
        return decode_download(self.get_bytes(url), force_gzip=force_gzip)


def parse_outcomes(summary: str) -> list[dict]:
    outcomes = []
    for raw_line in summary.splitlines():
        match_line = LOG_LINE_RE.match(raw_line)
        match = OUTCOME_RE.match(match_line.group(1).strip() if match_line else "")
        if match:
            outcomes.append(
                {"test": match.group(1), "result": match.group(2), "detail": match.group(3) or ""}
            )
    return outcomes


def parse_log(text: str) -> dict:
    actual = None
    outcomes: list[dict] = []
    ppa_references = set()
    triggers = set()
    observed_packages = set()
    setup_errors = []
    no_tests = False
    no_tests_results = set()
    summary_at = -1
    for match in SUMMARY_RE.finditer(text):
        summary_at = match.end()
    if summary_at >= 0:
        summary_outcomes = parse_outcomes(text[summary_at:])
        outcomes = parse_outcomes(text[:summary_at]) + summary_outcomes
    else:
        summary_outcomes = []
        outcomes = parse_outcomes(text)
    in_summary = summary_at < 0
    for raw_line in text.splitlines():
        if SUMMARY_RE.match(raw_line):
            in_summary = True
        match_line = LOG_LINE_RE.match(raw_line)
        line = match_line.group(1) if match_line else raw_line
        match = re.search(r"testing package (\S+) version (\S+)", line)
        if match:
            actual = {"source_package": match.group(1), "version": match.group(2)}
        for ref in re.findall(r"(?:ppa:|--add-apt-source=ppa:)([\w.+-]+/[\w.+-]+)", line):
            ppa_references.add(ref)
        match = re.search(r"ADT_TEST_TRIGGERS=([^'\"]+)", line)
        if match:
            triggers.update(match.group(1).strip().split())
        match = re.search(r"(?:Setting up|Unpacking) (\S+)", line)
        if match:
            observed_packages.add(match.group(1))
        outcome = OUTCOME_RE.match(line.strip()) if in_summary else None
        if outcome and outcome.group(1) == "*" and re.search(
            r"\bno tests (?:in this package|defined)\b",
            outcome.group(3) or "",
            re.I,
        ):
            no_tests = True
            no_tests_results.add(outcome.group(2))
        if (
            re.search(r"autopkgtest \[[^]]+\]: ERROR:", line)
            or re.search(r"testbed (?:failure|error)|urlopen error|timed out", line, re.I)
        ):
            if len(setup_errors) < 20:
                setup_errors.append(line[:1000])
    return {
        "actual_testpkg": actual,
        "test_outcomes": list({
            (item["test"], item["result"], item["detail"]): item
            for item in outcomes
        }.values()),
        "ppa_references": sorted(ppa_references),
        "requested_triggers": sorted(triggers),
        "observed_packages": sorted(observed_packages),
        "setup_errors": setup_errors,
        "no_tests_hint": no_tests,
        "no_tests_results": sorted(no_tests_results),
        "summary_present": summary_at >= 0 and bool(summary_outcomes),
        "summary_header_present": summary_at >= 0,
        "summary_outcomes": summary_outcomes,
    }


def parse_artifacts(raw: bytes) -> dict:
    """Read only known regular files; never extract paths to the filesystem."""
    wanted = {"summary", "exitcode", "testpkg-version", "testbed-packages"}
    found: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(bounded_gzip(raw)), mode="r:") as archive:
            members = archive.getmembers()
            if len(members) > 2048:
                raise FetchError("artifact tar has too many members")
            total = 0
            for member in members:
                if member.name.startswith("./"):
                    name = member.name[2:]
                else:
                    name = member.name
                if name not in wanted or name in found:
                    continue
                if not member.isfile() or member.size < 0 or member.size > MAX_TEXT:
                    raise FetchError(f"unsafe or oversized artifact member: {name}")
                total += member.size
                if total > MAX_TEXT:
                    raise FetchError("selected artifact members are too large")
                stream = archive.extractfile(member)
                if stream is None:
                    continue
                data = stream.read(member.size + 1)
                if len(data) != member.size:
                    raise FetchError(f"truncated artifact member: {name}")
                found[name] = data
    except (tarfile.TarError, OSError, EOFError) as exc:
        raise FetchError(f"invalid artifact tar: {exc}") from exc
    result = {"test_outcomes": [], "installed_packages": {}}
    if "summary" in found:
        result["test_outcomes"] = parse_outcomes(found["summary"].decode("utf-8", "replace"))
    if "exitcode" in found:
        try:
            result["exitcode"] = int(found["exitcode"].decode("ascii").strip())
        except (ValueError, UnicodeError):
            result["exitcode_error"] = "non-integer artifact exitcode"
    if "testpkg-version" in found:
        value = found["testpkg-version"].decode("utf-8", "replace").strip()
        if value:
            package, _, version = value.partition(" ")
            result["actual_testpkg"] = {"source_package": package, "version": version.strip()}
    if "testbed-packages" in found:
        packages = {}
        for line in found["testbed-packages"].decode("utf-8", "replace").splitlines():
            package, separator, version = line.partition("\t")
            if separator and package and version:
                packages[package] = version
        result["installed_packages"] = packages
    return result


def git_fragment_match(version: str | None, sha: str | None) -> bool:
    if not version or not sha:
        return False
    for fragment in re.findall(r"\+git([0-9a-fA-F]{7,40})(?![0-9a-fA-F])", version):
        if sha.lower().startswith(fragment.lower()):
            return True
    return False


def commit_binding(version: str | None, shas: list[str | None]) -> dict:
    if not version:
        return {"status": "unknown", "matched_sha": None}
    for sha in shas:
        if git_fragment_match(version, sha):
            return {"status": "bound", "matched_sha": sha}
    return {"status": "unbound", "matched_sha": None}


def native_suffix_valid(version: str | None, sha: str | None) -> bool | None:
    if not version or not sha:
        return None
    return "~ppa" in version and git_fragment_match(version, sha)


def correlated_matched_results(report: dict, matched: list[dict]) -> list[dict]:
    direct = [
        item for item in matched
        if item.get("url") and item["url"] == report.get("url")
    ]
    if direct:
        return direct
    if report.get("url"):
        return []
    metadata = ((report.get("properties") or {}).get("autopkgtest") or {}).get("service_metadata") or {}
    marker = metadata.get("listing_marker")
    if not marker:
        return []
    return [
        item for item in matched
        if item.get("url") and marker in urllib.parse.unquote(item["url"])
    ]


def matched_results_conflict(report: dict, matched: list[dict]) -> bool:
    correlated = correlated_matched_results(report, matched)
    return len(correlated) > 1 and (
        len({item.get("status") for item in correlated}) > 1
        or len({item.get("exitcode") for item in correlated}) > 1
    )


def matched_result_for_report(report: dict, matched: list[dict]) -> dict | None:
    correlated = correlated_matched_results(report, matched)
    if len(correlated) == 1:
        return correlated[0]
    if correlated or report.get("url"):
        return None
    metadata = ((report.get("properties") or {}).get("autopkgtest") or {}).get("service_metadata") or {}
    if metadata.get("listing_marker"):
        return None
    terminal = report.get("result") in ("Succeeded", "Failed") or (
        ((report.get("properties") or {}).get("autopkgtest") or {}).get("status") in ("passed", "failed")
    )
    if terminal and len(matched) == 1:
        return matched[0]
    return None


def request_details(report: dict | None) -> tuple[dict, list[dict], int | None]:
    if not report:
        return {}, [], None
    properties = report.get("properties") or {}
    autopkgtest = properties.get("autopkgtest") or {}
    metadata = autopkgtest.get("service_metadata") or {}
    parameters = metadata.get("request_parameters") or []
    requested: dict = {"triggers": []}
    for pair in parameters:
        if not isinstance(pair, (list, tuple)) or len(pair) != 2:
            continue
        key, value = pair
        if key == "trigger":
            requested["triggers"].append(value)
        else:
            requested[key] = value
    matched = []
    for status, value in sorted((metadata.get("matched_results") or {}).items()):
        if isinstance(value, dict):
            matched.append(
                {
                    "status": status,
                    "url": value.get("url"),
                    "summary": value.get("summary"),
                    "exitcode": value.get("exitcode"),
                }
            )
    selected = matched_result_for_report(report, matched)
    return requested, matched, selected.get("exitcode") if selected else None


def native_autopkgtest_log_url(report: dict, requested: dict, matched: list[dict]) -> tuple[str | None, str | None]:
    """Use a matched result or the service's public listing marker."""
    if report.get("url"):
        return report["url"], None
    metadata = ((report.get("properties") or {}).get("autopkgtest") or {}).get("service_metadata") or {}
    marker = metadata.get("listing_marker")
    release = requested.get("release")
    ppa = requested.get("ppa")
    if marker and release and ppa:
        if (
            not re.fullmatch(r"[a-z0-9][a-z0-9-]*", release)
            or not re.fullmatch(r"[\w.+-]+/[\w.+-]+", ppa)
            or marker.startswith(("/", "\\"))
            or "\\" in marker
            or ".." in marker.split("/")
        ):
            return None, marker
        marker = urllib.parse.quote(marker, safe="/@:+~._-")
        base = f"https://autopkgtest.ubuntu.com/results/autopkgtest-{release}-{ppa.replace('/', '-')}/"
        return urllib.parse.urljoin(base, marker) + "log.gz", marker
    selected = matched_result_for_report(report, matched)
    if selected and selected.get("url"):
        return selected["url"], None
    return None, None


def relevant_installed(
    installed: dict[str, str],
    observed: list[str],
    source_package: str | None,
    actual_package: str | None,
    expected_versions: list[str],
    log_text: str | None,
) -> dict[str, str]:
    """Keep the source and binaries identifiable as products of that source."""
    names = {source_package, actual_package}
    for name in observed:
        if name not in installed:
            continue
        if installed.get(name) in expected_versions:
            names.add(name)
            continue
        for version in expected_versions:
            pattern = rf"(?:Setting up|Unpacking|Get:\d+) .*{re.escape(name)}.*{re.escape(version)}"
            if log_text and re.search(pattern, log_text):
                names.add(name)
                break
    names.discard(None)
    return {name: installed[name] for name in sorted(names) if name in installed}


def superficial(item: dict) -> bool:
    return "superficial" in (item.get("detail") or "").lower()


def package_no_tests_marker(item: dict) -> bool:
    return (
        item.get("test") == "*"
        and (item.get("detail") or "").lower().startswith(
            ("no tests in this package", "no tests defined")
        )
    )


def unique_outcomes(items: list[dict]) -> list[dict]:
    return list({(item["test"], item["result"], item["detail"]): item for item in items}.values())


def make_autopkgtest(
    *,
    report: dict | None,
    log_url: str | None,
    log_text: str | None,
    artifacts: dict | None,
    artifact_url: str | None,
    artifact_attempted: bool,
    source_package: str | None,
    expected_versions: list[str],
    commit_shas: list[str | None],
    native: bool,
    expected_versions_complete: bool = True,
) -> dict:
    requested, matched, lp_exitcode = request_details(report)
    selected_lp_result = matched_result_for_report(report, matched) if report else None
    lp_results_conflict = matched_results_conflict(report, matched) if report else False
    parsed = parse_log(log_text or "")
    artifacts = artifacts or {}
    log_outcomes = parsed["test_outcomes"]
    artifact_outcomes = artifacts.get("test_outcomes") or []
    outcomes = artifact_outcomes or log_outcomes
    eval_log_outcomes = unique_outcomes([item for item in log_outcomes if not package_no_tests_marker(item)])
    eval_artifact_outcomes = unique_outcomes([item for item in artifact_outcomes if not package_no_tests_marker(item)])
    eval_outcomes = eval_artifact_outcomes or eval_log_outcomes
    outcome_conflict = bool(
        eval_artifact_outcomes
        and eval_log_outcomes
        and [
            (item["test"], item["result"], superficial(item)) for item in eval_artifact_outcomes
        ] != [
            (item["test"], item["result"], superficial(item)) for item in eval_log_outcomes
        ]
    )
    artifact_exitcode = artifacts.get("exitcode")
    exitcode_error = artifacts.get("exitcode_error")
    exitcode_conflict = (
        artifact_exitcode is not None
        and lp_exitcode is not None
        and artifact_exitcode != lp_exitcode
    )
    evidence_result_conflict = outcome_conflict or exitcode_conflict or lp_results_conflict
    artifact_actual = artifacts.get("actual_testpkg")
    log_actual = parsed["actual_testpkg"]
    actual_identity_conflict = bool(
        artifact_actual
        and log_actual
        and (
            artifact_actual.get("source_package") != log_actual.get("source_package")
            or artifact_actual.get("version") != log_actual.get("version")
        )
    )
    actual = artifact_actual or log_actual
    exitcode = artifacts.get("exitcode", lp_exitcode)
    actual_version = (actual or {}).get("version")
    triggers = sorted(set(requested.get("triggers", [])) | set(parsed["requested_triggers"]))
    if triggers:
        requested["triggers"] = triggers
    installed = relevant_installed(
        artifacts.get("installed_packages") or {},
        parsed["observed_packages"],
        source_package,
        (actual or {}).get("source_package"),
        expected_versions,
        log_text,
    )
    installed_inventory = artifacts.get("installed_packages") or {}
    observed_installed = {
        name: version
        for name, version in installed_inventory.items()
        if name in parsed["observed_packages"] or name in {source_package, (actual or {}).get("source_package")}
    }
    package_log_lines = [
        line
        for line in (log_text or "").splitlines()
        if re.search(r"Setting up|Unpacking|Get:\d+", line)
    ]
    result = (report or {}).get("result")
    autoprop = ((report or {}).get("properties") or {}).get("autopkgtest") or {}
    pending = result == "Waiting" or autoprop.get("status") == "pending"
    completion_evidence = (
        exitcode is not None
        or parsed["summary_present"]
        or bool(artifacts.get("test_outcomes"))
    )
    if report is None and not completion_evidence:
        pending = True
    if pending and completion_evidence:
        pending = False
    found = set()
    marker_outcomes = (
        [*parsed["summary_outcomes"], *artifact_outcomes]
        if parsed["summary_header_present"]
        else [*log_outcomes, *artifact_outcomes]
    )
    no_tests = parsed["no_tests_hint"] or any(
        item["test"] == "*"
        and item["detail"].lower().startswith(("no tests in this package", "no tests defined"))
        for item in marker_outcomes
    )
    if any(
        item["test"] == "*"
        and item["detail"].lower().startswith(("no tests in this package", "no tests defined"))
        and item["result"] != "SKIP"
        for item in marker_outcomes
    ) or any(result != "SKIP" for result in parsed["no_tests_results"]):
        evidence_result_conflict = True
    non_superficial_outcomes = [item for item in eval_outcomes if not superficial(item)]
    all_skipped = (
        not outcome_conflict
        and not no_tests
        and bool(non_superficial_outcomes)
        and all(item["result"] == "SKIP" for item in non_superficial_outcomes)
    )
    has_fail = (
        any(item["result"] == "FAIL" for item in [*eval_log_outcomes, *eval_artifact_outcomes])
        or exitcode in (4, 6)
        or lp_exitcode in (4, 6)
    )
    has_pass = any(
        item["result"] == "PASS" and not superficial(item)
        for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    )
    if no_tests and eval_outcomes:
        evidence_result_conflict = True
    has_green_outcome = has_pass and not any(
        item["result"] == "FAIL" for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    )
    raw_failed = (
        result == "Failed"
        or autoprop.get("status") == "failed"
        or (selected_lp_result or {}).get("status") == "failed"
    )
    setup_exit = exitcode in (12, 14, 16, 20) or lp_exitcode in (12, 14, 16, 20)
    if raw_failed and (
        exitcode in (0, 2)
        or (
            has_green_outcome
            and not setup_exit
            and exitcode != 8
            and lp_exitcode != 8
        )
    ):
        evidence_result_conflict = True
    raw_green = (
        result == "Succeeded"
        or autoprop.get("status") == "passed"
        or (selected_lp_result or {}).get("status") == "passed"
    )
    if raw_failed and raw_green:
        evidence_result_conflict = True
    if raw_green and (
        exitcode in (12, 14, 16, 20) or lp_exitcode in (12, 14, 16, 20)
    ):
        evidence_result_conflict = True
    if raw_green and has_fail:
        evidence_result_conflict = True
    if raw_green and (
        (exitcode is not None and exitcode not in (0, 2))
        or (lp_exitcode is not None and lp_exitcode not in (0, 2))
    ):
        evidence_result_conflict = True
    if result == "Waiting" and autoprop.get("status") in ("passed", "failed"):
        evidence_result_conflict = True
    if result in ("Succeeded", "Failed") and autoprop.get("status") == "pending":
        evidence_result_conflict = True
    if result == "Failed" and (
        autoprop.get("status") == "passed"
        or (selected_lp_result or {}).get("status") == "passed"
    ):
        evidence_result_conflict = True
    if result == "Succeeded" and (
        autoprop.get("status") == "failed"
        or (selected_lp_result or {}).get("status") == "failed"
    ):
        evidence_result_conflict = True
    if exitcode in (4, 6) and has_green_outcome:
        evidence_result_conflict = True
    outcomes_present = bool(eval_log_outcomes or eval_artifact_outcomes)
    if exitcode == 2 and (all_skipped or no_tests):
        evidence_result_conflict = True
    if exitcode == 2 and outcomes_present and (
        not any(item["result"] in ("SKIP", "FLAKY") for item in [*eval_log_outcomes, *eval_artifact_outcomes])
        or not has_pass
    ):
        evidence_result_conflict = True
    if exitcode == 4 and outcomes_present and not any(
        item["result"] == "FAIL" for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    ):
        evidence_result_conflict = True
    if exitcode == 4 and any(
        item["result"] in ("SKIP", "FLAKY") for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    ):
        evidence_result_conflict = True
    if exitcode == 6 and outcomes_present and (
        not any(item["result"] == "FAIL" for item in [*eval_log_outcomes, *eval_artifact_outcomes])
        or not any(item["result"] in ("SKIP", "FLAKY") for item in [*eval_log_outcomes, *eval_artifact_outcomes])
    ):
        evidence_result_conflict = True
    if exitcode in (4, 6) and all_skipped:
        evidence_result_conflict = True
    if exitcode == 8 and (has_pass or any(
        item["result"] == "FAIL" for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    )):
        evidence_result_conflict = True
        evidence_result_conflict = True
    if no_tests and exitcode is not None and exitcode != 8:
        evidence_result_conflict = True
    if exitcode == 0 and outcomes_present and not has_pass:
        evidence_result_conflict = True
    if exitcode == 0 and any(
        item["result"] in ("SKIP", "FLAKY")
        for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    ):
        evidence_result_conflict = True
    if exitcode in (0, 2) and any(
        item["result"] == "FAIL" for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    ):
        evidence_result_conflict = True
    setup_errors = parsed["setup_errors"]
    if exitcode_error:
        found.add("artifact_unavailable")
    actual_source_package = (actual or {}).get("source_package")
    identity_source_conflict = bool(
        artifact_actual
        and log_actual
        and artifact_actual.get("source_package") != log_actual.get("source_package")
    )
    candidate_trigger_versions = sorted(
        {
            trigger.partition("/")[2]
            for trigger in requested.get("triggers", [])
            if trigger.partition("/")[1] and trigger.partition("/")[0] == source_package
        }
    )
    coherent_versions = {actual_version} if actual_version else set(candidate_trigger_versions)
    coherent_version_conflict = actual_identity_conflict or len(candidate_trigger_versions) > 1 or bool(
        actual_version
        and candidate_trigger_versions
        and actual_version not in candidate_trigger_versions
    )
    if coherent_versions and any(version not in coherent_versions for version in installed.values()):
        coherent_version_conflict = True
    requested_source_package = requested.get("package")
    actual_source_package_matched = (
        actual_source_package == source_package
        if actual_source_package and source_package
        else None
    )
    source_package_mismatch = identity_source_conflict or (
        actual_source_package_matched is False
        or bool(
            requested_source_package
            and source_package
            and requested_source_package != source_package
        )
    )
    if exitcode == 12 and any(
        item["result"] in ("SKIP", "FLAKY") for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    ):
        evidence_result_conflict = True
    if exitcode == 14 and outcomes_present and not any(
        item["result"] in ("SKIP", "FLAKY") for item in [*eval_log_outcomes, *eval_artifact_outcomes]
    ):
        evidence_result_conflict = True
    if raw_green and exitcode is None and lp_exitcode is None and (
        no_tests or all_skipped or (outcomes_present and not has_pass)
    ):
        evidence_result_conflict = True
    if evidence_result_conflict:
        found.add("evidence_conflict")
    if pending:
        found.add("pending")
    else:
        if coherent_version_conflict:
            found.add("wrong_or_mixed_version")
        if source_package_mismatch:
            found.add("wrong_source_package")
            found.add("wrong_or_mixed_version")
        if exitcode in (12, 14, 16, 20) or lp_exitcode in (12, 14, 16, 20) or (
            setup_errors and not outcomes and exitcode not in (4, 6)
        ):
            found.add("setup_or_network_error")
        if exitcode in (4, 6) or has_fail:
            found.add("test_failed")
        if no_tests:
            found.add("no_tests_defined")
        # Exit 8 alone means "no tests OR all non-superficial tests skipped".
        # Without a summary, deliberately emit neither of those two labels.
        elif all_skipped and (exitcode in (2, 8, None) or not has_pass):
            found.add("all_tests_skipped")
        if (
            not has_fail
            and result != "Failed"
            and autoprop.get("status") != "failed"
            and (selected_lp_result or {}).get("status") != "failed"
            and not evidence_result_conflict
            and not no_tests
            and not exitcode_error
            and not all_skipped
            and "setup_or_network_error" not in found
            and (has_pass or (result == "Succeeded" and autoprop.get("status") == "passed"))
            and exitcode in (0, 2, None)
        ):
            found.add("passed")
        if (log_url and log_text is None) or (artifact_attempted and not artifacts):
            found.add("artifact_unavailable")
        if not log_url and not pending:
            found.add("artifact_unavailable")
        if not actual_version:
            found.add("version_unknown")
        if expected_versions_complete and expected_versions and actual_version and actual_version not in expected_versions:
            found.add("wrong_or_mixed_version")
        if expected_versions and expected_versions_complete:
            for version in installed.values():
                if version not in expected_versions:
                    found.add("wrong_or_mixed_version")
        for trigger in requested.get("triggers", []):
            trigger_package, separator, trigger_version = trigger.partition("/")
            if (
                separator
                and trigger_package == source_package
                and expected_versions
                and expected_versions_complete
                and trigger_version not in expected_versions
            ):
                found.add("wrong_or_mixed_version")
        if native:
            for version in [actual_version, *expected_versions, *installed.values()]:
                if native_suffix_valid(version, (commit_shas or [None])[0]) is False:
                    found.add("wrong_or_mixed_version")
    version_match = (
        actual_version in expected_versions
        if actual_version and expected_versions and expected_versions_complete
        else None
    )
    entry = {
        "arch": ((report or {}).get("title", "").rsplit("(", 1)[-1].rstrip(")") or requested.get("arch")),
        "series": link_name((report or {}).get("distro_arch_series_link")) if report else None,
        "report_url": (report or {}).get("self_link"),
        "lp_result": result,
        "lp_result_summary": (report or {}).get("result_summary"),
        "raw_autopkgtest_status": autoprop.get("status"),
        "matched_lp_result_status": (selected_lp_result or {}).get("status"),
        "lp_results_conflict": lp_results_conflict,
        "lp_matched_results": matched,
        "lp_exitcode": lp_exitcode,
        "artifact_exitcode": artifact_exitcode,
        "exitcode_error": exitcode_error,
        "evidence_result_conflict": evidence_result_conflict,
        "exitcode": exitcode,
        "requested": requested,
        "log_testpkg": log_actual,
        "artifact_testpkg": artifact_actual,
        "actual_identity_conflict": actual_identity_conflict,
        "actual_testpkg": actual,
        "observed_installed_packages": observed_installed,
        "package_log_lines": package_log_lines,
        "installed_binary_versions": installed,
        "log_test_outcomes": log_outcomes,
        "artifact_test_outcomes": artifact_outcomes,
        "test_outcomes": outcomes,
        "setup_errors": setup_errors,
        "log_url": log_url,
        "artifact_url": artifact_url,
        "expected_source_versions": expected_versions,
        "expected_source_versions_complete": expected_versions_complete,
        "coherent_version_conflict": coherent_version_conflict,
        "actual_source_package_matched": actual_source_package_matched,
        "actual_version_matched": version_match,
        "commit_binding": (
            commit_binding(actual_version, commit_shas)
            if native
            else {
                "status": "unbound" if actual_version else "unknown",
                "matched_sha": None,
            }
        ),
    }
    if report and not entry["arch"]:
        entry["arch"] = requested.get("arch")
    entry["labels"] = labels(found)
    return entry


def publication(entry: dict) -> dict:
    return {
        key: entry.get(key)
        for key in (
            "self_link",
            "source_package_name",
            "source_package_version",
            "status",
            "pocket",
            "distro_series_link",
            "date_created",
            "date_published",
        )
    }


def build_state_labels(state: str | None, summary: str | None, kind: str) -> list[str]:
    state_text = f"{state or ''} {summary or ''}".lower()
    found = set()
    terminal = set()
    if "cancelling" in state_text:
        found.add("pending")
    if "cancelled" in state_text:
        found.add("build_cancelled")
        terminal.add("build_cancelled")
    if "superseded" in state_text:
        found.add("build_superseded")
        terminal.add("build_superseded")
    if "dependency wait" in state_text or "chroot problem" in state_text:
        found.add("build_blocked")
        terminal.add("build_blocked")
    if "upload" in state_text and ("fail" in state_text or "error" in state_text):
        found.add(f"{kind}_upload_failed" if kind == "source" else "binary_build_failed")
        terminal.add(f"{kind}_upload_failed" if kind == "source" else "binary_build_failed")
    active_states = (
        "Needs building",
        "Currently building",
        "Uploading build",
        "Gathering build output",
        "Waiting",
        "Building",
        "Uploading",
        "Queued",
    )
    active = (
        state in active_states
        or "pending" in state_text
        or "cancelling" in state_text
        or any(
            phrase in state_text
            for phrase in (
                "needs building",
                "currently building",
                "uploading build",
                "gathering build output",
                "waiting",
                "building",
                "uploading",
                "queued",
            )
        )
    )
    if active:
        found.add("pending")
    failure = "fail" in state_text or "error" in state_text or state == "Failed"
    success = "success" in state_text or "succeeded" in state_text or state == "Succeeded"
    if failure and success:
        found.add("evidence_conflict")
    if active and (success or failure or terminal):
        found.add("evidence_conflict")
    if success and terminal:
        found.add("evidence_conflict")
    if failure and not terminal and f"{kind}_upload_failed" not in found:
        found.add(f"{kind}_build_failed")
    elif success and not active and not terminal:
        found.add(f"{kind}_build_succeeded")
    return labels(found)


def build_record(report: dict | None, api: dict | None, kind: str) -> dict:
    api = api or {}
    report = report or {}
    title = report.get("title") or ""
    arch = api.get("arch_tag") or (title.split("/", 1)[1] if "/" in title else None)
    state = api.get("buildstate") or report.get("result")
    summary = report.get("result_summary") or api.get("buildstate")
    return {
        "report_url": report.get("self_link"),
        "api_url": api.get("self_link") or web_to_api(report.get("url")),
        "web_url": api.get("web_link") or report.get("url"),
        "arch": arch,
        "lp_result": report.get("result"),
        "result_summary": report.get("result_summary"),
        "state": state,
        "commit_sha1": api.get("commit_sha1") or report.get("commit_sha1"),
        "source_package_version": api.get("source_package_version"),
        "version_suffix": api.get("version_suffix"),
        "series": link_name(api.get("distro_series_link") or report.get("distro_arch_series_link")),
        "pocket": api.get("pocket"),
        "build_log_url": api.get("build_log_url"),
        "upload_log_url": api.get("upload_log_url"),
        "source_publication_url": api.get("current_source_publication_link"),
        "labels": build_state_labels(state, f"{summary or ''} {report.get('result') or ''}", kind),
    }


def ppa_parts(url: str) -> tuple[str, str] | None:
    match = re.search(r"/~([^/]+)/\+archive/ubuntu/([^/]+)", urllib.parse.urlsplit(url).path)
    return (match.group(1), match.group(2)) if match else None


def fetch_ppa(client: Client, api_url: str, source_package: str | None, with_builds: bool) -> dict:
    archive = client.optional_json(api_url, "ppa")
    result = {
        "api_url": api_url,
        "web_url": (archive or {}).get("web_link"),
        "owner": None,
        "name": None,
        "source_publications": [],
        "source_publications_complete": True,
        "binary_builds": [],
        "binary_builds_complete": True,
        "labels": [],
    }
    parts = ppa_parts(api_url)
    if parts:
        result["owner"], result["name"] = parts
    if source_package:
        query = urllib.parse.urlencode({"ws.op": "getPublishedSources", "source_name": source_package})
        pubs = client.collection(api_url + "?" + query, "source_publications")
        result["source_publications"] = [publication(p) for p in pubs]
        result["source_publications_complete"] = pubs.complete
        if with_builds:
            query = urllib.parse.urlencode({"ws.op": "getBuildRecords", "source_name": source_package})
            builds = client.collection(api_url + "?" + query, "manual_binary_builds")
            result["binary_builds"] = [build_record(None, b, "binary") for b in builds]
            result["binary_builds_complete"] = builds.complete
    result["source_publications"].sort(key=lambda p: (p["source_package_version"] or "", p["self_link"] or ""))
    result["binary_builds"].sort(key=lambda b: (b["arch"] or "", b["api_url"] or ""))
    found = set()
    for build in result["binary_builds"]:
        found.update(build["labels"])
    result["labels"] = labels(found)
    return result


def provenance(kind: str, mp: dict, comment: dict | None = None) -> dict:
    comment = comment or {}
    return {
        "kind": kind,
        "id": kind if kind == "description" else f"comment:{comment.get('id')}",
        "url": comment.get("web_link") or mp.get("web_link"),
        "comment_id": comment.get("id"),
        "date_created": comment.get("date_created") or mp.get("date_created"),
        "author": link_name(comment.get("owner_link") or comment.get("author_link")),
    }


def manual_urls(mp: dict, comments: list[dict]) -> tuple[dict, dict]:
    ppas: dict[str, dict] = {}
    logs: dict[str, dict] = {}
    sources = [(provenance("description", mp), mp.get("description") or "")]
    sources.extend((provenance("comment", mp, c), c.get("content") or c.get("message_body") or "") for c in comments)
    for prov, text in sources:
        for raw_url in URL_RE.findall(text):
            url = clean_url(raw_url)
            parsed = urllib.parse.urlsplit(url)
            if parsed.hostname in ("launchpad.net", "api.launchpad.net"):
                parts = ppa_parts(url)
                if parts:
                    api_url = f"{API_ROOT}~{parts[0]}/+archive/ubuntu/{parts[1]}"
                    ppas.setdefault(api_url, {"provenance": []})["provenance"].append(prov)
            if parsed.hostname == "autopkgtest.ubuntu.com" and parsed.path.startswith("/results/"):
                if parsed.path.endswith("/artifacts.tar.gz"):
                    url = url[: -len("artifacts.tar.gz")] + "log.gz"
                if not parsed.path.endswith(("/log.gz", "/log")):
                    continue
                logs.setdefault(url, {"provenance": []})["provenance"].append(prov)
    return ppas, logs


def placeholder(kind: str, arch: str) -> dict:
    if kind == "binary":
        return {"arch": arch, "reported": False, "labels": ["not_reported"]}
    return {
        "arch": arch,
        "lp_result": None,
        "exitcode": None,
        "requested": {},
        "actual_testpkg": None,
        "installed_binary_versions": {},
        "test_outcomes": [],
        "log_url": None,
        "artifact_url": None,
        "labels": ["not_reported"],
    }


def process_native_run(
    client: Client,
    validation_id: str,
    reports: list[dict],
    source_package: str | None,
    commit_sha: str,
    reports_complete: bool = True,
) -> dict:
    reports = [r for r in reports if r.get("group_name") == "package-validation"]
    archive_reports = [r for r in reports if r.get("title") == "archive"]
    source_reports = [r for r in reports if r.get("title") == "source-build"]
    binary_reports = [r for r in reports if (r.get("title") or "").startswith("binary-build/")]
    test_reports = [r for r in reports if (r.get("title") or "").startswith("autopkgtest:")]
    run = {
        "validation_id": validation_id,
        "commit_sha1": commit_sha,
        "reports_complete": reports_complete,
        "ppa": None,
        "expected_source_versions": [],
        "source_build": None,
        "source_publications": [],
        "binary_builds": [],
        "autopkgtests": [],
        "missing_stages": [],
        "check_counts": {
            "source_build": len(source_reports),
            "binary_build": len(binary_reports),
            "autopkgtest": len(test_reports),
            "total": len(source_reports) + len(binary_reports) + len(test_reports),
        },
        "labels": [],
    }
    ppa = None
    if archive_reports:
        archive_url = web_to_api(archive_reports[0].get("url"))
        if archive_url:
            ppa = fetch_ppa(client, archive_url, source_package, with_builds=False)
            run["ppa"] = ppa
    if source_reports:
        report = source_reports[-1]
        api = client.optional_json(web_to_api(report.get("url")), "native_source_git_build")
        run["source_build"] = build_record(report, api, "source")
    source_publications = list((ppa or {}).get("source_publications") or [])
    for report in sorted(binary_reports, key=lambda r: (r.get("title") or "", r.get("self_link") or "")):
        api = client.optional_json(web_to_api(report.get("url")), "native_binary_build")
        build = build_record(report, api, "binary")
        run["binary_builds"].append(build)
        if api and api.get("current_source_publication_link") and not source_publications:
            pub = client.optional_json(api["current_source_publication_link"], "native_source_publication")
            if pub:
                source_publications.append(publication(pub))
    suffix = (run["source_build"] or {}).get("version_suffix")
    if run["source_build"]:
        run["source_build"]["native_suffix_valid"] = (
            native_suffix_valid("0" + suffix, commit_sha) if suffix else None
        )
    if suffix:
        # A native PPA can contain superseded uploads. Only the git build's
        # suffix identifies this validation run; older publications are not
        # evidence for the current commit.
        source_publications = [
            p for p in source_publications if (p.get("source_package_version") or "").endswith(suffix)
        ]
    elif source_publications:
        # If the helper build fetch failed, the native git fragment is the
        # remaining safe publication filter; never fall back to every upload.
        source_publications = [
            p for p in source_publications if git_fragment_match(p.get("source_package_version"), commit_sha)
        ]
    unique_pubs = {p.get("self_link"): p for p in source_publications}
    run["source_publications"] = sorted(unique_pubs.values(), key=lambda p: p["self_link"] or "")
    if ppa:
        ppa["source_publications"] = run["source_publications"]
    candidate_trigger_versions = sorted(
        {
            trigger.partition("/")[2]
            for report in test_reports
            for trigger in request_details(report)[0].get("triggers", [])
            if trigger.partition("/")[1] and trigger.partition("/")[0] == source_package
        }
    )
    expected = sorted({p["source_package_version"] for p in run["source_publications"] if p.get("source_package_version")})
    expected_complete = (ppa or {}).get("source_publications_complete", True)
    if not expected:
        expected = list(candidate_trigger_versions)
    run["expected_source_versions"] = expected
    run["expected_source_versions_complete"] = expected_complete
    for report in sorted(test_reports, key=lambda r: (r.get("title") or "", r.get("self_link") or "")):
        requested, matched, _ = request_details(report)
        log_url, listing_marker = native_autopkgtest_log_url(report, requested, matched)
        artifact_url = urllib.parse.urljoin(log_url, "artifacts.tar.gz") if log_url else None
        stage = "native_autopkgtest_log:" + (requested.get("arch") or report.get("title") or "unknown")
        log_text = client.optional_text(log_url, stage) if log_url else None
        artifact_raw = client.optional_bytes(artifact_url, stage + ":artifacts") if log_url else None
        artifacts = None
        if artifact_raw is not None:
            try:
                artifacts = parse_artifacts(artifact_raw)
            except FetchError as exc:
                client.error(stage + ":artifacts", artifact_url, exc)
        entry = make_autopkgtest(
            report=report,
            log_url=log_url,
            log_text=log_text,
            artifacts=artifacts,
            artifact_url=artifact_url,
            artifact_attempted=bool(log_url),
            source_package=source_package,
            expected_versions=expected,
            expected_versions_complete=expected_complete,
            commit_shas=[commit_sha],
            native=True,
        )
        entry["arch"] = requested.get("arch") or entry["arch"]
        entry["series"] = requested.get("release") or entry["series"]
        entry["listing_marker"] = listing_marker
        run["autopkgtests"].append(entry)
    if not expected:
        expected = sorted(
            {
                trigger.partition("/")[2]
                for test in run["autopkgtests"]
                for trigger in (test.get("requested") or {}).get("triggers", [])
                if trigger.partition("/")[1] and trigger.partition("/")[0] == source_package
            }
        )
        run["expected_source_versions"] = expected
    for test in run["autopkgtests"]:
        test["expected_source_versions"] = test.get("expected_source_versions") or expected
        test["expected_source_versions_complete"] = expected_complete
        inventory = test.get("observed_installed_packages") or test.get("installed_binary_versions") or {}
        test["installed_binary_versions"] = relevant_installed(
            inventory,
            list(inventory),
            source_package,
            (test.get("actual_testpkg") or {}).get("source_package"),
            expected,
            "\n".join(test.get("package_log_lines") or []),
        )
        actual_version = (test.get("actual_testpkg") or {}).get("version")
        if actual_version and expected and expected_complete:
            matched = actual_version in expected
            test["actual_version_matched"] = matched
            if not matched:
                test["labels"] = labels([*test.get("labels", []), "wrong_or_mixed_version"])
        if expected and expected_complete:
            for version in (test.get("installed_binary_versions") or {}).values():
                if version not in expected:
                    test["coherent_version_conflict"] = True
                    test["labels"] = labels([*test.get("labels", []), "wrong_or_mixed_version"])
        for version in (test.get("installed_binary_versions") or {}).values():
            if native_suffix_valid(version, commit_sha) is False:
                test["coherent_version_conflict"] = True
                test["labels"] = labels([*test.get("labels", []), "wrong_or_mixed_version"])
        for trigger in (test.get("requested") or {}).get("triggers", []):
            package, separator, version = trigger.partition("/")
            if (
                separator
                and package == source_package
                and native_suffix_valid(version, commit_sha) is False
            ):
                test["coherent_version_conflict"] = True
                test["labels"] = labels([*test.get("labels", []), "wrong_or_mixed_version"])
    expected_set = set(expected)
    trigger_set = {
        trigger.partition("/")[2]
        for test in run["autopkgtests"]
        for trigger in (test.get("requested") or {}).get("triggers", [])
        if trigger.partition("/")[1] and trigger.partition("/")[0] == source_package
    }
    actual_set = {
        test["actual_testpkg"]["version"]
        for test in run["autopkgtests"]
        if (test.get("actual_testpkg") or {}).get("version")
    }
    binary_set = {
        build["source_package_version"]
        for build in run["binary_builds"]
        if build.get("source_package_version")
    }
    installed_set = {
        version
        for test in run["autopkgtests"]
        for version in (test.get("installed_binary_versions") or {}).values()
    }
    run_version_conflict = any(
        len(versions) > 1
        for versions in (expected_set, trigger_set, actual_set, binary_set, installed_set)
    )
    if expected_set and expected_complete:
        run_version_conflict = run_version_conflict or any(
            version not in expected_set for version in actual_set | binary_set | installed_set
        )
    if trigger_set:
        run_version_conflict = run_version_conflict or any(
            version not in trigger_set for version in actual_set | binary_set | installed_set
        )
    if expected_set and expected_complete and trigger_set and expected_set != trigger_set:
        run_version_conflict = True
    if actual_set and binary_set and actual_set != binary_set:
        run_version_conflict = True
    if installed_set and (actual_set or binary_set) and installed_set != (actual_set or binary_set):
        run_version_conflict = True
    if any(
        native_suffix_valid(version, commit_sha) is False
        for version in expected_set | trigger_set | actual_set | binary_set | installed_set
    ):
        run_version_conflict = True
    if (run["source_build"] or {}).get("native_suffix_valid") is False:
        run_version_conflict = True
    run["coherent_version_conflict"] = run_version_conflict
    source_labels = set((run["source_build"] or {}).get("labels") or [])
    arches = sorted({b["arch"] for b in run["binary_builds"] if b.get("arch")} | {t["arch"] for t in run["autopkgtests"] if t.get("arch")})
    if "source_build_succeeded" in source_labels and reports_complete:
        binary_arches = {b["arch"] for b in run["binary_builds"]}
        test_arches = {t["arch"] for t in run["autopkgtests"]}
        for arch in arches:
            if arch not in binary_arches:
                run["binary_builds"].append(placeholder("binary", arch))
            if arch not in test_arches:
                run["autopkgtests"].append(placeholder("autopkgtest", arch))
    if not run["source_build"]:
        run["missing_stages"].append("source_build")
    if not run["binary_builds"]:
        run["missing_stages"].append("binary_build")
    if not run["autopkgtests"]:
        run["missing_stages"].append("autopkgtest")
    found = set(source_labels)
    if run_version_conflict:
        found.add("wrong_or_mixed_version")
    if not reports_complete:
        found.add("validation_unavailable")
    if run["missing_stages"] and reports_complete:
        found.add("not_reported")
    for item in [*run["binary_builds"], *run["autopkgtests"]]:
        found.update(item.get("labels") or [])
    if expected and any(native_suffix_valid(v, commit_sha) is False for v in expected):
        found.add("wrong_or_mixed_version")
    if suffix and native_suffix_valid("0" + suffix, commit_sha) is False:
        found.add("wrong_or_mixed_version")
    run["labels"] = labels(found)
    return run


def process_manual(
    client: Client,
    mp: dict,
    comments: list[dict],
    source_package: str | None,
    commit_shas: list[str | None],
    candidate_versions: list[str] | None = None,
    candidate_versions_complete: bool = True,
    comments_complete: bool = True,
) -> dict:
    ppa_urls, log_urls = manual_urls(mp, comments)
    discovery_complete = (
        comments_complete
        and len(ppa_urls) <= MAX_MANUAL_PPAS
        and len(log_urls) <= MAX_MANUAL_LOGS
    )
    ppas = []
    for api_url in sorted(ppa_urls)[:MAX_MANUAL_PPAS]:
        ppa = fetch_ppa(client, api_url, source_package, with_builds=True)
        ppa["provenance"] = ppa_urls[api_url]["provenance"]
        versions = [p.get("source_package_version") for p in ppa["source_publications"]]
        for pub in ppa["source_publications"]:
            pub["commit_binding"] = {"status": "unbound", "matched_sha": None}
        for build in ppa["binary_builds"]:
            version = build.get("source_package_version")
            build["commit_binding"] = {"status": "unbound", "matched_sha": None}
            build["ppa_version_matched"] = (
                version in versions
                if version and versions and ppa["source_publications_complete"]
                else None
            )
        ppa["commit_binding"] = {"status": "unbound" if versions else "unknown", "matched_sha": None}
        ppas.append(ppa)
    tests = []
    for log_url in sorted(log_urls)[:MAX_MANUAL_LOGS]:
        log_text = client.optional_text(log_url, "manual_autopkgtest_log")
        parsed = parse_log(log_text or "")
        refs = parsed["ppa_references"]
        matching_ppas = [
            ppa for ppa in ppas if f"{ppa['owner']}/{ppa['name']}" in refs
        ]
        association_ambiguous = len(refs) > 1
        associated = (
            matching_ppas[0]
            if len(matching_ppas) == 1 and not association_ambiguous
            else None
        )
        if associated is None and not association_ambiguous and not refs and log_text is not None:
            prov_ids = {p["id"] for p in log_urls[log_url]["provenance"]}
            candidates = [p for p in ppas if any(q["id"] in prov_ids for q in p["provenance"])]
            if len(candidates) == 1:
                associated = candidates[0]
            elif len(candidates) > 1:
                association_ambiguous = True
        expected = sorted({p["source_package_version"] for p in (associated or {}).get("source_publications", []) if p.get("source_package_version")})
        expected_complete = (
            (associated or {}).get("source_publications_complete", True)
            if associated is not None
            else candidate_versions_complete
        )
        if associated is None and not association_ambiguous and not refs and log_text is not None:
            expected = sorted(candidate_versions or [])
        if not discovery_complete or log_text is None:
            association_ambiguous = True
            associated = None
            expected = []
            expected_complete = False
        artifact_url = urllib.parse.urljoin(log_url, "artifacts.tar.gz")
        artifact_raw = client.optional_bytes(artifact_url, "manual_autopkgtest_artifacts")
        artifacts = None
        if artifact_raw is not None:
            try:
                artifacts = parse_artifacts(artifact_raw)
            except FetchError as exc:
                client.error("manual_autopkgtest_artifacts", artifact_url, exc)
        entry = make_autopkgtest(
            report=None,
            log_url=log_url,
            log_text=log_text,
            artifacts=artifacts,
            artifact_url=artifact_url,
            artifact_attempted=True,
            source_package=source_package,
            expected_versions=expected,
            expected_versions_complete=expected_complete,
            commit_shas=commit_shas,
            native=False,
        )
        match = re.search(r"/results/autopkgtest-[^/]+/[^/]+/([^/]+)/", urllib.parse.urlsplit(log_url).path)
        entry["arch"] = match.group(1) if match else None
        entry["series"] = urllib.parse.urlsplit(log_url).path.split("/")[3] if len(urllib.parse.urlsplit(log_url).path.split("/")) > 3 else None
        entry["provenance"] = log_urls[log_url]["provenance"]
        entry["ppa"] = (associated or {}).get("web_url") or (associated or {}).get("api_url")
        entry["association_ambiguous"] = association_ambiguous
        entry["discovery_complete"] = discovery_complete
        entry["ppa_matched"] = (
            None
            if association_ambiguous or associated is None
            else (
                f"{associated['owner']}/{associated['name']}" in refs
                if refs
                else True
            )
        )
        entry["version_ppa_matched"] = bool(
            entry["ppa_matched"]
            and entry["actual_version_matched"]
            and entry["actual_source_package_matched"] is True
            and not entry["coherent_version_conflict"]
        )
        tests.append(entry)
    if len(ppa_urls) > MAX_MANUAL_PPAS:
        client.error("manual_discovery", mp.get("web_link"), FetchError(f"only first {MAX_MANUAL_PPAS} manual PPAs collected"))
    if len(log_urls) > MAX_MANUAL_LOGS:
        client.error("manual_discovery", mp.get("web_link"), FetchError(f"only first {MAX_MANUAL_LOGS} manual logs collected"))
    return {"ppas": ppas, "autopkgtests": tests, "complete": discovery_complete}


def resolve_ref(client: Client, repo: str | None, path: str | None, stage: str) -> str | None:
    if not repo or not path:
        return None
    query = urllib.parse.urlencode({"ws.op": "getRefByPath", "path": path})
    ref = client.optional_json(repo + "?" + query, stage)
    return (ref or {}).get("commit_sha1")


def revision_side(path, initial, final, preview_sha) -> dict:
    current_initial = preview_sha == initial if preview_sha and initial else None
    current_final = preview_sha == final if preview_sha and final else None
    changed = initial != final if initial and final else None
    found = []
    if current_initial is False or current_final is False or changed:
        found.append("stale")
    if preview_sha is None or initial is None or final is None:
        found.append("preview_unavailable")
    return {
        "path": path,
        "initial_head_sha": initial,
        "final_head_sha": final,
        "preview_sha": preview_sha,
        "preview_current_initial": current_initial,
        "preview_current_final": current_final,
        "changed_during_collection": changed,
        "labels": labels(found),
    }


def collect(mp_url: str, client: Client, observed_at: str | None = None) -> dict:
    api_url = to_api_url(mp_url)
    mp = client.json(api_url)
    if not isinstance(mp, dict):
        raise FetchError("merge proposal response is not an object")
    source_repo = mp.get("source_git_repository_link")
    target_repo = mp.get("target_git_repository_link")
    if not source_repo or not mp.get("source_git_path"):
        raise ValueError("only git-backed merge proposals are supported")
    source_package = source_name_from_repo(source_repo)
    preview_data = client.optional_json(mp.get("preview_diff_link"), "preview_diff")
    preview_available = bool(preview_data)
    preview = preview_data or {}
    initial_source = resolve_ref(client, source_repo, mp.get("source_git_path"), "source_head")
    initial_target = resolve_ref(client, target_repo, mp.get("target_git_path"), "target_head")
    comments = client.collection(mp.get("all_comments_collection_link"), "comments")
    reports = CollectionResult([], bool(initial_source))
    if initial_source:
        query = urllib.parse.urlencode({"ws.op": "getStatusReports", "commit_sha1": initial_source})
        reports = client.collection(source_repo + "?" + query, "native_status_reports")
    native_reports_complete = reports.complete
    reports = [r for r in reports if r.get("commit_sha1") == initial_source]
    groups: dict[str, list[dict]] = {}
    for report in reports:
        if report.get("group_name") != "package-validation":
            continue
        validation_id = (report.get("properties") or {}).get("validation_id")
        if validation_id is None:
            native_reports_complete = False
            client.error("native_status_reports", report.get("self_link"), FetchError("package-validation report has no validation_id"))
            continue
        groups.setdefault(str(validation_id), []).append(report)
    native_runs = [
        process_native_run(
            client,
            key,
            groups[key],
            source_package,
            initial_source,
            reports_complete=native_reports_complete,
        )
        for key in sorted(groups, key=lambda x: (not x.isdigit(), int(x) if x.isdigit() else x))
    ]
    native_versions = sorted({version for run in native_runs for version in run["expected_source_versions"]})
    manual = process_manual(
        client,
        mp,
        comments,
        source_package,
        [initial_source, preview.get("source_revision_id")],
        candidate_versions=native_versions,
        candidate_versions_complete=native_reports_complete and all(
            run.get("expected_source_versions_complete", True) for run in native_runs
        ),
        comments_complete=comments.complete,
    )
    final_source = resolve_ref(client, source_repo, mp.get("source_git_path"), "source_head_recheck")
    final_target = resolve_ref(client, target_repo, mp.get("target_git_path"), "target_head_recheck")
    source_side = revision_side(mp.get("source_git_path"), initial_source, final_source, preview.get("source_revision_id"))
    target_side = revision_side(mp.get("target_git_path"), initial_target, final_target, preview.get("target_revision_id"))
    preview_stale = (
        bool(preview.get("stale"))
        or source_side["preview_current_initial"] is False
        or target_side["preview_current_initial"] is False
        or source_side["preview_current_final"] is False
        or target_side["preview_current_final"] is False
        or bool(source_side["changed_during_collection"])
        or bool(target_side["changed_during_collection"])
    )
    native_labels_set = set()
    for run in native_runs:
        native_labels_set.update(run["labels"])
        if source_side["changed_during_collection"]:
            run["head_changed_during_collection"] = True
            run["labels"] = labels([*run["labels"], "stale"])
            native_labels_set.add("stale")
    if not native_runs:
        if source_side["changed_during_collection"]:
            native_labels_set.update(["stale", "validation_unavailable"])
        else:
            native_labels_set.add("not_reported" if native_reports_complete else "validation_unavailable")
    preview_comparable = bool(
        preview_available
        and initial_source
        and final_source
        and initial_target
        and final_target
        and preview.get("source_revision_id")
        and preview.get("target_revision_id")
    )
    preview_labels = labels(
        (["stale"] if preview_stale else [])
        + ([] if preview_comparable else ["preview_unavailable"])
    )
    return {
        "schema_version": 1,
        "candidate": {
            "id": mp.get("web_link", "").rstrip("/").rsplit("/", 1)[-1],
            "web_url": mp.get("web_link"),
            "api_url": mp.get("self_link") or api_url,
            "queue_status": mp.get("queue_status"),
            "source_package": source_package,
            "source_repository": source_repo,
            "target_repository": target_repo,
        },
        "observed_at": observed_at or dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds").replace("+00:00", "Z"),
        "revisions": {
            "preview_url": preview.get("self_link") or mp.get("preview_diff_link"),
            "preview_launchpad_stale": preview.get("stale"),
            "preview_labels": preview_labels,
            "source": source_side,
            "target": target_side,
        },
        "native_labels": labels(native_labels_set),
        "native_reports_complete": native_reports_complete,
        "native_runs": native_runs,
        "manual_evidence": manual,
        "collection_errors": client.errors,
    }


def print_item_labels(item: dict) -> str:
    return ",".join(item.get("labels") or []) or "unclassified"


def print_test(test: dict, prefix: str = "    ") -> None:
    print(f"{prefix}{test.get('arch') or '?'}: LP={test.get('lp_result') or '-'} exit={test.get('exitcode') if test.get('exitcode') is not None else '?'} [{print_item_labels(test)}]")
    requested = test.get("requested") or {}
    for trigger in requested.get("triggers", []):
        print(f"{prefix}  requested trigger: {trigger}")
    actual = test.get("actual_testpkg")
    if actual:
        print(f"{prefix}  actual testpkg: {actual.get('source_package')} {actual.get('version')}")
    for name, version in (test.get("installed_binary_versions") or {}).items():
        print(f"{prefix}  installed: {name} {version}")
    for outcome in test.get("test_outcomes") or []:
        detail = f" ({outcome['detail']})" if outcome.get("detail") else ""
        print(f"{prefix}  test: {outcome['test']} {outcome['result']}{detail}")
    for error in test.get("setup_errors") or []:
        print(f"{prefix}  setup/log error: {error}")
    if test.get("exitcode_error"):
        print(f"{prefix}  artifact exitcode error: {test['exitcode_error']}")
    if test.get("log_url"):
        print(f"{prefix}  log: {test['log_url']}")
    if test.get("artifact_url"):
        print(f"{prefix}  artifacts: {test['artifact_url']}")


def print_text(report: dict) -> None:
    candidate = report["candidate"]
    print(f"Candidate: {candidate['web_url']} ({candidate.get('source_package') or 'unknown source'})")
    print(f"Observed: {report['observed_at']}")
    print(f"Queue status: {candidate.get('queue_status')}")
    revisions = report["revisions"]
    print(f"Preview: {revisions['preview_url']} LP-stale={revisions['preview_launchpad_stale']} [{','.join(revisions['preview_labels']) or 'current'}]")
    for side in ("source", "target"):
        value = revisions[side]
        print(f"{side.title()}: {value['path']}")
        print(f"  head: {value['initial_head_sha']} -> {value['final_head_sha']}")
        print(f"  preview: {value['preview_sha']} current(initial/final)={value['preview_current_initial']}/{value['preview_current_final']} [{print_item_labels(value)}]")
    print("\nNative package-validation (archive sentinel excluded from check counts):")
    print(f"Labels: {','.join(report['native_labels'])}")
    if not report["native_reports_complete"]:
        print("  Native status collection incomplete: unseen reports are validation_unavailable")
    if not report["native_runs"]:
        if report["revisions"]["source"]["changed_during_collection"]:
            print("  (source head changed; current-head validation is stale/unknown)")
        elif report["native_reports_complete"]:
            print("  (no current-head package-validation reports)")
        else:
            print("  (native status collection incomplete; validation_unavailable)")
    for run in report["native_runs"]:
        print(f"  Validation {run['validation_id']} commit {run['commit_sha1']} checks={run['check_counts']} [{print_item_labels(run)}]")
        ppa = run.get("ppa")
        if ppa:
            print(f"    PPA: {ppa.get('web_url') or ppa['api_url']}")
        for pub in run["source_publications"]:
            print(f"    Source publication: {pub['source_package_name']} {pub['source_package_version']} series={link_name(pub.get('distro_series_link'))} pocket={pub.get('pocket')} status={pub.get('status')}")
        source = run.get("source_build")
        if source:
            print(f"    Source build: {source.get('state')} / {source.get('result_summary')} series={source.get('series')} pocket={source.get('pocket')} [{print_item_labels(source)}]")
            print(f"      build log: {source.get('build_log_url')}")
            print(f"      upload log: {source.get('upload_log_url')}")
        for build in run["binary_builds"]:
            print(f"    Binary {build.get('arch')}: {build.get('state', 'not reported')} / {build.get('result_summary')} version={build.get('source_package_version')} series={build.get('series')} pocket={build.get('pocket')} [{print_item_labels(build)}]")
            if build.get("build_log_url"):
                print(f"      build log: {build['build_log_url']}")
            if build.get("upload_log_url"):
                print(f"      upload log: {build['upload_log_url']}")
        for test in run["autopkgtests"]:
            print_test(test)
        if run["missing_stages"]:
            state = "not_reported, not pending" if run["reports_complete"] else "validation_unavailable"
            print(f"    Missing stages: {', '.join(run['missing_stages'])} ({state})")
    print("\nManual evidence (PPA/version match does not bind a commit):")
    manual = report["manual_evidence"]
    if not manual["ppas"] and not manual["autopkgtests"]:
        if manual["complete"]:
            print("  (none discovered)")
        else:
            print("  (inventory incomplete; absence and associations are unknown)")
    if not manual["complete"]:
        print("  Manual discovery incomplete: associations and negative matches are unavailable")
    for ppa in manual["ppas"]:
        print(f"  PPA: {ppa.get('web_url') or ppa['api_url']} commit={ppa['commit_binding']['status']} [{print_item_labels(ppa)}]")
        for pub in ppa["source_publications"]:
            print(f"    Source publication: {pub['source_package_name']} {pub['source_package_version']} series={link_name(pub.get('distro_series_link'))} pocket={pub.get('pocket')}")
        for build in ppa["binary_builds"]:
            print(f"    Binary {build.get('arch')}: {build.get('state')} version={build.get('source_package_version')} commit={build.get('commit_binding', {}).get('status')} [{print_item_labels(build)}] log={build.get('build_log_url')}")
        for prov in ppa["provenance"]:
            print(f"    Provenance: {prov['id']} {prov['url']}")
    for test in manual["autopkgtests"]:
        print(f"  Manual autopkgtest: {test['log_url']}")
        print(f"    PPA matched={test['ppa_matched']} actual version matched={test['actual_version_matched']} version/PPA matched={test['version_ppa_matched']} commit={test['commit_binding']['status']}")
        for prov in test["provenance"]:
            print(f"    Provenance: {prov['id']} {prov['url']}")
        print_test(test)
    print("\nCollection errors (helper fetches; not candidate validation failures):")
    if not report["collection_errors"]:
        print("  (none)")
    for error in report["collection_errors"]:
        print(f"  {error['stage']}: {error['error']} ({error.get('url')})")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mp_url", help="public Launchpad git MP web or devel API URL")
    parser.add_argument("--json", action="store_true", help="emit the complete JSON report")
    args = parser.parse_args(argv)
    client = Client()
    try:
        report = collect(args.mp_url, client)
    except (ValueError, FetchError, urllib.error.URLError) as exc:
        parser.exit(2, f"error: {exc}\n")
    if args.json:
        print(json.dumps(report, indent=2, sort_keys=True))
    else:
        print_text(report)
    return 0


if __name__ == "__main__":
    sys.exit(main())
