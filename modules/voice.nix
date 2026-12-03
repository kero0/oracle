{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.oracle;
  speechPort = 8014;
  speech-api = pkgs.writeShellScriptBin "speech-api" "exec ${
    pkgs.python3.withPackages (ps: [
      ps.starlette
      ps.uvicorn
      ps.wyoming
      ps.python-multipart
    ])
  }/bin/python3 -I ${../agent/speech_api.py}";
  stt = 10300;
  tts = 10200;
  wake = 10400;

  # models are downloaded already, after that they never leave the lan
  offline = {
    IPAddressAllow = [
      "localhost"
      cfg.lan
      # mdns, so hass finds them
      "224.0.0.251"
      "ff02::fb"
    ];
    IPAddressDeny = [ "any" ];
    InaccessiblePaths = (import ./lib.nix).hidden;
  };

  # piper's voices come from the store, pinned, so it never has a reason to
  # go online. these are from rhasspy's catalog
  catalogRev = "a2a2ad2739cb8a08e4fca97d6d08cd635d8333b7";
  catalog = {
    "en/en_US/arctic/medium/en_US-arctic-medium" = [
      "sha256-m4A1OMPVB6jMdNjfI2FBnd2BAaSSe2xnZfhtXdn6ZaQ="
      "sha256-cyJJ7BeWhe3a2NzwPuVRTNgDJa6+YQPpX/Y1YaIZS00="
    ];
    "en/en_US/hfc_female/medium/en_US-hfc_female-medium" = [
      "sha256-Wz1uNqM6HrDlC1SQDCKRJ+MFlACIXrXo8Sj/BLMc1zw="
      "sha256-jH7XQI56N2Aq1q/0eF9E7LaWFrAVPsaiPpIHE+ulH6w="
    ];
    "en/en_US/hfc_male/medium/en_US-hfc_male-medium" = [
      "sha256-0R5AOgK99aZwyHez3Fbg4cjOzm+zAolYYxTf/cCnjLA="
      "sha256-9mhHQkrtC/mey7XXz95HwKkG9Cag2vfEbzBefSGv2IY="
    ];
    "en/en_US/lessac/medium/en_US-lessac-medium" = [
      "sha256-Xv4J5pkCGHgnr2RuGm6dJp3udp+Yd9F7FrG0buqvAZ8="
      "sha256-7+GcQXvtBV8taZCCSMa6ZQ+hNbyGiw5quz2hgdq2kKA="
    ];
    "en/en_US/lessac/high/en_US-lessac-high" = [
      "sha256-TKv3w6Y4AXE380oVFlIgMtT+PzgiioQ8ybdk3cvNngk="
      "sha256-20K5fZhZ8le8FWG47ZgOf7I5hAIFCnTd1svskxqSQS8="
    ];
    "en/en_US/mike/medium/en_US-mike-medium" = [
      "sha256-aHaGbj363H8ES8Xk+6wWxHtaHnnq7ATjuwwsbp2oqFc="
      "sha256-jG4EBmepFiRQHkswxGDvOJrTyZUWR4jIndlSIVHsvEw="
    ];
  };
  # not in the catalog, piper finds it in the data dir as a custom voice
  # (7 styles: normal, joy, storytelling, angry, sad, suprised, interrogative)
  fortune = "https://huggingface.co/fox3000foxy/piper-checkpoints-fortune-en-multi/resolve/aec96f864ddc5feea5cc80c89e7feb2d03834db8/fortune-en-multi";
  voiceFiles = base: onnx: json: [
    {
      name = "${baseNameOf base}.onnx";
      path = pkgs.fetchurl {
        url = "${base}.onnx";
        hash = onnx;
      };
    }
    {
      name = "${baseNameOf base}.onnx.json";
      path = pkgs.fetchurl {
        url = "${base}.onnx.json";
        hash = json;
      };
    }
  ];
  voices = pkgs.linkFarm "piper-voices" (
    lib.concatLists (
      lib.mapAttrsToList (
        path: h:
        voiceFiles "https://huggingface.co/rhasspy/piper-voices/resolve/${catalogRev}/${path}"
          (builtins.elemAt h 0)
          (builtins.elemAt h 1)
      ) catalog
    )
    ++
      voiceFiles fortune "sha256-lRR2hVcytOMQICV3mmNZ7/Clfg3PneB8UN7V1FbnoHk="
        "sha256-DBs0o0BlwurxiTrACd4lMA0Saxnbanxa5yuxZRNxNSM="
  );
  catalogNames = map baseNameOf (builtins.attrNames catalog);
in
{
  config = lib.mkIf (cfg.enable && cfg.voice.enable) {
    # home assistant's voice pipeline, on the cpu so llama.cpp keeps the gpu
    services.wyoming = {
      faster-whisper.servers.assist = {
        enable = true;
        uri = "tcp://0.0.0.0:${toString stt}";
        language = "en";
        model = "distil-small.en";
        device = "cpu";
      };
      # wake word on oracle for satellites that stream audio (esphome, wyoming-satellite)
      openwakeword = {
        enable = true;
        uri = "tcp://0.0.0.0:${toString wake}";
      };
      # piper offers hass all ~900 voices and downloads the one picked, with no
      # timeout and on its event loop. offline that hangs the whole server, so
      # it only knows the voices that are here and anything else fails at once
      piper.package = pkgs.wyoming-piper.overridePythonAttrs (o: {
        postInstall = (o.postInstall or "") + ''
          v=$(find $out -path '*/wyoming_piper/voices.json')
          ${lib.getExe pkgs.jq} --argjson keep '${builtins.toJSON catalogNames}' \
            'with_entries(select(.key | IN($keep[])))' $v > voices.json
          [ "$(${lib.getExe pkgs.jq} length voices.json)" = ${toString (builtins.length catalogNames)} ]
          mv voices.json $v
        '';
      });
      piper.servers.assist = {
        enable = true;
        uri = "tcp://0.0.0.0:${toString tts}";
        voice = "en_US-lessac-medium";
        extraArgs = [
          "--data-dir"
          "${voices}"
        ];
      };
    };

    # lan only, hass finds them over zeroconf
    networking.firewall.interfaces = lib.mkMerge [
      {
        ${cfg.interface} = {
          allowedTCPPorts = [
            stt
            tts
            wake
            speechPort
          ];
          allowedUDPPorts = [ 5353 ];
        };
      }
      # the phone's apps over tailscale: speech only
      (lib.genAttrs cfg.remoteInterfaces (_: {
        allowedTCPPorts = [ speechPort ];
      }))
    ];

    systemd.services = {
      # whisper and llama.cpp both want all 8 cores, voice should win
      wyoming-faster-whisper-assist = {
        serviceConfig = offline // {
          CPUWeight = lib.mkForce 500;
        };
        # its hf cache sat in its private /tmp, so every restart went to
        # huggingface again
        environment = {
          HF_HOME = lib.mkForce "/var/lib/wyoming/faster-whisper/hf";
          HF_HUB_OFFLINE = "1";
        };
      };
      wyoming-piper-assist.serviceConfig = offline;
      # openai-style /v1/audio on top of the same whisper and piper, for open webui
      speech-api = {
        description = "OpenAI-style speech api over wyoming";
        wantedBy = [ "multi-user.target" ];
        requires = [ "agent-secrets.service" ];
        after = [
          "wyoming-faster-whisper-assist.service"
          "wyoming-piper-assist.service"
          "agent-secrets.service"
        ];
        environment = {
          HOST = "0.0.0.0";
          PORT = toString speechPort;
          FFMPEG = "${pkgs.ffmpeg-headless}/bin/ffmpeg";
        };
        serviceConfig = offline // {
          # phone apps can talk to it over the vpn or tailscale
          IPAddressAllow = offline.IPAddressAllow ++ cfg.vpn;
          ExecStart = "${speech-api}/bin/speech-api";
          DynamicUser = true;
          LoadCredential = "api-key:/etc/secrets/llama-api-key";
          Restart = "on-failure";
          ProtectSystem = "strict";
          ProtectHome = true;
          PrivateTmp = true;
          PrivateDevices = true;
          NoNewPrivileges = true;
          CapabilityBoundingSet = "";
          RestrictAddressFamilies = [
            "AF_INET"
            "AF_INET6"
            "AF_UNIX"
          ];
          RestrictNamespaces = true;
          LockPersonality = true;
          ProtectKernelTunables = true;
          ProtectKernelModules = true;
          ProtectControlGroups = true;
          SystemCallArchitectures = "native";
          SystemCallFilter = [ "@system-service" ];
          MemoryMax = "1G";
        };
      };
      wyoming-openwakeword.serviceConfig = offline;
    };
  };
}
