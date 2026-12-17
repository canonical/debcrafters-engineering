# Britney's proposed-migration data

Base URL: `https://ubuntu-archive-team.ubuntu.com/proposed-migration/`. The
devel series' files also appear at the top level.

| File | Size (tenacious, 2026-12) | Use |
|---|---|---|
| `update_excuses_by_team.yaml` | ~47 MB | team → items; each item embeds the full excuse entry. **The input for team triage.** |
| `<series>/update_excuses.yaml.xz` | ~5 MB xz, ~95 MB plain | every excuse in the series |
| `<series>/update_excuses.html` | ~19 MB | the rendered page (link it, don't parse it) |
| `<series>/excuse-bugs.txt` | ~5 KB | `package bugid timestamp` triples |
| `update_output.txt` | ~1 MB | human-readable dump; single lines exceed 25k chars. Do not grep broadly. |
| `update_excuses.csv` | small | queue statistics over time, NOT per package |

## Parsing

- The YAML is written with `yaml.dump`. It contains Python tags such as
  `!!python/object/apply:collections.defaultdict`, so `yaml.safe_load` refuses
  it. Register narrow constructors that turn those into plain dicts. Never use
  the unsafe loader.
- Use libyaml's C loader (`yaml.CSafeLoader` as the base). It parses the
  by-team file in ~3 s and the full series file in ~8 s. The pure-Python
  loader takes minutes, which is why older tooling streamed and sliced the
  file. That is unnecessary.

## Structure

The by-team file maps team name to a list of items:
- `kind: package-in-proposed`: one of the team's packages is in -proposed. Use `data`.
- `kind: regressing-other`: a team package's tests regress another upload.
  It is the other direction; count it, don't triage it.

Each item has:
- `package_in_proposed`, `age`;
- `componentmismatch: ["x/amd64 in main cannot depend on y in universe"]`;
- `waiting: ["pkg/ver: arches"]`;
- `data`: the excuse entry.

Excuse entry (`data`), the structured fields to use:

| Field | Meaning |
|---|---|
| `source`, `old-version`, `new-version`, `maintainer` | identity |
| `migration-policy-verdict` | `PASS`, `REJECTED_PERMANENTLY`, `REJECTED_TEMPORARILY`, `REJECTED_CANNOT_DETERMINE_IF_PERMANENT`, `REJECTED_BLOCKED_BY_ANOTHER_ITEM`, `REJECTED_WAITING_FOR_ANOTHER_ITEM` |
| `reason` | e.g. `autopkgtest`, `missingbuild`, `depends`, `no-binaries` |
| `policy_info.age.current-age` | age in days (float). Authoritative; the `N days old` excuse line is a rounded echo. |
| `policy_info.autopkgtest` | `{"<pkg>/<tested version>": {"<arch>": [STATE, log_url, history_url, ...]}}`, plus a `verdict` key. `<tested version>` may be `unknown`. |
| `policy_info.update-excuse` | `{"verdict": ..., "<bug id>": <timestamp>}`: the update-excuse bugs Britney knows about |
| `missing-builds` | `{on-architectures: [...], on-unimportant-architectures: [...]}` |
| `dependencies` | `{blocked-by: [...], migrate-after: [...]}` |
| `excuses` | HTML lines. Only the `Issues preventing migration:` … `Additional info:` window is the blocker list. Still needed for `Impossible Depends:` and `has no binaries`. |

Autopkgtest states:
- **`REGRESSION`**: blocks the migration. The ♻ badge in the HTML is Britney's
  retry link, not a separate state. In the YAML it is the fifth element of the
  result list (`[STATE, log, history, ?, request.cgi URL]`); its `trigger`
  parameters are the trigger set Britney would retry with.
- **Not blocking:** `PASS`, `NEUTRAL`, `ALWAYSFAIL`, `OLD_PASS`,
  `OLD_NEUTRAL`, `IGNORE-FAIL`.
- **Still waiting:** `RUNNING`, `RUNNING-ALWAYSFAIL` and `RUNNING-REFERENCE`.

Big entries: systemd and sphinx carry thousands of results. Carry only the
non-passing ones per result and count the rest.

## autopkgtest.ubuntu.com

- **History:** `https://autopkgtest.ubuntu.com/packages/<prefix>/<pkg>/<series>/<arch>`,
  where `<prefix>` is `lib?` for `lib*` packages and the first letter
  otherwise.
  - It is a table of runs, newest first: version, triggers, env, date,
    duration, requester, result, then links.
  - The links cell holds an HTML comment with a duplicate of the log links;
    strip comments before parsing.
  - The trigger set is key evidence. A failure whose triggers include other
    packages may not be about this upload.
- **Logs:** `.../results/autopkgtest-<series>/<series>/<arch>/<prefix>/<pkg>/<run id>@/log.gz`.
- **Access:** the site answers automated clients it does not recognise with
  HTTP 429 and a JavaScript cookie challenge. Get automated access agreed with
  its operators. Do not work around the challenge.
