{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.oracle;
  path = lib.makeBinPath (
    [
      pkgs.coreutils
      pkgs.curl
      pkgs.gawk
      pkgs.gnugrep
      pkgs.util-linux
      config.systemd.package
    ]
    ++ lib.optional cfg.llama.gpu config.hardware.nvidia.package.bin
  );
  units = [
    "llama-server"
    "llama-aux"
    "agent-tools"
    "agent-net"
    "agent-net-proxy.socket"
    "agent-push.socket"
    "searx"
    "sshd"
  ]
  ++ lib.optionals cfg.voice.enable [
    "wyoming-faster-whisper-assist"
    "wyoming-piper-assist"
    "wyoming-openwakeword"
    "speech-api"
  ]
  ++ lib.optional cfg.llama.gpu "nvidia-persistenced"
  ++ lib.optional cfg.mail.enable "mail-sync.timer"
  ++ lib.optional (cfg.github.enable && cfg.sandbox.enable) "oracle-sandbox.socket"
  ++ lib.optional cfg.chat.enable "oracle-chat";
  # name:port of each wyoming server, from the uris in voice.nix
  wyoming =
    let
      w = config.services.wyoming;
      port = uri: lib.last (lib.splitString ":" uri);
    in
    lib.optionals cfg.voice.enable [
      "piper:${port w.piper.servers.assist.uri}"
      "whisper:${port w.faster-whisper.servers.assist.uri}"
      "openwakeword:${port w.openwakeword.uri}"
    ];
  extra = pkgs.writeText "oracle-doctor-extra" cfg.doctor.extraChecks;
  oracle-doctor = pkgs.writeShellScriptBin "oracle-doctor" ''
    export PATH=${path}:$PATH
    export ORACLE_UNITS="${lib.concatStringsSep " " units}"
    export ORACLE_WYOMING="${lib.concatStringsSep " " wyoming}"
    export ORACLE_VOICE="${lib.optionalString cfg.voice.enable config.services.wyoming.piper.servers.assist.voice}"
    export ORACLE_MODELS="$(cat /etc/oracle/models 2>/dev/null)"
    export ORACLE_GPU="${lib.optionalString cfg.llama.gpu "1"}"
    export ORACLE_DOCTOR_EXTRA="${lib.optionalString (cfg.doctor.extraChecks != "") "${extra}"}"
    ${builtins.readFile ../agent/oracle-doctor.sh}
  '';
in
{
  config = lib.mkIf cfg.enable {
    environment.systemPackages = [ oracle-doctor ];

    systemd = {
      services.oracle-doctor = {
        description = "Check oracle's health";
        environment = lib.optionalAttrs (cfg.ntfy.url != null) {
          NTFY_URL = cfg.ntfy.url;
          NTFY_TOPIC = cfg.ntfy.topic;
        };
        serviceConfig = {
          Type = "oneshot";
          ImportCredential = [ "ntfy-token" ];
        };
        # push only when something's wrong
        script = ''
          if ! out=$(${oracle-doctor}/bin/oracle-doctor); then
            echo "$out"
            t=$CREDENTIALS_DIRECTORY/ntfy-token
            [ -s "$t" ] && [ -n "''${NTFY_URL:-}" ] && printf 'header = "Authorization: Bearer %s"\n' "$(cat "$t")" |
              ${pkgs.curl}/bin/curl -s -m 10 --config - -H "Title: oracle doctor" -H "Priority: 4" \
              -d "$(echo "$out" | grep -E '^(FAIL|warn)')" "$NTFY_URL/$NTFY_TOPIC" >/dev/null
            exit 1
          fi
          echo "$out" | tail -1
        '';
      };
      timers.oracle-doctor = {
        wantedBy = [ "timers.target" ];
        timerConfig.OnCalendar = "*-*-* 03:00";
      };
    };
  };
}
