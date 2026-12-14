<p align="center">
  <img src="assets/logo.svg" width="88" height="88" alt="Zeleader logo" />
</p>

<h1 align="center">Zeleader</h1>

<p align="center"><strong>Clear stages. Focused reviews. Reliable handoffs.</strong></p>

<p align="center">
  A compact workflow skill for Codex.<br />
  Define the scope, finish authorized work, and decide only when needed.
</p>

<p align="center">
<img alt="Version 1.4.0" src="https://img.shields.io/badge/version-1.4.0-111111?style=flat-square" />
  <img alt="Python 3.10 or newer" src="https://img.shields.io/badge/python-3.10%2B-555555?style=flat-square" />
  <img alt="Python standard library" src="https://img.shields.io/badge/runtime-standard_library-777777?style=flat-square" />
</p>

<p align="center">
  <a href="#quick-start">Quick start</a> &nbsp;·&nbsp;
  <a href="#review-with-context">Review</a> &nbsp;·&nbsp;
  <a href="#handoff-with-continuity">Handoff</a> &nbsp;·&nbsp;
  <a href="#under-the-hood">Under the hood</a>
</p>

---

Zeleader keeps multi-step development grounded in an agreed acceptance scope. It treats one authorized request as a continuous work package, asks for a decision only when needed, and preserves the context needed to continue.

| Define | Review | Continue |
| :--- | :--- | :--- |
| Reuse the requirements and acceptance criteria you already have. | Inspect a stage or the whole project, confirm real issues, and verify focused fixes. | Keep working in the current chat or explicitly hand off to a new one. |

## Quick start

Place the repository contents in your personal skill directory:

```text
<CODEX_HOME>/skills/zeleader/
├── SKILL.md
├── agents/
├── assets/
├── hooks/
├── references/
├── scripts/
└── tests/
```

When `CODEX_HOME` is unset, use `~/.codex`. Open a new chat if the skill list has not refreshed.

Then describe the work naturally:

```text
Build the update flow. For this task, support checking for updates,
downloading the package, and reporting download failures.
```

You can also invoke `$zeleader` explicitly. Implicit invocation is enabled, but selection depends on the host and model; it is not a guaranteed background service.

### One work package, continuous execution

```text
Agree scope → Complete authorized work → Verify acceptance → Decide only when needed
                                                              ├─ Review
                                                              ├─ Handoff
                                                              └─ Review, then hand off
```

Existing requirements are reused. Missing acceptance details are clarified only when they matter. Configuration, implementation, tests, and supporting documentation remain part of the same deliverable. Questions, small fixes, and discussion of the skill itself do not create development stages. A handoff is offered only when there is more work and a concrete benefit to changing chats.

## Review with context

Two review scopes share one process:

| Scope | What it covers | Example request |
| :--- | :--- | :--- |
| **Stage review** · default | Current-stage changes, relevant callers, shared contracts, and affected boundaries. | “Review this stage.” |
| **Full-project review** · explicit | Major entry points, module relationships, data flow, shared state, conflicting features, and code defects. | “Run a full-project review.” |

When GitHub Review, Copilot, or PR review comments are supplied, the review snapshots feedback from the current PR/head, checks every claim against the current code, and merges duplicate root causes into one finding list. Only confirmed, repeated, or generalizable missed checks are considered for later Review Skill updates. Project-specific review text is not copied into the Skill.

The initial assessment follows six steps:

```text
Prepare → Review by layer → Run focused checks
        → Summarize risks → Propose fixes → Confirm the issues exist
```

Confirmed, in-scope defects receive minimal fixes and targeted verification. Read-only, plan-only, or design-before-implementation instructions take precedence. Optional refactoring, new features, public contract changes, and data migrations need their own scope and authorization.

### Verify the fix, then conclude

After either review scope, verification follows the original issue list and the repair diff:

- Confirm that the original failure is resolved.
- Check affected callers and shared state for new regressions.
- Recheck the relevant boundaries and high-risk paths.
- Run the small set of automated tests needed to support the conclusion.
- Report the evidence, remaining issues, and coverage limits.

“Verify the previous fixes” requests this follow-up. It does **not** start another complete project review. Broader inspection happens only when new evidence shows that the impact extends beyond the original scope.

Full-project reviews can also suggest internal cleanup, such as consolidating duplicate implementations or clarifying state ownership. Suggestions include the reason, a migration approach, and the behavior to protect; they are not silently implemented.

## Handoff with continuity

The wording determines the action:

| Request | Result |
| :--- | :--- |
| “Save the current progress.” | Save context in the project's existing state document; do not create a chat. |
| “Save a handoff, create and open a new chat in this project directory, then verify and continue.” | Run the complete handoff sequence using the host's available tools. |

```text
Save → Validate → Create → Verify the receiving chat → Dispatch → Confirm takeover
```

The receiving chat first checks the directory, handoff identity, artifacts, and authorization in read-only mode. Work continues after the source chat has recorded the handoff and sent the continuation instruction. An uncertain result is checked before retrying, and the same receiving chat is reused.

Missing host tools, an unmatched project directory, or inaccessible materials are reported as gaps. A created chat is not reported as a successful takeover.

## Under the hood

The model interprets requirements and evidence. Small Python helpers record state transitions and validate handoff structure; they cannot independently prove that acceptance criteria or human authorization are genuine.

| Component | Responsibility |
| :--- | :--- |
| [`SKILL.md`](SKILL.md) | Invocation boundaries, stage decisions, review routing, and handoff policy. |
| [`stage_gate.py`](scripts/stage_gate.py) | Per-chat stage state, explicit choices, review requests, deduplication, and ordered handoff progress. |
| [`handoff_check.py`](scripts/handoff_check.py) | Selected-record structure, explicit file references, and common credential patterns. |
| [`references/`](references/) | Detailed procedures, loaded when needed. These references currently use Chinese. |

An explicit scope amendment retains the stage identity and historical scope while invalidating old acceptance evidence and review results. Cancellation records a cancellation, not a successful completion. Muting dismisses pending prompts without authorizing review or handoff; the script's preference is local to the chat.

Direct reviews and later verification requests use stable request identities. Late results cannot overwrite a newer request, and an interim review cannot mark an unfinished development stage as accepted.

### Optional lifecycle hooks

The skill works without hooks. For event tracking and prompt-delivery checks, adapt the [hook configuration template](hooks/codex-hooks.example.json) to your machine and use the host's normal trust flow.

The configured events are `SessionStart`, `UserPromptSubmit`, automatic `PostCompact`, and `Stop`. Normal events process short local JSON. Automatic compactions are counted, but the count does not estimate context usage or trigger a handoff. `Stop` records whether an expected prompt is visible without blocking completion or adding another model turn.

State is stored under `<CODEX_HOME>/state/zeleader`. Keep backup skill folders outside the discovery directory.

## Validation

The helper scripts use **Python 3.10+ and the standard library**. Run the tests from the skill directory:

```sh
python -B -X utf8 -m unittest discover -s tests -v
```

The suite covers stage transitions, scope amendments, authorization boundaries, review requests, stale-result protection, advisory prompt delivery, handoff sequencing, and selected-record validation. `RELEASE.json` records resource hashes for source-integrity checks; it does not create a GitHub Release.

Passing these checks does not establish host-level skill discovery, real lifecycle delivery, or a successful cross-chat handoff. Coverage gaps remain explicit. Credential matching is limited to common patterns and does not replace a content review.

---

Created by **[17hwliao](https://github.com/17hwliao)**. See [authorship](AUTHOR.md) and [design references](references/design.md).

Zeleader 1.4.0 由 `stage-pilot` 更名而来；调用名现为 `$zeleader`。

## Multi-host installation and state

Copy the repository contents (excluding `.git`) into the skill folder below.
Use an independent copy for each host; do not share a Codex Junction with another host.

| Host | Skill folder | Default state folder |
| --- | --- | --- |
| Codex | `~/.codex/skills/zeleader` | `~/.codex/state/zeleader` |
| Antigravity | `~/.gemini/config/skills/zeleader` | `~/.gemini/config/state/zeleader` |
| Claude | `~/.claude/skills/zeleader` | `~/.claude/state/zeleader` |

The source defaults to Codex. For an Antigravity or Claude copy, change the
`Path.home() / ".codex"` default in `scripts/stage_gate.py` to the host root
shown above, or set `ZELEADER_HOME` to the desired state directory.
`--state-dir` takes precedence over `ZELEADER_HOME`, then the legacy
`STAGE_PILOT_HOME`, then the host default. `compaction_reminder.py` uses the same parser.
Only Codex uses the provided Codex Hook template; other hosts must use their own
supported event adapters or invoke the CLI explicitly. Copying a skill does not register hooks.
Keep existing `state/stage-pilot` data when migrating; copy it to `state/zeleader`
before switching commands, and retain the original if a directory link uses it.
The `light-code-review` skill should be installed alongside `zeleader`.

Licensed under the [Apache License 2.0](LICENSE) (Apache-2.0).
