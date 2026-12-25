# Bobr QEMU MCP design

## Input contract

Both the manual launcher and the service consume the same `qemu.json`.
The server never executes a store's launcher. Example:

```json
{
  "version": 1,
  "variant": "gnome",
  "kernel": "object-refs/linux-bzimage/bzImage",
  "initrd": "object-refs/initrd/initramfs.img",
  "rootfs": "object-refs/qemu-gnome-image/erofs-rootfs.erofs",
  "memory_mib": 4096,
  "smp": 2
}
```

All seven keys are required, unique and exhaustive. Version is integer 1;
memory and CPU counts are positive integers (not booleans). Paths are
nonempty and relative to the resolved config directory. Config and final
artifacts must be nonempty readable regular files under allowed roots.
The service resolves object links at creation and records the concrete
paths in `artifacts`. Retargeting links won't change that selection.
Keep the selected objects immutable and available; there is no store GC
lease or protection against malicious concurrent writers.

`plain` defaults to 2048 MiB and `qemu-image`. `weston` and `gnome` use
4096 MiB and `qemu-<variant>-image`. All default to two CPUs. The launcher
uses KVM, host CPU, q35, virtio read-only raw EROFS and writable ext4
home, user networking and this kernel command line:

```text
root=/dev/vda ro rootfstype=erofs systemd.volatile=overlay console=ttyS0 net.ifnames=0
```

The GUI profiles use shared memfd, virtio-gpu-gl (blob, 4G hostmem,
Venus), keyboard and tablet. For a side-by-side argv comparison run
this from `qemu/`, using a self-contained store:

```sh
python3 - /srv/bobr/store/qemu.json <<'PY'
import json, sys
from pathlib import Path
from bobr_qemu_mcp.config import Boot
p = Path(sys.argv[1]).resolve()
print(json.dumps(Boot.load(p, (p.parent,)).argv(), indent=2))
PY
```

Compare with the manual launcher's argument vector for each variant.
Normalize artifact paths, the temporary home disk, console and monitor
wiring and headless output. Disk filenames escape QEMU option commas.
No arbitrary QEMU switches, executable names or socket paths come from JSON.

## Lifetime and trust

One service process owns the in-memory registry, independent of HTTP
connections. A shared bearer token, loopback bind and exact Host/Origin
checks protect the endpoint; Origin may be absent. VM IDs are opaque
handles, not authorization. This is not a tenant boundary or a sandbox
against processes running as the same Unix user. QEMU gets a private
working directory and only PATH and HOME. No TCP display port is opened.

Creation serializes budget checks and spawning. After launch, `starting`
waits for QMP capabilities, `booting` for a ttyS1 probe and `ready` means
guest Bash answered, not that a desktop is up. A wait timeout leaves the
machine running. Status and console requests count as activity; listing
doesn't. Idle shutdown skips running commands. Stop requests are idempotent:
`system_powerdown`, then `quit`, then process-group TERM and KILL. The
reason identifies the stage; unexpected exits including crashes during
shutdown are `failed` with the subprocess return code (negative for a
signal). Logs and terminal status expire after retention. Normal service
exit drains guests; systemd's mixed kill mode handles remaining processes.
There is no restart recovery.

## Observation and control

- ttyS0 and QEMU diagnostics continuously feed a bounded byte ring.
  Continue at `next_offset`. `truncated` signals eviction, not more pages.
  UTF-8 characters split at page boundaries may display as replacement text.
- Each guest serializes ttyS1 commands. The base64 Bash wrapper uses nonce
  framing and waits for the entire END status line. A failed decode or
  write returns `preparation_error` without a guest code and never runs
  the partial script. Guest Bash (5.1+) waits for the command or its
  timer and reaps both. The watchdog signals the command process group
  on expiry and reports a flag inside the frame. Only
  that flag means `timeout`; `completed` may have any code from 0 to 255.
  `transport_error` has no code: a command may already have run. Never
  replay it blindly. The wrapped input line is limited to 4095 bytes;
  response framing is bounded at 4 MiB. Timeouts are in whole seconds.
- Plain uses QMP PNG screendump. EGL headless can lack a QMP surface;
  GUI capture instead requests a full raw RFB 3.8 update on a private
  Unix VNC socket and returns PNG ImageContent. Input uses QMP. A pointer
  operation checks current dimensions against the last screenshot and
  maps pixels to 0..32767. Take a new frame after resize. Use QEMU qcodes
  for chords and printable US ASCII for typing. Successful delivery does
  not prove an application reacted.

## Integration checklist (not covered by the fake)

1. Verify the desired package is reachable in the image graph. Compare
   all three launcher profiles and check resolved artifact paths.
2. Boot plain, inspect the early log, check output and exit status, run
   a package-specific test and verify shutdown and return code.
3. For Weston and GNOME inspect actual, changing pixels in an MCP client.
   Open an application, interact, save a file and read it back over ttyS1.
4. Use two stores and reconnect clients. Stop one VM, verify the other
   still responds, exercise idle expiry and verify no orphan QEMU after
   normal and abnormal service termination.
