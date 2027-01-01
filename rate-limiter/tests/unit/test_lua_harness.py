from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from app.settings import PROJECT_ROOT

pytestmark = pytest.mark.unit

LUA_HARNESS = PROJECT_ROOT / "tests" / "lua" / "run.lua"
LUA_SCRIPT = PROJECT_ROOT / "app" / "core" / "store" / "scripts" / "check_batch.lua"


def test_lua_mock_harness():
    lua = shutil.which("lua5.1") or shutil.which("luajit") or shutil.which("lua")
    if lua is None:
        pytest.skip("no Lua interpreter available")
    result = subprocess.run(
        [lua, str(LUA_HARNESS), str(LUA_SCRIPT)],
        capture_output=True,
        text=True,
        cwd=PROJECT_ROOT,
        timeout=30,
    )
    assert result.returncode == 0, result.stdout + result.stderr
    assert "checks passed" in result.stdout
