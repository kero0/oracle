# oracle building blocks: Matrix, bot library, sandboxing, llama.cpp concurrency

Research date 2026-12-03. Checked against nixos-unstable at
`/nix/store/59pnz1gpkii5dk7yqicznp9b4rxcnp63-source` (`.version` = 27.05pre).
All "nixpkgs:" paths are relative to that tree. Confidence labels:
**[verified]** = read in nixpkgs or upstream docs during this research;
**[recall]** = from prior knowledge, not re-checked today.

---

## 1. Matrix homeserver on nasy

### What's in nixpkgs right now

| Server | Package | NixOS module | Version | Status |
|---|---|---|---|---|
| Synapse | `matrix-synapse` (wrapper), `matrix-synapse-unwrapped` | `services.matrix-synapse` (`nixos/modules/services/matrix/synapse.nix`) | 1.165.0 | Reference server, Element-maintained. Python, heavier, usually Postgres. [verified] |
| Conduit | `matrix-conduit` | `services.matrix-conduit` (`nixos/modules/services/matrix/conduit.nix`) | 0.10.17 | Still maintained, but development is slow and it trails on newer MSCs. [verified version / recall status] |
| conduwuit | none | none | none | **Removed.** `pkgs/top-level/aliases.nix:642` throws "upstream repository has been deleted. Consider migrating to 'matrix-conduit', 'matrix-continuwuity' or 'matrix-tuwunel'" (added 2025-08-08). [verified] |
| continuwuity | `matrix-continuwuity` | `services.matrix-continuwuity` (`nixos/modules/services/matrix/continuwuity.nix`) | 26.11.0 | Community fork of conduwuit, actively releasing. [verified] |
| tuwunel | `matrix-tuwunel` | `services.matrix-tuwunel` (`nixos/modules/services/matrix/tuwunel.nix`) | 2.0.0 | conduwuit successor with full-time staff. Its docs say it has implemented Simplified Sliding Sync and has built-in OAuth 2.0/OIDC. [verified, https://matrix-construct.github.io/tuwunel/] |
| Dendrite | (module `dendrite.nix`) | `services.dendrite` | n/a | In maintenance mode, so skip it. [recall] |
| MAS | `matrix-authentication-service` | `services.matrix-authentication-service` (`nixos/modules/services/matrix/matrix-authentication-service.nix`) | n/a | Only needed with Synapse if you want OIDC-native auth. [verified] |

**Recommendation: `services.matrix-tuwunel`. `services.matrix-continuwuity` is equally good.**
Either one is a single Rust binary with an embedded RocksDB: no Postgres and
no worker setup. Each supports native simplified sliding sync (MSC4186),
which Element X needs. The two modules have almost the same options. Both
default to `allow_registration = false`, `allow_encryption = true`,
`allow_federation = true`, and `trusted_servers = [ "matrix.org" ]`.
Synapse is the fallback if you hit a spec gap. It is heavier, but it has had
native simplified sliding sync since 1.114 [recall], so Element X works
with password login and no MAS.

### Minimal tuwunel config (nasy)

```nix
services.matrix-tuwunel = {
  enable = true;
  settings.global = {
    server_name = "matrix.lan.example";   # this goes in every MXID and can't change later
    address = [ "127.0.0.1" ];            # traefik in front
    port = [ 6167 ];
    allow_federation = false;
    trusted_servers = [ ];                # no notary lookups to matrix.org
    allow_registration = false;           # flip on once with registration_token_file to create the 2 accounts, then off again
    # registration_token_file = "/run/secrets/tuwunel-regtoken";
    allow_encryption = true;              # leave on; the bot handles E2EE (see section 2)
    max_request_size = 50000000;          # for file uploads from the bot; raise traefik's limit too
  };
};
```
Option names were checked in `nixos/modules/services/matrix/tuwunel.nix:78-160`.
The module has `settings` (freeform TOML), `environmentFile`,
`extraEnvironment` and `stateDirectory`, and asserts that
`/var/lib/${database_path}` matches `stateDirectory`. Everything else in the
upstream config reference can go in freeform:
https://matrix-construct.github.io/tuwunel/configuration.html.
For continuwuity, replace `matrix-tuwunel` with `matrix-continuwuity`.

Creating users: the first registered account becomes server admin. Open
registration with a token, register `@kirols` and `@oracle`, then set
`allow_registration = false`. After that, manage users from the admin room
(`!admin users create-user ...`) [recall].

The Synapse equivalent: `services.matrix-synapse.settings = { server_name;
enable_registration = false; federation_domain_whitelist = [ ];
trusted_key_servers = [ ]; listeners = [ ... client only, no federation
resource ... ]; }`, `services.matrix-synapse.enableRegistrationScript = true`
(the default) together with `settings.registration_shared_secret_path` for
`register_new_matrix_user`, plus a `services.postgresql` database. Option
names were checked at synapse.nix lines 601, 797, 805 and 1155.

### Traefik / LAN details that bite
- iOS needs HTTPS with a trusted certificate (ATS). Use a real cert via
  traefik ACME DNS-01 on a domain you own, or install your own CA as an iOS
  profile and fully trust it. Plain HTTP won't work in Element X.
- Serve `/.well-known/matrix/client` from traefik (or from the server's
  `well_known` config) with `{"m.homeserver":{"base_url":"https://matrix.lan.example"}}`.
  Element X uses this for discovery. Federation is off, so
  `/.well-known/matrix/server` isn't needed.
- Bot uploads: raise the body size limit both in traefik
  (`buffering.maxRequestBodyBytes`, if you use the buffering middleware) and
  in `max_request_size`.

### E2EE and the bot
- In a single-user LAN setup, unencrypted rooms are a reasonable choice,
  because the transport is TLS and the server is yours. If you go that way,
  create the DM/room with encryption off. Element X turns encryption on by
  default for new DMs; you can create the room from the bot or from Element
  Web with encryption off. Keep in mind that encryption can never be
  removed from a room once it's on.
- If you want E2EE (for example, so a backup of nasy doesn't hold plaintext
  agent transcripts), the bot needs a persistent crypto store, a stable
  device ID, and cross-signing or manual verification. Otherwise Element X
  shows "unverified device" warnings, and since 2025 its defaults may refuse
  to send keys to unverified devices [recall]. Plan to verify the bot device
  once.
- `allow_encryption = false` on tuwunel/continuwuity stops *new* encrypted
  rooms from being created. That's a blunt but effective way to force plain
  rooms.

### iOS clients
- **Element X** (iOS 18+ per https://github.com/element-hq/element-x-ios). It
  requires simplified sliding sync (MSC4186). Synapse ≥1.114, tuwunel and
  continuwuity all provide that natively, and the old sliding-sync proxy is
  dead. It does **not** require MAS: when the server doesn't advertise OIDC
  it falls back to password login [recall]. It renders threads, reactions,
  edits and files.
- **Element Classic (iOS)** still works against plain `/sync`, but it's in
  maintenance mode [recall].
- **FluffyChat** works with any server (plain sync), and supports threads
  and reactions [recall].
- Pick Element X. Your server choice has to support MSC4186, which rules out
  plain Conduit unless that has changed [recall].

---

## 2. Python bot library

| Lib | nixpkgs | Version | E2EE backend | Notes |
|---|---|---|---|---|
| **matrix-nio** | `python3Packages.matrix-nio` (`pkgs/development/python-modules/matrix-nio/default.nix`) | 0.26.0 (2026-07-23) | **vodozemac** (Rust, via `python3Packages.vodozemac` 0.10.0, `pkgs/development/python-modules/vodozemac/default.nix`, from github.com/matrix-nio/vodozemac-python) | 0.26.0 dropped libolm. The `e2e` extra is now `atomicwrites cachetools vodozemac peewee`, and existing stores migrate on load. Turn it on with `matrix-nio.override { withVodozemac = true; }` or by adding `optional-dependencies.e2e`. Asyncio-based. [verified: changelog https://raw.githubusercontent.com/matrix-nio/matrix-nio/main/CHANGELOG.md] |
| mautrix-python | `python3Packages.mautrix` (`pkgs/development/python-modules/mautrix/default.nix`) | 0.21.2 | **python-olm (libolm)**, through `withOlm`, which adds `optional-dependencies.encryption = [ base58 python-olm unpaddedbase64 pycryptodome ]` | Upstream README: "Uses libolm through python-olm for the low-level crypto." The ecosystem has moved to Go (mautrix-go), and the Python version is effectively maintenance-only [recall]. |
| python-olm / olm | `python3Packages.python-olm`, `olm` (`pkgs/by-name/ol/olm/package.nix`, 3.2.16) | n/a | n/a | `meta.knownVulnerabilities` is set: libolm is "deprecated upstream, and relies on a cryptography library that has known side-channel issues". Builds fail unless you add `permittedInsecurePackages = [ "olm-3.2.16" ]`. [verified] |

**Choice: matrix-nio 0.26.0, with `withVodozemac = true` only if you need E2EE.**
It's the only Python option in nixpkgs that does E2EE without the insecure
libolm. Its feature coverage matches what oracle needs:
- **Receiving messages**: `AsyncClient.sync_forever` plus `add_event_callback(cb, RoomMessageText)`.
  With E2EE on, Megolm events are decrypted transparently and come through
  as `RoomMessageText`.
- **Streaming-ish replies**: post an initial `m.text`, then send edits with
  `room_send` and content
  `{"msgtype":"m.text","body":"* ...","m.new_content":{...},"m.relates_to":{"rel_type":"m.replace","event_id":orig}}`.
  nio has no high-level edit helper, so you build this dict yourself (it's
  plain JSON). Throttle to roughly one edit every 1-2 s: every edit is a new
  event, and Element X collapses them into one message. In E2EE rooms each
  edit is encrypted again, which is fine.
- **Threads**: since 0.25.0 nio parses thread relations and threaded
  receipts. To post in a thread, set
  `m.relates_to = {"rel_type":"m.thread","event_id":root,"is_falling_back":true,"m.in_reply_to":{"event_id":last}}`.
  For an edit inside a thread, the `m.replace` relation goes on the edit and
  the thread relation goes inside `m.new_content`.
- **Reactions for approvals**: the `ReactionEvent` callback (added in 0.22)
  reads `m.reaction` with `m.relates_to.key` (for example the thumbs-up or
  cross emoji). To pre-seed the two choices, the bot sends `m.reaction`
  itself. Check `event.sender == "@kirols:..."` before acting on a reaction.
- **File uploads**: `client.upload(fh, content_type, filename, filesize, encrypt=room_is_encrypted)`
  returns the `mxc://` URI and, when encrypted, the `file` key info. Then send
  `m.file` / `m.image`. Authenticated media (Matrix v1.11) has been supported
  since 0.25.1.
- Caveats: release cadence is slow (about 21 months between 0.25.2 and
  0.26.0). The E2EE store is SQLite via peewee, so it needs a
  `StateDirectory` and must persist across restarts or you lose the device
  keys. That fits the existing DynamicUser + `StateDirectory=` pattern.

If you stay unencrypted, nix-env-free packaging is just
`python3.withPackages (p: [ p.matrix-nio p.mcp ])`. No crypto deps, nothing
insecure. The other route to E2EE without libolm is **pantalaimon**
(`services.pantalaimon-headless`, `nixos/modules/services/matrix/pantalaimon.nix`),
an E2EE-aware proxy that lets the bot talk plain HTTP. But pantalaimon itself
depends on matrix-nio, it isn't compatible with sliding sync, and it adds a
moving part, so it's not recommended now that nio has vodozemac.

---

## 3. Sandboxed code execution

Packages in nixpkgs: `bubblewrap` 0.13.1, `nsjail` 3.6, `gvisor` 20261116.0
(provides `runsc`), `firecracker` 1.18.0, `podman` 6.2.1. The podman module
has `virtualisation.podman.extraRuntimes` (example `[ pkgs.gvisor ]`,
`nixos/modules/virtualisation/podman/default.nix:121`). microvm.nix is an
external flake (https://github.com/microvm-nix/microvm.nix), not part of
nixpkgs. [verified]

| Option | Isolation | NixOS setup | Nix store / toolchain | Getting the diff out |
|---|---|---|---|---|
| **systemd-run transient unit** | Namespaces + seccomp + cgroups, on the shared host kernel. Strong against accidents and casual escape, and weaker than gVisor/VM against kernel 0-days. Same model as your MCP units. | Nothing to install. `systemd-run --wait --collect --pipe -p ...` from a root or polkit-allowed controller. | `TemporaryFileSystem=/:ro`, `BindReadOnlyPaths=/nix/store /etc/ssl /etc/passwd...` or `ProtectSystem=strict` (which already leaves `/nix/store` read-only). Put a prebuilt toolchain env (`buildEnv` / `nix print-dev-env` output) on `PATH`. Don't bind `/nix/var/nix/daemon-socket`. | `BindPaths=/srv/sbx/<job>/work`, then `git diff --binary` runs inside the unit and writes to `/out`. |
| **bubblewrap** | Same kernel primitives (user namespace). No cgroup limits unless you wrap it in `systemd-run --scope -p MemoryMax=`. No seccomp unless you pass `--seccomp FD`. | `pkgs.bubblewrap`; works unprivileged. | `--ro-bind /nix/store /nix/store --unshare-all --die-with-parent`. | `--bind work work` |
| **nsjail** | Namespaces + seccomp-bpf (kafel) + cgroup/rlimits in one config. Similar strength to systemd. | `pkgs.nsjail`; a protobuf config file. | `mount { src:"/nix/store" dst:"/nix/store" is_bind:true rw:false }` | bind mount |
| **gVisor (runsc)** | User-space kernel (Sentry), so the host-kernel attack surface is much smaller. The strongest non-VM option. Slower syscalls and I/O (git and test suites run noticeably slower), and some syscall gaps. | `pkgs.gvisor`. Use `runsc --rootless --network=none do <cmd>` standalone (it overlays the host root read-only) [recall], or `virtualisation.podman.extraRuntimes = [ pkgs.gvisor ]` and `podman run --runtime runsc`. | `runsc do` sees the host `/nix/store` through its overlay. With podman, use `-v /nix/store:/nix/store:ro`. | bind mount / volume |
| **firecracker / microvm.nix** | Separate guest kernel (KVM). Strongest isolation. | microvm.nix flake: `microvm.vms.<name>`, with hypervisors firecracker / cloud-hypervisor / qemu. Firecracker has no virtiofs (block devices only), so for a shared store use cloud-hypervisor or qemu with `microvm.shares` virtiofs [recall]. | `microvm.shares = [{ source="/nix/store"; mountPoint="/nix/.ro-store"; tag="ro-store"; proto="virtiofs"; }]`, so the guest closure comes straight from the host store. | virtiofs share of the work dir, or the guest pushes the patch to a socket |
| **podman rootless `--network=none`** | User namespace + seccomp + cgroups (crun). Similar to systemd, and adds the OCI image as attack surface. | `virtualisation.podman.enable`. | `-v /nix/store:/nix/store:ro` into a `scratch`/busybox image, or `nix2container`/`dockerTools` images. Mixing two models (Nix + OCI) adds complexity. | `-v work:/work` |

### Recommendation A, offline "clone, edit, test, diff": hardened systemd-run transient unit
It's the same mechanism and mental model as oracle's MCP units, there's
nothing new to package, and cgroup limits and teardown come free:

```
systemd-run --wait --collect --pipe --unit=sbx-$JOB \
  -p DynamicUser=yes -p PrivateUsers=yes -p PrivateNetwork=yes \
  -p IPAddressDeny=any -p RestrictAddressFamilies=AF_UNIX \
  -p ProtectSystem=strict -p ProtectHome=tmpfs -p PrivateTmp=yes -p PrivateDevices=yes \
  -p ProtectKernelTunables=yes -p ProtectKernelModules=yes -p ProtectKernelLogs=yes \
  -p ProtectControlGroups=yes -p ProtectProc=invisible -p ProcSubset=pid \
  -p NoNewPrivileges=yes -p CapabilityBoundingSet= -p RestrictNamespaces=yes \
  -p LockPersonality=yes -p RestrictSUIDSGID=yes \
  -p SystemCallFilter=@system-service -p SystemCallFilter=~@privileged \
  -p InaccessiblePaths=/nix/var/nix/daemon-socket -p InaccessiblePaths=/run \
  -p BindPaths=/srv/sbx/$JOB:/work -p WorkingDirectory=/work/repo \
  -p MemoryMax=4G -p MemorySwapMax=0 -p CPUQuota=200% -p TasksMax=512 -p RuntimeMaxSec=900 \
  -p Environment=PATH=$TOOLCHAIN/bin -p Environment=HOME=/work/home \
  sh -c 'run-tests; git diff --binary > /work/out.patch'
```
- Toolchain: the host realises the project's env before the job (for
  example `nix build .#devShells.x86_64-linux.default` or
  `nix print-dev-env > env.sh` on the host side), and the unit sources it.
  `/nix/store` is readable under `ProtectSystem=strict`, and blocking the
  daemon socket means the model can't build or fetch.
- Patch return: the host made the clone with `--no-checkout` plus a
  checkout. The unit writes `out.patch`. The host then runs
  `git apply --check` / `git apply` on a **separate pristine clone** and
  shows the diff for approval. Never run host-side git commands inside the
  sandbox-modified repo: a planted `.git/config` (`core.fsmonitor`,
  `core.hooksPath`, `diff.external`) runs code as the host user. You can
  also bind `.git` read-only
  (`BindReadOnlyPaths=/srv/sbx/$JOB/repo/.git:/work/repo/.git`); then the
  model can't commit, but `git diff` still works.
- To harden later against kernel escapes, keep the same interface and swap
  the runner to `runsc --rootless --network=none do`, or a microvm.nix VM
  with a virtiofs `/nix/store` share.

### Recommendation B, needs network for dependency fetching: same unit, egress only to an allowlist proxy
- Drop `PrivateNetwork`, keep `IPAddressDeny=any`, and add
  `IPAddressAllow=127.0.0.1/32` and `RestrictAddressFamilies=AF_INET AF_INET6 AF_UNIX`.
- Run the proxy on loopback: `services.squid`
  (`nixos/modules/services/networking/squid.nix`, with `acl ok dstdomain .crates.io .pypi.org files.pythonhosted.org .github.com codeload.github.com registry.npmjs.org cache.nixos.org` + `http_access allow ok` + `deny all`)
  or `services.tinyproxy` (`nixos/modules/services/networking/tinyproxy.nix`, `Filter` + `FilterDefaultDeny`). Squid can do CONNECT-by-SNI
  allowlisting without TLS interception.
- Set `HTTPS_PROXY/HTTP_PROXY/NO_PROXY=` in the unit environment.
- The part that actually provides the security is **pinning the loopback
  egress to the proxy port**. Otherwise the sandbox can reach llama-server
  and the MCP servers on 127.0.0.1. Run the sandbox under a fixed `User=sbx`
  (not DynamicUser, so iptables can match it), or match the DynamicUser
  range with `-m owner --uid-owner 61184-65519`. Then:
  `iptables -A OUTPUT -o lo -m owner --uid-owner sbx -p tcp --dport 3128 -j ACCEPT; ... -j REJECT`.
  This matches your existing owner-match scheme.
- Better split: two phases. Phase 1, "fetch", runs with network and only
  runs the lockfile-driven fetcher (`cargo fetch`, `pip download -r`,
  `npm ci --ignore-scripts`) into a cache dir. Phase 2, "edit/test", is
  Recommendation A with the cache bound read-only. Model-authored code then
  never runs with network access.
- If you need a stronger boundary while network is on: use microvm.nix with
  a tap interface whose only route goes to the proxy, or podman
  `--runtime runsc` on an `--internal` network with the proxy container
  attached.

---

## 4. Parallel subagents with llama.cpp on one 6 GB GPU

nixpkgs: `llama-cpp` 1.1.0 (`pkgs/by-name/ll/llama-cpp/package.nix`; upstream
now uses semver tags). Module: `services.llama-cpp` with freeform
`settings` that map to `--flag value`
(`nixos/modules/services/misc/llama-cpp.nix`).
`modelsDir`/`model` were renamed to `settings.models-dir` /
`settings.model`; `modelsPreset` (attrset) and `extraFlags` were removed. Use
`settings.models-preset = ./presets.ini`. `services.llama-swap`
(`nixos/modules/services/networking/llama-swap.nix`) also exists. [verified]

Flags from upstream https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md [verified]:
- `-np, --parallel N`: number of slots, default `-1` = auto.
- `-cb/--cont-batching`: continuous batching, **on by default**. Tokens
  from all active slots are decoded in one batch per step, so N concurrent
  streams cost much less than N times one stream.
- `-kvu/--kv-unified`: one KV pool shared by all sequences. Enabled by
  default when `--parallel` is auto. `--kv-unified-per-slot N`: when given
  without `-c`, the pool size is `n_parallel*N`. Without a unified KV, each
  slot gets `ctx-size / n_parallel` [recall, long-standing behaviour], so
  `-c 32768 -np 4` means 8k per slot.
- `--cache-ram` (default 8192 MiB, host RAM prompt cache),
  `--cache-idle-slots` (on), `--cache-reuse N`, `--slot-save-path`. Idle
  slots spill to RAM, which is good for agent loops that resend long system
  prompts.
- Router mode (`--models-dir` / `--models-preset`, no `-m`): requests are
  routed by the `model` field. `--models-max N` (default 4) caps
  *simultaneously loaded* models, with LRU eviction.
  `--models-memory-margin N` MiB unloads idle LRU models until the new one
  fits. "A model that is serving requests is never unloaded." Endpoints are
  `POST /models/load` and `/models/unload`. Model instances inherit the
  router's CLI args and env. Each loaded model runs as its own child
  `llama-server` [recall; the README mentions spawning children], so **two
  models really can serve at the same time**, but each holds its own
  weights and KV in VRAM. Presets are INI: `[*]` holds global keys, and
  there is one section per model. Keys are flag names without dashes
  (`n-gpu-layers`, `c`, `parallel`). Precedence: CLI > model section > `[*]`.

### Realistic concurrency on 6 GB
Rough VRAM budget, about 5.3 GB usable after the CUDA context and desktop:
- One 4B-class model at Q4_K_M uses about 2.5 GB of weights. A KV cache of
  about 2.5 GB at q8_0 KV with flash-attn on is about 32-48k total tokens for
  a GQA model (depends on the architecture). **`-np 2..4` with a 32k unified
  pool works**: 2 subagents at 16k each, or 4 at 8k. Aggregate throughput
  goes up and per-stream speed drops roughly in proportion once you're
  compute-bound.
- 7-9B at Q4 (about 4.5-5 GB of weights) leaves under 1 GB of KV, which
  fits **1 slot, maybe 2 at 4k**. Partial CPU offload (`-ngl` < all)
  destroys batching gains.
- Two models at once (for example a 4B "worker" plus a 0.6-1.7B
  "router/summariser" or a draft model) fits only if both are small. Set
  `--models-max 2` with `--models-memory-margin 300`, and set a `c` /
  `parallel` per section so the second model doesn't take a default-sized
  context. A 4B plus another 4B on 6 GB will thrash: each new load evicts
  and reloads (seconds per swap).
- Practical default: **one model, `parallel = 3`, `kv-unified = true`,
  `c = 32768` (or `kv-unified-per-slot = 12288`), `flash-attn = "on"`,
  `cache-type-k = "q8_0"`, `cache-type-v = "q8_0"`**, and route subagents to
  the same model with different system prompts. Keep a hard client-side
  semaphore equal to `parallel`. Extra requests queue in the server, but
  agents with long timeouts then look hung. Watch `GET /slots`.

```nix
services.llama-cpp.settings = {
  models-preset = ./presets.ini;   # router mode
  models-max = 2; models-memory-margin = 300;
  parallel = 3; kv-unified = true; flash-attn = "on";
  cache-type-k = "q8_0"; cache-type-v = "q8_0";
};
```
Note: `explicitBool = false` in the module means boolean `true` emits a bare
`--flag`, and `false` omits it entirely. Use the `no-` flag names
(`no-models-autoload = true`) to turn things off.
