{ config, lib, ... }:
let
  cfg = config.services.oracle;
  # loopback by who's asking: systemd's IPAddressAllow can't tell local
  # processes apart. the two tool servers get default deny (llama-server's
  # router children listen on random ports with no key, so a port list isn't
  # enough), everyone else keeps the per port rules
  only = {
    # its way out is searxng, nothing else here
    agent-net = [ "8888" ];
    # embeddings for semantic memory search
    agent = [ "8013" ];
    # it fetches whatever engines send back, nothing here is for it
    searx = [ ];
  }
  // lib.optionalAttrs cfg.mail.enable {
    # imap and the token endpoints are all it needs, none of them are here
    mail-sync = [ ];
  };
  # the models and tool servers: the jobs, the proxy, root and me
  ports = [
    "8012"
    "8013"
    "8014"
    "8020"
    "8021"
    "18021"
  ];
  user = name: allowed: ''
    ${lib.concatMapStringsSep "\n" (
      p: "ip46tables -A oracle-lo-new -p tcp --dport ${p} -m owner --uid-owner ${name} -j RETURN"
    ) allowed}
    ip46tables -A oracle-lo-new -p tcp --dport 53 -m owner --uid-owner ${name} -j RETURN
    ip46tables -A oracle-lo-new -p udp --dport 53 -m owner --uid-owner ${name} -j RETURN
    ip46tables -A oracle-lo-new -m owner --uid-owner ${name} -j REJECT
  '';
in
{
  config = lib.mkIf cfg.enable {
    networking.firewall = {
      # built as a new chain and swapped in once it's complete: no window without
      # rules, and if a line fails (the script is -e) the old chain stays
      extraCommands = ''
        ip46tables -N oracle-lo-new 2>/dev/null || true
        ip46tables -F oracle-lo-new
        # replies and teardown of anything already allowed
        ip46tables -A oracle-lo-new -m conntrack --ctstate ESTABLISHED,RELATED -j RETURN
        ${lib.concatStringsSep "\n" (lib.mapAttrsToList user only)}
        # builds never need the local services, only the local stub resolver
        ip46tables -A oracle-lo-new -p tcp --dport 53 -m owner --gid-owner nixbld -j RETURN
        ip46tables -A oracle-lo-new -p udp --dport 53 -m owner --gid-owner nixbld -j RETURN
        ip46tables -A oracle-lo-new -m owner --gid-owner nixbld -j REJECT
        ip46tables -A oracle-lo-new -m owner --uid-owner 0 -j RETURN
        # llama-server's router children: the ephemeral range, no key, only for the router
        ip46tables -A oracle-lo-new -p tcp --dport 32768:60999 -m owner --uid-owner llama -j RETURN
        ip46tables -A oracle-lo-new -p tcp --dport 32768:60999 -j REJECT --reject-with tcp-reset
        ${lib.concatMapStringsSep "\n" (p: ''
          ip46tables -A oracle-lo-new -p tcp --dport ${p} -m owner --gid-owner agent-clients --suppl-groups -j RETURN
          ip46tables -A oracle-lo-new -p tcp --dport ${p} -j REJECT --reject-with tcp-reset'') ports}
        ip46tables -A oracle-lo-new -p tcp --dport 8888 -j REJECT --reject-with tcp-reset
        ip46tables -I OUTPUT -o lo -j oracle-lo-new
        while ip46tables -D OUTPUT -o lo -j oracle-lo 2>/dev/null; do :; done
        ip46tables -F oracle-lo 2>/dev/null || true
        ip46tables -X oracle-lo 2>/dev/null || true
        ip46tables -E oracle-lo-new oracle-lo
      '';
    };
  };
}
