"""Load qemu.json v1 for the MCP server and build QEMU arguments."""

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

CMDLINE = "root=/dev/vda ro rootfstype=erofs systemd.volatile=overlay console=ttyS0 net.ifnames=0"
FILES = ("kernel", "initrd", "rootfs")


def unique(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate config key")
    return obj


def checked(path: Path, roots: tuple[Path, ...]) -> Path:
    path = path.resolve(strict=True)
    if not any(path.is_relative_to(root) for root in roots):
        raise ValueError("path outside allowed stores")
    if not path.is_file() or not path.stat().st_size:
        raise ValueError("expected a nonempty regular file")
    with path.open("rb"):
        return path


@dataclass(frozen=True)
class Boot:
    variant: str
    memory_mib: int
    smp: int
    artifacts: dict[str, str]

    @classmethod
    def load(cls, config: Path, roots: tuple[Path, ...]) -> "Boot":
        path = checked(config, roots)
        if path.stat().st_size > 65536:
            raise ValueError("oversized config")
        obj = json.loads(path.read_bytes(), object_pairs_hook=unique)
        if not isinstance(obj, dict) or set(obj) != {
            "version",
            "variant",
            "memory_mib",
            "smp",
            *FILES,
        }:
            raise ValueError("expected exactly the v1 keys")
        if type(obj["version"]) is not int or obj["version"] != 1:
            raise ValueError("unsupported config version")
        if obj["variant"] not in ("plain", "weston", "gnome"):
            raise ValueError("invalid variant")
        for key in ("memory_mib", "smp"):
            if type(obj[key]) is not int or obj[key] <= 0:
                raise ValueError(f"invalid {key}")
        artifacts = {}
        for key in FILES:
            name = obj[key]
            if not isinstance(name, str) or not name or Path(name).is_absolute():
                raise ValueError(f"expected relative {key}")
            artifacts[key] = str(checked(path.parent / name, roots))
        return cls(obj["variant"], obj["memory_mib"], obj["smp"], artifacts)

    def argv(self, qemu: str = "qemu-system-x86_64") -> list[str]:
        mem = str(self.memory_mib)
        args = [qemu, "-enable-kvm", "-cpu", "host", "-smp", str(self.smp)]
        if self.variant == "plain":
            args += ["-machine", "q35", "-m", mem, "-display", "none"]
        else:
            args += [
                "-object",
                f"memory-backend-memfd,id=mem,size={mem}M,share=on",
                "-machine",
                "q35,memory-backend=mem",
                "-m",
                mem,
                "-vga",
                "none",
                "-device",
                "virtio-gpu-gl,blob=true,hostmem=4G,venus=true",
                "-display",
                "egl-headless",
                "-vnc",
                "unix:vnc.sock",
                "-device",
                "virtio-keyboard-pci",
                "-device",
                "virtio-tablet-pci",
            ]
        rootfs = self.artifacts["rootfs"].replace(",", ",,")
        return args + [
            "-kernel",
            self.artifacts["kernel"],
            "-initrd",
            self.artifacts["initrd"],
            "-drive",
            f"file={rootfs},format=raw,if=virtio,readonly=on",
            "-drive",
            "file=home.img,format=raw,if=virtio",
            "-nic",
            "user,model=virtio-net-pci",
            "-monitor",
            "none",
            "-serial",
            "stdio",
            "-serial",
            "unix:diag.sock,server=on,wait=off",
            "-qmp",
            "unix:qmp.sock,server=on,wait=off",
            "-append",
            CMDLINE,
            "-no-reboot",
        ]
