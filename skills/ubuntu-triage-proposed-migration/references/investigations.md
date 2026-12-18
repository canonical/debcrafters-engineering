# Investigations (run unattended by the orchestrator)

`proposed_migration.py assess` asks for an investigation when the scripts
cannot decide something themselves. The orchestrator runs each request once,
as a headless agent run, and feeds the answer back into `assess` as evidence.
This file is the agent's whole brief.

You are running unattended: nobody will answer questions. Do not take any
action in Launchpad or the archive, do not retry or trigger tests, and do not
write anywhere but the result file.

## Input

`request.json` in the inputs directory is an `InvestigationRequest` (see the
data model in `scripts/proposed_migration.py`):

| Field | Meaning |
|---|---|
| `kind` | `failure-line` or `blocker` |
| `source`, `version`, `series` | the upload in -proposed |
| `package`, `arch`, `log_url` | `failure-line`: whose test log to read |
| `lines` | `blocker`: what Britney says about the upload |

## Output

Write one JSON object, an `Investigation`, to the result path you were given:

```json
{"found": true, "summary": "...", "failing": ["..."], "excerpt": ["..."], "infra": false, "sources": ["..."]}
```

- `found`: false if you could not work it out. Saying so is a good answer;
  guessing is not.
- `summary`: one sentence of facts. It goes in the triage report, marked as
  your reading. It is never put in a bug.
- Leave out `verified`, `error` and `run`: the orchestrator sets them.

## `failure-line`: a log with no recognisable failure line

The test run failed, but the parser found no failing test in the summary block
and no error line. Find out why the run failed.

1. Fetch the log: `curl -sSL "$log_url" | zcat -f > log.txt` (in your home
   directory, not the result directory). Read it with `grep -n` and line
   ranges; logs are long.
2. Read it as described under "Reading an autopkgtest log" in `SKILL.md`. Look
   at the end of each test's output, at what ran last before the run stopped,
   and at any `autopkgtest [..]: ERROR`, `badpkg`, timeout or kill messages.
3. Answer:
   - `excerpt`: 3 to 15 consecutive lines of the log that show the failure,
     copied **verbatim**: the whole line, including any timestamp prefix, with
     nothing removed, shortened or added. The orchestrator checks every line
     against the log and discards the whole answer if one is not there.
   - `failing`: the failing test names exactly as the log spells them, or `[]`.
     They are checked against the log too.
   - `infra`: true only if the log shows the testbed failed rather than the
     test (the testbed could not be set up, upgraded or reached; the disk
     filled; the run was killed by the infrastructure). A test that times out
     or crashes is a test failure, not infra.
   - `sources`: `[log_url]`.

A verified excerpt replaces the parser's quote in the bug draft; a verified
`infra` answer stops the draft. Nothing you answer creates a bug.

## `blocker`: a blocker the scripts do not recognise

Britney rejects the upload, but none of the scripts' rules match what it
says. Find out what holds the upload back.

1. Read `lines`. Then read the excuse for `source` in
   `https://ubuntu-archive-team.ubuntu.com/proposed-migration/<series>/update_excuses.yaml.xz`
   (see `references/excuses-data.md`; it is large, so stream it through `xz -dc`
   and stop at the entry you need) and anything it links to.
2. Answer with `summary` (what blocks it, and what would clear it if the data
   says so) and `sources` (the URLs you read). Leave `excerpt`, `failing` and
   `infra` empty.

The answer only goes in the report, as your reading, for a person to check.
