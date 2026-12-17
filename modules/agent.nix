{
  config,
  lib,
  pkgs,
  ...
}:
let
  cfg = config.services.oracle;
  inherit (import ./lib.nix) private hardening;
  py = cfg.python.withPackages (ps: [
    ps.mcp
    ps.uvicorn
    ps.starlette
    ps.httpx
  ]);
  agent-tools = pkgs.writeShellScriptBin "agent-tools" ''exec ${py}/bin/python3 -I ${../agent/agent_tools.py} "$@"'';
  agent-push = pkgs.writeShellScriptBin "agent-push" "exec ${py}/bin/python3 -I ${../agent/agent_push.py}";
  oracle-agent = pkgs.writeShellScriptBin "oracle-agent" ''exec ${py}/bin/python3 -I ${../agent/oracle_agent.py} "$@"'';
  oracle-selftest = pkgs.writeShellScriptBin "oracle-selftest" ''CURL=${pkgs.curl}/bin/curl ORACLE_ADDRESS=${cfg.address} exec ${
    cfg.python.withPackages (ps: [
      ps.mcp
      ps.httpx
      ps.wyoming
    ])
  }/bin/python3 -I -u ${../agent/oracle_selftest.py} "$@"'';

  secrets = "/etc/secrets/agent";
  inherit (cfg) lan;
  hosts = lib.concatStringsSep "," (
    cfg.hostNames
    ++ [
      config.networking.hostName
      cfg.address
      "127.0.0.1"
      "localhost"
    ]
  );
  ntfy = lib.optionalAttrs (cfg.ntfy.url != null) {
    NTFY_URL = cfg.ntfy.url;
    NTFY_TOPIC = cfg.ntfy.topic;
  };

  # skills from the store, one dir each, linked by name: the sources' (by
  # priority, then their filters) and then the ones set by name, which win
  fromSource =
    s:
    let
      dir = "${s.src}/${s.path}";
      names = lib.filter (n: builtins.pathExists "${dir}/${n}/SKILL.md") (
        lib.attrNames (lib.filterAttrs (_: kind: kind == "directory") (builtins.readDir dir))
      );
      wanted = n: (s.include == null || lib.elem n s.include) && !(lib.elem n s.exclude);
    in
    lib.genAttrs (lib.filter wanted names) (n: "${dir}/${n}");
  sources = lib.sort (a: b: a.priority > b.priority) (
    lib.filter (s: s.enable) (lib.attrValues cfg.skillSources)
  );
  allSkills = lib.foldl' (acc: s: acc // fromSource s) { } sources // cfg.skills;
  skills = pkgs.linkFarm "oracle-skills" (
    lib.mapAttrsToList (name: path: {
      inherit name path;
    }) allSkills
  );

  # two servers on purpose, each its own user: one can only talk to the lan,
  # the other only to the internet (and ntfy), so nothing can carry lan data
  # out in one process. search is with fetch, its queries leave the house too
  servers = {
    agent-tools = {
      port = 8020;
      side = "home";
      groups = [
        "notify"
        "memory"
        "skills"
        "paperless"
        "immich"
      ]
      ++ lib.optional (cfg.calendarUrl != null) "calendar"
      ++ lib.optional (cfg.mealieUrl != null) "mealie"
      ++ lib.optional cfg.mail.enable "mail";
      environment = {
        MEMORY_DIR = "/var/lib/agent-tools/memory";
        # skills from the store, then the ones I took from oracle's proposals
        SKILLS_DIRS = "${skills}:/var/lib/agent-tools/skills";
        # what the embeddings in the cache came from
        EMBED_MODEL_ID = "ggml-org/embeddinggemma-300M-GGUF/embeddinggemma-300M-Q8_0.gguf";
        GIT = "${pkgs.git}/bin/git";
        MEMORY_CORE_MAX = toString cfg.memory.coreMax;
        # semantic memory search through llama-aux
        EMBED_URL = "http://127.0.0.1:8013/v1/embeddings";
      }
      // lib.optionalAttrs (cfg.calendarUrl != null) { ICS_JSON_URL = cfg.calendarUrl; }
      // lib.optionalAttrs (cfg.mealieUrl != null) { MEALIE_URL = cfg.mealieUrl; }
      // lib.optionalAttrs cfg.mail.enable {
        # oracle's own copy of my mail (mail.nix), read only
        MAIL_DIR = "/var/lib/mail/maildir";
        MU_HOME = "/var/lib/mail/mu";
        MU = "${pkgs.mu}/bin/mu";
        MAIL_ME = lib.concatMapStringsSep "," (a: a.address) (lib.attrValues cfg.mail.accounts);
      };
      # each server only gets its own groups' credentials and its own token
      credentials = [
        "ntfy-token"
        "mealie-token"
        "paperless-token"
        "immich-key"
      ];
      token = "mcp-token-tools";
      approvals = "tools";
      loadCredentials = [ "llm-key:/etc/secrets/llama-api-key" ];
      # phone pushes; agent-net doesn't get these, it has no way to the ntfy host
      push = ntfy;
      extraConfig = lib.optionalAttrs cfg.mail.enable { SupplementaryGroups = [ "mail-read" ]; };
      ipAllow = [
        "localhost"
        lan
      ];
      ipDeny = [ "any" ];
    };
    agent-net = {
      port = 8021;
      side = "net";
      groups = [
        "search"
        "fetch"
        "weather"
        # only with its credential: reddit-app
        "reddit"
      ]
      ++ lib.optional cfg.github.enable "github"
      ++ lib.optional (cfg.github.enable && cfg.sandbox.enable) "sandbox";
      # it can't take lan connections itself (its policy blocks the lan), so
      # agent-net-proxy listens on the lan and hands them over on loopback
      internalPort = 18021;
      environment = {
        SEARXNG_URL = "http://127.0.0.1:${toString searxPort}";
        # its pushes go through agent-push, it can't reach the ntfy host itself
        NTFY_RELAY = "/run/agent-push.sock";
        WEATHER_LAT = cfg.weather.latitude;
        WEATHER_LON = cfg.weather.longitude;
        # my repos' mirrors and workspaces (btrfs subvolumes and snapshots)
        REPOS_DIR = "/srv/repos";
        GIT = "${pkgs.git}/bin/git";
        BTRFS = "${pkgs.btrfs-progs}/bin/btrfs";
        # repo_run hands its commands to oracle-sandbox (sandbox.nix)
        SANDBOX_SOCKET = "/run/oracle-sandbox.sock";
      }
      // lib.optionalAttrs (cfg.github.skillsRepo != null) { SKILLS_REPO = cfg.github.skillsRepo; };
      # no lan at all: an allow for a lan host is every vhost on it (the
      # calendar too), which would be lan data and the internet in one
      # process. its approvals wait in its inbox for oracle-agent approve
      ipAllow = [ "localhost" ];
      ipDeny = private;
      # github: the work one only ever reads the api (what needs me), the
      # personal one also mirrors my repos and pushes oracle/ branches I approve
      credentials = [
        "github-token-personal"
        "github-token-work"
        "reddit-app"
      ];
      token = "mcp-token-net";
      approvals = "net";
      loadCredentials = [ ];
      push = { };
      extraConfig = {
        # the lan has global ipv6 addresses, so no ipv6 at all out here
        RestrictAddressFamilies = lib.mkForce [
          "AF_INET"
          "AF_UNIX"
        ];
        InaccessiblePaths = hardening.InaccessiblePaths ++ [ "-/var/lib/agent-tools" ];
        ReadWritePaths = [ "/srv/repos" ];
        # git on a big repo wants more than the tool servers' usual
        MemoryMax = "1G";
        TasksMax = 128;
      };
    };
  };
  searxPort = 8888;

  jobs = lib.filterAttrs (_: j: j.enable) cfg.jobs;

  agentConfig = {
    inherit (cfg) owner;
    memory_ask = cfg.memory.ask;
    llm = {
      url = "http://127.0.0.1:8012/v1";
      credential = "llm-key";
      inherit (cfg.llama) model parallel;
    };
    servers = lib.mapAttrsToList (name: s: {
      url = "http://127.0.0.1:${toString (s.internalPort or s.port)}/mcp";
      credential = s.token;
      state = "/var/lib/${name}";
      inherit (s) side;
    }) servers;
    # usable on either side of a conversation (oracle_agent.py's Session):
    # weather's only argument is a day count, once is nothing; skills are mine
    neutral = {
      weather = 1;
      skills_list = null;
      skill_read = null;
    };
    # what they return was written by someone else: after these a
    # conversation's memory notes wait for my yes, and its replies lose links
    untrusted = [
      "calendar_events"
      "mail_search"
      "mail_read"
      "mail_new"
      "recipes_search"
      "recipe"
      "documents_search"
      "photos_search"
      "chat_history"
    ];
    chat = lib.optionalAttrs cfg.chat.enable (
      {
        inherit (cfg.chat) homeserver helpers;
        reflect_after = cfg.chat.reflectAfter;
        allowed = cfg.chat.allowedUsers;
        models = lib.attrNames cfg.llama.models;
        speech = "http://127.0.0.1:8014";
      }
      // lib.optionalAttrs (cfg.chat.helperModel != null) { helper_model = cfg.chat.helperModel; }
      // lib.optionalAttrs (cfg.chat.reflectModel != null) { reflect_model = cfg.chat.reflectModel; }
    );
    jobs = lib.mapAttrs (
      _: j:
      {
        inherit (j)
          tools
          title
          deliver
          skills
          ;
        schedule = if j.schedule != null then j.schedule else "after ${j.after}";
        prompt = j.prompt + lib.optionalString j.quiet "\nYou can stay quiet.";
      }
      // j.extra
    ) jobs;
  };
in
{
  config = lib.mkIf cfg.enable {
    # oracle doesn't build if these fail
    system.checks = [ (pkgs.callPackage ../checks.nix { python3 = cfg.python; }) ];

    users = {
      users = {
        agent = {
          isSystemUser = true;
          group = "agent";
          home = "/var/lib/agent-tools";
        };
        agent-net = {
          isSystemUser = true;
          group = "agent-net";
          home = "/var/lib/agent-net";
        };
        # pending approvals and the inbox are in both state dirs
        ${cfg.user}.extraGroups = [
          "agent"
          "agent-net"
          "agent-clients"
        ];
      };
      groups = {
        agent = { };
        agent-net = { };
        # who may talk to the tool servers and models over loopback (loopback.nix)
        agent-clients = { };
      };
    };

    environment = {
      systemPackages = [
        oracle-agent
        oracle-selftest
      ];
      etc."oracle-agent/config.json".text = builtins.toJSON agentConfig;
      variables.ORACLE_AGENT_INBOX = "/var/lib/agent-tools/inbox.jsonl:/var/lib/agent-net/inbox.jsonl";
    };
    # no safe.directory for the memory repo: the agent owns its .git, so a
    # core.fsmonitor it wrote would run as me on my next git log there
    programs.git.enable = true;

    systemd = {
      services =
        lib.mapAttrs (name: s: {
          description = "oracle ${name} (mcp)";
          wantedBy = [ "multi-user.target" ];
          # never without the loopback rules
          requires = [
            "agent-secrets.service"
            "firewall.service"
          ];
          after = [
            "agent-secrets.service"
            "firewall.service"
            "network.target"
          ];
          environment = {
            AGENT_TOOLS = lib.concatStringsSep "," s.groups;
            AGENT_HOST = if s ? internalPort then "127.0.0.1" else "0.0.0.0";
            AGENT_PORT = toString (s.internalPort or s.port);
            AGENT_PUBLIC_PORT = toString s.port;
            AGENT_ALLOWED_HOSTS = hosts;
            AGENT_STATE = "/var/lib/${name}";
            AGENT_OWNER = cfg.owner;
          }
          // lib.optionalAttrs (cfg.approvalUrl != null) {
            APPROVAL_URL = "${cfg.approvalUrl}/${s.approvals}";
          }
          // s.push
          // s.environment;
          serviceConfig =
            hardening
            // {
              ExecStart = "${agent-tools}/bin/agent-tools";
              User = if name == "agent-tools" then "agent" else name;
              Group = if name == "agent-tools" then "agent" else name;
              StateDirectory = name;
              StateDirectoryMode = "0770";
              LoadCredential = [
                "mcp-token:${secrets}/${s.token}"
                "approval-token:${secrets}/approval-token"
              ]
              ++ s.loadCredentials;
              # optional ones go in /etc/credstore and are picked up when they're there
              ImportCredential = s.credentials;
              Restart = "on-failure";
              IPAddressAllow = s.ipAllow;
              IPAddressDeny = s.ipDeny;
              MemoryMax = "512M";
              TasksMax = 64;
            }
            // s.extraConfig;
        }) servers
        // lib.mapAttrs' (
          name: _:
          lib.nameValuePair "oracle-job-${name}" {
            description = "oracle job: ${name}";
            requires = [
              "agent-tools.service"
              "firewall.service"
            ];
            after = [
              "agent-tools.service"
              "agent-net.service"
              "llama-server.service"
              "firewall.service"
            ];
            environment.ORACLE_AGENT_CONFIG = "/etc/oracle-agent/config.json";
            serviceConfig = hardening // {
              Type = "oneshot";
              ExecStart = "${oracle-agent}/bin/oracle-agent run ${name}";
              DynamicUser = true;
              LoadCredential = [
                "mcp-token-tools:${secrets}/mcp-token-tools"
                "mcp-token-net:${secrets}/mcp-token-net"
                "llm-key:/etc/secrets/llama-api-key"
              ];
              # the loopback rules only let agent-clients reach the tool servers
              SupplementaryGroups = [ "agent-clients" ];
              TimeoutStartSec = "30min";
              IPAddressAllow = [ "localhost" ];
              IPAddressDeny = [ "any" ];
            };
          }
        ) jobs
        // {
          agent-push = {
            description = "ntfy for agent-net";
            requires = [ "agent-push.socket" ];
            after = [ "agent-push.socket" ];
            environment =
              ntfy
              // lib.optionalAttrs (cfg.approvalUrl != null) {
                APPROVAL_PREFIX = "${cfg.approvalUrl}/net/approval/";
              };
            serviceConfig = hardening // {
              ExecStart = "${agent-push}/bin/agent-push";
              DynamicUser = true;
              ImportCredential = [ "ntfy-token" ];
              # the ntfy host, localhost for dns
              IPAddressAllow = [ "localhost" ] ++ lib.optional (cfg.ntfy.address != null) cfg.ntfy.address;
              IPAddressDeny = [ "any" ];
              MemoryMax = "128M";
            };
          };
          agent-net-proxy = {
            description = "lan side of agent-net";
            requires = [ "agent-net.service" ];
            after = [ "agent-net.service" ];
            serviceConfig = hardening // {
              ExecStart = "${config.systemd.package}/lib/systemd/systemd-socket-proxyd 127.0.0.1:${toString servers.agent-net.internalPort}";
              DynamicUser = true;
              SupplementaryGroups = [ "agent-clients" ];
              PrivateNetwork = false;
              IPAddressAllow = [
                "localhost"
                lan
              ];
              IPAddressDeny = [ "any" ];
            };
          };
          # my edits to the memory files and skills get committed as oracle,
          # so those repos only ever have its objects
          agent-memory-commit = {
            description = "Commit my edits to the agent's memory";
            serviceConfig = hardening // {
              Type = "oneshot";
              User = "agent";
              Group = "agent";
              ReadWritePaths = [
                "/var/lib/agent-tools/memory"
                "/var/lib/agent-tools/skills"
              ];
              IPAddressDeny = [ "any" ];
            };
            path = [ pkgs.git ];
            script = ''
              for d in /var/lib/agent-tools/memory /var/lib/agent-tools/skills; do
                [ -d "$d/.git" ] || continue
                cd "$d"
                git add -A
                git diff --cached --quiet || git -c user.name=oracle -c user.email=oracle@localhost commit -q -m "${lib.toLower cfg.owner}'s edits"
              done
            '';
          };
          # made once, never in the store
          agent-secrets = {
            description = "Create the agent's local secrets";
            serviceConfig = {
              Type = "oneshot";
              RemainAfterExit = true;
              UMask = "0077";
            };
            script = ''
              mkdir -p ${secrets}
              new() { [ -s "$1" ] || ${pkgs.openssl}/bin/openssl rand -hex 32 > "$1"; }
              new ${secrets}/mcp-token-tools
              new ${secrets}/mcp-token-net
              new ${secrets}/approval-token
                # a new host's own api key, unless one came with the install
                new /etc/secrets/llama-api-key
              [ -s ${secrets}/searx-env ] || echo "SEARX_SECRET_KEY=$(${pkgs.openssl}/bin/openssl rand -hex 32)" > ${secrets}/searx-env
            '';
          };
          searx-init = {
            requires = [ "agent-secrets.service" ];
            after = [ "agent-secrets.service" ];
          };
          # static, so the loopback rules can name it
          searx.serviceConfig = {
            DynamicUser = lib.mkForce false;
            IPAddressAllow = [ "localhost" ];
            IPAddressDeny = private;
            RestrictAddressFamilies = lib.mkForce [
              "AF_INET"
              "AF_UNIX"
            ];
          };
        };

      tmpfiles.rules = [
        "d /var/lib/agent-tools/memory 2770 agent agent -"
        # skills I accepted from oracle's proposals, mine to edit like memory
        "d /var/lib/agent-tools/skills 2770 agent agent -"
        # on /srv, its own btrfs subvolume: agent-net makes subvolumes and
        # snapshots here, and drops them (rm, then rmdir of the empty subvolume)
        "d /srv/repos 0755 agent-net agent-net -"
        "d /srv/repos/mirrors 0755 agent-net agent-net -"
        "d /srv/repos/workspaces 0750 agent-net agent-net -"
      ];
      # the only thing here that can reach the ntfy host, for agent-net's
      # pushes. it takes them over a socket only agent-net can open
      sockets.agent-push = {
        wantedBy = [ "sockets.target" ];
        listenStreams = [ "/run/agent-push.sock" ];
        socketConfig = {
          SocketGroup = "agent-net";
          SocketMode = "0660";
        };
      };
      sockets.agent-net-proxy = {
        wantedBy = [ "sockets.target" ];
        listenStreams = [ (toString servers.agent-net.port) ];
        socketConfig = {
          IPAddressAllow = [
            "localhost"
            lan
          ];
          IPAddressDeny = [ "any" ];
        };
      };

      timers = {
        agent-memory-commit = {
          wantedBy = [ "timers.target" ];
          timerConfig.OnCalendar = "*:0/15";
        };
      }
      // lib.mapAttrs' (
        name: j:
        lib.nameValuePair "oracle-job-${name}" {
          wantedBy = [ "timers.target" ];
          timerConfig = {
            OnCalendar = j.schedule;
            Persistent = false;
          };
        }
        # the rest are started by something else (the mail check by the sync)
      ) (lib.filterAttrs (_: j: j.schedule != null) jobs);
    };

    # web search for the agent, nothing tied to me goes to the engines
    services.searx = {
      enable = true;
      environmentFile = "${secrets}/searx-env";
      settings = {
        server = {
          bind_address = "127.0.0.1";
          port = searxPort;
          secret_key = "$SEARX_SECRET_KEY";
          limiter = false;
          image_proxy = false;
        };
        search = {
          formats = [
            "html"
            "json"
          ];
          safe_search = 0;
        };
        outgoing.request_timeout = 5.0;
        # brave's links come back unparsed (http:///go/...), wikidata and ddg block us
        engines =
          map
            (name: {
              inherit name;
              disabled = true;
            })
            [
              "brave"
              "wikidata"
              "duckduckgo"
            ]
          ++
            map
              (name: {
                inherit name;
                disabled = false;
              })
              [
                "startpage"
                "mojeek"
                "bing"
              ];
      };
    };

    # lan only through IPAddressAllow above
    networking.firewall.interfaces.${cfg.interface}.allowedTCPPorts = lib.mapAttrsToList (
      _: s: s.port
    ) servers;
  };
}
