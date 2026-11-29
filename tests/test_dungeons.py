from __future__ import annotations

import asyncio
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.market import model
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.policy import Phase
from app.routines import dungeon_ui as dui
from app.routines.dungeon_ui import Node
from app.routines.dungeons import DungeonRunner, order_dungeons
from app.routines.flags import FlagStore
from app.state import StateStore


@dataclass
class Clock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeSlot:
    phase: Phase = Phase.JOGANDO


@dataclass
class Game:
    """O jogo de mentira: cada chave de chefe dura `fight_s`; no fim o HUD mostra "Voltando" (ou
    o Portal Vermelho, quando `portal`); em grupo, o auto-masmorra encadeia `group_runs`."""

    clock: Clock
    feed: MarketFeed
    keys: dict[str, int]
    group: frozenset[str] = frozenset()
    fight_s: float = 40.0
    portal_on: set[int] = field(default_factory=set)
    afk: bool = False
    left_by_owner_at: float | None = None
    calls: list[str] = field(default_factory=list)
    entered: list[str] = field(default_factory=list)
    current: str | None = None
    since: float = 0.0
    runs_left: int = 0

    def hud(self) -> tuple[bool, str]:
        if self.current is None:
            return False, ""
        elapsed = self.clock.now - self.since
        if self.left_by_owner_at is not None and self.clock.now >= self.left_by_owner_at:
            self.current = None
            return False, ""
        if self.current in self.group:
            run = int(elapsed // self.fight_s)
            if run >= self.runs_left:
                self.current = None  # acabaram as chaves: o jogo tira o personagem
                return False, ""
            return True, f"Auto-masmorra · corrida {run + 1}"
        if elapsed < self.fight_s:
            return True, "Chefe automático · luta 1 de 20"
        if len(self.entered) in self.portal_on:
            return True, "Portal Vermelho"
        return True, "Voltando"

    async def evaluate(self, script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == dui.STATE_JS:
            inside, hud = self.hud()
            return {"afk": self.afk, "modals": [], "hud": hud, "inDg": inside}
        if script == dui.OPEN_DUNGEONS_JS:
            self.calls.append("open")
            nodes = [{"name": n, "keys": k, "level": "Nv 1"} for n, k in self.keys.items()]
            return {"ok": True, "nodes": nodes}
        if script == dui.ENTER_JS:
            name = arg["name"]
            self.calls.append(f"enter:{name}")
            self.entered.append(name)
            grouped = name in self.group
            self.current, self.since = name, self.clock.now
            if grouped:
                self.runs_left, self.keys[name] = self.keys[name], 0
            else:
                self.keys[name] -= 1
            return {"ok": True, "why": "grupo" if grouped else "chefe", "detail": ["Entrar", "1"]}
        if script == dui.LEAVE_JS:
            self.calls.append("leave")
            if self.current is not None and self.current not in self.group:
                self.feed.view.materials[model.STONE] = (
                    self.feed.view.materials.get(model.STONE, 0) + 1
                )
            self.current = None
            return {"ok": True}
        if script == dui.POPUPS_JS:
            return {"ok": True, "detail": ["Pedra de Encantamento x1"]}
        if script == dui.CLOSE_PANEL_JS:
            self.calls.append("close")
            return {"ok": True}
        raise AssertionError("script inesperado")


@dataclass
class World:
    runner: DungeonRunner
    game: Game
    flags: FlagStore
    store: StateStore
    ledger: Ledger
    clock: Clock


def build(tmp_path: Path, keys: dict[str, int], **game: Any) -> World:
    settings = Settings(
        market_emails="mear.mind@gmail.com", market_game_users="Mear", market_mode="live",
        data_dir=tmp_path,
    )  # fmt: skip
    clock = Clock()
    feed = MarketFeed(clock)
    feed.view.hunter = "mear"
    feed.view.materials[model.STONE] = 10
    g = Game(clock, feed, dict(keys), **game)
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "routines.json").write_text('{"dungeons": true}', encoding="utf-8")
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    runner = DungeonRunner(settings, g, FakeSlot(), store, feed, ledger, flags, asyncio.Lock(),
                           clock=clock, sleep=sleep)  # fmt: skip
    return World(runner, g, flags, store, ledger, clock)


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    built: list[World] = []

    def _make(keys: dict[str, int], **game: Any) -> World:
        w = build(tmp_path / str(len(built)), keys, **game)
        built.append(w)
        return w

    yield _make
    for w in built:
        w.ledger.close()


async def run_until_idle(w: World, ticks: int = 60) -> None:
    for _ in range(ticks):
        await w.runner.tick()
        if w.runner.state.state in ("sem chaves", "parado"):
            return
    raise AssertionError(f"não parou: {w.runner.status()}")


def events(w: World) -> list[str]:
    return [e.message for e in w.store.events(100)]


def test_order_puts_stone_keys_first_and_the_ruin_king_last() -> None:
    nodes = [
        Node("Rei da Ruína", 3, "Nv 5"), Node("Colmeia Rubra", 2, "Nv 30"),
        Node("Masmorra Nova", 1, "Nv 9"), Node("Colosso Glacial", 1, "Nv 60"),
        Node("Ogro Tirano", 4, "Nv 20"), Node("Matriarca Naga", 0, "Nv 40"),
    ]  # fmt: skip
    assert [n.name for n in order_dungeons(nodes)] == [
        "Ogro Tirano", "Colosso Glacial", "Colmeia Rubra", "Masmorra Nova", "Rei da Ruína",
    ]  # fmt: skip


async def test_spends_every_key_leaving_as_soon_as_the_boss_dies(make: Any) -> None:
    w = make({"Colmeia Rubra": 0, "Ogro Tirano": 2, "Rei da Ruína": 1})
    await run_until_idle(w)
    assert w.game.entered == ["Ogro Tirano", "Ogro Tirano", "Rei da Ruína"]
    assert w.game.calls.count("leave") == 3
    assert w.runner.state.state == "sem chaves" and not w.runner.active
    assert w.runner.state.done == {"Ogro Tirano": 2, "Rei da Ruína": 1}
    assert w.runner.state.stones == 3
    runs = w.ledger.runs()
    assert [r["outcome"] for r in runs] == ["ok", "ok", "ok"]
    # Cada luta: sai no "Voltando", logo depois dos 40 s do chefe (não espera o portal).
    assert all(40 <= r["seconds"] <= 42 for r in runs)


async def test_red_portal_is_skipped(make: Any) -> None:
    w = make({"Ogro Tirano": 2}, portal_on={1})
    await run_until_idle(w)
    assert [r["outcome"] for r in reversed(w.ledger.runs())] == ["portal", "ok"]
    assert w.runner.state.portals == 1


async def test_market_is_paused_while_keys_are_being_spent(make: Any) -> None:
    w = make({"Ogro Tirano": 1})
    assert w.runner.pause_reason() is None
    seen: list[str | None] = []
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        seen.append(w.runner.pause_reason())
        return await original(script, arg, wait_s)

    w.game.evaluate = spy  # type: ignore[method-assign]
    await run_until_idle(w)
    assert any(r and "masmorras" in r for r in seen)
    assert w.runner.pause_reason() is None  # sem chave: o mercado volta


async def test_group_dungeon_chains_runs_and_ends_with_the_keys(make: Any) -> None:
    w = make({"Colmeia Rubra": 3}, group=frozenset({"Colmeia Rubra"}))
    await run_until_idle(w)
    assert w.game.entered == ["Colmeia Rubra"]  # o auto-masmorra encadeia sozinho
    assert "leave" not in w.game.calls
    assert w.flags.flags.dungeons  # acabou a chave: não é alguém saindo
    outcomes = [r["outcome"] for r in reversed(w.ledger.runs())]
    assert outcomes == ["ok", "ok", "fim"]


async def test_someone_leaving_with_keys_left_turns_the_routine_off(make: Any) -> None:
    w = make({"Colmeia Rubra": 3}, group=frozenset({"Colmeia Rubra"}))
    w.game.left_by_owner_at = w.clock.now + 50
    w.game.keys["Colmeia Rubra"] = 3  # o dono saiu; as chaves continuam na bolsa
    original = w.game.evaluate

    async def keep_keys(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        if script == dui.ENTER_JS:
            w.game.keys["Colmeia Rubra"] = 2
        return out

    w.game.evaluate = keep_keys  # type: ignore[method-assign]
    await run_until_idle(w)
    assert not w.flags.flags.dungeons
    assert any("alguém saiu de Colmeia Rubra com 2 chaves" in m for m in events(w))


async def test_afk_stops_without_clicking(make: Any) -> None:
    w = make({"Ogro Tirano": 2}, afk=True)
    await w.runner.tick()
    assert w.game.calls == []
    assert "AFK" in w.runner.state.reason and not w.runner.active


async def test_flag_off_does_nothing(make: Any) -> None:
    w = make({"Ogro Tirano": 2})
    await w.flags.set(dungeons=False)
    await w.runner.tick()
    assert w.game.calls == []
    assert "desligada no painel" in w.runner.state.reason


async def test_restart_inside_a_dungeon_follows_it_to_the_end(make: Any) -> None:
    w = make({"Ogro Tirano": 1})
    w.game.current, w.game.since = "Ogro Tirano", w.clock.now - 10  # keeper voltou no meio
    await run_until_idle(w)
    assert w.game.entered == ["Ogro Tirano"]  # acompanhou a luta e depois gastou a que sobrou
    assert w.game.calls.count("leave") == 2
