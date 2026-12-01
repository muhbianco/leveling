"""Uma vaga por vez nas masmorras (dono, 01/12): "a chave que ligar primeiro, bloqueia o outro
slot"; e a CPU de rotina vai para quem tem a vez."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, cast

import pytest

from app.market.ledger import Ledger
from app.routines.flags import FlagStore
from app.routines.manager import Routines, RoutineUnavailable
from app.routines.turn import DungeonBusy, DungeonTurn
from app.state import StateStore


@dataclass
class FakeDungeons:
    started: int = 0

    def status(self) -> dict[str, Any]:
        return {"state": "parado", "reason": ""}

    async def run(self) -> None:
        self.started += 1


@dataclass
class FakeMarket:
    woke: list[int] = field(default_factory=list)

    def status(self) -> dict[str, Any]:
        return {"state": "ativo", "reason": "", "mode": "live"}

    def ledger_report(self) -> dict[str, Any]:
        return {"lots": []}

    def wake(self) -> None:
        self.woke.append(1)

    async def run(self) -> None:
        return None


@pytest.fixture
def world(tmp_path: Path) -> Iterator[Any]:
    turn = DungeonTurn()
    ledgers: list[Ledger] = []

    def slot(slot_id: int, market: bool = False) -> Routines:
        base = tmp_path / str(slot_id)
        base.mkdir()
        flags = FlagStore(base / "routines.json")
        flags.load()
        ledger = Ledger.open(base / "market.db")
        ledgers.append(ledger)
        return Routines(flags, cast(Any, FakeMarket()) if market else None,
                        cast(Any, FakeDungeons()), StateStore(base / "state.json"),
                        slot_id=slot_id, ledger=ledger, turn=turn)  # fmt: skip

    yield turn, slot
    for ledger in ledgers:
        ledger.close()


async def test_first_switch_on_blocks_the_other_slots(world: Any) -> None:
    turn, slot = world
    one, two, three = slot(1, market=True), slot(2), slot(3)
    await two.set_flags(None, True)
    assert turn.holder() == 2
    with pytest.raises(DungeonBusy) as busy:
        await one.set_flags(None, True)
    assert busy.value.holder == 2 and not one.flags.flags.dungeons
    with pytest.raises(DungeonBusy):
        await three.set_flags(None, True)
    # Desligar (pelo painel ou a rotina no fim das chaves) libera a vez.
    await two.set_flags(None, False)
    assert turn.holder() is None
    await three.set_flags(None, True)
    assert turn.holder() == 3
    assert one.status()["dungeon_turn"] == {"blocked_by": 3}
    assert three.status()["dungeon_turn"] == {"blocked_by": None}


async def test_two_clicks_at_the_same_time_switch_only_one_on(world: Any) -> None:
    _turn, slot = world
    two, three = slot(2), slot(3)
    results = await asyncio.gather(
        two.set_flags(None, True), three.set_flags(None, True), return_exceptions=True
    )
    assert sum(isinstance(r, DungeonBusy) for r in results) == 1
    assert [two.flags.flags.dungeons, three.flags.flags.dungeons].count(True) == 1


async def test_two_switches_left_on_the_older_one_has_the_turn(tmp_path: Path) -> None:
    # Arquivos de antes da regra (ou mexidos à mão): a vez é da chave ligada há mais tempo; empate,
    # a vaga de número menor.
    turn = DungeonTurn()
    for slot_id, at in ((2, "2026-12-01T18:00:00Z"), (3, "2026-12-01T17:00:00Z")):
        path = tmp_path / f"{slot_id}.json"
        path.write_text(json.dumps({"dungeons": True, "dungeons_at": at}), encoding="utf-8")
        flags = FlagStore(path)
        flags.load()
        turn.register(slot_id, flags)
    assert turn.holder() == 3
    assert turn.blocked_by(2) == 3 and turn.blocked_by(3) is None
    tie = FlagStore(tmp_path / "1.json")
    (tmp_path / "1.json").write_text(
        json.dumps({"dungeons": True, "dungeons_at": "2026-12-01T17:00:00Z"}), encoding="utf-8"
    )
    tie.load()
    turn.register(1, tie)
    assert turn.holder() == 1
    turn.unregister(1)
    assert turn.holder() == 3


async def test_slot_without_market_only_has_the_dungeon_switch(world: Any) -> None:
    _turn, slot = world
    two = slot(2)
    for kwargs in ({"market": True}, {"gold_profit": False}, {"brain": True},
                   {"brain_auto": True}):  # fmt: skip
        with pytest.raises(RoutineUnavailable):
            await two.set_flags(kwargs.pop("market", None), None, **kwargs)
    assert not two.flags.flags.market
    status = two.status()
    assert status["has_market"] is False and status["flags"]["dungeons"] is False
    report = await asyncio.to_thread(two.ledger_report)
    assert report == {"runs": [], "brain": None}
    two.start(lambda _t: None)
    await asyncio.gather(*two.tasks)
    assert [t.get_name() for t in two.tasks] == ["dungeons-2"]


async def test_cpu_keeps_the_market_slot_above_the_other_dungeon(world: Any) -> None:
    # Dono, 01/12: "embora o Acais possa ligar a masmorra, o mercado e o cérebro vão ficar ligados
    # na minha conta. cuidado com as prioridades de cpu".
    _turn, slot = world
    one, two, three = slot(1, market=True), slot(2), slot(3)
    assert [r.cpu_tier() for r in (one, two, three)] == [None, None, None]
    await one.set_flags(True, None)
    await two.set_flags(None, True)
    assert [r.cpu_tier() for r in (one, two, three)] == ["rotina", "masmorra", None]
    # Duas chaves ligadas (arquivo antigo): só a que tem a vez sobe.
    await three.flags.set(dungeons=True)
    assert three.cpu_tier() is None
    await two.set_flags(None, False)
    assert three.cpu_tier() == "masmorra"
    # Mercado desligado: a vaga do dono só sobe se ela mesma tiver a masmorra com a vez.
    await one.set_flags(False, None)
    assert one.cpu_tier() is None
    await three.set_flags(None, False)
    await one.set_flags(None, True)
    assert one.cpu_tier() == "rotina"


async def test_stopping_a_slot_gives_the_turn_back(world: Any) -> None:
    turn, slot = world
    two, three = slot(2), slot(3)
    await two.set_flags(None, True)
    await two.stop()  # instância removida ou trocada: sai da conta da vez
    assert turn.holder() is None
    await three.set_flags(None, True)
    assert turn.holder() == 3
