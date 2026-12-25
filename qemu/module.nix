{ config, lib, pkgs, ... }:
let
  cfg = config.services.bobr-qemu-mcp;
  positive = default: lib.mkOption { type = lib.types.ints.positive; inherit default; };
  args = [
    (lib.getExe cfg.package)
    "--host" cfg.host "--port" (toString cfg.port)
    "--runtime" "/run/bobr-qemu-mcp"
    "--token-file" "%d/token"
    "--qemu" (lib.getExe' cfg.qemuPackage "qemu-system-x86_64")
    "--max-vms" (toString cfg.maxVMs)
    "--memory-mib" (toString cfg.memoryMiB)
    "--vcpus" (toString cfg.vcpus)
    "--idle" (toString cfg.idleSeconds)
    "--retention" (toString cfg.retentionSeconds)
    "--log-bytes" (toString cfg.logBytes)
  ] ++ lib.concatMap (path: [ "--store" path ]) cfg.stores;
in {
  options.services.bobr-qemu-mcp = {
    enable = lib.mkEnableOption "local Bobr QEMU MCP service";
    package = lib.mkOption { type = lib.types.package; default = pkgs.callPackage ./default.nix {}; };
    qemuPackage = lib.mkOption { type = lib.types.package; default = pkgs.qemu; };
    host = lib.mkOption { type = lib.types.str; default = "127.0.0.1"; };
    port = lib.mkOption { type = lib.types.port; default = 8765; };
    user = lib.mkOption { type = lib.types.str; description = "Existing non-root user able to read the stores."; };
    tokenFile = lib.mkOption { type = lib.types.str; description = "Absolute bearer token file path outside the Nix store."; };
    stores = lib.mkOption { type = lib.types.nonEmptyListOf lib.types.str; description = "Absolute allowed input directories."; };
    maxVMs = positive 2;
    memoryMiB = positive 8192;
    vcpus = positive 4;
    idleSeconds = positive 900;
    retentionSeconds = positive 600;
    logBytes = positive 1048576;
  };

  config = lib.mkIf cfg.enable {
    assertions = [
      { assertion = !builtins.elem cfg.user [ "root" "0" "" ]; message = "Use a non-root QEMU service account."; }
      { assertion = lib.hasPrefix "/" cfg.tokenFile && !(lib.hasPrefix "/nix/store/" cfg.tokenFile);
        message = "Set tokenFile to a runtime secret outside the Nix store."; }
      { assertion = lib.all (lib.hasPrefix "/") cfg.stores; message = "Use absolute store directories."; }
    ];
    systemd.services.bobr-qemu-mcp = {
      description = "Bobr QEMU MCP server";
      wantedBy = [ "multi-user.target" ];
      serviceConfig = {
        User = cfg.user;
        SupplementaryGroups = [ "kvm" "render" ];
        RuntimeDirectory = "bobr-qemu-mcp";
        RuntimeDirectoryMode = "0700";
        UMask = "0077";
        LoadCredential = "token:${cfg.tokenFile}";
        ExecStart = lib.escapeShellArgs args;
        KillMode = "mixed";
        TimeoutStopSec = 90;
        Restart = "on-failure";
        NoNewPrivileges = true;
        ProtectSystem = "strict";
        PrivateTmp = true;
      };
    };
  };
}
