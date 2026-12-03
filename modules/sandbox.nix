{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.oracle;
  toolchain = pkgs.buildEnv {
    name = "oracle-sandbox-tools";
    paths = cfg.sandbox.packages;
  };
  oracle-sandbox = pkgs.writeShellScriptBin "oracle-sandbox" "exec ${cfg.python}/bin/python3 -I ${../agent/oracle_sandbox.py}";
in
{
  config = lib.mkIf (cfg.enable && cfg.github.enable && cfg.sandbox.enable) {
    # its own uid (it can't signal or ptrace agent-net), agent-net's group so
    # what it writes in a workspace stays agent-net's to commit or drop
    users.users.oracle-sandbox = {
      isSystemUser = true;
      group = "agent-net";
    };

    systemd = {
      # only agent-net can ask, one run at a time
      sockets.oracle-sandbox = {
        wantedBy = [ "sockets.target" ];
        listenStreams = [ "/run/oracle-sandbox.sock" ];
        socketConfig = {
          Accept = true;
          SocketUser = "root";
          SocketGroup = "agent-net";
          SocketMode = "0660";
          MaxConnections = 1;
        };
      };
      # root only to start the transient unit: it reads one request, checks
      # the workspace and hands a fixed set of properties to systemd-run
      services."oracle-sandbox@" = {
        description = "Run a command in an oracle workspace";
        environment = {
          SANDBOX_ROOT = "/srv/repos/workspaces";
          SANDBOX_PATH = "${toolchain}/bin";
          SANDBOX_SHELL = "${pkgs.bash}/bin/bash";
          SANDBOX_MEMORY = cfg.sandbox.memory;
          SANDBOX_TIMEOUT = toString cfg.sandbox.timeout;
          SYSTEMD_RUN = "${config.systemd.package}/bin/systemd-run";
        };
        serviceConfig = {
          ExecStart = "${oracle-sandbox}/bin/oracle-sandbox";
          StandardInput = "socket";
          StandardOutput = "socket";
          StandardError = "journal";
          ProtectSystem = "strict";
          ProtectHome = true;
          PrivateTmp = true;
          NoNewPrivileges = true;
          IPAddressDeny = "any";
          RestrictAddressFamilies = [ "AF_UNIX" ];
          SystemCallArchitectures = "native";
          TimeoutStartSec = cfg.sandbox.timeout + 60;
        };
      };
    };
  };
}
