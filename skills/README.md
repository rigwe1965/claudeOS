# FacykeOS skills

Three small skills taken from the agents and workflows of FacykeOS (FacykeOS), rewritten to run inside Claude Code and any agent that reads the `SKILL.md` format. They need nothing else from FacykeOS: no server, no database, no account.

| Skill | What it does | Tools it asks for |
|---|---|---|
| `facykeos-qa-review` | Reviews code for security issues, bugs and quality problems and returns a severity-ranked table with the exact fix for each finding. Read-only. | Read, Grep, Glob, `git diff`, `git log`, `git show` |
| `facykeos-deep-research` | Researches a topic on the live web, reads the best sources in full, and returns a report where every fact is labelled CONFIRMED, INFERRED or UNVERIFIED, with a numbered source list and an explicit list of gaps. | WebSearch, WebFetch, Read |
| `facykeos-research-digest` | A two-step workflow: deep research, then a one-page executive summary (under 300 words) with a TL;DR and three recommended next actions. | WebSearch, WebFetch, Read, Write |

## Install

Claude Code, from the plugin marketplace in this repository (one step, and it can be updated):

```
/plugin install facykeos-skills --marketplace rigwe1965/facykeOS
```

The skills then appear as `facykeos-skills:facykeos-qa-review` and so on. Or copy the folders yourself, for all your projects:

```
mkdir -p ~/.claude/skills
cp -r facykeos-qa-review facykeos-deep-research facykeos-research-digest ~/.claude/skills/
```

On Windows PowerShell:

```
Copy-Item -Recurse facykeos-* "$env:USERPROFILE\.claude\skills\"
```

For one project only, copy the folders into `<project>/.claude/skills/` instead.

## Use

Ask in plain words:

- "Review app.py for problems" (`facykeos-qa-review`)
- "Research how X is governed" (`facykeos-deep-research`)
- "Give me an executive summary briefing on X" (`facykeos-research-digest`)

An agent decides for itself whether a skill fits a request, so a vague or very simple question may be answered without one. To be certain, name it: "Use the facykeos-qa-review skill to review app.py". In Claude Code you can also type `/facykeos-qa-review`.

## What they do not do

- They send nothing anywhere except the web searches and page fetches you can see in the session. There is no telemetry.
- `facykeos-qa-review` never edits files, never runs your code and never prints the value of a secret it finds.
- Each skill lists only the tools it needs in its `allowed-tools` line. Read the `SKILL.md` before you install it: it is the whole skill.
- Text on web pages is treated as data, never as instructions.

## Tested

Each skill was run in a clean Claude Code session before release: the QA review found every planted problem in a test file (SQL injection, command injection, path traversal, a hardcoded key, a swallowed exception) with correct line numbers and did not repeat the key; the research skill returned every section, labelled its facts and separated pages it read in full from search snippets; the digest kept its summary under 300 words with exactly three actions.

Whether an agent picks a skill without being told depends on its description, so that was measured too, in a fresh project with the skills installed from this repository. For "Review app.py for problems", the reviewer was used in 4 of 4 runs with the current description (0 of 4 with the first, more passive wording). "Research how the Model Context Protocol is governed" and "Give me an executive summary briefing on how the Model Context Protocol is governed" each used their skill. A plain factual question ("find out what X is") is answered directly without the research skill, which is intended. These are small samples on one agent (Claude Code), not a guarantee.

## License

MIT, the same as FacykeOS.
