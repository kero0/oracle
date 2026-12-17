{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.oracle;
  inherit (import ./lib.nix) hardening;
  py = cfg.python.withPackages (ps: [
    ps.mcp
    ps.httpx
  ]);
  secrets = "/etc/secrets/agent";
  oracle-chat = pkgs.writeShellScriptBin "oracle-chat" "ORACLE_LIB=${../agent} exec ${py}/bin/python3 -I ${../agent}/oracle_chat.py";
in
{
  config = lib.mkIf (cfg.enable && cfg.chat.enable) {
    # static, so it can be in agent-clients for the models and tool servers
    users = {
      users.oracle-chat = {
        isSystemUser = true;
        group = "oracle-chat";
      };
      groups.oracle-chat = { };
    };

    systemd.services.oracle-chat = {
      description = "oracle on matrix";
      wantedBy = [ "multi-user.target" ];
      requires = [
        "firewall.service"
        "agent-secrets.service"
      ];
      after = [
        "agent-secrets.service"
        "agent-tools.service"
        "agent-net.service"
        "llama-server.service"
        "firewall.service"
        "network-online.target"
      ];
      wants = [ "network-online.target" ];
      environment = {
        ORACLE_AGENT_CONFIG = "/etc/oracle-agent/config.json";
      }
      // lib.optionalAttrs cfg.remoteChat.enable {
        ORACLE_HANDOFF_DIR = cfg.remoteChat.handoffDir;
      };
      serviceConfig = hardening // {
        ExecStart = "${oracle-chat}/bin/oracle-chat";
        User = "oracle-chat";
        Group = "oracle-chat";
        SupplementaryGroups = [ "agent-clients" ];
        StateDirectory = "oracle-chat";
        StateDirectoryMode = "0700";
        UMask = "0077";
        ReadWritePaths = lib.optional cfg.remoteChat.enable cfg.remoteChat.handoffDir;
        LoadCredential = [
          "mcp-token-tools:${secrets}/mcp-token-tools"
          "mcp-token-net:${secrets}/mcp-token-net"
          "approval-token:${secrets}/approval-token"
          "llm-key:/etc/secrets/llama-api-key"
        ];
        # the bot's access token, made by hand (see the readme)
        ImportCredential = [ "matrix-token" ];
        # the homeserver and nothing else on the lan: what it says only goes
        # to me, the homeserver doesn't federate
        IPAddressAllow = [
          "localhost"
          cfg.chat.homeserverAddress
        ];
        IPAddressDeny = [ "any" ];
        RestrictAddressFamilies = lib.mkForce [
          "AF_INET"
          "AF_UNIX"
        ];
        InaccessiblePaths = hardening.InaccessiblePaths ++ [
          "-/var/lib/agent-tools"
          "-/var/lib/agent-net"
          "-/var/lib/mail"
          "-/srv/repos"
        ];
        MemoryMax = "1G";
        Restart = "always";
        RestartSec = "10s";
      };
    };
  };
}
