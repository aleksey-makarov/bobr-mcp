# qemu.json v1 for bobr-qemu-mcp

`vm_create` takes the **absolute path** to a JSON file on the server.
The file selects a boot profile, three built artifacts, RAM and vCPUs.
The server does not run `run-qemu.sh`.

## Generate the file

With versions of `bobr-recipes` that provide `mk_qemu_json`, generation is
opt-in (default `false`). Set it at the **top level** of the store's
`bobr.values.ncl`. For example, to build and boot the plain image:

```nickel
{
  build.goals = ["qemu_image", "initrd", "linux_bzimage"],
  qemu = 'plain,
  mk_qemu_json = true,
}
```

From the store directory, generate the configuration and build the goals:

```sh
bobr-config --generate ./bobr.ncl
bobr ./request.json
```

Generation writes `qemu.json` alongside `request.json` without requiring
the artifacts to exist. Build them before calling
[`vm_create`](README.md#example-session). Regenerate after changing the
profile. Setting `mk_qemu_json = false` skips generation but **does not
delete an existing file**. The manual `run-qemu.sh` works independently
of the JSON file; editing the JSON does not change a manual launch.

## Profiles and generated values

The Nickel `qemu` enum defaults to `'gnome`. It **does not change**
`build.goals`. Choose the matching image goal below and keep `initrd` and
`linux_bzimage` for all three profiles.

| `qemu` | Image goal | `rootfs` | `memory_mib` | `smp` |
| --- | --- | --- | ---: | ---: |
| `'plain` | `qemu_image` | `object-refs/qemu-image/erofs-rootfs.erofs` | 2048 | 2 |
| `'weston` | `qemu_weston_image` | `object-refs/qemu-weston-image/erofs-rootfs.erofs` | 4096 | 2 |
| `'gnome` | `qemu_gnome_image` | `object-refs/qemu-gnome-image/erofs-rootfs.erofs` | 4096 | 2 |

The plain example produces:

```json
{
  "version": 1,
  "variant": "plain",
  "kernel": "object-refs/linux-bzimage/bzImage",
  "initrd": "object-refs/initrd/initramfs.img",
  "rootfs": "object-refs/qemu-image/erofs-rootfs.erofs",
  "memory_mib": 2048,
  "smp": 2
}
```

## Validation at VM creation

The file must be a JSON object of at most 65,536 bytes. Each of the seven
keys above must occur exactly once. The server rejects extra keys and
does not fill in missing values from the generator defaults.

- `version` must be the integer `1`.
- `variant` must be the string `"plain"`, `"weston"` or `"gnome"`.
- `kernel`, `initrd` and `rootfs` must be nonempty relative path strings.
  The generated names are examples, not required filenames.
- `memory_mib` (RAM in MiB) and `smp` (vCPUs) must be positive integers.
  Booleans and floating-point numbers are not integers. The request must
  also fit the service's remaining VM, RAM and vCPU budgets.

The [server's launch profile](../docs/DESIGN.md#launch-profiles) controls
QEMU options, the kernel command line, display, networking, writable disks
and sockets. These are not JSON settings.

## Paths and symlinks

The server resolves the configuration file's symlinks **first**. Artifact
paths start in the directory of the real JSON file, not the directory of
the link or the server's working directory. For example, if
`/srv/bobr/store/qemu.json` links to `../target/settings.json`, the example
above looks for the kernel at `/srv/bobr/target/object-refs/linux-bzimage/bzImage`.

The resolved configuration and each resolved artifact must be readable,
nonempty regular files under allowed roots. The roots may differ. If
`object-refs` links into a separate object tree, allow that tree too:
repeat [`--store`](README.md#run) or list the roots in
[`services.bobr-qemu-mcp.stores`](README.md#nixos). Allowing only the
directory containing a symlink does not authorize an outside target.

Each `vm_create` follows the current links and returns the resolved paths
in `artifacts`. Retargeting `object-refs` affects later launches, not the
paths already selected. Keep those files available and immutable: the
server does not pin objects against garbage collection or protect them
from concurrent writers. Use trusted stores.
