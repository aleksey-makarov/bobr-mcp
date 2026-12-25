{
  description = "MCP servers for Bobr";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";

  outputs = { nixpkgs, ... }: {
    packages.x86_64-linux = rec {
      bobr-qemu-mcp = nixpkgs.legacyPackages.x86_64-linux.callPackage ./qemu {};
      default = bobr-qemu-mcp;
    };

    nixosModules.qemu = import ./qemu/module.nix;
  };
}
