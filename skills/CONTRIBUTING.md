
## Why a common structure matters

A skill is, at its core, free-text Markdown: the agent reads whatever is in
`SKILL.md` and there is no schema beyond the frontmatter. That flexibility
does not mean anything goes. Following a common structure and shared best
practices is needed because:

- **Agents behave more predictably.** Skills that consistently expose a role,
  prerequisites, a numbered workflow and a defined output are followed more
  reliably than ad-hoc prose, and produce comparable results across models.
- **Discovery depends on it.** The agent decides whether to load a skill from
  its `name` and `description` alone; consistent naming and well-written
  descriptions are what make the right skill trigger at the right time.
- **Context is limited.** A shared layout (`SKILL.md` + `scripts/` +
  `references/` + `assets/`) enables progressive disclosure, so the agent
  only loads what a given step needs.
- **Humans review and maintain them.** A familiar structure makes skills
  quicker to review and ease the team collaboration on the same skill.

The sections below describe that structure and the best practices every skill in
this repository is expected to follow.

## Skill folder structure

Every skill lives in its own folder named after the skill and the folder
should adopt the following structure:

```text
<skill-name>/
├── SKILL.md          # Required: frontmatter + instructions for the agent
├── scripts/          # Optional: executable helpers the agent runs
│   └── check_something.py
├── references/       # Optional: detailed docs loaded only when needed
│   └── policy-spec.md
└── assets/           # Optional: templates and static files used in outputs
    └── report-template.md
```

Only `SKILL.md` is mandatory, but we recommend creating all three optional
directories in every skill, even if some stay empty. A uniform layout makes
skills easier to navigate and set a framework for contributors.

NOTE: Git does not track empty directories, so add an empty `.gitkeep`
file to any directory that has no content yet.

### `SKILL.md`

The entry point. It starts with YAML frontmatter followed by Markdown
instructions:

```markdown
---
name: ubuntu-review-sru
description: Review an Ubuntu Stable Release Update (SRU) and produce a report
  with a recommendation. Use when asked to review an SRU upload, a Launchpad
  SRU bug, or a package in the -proposed unapproved queue.
---

# Ubuntu SRU Review

## Persona & Role
...
## Prerequisites
...
## Workflow
1. ...
## Output
...
```

- `name` (required): lowercase letters, digits and hyphens; must match the
  folder name.
- `description` (required): what the skill does **and when to use it**. This
  is the only text the agent sees before deciding to load the skill.
- TBD: `license`.
- TBD: `version`

### `scripts/`

Executable code for steps that must be deterministic, repetitive or error-prone when done by hand: parsing, validation, data aggregation. The agent runs these scripts rather than re-deriving the logic each time.

Should use either shell script or Python since they allow to cover the majority of use cases.

### `references/`

Supplementary documentation the agent reads only when a step requires it:
specifications, policy excerpts, checklists, per-package quirks. Keeping them
out of `SKILL.md` saves context.

### `assets/` (or `templates/`)

Files used to build the output rather than to instruct the agent: report
templates, boilerplate scripts, sample configuration.

## Best practices for writing skills

### Scope and discovery

- **One skill, one job.** Prefer several focused skills (e.g. FFe, UIFe and
  Final Freeze reviews) over one catch-all skill, and cross-reference siblings
  when the boundary may be unclear.
- **Short and concise description.** Short and concise description allows for
  us to classify the skills and make sure they do not collide. It also prevent
  the agents from loading the wrong skill for a given task. Prefer to use the terms
  users actually type ("SRU", "FFe", "debian/copyright", "autopkgtest").
- **Use a consistent naming scheme**: `<distro>-<verb>-<object>`, e.g.
  `ubuntu-review-sru`, `debian-copyright`.

### Writing instructions

- **Be precise, not polite.** Write short, direct instructions in the
  imperative mood ("Run `rmadison`", not "You might want to run
  `rmadison`"). Use "must" and "never" for hard rules.
- **Give the agent a role.** A short "Persona & Role" section sets the
  expected expertise and strictness (e.g. "strict SRU reviewer who prioritizes
  stability").
- **List prerequisites explicitly**: required tools (`git-ubuntu`,
  `rmadison`, `lxd`, …), how to install them, and required inputs (bug
  number, package name, release).
- **Write a numbered workflow.** Concrete, ordered steps with the exact
  commands to run. Say what to check at each step and what to do
  when a check fails.
- **Be specific, not exhaustive.** AI knowledge is evolving quickly and
  it is hard to know what they know already. Only include what the agent
  WOULD not already know. General rule of thumb is to start small and
  assume the agents alredy know most of the topic.
- **Link to authoritative sources** (Ubuntu project docs, Debian Policy, DEP
  specs) and summarise the relevant rules rather than pasting whole documents.
- **Define the output.** Specify the format of the final deliverable (report
  template, verdict values such as ACK/NACK/needs-info, file paths) so results
  are consistent and easy to review.
- **Mark human decision points.** Tell the agent when to stop and ask the
  user instead of guessing (e.g. choosing test restrictions, ambiguous
  licensing).

### Context efficiency (progressive disclosure)

- **Keep `SKILL.md` short** — ideally under ~500 lines. Move long
  specifications, checklists and per-package data into `references/` and
  tell the agent *when* to read each file ("for bin-NEW reviews, read
  `references/bin-new-checks.md`").
- **Prefer scripts over instructions** for anything mechanical. A script runs
  without consuming context and gives the same answer every time.
- **Keep references one level deep** from `SKILL.md`; avoid chains of files
  pointing to other files.

### Safety and reliability

- **Default to read-only / advisory.** Review skills should not upload,
  sponsor, push, or change bug status. Any destructive or public action must
  require explicit user confirmation.
- **Never embed secrets** (tokens, credentials, private URLs) in skills or
  scripts.
- **Isolate side effects**: run builds and tests in containers, VMs or
  temporary directories (see `ubuntu-upgrade-readiness-check` with LXD).
- **Make scripts robust**: clear `--help`, meaningful exit codes, helpful
  error messages, and no interactive prompts.
- **Require evidence.** Ask the agent to cite the commands, logs or
  documents backing each conclusion so a human can verify it.

### Maintenance

- **Test the skill on real cases** (past SRUs, NEW reviews, known-bad
  uploads) before merging, and with more than one agent/model if possible.
- **Iterate from failures**: when the agent goes wrong, fix the skill
  (clarify a step, add a check, add a script) rather than working around it
  in prompts.
- **Keep it current** when policies or tools change; bump `version` in the
  frontmatter if the skill uses one.

## Further reading

- Agent Skills specification: <https://agentskills.io/specification>
- Anthropic, *Skill authoring best practices*:
  <https://docs.claude.com/en/docs/agents-and-tools/agent-skills/best-practices>
- GitHub Copilot agent skills:
  <https://docs.github.com/en/copilot/concepts/agents/about-agent-skills>
