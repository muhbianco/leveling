from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market import ui
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.market.runner import MarketRunner
from app.policy import Phase
from app.state import StateStore
from tests.market_fixtures import encode, frame, schema


@dataclass
class Clock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeSlot:
    phase: Phase = Phase.JOGANDO
    viewers: int = 0


@dataclass
class FakeBrowser:
    """A página do jogo: cada passo da interface responde ok e, como o jogo real, faz o servidor
    mandar o book (aba Câmbio) e as minhas vendas (aba Minhas vendas) pelo WebSocket."""

    feed: MarketFeed
    prepare: dict[str, Any] = field(default_factory=lambda: {"ok": True})
    calls: list[str] = field(default_factory=list)
    fail: Exception | None = None
    bundle: str | None = None

    async def evaluate(self, script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if self.fail is not None:
            raise self.fail
        if script == ui.PREPARE_JS:
            self.calls.append("prepare")
            return self.prepare
        if script == ui.OPEN_MARKET_JS:
            self.calls.append("open")
            self.feed.on_frame(frame("market_config"))
            return {"ok": True}
        if script == ui.SHOW_TAB_JS:
            self.calls.append(f"tab:{arg}")
            if arg == ui.TAB_EXCHANGE:
                self.feed.on_frame(frame("market_exchange_book"))
            elif arg == ui.TAB_MINE:
                self.feed.on_frame(frame("market_mine"))
            return {"ok": True}
        if script == ui.CLOSE_MARKET_JS:
            self.calls.append("close")
            return {"ok": True}
        raise AssertionError("script inesperado")

    async def fetch_proto_bundle(self) -> str | None:
        self.calls.append("fetch_bundle")
        return self.bundle


@dataclass
class World:
    runner: MarketRunner
    feed: MarketFeed
    browser: FakeBrowser
    slot: FakeSlot
    store: StateStore
    clock: Clock
    ledger: Ledger


@pytest.fixture
def world(tmp_path: Path) -> World:
    settings = Settings(
        market_emails="mear.mind@gmail.com",
        market_game_users="Mear",
        market_mode="shadow",
        data_dir=tmp_path,
    )
    clock = Clock()
    feed = MarketFeed(clock)
    feed.schema = schema()
    feed.on_frame(frame("character_patch_inventory"))  # saldo e materiais chegam sozinhos
    feed.on_frame(encode({"character_state": {"identity": {"name": "mear"}}}))  # login do jogo
    browser = FakeBrowser(feed)
    slot = FakeSlot()
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    runner = MarketRunner(settings, 1, browser, slot, store, feed, ledger, clock=clock)
    yield World(runner, feed, browser, slot, store, clock, ledger)
    ledger.close()


async def test_shadow_cycle_reads_imports_and_records_without_acting(world: World) -> None:
    await world.runner.tick()
    assert world.browser.calls == ["prepare", "open", "tab:Câmbio", "tab:Minhas vendas", "close"]
    status = world.runner.status()
    assert status["state"] == "sombra"
    assert status["wallet"] == {"gold": 38_516_201, "diamonds": 323}
    assert status["working"]["diamonds"] == 223
    assert (status["best_ask"], status["best_bid"]) == (718_000, 650_000)
    # Livro importado: 85💎 herdados com custo + 138 pelo meio do book.
    lots = world.ledger.lots()
    assert [lot.diamonds for lot in lots] == [50, 20, 10, 5, 138]
    assert lots[-1].cost_unit == 684_000
    # O plano é só registro: nenhum script de postar/cancelar existe na interface da F1.
    plan = status["plan"]
    assert plan and all(a["kind"] == "postar" for a in plan)
    assert all(a["unit"] > a.get("cost", 0) for a in plan)
    decisions = world.ledger.decisions()
    assert decisions[0]["mode"] == "shadow" and decisions[0]["plan"] == plan
    events = [e.message for e in world.store.events(10)]
    assert any(m.startswith("Mercado: livro iniciado com 223💎") for m in events)
    assert any(m.startswith("Sombra: faria vender 10💎 a 717.999") for m in events)


async def test_same_plan_twice_is_one_event(world: World) -> None:
    await world.runner.tick()
    world.clock.now += 3600
    await world.runner.tick()
    sombra = [e for e in world.store.events(50) if e.message.startswith("Sombra")]
    assert len(sombra) == 1
    assert len(world.ledger.decisions()) == 2


@pytest.mark.parametrize(
    "change, reason",
    [
        (lambda w: setattr(w.slot, "phase", Phase.DESLIGADO), "keeper não está jogando"),
        (lambda w: setattr(w.slot, "viewers", 1), "tela remota aberta"),
        (lambda w: setattr(w.feed.view, "hunter", "outro"), "o caçador outro não está liberado"),
    ],
)
async def test_gates_stop_before_touching_the_game(world: World, change: Any, reason: str) -> None:
    change(world)
    await world.runner.tick()
    assert world.browser.calls == []
    assert world.runner.status()["state"] == "parado"
    assert reason in world.runner.status()["reason"]


async def test_afk_or_open_window_pauses_without_clicking_anything_else(world: World) -> None:
    world.browser.prepare = {"ok": False, "why": "afk"}
    await world.runner.tick()
    assert world.browser.calls == ["prepare"]
    assert "AFK" in world.runner.status()["reason"]
    world.browser.prepare = {"ok": False, "why": "janela", "detail": ["FORJA"]}
    world.clock.now += 120
    await world.runner.tick()
    assert "FORJA" in world.runner.status()["reason"]
    assert not world.ledger.imported


async def test_page_reload_mid_read_is_retried_later(world: World) -> None:
    world.browser.fail = PlaywrightError("Execution context was destroyed")
    await world.runner.tick()
    assert world.runner.status()["state"] == "erro"
    world.browser.fail = None
    await world.runner.tick()  # antes do prazo de nova tentativa: não lê
    assert world.runner.status()["state"] == "erro"
    world.clock.now += 61
    await world.runner.tick()
    assert world.runner.status()["state"] == "sombra"


async def test_sale_push_is_recorded_and_brings_the_next_read_closer(world: World) -> None:
    await world.runner.tick()
    world.feed.on_frame(
        encode({"market_push": {"sold": {
            "listing_id": "4242", "kind": "MARKET_KIND_EXCHANGE", "quantity": "10",
            "currency": "MARKET_CURRENCY_GOLD", "total": "7179990", "net": "7179990",
            "def_id": "cambio:diamante",
        }}})
    )  # fmt: skip
    await world.runner.tick()
    fills = world.ledger.fills()
    assert [(f["listing_id"], f["net"], f["robot"]) for f in fills] == [(4242, 7_179_990, 0)]
    assert world.runner.state.next_read_at <= world.clock.now + 120


async def test_unknown_hunter_waits_without_touching_the_game(world: World) -> None:
    world.feed.view.hunter = None
    await world.runner.tick()
    assert world.browser.calls == []
    assert world.runner.status()["state"] == "esperando"


async def test_schema_is_fetched_once_when_the_bundle_was_missed(world: World) -> None:
    world.feed.schema = None
    await world.runner.tick()
    assert world.runner.status()["state"] == "esperando"
    assert world.browser.calls == []  # dá um minuto para a página entregar o bundle
    world.clock.now += 61
    await world.runner.tick()
    world.clock.now += 61
    await world.runner.tick()
    assert world.browser.calls == ["fetch_bundle"]


async def test_mode_off_never_reads(tmp_path: Path, world: World) -> None:
    off = MarketRunner(
        Settings(market_mode="off", market_game_users="mear"),
        1, world.browser, world.slot, world.store, world.feed, world.ledger, clock=world.clock,
    )  # fmt: skip
    await off.tick()
    assert world.browser.calls == [] and off.status()["state"] == "parado"
