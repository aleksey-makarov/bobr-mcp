"""Adapted from bobr-recipes/tools/bobr-agent-exec-guest.py (26b30ac)."""

import asyncio
import base64
import secrets
from dataclasses import dataclass
from pathlib import Path


@dataclass
class Result:
    kind: str
    code: int | None
    output: str


def wrapper(nonce: str, command: str, timeout: int) -> bytes:
    # Bash runs in its own session. Report the watchdog flag inside the
    # existing frame: a plain exit 124 is not evidence of a timeout.
    b64 = base64.b64encode(command.encode()).decode()
    watchdog = (
        'setsid bash "$1" & P=$!; '
        '(sleep "$3"; if kill -0 -- "-$P" 2>/dev/null; then '
        ': > "$2"; kill -TERM -- "-$P" 2>/dev/null || true; '
        'sleep "$4"; kill -KILL -- "-$P" 2>/dev/null || true; fi) & W=$!; '
        'wait "$P"; S=$?; test -e "$2" || kill "$W" 2>/dev/null || true; '
        'wait "$W" 2>/dev/null || true; test -e "$2" && exit 124; exit "$S"'
    )
    line = (
        f"M={nonce}; stty -echo 2>/dev/null; export PS1=''; "
        f'printf "\\n%sBEGIN\\n" "$M"; '
        'C="/tmp/bobr-agent-exec-guest-$M.command"; '
        'F="$C.timeout"; umask 077; '
        f"printf '%s' '{b64}' | base64 -d > \"$C\"; "
        f'bash -c \'{watchdog}\' bash "$C" "$F" {timeout} 2; S=$?; '
        'test ! -e "$F" || printf "%sTIMEOUT" "$M"; rm -f "$C" "$F"; '
        'printf "\\n%sEND:%s\\n" "$M" "$S"\n'
    )
    if len(line) > 4095:
        raise ValueError("command exceeds serial line limit")
    return line.encode()


async def receive(reader: asyncio.StreamReader, nonce: str) -> Result:
    await reader.readuntil(f"{nonce}BEGIN".encode())
    newline = await reader.readuntil(b"\n")
    if newline not in (b"\n", b"\r\n"):
        raise ValueError("invalid guest header")
    end = f"{nonce}END:".encode()
    body = (await reader.readuntil(end))[: -len(end)]
    status = (await reader.readuntil(b"\n"))[:-1].removesuffix(b"\r")
    if not (len(status) <= 3 and status.isdigit() and int(status) <= 255):
        raise ValueError("invalid guest exit status")
    # Remove just the framing newline, not whitespace from command output.
    body = body.removesuffix(newline)
    marker = f"{nonce}TIMEOUT".encode()
    kind = "timeout" if body.endswith(marker) else "completed"
    return Result(
        kind, int(status), body.removesuffix(marker).decode("utf-8", "replace")
    )


async def run(path: Path, command: str, timeout: int) -> Result:
    nonce = secrets.token_hex(8)
    line = wrapper(nonce, command, timeout)
    try:
        async with asyncio.timeout(timeout + 7):
            reader, writer = await asyncio.open_unix_connection(path, limit=4 << 20)
            try:
                writer.write(b"\x03")
                await asyncio.sleep(0.1)
                writer.write(line)
                await writer.drain()
                return await receive(reader, nonce)
            finally:
                writer.close()
    except (OSError, EOFError, ValueError, asyncio.LimitOverrunError) as exc:
        return Result("transport_error", None, str(exc) or "no complete response")
