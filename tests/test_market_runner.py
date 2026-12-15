from __future__ import annotations

import asyncio
import itertools
import json
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from app.brain.advice import BrainKnobs
from app.config import Settings
from app.market import engine, ui
from app.market import ledger as ledger_mod
from app.market import runner as runner_mod
from app.market.engine import Action, Kind
from app.market.feed import MarketFeed
from app.market.ledger import Ledger, LotState
from app.market.model import Side
from app.market.runner import MarketRunner
from app.market.study import MarketStudy
from app.policy import Phase
from app.routines.flags import FlagStore
from app.state import StateStore
from tests.market_fixtures import decoded, encode, frame, schema

_ids = itertools.count(900_001)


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
    """A página do jogo: cada passo responde ok e, como o jogo real, o servidor manda pelo
    WebSocket o book (aba Câmbio), as minhas vendas, a ordem criada (com id) e a cancelada."""

    feed: MarketFeed
    prepare: dict[str, Any] = field(default_factory=lambda: {"ok": True})
    prepare_args: list[dict[str, Any]] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)
    posted: list[dict[str, Any]] = field(default_factory=list)
    fail: Exception | None = None
    bundle: str | None = None
    confirm_posts: bool = True
    post_timeout: bool = False
    mail_pending: bool = False
    cancel_replies: list[dict[str, Any]] = field(default_factory=list)
    cancel_emits: list[int] = field(default_factory=list)
    # Tirar anúncio de item da vitrine dá certo: o jogo cancela o primeiro anúncio do robô com o
    # preço (e a quantidade, se pedida) e manda o `canceled`.
    listing_cancel_ok: bool = False
    extra_mine: list[dict[str, Any]] = field(default_factory=list)
    # Materiais (30/11): o que a vitrine (por nome buscado) e os pedidos devolvem pelo protocolo.
    vitrine: dict[str, list[dict[str, Any]]] | None = None
    sorted_vitrine: bool = True
    # Busca da vitrine que não volta (01/12: sem saber se há Pedra, nada de regra fixa).
    vitrine_ok: bool = True
    # A página do mercado inteiro (fixture `market_page`, 24 de 5794) chega DEPOIS da busca
    # filtrada (01/12 17:08, logo depois do reinício).
    stray_last: bool = False
    order_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    my_orders: list[dict[str, Any]] = field(default_factory=list)
    # O jogo cria o anúncio de item nesta moeda, seja qual for a pedida (o pior caso: a Pedra
    # sair em 💎 com o preço de ouro, ou a 1 de ouro com o preço de 💎).
    sell_coin: str | None = None
    # Como o Mercado abriu: pelo dock ou, na luta do Coliseu, pelo menu geral do jogo.
    opened_by: str = "dock"
    # Aba Histórico (estudo, 08/12): as vendas que ela manda; sem a aba, o jogo não a mostra.
    history: list[dict[str, Any]] = field(default_factory=list)
    history_tab: bool = True
    # Ordens de outros jogadores a mais no book do câmbio (ordem cruzada, 13/12) e o que o "Trocar"
    # responde: o `bought` da oferta, ou nada (outro jogador levou antes).
    book_extra: list[dict[str, Any]] = field(default_factory=list)
    take_answers: bool = True

    async def evaluate(self, script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if self.fail is not None:
            raise self.fail
        if script == ui.PREPARE_JS:
            self.calls.append("prepare")
            self.prepare_args.append(arg)
            return self.prepare
        if script == ui.OPEN_MARKET_JS:
            self.calls.append("open")
            self.feed.on_frame(frame("market_config"))
            return {"ok": True, "detail": [self.opened_by]}
        if script == ui.SHOW_TAB_JS:
            name = arg["name"]
            self.calls.append(f"tab:{name}")
            if name == ui.TAB_EXCHANGE:
                book = decoded("market_exchange_book")
                book["market_response"]["exchange_book"]["listings"].extend(self.book_extra)
                self.feed.on_frame(encode(book))
            elif name == ui.TAB_MINE:
                mine = decoded("market_mine")
                mine["market_response"]["mine"]["listings"].extend(self.extra_mine)
                self.feed.on_frame(encode(mine))
            elif name == ui.TAB_HISTORY:
                if not self.history_tab:
                    return {"ok": False, "why": "sem_aba"}
                sales = {"market_response": {"history": {"sales": self.history}}}
                self.feed.on_frame(encode(sales))
            return {"ok": True}
        if script == ui.CLOSE_MARKET_JS:
            self.calls.append("close")
            return {"ok": True}
        if script == ui.POST_EXCHANGE_JS:
            self.calls.append(f"post:{arg['side']}:{arg['a']}:{arg['b']}:{arg['quote']}")
            assert arg["until"] > 0  # o JS recebe o prazo
            self.posted.append(arg)
            selling = arg["side"] == "Diamante"
            listing = {
                "id": str(next(_ids)), "kind": "MARKET_KIND_EXCHANGE", "mine": True,
                "status": "MARKET_STATUS_ACTIVE",
                "currency": "MARKET_CURRENCY_GOLD" if selling else "MARKET_CURRENCY_DIAMOND",
                "quantity": str(arg["a"]), "total": str(arg["b"]),
                "created_at_ms": "1800000000000", "expires_at_ms": "1800086400000",
            }  # fmt: skip
            if self.post_timeout:
                # O clique chegou ao jogo, mas o passo estourou o prazo antes da resposta.
                self.post_timeout = False
                self.extra_mine.append(listing)
                raise TimeoutError
            if self.confirm_posts:
                self.feed.on_frame(encode({"market_response": {"created": {"listing": listing}}}))
                self.extra_mine.append(listing)
            return {"ok": True}
        if script == ui.CANCEL_EXCHANGE_JS:
            self.calls.append(f"cancel:{arg['prefix']}:{arg['maxRows']}")
            reply = self.cancel_replies.pop(0) if self.cancel_replies else {"ok": True}
            if reply.get("ok") and self.cancel_emits:
                closed = self.cancel_emits.pop(0)
                self.feed.on_frame(encode({"market_response": {"canceled": {"id": str(closed)}}}))
            return reply
        if script == ui.TAKE_EXCHANGE_JS:
            self.calls.append(f"trocar:{arg['side']}:{arg['seller']}:{arg['get']}:{arg['pay']}")
            hit = next(x for x in self.book_extra if x["seller_name"] == arg["seller"])
            if self.take_answers:
                self.book_extra.remove(hit)
                bought = {"id": hit["id"], "quantity": hit["quantity"], "total": hit["total"],
                          "remaining": "0", "to_mail": True}  # fmt: skip
                self.feed.on_frame(encode({"market_response": {"bought": bought}}))
            return {"ok": True}
        if script == ui.SEARCH_VITRINE_JS:
            self.calls.append(f"vitrine:{arg['name']}")
            if not self.vitrine_ok:
                return {"ok": False, "why": "sem_busca"}
            if self.vitrine is None:
                self.feed.on_frame(frame("market_page"))
            else:
                rows = self.vitrine.get(arg["name"], [])
                page = {"listings": rows, "total": len(rows) + (0 if self.sorted_vitrine else 30)}
                self.feed.on_frame(encode({"market_response": {"page": page}}))
                if self.stray_last:
                    self.feed.on_frame(frame("market_page"))
            return {"ok": True, "why": "ordenado" if self.sorted_vitrine else "sem_ordem"}
        if script == ui.BUY_LISTING_JS:
            self.calls.append(f"comprar:{arg['name']}:{arg['seller']}:{arg['quote']}:"
                              f"{arg['quantity']}")  # fmt: skip
            rows = (self.vitrine or {}).get(arg["name"], [])
            hit = next(r for r in rows if r["seller_name"] == arg["seller"])
            left = int(hit["quantity"]) - arg["quantity"]
            bought = {"id": hit["id"], "quantity": str(arg["quantity"]),
                      "total": str(int(hit["unit_price"]) * arg["quantity"]),
                      "remaining": str(left)}  # fmt: skip
            self.feed.on_frame(encode({"market_response": {"bought": bought}}))
            return {"ok": True}
        if script == ui.SEARCH_ORDERS_JS:
            self.calls.append(f"pedidos:{arg['name']}")
            rows = self.order_rows.get(arg["name"], [])
            self.feed.on_frame(encode({"market_response": {"order_page": {"orders": rows}}}))
            return {"ok": True}
        if script == ui.MY_ORDERS_JS:
            self.calls.append("meus_pedidos")
            mine = {"orders": self.my_orders, "open": len(self.my_orders), "limit": 20}
            self.feed.on_frame(encode({"market_response": {"my_orders": mine}}))
            return {"ok": True}
        if script == ui.SELL_ITEM_JS:
            qty = arg["quantity"] or 25
            self.calls.append(f"anunciar:{arg['name']}:{qty}x{arg['quote']}:{arg['currency']}"
                              f":{arg['receive']}")  # fmt: skip
            coin = self.sell_coin or ("DIAMOND" if arg["currency"] == "Diamante" else "GOLD")
            listing = {
                "id": str(next(_ids)), "kind": "MARKET_KIND_ITEM", "mine": True,
                "status": "MARKET_STATUS_ACTIVE", "currency": f"MARKET_CURRENCY_{coin}",
                "unit_price": str(arg["price"]), "quantity": str(qty),
                "def_id": "pedra-encantamento",
                "name": arg["name"], "created_at_ms": "1800000000000",
                "expires_at_ms": "1800172800000",
            }  # fmt: skip
            self.feed.on_frame(encode({"market_response": {"created": {"listing": listing}}}))
            self.extra_mine.append(listing)
            # As pedras anunciadas saem da mochila (no jogo vem pelo inventário).
            bag = self.feed.view.materials
            bag["pedra-encantamento"] = max(0, bag.get("pedra-encantamento", 0) - qty)
            return {"ok": True}
        if script == ui.NEW_REQUEST_JS:
            self.calls.append(f"pedir:{arg['name']}:{arg['quote']}:{arg['quantity']}")
            order = {
                "id": str(next(_ids)), "status": "MARKET_ORDER_STATUS_OPEN",
                "def_id": KEY_IDS[arg["name"]], "name": arg["name"],
                "currency": "MARKET_CURRENCY_GOLD", "unit_price": str(arg["price"]),
                "quantity": str(arg["quantity"]), "remaining": str(arg["quantity"]),
                "buyer_name": "mear", "mine": True, "created_at_ms": "1800000000000",
                "expires_at_ms": "1800172800000",
            }  # fmt: skip
            self.feed.on_frame(encode({"market_response": {"order_created": {"order": order}}}))
            self.my_orders.append(order)
            return {"ok": True}
        if script == ui.CANCEL_LISTING_JS and self.listing_cancel_ok:
            self.calls.append(f"cancelar:{arg['name']}:{arg['quote']}:{arg['quantity']}"
                              f":{arg['maxRows']}")  # fmt: skip
            hit = next(
                x
                for x in self.extra_mine
                if x["kind"] == "MARKET_KIND_ITEM"
                and x["status"] == "MARKET_STATUS_ACTIVE"
                and str(x["unit_price"]) == arg["quote"].replace(".", "")
                and (arg["quantity"] is None or x["quantity"] == str(arg["quantity"]))
            )
            hit["status"] = "MARKET_STATUS_CANCELED"
            self.feed.on_frame(
                encode({"market_response": {"canceled": {"id": hit["id"], "to_mail": True}}})
            )
            return {"ok": True}
        if script in (ui.CANCEL_LISTING_JS, ui.CANCEL_REQUEST_JS):
            self.calls.append(f"cancelar:{arg['name']}:{arg['quote']}")
            return {"ok": False, "why": "nao_achei"}
        if script == ui.PROBE_FORMS_JS:
            self.calls.append("probe")
            return {"ok": True, "pedido": {"inputs": [{"tag": "input"}] * 4, "where": "modal"},
                    "anuncio": {"inputs": [{"tag": "input"}], "where": "janela nova"},
                    "leftOpen": []}  # fmt: skip
        if script == ui.CLAIM_MAIL_JS:
            self.calls.append("mail")
            if not self.mail_pending:
                return {"ok": True, "why": "nada", "detail": ["igual"]}
            self.mail_pending = False
            # O ouro da venda entra no saldo pelo protocolo logo depois do "Reivindicar tudo".
            self.feed.on_frame(frame("character_patch_inventory"))
            return {"ok": True, "why": "tudo", "detail": ["mudou"]}
        raise AssertionError("script inesperado")

    async def fetch_proto_bundle(self) -> str | None:
        self.calls.append("fetch_bundle")
        return self.bundle


KEY_IDS = {
    "Chave do Ogro Tirano": "chave-ogro-tirano",
    "Chave da Matriarca Tumular": "chave-matriarca-tumular",
    "Chave do Minotauro do Labirinto": "chave-minotauro-do-labirinto",
    "Chave do Colosso Glacial": "chave-colosso-glacial",
}


@dataclass
class World:
    runner: MarketRunner
    feed: MarketFeed
    browser: FakeBrowser
    slot: FakeSlot
    store: StateStore
    clock: Clock
    ledger: Ledger
    flags: FlagStore
    paused: list[str | None]


# A base com que os números destes testes foram escritos (100💎 + 30M de ouro, a do dono até
# 03/12). O padrão agora é sem base; os testes do padrão passam `base=NO_BASE`.
OLD_BASE = (100, 30_000_000)
NO_BASE = (0, 0)


def build(
    tmp_path: Path,
    mode: str = "live",
    base: tuple[int, int] = OLD_BASE,
    study: MarketStudy | None = None,
) -> World:
    settings = Settings(
        market_emails="mear.mind@gmail.com",
        market_game_users="Mear",
        market_mode=mode,  # type: ignore[arg-type]
        market_base_diamonds=base[0],
        market_base_gold=base[1],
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
    flags = FlagStore(tmp_path / "routines.json")
    asyncio.run(flags.set(market=True))
    paused: list[str | None] = [None]
    runner = MarketRunner(settings, 1, browser, slot, store, feed, ledger, flags,
                          asyncio.Lock(), paused_by=lambda: paused[0], clock=clock,
                          study=study)  # fmt: skip
    runner.data_wait_s = runner.confirm_wait_s = 0.3  # o jogo de mentira responde na hora
    return World(runner, feed, browser, slot, store, clock, ledger, flags, paused)


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    w = build(tmp_path)
    yield w
    w.ledger.close()


@pytest.fixture
def shadow(tmp_path: Path) -> Iterator[World]:
    w = build(tmp_path, "shadow")
    yield w
    w.ledger.close()


@pytest.fixture
def free(tmp_path: Path) -> Iterator[World]:
    """Sem base (o padrão desde 03/12): a carteira inteira é giro."""
    w = build(tmp_path, base=NO_BASE)
    yield w
    w.ledger.close()


@pytest.fixture
def free_shadow(tmp_path: Path) -> Iterator[World]:
    w = build(tmp_path, "shadow", NO_BASE)
    yield w
    w.ledger.close()


def events(w: World) -> list[str]:
    return [e.message for e in w.store.events(100)]


# --- estudo do mercado (08/12) -------------------------------------------------------------------


def tape_sale(sid: int, at_ms: int) -> dict[str, Any]:
    # O Histórico público vem sem vendedor nem comprador (08/12, ao vivo).
    return {"id": str(sid), "listing_id": "599428", "kind": "MARKET_KIND_EXCHANGE",
            "currency": "MARKET_CURRENCY_DIAMOND", "quantity": "8800011", "unit_price": "800001",
            "total": "11", "sold_at_ms": str(at_ms), "seller_name": "",
            "buyer_name": ""}  # fmt: skip


def sold_exchange(lid: int, buyer: str) -> dict[str, Any]:
    """A nossa compra de 💎 vendida, como vem em "Minhas vendas" (com o comprador)."""
    return {"id": str(lid), "kind": "MARKET_KIND_EXCHANGE", "status": "MARKET_STATUS_SOLD",
            "currency": "MARKET_CURRENCY_DIAMOND", "quantity": "8800011", "total": "11",
            "def_id": "cambio:gold", "seller_name": "mear", "buyer_name": buyer, "mine": True,
            "created_at_ms": "1799999000000", "expires_at_ms": "1800085400000",
            "closed_at_ms": "1799999900000"}  # fmt: skip


def study_rows(path: Path, sql: str) -> list[Any]:
    import sqlite3

    conn = sqlite3.connect(path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


@pytest.fixture
def studied(tmp_path: Path) -> Iterator[World]:
    study = MarketStudy.open(tmp_path / "study.db")
    w = build(tmp_path, "shadow", study=study)
    yield w
    study.close()
    w.ledger.close()


@pytest.fixture
def broken_study(tmp_path: Path) -> Iterator[World]:
    study = MarketStudy.open(tmp_path / "study.db")
    study.close()  # conexão fechada: toda gravação falha
    w = build(tmp_path, "shadow", study=study)
    yield w
    w.ledger.close()


async def test_the_study_keeps_every_book_read_and_the_history_every_10_min(
    studied: World, tmp_path: Path
) -> None:
    w = studied
    w.browser.history = [tape_sale(1, 1_799_999_000_000)]
    w.browser.extra_mine.append(sold_exchange(599428, "paradox69"))
    await w.runner.tick()
    assert w.browser.calls[1:] == ["open", "tab:Câmbio", "tab:Minhas vendas",
                                   "tab:Histórico", "close"]  # fmt: skip
    w.browser.calls.clear()
    w.clock.now += 300  # 5 min: o book sim, o histórico não
    await w.runner.tick()
    assert "tab:Histórico" not in w.browser.calls and "tab:Câmbio" in w.browser.calls
    w.browser.history.append(tape_sale(2, 1_800_000_200_000))
    w.clock.now += 360  # 11 min do primeiro: o histórico de novo
    await w.runner.tick()
    assert "tab:Histórico" in w.browser.calls
    db = tmp_path / "study.db"
    assert len(study_rows(db, "SELECT at FROM book_reads")) == 3
    assert study_rows(db, "SELECT id, listing_id, seller, buyer FROM tape ORDER BY id") == [
        (1, 599428, "", ""), (2, 599428, "", "")]  # fmt: skip
    # Quem levou a nossa sai de "Minhas vendas", uma vez só, por mais olhadas que a mostrem (a
    # captura de "Minhas vendas" do laboratório já traz 35 ordens de câmbio vendidas, com nome).
    assert study_rows(db, "SELECT listing_id, side, diamonds, gold, buyer, closed_ms "
                          "FROM our_fills WHERE listing_id = 599428") == [
        (599428, "compra", 11, 8_800_011, "paradox69", 1_799_999_900_000)]  # fmt: skip
    assert study_rows(db, "SELECT COUNT(*), SUM(buyer <> '') FROM our_fills") == [(36, 36)]
    assert [r[0] for r in study_rows(db, "SELECT new FROM tape_reads ORDER BY at")] == [1, 1]
    assert study_rows(db, "SELECT value FROM meta WHERE key = 'hunter'") == [("mear",)]
    assert study_rows(db, "SELECT COUNT(*) FROM book_orders")[0][0] > 0


async def test_without_the_history_tab_the_look_goes_on_with_the_book(
    studied: World, tmp_path: Path
) -> None:
    w = studied
    w.browser.history_tab = False
    await w.runner.tick()
    assert w.runner.status()["state"] == "sombra"
    w.browser.calls.clear()
    w.clock.now += 700
    await w.runner.tick()
    assert "tab:Histórico" not in w.browser.calls  # desligado até o keeper reiniciar
    told = [m for m in events(w) if m.startswith("Estudo do mercado")]
    assert told == ["Estudo do mercado: o jogo não mostrou a aba Histórico; a coleta segue "
                    "só com o book"]  # fmt: skip
    assert len(study_rows(tmp_path / "study.db", "SELECT at FROM book_reads")) == 2


async def test_a_broken_study_never_stops_the_look(broken_study: World) -> None:
    w = broken_study
    await w.runner.tick()
    w.clock.now += 700
    await w.runner.tick()
    assert w.runner.status()["state"] == "sombra"
    told = [m for m in events(w) if m.startswith("Estudo do mercado")]
    assert told == ["Estudo do mercado: não gravei (ProgrammingError); o trading segue igual"]


# --- sombra -----------------------------------------------------------------------------------


async def test_shadow_reads_imports_and_records_without_acting(shadow: World) -> None:
    await shadow.runner.tick()
    assert shadow.browser.calls == ["prepare", "open", "tab:Câmbio", "tab:Minhas vendas", "close"]
    status = shadow.runner.status()
    assert status["state"] == "sombra"
    assert (status["best_ask"], status["best_bid"]) == (718_000, 650_000)
    assert [lot.diamonds for lot in shadow.ledger.lots()] == [50, 20, 10, 5, 138]
    assert status["plan"] and shadow.ledger.decisions()[0]["mode"] == "shadow"
    assert any(m.startswith("Sombra: faria vender 10💎 a 717.999") for m in events(shadow))


# --- ao vivo ----------------------------------------------------------------------------------


async def test_live_posts_confirms_and_books_the_orders(world: World) -> None:
    await world.runner.tick()
    posts = [c for c in world.browser.calls if c.startswith("post:")]
    # O plano do book real: 6 ações por ciclo (G7). Sem 3 dias de série o robô segura metade do
    # giro (223💎 -> até 111 vendidos ou à venda). Com 10 por lado (15/12) as 6 ações do 1º ciclo
    # são vendas em escada; a compra vem na olhada seguinte.
    assert posts[0] == "post:Diamante:10:7179990:717.999"
    assert len(posts) == 6
    orders = world.ledger.open_orders()
    assert [o.side for o in orders].count("venda") == 6 and len(orders) == 6
    # Cada venda separou a sua parte do lote em estoque, com o custo dele.
    selling = [lot for lot in world.ledger.lots() if lot.state is LotState.SELLING]
    assert sorted(lot.diamonds for lot in selling) == [5, 10, 10, 10, 10, 50]
    assert all(lot.listing_id for lot in selling)
    assert world.runner.status()["state"] == "ativo"
    assert any(m.startswith("Mercado: vender 10💎 a 717.999") for m in events(world))


async def test_unconfirmed_post_stops_the_cycle_without_guessing(world: World) -> None:
    world.browser.confirm_posts = False
    await world.runner.tick()
    assert len([c for c in world.browser.calls if c.startswith("post:")]) == 1
    assert world.ledger.open_orders() == []
    assert any("o jogo não confirmou" in m for m in events(world))


def test_status_carries_the_currency_card(world: World) -> None:
    # Painel lateral (08/12): a carteira e os materiais que o feed já leu, sem tocar na tela.
    world.clock.now += 30
    card = world.runner.status()["currencies"]
    assert (card["diamonds"], card["gold"]) == (323, 38_516_201)
    assert {c["id"]: c["qty"] for c in card["items"]}["nucleo-monarca"] == 1
    assert card["keys"]["total"] == 457
    assert card["age_s"] == 30
    assert world.browser.calls == []


async def test_status_shows_what_is_in_the_market_and_whose(world: World) -> None:
    # Dono, 15/12: "não consigo ver a currency que está dentro do mercado nem as ordens que estão
    # abertas". As do robô são as do livro; a venda feita à mão fica marcada.
    world.browser.extra_mine.append({
        "id": "777001", "kind": "MARKET_KIND_EXCHANGE", "mine": True,
        "status": "MARKET_STATUS_ACTIVE", "currency": "MARKET_CURRENCY_GOLD",
        "quantity": "5", "total": "6000000", "created_at_ms": "1800000000000",
        "expires_at_ms": "1800086400000",
    })  # fmt: skip
    await world.runner.tick()
    world.clock.now += 121  # a olhada seguinte, 2 min depois de agir
    await world.runner.tick()
    assert world.browser.calls.count("tab:" + ui.TAB_MINE) == 2
    held = world.runner.status()["currencies"]["market"]
    rows = {o["id"]: o for o in held["orders"]}
    # O que o jogo mostrou em Minhas vendas na olhada (o postado depois entra na seguinte).
    robot = {o.listing_id for o in world.ledger.open_orders()}
    shown = [o for o in held["orders"] if o["id"] in robot]
    assert shown and all(o["robot"] for o in shown)
    assert rows[777001]["robot"] is False and rows[777001]["unit"] == 1_200_000
    assert held["diamonds"] == sum(o["qty"] for o in held["orders"] if o["kind"] == "venda")
    assert held["gold"] == sum(o["total"] for o in held["orders"] if o["kind"] == "compra")


async def test_an_order_posted_in_the_look_is_the_robots_at_once(world: World) -> None:
    # 15/12: a compra a 1.109.827, postada na olhada, apareceu como "à mão". A marca era montada
    # antes de agir e o jogo manda "Minhas vendas" de novo com a ordem nova.
    await world.runner.tick()
    mine = decoded("market_mine")
    mine["market_response"]["mine"]["listings"].extend(world.browser.extra_mine)
    world.feed.on_frame(encode(mine))
    rows = {o["id"]: o for o in world.runner.status()["currencies"]["market"]["orders"]}
    robot = [o.listing_id for o in world.ledger.open_orders()]
    assert len(robot) == 6 and all(rows[i]["robot"] for i in robot)


async def test_post_past_the_deadline_is_adopted_from_my_sales(world: World) -> None:
    # 29/11: o passo estourou com o container no teto de CPU, mas o anúncio entrou no jogo.
    world.browser.post_timeout = True
    await world.runner.tick()
    status = world.runner.status()
    assert status["state"] == "erro"
    assert status["reason"] == "ciclo interrompido em vender 10💎 a 717.999 (TimeoutError)"
    assert status["uncertain"] == ["vender 10💎 a 717.999"]
    assert world.ledger.open_orders() == []
    world.clock.now += 61
    await world.runner.tick()
    adopted = [m for m in events(world) if "adotada no livro" in m]
    assert len(adopted) == 1 and "vender 10💎 a 717.999" in adopted[0]
    status = world.runner.status()
    assert status["uncertain"] == [] and status["untracked"] == []
    sells = [o for o in world.ledger.open_orders() if o.side == "venda"]
    # A adotada ocupa a vaga dela e o ciclo seguinte segue a escada, sem repetir: a adotada mais
    # as 6 ações do ciclo (10 por lado desde 15/12).
    assert len(sells) == 7 and len({o.listing_id for o in sells}) == 7


async def test_repeated_errors_keep_showing_up(world: World) -> None:
    world.browser.fail = TimeoutError()
    await world.runner.tick()
    world.clock.now += 61
    await world.runner.tick()
    reasons = [m for m in events(world) if "ciclo interrompido" in m]
    assert reasons == [
        "Mercado: ciclo interrompido em preparar a tela (TimeoutError, 2ª seguida)",
        "Mercado: ciclo interrompido em preparar a tela (TimeoutError)",
    ]


async def test_unconfirmed_post_that_never_shows_up_is_forgotten(world: World) -> None:
    world.browser.confirm_posts = False
    await world.runner.tick()
    assert world.runner.status()["uncertain"] == ["vender 10💎 a 717.999"]
    world.browser.confirm_posts = True
    world.clock.now += 700  # passa dos 10 min sem a ordem em Minhas vendas
    await world.runner.tick()
    assert any("não apareceu no jogo" in m for m in events(world))
    assert world.runner.status()["uncertain"] == []


async def test_sale_closes_the_cycle_and_the_lot_waits_to_rebuy(world: World) -> None:
    await world.runner.tick()
    order = next(o for o in world.ledger.open_orders() if o.diamonds == 10)
    world.feed.on_frame(encode({"market_push": {"sold": {
        "listing_id": str(order.listing_id), "kind": "MARKET_KIND_EXCHANGE", "quantity": "10",
        "currency": "MARKET_CURRENCY_GOLD", "total": str(order.gold), "net": str(order.gold),
    }}}))  # fmt: skip
    await world.runner.tick()
    lot = next(lot for lot in world.ledger.lots() if lot.id == order.lot_id)
    assert lot.state is LotState.BUYING and lot.sale_unit == 717_999
    profit = world.ledger.profit()
    # O 10💎 sai do lote mais caro com lucro no topo (30/11): o de 684.000, não o de 659.999.
    assert profit["cycles"] == 1 and profit["gold"] == (717_999 - 684_000) * 10
    assert any(f"ordem {order.listing_id} do robô vendeu" in m for m in events(world))


async def test_every_cycle_starts_at_the_mail(world: World) -> None:
    await world.runner.tick()
    # A tela primeiro (AFK/modal), depois o correio, depois o mercado.
    assert world.browser.calls[:3] == ["prepare", "mail", "open"]


def posts(w: World) -> int:
    return sum(1 for c in w.browser.calls if c.startswith("post:"))


async def settle(w: World) -> None:
    """Olha até o plano acabar (6 ações por ciclo; a carteira de mentira não desconta o ouro preso
    nas compras, então o ouro de giro abre uma compra por olhar até o teto de 10 por lado)."""
    for _ in range(12):
        before = posts(w)
        w.clock.now = w.runner.state.next_read_at + 1
        await w.runner.tick()
        if posts(w) == before:
            return
    raise AssertionError("o plano não acabou")


async def test_mail_and_book_drive_the_cadence(world: World) -> None:
    # Regra 15 (dono, 29/11): postou, olha em 2 min; nada mudou, 4; 8; até 15. Toda olhada lê o
    # correio e o book: o book também é gatilho (reposicionar), não só o correio.
    w = world
    w.browser.vitrine_ok = False  # só o câmbio: materiais (regra fixa de 01/12) fora
    await w.runner.tick()
    assert w.runner.state.interval_s == 120  # agiu: 2 min
    await settle(w)
    seen = [w.runner.state.interval_s]
    for _ in range(3):
        w.clock.now = w.runner.state.next_read_at + 1
        w.browser.calls.clear()
        await w.runner.tick()
        assert w.browser.calls[:3] == ["prepare", "mail", "open"]  # lê o book toda vez
        assert posts(w) == 0
        seen.append(w.runner.state.interval_s)
    assert seen == [240, 480, 900, 900]
    assert "nada mudou" in w.runner.status()["reason"]
    # Carta no correio (vendeu): reivindica tudo e volta a 2 min.
    w.browser.mail_pending = True
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    assert w.runner.state.interval_s == 120
    assert w.runner.status()["mail_claims"] == 1


async def test_book_move_that_needs_action_resets_to_two_minutes(world: World) -> None:
    w = world
    w.browser.vitrine_ok = False  # só o câmbio: materiais (regra fixa de 01/12) fora
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    assert w.runner.state.interval_s == 480
    # Uma ordem do robô vendeu (push): o lote volta a ser recomprado no próximo olhar.
    order = w.ledger.open_orders()[0]
    w.feed.on_frame(encode({"market_push": {"sold": {
        "listing_id": str(order.listing_id), "kind": "MARKET_KIND_EXCHANGE",
        "quantity": str(order.diamonds), "currency": "MARKET_CURRENCY_GOLD",
        "total": str(order.gold), "net": str(order.gold),
    }}}))  # fmt: skip
    w.clock.now += 121
    await w.runner.tick()
    assert w.runner.state.interval_s == 120


async def test_popups_closed_on_the_way_show_up_as_events(world: World) -> None:
    world.browser.prepare = {"ok": True, "detail": ["fechou Enquanto você estava fora…"]}
    await world.runner.tick()
    assert any("janelas do jogo: fechou Enquanto você estava fora" in m for m in events(world))
    assert "open" in world.browser.calls  # segue o ciclo normal depois de fechar


async def test_stuck_mail_does_not_count_as_movement(world: World) -> None:
    await world.runner.tick()
    original = world.browser.evaluate

    async def stuck(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.CLAIM_MAIL_JS:
            world.browser.calls.append("mail")
            return {"ok": True, "why": "preso", "detail": ["igual"]}
        return await original(script, arg, wait_s)

    world.browser.evaluate = stuck  # type: ignore[method-assign]
    world.clock.now = world.runner.state.next_read_at + 1
    world.browser.calls.clear()
    await world.runner.tick()
    assert world.browser.calls[:3] == ["prepare", "mail", "open"]
    assert any("carta que não saiu" in m for m in events(world))


# --- cadência (regra 15) ----------------------------------------------------------------------


async def test_shadow_cadence_grows_only_when_quiet(shadow: World) -> None:
    await shadow.runner.tick()  # primeira leitura: o topo do book "mudou" (de nada para algo)
    assert shadow.runner.state.interval_s == 120
    assert "mail" not in shadow.browser.calls  # sombra não reivindica nada
    shadow.clock.now += 121
    await shadow.runner.tick()  # nada mudou
    assert shadow.runner.state.interval_s == 240
    shadow.clock.now += 241
    await shadow.runner.tick()
    assert shadow.runner.state.interval_s == 480
    # Uma venda no meio: volta a 2 min na hora.
    shadow.feed.on_frame(encode({"market_push": {"sold": {"listing_id": "1", "quantity": "1"}}}))
    await shadow.runner.tick()
    assert shadow.runner.state.interval_s == 120


# --- bloqueios ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    "change, reason",
    [
        (lambda w: setattr(w.slot, "phase", Phase.DESLIGADO), "keeper não está jogando"),
        (lambda w: setattr(w.feed.view, "hunter", "outro"), "o caçador outro não está liberado"),
    ],
)
async def test_gates_stop_before_touching_the_game(world: World, change: Any, reason: str) -> None:
    change(world)
    await world.runner.tick()
    assert world.browser.calls == []
    assert reason in world.runner.status()["reason"]


async def test_flag_off_and_dungeons_pause_the_market(world: World) -> None:
    await world.flags.set(market=False)
    await world.runner.tick()
    assert world.browser.calls == []
    assert "desligada no painel" in world.runner.status()["reason"]
    await world.flags.set(market=True)
    world.paused[0] = "pausado: a rotina de masmorras está gastando chaves"
    await world.runner.tick()
    assert world.browser.calls == []
    assert "masmorras" in world.runner.status()["reason"]


async def test_remote_screen_does_not_pause(world: World) -> None:
    # O dono assiste pela tela remota (pedido de 29/11): o supervisor não entra no bloqueio.
    await world.runner.tick()
    assert "open" in world.browser.calls


async def test_afk_pauses_without_clicking_anything_else(world: World) -> None:
    world.browser.prepare = {"ok": False, "why": "afk"}
    await world.runner.tick()
    assert world.browser.calls == ["prepare"]
    assert "AFK" in world.runner.status()["reason"]
    assert not world.ledger.imported


async def test_page_reload_mid_cycle_is_retried_later(world: World) -> None:
    world.browser.fail = PlaywrightError("Execution context was destroyed")
    await world.runner.tick()
    assert world.runner.status()["state"] == "erro"
    world.browser.fail = None
    world.clock.now += 61
    await world.runner.tick()
    assert world.runner.status()["state"] == "ativo"


async def test_schema_is_fetched_once_when_the_bundle_was_missed(world: World) -> None:
    world.feed.schema = None
    await world.runner.tick()
    assert world.runner.status()["state"] == "esperando"
    world.clock.now += 61
    await world.runner.tick()
    world.clock.now += 61
    await world.runner.tick()
    assert world.browser.calls == ["fetch_bundle"]


# --- sonda dos formulários (F3/F4) ------------------------------------------------------------


async def test_form_probe_runs_once_and_is_written_to_the_slot(
    world: World, tmp_path: Path
) -> None:
    probe = tmp_path / "probe-forms.json"
    world.runner._probe_path = probe
    await world.runner.tick()
    assert world.browser.calls.count("probe") == 1
    data = json.loads(probe.read_text(encoding="utf-8"))
    assert data["pedido"]["where"] == "modal" and "at" in data
    assert any("sonda dos formulários gravada" in m for m in events(world))
    # O arquivo existe: não roda de novo (nem depois de reiniciar o keeper).
    world.clock.now = world.runner.state.next_read_at + 1
    await world.runner.tick()
    assert world.browser.calls.count("probe") == 1


async def test_form_probe_never_runs_in_shadow(shadow: World, tmp_path: Path) -> None:
    shadow.runner._probe_path = tmp_path / "probe-forms.json"
    await shadow.runner.tick()
    assert "probe" not in shadow.browser.calls


async def test_each_closed_popup_is_an_event_and_stuck_ones_only_once(world: World) -> None:
    stuck = 'não fechou Evento de guilda: <div class=evb style="a; b">'
    world.browser.prepare = {"ok": True, "detail": ["fechou Enquanto você estava fora…", stuck]}
    for _ in range(2):
        await world.runner.tick()
        world.clock.now = world.runner.state.next_read_at + 1
    seen = events(world)
    assert sum("janelas do jogo: fechou Enquanto" in m for m in seen) == 2
    assert sum("janelas do jogo: não fechou Evento de guilda" in m for m in seen) == 1


# --- execução: feita, pulada ou incerta (29/11) -----------------------------------------------


def two_sells(w: World, same: bool) -> tuple[int, int]:
    """Duas vendas de 10💎 do robô no livro (iguais ou não), tiradas do lote de 50 do estoque."""
    w.ledger.import_initial(at=1.0, working_diamonds=223, mid_unit=684_000)
    fifty = next(lot for lot in w.ledger.lots() if lot.diamonds == 50)
    w.ledger.record_post(501, "venda", 10, 8_500_000, fifty.id, 0, 1, False, at=2.0)
    gold = 8_500_000 if same else 8_400_000
    w.ledger.record_post(502, "venda", 10, gold, fifty.id, 0, 1, False, at=2.0)
    return 501, 502


def orders(w: World) -> dict[int, Any]:
    return {o.listing_id: o for o in w.ledger.open_orders()}


async def test_refused_cancel_only_skips_its_own_repost(world: World) -> None:
    a, b = two_sells(world, same=False)
    world.browser.cancel_replies = [{"ok": False, "why": "ambigua"}, {"ok": True}]
    world.browser.cancel_emits = [b]
    lot_a = orders(world)[a].lot_id
    lot_b = orders(world)[b].lot_id
    actions = [
        Action(Kind.CANCEL, Side.ASK, 10, 850_000, "t", lot_id=lot_a, listing_id=a),
        Action(Kind.CANCEL, Side.ASK, 10, 840_000, "t", lot_id=lot_b, listing_id=b),
        Action(Kind.POST, Side.ASK, 10, 839_000, "t", lot_id=lot_a, after=a),
        Action(Kind.POST, Side.ASK, 10, 838_000, "t", lot_id=lot_b, after=b),
    ]
    await world.runner._execute(actions, orders(world))
    posts = [c for c in world.browser.calls if c.startswith("post:")]
    assert posts == ["post:Diamante:10:8380000:838.000"]  # só a repostagem da que cancelou
    assert a in orders(world)  # a recusada fica como estava
    assert any("não cancelei a ordem 501 (ambigua)" in m for m in events(world))


async def test_twin_cancel_books_the_order_the_game_closed(world: World) -> None:
    a, b = two_sells(world, same=True)
    world.browser.cancel_emits = [b]  # o jogo cancelou a "outra" das duas iguais
    lot_a = orders(world)[a].lot_id
    actions = [
        Action(Kind.CANCEL, Side.ASK, 10, 850_000, "t", lot_id=lot_a, listing_id=a),
        Action(Kind.POST, Side.ASK, 10, 839_000, "t", lot_id=lot_a, after=a),
    ]
    await world.runner._execute(actions, orders(world))
    assert world.browser.calls[-2].startswith("cancel:10 Diamante:2")  # 2 linhas iguais do robô
    assert b not in orders(world) and a in orders(world)
    assert not [c for c in world.browser.calls if c.startswith("post:")]  # replaneja na próxima
    assert any("cancelei a ordem 502, igual à 501" in m for m in events(world))


async def test_actions_count_for_the_hourly_caps_and_leave_after_an_hour(world: World) -> None:
    # 30/11: a trava limita ações e cancelamentos por hora e o motor para a guerra de +1 pelo que
    # o robô fez na última hora, lido do livro (sobrevive a deploy e reinício).
    await world.runner.tick()
    posted = len([c for c in world.browser.calls if c.startswith("post:")])
    hour = world.ledger.recent_activity(world.clock.now - 3_600)
    assert posted and (hour.actions, hour.cancels, hour.moves) == (posted, 0, {})
    assert world.ledger.recent_activity(world.clock.now + 1).actions == 0


# --- materiais: Pedra e chaves (30/11) ----------------------------------------------------------


def stone(unit: int, quantity: int, seller: str) -> dict[str, Any]:
    return {"id": str(next(_ids)), "kind": "MARKET_KIND_ITEM", "status": "MARKET_STATUS_ACTIVE",
            "currency": "MARKET_CURRENCY_GOLD", "unit_price": str(unit), "quantity": str(quantity),
            "total": str(unit * quantity), "name": "Pedra de Encantamento",
            "def_id": "pedra-encantamento", "seller_name": seller}  # fmt: skip


def key_order(name: str, unit: int, remaining: int, buyer: str) -> dict[str, Any]:
    return {"id": str(next(_ids)), "status": "MARKET_ORDER_STATUS_OPEN",
            "def_id": KEY_IDS[name], "name": name, "currency": "MARKET_CURRENCY_GOLD",
            "unit_price": str(unit), "quantity": str(remaining), "remaining": str(remaining),
            "buyer_name": buyer}  # fmt: skip


async def test_materials_keep_stones_and_ask_keys_at_the_ceiling(world: World) -> None:
    w = world
    stones = [stone(255_000, 212, "leozinho"), stone(270_000, 30, "x"),
              stone(1, 5, "oferta-em-diamante")]  # fmt: skip
    stones[2]["currency"] = "MARKET_CURRENCY_DIAMOND"  # outra moeda: não é cotação
    w.browser.vitrine = {"Pedra de Encantamento": stones}
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()  # o câmbio age nesta olhada: materiais esperam
    assert not [c for c in w.browser.calls if c.startswith("vitrine:")]
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    calls = w.browser.calls
    assert "vitrine:Pedra de Encantamento" in calls and "meus_pedidos" in calls
    # As 25 pedras da mochila ficam (dono, 10/12: "Vamos parar de vender pedra de encantamento").
    assert not [c for c in calls if c.startswith("anunciar:")]
    # Só a chave com id confirmado (o Ogro, visto no pedido do maraad): no teto pelo lucro da
    # Pedra (0,818 * 254.999 = 208.589; dono, 01/12: não 1 acima do rival) e dentro do ouro de
    # sobra (~8,5M acima da base).
    asked = [c for c in calls if c.startswith("pedir:")]
    assert asked == ["pedir:Chave do Ogro Tirano:208.589:40"]
    listings = w.ledger.open_goods("anuncio")
    requests = w.ledger.open_goods("pedido")
    assert listings == []
    assert [(g.def_id, g.quantity, g.unit) for g in requests] == [("chave-ogro-tirano", 40,
                                                                   208_589)]  # fmt: skip
    # Na olhada seguinte não repete: o pedido conta no total.
    w.feed.on_frame(encode({"inventory_delta": {"removed": []}}))
    w.feed.view.materials["pedra-encantamento"] = 0
    w.browser.calls.clear()
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert not [c for c in w.browser.calls if c.startswith(("anunciar:", "pedir:"))]


async def test_stones_in_the_bag_never_go_to_the_vitrine(world: World) -> None:
    # Dono, 10/12: "Vamos parar de vender pedra de encantamento". Com pedra na bolsa e Pedra à
    # venda na vitrine, nenhuma olhada anuncia, e a olhada de 5 min com pedra na bolsa acabou.
    w = world
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    w.browser.calls.clear()
    w.clock.now += 6 * 60
    await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" not in w.browser.calls
    w.clock.now += 25 * 60
    await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    assert not [c for c in w.browser.calls if c.startswith("anunciar:")]
    assert w.ledger.open_goods("anuncio") == []
    assert w.flags.flags.market is True
    notes = w.runner.status()["materials_notes"]
    assert "25 pedras na bolsa: Pedra fora da venda (dono, 10/12)" in notes


async def test_robot_stone_listings_in_diamonds_leave_the_vitrine(world: World) -> None:
    # Dono, 10/12: a Pedra sai da venda, e os anúncios do robô saem da vitrine (até o teto de 3
    # ações da olhada); os dois de 10 são linhas iguais na tela, e o cancelamento de qualquer um
    # deles conta.
    w = world
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.listing_cancel_ok = True
    w.feed.view.materials["pedra-encantamento"] = 0
    old = []
    for n, qty in enumerate((10, 10, 60)):
        listing = {
            "id": str(9000 + n), "kind": "MARKET_KIND_ITEM", "mine": True,
            "status": "MARKET_STATUS_ACTIVE", "currency": "MARKET_CURRENCY_DIAMOND",
            "unit_price": "1", "quantity": str(qty), "def_id": "pedra-encantamento",
            "name": "Pedra de Encantamento", "created_at_ms": str(1_799_990_000_000 + n),
            "expires_at_ms": "1800172800000",
        }  # fmt: skip
        w.browser.extra_mine.append(listing)
        w.ledger.record_good("anuncio", 9000 + n, "pedra-encantamento", qty, 1,
                             1_799_990_000_000 + n, 1_800_172_800_000)  # fmt: skip
        old.append(listing)
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    cancels = [c for c in w.browser.calls if c.startswith("cancelar:")]
    assert cancels == ["cancelar:Pedra de Encantamento:1:10:2",
                       "cancelar:Pedra de Encantamento:1:10:1",
                       "cancelar:Pedra de Encantamento:1:60:1"]  # fmt: skip
    assert w.ledger.open_goods("anuncio") == []
    assert all(x["status"] == "MARKET_STATUS_CANCELED" for x in old)
    assert any("tirar da vitrine 60 pedras a 1💎 (a 1💎; Pedra fora da venda" in m
               for m in events(w))  # fmt: skip


async def test_materials_use_the_fixed_rule_without_a_stone_in_gold(world: World) -> None:
    # Dono, 01/12: vitrine lida e sem Pedra em ouro de outro jogador para dar o preço: chave a
    # 180.000 (no teto, o rival a 175.000 não importa). A Pedra fica na bolsa (dono, 10/12).
    w = world
    w.browser.vitrine = {}  # vitrine sem Pedra em ouro
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    acted = [c for c in w.browser.calls if c.startswith(("anunciar:", "pedir:"))]
    assert acted == ["pedir:Chave do Ogro Tirano:180.000:47"]
    notes = w.runner.status()["materials_notes"]
    assert "sem Pedra em ouro na vitrine: regra fixa (chave até 180.000)" in notes


async def test_materials_never_buy_keys_when_the_vitrine_search_fails(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    # Busca que não voltou: não se sabe se há Pedra à venda, então nem a regra fixa vale.
    w = world
    w.browser.vitrine_ok = False
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    with caplog.at_level("INFO", logger="app.market.runner"):
        await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    assert not [c for c in w.browser.calls if c.startswith(("anunciar:", "pedir:"))]
    assert "chaves esperam a cotação da Pedra" in w.runner.status()["materials_notes"]
    assert "vitrine Pedra de Encantamento: busca falhou (sem_busca)" in caplog.messages


async def test_materials_ignore_a_vitrine_page_without_the_search_filter(
    world: World, caplog: pytest.LogCaptureFixture
) -> None:
    # 01/12 17:08: a página do mercado inteiro chegou depois da busca filtrada e foi lida como
    # "nenhuma Pedra em ouro": regra fixa, Pedra a 350.000 e dois pedidos de chave cancelados.
    # Agora a leitura falha: nada de regra fixa, de anúncio nem de cancelamento.
    w = world
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.stray_last = True
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    with caplog.at_level("INFO", logger="app.market.runner"):
        await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    acted = ("anunciar:", "pedir:", "comprar:", "cancelar:")
    assert not [c for c in w.browser.calls if c.startswith(acted)]
    notes = w.runner.status()["materials_notes"]
    assert "chaves esperam a cotação da Pedra" in notes
    assert not any("regra fixa" in n for n in notes)
    assert any(m.startswith("vitrine Pedra de Encantamento: página sem o filtro da busca "
                            "(24 na página de 5794;") for m in caplog.messages)  # fmt: skip
    # A busca filtrada por último (o normal) segue valendo.
    w.browser.stray_last = False
    w.browser.calls.clear()
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert [c for c in w.browser.calls if c.startswith("pedir:")] == [
        "pedir:Chave do Ogro Tirano:208.589:40"
    ]


def test_a_search_page_is_one_with_only_the_item_searched() -> None:
    # A busca do jogo é por trecho: a Pedra Bruta vem junto e não invalida a página.
    @dataclass
    class Row:
        name: str

    @dataclass
    class View:
        page: list[Row]
        page_at: float = 10.0

    assert runner_mod._page_for(View([Row("Pedra de Encantamento"),
                                      Row("Pedra de Encantamento Bruta")]), 5.0,
                                "Pedra de Encantamento")  # fmt: skip
    assert runner_mod._page_for(View([]), 5.0, "Pedra de Encantamento")  # nada à venda
    assert not runner_mod._page_for(View([Row("Pedra de Encantamento"), Row("Botas de Assassino")]),
                                    5.0, "Pedra de Encantamento")  # fmt: skip
    assert not runner_mod._page_for(View([], page_at=1.0), 5.0, "Pedra de Encantamento")


def key_listing(name: str, unit: int, quantity: int, seller: str) -> dict[str, Any]:
    row = stone(unit, quantity, seller)
    row.update({"name": name, "def_id": KEY_IDS[name]})
    return row


async def test_materials_buy_keys_listed_below_the_ceiling(world: World) -> None:
    # 30/11: a chave anunciada na vitrine também entra (a única compra de anúncio alheio, G6).
    w = world
    ogro = "Chave do Ogro Tirano"
    w.browser.vitrine = {
        "Pedra de Encantamento": [stone(255_000, 212, "leozinho")],
        ogro: [key_listing(ogro, 150_000, 20, "lanres"), key_listing(ogro, 260_000, 50, "caro")],
    }
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    calls = w.browser.calls
    # Os 20 da lanres a 150.000 (abaixo do teto de 208.589); os de 260.000 ficam.
    assert "comprar:Chave do Ogro Tirano:lanres:150.000:20" in calls
    assert not [c for c in calls if ":caro:" in c]
    # O resto da falta vira pedido no teto, com o ouro que sobrou depois da compra (~5,5M).
    assert [c for c in calls if c.startswith("pedir:")] == ["pedir:Chave do Ogro Tirano:208.589:26"]
    assert any("comprar 20 Chave do Ogro Tirano a 150.000 de lanres" in m for m in events(w))


async def test_materials_wait_when_the_vitrine_cannot_be_sorted(world: World) -> None:
    # Sem "Menor preço" e com mais anúncios do que a página traz, a cotação não é confiável.
    w = world
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.sorted_vitrine = False
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    assert not [c for c in w.browser.calls if c.startswith(("anunciar:", "pedir:", "comprar:"))]
    assert "chaves esperam a cotação da Pedra" in w.runner.status()["materials_notes"]


async def test_each_look_records_the_wallet_and_what_the_robot_holds(world: World) -> None:
    # 30/11: a carteira (livre + presa nas ordens do robô) entra no livro a cada olhada.
    # O retrato é do começo da olhada (saldo e ordens lidos juntos, antes de agir).
    await world.runner.tick()
    first = world.ledger.wallet_points(0.0)
    assert len(first) == 1 and (first[0].bid_gold, first[0].ask_diamonds) == (0, 0)
    wallet = world.feed.view.wallet
    assert wallet is not None
    assert (first[0].gold, first[0].diamonds) == (wallet.gold, wallet.diamonds)
    orders = world.ledger.open_orders()
    assert orders  # a 1ª olhada postou ordens
    world.clock.now += 3_600
    await world.runner.tick()
    last = world.ledger.wallet_points(0.0)[-1]
    assert last.at > first[0].at
    assert last.bid_gold == sum(o.gold for o in orders if o.side == "compra")
    assert last.ask_diamonds == sum(o.diamonds for o in orders if o.side == "venda")


async def test_the_wallet_counts_what_is_left_of_requests_keys_and_listed_stones(
    world: World,
) -> None:
    # Revisão de 30/11: o pedido de chave contava o ouro inteiro até fechar (as chaves entregues
    # contavam duas vezes, depois sumiam de uma vez), e chaves na bolsa e Pedras à venda não
    # entravam. Agora: ouro do que falta chegar, chaves da bolsa e Pedras dos anúncios do robô.
    w = world
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    (request,) = w.ledger.open_goods("pedido")
    assert (request.quantity, request.unit) == (40, 208_589)
    # 30 chaves entregues (push do jogo) e já na bolsa; um anúncio de 25 pedras do robô (de antes
    # de 10/12, quando a Pedra ia à venda) com 15 vendidas.
    delivered = {"id": str(request.game_id), "def_id": "chave-ogro-tirano",
                 "unit_price": "208589", "quantity": "40", "remaining": "10",
                 "mine": True}  # fmt: skip
    w.feed.on_frame(encode({"market_push": {"order": {"order": delivered, "quantity": "30",
                                                      "total": str(30 * 208_589)}}}))  # fmt: skip
    w.feed.view.materials["pedra-encantamento"] = 0
    w.feed.view.materials["chave-ogro-tirano"] = 30
    w.browser.extra_mine.append({
        "id": "9100", "kind": "MARKET_KIND_ITEM", "mine": True,
        "status": "MARKET_STATUS_ACTIVE", "currency": "MARKET_CURRENCY_GOLD",
        "unit_price": "254999", "quantity": "10", "def_id": "pedra-encantamento",
        "name": "Pedra de Encantamento", "created_at_ms": "1799990000000",
        "expires_at_ms": "1800172800000",
    })  # fmt: skip
    w.ledger.record_good("anuncio", 9100, "pedra-encantamento", 25, 254_999, 1_799_990_000_000,
                         1_800_172_800_000)  # fmt: skip
    w.clock.now += 31 * 60
    await w.runner.tick()
    point = w.ledger.wallet_points(0.0)[-1]
    assert point.request_gold == 10 * 208_589  # não 40
    keys = sum(n for d, n in w.feed.view.materials.items() if d.startswith("chave-"))
    assert point.keys == keys >= 30
    assert point.listed_stones == 10


async def test_gold_profit_flag_keeps_the_spare_gold_out_of_new_bids(world: World) -> None:
    # Lucro em ouro (30/11): com a chave ligada no painel o ouro de giro não abre compra nova (a
    # sobra fica em ouro); as vendas seguem iguais.
    w = world
    await w.flags.set(gold_profit=True)
    await settle(w)
    assert not [o for o in w.ledger.open_orders() if o.side == "compra"]
    assert [o for o in w.ledger.open_orders() if o.side == "venda"]
    notes = w.runner.status()["notes"]
    assert "lucro em ouro: a sobra fica em ouro, sem compra nova de cristal" in notes


@pytest.mark.parametrize("gold_profit", [False, True])
async def test_gold_profit_does_not_take_key_gold_for_an_empty_bid_slot(
    world: World, gold_profit: bool
) -> None:
    # Sem compra nova no câmbio, vaga de compra sem ouro para 5💎 não cancela pedido de chave (senão
    # o pedido saía, o ouro ficava parado e o pedido voltava na olhada seguinte).
    w = world
    await w.flags.set(gold_profit=True)  # sem compras novas: as 6 vagas de compra ficam livres
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    (request,) = w.ledger.open_goods("pedido")
    assert not [o for o in w.ledger.open_orders() if o.side == "compra"]
    await w.flags.set(gold_profit=gold_profit)
    # O ouro livre cai abaixo de um lote de 5 acima da base (e não há recompra esperando).
    assert w.feed.view.wallet is not None
    w.feed.view.wallet = replace(w.feed.view.wallet, gold=30_000_000 + 1_000_000)
    w.browser.calls.clear()
    w.clock.now += 31 * 60
    await w.runner.tick()
    cancelled = [c for c in w.browser.calls if c.startswith("cancelar:Chave")]
    assert bool(cancelled) is not gold_profit
    if gold_profit:
        assert [g.game_id for g in w.ledger.open_goods("pedido")] == [request.game_id]


# --- sem base (03/12) ---------------------------------------------------------------------------


def test_the_default_is_no_base() -> None:
    # Dono, 03/12: "o keeper pode usar todo meu dinheiro". Só o Env da stack volta a guardar base.
    fields = Settings.model_fields
    assert (fields["market_base_diamonds"].default, fields["market_base_gold"].default) == NO_BASE


async def test_without_a_base_the_book_starts_with_the_whole_wallet(free_shadow: World) -> None:
    w = free_shadow
    await w.runner.tick()
    wallet = w.feed.view.wallet
    assert wallet is not None
    # Com a base de 100💎 o livro começava com 223; sem ela, com os 323 da carteira.
    assert sum(lot.diamonds for lot in w.ledger.lots()) == wallet.diamonds == 323
    status = w.runner.status()
    assert status["base"] == {"diamonds": 0, "gold": 0}
    assert status["working"] == status["wallet"]
    assert any(m.endswith("(sem base: a carteira inteira)") for m in events(w))


async def test_without_a_base_the_robot_still_stops_at_ten_orders_per_side(free: World) -> None:
    # "10 pra cada lado, total 20" (15/12; eram 6 desde 03/12): a carteira inteira no giro, ouro
    # para muito mais do que 10 compras, e o robô para nas 10. A venda para em 9: sem 3 dias de
    # série ele segura metade do cristal (160💎 de 323 vendidos ou à venda).
    w = free
    assert w.feed.view.wallet is not None
    w.feed.view.wallet = replace(w.feed.view.wallet, gold=5_000_000_000)
    await settle(w)
    sides = [o.side for o in w.ledger.open_orders()]
    assert (sides.count("venda"), sides.count("compra")) == (9, 10)
    # Mais olhadas não abrem a 11ª compra.
    for _ in range(3):
        w.clock.now = w.runner.state.next_read_at + 1
        await w.runner.tick()
    assert len(w.ledger.open_orders()) == 19


@pytest.mark.parametrize(("gold", "quantity"), [(None, 184), (5_000_000_000, 200)])
async def test_without_a_base_the_keys_get_the_whole_gold_up_to_200(
    free: World, gold: int | None, quantity: int
) -> None:
    # Com a base de 30M sobravam ~8,5M e o pedido saía com 40 chaves. Sem base, os 38,5M da
    # carteira pagam 184 (38,5M ÷ 208.589); com ouro para muito mais, o pedido para nas 200.
    w = free
    await w.flags.set(gold_profit=True)  # o câmbio não abre compra nova: o ouro fica livre
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    ogro = "Chave do Ogro Tirano"
    w.browser.order_rows = {ogro: [key_order(ogro, 175_000, 200, "maraad")]}
    if gold is not None:
        assert w.feed.view.wallet is not None
        w.feed.view.wallet = replace(w.feed.view.wallet, gold=gold)
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    asked = [c for c in w.browser.calls if c.startswith("pedir:")]
    assert asked == [f"pedir:Chave do Ogro Tirano:208.589:{quantity}"]


async def test_keys_in_the_bag_without_a_confirmed_id_count_toward_the_200(world: World) -> None:
    # Só o Ogro tem o id confirmado (o pedido do maraad); 190 Matriarcas na bolsa e nenhuma busca
    # que confirme o id dela. A bolsa dela valia 0 e o robô pedia 40 de Ogro (o que o ouro dava):
    # 230 chaves. Agora ela conta pelo id conhecido e o pedido sai com as 10 que faltam.
    w = world
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    ogro = "Chave do Ogro Tirano"
    w.browser.order_rows = {ogro: [key_order(ogro, 175_000, 200, "maraad")]}
    w.feed.view.materials["chave-matriarca-tumular"] = 190
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    asked = [c for c in w.browser.calls if c.startswith("pedir:")]
    assert asked == ["pedir:Chave do Ogro Tirano:208.589:10"]


async def test_a_cancel_that_fails_does_not_let_another_request_pass_the_200(
    world: World,
) -> None:
    # O pedido de 200 Ogros a 230.000 ficou acima do teto (208.589) e sai; a vaga dele vira pedido
    # de Matriarca e de Ogro. O jogo não achou o pedido para cancelar: o de Ogro dependia dele
    # (`after`) e já não saía, mas o de Matriarca não dependia e saía, fechando 300 chaves.
    w = world
    ogro, matriarca = "Chave do Ogro Tirano", "Chave da Matriarca Tumular"
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.order_rows = {ogro: [key_order(ogro, 175_000, 200, "maraad")],
                            matriarca: [key_order(matriarca, 175_000, 200, "maraad")]}  # fmt: skip
    ours = {**key_order(ogro, 230_000, 200, "mear"), "mine": True,
            "created_at_ms": "1800000000000", "expires_at_ms": "1800172800000"}  # fmt: skip
    w.browser.my_orders = [ours]
    w.ledger.record_good("pedido", int(ours["id"]), KEY_IDS[ogro], 200, 230_000,
                         1_800_000_000_000, 1_800_172_800_000)  # fmt: skip
    await w.runner.tick()
    await settle(w)
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    calls = w.browser.calls
    assert "cancelar:Chave do Ogro Tirano:230.000" in calls  # tentou, e o jogo não achou
    assert not [c for c in calls if c.startswith("pedir:")]
    assert [(g.def_id, g.quantity) for g in w.ledger.open_goods("pedido")] == [(KEY_IDS[ogro], 200)]


# --- cérebro (F5) ------------------------------------------------------------------------------

UNKNOWN_MODAL = {
    "classes": ["novoModal"], "title": "Novidade", "text": "NOVIDADE Confira",
    "buttons": [{"label": "CONTINUAR", "place": "acoes", "primary": True}],
}  # fmt: skip


async def test_unknown_modal_is_kept_for_the_brain_and_cleared_when_gone(world: World) -> None:
    world.browser.prepare = {"ok": False, "why": "modal", "detail": ["NOVIDADE Confira"],
                             "unknown": [UNKNOWN_MODAL]}  # fmt: skip
    await world.runner.tick()
    assert world.browser.calls == ["prepare"]
    first = world.runner.unknown_since
    assert first == world.clock.now
    signatures = [m.signature for m in world.runner.unknown_modals]
    assert signatures == ["classe:novoModal|titulo:Novidade"]
    assert world.runner.unknown_modals[0].buttons[0].place == "acoes"
    world.clock.now += 120
    await world.runner.tick()
    assert world.runner.unknown_since == first  # o mesmo modal: a hora do começo fica
    world.browser.prepare = {"ok": True}
    world.clock.now += 120
    await world.runner.tick()
    assert world.runner.unknown_modals == () and world.runner.unknown_since is None


async def test_brain_knobs_reach_the_engine(world: World) -> None:
    # Compra pausada pelo cérebro: o mesmo book do teste ao vivo posta só as vendas.
    paused = engine.Knobs(paused=frozenset({Side.BID}))
    world.runner._knobs = lambda _now: BrainKnobs(exchange=paused)
    await world.runner.tick()
    posts = [c for c in world.browser.calls if c.startswith("post:")]
    assert posts and all(p.startswith("post:Diamante:") for p in posts)
    assert any("cérebro: compra pausada" in n for n in world.runner.state.last_notes)


async def test_coliseum_fight_opens_the_market_by_the_game_menu_and_says_so_once(
    world: World,
) -> None:
    # Dono, 01/12: na luta do Coliseu o menu do HUD some; o mercado não para por isso.
    world.browser.opened_by = "menu"
    await world.runner.tick()
    assert any(c.startswith("post:") for c in world.browser.calls)  # olhou e agiu
    world.clock.now += 600
    await world.runner.tick()
    said = [m for m in events(world) if "luta do Coliseu" in m]
    assert len(said) == 1
    world.browser.opened_by = "dock"
    world.clock.now += 600
    await world.runner.tick()
    world.browser.opened_by = "menu"
    world.clock.now += 600
    await world.runner.tick()
    assert len([m for m in events(world) if "luta do Coliseu" in m]) == 2  # luta nova


async def test_unknown_windows_close_by_escape_unless_the_owner_is_watching(world: World) -> None:
    # Dono, 02/12: "pra fechar uma janela que o robô não quer usar, é só clicar nela e apertar esc".
    # Sem ninguém na tela remota, o preparo fecha pelo Esc; com o dono vendo, pode ser dele: não.
    await world.runner.tick()
    assert world.browser.prepare_args[-1]["esc"] is True
    world.slot.viewers = 1
    world.clock.now = world.runner.state.next_read_at + 1
    await world.runner.tick()
    assert world.browser.prepare_args[-1]["esc"] is False


# --- estoque do livro contra a carteira (03/12) ------------------------------------------------
# Em 03/12 o livro tinha 184💎 (139 em estoque + 45 à venda) e a carteira 66: o dono gastou jogando
# e o cristal continuou nos lotes.


def stock(w: World) -> int:
    return sum(lot.diamonds for lot in w.ledger.lots() if lot.state is LotState.STOCK)


async def look(w: World) -> None:
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()


# Garantias dos anúncios do próprio dono na fixture de "Minhas vendas" (captura de 29/11): duas
# essências e uma sombra anunciadas em 💎, 1💎 cada; o item anunciado em ouro não prende nada.
OWNER_GUARANTEES = 3


def spend(w: World, diamonds: int) -> None:
    """O dono gasta `diamonds` do estoque: a carteira fica com a base (100), o estoque que sobra
    e sem as garantias de 1💎 (as das ordens abertas do robô e as dos anúncios do dono em 💎)."""
    wallet = w.feed.view.wallet
    assert wallet is not None
    left = 100 + stock(w) - diamonds - len(w.ledger.open_orders()) - OWNER_GUARANTEES
    w.feed.view.wallet = replace(wallet, diamonds=left)


def owner_listing(listing_id: int, **fields: str) -> dict[str, Any]:
    """Um anúncio ativo do dono em "Minhas vendas" (fora do livro do robô)."""
    return {
        "id": str(listing_id),
        "mine": True,
        "status": "MARKET_STATUS_ACTIVE",
        "created_at_ms": "1800000000000",
        "expires_at_ms": "1800086400000",
        **fields,
    }


async def test_crystal_the_owner_spent_leaves_the_book_after_two_clean_looks(world: World) -> None:
    await settle(world)
    assert stock(world) == 113 and not any("não estão na carteira" in m for m in events(world))
    spend(world, 40)
    await look(world)
    assert stock(world) == 113  # a 1ª olhada limpa só anota a falta
    await look(world)
    # Sai do lote mais barato (50💎 a 659.999 vira 10): o que fica no livro é o mais caro.
    assert stock(world) == 73
    cheapest = min(world.ledger.lots(), key=lambda lot: lot.cost_unit or 10**9)
    assert (cheapest.diamonds, cheapest.cost_unit) == (10, 659_999)
    assert any(
        m == "Mercado: 40💎 do estoque do livro não estão na carteira (gastos fora do robô): "
        "baixa em 1 lotes, dos mais baratos, custo 659.999; estoque do livro de 113💎 para 73💎"
        for m in events(world)
    )
    await look(world)
    await look(world)
    assert stock(world) == 73  # livro e carteira batem: nada mais sai


async def test_crystal_on_its_way_in_the_mail_is_not_written_off(world: World) -> None:
    await settle(world)
    spend(world, 40)
    await look(world)
    # Uma compra do robô enche DEPOIS do correio desta olhada: o lote volta ao estoque na hora e o
    # cristal dela só chega no correio da olhada seguinte.
    bid = next(o for o in world.ledger.open_orders() if o.side == "compra")
    sold = encode({"market_push": {"sold": {
        "listing_id": str(bid.listing_id), "kind": "MARKET_KIND_EXCHANGE",
        "quantity": str(bid.gold), "currency": "MARKET_CURRENCY_DIAMOND",
        "total": str(bid.diamonds), "net": str(bid.diamonds),
    }}})  # fmt: skip
    original = world.browser.evaluate
    pending = [sold]

    async def fill_after_mail(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.OPEN_MARKET_JS and pending:
            world.feed.on_frame(pending.pop())
        return await original(script, arg, wait_s)

    world.browser.evaluate = fill_after_mail  # type: ignore[method-assign]
    await look(world)
    # Ordem fechada depois do correio: a olhada não conta. O lote volta (+10) e a vaga livre de
    # venda leva 5 (10 por lado, 15/12).
    assert stock(world) == 118
    await look(world)
    # Na olhada limpa seguinte a falta é 40 + 10 (a carteira de mentira não recebe o cristal da
    # compra); sai só o que faltava nas duas olhadas limpas: 40.
    assert stock(world) == 78


async def test_stuck_mail_or_shadow_never_write_off(world: World, shadow: World) -> None:
    await settle(world)
    spend(world, 40)
    original = world.browser.evaluate

    async def stuck(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.CLAIM_MAIL_JS:
            return {"ok": True, "why": "preso", "detail": ["igual"]}
        return await original(script, arg, wait_s)

    world.browser.evaluate = stuck  # type: ignore[method-assign]
    for _ in range(3):
        await look(world)
    assert stock(world) == 113
    await shadow.runner.tick()
    before = stock(shadow)
    spend(shadow, 40)
    for _ in range(3):
        await look(shadow)
    assert stock(shadow) == before


async def test_guarantees_of_the_owners_own_listings_are_not_spent_crystal(world: World) -> None:
    # Revisão de 03/12. Na captura de 29/11 a garantia de 1💎 está em todo anúncio com preço em 💎,
    # inclusive os itens que o dono anuncia; contando só as ordens do robô, cada item que o dono
    # punha à venda virava "cristal gasto" e saía do livro para sempre.
    await settle(world)
    world.browser.extra_mine.extend(
        owner_listing(700_000 + i, kind="MARKET_KIND_ITEM", currency="MARKET_CURRENCY_DIAMOND",
                      def_id="essencia-destruicao-celestial", quantity="1", total="19", deposit="1")
        for i in range(6)
    )  # fmt: skip
    spend(world, 6)  # as 6 garantias saíram da carteira
    for _ in range(3):
        await look(world)
    assert stock(world) == 113 and not any("não estão na carteira" in m for m in events(world))


async def test_crystal_in_the_owners_own_sale_is_still_in_the_account(world: World) -> None:
    # Venda de cristal que o dono pôs à mão (fora do livro): enquanto está aberta o cristal é da
    # conta (cancelou, volta para a carteira). Só vira gasto quando a ordem vende.
    await settle(world)
    sale = owner_listing(700_100, kind="MARKET_KIND_EXCHANGE", currency="MARKET_CURRENCY_GOLD",
                         def_id="cambio:diamante", quantity="50", total="45000000")  # fmt: skip
    world.browser.extra_mine.append(sale)
    spend(world, 50)
    for _ in range(3):
        await look(world)
    assert stock(world) == 113
    sale["status"] = "MARKET_STATUS_SOLD"
    await look(world)
    await look(world)
    assert stock(world) == 63


# --- ordem cruzada (13/12) -----------------------------------------------------------------------


def crossed_sale(listing_id: int, diamonds: int, gold: int, seller: str) -> dict[str, Any]:
    """Venda de câmbio de outro jogador, como o book do jogo manda (`unit_price` = total)."""
    return {
        "id": str(listing_id), "kind": "MARKET_KIND_EXCHANGE", "status": "MARKET_STATUS_ACTIVE",
        "currency": "MARKET_CURRENCY_GOLD", "unit_price": str(gold), "quantity": str(diamonds),
        "total": str(gold), "name": "Diamante", "category": "cambio", "def_id": "cambio:diamante",
        "offer_currency": "MARKET_CURRENCY_DIAMOND", "seller_name": seller,
        "created_at_ms": "1800000000000", "expires_at_ms": "1800086400000",
    }  # fmt: skip


async def test_a_crossed_sale_is_taken_by_trocar_and_booked(world: World) -> None:
    # O lance de verdade do book real é 650.000: uma venda de 10💎 a 640.000 está cruzada.
    world.browser.book_extra.append(crossed_sale(990_001, 10, 6_400_000, "pressa"))
    await world.runner.tick()
    assert "trocar:Comprar diamantes:pressa:10:6.400.000" in world.browser.calls
    # A tomada vem antes das postagens do plano.
    first = next(c for c in world.browser.calls if c.startswith(("trocar:", "post:")))
    assert first.startswith("trocar:")
    (taken,) = [lot for lot in world.ledger.lots() if lot.origin == ledger_mod.TAKE_ORIGIN]
    assert (taken.diamonds, taken.cost_unit, taken.state) == (10, 640_000, LotState.STOCK)
    assert world.ledger.takes_since(0.0) == 1
    assert any(m.startswith("Mercado: ordem 990001 de pressa tomada") for m in events(world))


async def test_a_take_the_game_never_confirms_stays_out_of_the_book(world: World) -> None:
    world.browser.book_extra.append(crossed_sale(990_002, 10, 6_400_000, "pressa"))
    world.browser.take_answers = False
    await world.runner.tick()
    assert "trocar:Comprar diamantes:pressa:10:6.400.000" in world.browser.calls
    # Resultado incerto: o ciclo para (nada postado depois) e o livro não muda.
    assert not [c for c in world.browser.calls if c.startswith("post:")]
    assert not [lot for lot in world.ledger.lots() if lot.origin == ledger_mod.TAKE_ORIGIN]
    assert world.ledger.takes_since(0.0) == 0
    assert any("confirmei a troca e o jogo não respondeu" in m for m in events(world))


async def test_a_fair_sale_is_not_taken(world: World) -> None:
    world.browser.book_extra.append(crossed_sale(990_003, 10, 6_600_000, "justo"))  # 660k
    await world.runner.tick()
    assert not [c for c in world.browser.calls if c.startswith("trocar:")]
