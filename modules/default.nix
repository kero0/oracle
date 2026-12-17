{ config, lib, ... }:
let
  cfg = config.services.oracle;
in
{
  imports = [
    ./options.nix
    ./models.nix
    ./jobs.nix
    ./agent.nix
    ./llama.nix
    ./voice.nix
    ./mail.nix
    ./loopback.nix
    ./doctor.nix
    ./sandbox.nix
    ./chat.nix
    ./remote-chat.nix
  ];

  config = lib.mkIf cfg.enable {
    services.oracle.trusted = [ cfg.lan ] ++ cfg.vpn;

    # the nix daemon builds fixed-output derivations as nixbld, outside every
    # unit's network policy, so only wheel may ask it to
    nix.settings.allowed-users = [ "@wheel" ];

    # secrets made by hand or by nixos-anywhere keep whatever mode they came with
    systemd.tmpfiles.rules = [
      "d /etc/secrets 0700 root root -"
      "z /etc/secrets/llama-api-key 0600 root root -"
      "d /etc/credstore 0700 root root -"
      "Z /etc/credstore - root root -"
    ];

    # no cloudflare/google when dhcp hands out no dns
    services.resolved.settings.Resolve.FallbackDNS = lib.mkForce "";
  };
}
