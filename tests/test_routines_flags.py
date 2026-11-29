from __future__ import annotations

import json
from pathlib import Path

from app.routines.flags import FlagStore


async def test_flags_start_off_and_survive_a_restart(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    store = FlagStore(path)
    store.load()
    assert (store.flags.market, store.flags.dungeons) == (False, False)
    await store.set(dungeons=True)
    after = await store.set(market=True)
    assert (after.market, after.dungeons) == (True, True) and after.changed_at
    again = FlagStore(path)
    again.load()
    assert (again.flags.market, again.flags.dungeons) == (True, True)


async def test_unchanged_set_does_not_touch_the_file(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    store = FlagStore(path)
    await store.set(market=False)
    assert not path.exists()


def test_unreadable_or_odd_file_means_all_off(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    path.write_text("{não é json", encoding="utf-8")
    store = FlagStore(path)
    store.load()
    assert not store.flags.market and not store.flags.dungeons
    path.write_text(json.dumps({"market": "true", "dungeons": 1}), encoding="utf-8")
    store.load()
    assert not store.flags.market and not store.flags.dungeons  # só `true` liga
