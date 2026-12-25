"""Local QMP control and RFB 3.8 raw framebuffer capture."""

import asyncio
import json
import string
import struct
from io import BytesIO
from pathlib import Path
from typing import Any

from PIL import Image


class QMP:
    def __init__(self, directory: Path):
        self.directory = directory
        self.lock = asyncio.Lock()
        self.writer: asyncio.StreamWriter | None = None
        self.reader: asyncio.StreamReader

    def close(self) -> None:
        if self.writer:
            self.writer.close()
            self.writer = None

    async def _exchange(self, name: str, args: dict[str, Any]) -> None:
        assert self.writer
        self.writer.write(
            json.dumps({"execute": name, "arguments": args}).encode() + b"\n"
        )
        await self.writer.drain()
        while True:
            line = await self.reader.readline()
            if not line:
                raise ConnectionError("QMP closed")
            msg = json.loads(line)
            if "event" in msg:
                continue
            if "return" not in msg:
                raise RuntimeError(f"QMP {name}: {msg.get('error')}")
            return

    async def execute(self, name: str | None = None, **args: Any) -> None:
        async with self.lock, asyncio.timeout(4):
            try:
                if not self.writer:
                    self.reader, self.writer = await asyncio.open_unix_connection(
                        self.directory / "qmp.sock"
                    )
                    if "QMP" not in json.loads(await self.reader.readline()):
                        raise RuntimeError("missing QMP greeting")
                    await self._exchange("qmp_capabilities", {})
                if name:
                    await self._exchange(name, args)
            except BaseException:
                # A cancelled read must not leave a reply for the next request.
                self.close()
                raise

    async def screenshot(self, graphical: bool) -> tuple[bytes, tuple[int, int]]:
        if graphical:
            async with asyncio.timeout(8):
                r, w = await asyncio.open_unix_connection(self.directory / "vnc.sock")
                try:
                    frame = await framebuffer(r, w)
                finally:
                    w.close()
            return await asyncio.to_thread(png, frame), frame.size
        target = self.directory / "screen.png"
        try:
            await self.execute("screendump", filename=target.name, format="png")
            data = target.read_bytes()
            with Image.open(BytesIO(data), formats=["PNG"]) as frame:
                frame.verify()
                return data, frame.size
        finally:
            target.unlink(missing_ok=True)

    async def key(self, keys: list[str]) -> None:
        if not keys:
            raise ValueError("empty chord")
        await self.execute(
            "send-key",
            keys=[{"type": "qcode", "data": k} for k in keys],
            **{"hold-time": 30},
        )
        await asyncio.sleep(0.05)

    async def pointer(
        self, size: tuple[int, int], x: int, y: int, button: str, action: str
    ) -> None:
        events = []
        for axis, pos, length in zip("xy", (x, y), size, strict=True):
            if not 0 <= pos < length:
                raise ValueError("outside screenshot")
            events.append(
                {
                    "type": "abs",
                    "data": {"axis": axis, "value": pos * 32767 // max(1, length - 1)},
                }
            )
        await self.execute("input-send-event", events=events)
        for down in {
            "move": [],
            "press": [True],
            "release": [False],
            "click": [True, False],
        }[action]:
            await self.button(button, down)

    async def button(self, button: str, down: bool) -> None:
        await self.execute(
            "input-send-event",
            events=[{"type": "btn", "data": {"button": button, "down": down}}],
        )


def png(frame: Image.Image) -> bytes:
    buf = BytesIO()
    frame.save(buf, "PNG")
    return buf.getvalue()


async def framebuffer(r: asyncio.StreamReader, w: asyncio.StreamWriter) -> Image.Image:
    read = r.readexactly
    version = b"RFB 003.008\n"
    if await read(12) != version:
        raise ValueError("expected RFB 3.8")
    w.write(version)
    if 1 not in await read((await read(1))[0]):
        raise ValueError("expected private VNC without authentication")
    w.write(b"\x01")
    if await read(4) != bytes(4):
        raise ValueError("VNC handshake failed")
    w.write(b"\x01")  # shared ClientInit
    width, height, length = struct.unpack(">HH16xI", await read(24))
    if length > 65536 or not 0 < width * height <= 16_777_216:
        raise ValueError("invalid VNC server init")
    await read(length)
    # 32bpp little-endian true colour, raw encoding, non-incremental update.
    w.write(struct.pack(">4xBBBBHHHBBB3x", 32, 24, 0, 1, 255, 255, 255, 16, 8, 0))
    w.write(struct.pack(">BxHi", 2, 1, 0))
    w.write(struct.pack(">BBHHHH", 3, 0, 0, 0, width, height))
    frame = Image.new("RGB", (width, height))
    remaining = width * height
    while remaining:
        message = (await read(1))[0]
        if message == 2:  # Bell
            continue
        if message != 0:
            raise ValueError("unexpected VNC message")
        (count,) = struct.unpack(">xH", await read(3))
        for _ in range(count):
            x, y, a, b, encoding = struct.unpack(">HHHHi", await read(12))
            if (
                encoding
                or x + a > width
                or y + b > height
                or not 0 < a * b <= remaining
            ):
                raise ValueError("invalid raw rectangle")
            tile = Image.frombytes("RGB", (a, b), await read(4 * a * b), "raw", "BGRX")
            frame.paste(tile, (x, y))
            remaining -= a * b
    return frame


UNSHIFTED = "1234567890-=[]\\;',./" + chr(96) + " "
SHIFTED = '!@#$%^&*()_+{}|:"<>?~'
QCODE = list("1234567890") + [
    "minus",
    "equal",
    "bracket_left",
    "bracket_right",
    "backslash",
    "semicolon",
    "apostrophe",
    "comma",
    "dot",
    "slash",
    "grave_accent",
    "spc",
]


def chord(char: str) -> list[str]:
    if char in string.ascii_letters:
        return (["shift"] if char.isupper() else []) + [char.lower()]
    if char in SHIFTED:
        return ["shift", QCODE[SHIFTED.index(char)]]
    if char in UNSHIFTED:
        return [QCODE[UNSHIFTED.index(char)]]
    raise ValueError("expected printable US ASCII")
