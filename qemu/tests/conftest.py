import json
import tempfile
from pathlib import Path

import pytest

from bobr_qemu_mcp.machines import Settings


@pytest.fixture
def config(tmp_path):
    store = tmp_path / "store"
    store.mkdir()
    obj = dict(
        version=1,
        variant="plain",
        kernel="kernel",
        initrd="initrd",
        rootfs="root,readonly=off",
        memory_mib=2048,
        smp=2,
    )
    for k in ("kernel", "initrd", "rootfs"):
        (store / obj[k]).write_text("normal")
    path = store / "qemu.json"
    path.write_text(json.dumps(obj))
    return path


@pytest.fixture
def settings(config):
    with tempfile.TemporaryDirectory() as runtime:
        yield Settings(
            (config.parent,),
            Path(runtime),
            str(Path(__file__).with_name("fake_qemu.py")),
            powerdown=0.2,
        )
