{
  description = "oracle: a local llm server with an agent that can't leak what it reads";

  inputs = {
    nixpkgs.url = "github:nixos/nixpkgs/nixos-unstable";
    # skills: mine (oracle opens prs there) and anthropic's
    kero0-skills = {
      url = "github:kero0/skills";
      flake = false;
    };
    anthropic-skills = {
      url = "github:anthropics/skills";
      flake = false;
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      kero0-skills,
      anthropic-skills,
    }:
    let
      inherit (nixpkgs) lib;
      systems = [ "x86_64-linux" ];
      forAllSystems = f: lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
      # the smallest host that turns everything on, for the eval check
      example = nixpkgs.lib.nixosSystem {
        modules = [
          self.nixosModules.default
          {
            nixpkgs.hostPlatform = "x86_64-linux";
            boot.loader.grub.enable = false;
            fileSystems."/" = {
              device = "none";
              fsType = "tmpfs";
            };
            system.stateVersion = "26.05";
            users.users.me = {
              isNormalUser = true;
              extraGroups = [ "wheel" ];
            };
            services.oracle = {
              enable = true;
              user = "me";
              interface = "eth0";
              address = "192.168.1.10";
              lan = "192.168.1.0/24";
              llama.gpu = false;
              weather = {
                latitude = "0";
                longitude = "0";
              };
              ntfy = {
                url = "https://ntfy.example.org";
                address = "192.168.1.2";
              };
              calendarUrl = "https://calendar.example.org/merged.json";
              mail = {
                enable = true;
                accounts.me = {
                  address = "me@example.org";
                  host = "imap.example.org";
                };
              };
              github.enable = true;
              voice.enable = true;
              chat = {
                enable = true;
                homeserver = "https://matrix.example.org";
                homeserverAddress = "192.168.1.2";
                allowedUsers = [ "@me:example.org" ];
              };
            };
          }
        ];
      };
    in
    {
      nixosModules = {
        # the agent's python from this flake's nixpkgs, what the checks ran
        oracle =
          { lib, pkgs, ... }:
          {
            imports = [ ./modules ];
            services.oracle = {
              python = lib.mkDefault nixpkgs.legacyPackages.${pkgs.stdenv.hostPlatform.system}.python3;
              # a host turns one off with skillSources.<name>.enable = false,
              # or picks with include and exclude
              skillSources = {
                kero0 = {
                  src = lib.mkDefault kero0-skills;
                  priority = lib.mkDefault 0;
                };
                anthropic = {
                  src = lib.mkDefault anthropic-skills;
                  priority = lib.mkDefault 50;
                  # about anthropic or claude.ai itself
                  exclude = lib.mkDefault [
                    "academy-guide"
                    "brand-guidelines"
                    "claude-api"
                    "discernment-nudge"
                    "internal-comms"
                    "web-artifacts-builder"
                  ];
                };
              };
            };
          };
        default = self.nixosModules.oracle;
      };

      checks = forAllSystems (pkgs: {
        agent = pkgs.callPackage ./checks.nix { };
        # the skill sources and their filters: mine and anthropic's, without
        # the ones about anthropic itself
        skills =
          let
            dirs = example.config.systemd.services.agent-tools.environment.SKILLS_DIRS;
          in
          pkgs.runCommand "oracle-skills-check" { } ''
            d=${builtins.head (pkgs.lib.splitString ":" dirs)}
            for s in writing-skills skill-creator pdf; do test -f $d/$s/SKILL.md || { echo "missing $s"; exit 1; }; done
            for s in brand-guidelines claude-api; do test ! -e $d/$s || { echo "$s should be excluded"; exit 1; }; done
            touch $out
          '';
        # the sandbox and the loopback rules on a booted system
        vm = import ./vm-test.nix {
          inherit pkgs;
          module = self.nixosModules.default;
        };
        # the module evaluates on a host that isn't mine
        eval = pkgs.writeText "oracle-eval" (
          builtins.unsafeDiscardStringContext example.config.system.build.toplevel.drvPath
        );
      });

      nixosConfigurations.example = example;

      formatter = forAllSystems (pkgs: pkgs.nixfmt-tree);

      devShells = forAllSystems (pkgs: {
        default = pkgs.mkShell {
          packages = [
            (pkgs.python3.withPackages (ps: [
              ps.mcp
              ps.uvicorn
              ps.starlette
              ps.httpx
            ]))
            pkgs.git
            pkgs.mu
            pkgs.ruff
          ];
        };
      });
    };
}
