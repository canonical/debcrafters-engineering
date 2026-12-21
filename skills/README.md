# AI Agent Skills

This folder contains [Agent Skills](https://agentskills.io) used by the
Debcrafters team to help AI coding agents with Ubuntu distro work.

A skill is a self-contained folder that teaches an agent how to perform one
specific task: when to use it, which steps to follow, which tools to run, and
what output to produce. Agents only load a skill's name and description up
front, and read the full instructions (and any bundled files) on demand when a
task matches.

## Using the skills

Copy or symlink the skill folders into the location your agent reads skills
from, for example:

```sh
# GitHub Copilot / VS Code (user scope)
ln -s "$PWD"/ubuntu-review-sru ~/.copilot/skills/
# Claude Code (user scope)
ln -s "$PWD"/ubuntu-review-sru ~/.claude/skills/
```

Then ask the agent to perform the task (e.g. "review the SRU in LP: #123456");
it will pick the matching skill based on its description.
