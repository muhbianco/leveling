from __future__ import annotations

import json
from pathlib import Path

from app.routines.flags import OWNER_BUILDS, FlagStore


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


async def test_gold_profit_starts_off_and_survives_a_restart(tmp_path: Path) -> None:
    # Lucro em ouro (30/11): terceira chave, desligada até o dono ligar; só `true` liga.
    path = tmp_path / "routines.json"
    store = FlagStore(path)
    store.load()
    assert not store.flags.gold_profit
    after = await store.set(gold_profit=True)
    assert after.gold_profit and not after.market and not after.dungeons
    again = FlagStore(path)
    again.load()
    assert again.flags.gold_profit
    path.write_text(json.dumps({"gold_profit": "sim"}), encoding="utf-8")
    again.load()
    assert not again.flags.gold_profit


async def test_dungeons_at_marks_when_the_switch_went_on(tmp_path: Path) -> None:
    # A vez das masmorras (01/12): a hora em que a chave foi ligada, e só quando ela liga.
    path = tmp_path / "routines.json"
    store = FlagStore(path)
    store.load()
    assert store.flags.dungeons_at == ""
    on = await store.set(dungeons=True)
    assert on.dungeons_at and on.dungeons_at == on.changed_at
    later = await store.set(market=True)
    assert later.dungeons_at == on.dungeons_at  # outra chave não mexe na vez
    off = await store.set(dungeons=False)
    assert off.dungeons_at == on.dungeons_at
    again = FlagStore(path)
    again.load()
    assert again.flags.dungeons_at == on.dungeons_at


def test_a_file_with_a_routine_that_no_longer_exists_still_opens(tmp_path: Path) -> None:
    # A chave "Insígnias e núcleos" saiu em 29/12 e o arquivo da vaga 1 a tinha ligada.
    path = tmp_path / "routines.json"
    path.write_text(json.dumps({"market": True, "materials": True, "cores": True,
                                "resume": ["market", "cores"]}), "utf-8")  # fmt: skip
    store = FlagStore(path)
    store.load()
    assert store.flags.market and store.flags.materials
    assert store.flags.resume == ("market",)


def test_the_throne_choices_survive_a_strange_file(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    path.write_text(json.dumps({"throne": True, "throne_talent": 9, "hunt_talent": "1",
                                "status_slot": 0}), encoding="utf-8")  # fmt: skip
    store = FlagStore(path, builds=OWNER_BUILDS)
    store.load()
    flags = store.flags
    assert flags.throne and flags.throne_trick  # o truque vem ligado (dono, 01/01)
    assert (flags.throne_talent, flags.hunt_talent, flags.status_slot) == (2, 1, 0)


def test_only_the_owners_slot_starts_with_his_trees(tmp_path: Path) -> None:
    # As árvores 2 e 1 e o Status 2 são do dono: nas outras vagas nada troca até alguém escolher.
    def builds(store: FlagStore) -> tuple[int, int, int]:
        store.load()
        return store.flags.throne_talent, store.flags.hunt_talent, store.flags.status_slot

    path = tmp_path / "routines.json"
    assert builds(FlagStore(path, builds=OWNER_BUILDS)) == (2, 1, 2)
    assert builds(FlagStore(path)) == (0, 0, 0)
    path.write_text(json.dumps({"throne": True}), encoding="utf-8")
    assert builds(FlagStore(path, builds=OWNER_BUILDS)) == (2, 1, 2)
    assert builds(FlagStore(path)) == (0, 0, 0)
