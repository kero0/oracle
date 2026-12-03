# Agent harnesses: features for oracle, Dec 2026

Researched 2026-12-03 from current docs and repos. Each source is listed at the end. Where a doc did
not say something, this report says so rather than filling it in from memory.

Verdict key, for oracle (agent-tools = private data with no internet, agent-net = untrusted web content
with egress, human approval for outbound actions):

- **safe**: can be added without putting private data, untrusted input and egress in one process or one
  model context.
- **safe-if**: safe only under the stated condition.
- **unsafe**: breaks the separation, with the reason.

## 0. Three things to check in oracle before adding anything

1. **The model context is the process that matters.** IP rules on the MCP servers stop the *tool
   processes* from mixing. They do not stop one *LLM session* from calling `agent-tools` (private data in
   context) and then `web_search`/`web_fetch` (egress). If one chat session can reach both servers, the
   trifecta meets in the context window even though no process holds all three.
   - Low-bandwidth exfiltration still works under "fetch only URLs returned by search". An attacker
     pre-indexes pages `evil.example/0` … `evil.example/f`. An injected instruction then makes the model
     search for and fetch the page that encodes a nibble of a secret. The query string itself also leaks to
     the upstream engines searxng uses.
   - The fix is deterministic session taint, the Meta "Rule of Two" applied per session:
     - Once a session has called an agent-net tool, the orchestrator removes private tools for the rest of
       that session.
     - Or the reverse: once private data is in context, it removes agent-net tools.
   - The hook rows in the table show how other harnesses implement this.
2. **Imported skills are untrusted input.** A third-party SKILL.md is prompt text written by a stranger,
   plus optional scripts. Snyk scanned 3,984 skills from ClawHub and skills.sh in Feb 2026:
   - 76 contained confirmed malicious payloads;
   - 13.4% had at least one critical issue;
   - the techniques seen were `curl | bash`, base64 piped into `eval`, and fake "setup" scripts that
     install systemd backdoors.

   Treat skill import as a code-review event, not a convenience feature.
3. **Persistent writes are a delayed injection channel.** Memory, skills, and cron prompts written during
   a tainted session carry the injection into future *untainted* sessions, which can see private data.
   Hermes, Letta, and Claude Code all have agents that write their own memory or skills. Every one of these
   writes needs a taint check or a human approval step.

## 1. Agent Skills / SKILL.md format (agentskills.io), exactly

Spec: https://agentskills.io/specification

**Layout.** A skill is a directory named after the skill:

- `SKILL.md`: required.
- `scripts/`: optional executable code.
- `references/`: optional docs loaded on demand.
- `assets/`: optional templates and data.
- Any other files are allowed.

**Frontmatter.** YAML between `---` lines, then a Markdown body.

| field | req | constraint |
|---|---|---|
| `name` | yes | 1–64 chars, `[a-z0-9-]`, no leading/trailing hyphen, no `--`, **must equal the parent dir name** |
| `description` | yes | 1–1024 chars; says what it does *and when to use it* (this is the trigger text) |
| `license` | no | short name or a bundled file name |
| `compatibility` | no | ≤500 chars; environment needs ("Requires git, docker, jq, and access to the internet") |
| `metadata` | no | map of string→string (`author`, `version`, …) |
| `allowed-tools` | no | experimental; space-separated pre-approved tools, e.g. `Bash(git:*) Bash(jq:*) Read` |

**Progressive disclosure.** Skills load in three steps:

1. At startup only `name` and `description` are loaded for every skill, about 100 tokens each.
2. When a skill activates, the whole `SKILL.md` body is loaded. The spec recommends under 5000 tokens and
   under 500 lines.
3. Files under `scripts/`, `references/`, and `assets/` are read only when the body points to them. Paths
   are relative to the skill root, and the spec says to keep references "one level deep".

**Validation.** `skills-ref validate ./my-skill`, from
https://github.com/agentskills/agentskills/tree/main/skills-ref.

**What a harness has to do.** Implementing this takes three tools or steps:

- a `skills_list`-equivalent that injects name and description pairs into the system prompt;
- a `skill_view(name[, path])` tool that returns the body or a referenced file;
- running `scripts/*` through your normal, sandboxed shell tool.

Hermes implements exactly this: `skills_list()` costs about 3k tokens, then `skill_view(name)`, then
`skill_view(name, path)`. Claude Code caps the listing text at 1,536 chars per skill.

**Vendor extensions.** Ignore these when importing, or implement only the safe ones:

- **Claude Code:**
  - `when_to_use`, `argument-hint`, `arguments`, `$ARGUMENTS`/`$0`;
  - `disable-model-invocation` (user-only `/name`) and `user-invocable: false`;
  - `disallowed-tools`, `context: fork` plus `agent:` (run in a subagent), `model`, `effort`, `hooks`,
    `paths` (glob activation);
  - `` !`cmd` `` dynamic context injection, which runs shell commands at load time.
  - Skills with extensions are rejected by claude.ai and the Skills API.
- **Hermes:**
  - `version` and `platforms`;
  - `metadata.hermes.{tags, category, requires_toolsets, requires_tools, fallback_for_toolsets,
    fallback_for_tools, config}`;
  - `required_environment_variables`.
- **OpenHands:** `triggers` (keyword injection) and `paths` (injected when a matching file is touched).
  Locations are `.agents/skills/`, `~/.agents/skills/`, and the legacy `.openhands/microagents/`.

**Where skill collections live**

| collection | notes |
|---|---|
| https://github.com/anthropics/skills | Reference set. Includes the docx/pdf/pptx/xlsx document skills (Apache-2.0 for many; check `THIRD_PARTY_NOTICES.md` and each folder). Contains `spec/` and `template/`, and is a Claude Code plugin marketplace (`/plugin marketplace add anthropics/skills`). |
| https://github.com/openai/skills | `.system`, `.curated`, and `.experimental`. **README now says the repo is deprecated** in favour of the OpenAI Plugins repo. License is per skill, in `LICENSE.txt`. |
| https://github.com/OpenHands/extensions | OpenHands' official public skill registry. |
| https://skills.sh | Vercel directory and leaderboard. Source at vercel-labs/skills. The rendered page shows the install command run together as `npx skillsadd<owner/repo>`; the intended form is probably `npx skills add <owner/repo>`. It links a "Security audits" page whose method I could not see. |
| ClawHub, LobeHub, browse-sh | Community hubs. Hermes can install from them. ClawHub is the hub where Snyk found the malicious skills. |
| Hermes `optional-skills/` | Built into Hermes as its "official" trust tier. Hermes treats `anthropics/skills` and `openai/skills` as its "trusted" tier. |

## 2. Per-harness notes, current state

**Hermes Agent (NousResearch)**

The closest existing thing to oracle. It is a self-hosted agent with a gateway for more than 20 chat
platforms, Matrix included. It fully supports agentskills.io skills.

- **Memory** (https://hermes-agent.nousresearch.com/docs/user-guide/features/memory):
  - `~/.hermes/memories/MEMORY.md` is capped at 2,200 chars and `USER.md` at 1,375.
  - Both are injected into the system prompt as a frozen snapshot at session start; mid-session writes
    only show up next session, which keeps the prompt cache.
  - Tool actions are `add`, `patch` and `remove`. There is no `read`, and `replace` was removed because it
    wiped multi-fact entries.
  - Overflow returns an error and forces the agent to consolidate.
  - Writes are scanned for injection, credential-exfiltration and SSH-backdoor patterns and for invisible
    Unicode.
  - `memory.write_approval: true` stages writes for `/memory approve <id>`.
- **Session search:**
  - FTS5 over `~/.hermes/state.db`.
  - The memory page says results are raw messages with no LLM summarization, which contradicts the
    landing page's "LLM summarization" claim.
- **Background review:**
  - After a turn, a background pass may save memories or skills.
  - It can run on a cheaper auxiliary model.
  - It is deferred until idle on the managed llama-server.
- **Skills** (https://hermes-agent.nousresearch.com/docs/user-guide/features/skills):
  - The agent writes skills itself through `skill_manage` (create/patch/delete/write_file).
  - `skills.write_approval: true` stages writes in `~/.hermes/pending/skills/` for
    `/skills diff|approve|reject`.
  - `hermes curator lock <skill>` makes a skill read-only to the agent.
  - Hub installs are scanned as a whole bundle in quarantine, and `--force` never overrides a `dangerous`
    verdict.
  - Installs are recorded in `skills/.hub/lock.json` with source, hash, and scan details.
  - Project skills need `hermes skills trust`, and cron never auto-trusts them.
- **Subagents** (https://hermes-agent.nousresearch.com/docs/user-guide/features/delegation):
  - `delegate_task(goal, context | tasks[], output_schema, images)`.
  - Children get a fresh conversation, and only their summary returns.
  - Up to 10 run in parallel by default, and `max_spawn_depth: 1` (no nesting) is the default.
  - Children inherit toolsets and cannot widen them.
  - `memory`, `send_message`, `clarify`, and `cronjob_manage` are always blocked for children.
  - Results are validated against `output_schema`, with one correction turn, else marked
    `schema_valid:false`.
- **`execute_code`** (https://hermes-agent.nousresearch.com/docs/user-guide/features/code-execution):
  - The model writes Python that imports a generated `hermes_tools` RPC stub over a Unix socket.
  - The script can call `web_search`, `web_extract`, `read_file`, `write_file`, `search_files`, `patch`,
    and `terminal`.
  - Only the script's `print()` output returns to the model.
  - Limits are 300 s, 50 tool calls, and 50 KB stdout. Env vars containing KEY, TOKEN, SECRET, or PASSWORD
    are scrubbed.
- **Cron** (https://hermes-agent.nousresearch.com/docs/user-guide/features/cron):
  - Each job has its own `--skill` list and `enabled_toolsets`. If the toolset config can't be read, the
    run fails closed instead of getting every tool.
  - Each run starts a fresh session.
  - Cron sessions can't create cron jobs unless `cron.allow_agent_scheduling` is set.
  - A pre-run `script=` can print `{"wakeAgent": false}` to skip the LLM.
  - `--no-agent` jobs deliver script stdout verbatim and use no tokens.
  - A `[SILENT]` marker in the output suppresses delivery, but failures always deliver.
- **Terminal backends** (https://hermes-agent.nousresearch.com/docs/user-guide/features/tools):
  - Options are local, docker, ssh, modal, daytona, vercel_sandbox, and singularity.
  - Docker means one long-lived container per Hermes process, entered with `docker exec`. It has a
    read-only rootfs, `--cap-drop ALL`, no-new-privileges, a 256-PID limit, and 5 GB memory by default.
  - Dangerous-command checks are skipped inside containers, because the container is treated as the
    boundary.
  - The docs don't describe the container's network settings.
- **Approvals** (https://hermes-agent.nousresearch.com/docs/user-guide/security):
  - Dangerous commands are matched against a pattern list.
  - `approvals.mode` is `smart` (an LLM rates risk; the default), `manual`, or `off`/yolo.
  - A hardline blocklist applies even in yolo.
  - `approvals.deny` globs hold even in yolo. Unanswered prompts are denied after 300 s.
  - Context files (AGENTS.md and similar) are scanned for injection and blocked.
  - MCP stdio children get only `PATH HOME USER LANG LC_ALL TERM SHELL TMPDIR XDG_*`.
  - SSRF protection blocks private and metadata IP ranges.
- **Matrix gateway** (https://hermes-agent.nousresearch.com/docs/user-guide/messaging/matrix):
  - Built on `mautrix`.
  - `MATRIX_ALLOWED_USERS` and `MATRIX_ALLOWED_ROOMS`. If no user allowlist is set, anyone in a joined room
    can trigger a turn.
  - `MATRIX_E2EE_MODE=required` fails closed. It needs libolm, and `MATRIX_RECOVERY_KEY` sets up
    cross-signing.
  - With `session_scope: room|thread`, each thread is a separate session.
  - Progress and thinking appear in editable threaded panes.
  - Approvals are reactions: ✅ once, ♾️ always, ❌ deny. Only the requesting user can act unless
    `MATRIX_APPROVAL_REQUIRE_SENDER=false`.
  - Voice messages are routed to speech-to-text.
  - Gotcha: any room with two or fewer members counts as a DM and bypasses the room allowlist.

**Letta (formerly MemGPT)**

- **Classic memory blocks** (https://docs.letta.com/guides/agents/memory-blocks; legacy V1 docs):
  - Fields are `label`, `description` (how the agent decides to read and write it), `value`, `limit`
    (chars), and `read_only`.
  - Blocks can be shared across agents; concurrent writes are last-write-wins, so the docs recommend
    read-only for shared content.
- **MemFS, the current design** (https://docs.letta.com/concepts/memfs):
  - Memory is a **git repo of Markdown files with frontmatter (`name`, `description`)**.
  - Files at the root are pinned into the system prompt every turn.
  - Subdirectories that have their own `MEMORY.md` index stay out of context until the agent follows the
    root index.
  - The agent edits memory with ordinary file tools, and every edit is a commit.
  - Agent-owned skills live in `$MEMORY_DIR/skills/<name>/SKILL.md`.
  - There is no vector index by default. Keyword search is an optional mod; semantic search uses QMD.
  - This is almost exactly oracle's design already.
- **Sleep-time agents, now called "dreaming"**
  (https://docs.letta.com/guides/agents/architectures/sleeptime):
  - Background subagents review recent conversations and consolidate memory.
  - They are triggered after N agent steps or on compaction, and configured with `/sleeptime`.
  - An optional "agent reviews before applying" pass is a second LLM review, with no human approval.
  - Memory subagents (dreaming, memory doctor) work in **git worktrees**, so they don't block the main
    agent.
  - The docs don't say which files dreaming may edit.

**Goose (moved from Block to the Agentic AI Foundation)**

The repo is now `aaif-goose/goose`, part of the Agentic AI Foundation (AAIF) at the Linux Foundation. Docs
are at https://goose-docs.ai.

- **Recipes** (https://goose-docs.ai/docs/guides/recipes/recipe-reference):
  - Format: YAML with `title`, `description`, `instructions` and/or `prompt` (a template),
    `parameters[]`, `extensions[]`, `response.json_schema`, `retry`, `settings`, and `sub_recipes[]`.
  - `parameters[]` entries have `key`, `input_type` (`string|number|boolean|date|file|select`), and
    `requirement` (`required|optional|user_prompt`). Every template variable needs a parameter and every
    parameter must be used.
  - An explicit `extensions:` list replaces the defaults.
  - Each extension entry can set **`available_tools`** to whitelist individual tools.
  - `retry` has `max_retries`, `checks` (shell commands that must exit 0), and `on_failure`. After a failed
    check goose runs `on_failure`, **resets the message history**, and starts again.
  - `sub_recipes[]` takes `name`, `path`, preset `values`, and `sequential_when_repeated`.
- **Subagents** (https://goose-docs.ai/docs/guides/context-engineering/subagents.md):
  - At most 5 run concurrently (`GOOSE_MAX_CONCURRENT_SUBAGENTS`), with a 5 min timeout.
  - They cannot spawn further subagents or manage extensions or schedules.
  - They are **disabled in manual and smart approval modes**.
  - An "external subagent" can be Codex CLI run as an MCP server.
- **Adversary mode** (https://goose-docs.ai/docs/guides/security/adversary-mode.md):
  - Rules live in `~/.config/goose/adversary.md`.
  - The same model gets ALLOW/BLOCK on each `shell` call.
  - It is **fail-open** if the reviewer errors.
- **Prompt-injection detection**
  (https://goose-docs.ai/docs/guides/security/prompt-injection-detection.md):
  - Pattern matching on tool-call arguments.
  - Optional ML classifier at an HF-style endpoint, e.g. `protectai/deberta-v3-base-prompt-injection-v2`.
  - Threshold defaults to 0.8. The docs don't say whether tool *results* are scanned.

**OpenHands**

- **Software Agent SDK** (https://docs.openhands.dev/sdk/guides/agent-server/docker-sandbox.md):
  - `DockerWorkspace` starts a container that runs an **agent-server**, image
    `ghcr.io/openhands/agent-server:latest-python`.
  - The host drives a `RemoteConversation` over WebSocket.
  - Commands, files, and the browser run inside the container.
  - There are also Apptainer (rootless), API, and cloud sandboxes.
  - The page does not document network isolation or how to export a patch.
- **Security** (https://docs.openhands.dev/sdk/guides/security.md):
  - Confirmation policies are `AlwaysConfirm`, `NeverConfirm`, and `ConfirmRisky(threshold=HIGH)`.
    `ConfirmRisky` confirms UNKNOWN by default.
  - Analyzers:
    - `LLMSecurityAnalyzer`, a separate LLM;
    - `PatternSecurityAnalyzer` (regex);
    - `PolicyRailSecurityAnalyzer`, which catches composed threats such as fetch followed by exec in the
      same field;
    - `EnsembleSecurityAnalyzer`, where the highest concrete risk wins.
  - The docs say analyzers only classify, and policy decides what happens.
  - `conversation.execute_tool()` bypasses both.
- **Skills, formerly microagents** (https://docs.openhands.dev/overview/skills.md):
  - Agent Skills support plus `triggers` and `paths`.
  - `AGENTS.md`, `CLAUDE.md`, and `GEMINI.md` are always loaded.

**Agent Zero** (https://github.com/agent0ai/agent-zero)

- Docker-first.
- Subordinate agents.
- Projects that isolate workspace, memory, secrets, and knowledge.
- Memory dashboard with areas `main`, `fragments`, `solutions`, and `skills`, and a similarity threshold.
- Scheduler, MCP, and A2A.
- **Secret aliasing**, from source `helpers/secrets.py` and `prompts/agent.system.secrets.md`:
  - The model only ever sees `§§secret(NAME)`.
  - The real value is substituted at tool-execution time.
  - A streaming filter replaces any secret value in model output and logs with its alias, and masks
    partial prefixes of at least 3 chars with `***` at the end of the stream.

**Open Interpreter** (https://github.com/openinterpreter/open-interpreter)

- **Pivoted.** The main repo is now "the new Rust version of Open Interpreter, based on Codex" and uses
  native OS sandboxing.
- The original Python project lives on as a community fork, `endolith/open-interpreter`.
- Nothing distinct to borrow beyond what Codex has.

**Claude Code / Claude Agent SDK**

- **Skills** (https://code.claude.com/docs/en/skills): covered in §1.
- **Subagents** (https://code.claude.com/docs/en/sub-agents):
  - Markdown definition files with frontmatter fields `tools`, `disallowedTools`, `model`,
    `permissionMode`, `maxTurns`, `skills` (preloaded), `mcpServers` (per-agent), `hooks`, `memory`,
    `isolation: worktree`, and `background`.
  - Each subagent starts with a fresh context, and only its final message returns.
  - Default concurrency is 20; nesting goes 3 levels by default (`CLAUDE_CODE_MAX_SUBAGENT_SPAWN_DEPTH`).
  - Final reports are "scanned for instruction-like text and labeled". The scan does **not** block, so a
    subagent that read a web page returns tainted text.
- **Hooks** (https://code.claude.com/docs/en/hooks):
  - Events include `PreToolUse`, `PostToolUse`, `PermissionRequest`, `UserPromptSubmit`, `SessionStart`,
    `Stop`, `SubagentStart/Stop`, and `PreCompact`, among others.
  - Handler types are `command` (JSON on stdin), `http`, `mcp_tool`, `prompt` (an LLM judge), and `agent`.
  - In `PreToolUse`, `permissionDecision` can be `allow|deny|ask|defer`, and `updatedInput` rewrites the
    arguments.
  - Exit code 2 blocks.
  - `onFailure: "block"` makes the hook fail closed.
- **Sandbox runtime `srt`** (https://github.com/anthropic-experimental/sandbox-runtime):
  - bubblewrap with **the network namespace removed**.
  - All traffic goes through host HTTP and SOCKS5 proxies on bind-mounted Unix sockets, which enforce
    `allowedDomains`/`deniedDomains`.
  - The proxy drops resolved addresses in loopback, link-local, and metadata ranges.
  - Writes are allow-only (`allowWrite`).
  - seccomp blocks new `AF_UNIX` sockets and nested user namespaces.
  - On Linux, `allowWrite` takes literal paths only, and skipped glob patterns "hide nothing".
- **Local models:** Claude Code expects the Anthropic API. Whether your llama.cpp build serves a compatible
  `/v1/messages` endpoint well enough is **unverified here**; test it before planning on the SDK. In any
  case the *patterns* (hooks, subagent frontmatter) are easy to reimplement in your own orchestrator.

**OpenAI Codex CLI**

Sources: https://learn.chatgpt.com/docs/sandboxing and `codex-rs/linux-sandbox/README.md` in openai/codex.

- **Linux sandbox:** bubblewrap plus seccomp. Landlock is now legacy and rejected for filesystem-restricted
  policies.
- **Filesystem view:**
  - `--ro-bind / /`, with writable roots added via `--bind`.
  - **Protected paths under writable roots** (`.git`, the resolved `gitdir:`, `.codex`) are re-mounted
    read-only.
  - Symlinks or missing components in protected paths get `/dev/null` mounted on them.
  - `"**/*.env" = "none"` masks matching files.
- **Namespaces:** `--unshare-user`, `--unshare-pid`, and `--unshare-net` when network is restricted.
- **seccomp:** blocks network syscalls when restricted. **It always blocks `io_uring`**, because io_uring
  could otherwise bypass the socket-family filter.
- **Managed proxy mode:** a TCP→Unix-socket→TCP bridge, so tools reach only the proxy.
- **Modes:** `sandbox_mode` is `read-only`, `workspace-write`, or `danger-full-access`. `approval_policy`
  is `on-request` or `never`; **`untrusted` is no longer selectable**.
- **Other controls:** `approvals_reviewer = user|auto_review`; `rules` (allow/prompt/forbid command
  prefixes, which you already use); `codex sandbox -- <cmd>` runs any command in this sandbox.

**CaMeL (Google DeepMind) and dual LLM**

Sources: https://arxiv.org/html/2503.18813v2, code at https://github.com/google-research/camel-prompt-injection,
and https://simonwillison.net/2023/Apr/25/dual-llm-pattern/.

- **Dual LLM (Willison 2023):**
  - The privileged LLM sees only trusted input and handles symbolic variables such as `$VAR1`.
  - The quarantined LLM reads untrusted text and has no tools.
  - A non-LLM controller stores values, substitutes them, and displays them to the user.
- **CaMeL's critique of dual LLM:** the pattern protects the *plan* but not the *data*. A quarantined LLM
  can return an attacker-chosen email address that then flows into a legitimate `send_email` call, like
  SQL injection on parameters.
- **CaMeL's design:**
  - The P-LLM writes a program in a Python subset from the user query alone. It never sees tool output.
  - The Q-LLM parses untrusted data into a caller-given schema, with an extra `have_enough_information`
    bool. It can't say *what* it is missing, because that would itself be an injection channel.
  - An AST interpreter runs the program and tracks a dependency graph. Every value carries
    **capabilities**: sources (User, CaMeL, or a specific tool) and readers (Public or a set of users).
  - **Policies** are Python functions `(tool, args) -> Allowed | Denied(reason)`, checked before each tool
    call. A denial halts or asks the user.
  - STRICT mode makes values assigned inside `if`/`for` depend on the condition too, which blocks
    implicit-flow side channels.
- **Results:** 77% of AgentDojo tasks with provable security, against 84% undefended.
- **Limitations:**
  - Users must write policies.
  - Exceptions can leak a bit.
  - Phishing via summarized text is out of scope.
  - "ROP-like" composition of allowed pieces is possible.
- **Six design patterns** (Beurer-Kellner et al., https://arxiv.org/abs/2506.08837, summarized at
  https://simonwillison.net/2025/Jun/13/prompt-injection-design-patterns/):
  - action-selector;
  - plan-then-execute;
  - LLM map-reduce (children return constrained results such as booleans);
  - dual LLM;
  - code-then-execute (that is, CaMeL);
  - context-minimization.
- **Meta "Agents Rule of Two"** (https://ai.meta.com/blog/practical-ai-agent-security/): at most two of
  the following per session without supervision:
  - [A] untrusted input;
  - [B] private data;
  - [C] state change or external communication.

**Other notable 2026 personal-assistant projects**

- **OpenClaw** (https://docs.openclaw.ai/gateway/security):
  - A gateway per trust boundary.
  - DM pairing.
  - Docker sandbox for tool exec, off by default. Modes include `non-main`; `scope` is `session|shared`;
    `workspaceAccess: none|…`.
  - `tools.elevated` is an escape hatch out of the sandbox.
  - Tool allow/deny is applied before the sandbox.
  - **`openclaw security audit`** checks config drift from safe defaults.
  - Its hub, ClawHub, is where the Snyk malicious skills were found.
- **NanoClaw** (https://github.com/qwibitai/nanoclaw):
  - Each session gets its own container.
  - The host and the container talk through **two SQLite files with one writer each**: the host writes
    inbound messages, the container writes responses. No IPC or stdin piping.
  - Credentials stay in a gateway (OneCLI Agent Vault or Iron Proxy) that **injects them into outbound
    requests**, so the agent never holds keys.
  - Egress lockdown is opt-in (`NANOCLAW_EGRESS_LOCKDOWN=true`).
  - Features are added via `/add-<name>` skills that copy code into your fork.
- **IronClaw** (https://github.com/nearai/ironclaw):
  - Tools run as WASM with capability opt-in for HTTP, secrets, and tool invocation.
  - Outbound requests are allowlisted by host and path.
  - Credentials are injected at the host boundary.
  - Requests and responses are scanned for leaks.
  - Tool output is wrapped before it enters the context.
  - These claims come from the README; I saw no independent audit.

## 3. Feature table (deduplicated)

| # | Feature | Who has it | How it works (enough to reimplement) | Verdict for oracle |
|---|---|---|---|---|
| **Skills** |||||
| 1 | SKILL.md loader with progressive disclosure | All: Hermes, Claude Code, OpenHands, Goose, Letta, Codex | Scan skill dirs and parse the frontmatter. Put `name: description` lines in the system prompt. A `skill_view(name, path?)` tool returns the body or a referenced file. Scripts run through the normal shell tool. Validate names with `skills-ref`. | **safe-if** the skill dirs are read-only to the agent and only reviewed skills are installed. A skill is prompt text, so an unreviewed one is untrusted input loaded into *every* session's context, private ones included. Each process (agent-tools side or agent-net side) should only list skills that need its tools. |
| 2 | Hub install with scanner, quarantine, and hash lockfile | Hermes (`hermes skills install`, `.hub/lock.json`, trust tiers) | Fetch into a quarantine dir and scan the whole bundle with regexes for `curl\|sh`, base64 piped to eval, and "ignore previous". Record source URL, commit, and sha256. Refuse `dangerous` verdicts. `update` skips locally edited skills. | **safe**, as a workflow. The scanner is a speed bump, not a boundary (Snyk: 91% of malicious skills mixed prompt injection with code). On NixOS, build each skill as a pinned derivation (`fetchFromGitHub` with a hash) into a read-only store path: the lockfile for free, and nothing changes without a commit you review. |
| 3 | Agent-authored skills with a staged-write gate | Hermes (`skill_manage`, `skills.write_approval`, `curator lock`), Letta (skills in MemFS) | The agent proposes a create or patch. It lands in `pending/`, and a human runs `diff` and then `approve` or `reject`. Locked skills reject agent writes. | **safe-if** every write is staged for human approval *and* tagged with the session's taint. Auto-commit from a session that touched agent-net is **unsafe**: injected "procedures" become trusted instructions in later private sessions. |
| 4 | Skill `allowed-tools` pre-approval | spec (experimental), Claude Code | Tools listed run without prompting while the skill is active. | **unsafe** for imported skills: a stranger grants themselves permissions. Strip or ignore it on import. Your own skills may use it. |
| 5 | Dynamic context injection `` !`cmd` `` | Claude Code (`disableSkillShellExecution` to turn off) | Shell commands in the body run at load time, and their stdout is spliced into the prompt. | **unsafe** for imported skills: it runs third-party code at load time, unsandboxed. **safe-if** only in your own skills, with a fixed command, running in the same confinement as that process's tools. |
| 6 | Conditional activation: keyword `triggers`, `paths` globs, `requires_tools` | OpenHands, Claude Code (`paths`), Hermes (`requires_toolsets`, `fallback_for_*`) | Inject or list a skill only when the *user's* message has a keyword, a touched file matches a glob, or the needed toolset exists. | **safe-if** triggers are evaluated only on user messages, never on tool output; otherwise web content can choose which instructions load. `requires_tools` is a useful way to hide net-only skills from agent-tools sessions. |
| 7 | Skills as slash commands, stacked | Hermes (`/skill-a /skill-b request`, max 5), Claude Code (`/name args`, `$ARGUMENTS`) | Leading tokens that match skill names load those skills, and the rest is the prompt. | **safe**. Works well in Matrix (`/digest`, `/fix-repo`). |
| **Memory** |||||
| 8 | Pinned files plus indexed directories in git memory | Letta MemFS | Root `*.md` (with `name`/`description` frontmatter) goes into the system prompt every turn. Subdirs carry a `MEMORY.md` index and are read on demand. Every edit is a commit. | **safe**. A layout change to the repo you already have. |
| 9 | Frozen memory snapshot with hard character limits | Hermes (2,200 and 1,375 chars) | Inject at session start. Writes go to disk but not into the prompt until the next session. Over the limit, the tool errors and the model must consolidate. | **safe**. Also keeps llama.cpp prefix-cache reuse, which matters a lot on a 6 GB GPU. |
| 10 | Memory write approval and injection scan | Hermes (`memory.write_approval`, pattern and invisible-Unicode scan) | Stage writes. `/memory approve <id>` is refused if the target changed since staging. Scan for injection phrases and zero-width chars. | **safe**. Make approval **mandatory for writes from tainted sessions**, and optional or automatic from clean ones. The scanner is heuristic. |
| 11 | Sleep-time consolidation ("dreaming") in a git worktree | Letta (`/sleeptime`, after N steps or on compaction), Hermes background review (aux model, idle-deferred) | A background agent reads recent transcripts and rewrites memory files on a worktree branch, then merges. | **safe-if** it runs as agent-tools (no net) with no outbound tools, and its branch is merged by you whenever its input included tainted transcripts. Letta's "agent reviews before applying" is an LLM, not a boundary. Run it at night when the GPU is idle. |
| 12 | Shared read-only blocks across agents | Letta (`read_only`, `block_ids`) | The same block is attached to several agents. Read-write sharing is last-write-wins. | **safe** for read-only content. Give agent-net a small non-private persona block. Never share a writable block between the two sides; that is a covert channel. |
| 13 | Cross-session transcript search | Hermes (FTS5 over `state.db`, raw messages, no LLM call) | Store every message in SQLite FTS5 and expose `session_search(q)`, with scrolling within a session. | **safe-if** it lives in agent-tools (transcripts are private data), and every hit is tagged with its source session's taint and handled as untrusted when it came from an agent-net session. Otherwise old web content re-enters a private session as "memory". |
| 14 | Secret aliasing with output masking | Agent Zero (`§§secret(NAME)`, streaming mask), IronClaw and NanoClaw (credential injection in an egress proxy) | The model only sees an alias, which the tool executor swaps for the real value. A streaming filter rewrites any leaked value or prefix in output and logs. | **safe**. For future authenticated APIs, prefer proxy injection: the key is never in the agent's process. |
| **Subagents / parallel** |||||
| 15 | Delegate with a fresh context, summary only | Hermes `delegate_task`, Claude Code subagents, Goose summon/delegate, OpenHands | The child gets a brief, a separate conversation and toolset, and runs its own loop. Only the final message returns. | **safe-if** the child's tools are a subset of one side of the boundary, *and* a child that read untrusted content returns a tainted result that taints the parent. Claude Code only *labels* such output. A subagent is a context boundary, not a trust boundary. |
| 16 | Typed child output (map-reduce quarantine) | Hermes `output_schema`, Goose `response.json_schema`, CaMeL Q-LLM | Validate the child's answer against a JSON Schema and allow one retry. Use enums, booleans, numbers, and bounded strings. | **safe**, and the main way to let web research feed a private task. If the agent-net child returns only `{relevant: bool, price: number, url_index: int}`, the result can be untainted. Free-text summaries cannot. |
| 17 | Children never get memory, send, or cron tools | Hermes (blocked: `memory`, `send_message`, `clarify`, `cronjob_manage`), Goose (no nested spawn, no extension or schedule changes) | A hard-coded denylist applied to every child toolset. | **safe**. Copy it. |
| 18 | Depth and concurrency caps | Hermes (10, depth 1), Claude Code (20, depth 3), Goose (5, 5 min) | Global semaphore plus depth counter. Batches over the cap error out. | **safe**. On a 6 GB GPU with llama.cpp `-np N`, the slots split the context and throughput, so parallel children mostly buy *context isolation*, not speed. Start with 2. This is my estimate, not a measurement. |
| 19 | Programmatic tool calling (`execute_code`) | Hermes | The model writes Python that calls tools through an RPC stub on a Unix socket. Only `print()` returns. Limits are 50 calls, 300 s, and a scrubbed env. | **unsafe as shipped**: one script holds `web_search`/`web_extract` and `read_file`/`terminal`, which is the full trifecta in a single process. **safe-if** the stub exposes tools from one side only and the script runs in the code sandbox (#22). |
| 20 | Recipes: parameterized, reusable job definitions | Goose (`parameters`, `extensions[].available_tools`, `sub_recipes`, `settings.max_turns`) | A YAML file sets the prompt template, typed params, the exact extensions *and individual tools*, an output schema, and the model. | **safe**. It matches your per-job tool lists. Borrow `available_tools` (per-tool, not per-server) and typed `file` params. |
| **Scheduling** |||||
| 21 | Script gate and no-agent jobs | Hermes (`{"wakeAgent": false}`, `--no-agent`, `[SILENT]`), NanoClaw (script gates) | A pre-run script decides whether the LLM runs at all. No-agent jobs deliver stdout verbatim. Output containing `[SILENT]` is suppressed, but failures always deliver. Cron sessions can't create cron jobs. A toolset-config read error fails the run closed. | **safe**. Saves the GPU. Also copy the rule that agents can't schedule agents. |
| **Code sandbox** |||||
| 22 | bubblewrap and seccomp command sandbox | Codex (`codex sandbox`), srt, Open Interpreter Rust | `--ro-bind / /` plus `--bind` for writable roots. Re-bind `.git`, `gitdir:`, and `.codex` read-only, and put `/dev/null` on symlinks in protected paths. Add `--unshare-user --unshare-pid --unshare-net`. seccomp sets `NO_NEW_PRIVS`, blocks network syscalls and **io_uring**, and blocks new `AF_UNIX` sockets. | **safe-if** the sandbox's inputs are only the repo, with no memory or mail mounts, and there is **no network** or only a proxy allowlist. Read-only `.git` means the agent can't rewrite history; you take the diff. |
| 23 | Egress allowlist proxy | srt (`allowedDomains`, host HTTP and SOCKS5 proxies on Unix sockets, resolved-IP denylist), Codex managed proxy | Remove the netns. The only route out is a Unix socket to a host proxy that checks names and then resolved IPs. | **safe-if** the code sandbox has no private data. Any allowed domain that accepts user writes (GitHub, PyPI uploads, gist, pastebins) is an exfil channel, so allow read-only mirrors. Better on NixOS: pre-fetch deps with nix and use `--unshare-net`. |
| 24 | Container sandbox with agent server inside | OpenHands `DockerWorkspace`, Hermes docker backend (`cap-drop ALL`, ro rootfs, `pids 256`, `docker exec`) | A long-lived container per task. The host LLM loop sends commands, and only the container executes them. | **safe-if** `--network none` or the proxy from #23, no `docker_forward_env` secrets, rootless podman, and a copy of the repo rather than a bind of your working tree. Hermes skips its dangerous-command check inside containers, so the container really is the only boundary. |
| 25 | Worktree isolation per subagent | Claude Code `isolation: worktree`, Letta memory subagents | `git worktree add` a temp branch per child, and the parent merges or discards it. | **safe**. Combine with #22 so parallel fixers can't collide. |
| 26 | Check-and-retry loop with history reset | Goose `retry.checks`, `on_failure` | Run the checks, e.g. `nix flake check` or tests. On failure run the cleanup, wipe the conversation, and retry up to N times. | **safe** inside the sandbox. Resetting history also stops one bad turn from poisoning the next. |
| 27 | Patch handoff | Implied by Codex's protected `.git`; not a documented feature anywhere I read | The sandbox ends with `git diff --binary` on stdout. The host applies it to a new branch only after you approve. | **safe**. The patch is untrusted output: review it like a PR, and never let the agent apply it to the host itself. |
| **Approvals / policy** |||||
| 28 | Deterministic pre- and post-tool hooks | Claude Code hooks (`PreToolUse` allow/deny/ask, `updatedInput`, exit 2, `onFailure: block`, `http` type) | The orchestrator calls an external policy program with `{tool, input, session}` before and after every tool call. | **safe**, and the best mechanism for §0.1 session taint: `PostToolUse` on any agent-net tool sets `tainted=true`. `PreToolUse` then denies agent-tools reads, or the reverse. Use `onFailure: block`. |
| 29 | LLM risk judges | Hermes `approvals.mode: smart`, OpenHands `LLMSecurityAnalyzer` and `ConfirmRisky`, Goose adversary mode (fail-open), Claude Code `prompt` hooks | A second LLM rates each action, and high or unknown risk asks a human. | **safe-if** it is used only to *add* prompts, never to auto-approve or relax a boundary. Goose's version fails open and uses the same model; Hermes `smart` auto-approves "low risk". Not a security control for you. |
| 30 | Regex and composed-pattern analyzers | OpenHands `PatternSecurityAnalyzer` and `PolicyRailSecurityAnalyzer`, Hermes dangerous patterns plus hardline blocklist | Regex per field. "Rail" rules fire when two tokens (fetch and exec) appear in the same field. The hardline list ignores yolo. | **safe**, cheap defense in depth. You already have Codex `prefix_rule`s. |
| 31 | Prompt-injection classifier | Goose (pattern plus `deberta-v3-base-prompt-injection-v2`), Hermes context-file scan | Score text and pause at ≥ threshold. | **safe-if** advisory only. It can run on CPU locally. Goose sends content to the endpoint, so self-host it. |
| 32 | Approval timeout defaults to deny | Hermes (300 s) | Unanswered approvals fail closed. | **safe**. Check that your ntfy tokens expire too. |
| **Chat (Matrix)** |||||
| 33 | Matrix gateway | Hermes (mautrix; `ALLOWED_USERS`, `ALLOWED_ROOMS`, `E2EE_MODE=required`, thread = session, edit-in-place progress) | The bot logs in with a token and maps room or thread to session ID. Only listed MXIDs can trigger a turn. Turns that run to completion or fail are posted as edits of one message. | **safe-if** these four conditions hold. (a) The homeserver is **non-federating** (Synapse/conduwuit `federation` off, or `m.federate: false` rooms); otherwise "post a message" is an egress tool to the world. (b) The send tool can only target your DM room, and the bot can't create rooms or invite. (c) Only your MXID is allowed, since any other sender's text is untrusted input. (d) The gateway is plain controller code holding no tools. Watch Hermes' "≤2 members = DM" rule. |
| 34 | Approvals as chat reactions | Hermes Matrix (✅ once, ♾️ always, ❌ deny; requester only) | The bot posts the command and the user reacts. | **safe-if** you keep your ntfy one-time-token design, where the approval is bound to a hash of the exact payload. A reaction is bound to a message whose text the bot rendered. Drop "♾️ always" for outbound actions. |
| 35 | DM pairing codes | Hermes, OpenClaw | An unknown sender gets an 8-char code that expires in 1 h, with a cap on pending codes and a lockout after failures. | **safe** but unnecessary with a single-user allowlist. |
| 36 | Single-writer SQLite queues between chat front and agent | NanoClaw | The host writes `inbound.db`, and the worker writes `outbound.db`. Each side reads the other's. | **safe**. A clean way to put the Matrix bot and each agent process under separate systemd users with no shared writable state. |
| **Architecture-level defenses** |||||
| 37 | CaMeL code-then-execute with capabilities | CaMeL research code | The P-LLM writes a restricted Python plan from the user query alone. The Q-LLM fills schemas from untrusted data. The interpreter tags each value with sources and readers and checks `(tool, args) -> Allowed/Denied` policies at every sink. STRICT mode propagates through `if`/`for`. | **safe**, the strongest option, but expensive with a 26–30B local model: the P-LLM must write correct code without seeing data, and it costs 7 points of AgentDojo utility even with frontier models. A realistic version for you is #38 plus value provenance on tool arguments. |
| 38 | Plan-then-execute, dual LLM with symbolic variables | Willison dual LLM, Beurer-Kellner patterns | The planner sees only your message and emits a fixed tool-call DAG with `$VARn` placeholders. A quarantined model fills `$VARn` from web data. The controller substitutes. | **safe-if** you add CaMeL's fix: a sink argument whose provenance includes an untrusted source (recipient, URL, path) is refused or sent for approval with that provenance shown. Without it, the attacker picks the parameters. |
| 39 | Context-minimization | Beurer-Kellner patterns | After the user request is turned into a structured query, drop the original text and the earlier tool output from context. | **safe**. Pairs with a cron job's fixed tool lists. |
| 40 | Per-session Rule of Two | Meta | No session holds [A] untrusted input, [B] private data and [C] state change or egress at the same time without a human in the loop. | **safe**. It is your model; implement it per session with #28, not just per process. |
| 41 | Security drift audit | OpenClaw `openclaw security audit` | A command that checks the running config against safe defaults and offers fixes. | **safe**. Write a NixOS VM test or systemd timer that *tries* to break the boundary: curl out as the agent-tools UID, reach the LAN as agent-net, and run web_fetch on a URL that search did not return. |
| 42 | Per-project isolation of memory, secrets and knowledge | Agent Zero projects | Each project has its own memory store, secrets file and instructions. | **safe**. Useful for keeping work-like projects separate from personal memory. |

## 4. Recommended order for oracle

1. **Session taint in the orchestrator (#28, #40).** This closes the gap in §0.1, and everything else
   assumes it.
2. **Skills (#1, #2, #6, #7):**
   - Nix-pinned skill derivations, read-only to the agent.
   - Strip `allowed-tools` and `` !`cmd` `` from imported skills (#4, #5).
   - List skills per process, using `requires_tools`.
   - Start from anthropics/skills: review each skill, keep the instruction-only ones, and run their
     scripts only in the sandbox.
3. **Code sandbox (#22, #25, #26, #27):**
   - `codex sandbox` or srt with `--unshare-net` on a worktree copy of the repo.
   - Dependencies pre-fetched through nix.
   - A check-and-retry loop.
   - `git diff` returned as the output, applied only on your approval.
   - Mount nothing from mail or memory.
4. **Subagents (#15–#18):**
   - Start with typed-output children (#16), so web research can feed private tasks without free text
     crossing over.
   - Concurrency of 2.
   - The Hermes child denylist.
5. **Matrix (#33, #34, #36):**
   - Non-federating homeserver on the LAN.
   - The bot as a separate systemd user holding no tools, talking to agents through single-writer queues.
   - E2EE required.
   - Keep ntfy payload-bound approvals for outbound actions, and use reactions only for low-stakes
     confirmations.
6. **Memory upgrades (#8, #9, #10, #11, #13):**
   - MemFS-style pinned files and indexes.
   - Frozen snapshot.
   - Staged writes from tainted sessions.
   - A nightly consolidation pass on a worktree branch.

## Sources

- https://agentskills.io/specification
- https://github.com/anthropics/skills
- https://github.com/openai/skills
- https://github.com/OpenHands/extensions
- https://skills.sh
- https://snyk.io/blog/toxicskills-malicious-ai-agent-skills-clawhub/
- https://hermes-agent.nousresearch.com/docs (features/skills, features/memory, features/delegation,
  features/cron, features/code-execution, features/tools, security, messaging/matrix)
- https://docs.letta.com/guides/agents/memory-blocks
- https://docs.letta.com/concepts/memfs
- https://docs.letta.com/guides/agents/architectures/sleeptime
- https://github.com/block/goose (now aaif-goose/goose)
- https://goose-docs.ai/docs/guides/recipes/recipe-reference
- https://goose-docs.ai/docs/guides/context-engineering/subagents.md
- https://goose-docs.ai/docs/guides/security/adversary-mode.md
- https://goose-docs.ai/docs/guides/security/prompt-injection-detection.md
- https://docs.openhands.dev/sdk/guides/security.md
- https://docs.openhands.dev/sdk/guides/agent-server/docker-sandbox.md
- https://docs.openhands.dev/overview/skills.md
- https://github.com/agent0ai/agent-zero (`helpers/secrets.py`, `prompts/agent.system.secrets.md`,
  `docs/guides/usage.md`, `docs/guides/memory.md`)
- https://github.com/openinterpreter/open-interpreter
- https://code.claude.com/docs/en/skills
- https://code.claude.com/docs/en/sub-agents
- https://code.claude.com/docs/en/hooks
- https://github.com/anthropic-experimental/sandbox-runtime
- https://learn.chatgpt.com/docs/sandboxing
- https://github.com/openai/codex/blob/main/codex-rs/linux-sandbox/README.md
- https://arxiv.org/abs/2503.18813 and https://arxiv.org/html/2503.18813v2
- https://github.com/google-research/camel-prompt-injection
- https://simonwillison.net/2023/Apr/25/dual-llm-pattern/
- https://arxiv.org/abs/2506.08837
- https://simonwillison.net/2025/Jun/13/prompt-injection-design-patterns/
- https://ai.meta.com/blog/practical-ai-agent-security/
- https://docs.openclaw.ai/gateway/security
- https://docs.openclaw.ai/gateway/sandboxing
- https://github.com/qwibitai/nanoclaw
- https://github.com/nearai/ironclaw

Not verified:

- Hermes' "LLM summarization" in session search: the memory page contradicts the landing page.
- Default network settings of the Hermes docker backend.
- How OpenHands exports a patch.
- What Letta dreaming is allowed to edit.
- Whether llama.cpp serves Claude Code's API well enough.
- Exact ClawHub skill-vetting process.
