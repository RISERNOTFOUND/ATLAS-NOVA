"""Regression tests for the FEATURE_LOGGING / FEATURE_FEEDS gates (ATLAS A1).

Bug: bot.py gated extensions under the names "atlas_ext.logging" and
"atlas_ext.feeds", which do not exist, so both env toggles silently did
nothing. Logging now gates atlas_ext.logs at extension level. Feeds share
the Announce cog/extension with announcements, so FEATURE_FEEDS gates the
feeds loop/module/commands inside atlas_ext.announce instead — disabling
feeds must not disable announcements.

Run from the project folder (conftest copies the project to a temp dir):
    .venv\\Scripts\\python.exe -m pytest -q tests/test_feature_gates.py
"""
import asyncio
import os
import sys
import types
from pathlib import Path

import pytest

SRC = Path(os.environ["SRC"])
os.chdir(SRC)
sys.path.insert(0, str(SRC))
sys.modules.setdefault("piper", types.ModuleType("piper"))

import config as settings  # noqa: E402  (same module object bot.py re-imports in its setup hook)


@pytest.fixture(scope="module")
def atlas():
    import bot as m
    return m


def run_setup_hook(atlas, monkeypatch, *, logging="absent", feeds="absent"):
    """Run atlas_setup_hook with load_extension stubbed out; return loaded names."""
    loaded = []

    async def fake_load(name):
        loaded.append(name)

    # Patch on the instance if possible, else on the class (monkeypatch undoes either).
    try:
        monkeypatch.setattr(atlas.bot, "load_extension", fake_load)
    except AttributeError:
        monkeypatch.setattr(type(atlas.bot), "load_extension", fake_load)

    for attr, value in (("FEATURE_LOGGING", logging), ("FEATURE_FEEDS", feeds)):
        if value == "absent":
            monkeypatch.delattr(settings, attr, raising=False)
        else:
            monkeypatch.setattr(settings, attr, value)

    asyncio.run(atlas.atlas_setup_hook())
    return loaded


# --------------------------------------------------------------- extension gates
def test_logging_disabled_skips_logs_extension(atlas, monkeypatch):
    loaded = run_setup_hook(atlas, monkeypatch, logging=False, feeds=True)
    assert "atlas_ext.logs" not in loaded
    # Sibling features are unaffected by the logging toggle.
    assert "atlas_ext.announce" in loaded
    assert "atlas_ext.moderation" in loaded


def test_both_features_enabled_load_extensions(atlas, monkeypatch):
    loaded = run_setup_hook(atlas, monkeypatch, logging=True, feeds=True)
    assert "atlas_ext.logs" in loaded
    assert "atlas_ext.announce" in loaded


def test_defaults_when_config_absent_load_extensions(atlas, monkeypatch):
    loaded = run_setup_hook(atlas, monkeypatch)  # both attrs deleted -> default True
    assert "atlas_ext.logs" in loaded
    assert "atlas_ext.announce" in loaded


# ------------------------------------------------------------------- feeds cog
def make_announce_cog(monkeypatch, tmp_path, feeds):
    """Build an Announce cog on a real temp Database/Registry with a fake bot."""
    if feeds == "absent":
        monkeypatch.delattr(settings, "FEATURE_FEEDS", raising=False)
    else:
        monkeypatch.setattr(settings, "FEATURE_FEEDS", feeds)

    from atlas_ext.announce import Announce
    from common.config import Registry
    from common.db import Database

    db = Database(tmp_path / "k.db", tmp_path / "bk")

    async def never_ready():
        await asyncio.Event().wait()  # park loops in before_loop; bodies never run

    fake_bot = types.SimpleNamespace(
        db=db,
        dispatch=lambda *a, **k: None,
        wait_until_ready=never_ready,
        get_guild=lambda gid: None,
    )
    fake_bot.registry = Registry(fake_bot, db)
    return Announce(fake_bot), fake_bot


class ReplySink:
    def __init__(self):
        self.calls = []

    async def __call__(self, **kwargs):
        self.calls.append(kwargs)


def test_feeds_disabled_gates_loop_module_and_commands(monkeypatch, tmp_path):
    cog, fake_bot = make_announce_cog(monkeypatch, tmp_path, feeds=False)
    assert cog.feeds_enabled is False
    assert "announcements" in fake_bot.registry.modules
    assert "feeds" not in fake_bot.registry.modules

    async def go():
        ctx = types.SimpleNamespace(reply=ReplySink(), guild=types.SimpleNamespace(id=1))
        assert await cog._feeds_off(ctx) is True
        assert ctx.reply.calls, "disabled feeds must explain themselves"
        # A feeds subcommand must stop at the gate without touching the DB.
        await type(cog).feeds_remove.callback(cog, ctx, 999)
        assert len(ctx.reply.calls) == 2
        await cog.cog_load()
        try:
            assert cog.announce_loop._task is not None  # announcements still run
            assert cog.feed_loop._task is None          # feeds loop never started
        finally:
            await cog.cog_unload()

    asyncio.run(go())


def test_feeds_enabled_starts_loop_and_registers_module(monkeypatch, tmp_path):
    cog, fake_bot = make_announce_cog(monkeypatch, tmp_path, feeds=True)
    assert cog.feeds_enabled is True
    assert "feeds" in fake_bot.registry.modules
    assert "announcements" in fake_bot.registry.modules

    async def go():
        await cog.cog_load()
        try:
            assert cog.feed_loop._task is not None
            assert cog.announce_loop._task is not None
        finally:
            await cog.cog_unload()

    asyncio.run(go())


def test_feeds_default_when_config_absent(monkeypatch, tmp_path):
    cog, fake_bot = make_announce_cog(monkeypatch, tmp_path, feeds="absent")
    assert cog.feeds_enabled is True
    assert "feeds" in fake_bot.registry.modules
