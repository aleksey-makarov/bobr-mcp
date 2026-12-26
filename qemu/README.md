# bobr-qemu-mcp

A local MCP server for testing **already built** Bobr images. Requires
Linux x86-64, Python 3.12+, KVM, QEMU with user networking, and
`mkfs.ext4` (e2fsprogs). For desktops use a render node, working graphics
drivers, EGL headless, VNC and virtio-gpu-gl with Venus. Use a QEMU
package containing upstream fix `baca2517`: an affected QEMU 11.1.2 can
segfault on shutdown. Always inspect `state` and `returncode`.

Before starting a VM, [generate `qemu.json` and build the matching image](QEMU_JSON.md).
The manual launcher is not required.

## Run

From `qemu/` with uv, as an unprivileged user with access to the artifacts,
KVM and (for GUI) render device:

```sh
uv sync --locked
# Provision a private, random bearer token once. Do not overwrite an existing one.
(umask 077; set -C; openssl rand -hex 32 > "$XDG_RUNTIME_DIR/bobr-token")
uv run --locked bobr-qemu-mcp --store /srv/bobr/store \
  --runtime "$XDG_RUNTIME_DIR/bobr-vms" \
  --token-file "$XDG_RUNTIME_DIR/bobr-token"
```

Repeat `--store` for other allowed roots, including external object trees.
Use a short private runtime path (Unix socket length limit). To select a
specific executable pass `--qemu /absolute/path/to/qemu-system-x86_64`.
See `--help` for resource limits. Keep secrets outside allowed stores.

Configure a Streamable HTTP client for `http://127.0.0.1:8765/mcp` and
set `Authorization: Bearer <file contents without trailing newline>` via
the client's secret facility. Use the exact configured IP and port.
One token means **one shared owner**: clients can inspect, control and
stop each other's guests. Do not expose this service through a proxy.
Guest commands run as root **inside the guest**. Use trusted images.

## Example session

Call tools with these JSON arguments, substituting the returned `vm_id`:

```text
vm_create      {"config":"/srv/bobr/store/qemu.json"}
vm_wait_ready  {"vm_id":"ID","timeout":90}
vm_console     {"vm_id":"ID","offset":0,"limit":4096}
vm_exec        {"vm_id":"ID","command":"uname -m; printf hello; exit 4"}
vm_status      {"vm_id":"ID"}
vm_stop        {"vm_id":"ID"}
```

Expect `completed` with code 4, not a transport failure. On a desktop
check the screen before and after each action. Coordinates are pixels:

```text
vm_screenshot  {"vm_id":"ID"}
vm_key         {"vm_id":"ID","keys":["ctrl","a"]}
vm_type        {"vm_id":"ID","text":"Hello!"}
vm_pointer     {"vm_id":"ID","x":100,"y":50,"action":"click"}
vm_scroll      {"vm_id":"ID","direction":"down","amount":2}
```

Reconnect and call `vm_list` with `{}` to recover IDs. See
[design](../docs/DESIGN.md) for timeouts, input and shutdown semantics.

## NixOS

Import `qemu/module.nix` in your system configuration, for example:

```nix
{ pkgs, ... }: {
  imports = [ ./bobr-mcp/qemu/module.nix ];
  services.bobr-qemu-mcp = {
    enable = true;
    user = "builder"; # existing non-root account
    stores = [ "/srv/bobr/store" ];
    tokenFile = "/run/keys/bobr-qemu-token"; # string, NOT a Nix path
    qemuPackage = pkgs.qemu; # substitute a fixed build as needed
    maxVMs = 2;
    memoryMiB = 8192;
    vcpus = 4;
    idleSeconds = 900;
    retentionSeconds = 600;
    logBytes = 1048576;
  };
}
```

Provision the token separately before service startup. The unit loads it
with systemd credentials. The account must be able to traverse the stores;
the unit adds `kvm` and `render` groups. Allow sufficient runtime filesystem
space for a sparse 1 GiB home image per VM. No persistent state is needed.

## Development

```sh
uv sync --locked
uv run --locked ruff check .
uv run --locked ruff format --check .
uv run --locked mypy
uv run --locked pytest
nix build --no-link --impure --expr \
  'let p=(builtins.getFlake "nixpkgs").legacyPackages.x86_64-linux; in p.callPackage ./default.nix {}'
```

Tests use real local sockets and `mkfs.ext4`, not KVM. Nix takes the
SDK wheel and hash from `uv.lock` and other dependencies from your
Nixpkgs revision. The Python development and CI environments use the
full uv lock.

## License

MIT or Apache-2.0, at your option. The serial client and its protocol tests
adapt [bobr-recipes at 26b30ac](https://github.com/aleksey-makarov/bobr-recipes/tree/26b30ac/tools).
See [LICENSE-MIT](LICENSE-MIT) and [LICENSE-APACHE](LICENSE-APACHE).
