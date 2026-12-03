{
  private = [
    "10.0.0.0/8"
    "172.16.0.0/12"
    "192.168.0.0/16"
    "169.254.0.0/16"
    "100.64.0.0/10"
    "fc00::/7"
    "fe80::/10"
    "0.0.0.0/8"
    "224.0.0.0/4"
    "255.255.255.255/32"
  ];

  # the nix daemon builds outside any unit's policy, dbus can start
  # things, and the btrfs top level is every file again
  hidden = [
    "-/nix/var/nix/daemon-socket"
    "-/run/dbus/system_bus_socket"
    "-/run/btrfs-root"
  ];

  hardening = {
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
    UMask = "0007";
    InaccessiblePaths = [
      "-/nix/var/nix/daemon-socket"
      "-/run/dbus/system_bus_socket"
      "-/run/btrfs-root"
    ];
  };
}
