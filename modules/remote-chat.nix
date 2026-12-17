{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.oracle;
  rc = cfg.remoteChat;
  inherit (import ./lib.nix) hardening;
  py = cfg.python.withPackages (ps: [ ps.httpx ]);
  oracle-remote-chat = pkgs.writeShellScriptBin "oracle-remote-chat" "ORACLE_LIB=${../agent} exec ${py}/bin/python3 -I ${../agent}/oracle_remote_chat.py";
  oracle-handoff = pkgs.writeShellScriptBin "oracle-handoff" ''
    set -euo pipefail
    dir=${lib.escapeShellArg rc.handoffDir}
    if [ $# -eq 0 ]; then
      name="$(date +%Y-%m-%d-%H%M%S).md"
      cat > "$dir/$name"
      chmod 0644 "$dir/$name"
      echo "Handed off stdin to /handoff/$name"
    else
      for f in "$@"; do
        base="$(date +%Y-%m-%d-%H%M%S)-$(basename -- "$f")"
        cp -- "$f" "$dir/$base"
        chmod 0644 "$dir/$base"
        echo "Handed off $f to /handoff/$base"
      done
    fi
  '';
  sandboxPath = lib.makeBinPath (
    [ rc.package ] ++ rc.extraPackages ++ lib.optional rc.allowNix config.nix.package
  );
  vpnNs = rc.vpnNamespace;
  hasVpn = vpnNs != null;
  reposDir = if cfg.github.enable && rc.reposDir != null then rc.reposDir else "";
  baseInaccessible =
    if rc.allowNix then
      lib.remove "-/nix/var/nix/daemon-socket" hardening.InaccessiblePaths
    else
      hardening.InaccessiblePaths;
in
{
  config = lib.mkIf (cfg.enable && rc.enable) {
    # dedicated user NOT in agent-clients, agent-net, agent, or mail-read:
    # zero access to oracle's local services or personal data
    users = {
      users = {
        oracle-remote-chat = {
          isSystemUser = true;
          group = "oracle-remote-chat";
        };
        ${cfg.user}.extraGroups = [
          "oracle-handoff"
          "oracle-outbox"
        ];
      };
      groups = {
        oracle-remote-chat = { };
        oracle-handoff = { };
        oracle-outbox = { };
      };
    };

    # allowed-users (NOT trusted-users) so the remote sandbox can run nix shell/build/develop
    # using normal sandboxed daemon builds without overriding substituters or sandbox settings
    nix.settings.allowed-users = lib.mkIf rc.allowNix [ "oracle-remote-chat" ];

    environment.systemPackages = [ oracle-handoff ];

    systemd.tmpfiles.rules = [
      "d ${rc.handoffDir} 2775 ${if cfg.chat.enable then "oracle-chat" else "root"} oracle-handoff -"
      "d ${rc.outboxDir} 2770 oracle-remote-chat oracle-outbox -"
    ];

    systemd.services.oracle-remote-chat = {
      description = "oracle remote-model chat (isolated sandbox)";
      wantedBy = [ "multi-user.target" ];
      requires = [
        "firewall.service"
      ]
      ++ lib.optionals hasVpn [
        "vpn-netns@${vpnNs}.service"
        "vpn-netns-tailscaled@${vpnNs}.service"
      ];
      bindsTo = lib.optionals hasVpn [
        "vpn-netns@${vpnNs}.service"
        "vpn-netns-tailscaled@${vpnNs}.service"
      ];
      after = [
        "firewall.service"
        "network-online.target"
      ]
      ++ lib.optionals hasVpn [
        "vpn-netns@${vpnNs}.service"
        "vpn-netns-tailscaled@${vpnNs}.service"
      ];
      wants = [ "network-online.target" ];
      environment = {
        REMOTE_CHAT_HOMESERVER = rc.homeserver;
        REMOTE_CHAT_ALLOWED = lib.concatStringsSep "," rc.allowedUsers;
        REMOTE_CHAT_ROOM_NAME = rc.roomName;
        REMOTE_CHAT_BWRAP = lib.getExe pkgs.bubblewrap;
        REMOTE_CHAT_COPILOT = lib.getExe rc.package;
        REMOTE_CHAT_PATH = sandboxPath;
        REMOTE_CHAT_SSL_CERT_FILE = "${pkgs.cacert}/etc/ssl/certs/ca-bundle.crt";
        REMOTE_CHAT_HANDOFF_DIR = rc.handoffDir;
        REMOTE_CHAT_OUTBOX_DIR = rc.outboxDir;
        REMOTE_CHAT_ALLOW_NIX = if rc.allowNix then "1" else "0";
        REMOTE_CHAT_TIMEOUT = toString rc.timeout;
      }
      // lib.optionalAttrs (reposDir != "") { REMOTE_CHAT_REPOS_DIR = reposDir; }
      // lib.optionalAttrs (rc.model != null) { REMOTE_CHAT_MODEL = rc.model; };

      serviceConfig =
        hardening
        // {
          ExecStart = "${oracle-remote-chat}/bin/oracle-remote-chat";
          User = "oracle-remote-chat";
          Group = "oracle-remote-chat";
          StateDirectory = "oracle-remote-chat";
          StateDirectoryMode = "0700";
          UMask = "0007";
          # credentials placed in /etc/credstore:
          # - remote-matrix-token: separate Matrix bot access token
          # - copilot-token: fine-grained GitHub PAT with Copilot Requests (+ optional read-only repo access)
          # - remote-github-token (optional): separate read-only GH_TOKEN
          ImportCredential = [
            "remote-matrix-token"
            "copilot-token"
            "remote-github-token"
          ];
          # allow unprivileged bwrap namespaces (still blocks net & cgroup)
          RestrictNamespaces = lib.mkForce [
            "user"
            "mnt"
            "pid"
            "ipc"
            "uts"
          ];
          ProcSubset = lib.mkForce "all";
          SystemCallFilter = lib.mkForce [
            "@system-service"
            "@mount"
            "unshare"
            "setns"
            "pivot_root"
            "~@clock @cpu-emulation @debug @module @obsolete @raw-io @reboot @swap"
          ];
          InaccessiblePaths = baseInaccessible ++ [
            "-/var/lib/agent-tools"
            "-/var/lib/agent-net"
            "-/var/lib/mail"
            "-/var/lib/oracle-chat"
            "-/srv/repos/workspaces"
            "-/etc/secrets"
            "-/etc/credstore"
            "-/etc/vpn-netns"
            "-/etc/oracle-agent"
          ];
          ReadOnlyPaths = [ rc.handoffDir ];
          ReadWritePaths = [ rc.outboxDir ];
          MemoryMax = rc.memory;
          Restart = "always";
          RestartSec = "10s";
        }
        // lib.optionalAttrs hasVpn {
          NetworkNamespacePath = "/run/netns/vpn-${vpnNs}";
          BindReadOnlyPaths = [
            "/run/vpn-netns/${vpnNs}/resolv.conf:/etc/resolv.conf"
          ];
        };
    };
  };
}
