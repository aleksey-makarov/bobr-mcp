"""Includes cases from bobr-recipes/tools/test/test-bobr-agent-exec-guest.py."""

import asyncio
import json
import string

import pytest

from bobr_qemu_mcp import guest
from bobr_qemu_mcp.config import Boot
from bobr_qemu_mcp.display import chord


@pytest.mark.parametrize(
    "a,b,code", [(b"", b"7\n", 7), (b"1", b"24\n", 124), (b"12", b"4\r\n", 124)]
)
async def test_fragmented_status(a, b, code):
    r = asyncio.StreamReader()
    task = asyncio.create_task(guest.receive(r, "id"))
    for chunk in [b"banner\r\nidBEGIN\r\n\xc3", b"\xa9\r\n\r\nidEND:" + a, b[:-1]]:
        r.feed_data(chunk)
        await asyncio.sleep(0)
        assert not task.done()
    r.feed_data(b"\nprompt")
    assert await task == guest.Result("completed", code, "é\r\n")


@pytest.mark.parametrize("status", [b"", b"bad", b"1_2", b"-1", b"256"])
async def test_invalid_status(status):
    r = asyncio.StreamReader()
    r.feed_data(b"idBEGIN\n\nidEND:" + status + b"\n0\n")
    with pytest.raises(ValueError):
        await guest.receive(r, "id")


async def test_empty_and_incomplete():
    r = asyncio.StreamReader()
    r.feed_data(b"idBEGIN\n\nidEND:255\nidBEGIN\n\nidEND:12")
    r.feed_eof()
    assert await guest.receive(r, "id") == guest.Result("completed", 255, "")
    with pytest.raises(EOFError):
        await guest.receive(r, "id")


def test_layout():
    for char in string.printable[:95]:
        assert chord(char)
    assert chord("?") == ["shift", "slash"]
    with pytest.raises(ValueError):
        chord("é")


@pytest.mark.parametrize(
    "key,bad",
    [
        ("version", True),
        ("version", 2),
        ("variant", "arm"),
        ("smp", 0),
        ("memory_mib", False),
        ("kernel", ""),
        ("initrd", "/tmp/init"),
        ("args", []),
    ],
)
def test_bad_config(config, key, bad):
    obj = json.loads(config.read_text())
    obj[key] = bad
    config.write_text(json.dumps(obj))
    with pytest.raises(ValueError):
        Boot.load(config, (config.parent,))


def test_paths(config, tmp_path):
    roots = (config.parent,)
    kernel = config.parent / "kernel"
    kernel.unlink()
    outside = tmp_path / "outside"
    outside.write_bytes(b"X")
    kernel.symlink_to(outside)
    with pytest.raises(ValueError):
        Boot.load(config, roots)
    with pytest.raises(ValueError):
        Boot.load(outside, roots)
    kernel.unlink()
    kernel.symlink_to("initrd")
    boot = Boot.load(config, roots)
    kernel.unlink()
    kernel.symlink_to("root,readonly=off")
    assert boot.artifacts["kernel"] == str(config.parent / "initrd")


@pytest.mark.parametrize("variant", ["plain", "weston", "gnome"])
def test_profile(config, variant):
    obj = json.loads(config.read_text())
    mem = 2048 if variant == "plain" else 4096
    config.write_text(json.dumps(dict(obj, variant=variant, memory_mib=mem)))
    args = Boot.load(config, (config.parent,)).argv()
    assert args[:6] == [
        "qemu-system-x86_64",
        "-enable-kvm",
        "-cpu",
        "host",
        "-smp",
        "2",
    ]
    assert (
        args[args.index("-append") + 1]
        == "root=/dev/vda ro rootfstype=erofs systemd.volatile=overlay console=ttyS0 net.ifnames=0"
    )
    assert args[args.index("-nic") + 1] == "user,model=virtio-net-pci"
    assert args[args.index("-m") + 1] == str(mem)
    assert args[args.index("-drive") + 1].endswith(
        "/root,,readonly=off,format=raw,if=virtio,readonly=on"
    )
    if variant == "plain":
        assert "q35" in args and "-vnc" not in args and "-device" not in args
    else:
        assert "memory-backend-memfd,id=mem,size=4096M,share=on" in args
        assert "q35,memory-backend=mem" in args
        assert "egl-headless" in args and "unix:vnc.sock" in args
        assert [args[i + 1] for i, v in enumerate(args) if v == "-device"] == [
            "virtio-gpu-gl,blob=true,hostmem=4G,venus=true",
            "virtio-keyboard-pci",
            "virtio-tablet-pci",
        ]
