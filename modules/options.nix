{ lib, pkgs, ... }:
let
  inherit (lib) mkOption mkEnableOption types;
  inherit (types) str;
  nullStr = types.nullOr types.str;
in
{
  options.services.oracle = {
    enable = mkEnableOption "oracle, a local llm server with an agent";

    user = mkOption {
      type = str;
      description = "My login: gets the agent's groups, the mail backup and the models.";
    };
    python = mkOption {
      type = types.package;
      default = pkgs.python3;
      defaultText = lib.literalExpression "oracle's own nixpkgs' python3";
      description = "The agent's python, from oracle's nixpkgs pin so the deps are what its checks ran with.";
    };
    owner = mkOption {
      type = str;
      default = "Kirols";
      description = "What the agent calls me in its prompts.";
    };

    interface = mkOption {
      type = str;
      description = "The wired nic every port is opened on.";
      example = "enp0s31f6";
    };
    remoteInterfaces = mkOption {
      type = types.listOf str;
      default = [ ];
      description = "Other interfaces the models and speech are open on (tailscale0), still only for trusted peers.";
    };
    address = mkOption {
      type = str;
      description = "Oracle's own lan address (the selftest checks loopback through it too).";
    };
    hostNames = mkOption {
      type = types.listOf str;
      default = [ ];
      description = "Names clients reach oracle by, for the tool servers' host check.";
      example = [ "oracle.localdomain" ];
    };
    lan = mkOption {
      type = str;
      description = "The lan, the tool servers and wyoming only talk to it.";
      example = "10.5.0.0/16";
    };
    vpn = mkOption {
      type = types.listOf str;
      default = [ ];
      description = "Vpn clients: ssh, the models and speech, not the tool servers.";
    };
    trusted = mkOption {
      type = types.listOf str;
      readOnly = true;
      description = "lan ++ vpn.";
    };

    ntfy = {
      url = mkOption {
        type = nullStr;
        default = null;
        description = "ntfy server for pushes, approvals and the doctor. Null: only the inbox.";
      };
      topic = mkOption {
        type = str;
        default = "oracle";
      };
      address = mkOption {
        type = nullStr;
        default = null;
        description = "The ntfy host's ip, the only lan address the pushers may reach.";
      };
    };
    approvalUrl = mkOption {
      type = nullStr;
      default = null;
      description = "Public base of the approval routes (/tools and /net under it), for the phone's buttons.";
      example = "https://oracle.example.org";
    };

    calendarUrl = mkOption {
      type = nullStr;
      default = null;
      description = "An ics-merger style json feed of my calendars.";
    };
    mealieUrl = mkOption {
      type = nullStr;
      default = null;
    };
    weather = {
      latitude = mkOption {
        type = str;
        description = "Coarse, the city not the house.";
      };
      longitude = mkOption { type = str; };
    };

    mail = {
      enable = mkEnableOption "the pull-only mail backup and the agent's mail tools";
      accounts = mkOption {
        default = { };
        description = "Accounts to back up, by name (the credential is mail-oauth-<name>).";
        type = types.attrsOf (
          types.submodule {
            options = {
              address = mkOption { type = str; };
              host = mkOption { type = str; };
              patterns = mkOption {
                type = types.listOf str;
                default = [ "*" ];
              };
            };
          }
        );
      };
    };

    github = {
      enable = mkEnableOption "github attention, repo mirrors and fix workspaces (needs github-token-*)";
      skillsRepo = mkOption {
        type = nullStr;
        default = null;
        description = "One of my repos with skills/<name>/SKILL.md that oracle may open skill prs against.";
        example = "kero0/skills";
      };
    };

    memory = {
      ask = mkOption {
        type = types.bool;
        default = true;
        description = "Every change oracle makes to memory waits for my yes. Off: only after a conversation read mail or the web.";
      };
      coreMax = mkOption {
        type = types.int;
        default = 2000;
        description = "How much of memory/core.md goes in every home conversation.";
      };
    };

    voice.enable = mkEnableOption "whisper, piper, openwakeword and the openai speech api";

    llama = {
      package = mkOption {
        type = types.package;
        default = pkgs.llama-cpp;
        description = "llama.cpp, with cuda if there's a gpu.";
      };
      threads = mkOption {
        type = types.int;
        default = 6;
      };
      gpu = mkOption {
        type = types.bool;
        default = true;
        description = "Give llama-server the nvidia device nodes.";
      };
      parallel = mkOption {
        type = types.int;
        default = 1;
        description = "Slots per chat model, so subagents can run at once. Each gets ctx-size / parallel.";
      };
      model = mkOption {
        type = str;
        default = "gemma-4-26b";
        description = "The jobs' and chat's default model.";
      };
      models = mkOption {
        type = types.attrsOf types.attrs;
        default = { };
        description = "Chat models by name: repo, file, optional mmproj, and server (preset keys).";
      };
      auxModels = mkOption {
        type = types.attrsOf types.attrs;
        default = { };
        description = "Embeddings and reranking on the cpu, same shape as models.";
      };
    };

    jobs = mkOption {
      default = { };
      description = "Scheduled jobs. Each only gets the tools it lists.";
      type = types.attrsOf (
        types.submodule {
          options = {
            enable = mkOption {
              type = types.bool;
              default = true;
            };
            schedule = mkOption {
              type = nullStr;
              default = null;
              description = "OnCalendar; null when something else starts it.";
            };
            after = mkOption {
              type = nullStr;
              default = null;
              description = "What starts it instead of a timer, for `oracle-agent jobs`.";
            };
            title = mkOption { type = str; };
            quiet = mkOption {
              type = types.bool;
              default = false;
            };
            tools = mkOption {
              type = types.listOf str;
              default = [ ];
            };
            skills = mkOption {
              type = types.listOf str;
              default = [ ];
              description = "Skills whose instructions go in the prompt.";
            };
            prompt = mkOption {
              type = types.lines;
              default = "";
            };
            deliver = mkOption {
              type = types.enum [
                "notify"
                "none"
              ];
              default = "notify";
            };
            extra = mkOption {
              type = types.attrs;
              default = { };
              description = "Passed to the runner as is: first, first_only, priority, model, max_tokens, max_steps, subagents.";
            };
          };
        }
      );
    };

    skillSources = mkOption {
      default = { };
      description = ''
        Repos of skills, each a dir of <name>/SKILL.md dirs. Every skill in
        them is used unless include or exclude say otherwise. A name in two
        sources comes from the one with the lower priority.
      '';
      example = lib.literalExpression ''
        {
          anthropic = {
            src = inputs.anthropic-skills;
            exclude = [ "slack-gif-creator" ];
          };
        }
      '';
      type = types.attrsOf (
        types.submodule {
          options = {
            enable = mkOption {
              type = types.bool;
              default = true;
            };
            src = mkOption { type = types.path; };
            path = mkOption {
              type = str;
              default = "skills";
              description = "Where the skill dirs are in src.";
            };
            include = mkOption {
              type = types.nullOr (types.listOf str);
              default = null;
              description = "Only these, or null for all of them.";
            };
            exclude = mkOption {
              type = types.listOf str;
              default = [ ];
            };
            priority = mkOption {
              type = types.int;
              default = 100;
            };
          };
        }
      );
    };

    skills = mkOption {
      type = types.attrsOf types.path;
      default = { };
      description = ''
        Skills (a directory with a SKILL.md), pinned in the store. Easiest from
        a fetchFromGitHub: `pdf = "''${anthropic-skills}/skills/pdf";`.
      '';
    };

    sandbox = {
      enable = mkEnableOption "running commands in fix workspaces, offline, in a throwaway unit" // {
        default = true;
      };
      packages = mkOption {
        type = types.listOf types.package;
        default = with pkgs; [
          bashInteractive
          coreutils
          diffutils
          findutils
          gawk
          git
          gnugrep
          gnumake
          gnused
          gnutar
          gzip
          python3
          nodejs
          gcc
          nix
          procps
        ];
        description = "What's on PATH in the sandbox. There's no network, so this is the toolchain.";
      };
      memory = mkOption {
        type = str;
        default = "4G";
      };
      timeout = mkOption {
        type = types.int;
        default = 600;
        description = "Seconds before a run is killed.";
      };
    };

    chat = {
      enable = mkEnableOption "the matrix chat bot";
      homeserver = mkOption {
        type = str;
        description = "Client-server api base, lan side.";
        example = "https://matrix.example.org";
      };
      homeserverAddress = mkOption {
        type = str;
        description = "The homeserver's (or its proxy's) lan ip, the only lan address the bot may reach.";
      };
      reflectAfter = mkOption {
        type = types.int;
        default = 1800;
        description = "Seconds a conversation is quiet before oracle looks back over it for what to remember (as proposals), 0 for never.";
      };
      helpers = mkOption {
        type = types.int;
        default = 2;
        description = "How many helpers (subagents) a chat turn may start at once, 0 for none.";
      };
      helperModel = mkOption {
        type = nullStr;
        default = null;
        description = "Optional model name for subagent helpers (null uses the conversation's model so llama-server doesn't evict it).";
      };
      reflectModel = mkOption {
        type = nullStr;
        default = null;
        description = "Optional fast model name for background conversation reflection (after() runs once idle).";
      };
      allowedUsers = mkOption {
        type = types.listOf str;
        description = "Matrix ids the bot listens to, everyone else is ignored.";
        example = [ "@kirols:example.org" ];
      };
    };

    remoteChat = {
      enable = mkEnableOption "isolated remote-model Matrix chat (Copilot CLI in bwrap + optional vpn-netns)";
      package = mkOption {
        type = types.package;
        default = pkgs.github-copilot-cli;
        defaultText = lib.literalExpression "pkgs.github-copilot-cli";
        description = "Remote coding CLI package (e.g. pkgs.github-copilot-cli).";
      };
      homeserver = mkOption {
        type = str;
        default = "";
        description = "Matrix client-server API base reachable from the remote chat's network namespace.";
        example = "https://matrix.example.org";
      };
      allowedUsers = mkOption {
        type = types.listOf str;
        default = [ ];
        description = "Matrix IDs the remote chat bot listens to.";
      };
      roomName = mkOption {
        type = str;
        default = "oracle (remote)";
        description = "Name of the DM room created on first start.";
      };
      model = mkOption {
        type = nullStr;
        default = "auto";
        description = "Default Copilot model name (\"auto\" lets Copilot pick automatically).";
      };
      vpnNamespace = mkOption {
        type = nullStr;
        default = null;
        description = "Optional vpn-netns namespace name (joins /run/netns/vpn-<name> and binds its resolv.conf).";
        example = "copilot";
      };
      reposDir = mkOption {
        type = nullStr;
        default = "/srv/repos/mirrors";
        description = "Read-only mirrored GitHub repos directory mounted at /repos inside the bwrap sandbox.";
      };
      handoffDir = mkOption {
        type = str;
        default = "/var/lib/oracle-handoff";
        description = "One-way dropbox written by !handoff / oracle-handoff and mounted read-only at /handoff in the remote sandbox.";
      };
      outboxDir = mkOption {
        type = str;
        default = "/var/lib/oracle-outbox";
        description = "Writable outbox mounted at /outbox in the remote sandbox for patches and cloned repos to inspect/apply over SSH.";
      };
      allowNix = mkOption {
        type = types.bool;
        default = true;
        description = "Allow the remote sandbox to use nix (nix shell/build/develop) via nix-daemon (allowed-users, not trusted-users).";
      };
      extraPackages = mkOption {
        type = types.listOf types.package;
        default = with pkgs; [
          bashInteractive
          coreutils
          curl
          fd
          gh
          git
          jq
          ripgrep
        ];
        description = "Tools available on PATH inside the remote chat bwrap sandbox.";
      };
      timeout = mkOption {
        type = types.int;
        default = 600;
        description = "Seconds before a single Copilot CLI turn is killed.";
      };
      memory = mkOption {
        type = str;
        default = "2G";
        description = "MemoryMax for oracle-remote-chat.service.";
      };
    };

    doctor.extraChecks = mkOption {
      type = types.lines;
      default = "";
      description = "More bash for oracle-doctor, with its ok, warn and fail.";
    };
  };
}
