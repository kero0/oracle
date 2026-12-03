{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.oracle;
  inherit (cfg.llama) models auxModels;
  llama-cpp = cfg.llama.package;
  port = 8012;
  dir = "/var/lib/llama/models";

  # rag for open webui (auxModels), on the cpu in their own server so they never push the
  # chat model out of vram
  auxPort = 8013;
  auxPresets = pkgs.writeText "llama-aux-presets.ini" (
    lib.generators.toINI { } (
      {
        "*" = {
          n-gpu-layers = 0;
          threads = 4;
        };
      }
      // lib.mapAttrs (_: m: { model = "${dir}/${m.repo}/${m.file}"; } // m.server) auxModels
    )
  );
  allModels = models // auxModels;

  presets = pkgs.writeText "llama-presets.ini" (
    lib.generators.toINI { } (
      {
        "*" = {
          jinja = true;
          flash-attn = "on";
          cache-type-k = "q8_0";
          cache-type-v = "q8_0";
          # the experts are memory bound: 4, 5, 6 and 8 threads all gave
          # 1180 / 25.5 t/s on gemma, so leave two cores for whisper and the
          # agent while a model's busy
          threads = cfg.llama.threads;
        };
      }
      // lib.mapAttrs (
        _: m:
        {
          model = "${dir}/${m.repo}/${m.file}";
        }
        // lib.optionalAttrs (m ? mmproj) {
          mmproj = "${dir}/${m.repo}/${m.mmproj}";
          no-mmproj-offload = true;
        }
        // lib.optionalAttrs (cfg.llama.parallel > 1) { parallel = cfg.llama.parallel; }
        // m.server
      ) models
    )
  );
  inherit (import ./lib.nix) private hidden;

  sandbox = {
    ProtectSystem = "strict";
    ProtectHome = true;
    PrivateTmp = true;
    NoNewPrivileges = true;
    CapabilityBoundingSet = "";
    RestrictAddressFamilies = [
      "AF_INET"
      "AF_INET6"
      "AF_UNIX"
      "AF_NETLINK"
    ];
    RestrictNamespaces = true;
    RestrictRealtime = true;
    RestrictSUIDSGID = true;
    LockPersonality = true;
    ProtectKernelTunables = true;
    ProtectKernelModules = true;
    ProtectKernelLogs = true;
    ProtectControlGroups = true;
    ProtectClock = true;
    ProtectHostname = true;
    ProtectProc = "invisible";
    SystemCallArchitectures = "native";
    SystemCallFilter = [
      "@system-service"
      "~@privileged"
    ];
    ReadWritePaths = [ "/var/lib/llama" ];
    InaccessiblePaths = hidden;
  };
in
{
  config = lib.mkIf cfg.enable {
    users = {
      users.llama = {
        isSystemUser = true;
        group = "llama";
        home = "/var/lib/llama";
      };
      groups.llama = { };
    };
    environment.systemPackages = [ llama-cpp ];
    # for oracle-doctor
    environment.etc."oracle/models".text = lib.concatStringsSep "\n" (
      lib.unique (
        lib.concatLists (
          lib.mapAttrsToList (
            _: m: [ "${dir}/${m.repo}/${m.file}" ] ++ lib.optional (m ? mmproj) "${dir}/${m.repo}/${m.mmproj}"
          ) allModels
        )
      )
    );
    # the nic (and tailscale), IPAddressAllow keeps it to trusted peers on top
    networking.firewall.interfaces = lib.genAttrs ([ cfg.interface ] ++ cfg.remoteInterfaces) (_: {
      allowedTCPPorts = [
        port
        auxPort
      ];
    });

    systemd = {
      tmpfiles.rules = [
        "d /var/lib/llama 0755 llama llama -"
        "d ${dir} 2775 llama llama -"
      ];

      # router mode, loads the requested model on demand, one at a time
      services = {
        llama-server = {
          description = "llama.cpp server";
          wantedBy = [ "multi-user.target" ];
          # its key is made there on a new host
          requires = [ "agent-secrets.service" ];
          after = [
            "network.target"
            "agent-secrets.service"
          ];
          serviceConfig = {
            ExecStart = lib.escapeShellArgs [
              "${llama-cpp}/bin/llama-server"
              "--host"
              "::"
              "--port"
              (toString port)
              "--api-key-file"
              "%d/api-key"
              "--models-preset"
              "${presets}"
              "--models-max"
              "1"
              "--sleep-idle-seconds"
              "900"
            ];
            LoadCredential = "api-key:/etc/secrets/llama-api-key";
            User = "llama";
            Group = "llama";
            Restart = "on-failure";
            # the gpu nodes and nothing else from /dev
            DevicePolicy = "closed";
            PrivateDevices = !cfg.llama.gpu;
            DeviceAllow = lib.optionals cfg.llama.gpu [
              "/dev/nvidiactl rw"
              "/dev/nvidia0 rw"
              "/dev/nvidia-uvm rw"
              "/dev/nvidia-uvm-tools rw"
              "/dev/nvidia-modeset rw"
            ];
          }
          // sandbox
          // {
            # lan only, like tang
            IPAddressDeny = "any";
            IPAddressAllow = [
              "localhost"
            ]
            ++ cfg.trusted
            ++ [
              "fe80::/10"
            ];
          };
        };

        # only fetches what's missing. not a oneshot, those hold up boot until done
        llama-aux = {
          description = "llama.cpp embeddings and reranking (cpu)";
          wantedBy = [ "multi-user.target" ];
          # its key is made there on a new host
          requires = [ "agent-secrets.service" ];
          after = [
            "network.target"
            "agent-secrets.service"
          ];
          # no gpu at all, not even a cuda context
          environment.CUDA_VISIBLE_DEVICES = "";
          serviceConfig = {
            ExecStart = lib.escapeShellArgs [
              "${llama-cpp}/bin/llama-server"
              "--host"
              "::"
              "--port"
              (toString auxPort)
              "--api-key-file"
              "%d/api-key"
              "--models-preset"
              "${auxPresets}"
              "--models-max"
              "2"
              "--sleep-idle-seconds"
              "1800"
            ];
            LoadCredential = "api-key:/etc/secrets/llama-api-key";
            User = "llama";
            Group = "llama";
            Restart = "on-failure";
            DevicePolicy = "closed";
            PrivateDevices = true;
            CPUWeight = 50;
          }
          // sandbox
          // {
            IPAddressDeny = "any";
            IPAddressAllow = [
              "localhost"
            ]
            ++ cfg.trusted;
          };
        };

        llama-models-download = {
          description = "Download the llama models";
          wantedBy = [ "multi-user.target" ];
          wants = [ "network-online.target" ];
          after = [ "network-online.target" ];
          restartIfChanged = false;
          # in the models subvolume, so not in the snapshots either
          environment.HF_HOME = "/var/lib/llama/models/.hf";
          script = lib.concatLines (
            lib.mapAttrsToList (
              _: m:
              "${pkgs.python3Packages.huggingface-hub}/bin/hf download ${m.repo} ${
                lib.escapeShellArgs ([ m.file ] ++ lib.optional (m ? mmproj) m.mmproj)
              } --local-dir ${dir}/${m.repo}"
            ) allModels
          );
          serviceConfig = sandbox // {
            # only huggingface, never the lan (and no ipv6, the lan's is global)
            IPAddressDeny = private;
            RestrictAddressFamilies = [
              "AF_INET"
              "AF_UNIX"
              "AF_NETLINK"
            ];
            Type = "exec";
            User = "llama";
            Group = "llama";
            UMask = "0002";
            Restart = "on-failure";
            RestartSec = "5min";
          };
        };
      };
    };
  };
}
