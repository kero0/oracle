{
  config,
  lib,
  pkgs,
  ...
}:
let
  # a backup of my mail: pull only, and nothing here ever deletes a message,
  # not even one that's gone from the server. mu indexes it for the agent
  root = "/var/lib/mail";
  maildir = "${root}/maildir";
  muhome = "${root}/mu";
  state = "/var/lib/mail-sync";
  cfg = config.services.oracle;
  inherit (cfg.mail) accounts;
  inherit (import ./lib.nix) private;

  # mutt_oauth2, with the tokens in a file only mail-sync can read (on luks)
  # instead of gpg: there's no gpg agent here (agent/mutt_oauth2.py has cat)
  oauth = pkgs.runCommand "mail-oauth" { } ''
    install -D ${../agent/mutt_oauth2.py} $out/bin/mail-oauth
    substituteInPlace $out/bin/mail-oauth \
      --replace-fail "#!/usr/bin/env python3" "#!${pkgs.python3}/bin/python3 -I"
  '';
  mbsync = pkgs.symlinkJoin {
    name = "isync-oauth2";
    paths = [ pkgs.isync ];
    nativeBuildInputs = [ pkgs.makeWrapper ];
    postBuild = ''
      wrapProgram $out/bin/mbsync \
        --prefix SASL_PATH : "${pkgs.cyrus_sasl.out}/lib/sasl2:${pkgs.cyrus-sasl-xoauth2}/lib/sasl2"
    '';
  };
  quote = s: ''"${s}"'';
  mbsyncrc = pkgs.writeText "mbsyncrc" (
    ''
      SyncState ${state}/sync/
    ''
    + lib.concatStrings (
      lib.mapAttrsToList (name: a: ''

        IMAPAccount ${name}
        Host ${a.host}
        User ${a.address}
        PassCmd "${oauth}/bin/mail-oauth ${state}/tokens/${name}.json"
        AuthMechs XOAUTH2
        TLSType IMAPS
        CertificateFile /etc/ssl/certs/ca-certificates.crt
        Timeout 120

        IMAPStore ${name}-far
        Account ${name}

        MaildirStore ${name}-near
        Path ${maildir}/${name}/
        Inbox ${maildir}/${name}/INBOX
        SubFolders Verbatim

        Channel ${name}
        Far :${name}-far:
        Near :${name}-near:
        Patterns ${lib.concatMapStringsSep " " quote a.patterns}
        Create Near
        Remove None
        Expunge None
        Sync PullNew PullFlags
        CopyArrivalDate yes
      '') accounts
    )
  );
  names = lib.attrNames accounts;
  # what changed with the sync, pushed. failed: the run itself failed
  report = failed: {
    description =
      if failed then
        "Tell me the mail sync failed"
      else
        "Tell me when a mail account breaks or works again";
    environment = lib.optionalAttrs (cfg.ntfy.url != null) {
      NTFY_URL = cfg.ntfy.url;
      NTFY_TOPIC = cfg.ntfy.topic;
    };
    path = [
      pkgs.coreutils
      pkgs.curl
    ];
    serviceConfig = {
      Type = "oneshot";
      ImportCredential = [ "ntfy-token" ];
      # the ntfy host, localhost for dns
      IPAddressAllow = [ "localhost" ] ++ lib.optional (cfg.ntfy.address != null) cfg.ntfy.address;
      IPAddressDeny = [ "any" ];
    };
    script = ''
      set -u
      msg=""
      report=${state}/report
      if [ -s "$report" ]; then
        msg=$(cat "$report")
        # truncated, not removed: it stays mail-sync's to write
        truncate -s 0 "$report"
      fi
      # the whole run failed (indexing, a crash), not just an account
      if ${lib.boolToString failed}; then
        msg="''${msg:+$msg
      }the mail sync failed (''${MONITOR_SERVICE_RESULT:-?}, exit ''${MONITOR_EXIT_STATUS:-?}): journalctl -u mail-sync"
      fi
      [ -z "$msg" ] && exit 0
      echo "$msg"
      t=''${CREDENTIALS_DIRECTORY:-/nonexistent}/ntfy-token
      [ -s "$t" ] && [ -n "''${NTFY_URL:-}" ] || exit 0
      printf 'header = "Authorization: Bearer %s"\n' "$(cat "$t")" |
        curl -s -m 10 --config - -H "Title: mail sync" -H "Priority: 4" -d "$msg" "$NTFY_URL/$NTFY_TOPIC" >/dev/null
    '';
  };
  # find in the backup, and take things out of it for good
  oracle-mail = pkgs.writeShellScriptBin "oracle-mail" ''
    export MU=${pkgs.mu}/bin/mu MU_HOME=${muhome} MAIL_DIR=${maildir}
    export MAIL_FORGOTTEN=${root}/forgotten MAIL_LOCK=${root}/.lock PATH=${pkgs.util-linux}/bin:$PATH
    exec ${pkgs.python3}/bin/python3 -I ${../agent/oracle_mail.py} "$@"
  '';
in
{
  config = lib.mkIf (cfg.enable && cfg.mail.enable) {
    environment.systemPackages = [ oracle-mail ];

    users = {
      users.mail-sync = {
        isSystemUser = true;
        group = "mail-sync";
        home = state;
      };
      groups = {
        mail-sync = { };
        # may read the backup and its index: the agent, me, and mail-sync outside its unit
        mail-read.members = [
          "agent"
          "mail-sync"
          cfg.user
        ];
      };
    };

    systemd = {
      tmpfiles.rules = [
        "d ${root} 0750 mail-sync mail-read -"
        "d ${maildir} 0750 mail-sync mail-read -"
        "d ${muhome} 0750 mail-sync mail-read -"
        # message ids oracle-mail forgot: only root writes it
        "f ${root}/forgotten 0640 root mail-read -"
        # oracle-mail and the sync take turns with mu
        "f ${root}/.lock 0660 mail-sync mail-read -"
      ];
      services = {
        mail-sync = {
          description = "Back up my mail and index it";
          # a deploy mid-sync would cut it off; the next run picks up the new config
          restartIfChanged = false;
          # a run that indexed starts the mail check (even if one account
          # failed, the others' mail is new), and the report either way
          unitConfig.OnSuccess = [
            "oracle-job-mail.service"
            "mail-sync-report.service"
          ];
          onFailure = [ "mail-sync-failed.service" ];
          requires = [ "firewall.service" ];
          after = [
            "network-online.target"
            "firewall.service"
          ];
          wants = [ "network-online.target" ];
          path = [
            mbsync
            pkgs.mu
            pkgs.coreutils
            pkgs.findutils
            pkgs.util-linux
            oracle-mail
          ];
          environment = {
            MAIL_ACCOUNTS = lib.concatStringsSep " " names;
            MY_ADDRESSES = lib.concatMapStringsSep " " (n: "--my-address=${accounts.${n}.address}") names;
          };
          serviceConfig = {
            Type = "oneshot";
            User = "mail-sync";
            # what it writes belongs to mail-read. not a setgid dir: RestrictSUIDSGID
            # (rightly) refuses any chmod that keeps a setgid bit
            Group = "mail-read";
            StateDirectory = "mail-sync";
            StateDirectoryMode = "0700";
            ReadWritePaths = [ root ];
            # one per account, put there by hand (see the readme)
            ImportCredential = map (n: "mail-oauth-${n}") names;
            # the first sync of a big mailbox is long, and gmail caps imap at 2.5 GB a day
            TimeoutStartSec = "6h";
            Nice = 10;
            IOSchedulingClass = "idle";
            MemoryMax = "1G";
            # the internet over ipv4 only (the lan has global ipv6), never the lan
            IPAddressAllow = [ "localhost" ];
            IPAddressDeny = private;
            RestrictAddressFamilies = [
              "AF_INET"
              "AF_UNIX"
            ];
            ProtectSystem = "strict";
            ProtectHome = true;
            PrivateTmp = true;
            PrivateDevices = true;
            NoNewPrivileges = true;
            CapabilityBoundingSet = "";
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
            ProcSubset = "pid";
            SystemCallArchitectures = "native";
            SystemCallFilter = [
              "@system-service"
              "~@privileged @resources"
            ];
            UMask = "0027";
            InaccessiblePaths = [
              "-/nix/var/nix/daemon-socket"
              "-/run/dbus/system_bus_socket"
              "-/run/btrfs-root"
              "-/var/lib/agent-tools"
              "-/var/lib/agent-net"
            ];
          };
          script = ''
            set -u
            mkdir -p -m 700 ${state}/tokens ${state}/sync
            # a token from the credstore is copied in once; after that the copy
            # here is the live one (outlook hands out a new refresh token each
            # time). a different one in the credstore replaces it
            ready=()
            for a in $MAIL_ACCOUNTS; do
              cred=''${CREDENTIALS_DIRECTORY:-/nonexistent}/mail-oauth-$a
              if [ -s "$cred" ]; then
                sum=$(sha256sum < "$cred")
                if [ ! -s ${state}/tokens/$a.json ] || [ "$(cat ${state}/tokens/$a.seed 2>/dev/null)" != "$sum" ]; then
                  install -m 600 "$cred" ${state}/tokens/$a.json
                  echo "$sum" > ${state}/tokens/$a.seed
                  echo "$a: new token from the credstore"
                fi
              fi
              if [ -s ${state}/tokens/$a.json ]; then ready+=("$a"); else echo "$a: no token yet, skipped"; fi
            done
            [ ''${#ready[@]} = 0 ] && exit 0

            rc=0
            mkdir -p -m 700 ${state}/status
            # one account at a time, so one failing doesn't hide another. what
            # changed (an account failing, or working again) goes in the report
            # mail-sync-report pushes; still failing an hour later isn't news
            for a in "''${ready[@]}"; do
              # mbsync makes the mailboxes, not the store they go in
              mkdir -p ${maildir}/$a
              if out=$(mbsync -q -c ${mbsyncrc} "$a" 2>&1); then
                now=ok
              else
                case "$out" in
                  *OVERQUOTA*) now="over gmail's daily download limit, it picks up again later" ;;
                  *PassCmd*) now="its login token was refused, authorize it again (oracle's readme, Mail)" ;;
                  *) now="$(printf '%s\n' "$out" | grep -v '^[[:space:]]*$' | tail -1 | cut -c1-200)" ;;
                esac
              fi
              [ -n "$out" ] && printf '%s\n' "$out"
              was=$(cat ${state}/status/$a 2>/dev/null || echo ok)
              if [ "$now" != "$was" ]; then
                if [ "$now" = ok ]; then echo "$a: syncing again"; else echo "$a: $now"; fi >> ${state}/report
                echo "$now" > ${state}/status/$a
              fi
            done
            # whatever did arrive gets indexed either way
            [ -d ${muhome}/xapian ] || mu init --muhome=${muhome} --maildir=${maildir} $MY_ADDRESSES
            flock ${root}/.lock mu index --muhome=${muhome} --quiet || rc=$?
            # a forgotten message can come back (moved to another folder)
            oracle-mail purge || rc=$?
            # mbsync and mu make everything 0600/0700 whatever the umask, so
            # mail-read couldn't see the backup without this
            find ${root} \( -type d ! -perm -g=rx -o -type f ! -perm -g=r -o -perm -g+s \) -exec chmod g+rX,g-s {} +
            [ "$rc" = 0 ] && date +%s > ${state}/last-ok
            exit "$rc"
          '';
        };
        # the sync can't reach nasy (no lan at all), these tell me what went
        # wrong. two units, one per trigger: a unit that's both OnSuccess and
        # OnFailure of the same unit doesn't get its result (MONITOR_*)
        mail-sync-report = report false;
        mail-sync-failed = report true;
      };
      timers.mail-sync = {
        wantedBy = [ "timers.target" ];
        timerConfig = {
          OnBootSec = "5min";
          # from the end of the last run, so a long first sync never doubles up
          OnUnitInactiveSec = "1h";
        };
      };
    };
  };
}
