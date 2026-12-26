# bobr-mcp

Independent MCP servers for Bobr. Each server has its own package, lock
file, tests and deployment instructions.

- [bobr-qemu-mcp](qemu/): run and inspect built x86-64 images over local
  Streamable HTTP. See [image configuration](qemu/QEMU_JSON.md) and the
  [design and integration checks](docs/DESIGN.md).

## Nix flakes

On x86-64 Linux, run `nix build .#bobr-qemu-mcp` from this repository.
`nix build` selects the same package.

To use the NixOS module, add the input and module to your system flake:

```nix
{
  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-26.11";
  inputs.bobr-mcp = {
    url = "github:aleksey-makarov/bobr-mcp";
    inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = { nixpkgs, bobr-mcp, ... }: {
    nixosConfigurations.example = nixpkgs.lib.nixosSystem {
      system = "x86_64-linux";
      modules = [
        ./configuration.nix
        bobr-mcp.nixosModules.qemu
        {
          services.bobr-qemu-mcp = {
            enable = true;
            user = "builder";
            stores = [ "/srv/bobr/store" ];
            tokenFile = "/run/keys/bobr-qemu-token";
          };
        }
      ];
    };
  };
}
```

The module builds the server with the system's `pkgs` and defaults to
its `pkgs.qemu`, including overlays. Use an existing non-root account
and provision the token outside the Nix store. See the [service
instructions](qemu/README.md#nixos) for prerequisites and overrides.
