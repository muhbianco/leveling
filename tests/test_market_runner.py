from __future__ import annotations

import asyncio
import itertools
import math
import sqlite3
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from app.brain.advice import BrainKnobs
from app.config import Settings
from app.market import engine, materials, pauses, ui
from app.market import ledger as ledger_mod
from app.market import runner as runner_mod
from app.market.engine import Action, Kind
from app.market.feed import MarketFeed
from app.market.ledger import Ledger, LotState
from app.market.model import Sale, Side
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


BOUND = "Item vinculado a você: não pode ser trocado, anunciado no Mercado nem guardado no cofre."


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
    # Quantos ativos o jogo diz que há: a captura diz 4 e não conta os de `extra_mine`.
    count_active: bool = False
    # Materiais (30/11): o que a vitrine (por nome buscado) e os pedidos devolvem pelo protocolo.
    vitrine: dict[str, list[dict[str, Any]]] | None = None
    sorted_vitrine: bool = True
    # Busca da vitrine que não volta (01/12: sem saber se há Pedra, nada de regra fixa).
    vitrine_ok: bool = True
    # A página do mercado inteiro (fixture `market_page`, 24 de 5794) chega DEPOIS da busca
    # filtrada (01/12 17:08, logo depois do reinício).
    stray_last: bool = False
    order_rows: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    # Pedidos (29/12): a página vazia da busca anterior chega antes da certa; e o que a tela diz
    # quando a resposta certa não veio.
    stale_orders: bool = False
    orders_why: str | None = None
    # O que "Cancelar pedido" recusa.
    cancel_why: str = "nao_achei"
    # O jogo recusa o próximo anúncio de câmbio ou a próxima compra de chave por escrito (28/12).
    post_replies: list[dict[str, Any]] = field(default_factory=list)
    buy_replies: list[dict[str, Any]] = field(default_factory=list)
    # A página vazia de outra busca da vitrine chega depois da certa.
    stale_vitrine: bool = False
    # Cancelar pedido: None = a tela não acha; senão, o que ainda faltava (o jogo devolve isso).
    request_left: int | None = None
    cancel_takes_s: float = 0.0
    mail_answer: dict[str, Any] | None = None
    my_orders: list[dict[str, Any]] = field(default_factory=list)
    # O jogo cria o anúncio de item nesta moeda, seja qual for a pedida (o pior caso: a Pedra
    # sair em 💎 com o preço de ouro, ou a 1 de ouro com o preço de 💎).
    sell_coin: str | None = None
    # As pilhas de Pedra na mochila, (quantas, vinculada à conta), da maior para a menor (30/12).
    # Vazio: uma pilha só, do tamanho que o robô pedir.
    piles: list[tuple[int, bool]] = field(default_factory=list)
    # O anúncio de item que o jogo não confirma.
    sell_silent: bool = False
    # Como o Mercado abriu: pelo dock ou, na luta do Coliseu, pelo menu geral do jogo.
    opened_by: str = "dock"
    # Aba Histórico (estudo, 08/12): as vendas que ela manda; sem a aba, o jogo não a mostra.
    history: list[dict[str, Any]] = field(default_factory=list)
    history_tab: bool = True
    # Ordens de outros jogadores a mais no book do câmbio (ordem cruzada, 13/12) e o que o "Trocar"
    # responde: o `bought` da oferta, ou nada (outro jogador levou antes).
    book_extra: list[dict[str, Any]] = field(default_factory=list)
    take_answers: bool = True

    def send_mine(self) -> None:
        """A lista de "Minhas vendas": o jogo manda ao abrir a aba e depois de um cancelamento."""
        mine = decoded("market_mine")
        rows = mine["market_response"]["mine"]["listings"]
        rows.extend(self.extra_mine)
        if self.count_active:
            mine["market_response"]["mine"]["active"] = sum(
                x["status"] == "MARKET_STATUS_ACTIVE" for x in rows
            )
        self.feed.on_frame(encode(mine))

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
                self.send_mine()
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
            selling, diamonds, gold = arg["selling"], arg["diamonds"], arg["gold"]
            side, a, b = ("Diamante", diamonds, gold) if selling else ("Ouro", gold, diamonds)
            self.calls.append(f"post:{side}:{a}:{b}:{ui.br_number(gold // diamonds)}")
            assert arg["until"] > 0  # o JS recebe o prazo
            assert gold % diamonds == 0  # o jogo pede o preço de cada 💎 (28/12)
            if self.post_replies:
                return self.post_replies.pop(0)
            self.posted.append(arg)
            listing = {
                "id": str(next(_ids)), "kind": "MARKET_KIND_EXCHANGE", "mine": True,
                "status": "MARKET_STATUS_ACTIVE",
                "currency": "MARKET_CURRENCY_GOLD" if selling else "MARKET_CURRENCY_DIAMOND",
                "quantity": str(a), "total": str(b),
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
            prefix = (f"{arg['diamonds']} Diamante" if arg["selling"]
                      else f"{ui.br_number(arg['gold'])} Ouro")  # fmt: skip
            self.calls.append(f"cancel:{prefix}:{arg['maxRows']}")
            reply = self.cancel_replies.pop(0) if self.cancel_replies else {"ok": True}
            if reply.get("ok") and self.cancel_emits:
                closed = self.cancel_emits.pop(0)
                for x in self.extra_mine:
                    if x["id"] == str(closed):
                        x["status"] = "MARKET_STATUS_CANCELED"
                self.feed.on_frame(encode({"market_response": {"canceled": {"id": str(closed)}}}))
                self.send_mine()
            return reply
        if script == ui.TAKE_EXCHANGE_JS:
            dia, coin = ui.br_number(arg["diamonds"]), ui.br_number(arg["gold"])
            side, get, pay = (("Comprar diamantes", dia, coin) if arg["buying"]
                              else ("Vender diamantes", coin, dia))  # fmt: skip
            self.calls.append(f"trocar:{side}:{arg['seller']}:{get}:{pay}")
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
                if self.stale_vitrine:
                    self.feed.on_frame(encode({"market_response": {"page": {"listings": []}}}))
            if self.vitrine is not None and not rows:
                return {"ok": True, "why": "vazio"}
            return {"ok": True, "why": "ordenado" if self.sorted_vitrine else "sem_ordem"}
        if script == ui.BUY_LISTING_JS:
            self.calls.append(f"comprar:{arg['name']}:{arg['seller']}:{arg['quote']}:"
                              f"{arg['quantity']}")  # fmt: skip
            if self.buy_replies:
                return self.buy_replies.pop(0)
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
            answer = encode({"market_response": {"order_page": {"orders": rows}}})
            if self.stale_orders:
                # A resposta da busca anterior (vazia), que a aba refaz ao abrir, chega antes.
                self.feed.on_frame(encode({"market_response": {"order_page": {"orders": []}}}))
                if self.orders_why is None:
                    asyncio.get_running_loop().call_later(0.2, self.feed.on_frame, answer)
            else:
                self.feed.on_frame(answer)
            if self.orders_why is not None:
                return {"ok": False, "why": self.orders_why}
            return {"ok": True, "why": "lista" if rows else "vazio", "detail": [str(len(rows))]}
        if script == ui.MY_ORDERS_JS:
            self.calls.append("meus_pedidos")
            mine = {"orders": self.my_orders, "open": len(self.my_orders), "limit": 20}
            self.feed.on_frame(encode({"market_response": {"my_orders": mine}}))
            return {"ok": True}
        if script == ui.SELL_ITEM_JS:
            qty = arg["quantity"] or 25
            if self.piles:
                if arg["skip"] >= len(self.piles):
                    return {"ok": False, "why": "sem_item", "detail": ["nenhum item na lista"]}
                size, bound = self.piles[arg["skip"]]
                if bound:
                    self.calls.append(f"recusada:{size}")
                    return {"ok": False, "why": "recusado", "detail": [BOUND]}
                qty = min(qty, size, sum(n for n, _ in self.piles) - arg["keep"])
                if qty < arg["minimum"]:
                    return {"ok": False, "why": "pilha_menor", "detail": [str(self.piles)]}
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
            if self.sell_silent:
                return {"ok": True, "detail": [f"RESUMO | {arg['name']} | \u00d7{qty}"]}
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
        if script == ui.CANCEL_REQUEST_JS and self.request_left is not None:
            self.calls.append(f"cancelar:{arg['name']}:{arg['quote']}")
            await asyncio.sleep(self.cancel_takes_s)
            hit = next(o for o in self.my_orders if o["name"] == arg["name"])
            self.my_orders.remove(hit)
            back = {"order": {**hit, "status": "MARKET_ORDER_STATUS_CANCELED"},
                    "refunded": str(self.request_left * int(hit["unit_price"]))}  # fmt: skip
            self.feed.on_frame(encode({"market_response": {"order_canceled": back}}))
            return {"ok": True}
        if script in (ui.CANCEL_LISTING_JS, ui.CANCEL_REQUEST_JS):
            self.calls.append(f"cancelar:{arg['name']}:{arg['quote']}")
            return {"ok": False, "why": self.cancel_why}
        if script == ui.CLAIM_MAIL_JS:
            self.calls.append("mail")
            if self.mail_answer is not None:
                return self.mail_answer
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


# Chaves e pedras (20/12; preço das chaves de 24/12): o histórico de vendas do estudo dá os preços.
# Pedra vendida a 240-270 mil (mediana 255.000: vai à venda de 229.500 a 306.000) e chaves a
# 190-230 mil: o teto da chave é o do dono, 100.000, e o pedido sai a 90.000, até 50 por chave.
STONE_TAPE = (240_000, 250_000, 255_000, 260_000, 270_000)
KEY_TAPE = (190_000, 200_000, 210_000, 220_000, 230_000)


def priced(w: World, tmp_path: Path) -> MarketStudy:
    study = MarketStudy.open(tmp_path / "study.db")
    at = int((w.clock.now - 3600) * 1000)
    rows = [(STONE_ID, u) for u in STONE_TAPE] + [(KEY_IDS["Chave do Ogro Tirano"], u)
                                                  for u in KEY_TAPE]  # fmt: skip
    study.record_tape(w.clock.now, [
        Sale(70_000 + n, 60_000 + n, "MARKET_KIND_ITEM", def_id, "MARKET_CURRENCY_GOLD", 10, unit,
             10 * unit, unit, 9 * unit, at, "", "", 0)
        for n, (def_id, unit) in enumerate(rows)
    ])  # fmt: skip
    w.runner._study = study
    asyncio.run(w.flags.set(materials=True))
    return study


STONE_ID = "pedra-encantamento"


@pytest.fixture
def keys(tmp_path: Path) -> Iterator[World]:
    """Com a chave Chaves e pedras ligada e o histórico de vendas no estudo."""
    w = build(tmp_path)
    study = priced(w, tmp_path)
    yield w
    study.close()
    w.ledger.close()


@pytest.fixture
def free_keys(tmp_path: Path) -> Iterator[World]:
    w = build(tmp_path, base=NO_BASE)
    study = priced(w, tmp_path)
    yield w
    study.close()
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
    assert w.browser.calls[1:] == ["open", "tab:exchange", "tab:mine",
                                   "tab:history", "close"]  # fmt: skip
    w.browser.calls.clear()
    w.clock.now += 300  # 5 min: o book sim, o histórico não
    await w.runner.tick()
    assert "tab:history" not in w.browser.calls and "tab:exchange" in w.browser.calls
    w.browser.history.append(tape_sale(2, 1_800_000_200_000))
    w.clock.now += 360  # 11 min do primeiro: o histórico de novo
    await w.runner.tick()
    assert "tab:history" in w.browser.calls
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


async def test_a_key_is_only_bought_with_gold(keys: World) -> None:
    # Dono, 22/12: "nao podemos comprar chaves com diamante, perderiamos dinheiro".
    w, ogro = keys, "Chave do Ogro Tirano"
    asked = key_order(ogro, 195_000, 20, "lula")
    diamond = {**asked, "id": "99002", "currency": "MARKET_CURRENCY_DIAMOND",
               "unit_price": "199000"}  # fmt: skip
    w.browser.vitrine = {
        "Pedra de Encantamento": [stone(255_000, 212, "leozinho")],
        ogro: [{**stone(3, 50, "isca"), "id": "77", "def_id": KEY_IDS[ogro], "name": ogro,
                "currency": "MARKET_CURRENCY_DIAMOND"}],
    }  # fmt: skip
    w.browser.order_rows = {ogro: [asked, diamond]}
    await w.runner.tick()
    # O maior pedido dos outros é o em ouro; o de 199.000 em 💎 não entra na conta.
    info = w.runner.status()["materials_info"]
    assert info["key_rivals"] == {KEY_IDS[ogro]: 195_000}
    assert info["key_bids"] == {KEY_IDS[ogro]: 90_000}
    assert [c for c in w.browser.calls if c.startswith("pedir:")]
    assert not [c for c in w.browser.calls if c.startswith("comprar:")]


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
    assert "tab:history" not in w.browser.calls  # desligado até o keeper reiniciar
    told = [m for m in events(w) if m.startswith("Estudo do mercado")]
    assert told == ["Estudo do mercado: o jogo não mostrou as Últimas vendas; a coleta segue "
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
    assert shadow.browser.calls == ["prepare", "open", "tab:exchange", "tab:mine", "close"]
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
    # O plano do book real: 6 ações por ciclo (G7). Sem 3 dias de série o robô segura parte do
    # giro (80% desde 15/12: 223💎 -> até 178 vendidos ou à venda). Com 10 por lado (15/12) as 6
    # ações do 1º ciclo são vendas em escada; a compra vem na olhada seguinte.
    assert posts[0] == "post:Diamante:10:7179990:717.999"
    assert len(posts) == 6
    orders = world.ledger.open_orders()
    assert [o.side for o in orders].count("venda") == 6 and len(orders) == 6
    # Cada venda separou a sua parte do lote em estoque, com o custo dele.
    selling = [lot for lot in world.ledger.lots() if lot.state is LotState.SELLING]
    assert sorted(lot.diamonds for lot in selling) == [5, 10, 10, 10, 50, 50]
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
    assert status["reason"] == (
        "ciclo interrompido em vender 10💎 a 717.999 (a tela do jogo demorou demais para responder)"
    )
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
    slow = "a tela do jogo demorou demais para responder"
    assert reasons == [
        f"Mercado: ciclo interrompido em preparar a tela ({slow}, 2ª seguida)",
        f"Mercado: ciclo interrompido em preparar a tela ({slow})",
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


# --- a carta que o jogo não deixa recolher (29/12) -----------------------------------------------
BLESS = {"id": "1", "kind": "reward", "subject_key": "mail.subject.daily_reward"}
STONES_BACK = {"id": "2", "kind": "market", "items": [{"uid": "9", "def_id": STONE_ID, "qty": 6}]}


def mailbox(w: World, letters: list[dict[str, Any]], held: tuple[str, ...] = ("1",),
            said: str = "mudou") -> None:  # fmt: skip
    """O correio do jogo: "Reivindicar tudo" leva o que dá, manda o resultado e a lista de novo; as
    cartas em `held` ficam. A janela muda de texto mesmo quando nada veio (`said`)."""
    original = w.browser.evaluate

    async def claim(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script != ui.CLAIM_MAIL_JS:
            return await original(script, arg, wait_s)
        w.browser.calls.append("mail")
        if not letters:
            return {"ok": True, "why": "nada", "detail": ["igual"]}
        taken = [x for x in letters if x["id"] not in held]
        letters[:] = [x for x in letters if x["id"] in held]
        gold = sum(int(x.get("gold", 0)) for x in taken)
        result = {"claimed": [x["id"] for x in taken], "gold": str(gold), "unclaimed": len(letters),
                  "items": sum(len(x.get("items", [])) for x in taken)}  # fmt: skip
        w.feed.on_frame(encode({"mail_response": {"claimed": result}}))
        wallet = w.feed.view.wallet
        if gold and wallet is not None:
            paid = {"gold": str(wallet.gold + gold), "diamonds": str(wallet.diamonds)}
            w.feed.on_frame(encode({"character_patch": {"wallet": paid}}))
        w.feed.on_frame(encode({"mail_response": {"page": {
            "entries": letters, "total": len(letters), "unclaimed": len(letters)}}}))  # fmt: skip
        return {"ok": True, "why": "tudo", "detail": [said]}

    w.browser.evaluate = claim  # type: ignore[method-assign]


async def test_a_letter_the_game_holds_back_is_not_market_movement(world: World) -> None:
    # Dono, 29/12: "tem um evento acontecendo, e o aviso do correio nunca some... nosso robo tem
    # gatilhos partindo disso". A Bless Max com outra bênção ativa: o timer crescente não pode ficar
    # preso em 2 min, e o correio conta como limpo.
    w = world
    w.browser.vitrine_ok = False
    await w.runner.tick()
    await settle(w)
    mailbox(w, [dict(BLESS)])
    seen = []
    for _ in range(4):
        w.clock.now = w.runner.state.next_read_at + 1
        await w.runner.tick()
        assert w.runner._mail_clean
        seen.append(w.runner.state.interval_s)
    assert seen == [480, 900, 900, 900] and w.runner.status()["mail_claims"] == 0
    assert len([m for m in events(w) if "ainda não deixa recolher" in m]) == 1
    assert not [m for m in events(w) if "carta que não saiu" in m]


async def test_a_sale_next_to_the_held_letter_still_wakes_the_market(world: World) -> None:
    w = world
    w.browser.vitrine_ok = False
    await w.runner.tick()
    await settle(w)
    letters = [dict(BLESS)]
    mailbox(w, letters)
    for _ in range(3):
        w.clock.now = w.runner.state.next_read_at + 1
        await w.runner.tick()
    assert w.runner.state.interval_s == 900
    letters.append({"id": "3", "kind": "market", "gold": "16308765"})
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    assert w.runner.state.interval_s == 120 and w.runner.status()["mail_claims"] == 1
    assert w.runner._mail_clean  # o que ficou não é do mercado


async def test_a_letter_with_goods_that_does_not_come_out_is_still_stuck(world: World) -> None:
    # Bolsa cheia: as pedras devolvidas ficam na carta. Não é movimento, e o correio não está limpo.
    w = world
    w.browser.vitrine_ok = False
    await w.runner.tick()
    await settle(w)
    letters = [dict(BLESS), dict(STONES_BACK)]
    mailbox(w, letters, held=("1", "2"))
    for _ in range(3):
        w.clock.now = w.runner.state.next_read_at + 1
        await w.runner.tick()
        assert not w.runner._mail_clean
    assert w.runner.state.interval_s == 900 and w.runner.status()["mail_claims"] == 0
    assert len([m for m in events(w) if "carta que não saiu" in m]) == 1  # não a cada olhada
    w.clock.now += runner_mod.CANCEL_WARN_S
    await w.runner.tick()
    assert len([m for m in events(w) if "carta que não saiu" in m]) == 2
    # O ouro de uma venda sai, as pedras não: é movimento, mas o correio não está limpo.
    letters.append({"id": "3", "kind": "market", "gold": "16308765"})
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    assert w.runner.status()["mail_claims"] == 1 and not w.runner._mail_clean


async def test_the_stone_guard_goes_on_saving_with_the_held_letter(keys: World) -> None:
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    mailbox(w, [dict(BLESS)])
    bag(w, 100)
    await w.runner.tick()
    assert guard_kept(w) == 30
    bag(w, 130)
    await next_look(w)
    assert guard_kept(w) == 60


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
    told = "não cancelei a ordem 501: havia mais de um anúncio igual"
    assert any(told in m for m in events(world))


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


async def test_an_empty_page_of_the_previous_search_is_not_no_requests(keys: World) -> None:
    # 27/12: 5 pedidos abertos lidos como nenhum. Abrir a aba refaz a busca anterior, e a página
    # vazia dela chegava antes da certa.
    w, ogro = keys, "Chave do Ogro Tirano"
    w.browser.order_rows = {ogro: [key_order(ogro, 195_000, 20, "lula")]}
    w.browser.stale_orders = True
    await w.runner.tick()
    assert w.runner.status()["materials_info"]["key_rivals"] == {KEY_IDS[ogro]: 195_000}


async def test_requests_that_did_not_arrive_keep_the_last_reading(keys: World) -> None:
    w, ogro = keys, "Chave do Ogro Tirano"
    w.browser.order_rows = {ogro: [key_order(ogro, 195_000, 20, "lula")]}
    await w.runner.tick()
    w.browser.stale_orders, w.browser.orders_why = True, "pedidos_sem_resposta"
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert w.runner.status()["materials_info"]["key_rivals"] == {KEY_IDS[ogro]: 195_000}
    # Vazia de verdade: aí sim, não há mais pedido de outro jogador.
    w.browser.stale_orders, w.browser.orders_why, w.browser.order_rows = False, None, {}
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert w.runner.status()["materials_info"]["key_rivals"] == {}


async def test_materials_sell_70_percent_of_the_stones_and_ask_keys_at_the_bid(
    keys: World,
) -> None:
    w = keys
    stones = [stone(255_000, 212, "leozinho"), stone(270_000, 30, "x"),
              stone(1, 5, "oferta-em-diamante")]  # fmt: skip
    stones[2]["currency"] = "MARKET_CURRENCY_DIAMOND"  # outra moeda: não é cotação
    w.browser.vitrine = {"Pedra de Encantamento": stones}
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    # Chaves primeiro (20/12): também na olhada em que o câmbio age.
    await w.runner.tick()
    calls = w.browser.calls
    assert "vitrine:Pedra de Encantamento" in calls and "meus_pedidos" in calls
    # Dono, 20/12: "deixa 30% das pedras na bag": das 25 da mochila, 8 ficam e 17 vão à venda,
    # 1 abaixo do menor anúncio em ouro de outro jogador.
    assert [c for c in calls if c.startswith("anunciar:")] == [
        "anunciar:Pedra de Encantamento:17x254.999:Ouro:None"
    ]
    # Só a chave com id confirmado (o Ogro, visto no pedido do maraad), a 90.000: o pedido dele a
    # 175.000 não puxa o nosso.
    asked = [c for c in calls if c.startswith("pedir:")]
    assert asked == ["pedir:Chave do Ogro Tirano:90.000:50"]
    requests = w.ledger.open_goods("pedido")
    assert [(g.def_id, g.quantity, g.unit) for g in requests] == [("chave-ogro-tirano", 50,
                                                                   90_000)]  # fmt: skip
    info = w.runner.status()["materials_info"]
    assert (info["stone_ref"], info["stone_floor"], info["stone_cap"]) == (255_000, 229_500,
                                                                           306_000)  # fmt: skip
    assert (info["key_ceiling"], info["key_request"]) == (100_000, 90_000)
    assert info["key_rivals"] == {"chave-ogro-tirano": 175_000}
    assert (info["keys"], info["keys_coming"], info["key_target"]) == (0, 0, 400)  # o que leu
    # Na olhada seguinte não repete: o pedido conta no total e a Pedra anunciada também.
    w.browser.calls.clear()
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert not [c for c in w.browser.calls if c.startswith(("anunciar:", "pedir:"))]


def bag(w: World, stones: int) -> None:
    w.feed.view.materials["pedra-encantamento"] = stones


def sells(w: World) -> list[str]:
    return [c.split(":")[2] for c in w.browser.calls if c.startswith("anunciar:")]


def guard_kept(w: World) -> int:
    stored = w.ledger.stone_guard()
    assert stored is not None
    return math.ceil(stored[0] - 1e-9)


async def test_stones_in_two_piles_go_out_one_pile_at_a_time(keys: World) -> None:
    # 30/12: a tela nova anuncia de uma pilha só. O evento e o livro dizem o que saiu, não o plano.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 226)  # guarda de 68, 158 à venda
    w.browser.piles = [(120, False), (106, False)]
    await w.runner.tick()
    assert sells(w) == ["120x254.999"]
    assert [g.quantity for g in w.ledger.open_goods("anuncio")] == [120]
    assert any("anunciar 120 pedras" in m for m in events(w))
    assert not any("158 pedras" in m for m in events(w))
    # A olhada seguinte anuncia o resto, sem tocar na guarda.
    w.browser.piles = [(106, False)]
    await next_look(w)
    assert sells(w) == ["38x254.999"] and guard_kept(w) == 68


async def test_a_bound_pile_gives_way_to_the_next_one(keys: World) -> None:
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 226)
    w.browser.piles = [(120, True), (106, False)]
    await w.runner.tick()
    assert "recusada:120" in w.browser.calls and sells(w) == ["106x254.999"]
    assert not any("não anunciei" in m for m in events(w))


async def test_an_unconfirmed_listing_tells_what_the_form_showed(keys: World) -> None:
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 226)
    w.browser.piles, w.browser.sell_silent = [(120, False), (106, False)], True
    await w.runner.tick()
    said = [m for m in events(w) if "não confirmou" in m]
    assert len(said) == 1 and "\u00d7120" in said[0]
    assert w.ledger.open_goods("anuncio") == []


async def test_only_bound_stones_tell_why_and_list_nothing(keys: World) -> None:
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 226)
    w.browser.piles = [(226, True)]
    await w.runner.tick()
    assert sells(w) == [] and w.browser.calls.count("recusada:226") == 1
    assert any("não anunciei" in m and "vinculado a você" in m for m in events(w))


async def test_a_stale_count_never_sells_the_guard(keys: World) -> None:
    # O robô acha que há 130 (39 de guarda) e a mochila já só tem 40: não anuncia as 40.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 130)
    w.browser.piles = [(40, False)]
    await w.runner.tick()
    assert sells(w) == [] and any("pequena demais" in m for m in events(w))


async def test_the_guard_is_not_saved_while_the_count_is_on_its_way(keys: World) -> None:
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 100)
    await w.runner.tick()
    assert guard_kept(w) == 30
    bag(w, 5)
    w.feed.view.unsure.add("pedra-encantamento")
    await next_look(w)
    assert guard_kept(w) == 30
    w.feed.view.unsure.clear()
    await next_look(w)
    assert guard_kept(w) == 5


async def next_look(w: World) -> None:
    w.browser.calls.clear()
    w.clock.now += 31 * 60
    await w.runner.tick()


async def test_the_stone_guard_grows_with_each_entry_and_sold_stones_do_not_drain_it(
    keys: World,
) -> None:
    # Dono, 21/12: "hoje entrou na bag 100. eu vendi 70 e fiquei com 30. desses 30 o keeper nao
    # mexe nunca mais. é guarda. amanha entrou mais 500, eu vendo 70% e deixo a sobra guardada
    # junto com os 30 de ontem". Até 21/12, cada olhada vendia 70% do que sobrou (29 e depois 6
    # da guarda na vaga 1).
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 100)
    await w.runner.tick()
    assert sells(w) == ["70x254.999"]
    assert guard_kept(w) == 30
    assert any("guarda das pedras começou com 30" in m for m in events(w))
    # As 70 venderam.
    listing = w.browser.extra_mine[-1]
    listing["status"] = "MARKET_STATUS_SOLD"
    w.feed.on_frame(encode({"market_push": {"sold": {
        "listing_id": listing["id"], "kind": "MARKET_KIND_ITEM", "def_id": "pedra-encantamento",
        "quantity": "70", "currency": "MARKET_CURRENCY_GOLD", "total": str(70 * 254_999),
        "net": str(63 * 254_999),
    }}}))  # fmt: skip
    await next_look(w)
    assert sells(w) == []  # as 30 são guarda
    assert (
        "30 pedras na bolsa (0 à venda), 30 na guarda: nada a anunciar"
        in (w.runner.status()["materials_notes"])
    )
    assert w.runner.status()["materials_info"]["stones_guard"] == 30
    # Entram 500: 150 vão para a guarda e 350 à venda.
    bag(w, 530)
    await next_look(w)
    assert sells(w) == ["350x254.999"]
    assert guard_kept(w) == 180


async def test_stones_back_from_an_expired_listing_are_not_counted_as_an_entry(
    keys: World,
) -> None:
    # O anúncio do robô venceu e as 70 voltaram pelo correio: não é entrada (a guarda segue 30).
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 100)
    await w.runner.tick()
    assert sells(w) == ["70x254.999"] and guard_kept(w) == 30
    w.browser.extra_mine[-1]["status"] = "MARKET_STATUS_EXPIRED"
    w.browser.mail_pending = True
    original = w.browser.evaluate

    async def claim(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        if script == ui.CLAIM_MAIL_JS and out.get("why") == "tudo":
            bag(w, 100)  # a carta do anúncio vencido trouxe as 70
        return out

    w.browser.evaluate = claim  # type: ignore[method-assign]
    # Fechado depois do correio desta olhada: a olhada não grava e conta a volta como se ainda
    # estivesse fora (vende menos, nunca a guarda).
    await next_look(w)
    assert guard_kept(w) == 30
    assert sells(w) == ["49x254.999"]
    # Na olhada seguinte, assentada: a guarda segue 30 e o resto vai à venda.
    await next_look(w)
    assert guard_kept(w) == 30
    assert sells(w) == ["21x254.999"]


async def test_materials_switch_off_stops_keys_and_stones(keys: World) -> None:
    # Dono, 20/12: "sub rotina do mercado, com toogle nova". Desligada, nada de vitrine.
    w = keys
    await w.flags.set(materials=False)
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    await w.runner.tick()
    assert not [c for c in w.browser.calls if c.startswith("vitrine:")]
    assert w.runner.status()["materials_notes"] == ["chave Chaves e pedras desligada"]
    assert w.runner.status()["materials_info"] == {}


async def test_robot_stone_listings_stay_until_they_expire(keys: World) -> None:
    # Dono, 20/12: "nao precisa reposcionar pedra, a gente esperar 1 dia vencer e a rotina cuida
    # de por de novo". Os anúncios do robô (até os em 💎 de antes de 10/12) ficam na vitrine.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.listing_cancel_ok = True
    w.feed.view.materials["pedra-encantamento"] = 0
    for n, (qty, coin, unit) in enumerate(((10, "DIAMOND", 1), (20, "GOLD", 280_000))):
        listing = {
            "id": str(9000 + n), "kind": "MARKET_KIND_ITEM", "mine": True,
            "status": "MARKET_STATUS_ACTIVE", "currency": f"MARKET_CURRENCY_{coin}",
            "unit_price": str(unit), "quantity": str(qty), "def_id": "pedra-encantamento",
            "name": "Pedra de Encantamento", "created_at_ms": str(1_799_990_000_000 + n),
            "expires_at_ms": "1800172800000",
        }  # fmt: skip
        w.browser.extra_mine.append(listing)
        w.ledger.record_good("anuncio", 9000 + n, "pedra-encantamento", qty, unit,
                             1_799_990_000_000 + n, 1_800_172_800_000)  # fmt: skip
    await w.runner.tick()
    assert not [c for c in w.browser.calls if c.startswith(("cancelar:Pedra", "anunciar:"))]
    assert len(w.ledger.open_goods("anuncio")) == 2


async def test_materials_without_the_history_wait(world: World) -> None:
    # Sem o histórico de vendas (estudo ausente ou falhando), não há piso nem teto: nada age.
    w = world
    await w.flags.set(materials=True)
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    assert not [c for c in w.browser.calls if c.startswith(("anunciar:", "pedir:"))]
    notes = w.runner.status()["materials_notes"]
    assert "Pedra sem vendas no histórico: sem preço de referência" in notes
    assert "chaves esperam a cotação da Pedra" in notes


async def test_materials_never_buy_keys_when_the_vitrine_search_fails(
    keys: World, caplog: pytest.LogCaptureFixture
) -> None:
    # Busca que não voltou: sem o menor preço de agora, nem chave nem Pedra.
    w = keys
    w.browser.vitrine_ok = False
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    with caplog.at_level("INFO", logger="app.market.runner"):
        await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    assert not [c for c in w.browser.calls if c.startswith(("anunciar:", "pedir:"))]
    assert "chaves esperam a cotação da Pedra" in w.runner.status()["materials_notes"]
    assert "vitrine Pedra de Encantamento: busca falhou (sem_busca)" in caplog.messages


async def test_materials_ignore_a_vitrine_page_without_the_search_filter(
    keys: World, caplog: pytest.LogCaptureFixture
) -> None:
    # 01/12 17:08: a página do mercado inteiro chegou depois da busca filtrada e foi lida como
    # "nenhuma Pedra em ouro". A leitura falha: nada de anúncio, pedido nem cancelamento.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.stray_last = True
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    with caplog.at_level("INFO", logger="app.market.runner"):
        await w.runner.tick()
    assert "vitrine:Pedra de Encantamento" in w.browser.calls
    acted = ("anunciar:", "pedir:", "comprar:", "cancelar:Chave", "cancelar:Pedra")
    assert not [c for c in w.browser.calls if c.startswith(acted)]
    assert "chaves esperam a cotação da Pedra" in w.runner.status()["materials_notes"]
    assert any(m.startswith("vitrine Pedra de Encantamento: página sem o filtro da busca "
                            "(24 na página de 5794;") for m in caplog.messages)  # fmt: skip
    # A busca filtrada por último (o normal) segue valendo.
    w.browser.stray_last = False
    w.browser.calls.clear()
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert [c for c in w.browser.calls if c.startswith("pedir:")] == [
        "pedir:Chave do Ogro Tirano:90.000:50"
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

    name = "Pedra de Encantamento"
    both = View([Row(name), Row("Pedra de Encantamento Bruta")])
    assert runner_mod._page_for(both, 5.0, name, False)
    assert runner_mod._page_for(View([]), 5.0, name, True)  # nada à venda, e a tela diz o mesmo
    # 29/12: a tela mostrou anúncios e a página que chegou é a vazia da busca anterior (ou o
    # contrário).
    assert not runner_mod._page_for(View([]), 5.0, name, False)
    assert not runner_mod._page_for(both, 5.0, name, True)
    mixed = View([Row(name), Row("Botas de Assassino")])
    assert not runner_mod._page_for(mixed, 5.0, name, False)
    assert not runner_mod._page_for(View([], page_at=1.0), 5.0, name, True)


async def test_a_purchase_the_game_confirms_counts_whatever_the_screen_said(keys: World) -> None:
    # 29/12: um aviso de outra área lido como recusa deixava a compra feita fora da conta.
    w = keys
    ogro = "Chave do Ogro Tirano"
    w.browser.vitrine = {ogro: [key_listing(ogro, 99_900, 20, "lanres")]}
    ref = int(w.browser.vitrine[ogro][0]["id"])
    buy = materials.Action(materials.Kind.BUY, KEY_IDS[ogro], ogro, 20, 99_900, "t", ref=ref,
                           seller="lanres")  # fmt: skip
    original = w.browser.evaluate

    async def misread(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        reply = await original(script, arg, wait_s)
        if script == ui.BUY_LISTING_JS:
            return {"ok": False, "why": "recusado", "detail": ["Saldo insuficiente na guilda."]}
        return reply

    w.browser.evaluate = misread  # type: ignore[method-assign]
    assert await w.runner._buy_keys(buy, "comprar 20") is True
    assert w.runner._refused == {}


async def test_the_keys_wait_while_a_canceled_order_is_open_in_the_book(keys: World) -> None:
    # A compra cancelada devolve o ouro à carteira; sem a lista nova o livro ainda a tem aberta, e
    # as chaves gastavam o ouro da recompra como se fosse livre.
    w = keys
    decide = w.runner._decide

    async def unsure(now: float) -> None:
        await decide(now)
        w.runner._gold_unsure = True

    w.runner._decide = unsure  # type: ignore[method-assign]
    await w.runner.tick()
    assert not [c for c in w.browser.calls if c.startswith(("vitrine:", "pedir:", "comprar:"))]
    del w.runner._decide
    w.clock.now = w.runner.state.next_read_at + 1
    await w.runner.tick()
    assert [c for c in w.browser.calls if c.startswith("vitrine:")]


async def test_an_empty_page_of_another_search_is_not_an_empty_vitrine(keys: World) -> None:
    # 29/12, na bancada: a página atrasada da busca anterior passava por "nenhuma Pedra à venda".
    keys.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    assert await keys.runner._vitrine("Pedra de Encantamento")
    keys.browser.stale_vitrine = True
    assert await keys.runner._vitrine("Pedra de Encantamento") is None


async def test_a_refused_key_purchase_waits_unless_the_game_asked_for_calm(keys: World) -> None:
    # O anúncio que o jogo recusou fica de lado por 2 h; o limite de compras seguidas passa logo.
    w = keys
    ogro = "Chave do Ogro Tirano"
    w.browser.vitrine = {ogro: [key_listing(ogro, 99_900, 20, "lanres")]}
    ref = int(w.browser.vitrine[ogro][0]["id"])
    buy = materials.Action(materials.Kind.BUY, KEY_IDS[ogro], ogro, 20, 99_900, "t", ref=ref,
                         seller="lanres")  # fmt: skip
    w.browser.buy_replies = [{"ok": False, "why": "recusado",
                              "detail": ["Calma — muitas compras seguidas."]}]  # fmt: skip
    assert await w.runner._buy_keys(buy, "comprar 20") is False
    assert w.runner._refused == {}
    whole = "Este anúncio só pode ser comprado inteiro."
    w.browser.buy_replies = [{"ok": False, "why": "recusado", "detail": [whole]}]
    assert await w.runner._buy_keys(buy, "comprar 20") is False
    assert list(w.runner._refused) == [ref]
    assert any(f"o jogo recusou ({whole})" in m for m in events(w))


def key_listing(name: str, unit: int, quantity: int, seller: str) -> dict[str, Any]:
    row = stone(unit, quantity, seller)
    row.update({"name": name, "def_id": KEY_IDS[name]})
    return row


async def test_materials_buy_keys_listed_below_the_ceiling(keys: World) -> None:
    # 30/11: a chave anunciada na vitrine também entra (a única compra de anúncio alheio, G6).
    w = keys
    ogro = "Chave do Ogro Tirano"
    w.browser.vitrine = {
        "Pedra de Encantamento": [stone(255_000, 212, "leozinho")],
        ogro: [key_listing(ogro, 99_900, 20, "lanres"), key_listing(ogro, 100_001, 50, "caro")],
    }
    await w.runner.tick()
    calls = w.browser.calls
    # Os 20 da lanres a 99.900 (até o teto de 100.000); os de 100.001 ficam.
    assert "comprar:Chave do Ogro Tirano:lanres:99.900:20" in calls
    assert not [c for c in calls if ":caro:" in c]
    # Depois da compra sai o pedido, a 90.000.
    assert [c for c in calls if c.startswith("pedir:")] == ["pedir:Chave do Ogro Tirano:90.000:50"]
    assert any("comprar 20 Chave do Ogro Tirano a 99.900 de lanres" in m for m in events(w))


async def test_missing_keys_the_market_looks_every_10_minutes(keys: World) -> None:
    # 24/12: as chaves baratas somem da vitrine em minutos (188 Minotauros a 90.000 em 5). Faltando
    # chaves, a vitrine delas é lida a cada 10 min, seja qual for o ritmo do câmbio (2, 4, 8, 15
    # min); os pedidos dos outros seguem a cada 30 min.
    w = keys
    ogro = "Chave do Ogro Tirano"
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")],
                         ogro: [key_listing(ogro, 150_000, 20, "caro")]}  # fmt: skip
    for name in KEY_IDS:  # os quatro ids confirmados
        w.browser.vitrine.setdefault(name, [key_listing(name, 150_000, 20, "caro")])
    looks: list[float] = []
    rivals: list[float] = []
    start = w.clock.now
    for _ in range(40):
        w.browser.calls.clear()
        await w.runner.tick()
        if f"vitrine:{ogro}" in w.browser.calls:
            looks.append(w.clock.now - start)
        if f"pedidos:{ogro}" in w.browser.calls:
            rivals.append(w.clock.now - start)
        w.clock.now = max(w.clock.now + 60, w.runner.state.next_read_at + 1)
        if w.clock.now - start > 3 * 3600:
            break
    gaps = [b - a for a, b in itertools.pairwise(looks)]
    assert len(looks) > 15 and min(gaps) >= 540 and max(gaps) <= 660
    assert all(b - a >= 1740 for a, b in itertools.pairwise(rivals)) and len(rivals) >= 4
    # Com 351 chaves na bolsa falta menos que um pedido: volta aos 30 min e ao ritmo do câmbio.
    w.feed.view.materials["chave-ogro-tirano"] = 351
    w.browser.calls.clear()
    w.clock.now = w.runner.state.next_read_at + 601
    await w.runner.tick()
    assert f"vitrine:{ogro}" not in w.browser.calls


async def test_a_long_look_stops_before_starting_another_action(
    keys: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Cada ação segura a tela do jogo; depois do prazo, só termina o par já começado.
    w = keys
    monkeypatch.setattr(runner_mod, "MATERIALS_ACT_S", -1.0)
    ogro, matriarca = "Chave do Ogro Tirano", "Chave da Matriarca Tumular"
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")],
                         ogro: [key_listing(ogro, 150_000, 20, "caro")],
                         matriarca: [key_listing(matriarca, 150_000, 20, "caro")]}  # fmt: skip
    await w.runner.tick()
    assert not [c for c in w.browser.calls if c.startswith(("pedir:", "comprar:", "anunciar:"))]
    # O ouro das 400 que faltam segue guardado, também o dos pedidos que não saíram.
    assert w.runner._key_hold == 400 * 100_000


def ask_ours(w: World, *names: str, unit: int = 90_000, quantity: int = 50) -> None:
    """Pedidos do robô abertos no jogo e no livro, com 2 h de book."""
    for name in names:
        ms = int((w.clock.now - 7_200) * 1000)
        row = {**key_order(name, unit, quantity, "mear"), "mine": True, "created_at_ms": str(ms),
               "expires_at_ms": str(ms + 172_800_000)}  # fmt: skip
        w.browser.my_orders.append(row)
        w.ledger.record_good("pedido", int(row["id"]), KEY_IDS[name], quantity, unit, ms,
                             ms + 172_800_000)  # fmt: skip


def free_gold(w: World, gold: int) -> None:
    """O ouro das chaves: o que passa da base de 30M."""
    assert w.feed.view.wallet is not None
    w.feed.view.wallet = replace(w.feed.view.wallet, gold=30_000_000 + gold)


OGRO, MATRIARCA, MINOTAURO, COLOSSO = KEY_IDS


def shop(w: World, **rows: list[dict[str, Any]]) -> None:
    """A vitrine: a Pedra e as 4 chaves (com um anúncio caro, que só confirma o id)."""
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    names = {"ogro": OGRO, "matriarca": MATRIARCA, "minotauro": MINOTAURO, "colosso": COLOSSO}
    for key, name in names.items():
        w.browser.vitrine[name] = rows.get(key) or [key_listing(name, 150_000, 5, "caro")]


def bought(w: World) -> list[str]:
    return [c for c in w.browser.calls if c.startswith(("comprar:", "pedir:"))]


@pytest.mark.parametrize("left", [None, 5])
async def test_a_cancel_that_fails_or_pays_less_never_spends_the_rebuy_gold(
    keys: World, left: int | None
) -> None:
    # O ouro das chaves é 0 (o resto é das recompras): só o pedido de Ogro cancelado pagaria a
    # compra. A tela não achou o pedido, ou ele já tinha recebido 45 das 50 e devolveu 5.
    w = keys
    await w.flags.set(gold_profit=True)
    w.feed.view.materials["chave-colosso-glacial"] = 200
    ask_ours(w, OGRO, MATRIARCA, MINOTAURO, COLOSSO)
    free_gold(w, 0)
    w.browser.request_left = left
    shop(
        w,
        matriarca=[
            key_listing(MATRIARCA, 89_000, 20, "a"),
            key_listing(MATRIARCA, 95_000, 27, "b"),
        ],
    )
    await w.runner.tick()
    assert [c for c in w.browser.calls if c.startswith("cancelar:Chave")]  # tentou a troca
    assert bought(w) == []
    # Com a devolução inteira, a troca acontece dentro dela.
    w.browser.calls.clear()
    w.browser.request_left = 50
    w.clock.now += 31 * 60
    await w.runner.tick()
    spent = sum(int(c.split(":")[3].replace(".", "")) * int(c.split(":")[4]) for c in bought(w)
                if c.startswith("comprar:"))  # fmt: skip
    canceled = len([c for c in w.browser.calls if c.startswith("cancelar:Chave")])
    assert 0 < spent <= canceled * 50 * 90_000


@pytest.mark.parametrize("answer", [
    {"ok": True, "why": "preso", "detail": ["igual"]},
    # A carta do ouro de uma venda saiu; a das chaves, não.
    {"ok": True, "why": "tudo", "detail": ["mudou"]},
    {"ok": False, "why": "correio_lento"},
])  # fmt: skip
async def test_keys_in_a_stuck_mail_count_toward_the_400(
    keys: World, answer: dict[str, Any]
) -> None:
    # Bolsa cheia, carta presa: as chaves pagas não estão na bolsa nem nos pedidos, e o robô
    # compraria outras 400 a cada olhada.
    w = keys
    await w.flags.set(gold_profit=True)
    free_gold(w, 200_000_000)
    shop(w, ogro=[key_listing(OGRO, 99_900, 5_000, "lanres")])
    w.browser.mail_answer = answer
    original = w.browser.evaluate

    async def by_mail(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.BUY_LISTING_JS:
            w.browser.calls.append(f"comprar:{arg['name']}:{arg['seller']}:x:{arg['quantity']}")
            hit = w.browser.vitrine[OGRO][0]  # type: ignore[index]
            w.feed.on_frame(encode({"market_response": {"bought": {
                "id": hit["id"], "quantity": str(arg["quantity"]), "total": "1",
                "remaining": "9", "to_mail": True}}}))  # fmt: skip
            return {"ok": True}
        return await original(script, arg, wait_s)

    w.browser.evaluate = by_mail  # type: ignore[method-assign]
    for _ in range(4):
        await w.runner.tick()
        w.clock.now += 31 * 60
    assert bought(w) == [f"comprar:{OGRO}:lanres:x:400"]
    # 350 chegaram à bolsa (o dono abriu o correio) e foram gastas, com a carta ainda presa.
    w.feed.view.materials["chave-ogro-tirano"] = 350
    await w.runner.tick()
    assert w.runner._keys_mailed == 50 and len(bought(w)) == 1
    w.feed.view.materials["chave-ogro-tirano"] = 0
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert bought(w)[1:] == [f"comprar:{OGRO}:lanres:x:350"]


async def test_a_request_filled_after_the_mail_step_still_counts(keys: World) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    free_gold(w, 60_000_000)
    w.feed.view.materials["chave-colosso-glacial"] = 350
    ask_ours(w, OGRO)
    shop(w, matriarca=[key_listing(MATRIARCA, 99_000, 50, "a")])
    await w.runner.tick()  # a troca não sai: a tela não acha o pedido
    order = w.browser.my_orders.pop()
    w.browser.calls.clear()
    original = w.browser.evaluate

    async def fills(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.SEARCH_VITRINE_JS and arg["name"] == "Pedra de Encantamento":
            w.feed.on_frame(encode({"market_push": {"order": {
                "order": {**order, "remaining": "0"}, "quantity": "50"}}}))  # fmt: skip
        return await original(script, arg, wait_s)

    w.browser.evaluate = fills  # type: ignore[method-assign]
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert bought(w) == []  # 350 na bolsa + 50 no correio


async def test_a_request_that_expired_is_not_told_as_filled(keys: World) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    free_gold(w, 60_000_000)
    ask_ours(w, OGRO)
    order = w.browser.my_orders.pop()
    original = w.browser.evaluate

    async def expires(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.SEARCH_VITRINE_JS and arg["name"] == "Pedra de Encantamento":
            w.feed.on_frame(encode({"market_push": {"order": {"order": order, "quantity": "0"}}}))
        return await original(script, arg, wait_s)

    w.browser.evaluate = expires  # type: ignore[method-assign]
    await w.runner.tick()
    assert not any("atendido: +0" in e for e in events(w))
    assert any("acabou sem trazer mais nenhuma" in e for e in events(w))


async def test_the_key_gold_stays_held_through_a_blind_look_a_restart_and_a_crash(
    keys: World, tmp_path: Path
) -> None:
    # Com o lucro em cristal, o câmbio abre compra nova com o ouro que ninguém segura.
    w = keys
    shop(w)
    await w.flags.set(gold_profit=True)
    assert w.runner._key_hold == runner_mod.KEY_HOLD_MAX == 40_000_000  # antes da 1ª olhada
    await w.runner.tick()
    held = w.runner._key_hold
    assert held >= 200 * 100_000
    w.browser.vitrine_ok = False  # a busca da Pedra não voltou: não sabe, não muda
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert "chaves esperam a cotação da Pedra" in w.runner.status()["materials_notes"]
    assert w.runner._key_hold == held
    # A página caiu no meio da compra: o ouro dela segue das chaves.
    w.browser.vitrine_ok = True
    free_gold(w, 60_000_000)
    shop(w, ogro=[key_listing(OGRO, 95_000, 300, "a")])
    original = w.browser.evaluate

    async def crash(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.BUY_LISTING_JS:
            raise PlaywrightError("Target closed")
        return await original(script, arg, wait_s)

    w.browser.evaluate = crash  # type: ignore[method-assign]
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert w.runner.state.state == "erro" and w.runner._key_hold >= 300 * 95_000


async def test_without_the_key_prices_for_hours_the_gold_goes_back_to_the_exchange(
    keys: World,
) -> None:
    # A busca da Pedra falhou por horas em 01/12. Segurar 40 mi sem poder comprar chave nenhuma
    # pararia o câmbio junto.
    w = keys
    await w.flags.set(gold_profit=True)
    shop(w)
    w.browser.vitrine_ok = False
    start = w.clock.now
    while w.clock.now - start < 1.9 * 3600:
        await w.runner.tick()
        w.clock.now = w.runner.state.next_read_at + 1
        assert w.runner._key_hold == 40_000_000
    while w.clock.now - start < 2.5 * 3600:
        await w.runner.tick()
        w.clock.now = w.runner.state.next_read_at + 1
    assert w.runner._key_hold == 0
    assert len([m for m in events(w) if "sem o preço das chaves há 2 h" in m]) == 1
    # Voltou a saber: guarda de novo.
    w.browser.vitrine_ok = True
    w.clock.now += 601
    await w.runner.tick()
    assert w.runner._key_hold > 0
    # E com as 400 na bolsa a olhada sem preço não segura nada.
    w.browser.vitrine_ok = False
    w.feed.view.materials["chave-ogro-tirano"] = 400
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert w.runner._key_hold == 0


async def test_a_refused_cancel_keeps_the_rest_of_the_swap(keys: World) -> None:
    # Quatro pedidos sairiam para comprar 200. A tela recusa o 1º (o dono tem um igual): a compra
    # não acontece mais, e os outros três ficam.
    w = keys
    await w.flags.set(gold_profit=True)
    w.feed.view.materials["chave-colosso-glacial"] = 200
    ask_ours(w, OGRO, MATRIARCA, MINOTAURO, COLOSSO)
    free_gold(w, 0)
    shop(w, matriarca=[key_listing(MATRIARCA, 88_000, 200, "a")])
    await w.runner.tick()
    assert len([c for c in w.browser.calls if c.startswith("cancelar:Chave")]) == 1
    assert len(w.ledger.open_goods("pedido")) == 4 and not bought(w)


async def test_a_cancel_without_confirmation_keeps_its_gold_held(keys: World) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    w.feed.view.materials["chave-colosso-glacial"] = 200
    ask_ours(w, OGRO, MATRIARCA, MINOTAURO, COLOSSO)
    shop(w, matriarca=[key_listing(MATRIARCA, 88_000, 50, "a")])
    original = w.browser.evaluate

    async def silent(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.CANCEL_REQUEST_JS:
            return {"ok": True}  # clicou, e o jogo não disse nada
        return await original(script, arg, wait_s)

    w.browser.evaluate = silent  # type: ignore[method-assign]
    await w.runner.tick()
    assert not bought(w) and w.runner._key_hold == 50 * 100_000


async def test_a_listing_the_screen_refuses_does_not_hold_the_others(keys: World) -> None:
    # Dois anúncios iguais do mesmo vendedor, 3 chaves e depois 500: o clique abre o 1º cartão, e
    # pedir 400 nele seria recusado a cada olhada, com todo o resto esperando.
    w = keys
    await w.flags.set(gold_profit=True)
    free_gold(w, 60_000_000)
    shop(
        w,
        matriarca=[
            key_listing(MATRIARCA, 89_000, 3, "a"),
            key_listing(MATRIARCA, 89_000, 500, "a"),
        ],
    )
    await w.runner.tick()
    assert f"comprar:{MATRIARCA}:a:89.000:3" in bought(w)
    assert len([c for c in bought(w) if c.startswith("pedir:")]) == 4
    # Recusado por outro motivo: de lado, e o próximo mais barato entra.
    w.browser.calls.clear()
    shop(
        w,
        matriarca=[
            key_listing(MATRIARCA, 88_000, 60, "ruim"),
            key_listing(MATRIARCA, 92_000, 60, "bom"),
        ],
    )
    original = w.browser.evaluate

    async def refuses(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.BUY_LISTING_JS and arg["seller"] == "ruim":
            w.browser.calls.append("recusou")
            return {"ok": False, "why": "menos_disponivel", "detail": ["3"]}
        return await original(script, arg, wait_s)

    w.browser.evaluate = refuses  # type: ignore[method-assign]
    for _ in range(2):
        w.clock.now += 601
        await w.runner.tick()
    assert w.browser.calls.count("recusou") == 1
    assert f"comprar:{MATRIARCA}:bom:92.000:60" in bought(w)


async def test_a_request_the_game_did_not_confirm_is_found_later(keys: World) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    w.feed.view.materials["chave-colosso-glacial"] = 350
    shop(w)
    original = w.browser.evaluate

    async def silent(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.NEW_REQUEST_JS:
            w.browser.calls.append(f"pedir:{arg['name']}:{arg['quantity']}")
            row = {**key_order(arg["name"], arg["price"], arg["quantity"], "mear"), "mine": True,
                   "created_at_ms": str(int(w.clock.now * 1000)),
                   "expires_at_ms": str(int(w.clock.now * 1000) + 172_800_000)}  # fmt: skip
            w.browser.my_orders.append(row)
            return {"ok": True}  # criou, e a confirmação não veio
        return await original(script, arg, wait_s)

    w.browser.evaluate = silent  # type: ignore[method-assign]
    for _ in range(8):
        await w.runner.tick()
        w.clock.now += 31 * 60
    book = {g.game_id for g in w.ledger.open_goods("pedido")}
    assert book == {int(o["id"]) for o in w.browser.my_orders}
    assert sum(int(o["quantity"]) for o in w.browser.my_orders) == 50
    assert any("achei o pedido sem confirmação" in m for m in events(w))


async def test_the_brain_gold_share_frees_the_rest_for_the_exchange(keys: World) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    shop(w)
    w.runner._knobs = lambda _now: BrainKnobs(key_gold_share=0.05)
    await w.runner.tick()
    assert w.runner._key_hold <= w.runner.state.materials_info["gold_for_keys"]


async def test_the_deadline_finishes_the_swap_it_started(
    keys: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    w.feed.view.materials["chave-colosso-glacial"] = 200
    ask_ours(w, OGRO, MATRIARCA, MINOTAURO, COLOSSO)
    free_gold(w, 1_000_000)
    shop(w, matriarca=[key_listing(MATRIARCA, 89_500, 100, "a")])
    w.browser.request_left, w.browser.cancel_takes_s = 50, 0.1
    monkeypatch.setattr(runner_mod, "MATERIALS_ACT_S", 0.05)
    await w.runner.tick()
    assert len([c for c in w.browser.calls if c.startswith("cancelar:Chave")]) == 2
    assert bought(w) == [f"comprar:{MATRIARCA}:a:89.500:100"]


async def test_a_listing_that_vanished_does_not_cost_our_request(keys: World) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    w.feed.view.materials["chave-colosso-glacial"] = 200
    ask_ours(w, OGRO, MATRIARCA, MINOTAURO, COLOSSO)
    shop(w, matriarca=[key_listing(MATRIARCA, 90_000, 50, "a")])
    w.browser.request_left = 50
    original = w.browser.evaluate

    async def vanishes(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.MY_ORDERS_JS:
            shop(w)  # levaram o anúncio depois da leitura da vitrine
        return await original(script, arg, wait_s)

    w.browser.evaluate = vanishes  # type: ignore[method-assign]
    await w.runner.tick()
    assert not [c for c in w.browser.calls if c.startswith("cancelar:Chave")] and not bought(w)
    assert len(w.browser.my_orders) == 4


async def test_a_request_the_screen_refuses_to_cancel_gives_way_to_another(keys: World) -> None:
    # O dono tem um pedido igual (a 90.000, o preço dele à mão): a tela vê dois e não cancela.
    w = keys
    await w.flags.set(gold_profit=True)
    w.feed.view.materials["chave-colosso-glacial"] = 200
    ask_ours(w, OGRO, MATRIARCA, MINOTAURO, COLOSSO)
    shop(w, matriarca=[key_listing(MATRIARCA, 88_000, 50, "a")])
    await w.runner.tick()
    first = [c for c in w.browser.calls if c.startswith("cancelar:Chave")]
    w.browser.calls.clear()
    w.clock.now += 601
    await w.runner.tick()
    second = [c for c in w.browser.calls if c.startswith("cancelar:Chave")]
    assert len(first) == len(second) == 1 and first != second
    assert w.runner._key_hold == 0  # o ouro da compra ainda está no pedido, não a mais


async def test_the_gold_waiting_for_rebuys_is_not_the_keys(
    keys: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Dono, 20/12: chaves primeiro, fora o ouro das recompras que esperam.
    w = keys
    await w.flags.set(gold_profit=True)
    shop(w)
    monkeypatch.setattr(runner_mod.engine, "reserve_parts", lambda *_a: (5_000_000, 9_000_000))
    await w.runner.tick()
    assert w.feed.view.wallet is not None
    assert w.runner.state.materials_info["gold_for_keys"] == 38_516_201 - 30_000_000 - 5_000_000


async def test_the_brain_key_knobs_reach_the_request(keys: World) -> None:
    w = keys
    await w.flags.set(gold_profit=True)
    shop(w)
    w.runner._knobs = lambda _now: BrainKnobs(key_ceiling_share=1.0, key_bid_share=0.9)
    w.browser.vitrine["Pedra de Encantamento"] = [  # type: ignore[index]
        stone(95_000, 212, "leozinho")]  # fmt: skip
    await w.runner.tick()
    info = w.runner.state.materials_info
    assert (info["key_ceiling"], info["key_request"]) == (95_000, 81_000)
    assert all(":81.000:" in c for c in bought(w)) and bought(w)


async def test_each_look_of_the_keys_leaves_a_line_in_the_log(
    keys: World, caplog: pytest.LogCaptureFixture
) -> None:
    w = keys
    ogro = "Chave do Ogro Tirano"
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")],
                         ogro: [key_listing(ogro, 150_000, 20, "caro")]}  # fmt: skip
    w.browser.order_rows = {ogro: [key_order(ogro, 95_000, 200, "maraad")]}
    with caplog.at_level("INFO", logger="app.market.runner"):
        await w.runner.tick()
    (line,) = [m for m in caplog.messages if m.startswith("materials look:")]
    assert "key request 90000 ceiling 100000" in line and "vitrine [(150000, 20)]" in line
    assert "rivals [95000]" in line and "maraad" not in line


async def test_materials_wait_when_the_vitrine_cannot_be_sorted(keys: World) -> None:
    # Sem "Menor preço" e com mais anúncios do que a página traz, a cotação não é confiável.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.sorted_vitrine = False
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
    keys: World,
) -> None:
    # Revisão de 30/11: o pedido de chave contava o ouro inteiro até fechar (as chaves entregues
    # contavam duas vezes, depois sumiam de uma vez), e chaves na bolsa e Pedras à venda não
    # entravam. Agora: ouro do que falta chegar, chaves da bolsa e Pedras dos anúncios do robô.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.order_rows = {"Chave do Ogro Tirano": [key_order("Chave do Ogro Tirano", 175_000,
                                                               200, "maraad")]}  # fmt: skip
    await w.runner.tick()
    (request,) = w.ledger.open_goods("pedido")
    assert (request.quantity, request.unit) == (50, 90_000)
    # 35 chaves entregues (push do jogo) e já na bolsa; um anúncio de 25 pedras do robô (de antes
    # de 10/12, quando a Pedra ia à venda) com 15 vendidas.
    delivered = {"id": str(request.game_id), "def_id": "chave-ogro-tirano",
                 "unit_price": "90000", "quantity": "50", "remaining": "15",
                 "mine": True}  # fmt: skip
    w.feed.on_frame(encode({"market_push": {"order": {"order": delivered, "quantity": "35",
                                                      "total": str(35 * 90_000)}}}))  # fmt: skip
    w.feed.view.materials["pedra-encantamento"] = 0
    w.feed.view.materials["chave-ogro-tirano"] = 35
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
    assert point.request_gold == 15 * 90_000  # não 50
    keys = sum(n for d, n in w.feed.view.materials.items() if d.startswith("chave-"))
    assert point.keys == keys >= 35
    assert point.listed_stones == 17 + 10  # os 17 que esta olhada anunciou e os 10 de antes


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
async def test_keys_first_the_exchange_never_takes_a_key_request(
    keys: World, gold_profit: bool
) -> None:
    # Chaves primeiro (dono, 20/12). Antes, com o câmbio precisando de ouro, o maior pedido de
    # chave era cancelado a cada olhada (e o crédito dos lotes segurava as chaves para sempre:
    # nenhum pedido desde 14/12). Agora o pedido fica, com ou sem lucro em ouro, e o câmbio não
    # abre compra nova com o ouro que as chaves ainda vão usar.
    w = keys
    await w.flags.set(gold_profit=True)  # sem compras novas: as vagas de compra ficam livres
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
    assert not [c for c in w.browser.calls if c.startswith("cancelar:Chave")]
    assert [g.game_id for g in w.ledger.open_goods("pedido")] == [request.game_id]
    assert w.runner.state.materials_info["hold_gold"] > 0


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
    # para muito mais do que 10 ordens, e o robô para nas 10 de cada lado.
    w = free
    assert w.feed.view.wallet is not None
    w.feed.view.wallet = replace(w.feed.view.wallet, gold=5_000_000_000)
    await settle(w)
    sides = [o.side for o in w.ledger.open_orders()]
    assert (sides.count("venda"), sides.count("compra")) == (10, 10)
    # Mais olhadas não abrem a 11ª.
    for _ in range(3):
        w.clock.now = w.runner.state.next_read_at + 1
        await w.runner.tick()
    assert len(w.ledger.open_orders()) == 20


@pytest.mark.parametrize(("gold", "bought"), [(None, 385), (5_000_000_000, 400)])
async def test_without_a_base_the_keys_get_the_whole_gold_up_to_400(
    free_keys: World, gold: int | None, bought: int
) -> None:
    # Chaves primeiro (dono, 20/12): sem base, o ouro da carteira inteiro paga as chaves da vitrine
    # (os 38,5M pagam 385 a 99.900); com ouro para muito mais, para nas 400.
    w = free_keys
    await w.flags.set(gold_profit=True)  # o câmbio não abre compra nova: o ouro fica livre
    ogro = "Chave do Ogro Tirano"
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")],
                         ogro: [key_listing(ogro, 99_900, 526, "lanres")]}  # fmt: skip
    if gold is not None:
        assert w.feed.view.wallet is not None
        w.feed.view.wallet = replace(w.feed.view.wallet, gold=gold)
    await w.runner.tick()
    assert [c for c in w.browser.calls if c.startswith("comprar:")] == [
        f"comprar:{ogro}:lanres:99.900:{bought}"
    ]
    assert not [c for c in w.browser.calls if c.startswith("pedir:")]


async def test_keys_in_the_bag_without_a_confirmed_id_count_toward_the_400(keys: World) -> None:
    # Só o Ogro tem o id confirmado (o pedido do maraad); 390 Matriarcas na bolsa e nenhuma busca
    # que confirme o id dela. A bolsa dela valia 0 e o robô pedia de Ogro o que o ouro dava. Agora
    # ela conta pelo id conhecido e o pedido sai com as 10 que faltam.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    ogro = "Chave do Ogro Tirano"
    w.browser.order_rows = {ogro: [key_order(ogro, 175_000, 200, "maraad")]}
    w.feed.view.materials["chave-matriarca-tumular"] = 390
    await w.runner.tick()
    asked = [c for c in w.browser.calls if c.startswith("pedir:")]
    assert asked == ["pedir:Chave do Ogro Tirano:90.000:10"]


async def test_a_cancel_that_fails_does_not_let_another_request_pass_the_400(
    keys: World,
) -> None:
    # O pedido de 300 Ogros a 230.000 ficou acima do teto e sai; a vaga dele vira pedido de
    # Matriarca e de Ogro. O jogo não achou o pedido para cancelar: o de Ogro dependia dele
    # (`after`) e já não saía, mas o de Matriarca não dependia e saía, fechando 440 chaves.
    w = keys
    w.feed.view.materials["chave-matriarca-tumular"] = 90
    ogro, matriarca = "Chave do Ogro Tirano", "Chave da Matriarca Tumular"
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    w.browser.order_rows = {ogro: [key_order(ogro, 175_000, 200, "maraad")],
                            matriarca: [key_order(matriarca, 175_000, 200, "maraad")]}  # fmt: skip
    ours = {**key_order(ogro, 230_000, 300, "mear"), "mine": True,
            "created_at_ms": "1800000000000", "expires_at_ms": "1800172800000"}  # fmt: skip
    w.browser.my_orders = [ours]
    w.ledger.record_good("pedido", int(ours["id"]), KEY_IDS[ogro], 300, 230_000,
                         1_800_000_000_000, 1_800_172_800_000)  # fmt: skip
    await w.runner.tick()
    calls = w.browser.calls
    assert "cancelar:Chave do Ogro Tirano:230.000" in calls  # tentou, e o jogo não achou
    assert not [c for c in calls if c.startswith("pedir:")]
    assert [(g.def_id, g.quantity) for g in w.ledger.open_goods("pedido")] == [(KEY_IDS[ogro], 300)]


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
    assert stock(world) == 53 and not any("não estão na carteira" in m for m in events(world))
    spend(world, 40)
    await look(world)
    assert stock(world) == 53  # a 1ª olhada limpa só anota a falta
    await look(world)
    # Sai do lote mais barato (50💎 a 659.999 vira 10): o que fica no livro é o mais caro.
    assert stock(world) == 13
    cheapest = min(world.ledger.lots(), key=lambda lot: lot.cost_unit or 10**9)
    assert (cheapest.diamonds, cheapest.cost_unit) == (10, 659_999)
    assert any(
        m == "Mercado: 40💎 do estoque do livro não estão na carteira (gastos fora do robô): "
        "baixa em 1 lotes, dos mais baratos, custo 659.999; estoque do livro de 53💎 para 13💎"
        for m in events(world)
    )
    await look(world)
    await look(world)
    assert stock(world) == 13  # livro e carteira batem: nada mais sai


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
    # Ordem fechada depois do correio: a olhada não conta. O lote volta (+10).
    assert stock(world) == 63
    await look(world)
    # Na olhada limpa seguinte a falta é 40 + 10 (a carteira de mentira não recebe o cristal da
    # compra); sai só o que faltava nas duas olhadas limpas: 40.
    assert stock(world) == 23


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
    assert stock(world) == 53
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
    assert stock(world) == 53 and not any("não estão na carteira" in m for m in events(world))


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
    assert stock(world) == 53
    sale["status"] = "MARKET_STATUS_SOLD"
    await look(world)
    await look(world)
    assert stock(world) == 3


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


@pytest.mark.parametrize("came", [True, False])
async def test_a_take_read_as_refused_is_booked_only_if_the_game_confirms(
    world: World, came: bool
) -> None:
    world.browser.book_extra.append(crossed_sale(990_004, 10, 6_400_000, "pressa"))
    world.browser.take_answers = came
    original = world.browser.evaluate

    async def misread(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        reply = await original(script, arg, wait_s)
        if script == ui.TAKE_EXCHANGE_JS:
            return {"ok": False, "why": "recusado", "detail": ["Saldo insuficiente na guilda."]}
        return reply

    world.browser.evaluate = misread  # type: ignore[method-assign]
    await world.runner.tick()
    assert world.ledger.takes_since(0.0) == int(came)
    # Recusada de verdade: só ela cai, e o resto do plano segue.
    assert [c for c in world.browser.calls if c.startswith("post:")]


async def test_a_fair_sale_is_not_taken(world: World) -> None:
    world.browser.book_extra.append(crossed_sale(990_003, 10, 6_600_000, "justo"))  # 660k
    await world.runner.tick()
    assert not [c for c in world.browser.calls if c.startswith("trocar:")]


# --- ordem do livro que não existe mais no jogo (25/12, a venda 683039) ---------------------------

DAY_MS = 86_400_000


def booked_sale(w: World, expires_in_s: float = 86_400.0) -> int:
    """Uma venda de 50💎 do robô aberta no livro, que vence daqui a `expires_in_s`."""
    w.ledger.import_initial(at=1.0, working_diamonds=223, mid_unit=684_000)
    lot = next(x for x in w.ledger.lots() if x.diamonds == 50)
    expires = int((w.clock.now + expires_in_s) * 1000)
    w.ledger.record_post(683_039, "venda", 50, 42_500_000, lot.id, expires - DAY_MS, expires,
                         False, at=w.clock.now)  # fmt: skip
    return 683_039


async def glance(
    w: World, shown: int | None = None, active: int = 1, truncated: bool = False,
    after: float = 121.0, empty: bool = False, in_book: int | None = None,
) -> None:  # fmt: skip
    """Uma olhada depois de `after` s: "Minhas vendas" com um anúncio ativo do dono (e a ordem
    `shown`; `empty` = nenhum), o total de ativos que o jogo diz, e o book (com a ordem `in_book`).
    Depois, o acerto do livro."""
    w.clock.now += after
    row = {"kind": "MARKET_KIND_EXCHANGE", "mine": True, "status": "MARKET_STATUS_ACTIVE",
           "currency": "MARKET_CURRENCY_GOLD", "quantity": "5", "total": "6000000"}  # fmt: skip
    rows = [{**row, "id": str(i)} for i in (777_001, shown) if i is not None and not empty]
    w.feed.on_frame(encode(
        {"market_response": {"mine": {"listings": rows, "active": active, "limit": 50}}}
    ))  # fmt: skip
    book = decoded("market_exchange_book")
    book["market_response"]["exchange_book"]["truncated"] = truncated
    if in_book is not None:
        book["market_response"]["exchange_book"]["listings"].append({**row, "id": str(in_book)})
    w.feed.on_frame(encode(book))
    await w.runner._reconcile()


async def test_an_expired_order_the_game_no_longer_lists_leaves_the_book(world: World) -> None:
    # 24/12: "Minhas vendas" traz 100 linhas; a venda saiu do jogo com o mercado sem olhar e já não
    # estava entre elas. Ficou aberta no livro, com 50💎 a mais no total e um aviso por olhada.
    ref = booked_sale(world, expires_in_s=3600)
    await glance(world, active=2)  # a lista não prova nada: falta um ativo nela
    await glance(world, active=2)
    assert ref in orders(world)
    await glance(world, active=2, after=3600 + runner_mod.EXPIRY_SLACK_S)
    assert ref in orders(world)  # vencida e fora do jogo: a 1ª olhada só anota
    await glance(world, active=2)
    assert ref not in orders(world)
    row = world.ledger.order(ref)
    assert row is not None and row.status == "fechada"
    lot = next(x for x in world.ledger.lots() if x.id == row.lot_id)
    assert (lot.state, lot.diamonds, lot.listing_id) == (LotState.STOCK, 50, None)
    told = [m for m in events(world) if str(ref) in m]
    assert len(told) == 1 and "não está mais no jogo" in told[0]
    await glance(world)
    assert len([m for m in events(world) if str(ref) in m]) == 1


async def test_an_order_just_past_its_time_waits_for_the_slack(world: World) -> None:
    ref = booked_sale(world, expires_in_s=0)
    for _ in range(4):  # 484 s, menos que a folga
        await glance(world, active=2)
    assert ref in orders(world) and not world.runner._missing


@pytest.mark.parametrize(("active", "truncated"), [(2, False), (0, False), (1, True)])
async def test_an_incomplete_list_never_closes_a_live_order(
    world: World, active: int, truncated: bool
) -> None:
    # Total de ativos que não bate com a lista, ou book cortado: a ordem pode existir.
    ref = booked_sale(world)
    for _ in range(20):
        await glance(world, active=active, truncated=truncated)
    assert ref in orders(world) and not [m for m in events(world) if str(ref) in m]


@pytest.mark.parametrize("expires_in_s", [86_400.0, -3600.0])
async def test_an_empty_answer_never_closes_an_order(world: World, expires_in_s: float) -> None:
    ref = booked_sale(world, expires_in_s)
    await glance(world)
    assert ref in world.runner._missing
    for _ in range(3):
        await glance(world, active=0, empty=True)
    assert ref in orders(world)


async def test_an_order_the_book_still_shows_is_in_the_game(world: World) -> None:
    ref = booked_sale(world)
    for _ in range(3):
        await glance(world, in_book=ref)
    assert ref in orders(world) and not world.runner._missing


async def test_an_order_without_an_expiry_needs_the_whole_lists(world: World) -> None:
    world.ledger.import_initial(at=1.0, working_diamonds=223, mid_unit=684_000)
    lot = next(x for x in world.ledger.lots() if x.diamonds == 50)
    world.ledger.record_post(501, "venda", 50, 42_500_000, lot.id, 0, 0, False, at=2.0)
    for _ in range(4):
        await glance(world, active=2)
    assert 501 in orders(world)


async def test_the_whole_lists_close_it_before_it_expires_but_only_on_the_second_look(
    world: World,
) -> None:
    ref = booked_sale(world)
    await glance(world)
    assert ref in orders(world)
    await glance(world, after=runner_mod.GONE_GAP_S - 1)  # colada na 1ª: não vale como outra
    assert ref in orders(world)
    await glance(world)
    assert ref not in orders(world)


async def test_shadow_mode_leaves_the_book_alone(shadow: World) -> None:
    ref = booked_sale(shadow)
    for _ in range(3):
        await glance(shadow)
    assert ref in orders(shadow) and not shadow.runner._missing


async def test_an_order_that_shows_up_again_starts_over(world: World) -> None:
    ref = booked_sale(world)
    await glance(world)
    assert ref in world.runner._missing
    await glance(world, shown=ref, active=2)
    assert ref not in world.runner._missing
    await glance(world)
    assert ref in orders(world)


async def test_a_vanished_order_the_history_shows_as_sold_counts_as_sold(
    world: World, tmp_path: Path
) -> None:
    ref = booked_sale(world)
    study = MarketStudy.open(tmp_path / "study.db")
    world.runner._study = study
    try:
        assert not study.was_sold(ref)
        sold_at = int(world.clock.now * 1000)
        study.record_tape(world.clock.now, [
            Sale(1, ref, "MARKET_KIND_EXCHANGE", "cambio:diamond", "MARKET_CURRENCY_GOLD", 50,
                 850_000, 42_500_000, 0, 42_500_000, sold_at, "", "", 0),
        ])  # fmt: skip
        assert study.was_sold(ref)
        await glance(world)
        await glance(world)
    finally:
        study.close()
    row = world.ledger.order(ref)
    assert row is not None and row.status == "vendida"
    assert any(f"ordem {ref} do robô vendeu" in m for m in events(world))


def lost_rebuy(w: World) -> int:
    """Uma recompra de 10💎 que saiu do jogo sem o aviso e sem aparecer em "Minhas vendas"."""
    w.ledger.import_initial(at=1.0, working_diamonds=223, mid_unit=684_000)
    lot = next(x for x in w.ledger.lots() if x.diamonds == 50)
    w.ledger.record_post(700_001, "venda", 10, 8_500_000, lot.id, 0, 1, False, at=2.0)
    w.ledger.record_sold(700_001, 3.0, True)
    sold = next(x for x in w.ledger.lots() if x.state is LotState.BUYING)
    expires = int((w.clock.now + 86_400) * 1000)
    w.ledger.record_post(700_002, "compra", 10, 7_000_000, sold.id, 0, expires, False, at=4.0)
    w.browser.count_active = True
    return 700_002


def history_sale(w: World, ref: int) -> dict[str, Any]:
    return {"id": "9001", "listing_id": str(ref), "kind": "MARKET_KIND_EXCHANGE",
            "currency": "MARKET_CURRENCY_DIAMOND", "quantity": "7000000", "unit_price": "700000",
            "total": "10", "sold_at_ms": str(int(w.clock.now * 1000)), "seller_name": "",
            "buyer_name": ""}  # fmt: skip


async def test_a_filled_rebuy_that_left_the_lists_is_not_bought_again(
    world: World, tmp_path: Path
) -> None:
    # Revisão de 25/12: o Histórico entra na olhada a cada 10 min e a ordem fechava em 2; a recompra
    # que tinha enchido virava "fechada", e o robô comprava os mesmos 10💎 outra vez.
    ref = lost_rebuy(world)
    study = MarketStudy.open(tmp_path / "study.db")
    world.runner._study = study
    try:
        await world.runner.tick()  # lê o Histórico, ainda sem a venda
        assert ref in orders(world) and ref in world.runner._missing
        world.browser.history = [history_sale(world, ref)]
        await look(world)
    finally:
        study.close()
    row = world.ledger.order(ref)
    assert row is not None and row.status == "vendida"
    assert world.ledger.profit()["cycles"] == 1
    assert not [x for x in world.ledger.lots() if x.state is LotState.BUYING and x.sale_unit]


async def test_a_study_that_fails_never_closes_the_order(
    world: World, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Não conseguir ler é não saber, e o Histórico que não foi gravado não conta como lido.
    def broken(*_: Any) -> None:
        raise sqlite3.OperationalError("disco cheio")

    ref = lost_rebuy(world)
    study = MarketStudy.open(tmp_path / "study.db")
    world.runner._study = study
    try:
        with monkeypatch.context() as patch:
            patch.setattr(study, "record_tape", broken)
            await world.runner.tick()
            await look(world)
            await look(world)
            assert world.feed.view.history_at and world.runner._tape_at == 0
            assert ref in orders(world)
        with monkeypatch.context() as patch:
            patch.setattr(study, "was_sold", broken)
            world.clock.now += runner_mod.GONE_HISTORY_S
            await look(world)
            assert ref in orders(world)
        world.browser.history = [history_sale(world, ref)]
        world.runner._history_tried_at = 0.0
        await look(world)
    finally:
        study.close()
    row = world.ledger.order(ref)
    assert row is not None and row.status == "vendida"


async def test_without_the_history_the_order_waits_half_an_hour(
    world: World, tmp_path: Path
) -> None:
    ref = booked_sale(world)
    study = MarketStudy.open(tmp_path / "study.db")
    world.runner._study = study
    try:
        for _ in range(2 + int(runner_mod.GONE_HISTORY_S // 121)):
            assert ref in orders(world)
            await glance(world)
        assert ref not in orders(world)
    finally:
        study.close()


async def refuse(w: World, ref: int, why: str) -> int:
    """Um cancelamento que a tela recusa; devolve quantos avisos da ordem já saíram."""
    w.browser.cancel_replies = [{"ok": False, "why": why}]
    cancel = Action(Kind.CANCEL, Side.ASK, 50, 850_000, "t", lot_id=orders(w)[ref].lot_id,
                    listing_id=ref)  # fmt: skip
    await w.runner._execute([cancel], orders(w))
    return len([m for m in events(w) if f"não cancelei a ordem {ref}" in m])


async def test_the_same_refused_cancel_warns_once_every_two_hours(world: World) -> None:
    # 25/12: "não cancelei a ordem 683039: o anúncio não estava na lista" a cada 4 min.
    ref = booked_sale(world)
    assert [await refuse(world, ref, "nao_achei") for _ in range(3)] == [1, 1, 1]
    assert await refuse(world, ref, "ambigua") == 2  # outro motivo: avisa
    world.clock.now += runner_mod.CANCEL_WARN_S
    assert await refuse(world, ref, "ambigua") == 3


async def test_a_cancel_that_stops_the_look_always_warns(world: World) -> None:
    # A incerta para as ações da olhada: calada, o robô ficaria parado sem ninguém saber.
    ref = booked_sale(world)
    assert [await refuse(world, ref, "sem_confirmacao") for _ in range(3)] == [1, 2, 3]


async def test_a_missing_order_is_not_canceled_nor_counted_as_a_twin(world: World) -> None:
    a, b = two_sells(world, same=True)
    world.runner._missing[a] = world.clock.now
    lots = {i: orders(world)[i].lot_id for i in (a, b)}
    world.browser.cancel_emits = [b]
    await world.runner._execute(
        [Action(Kind.CANCEL, Side.ASK, 10, 850_000, "t", lot_id=lots[i], listing_id=i)
         for i in (a, b)],
        orders(world),
    )  # fmt: skip
    # Só a que existe, e procurando UMA linha: com duas, a igual que o dono pôs à mão serviria.
    assert [c for c in world.browser.calls if c.startswith("cancel:")] == ["cancel:10 Diamante:1"]


# --- por que o mercado ficou sem olhar (25/12) ----------------------------------------------------

MINE_PAUSE = "pausado: o herói está na mina"


async def live_for(w: World, seconds: float) -> None:
    """O laço do mercado por `seconds`, com o relógio andando o que cada tique pede."""
    until = w.clock.now + seconds
    while w.clock.now < until:
        delay = await w.runner.tick()  # o relógio também pode andar dentro do tique
        w.clock.now += delay


def paused(w: World) -> list[dict[str, int]]:
    return [dict(p.ranked()) for p in reversed(w.ledger.pauses(0.0))]


async def test_the_growing_timer_alone_is_never_a_long_pause(world: World) -> None:
    await settle(world)
    reads = world.browser.calls.count("open")
    await live_for(world, 3 * 3600)
    assert world.browser.calls.count("open") - reads <= 3 * 4 + 4  # 2, 4, 8, 15, 15... min
    assert world.runner.state.interval_s == 900
    assert paused(world) == []


async def test_the_mine_gets_only_what_goes_past_the_timer(world: World) -> None:
    await settle(world)
    await live_for(world, 3600)  # mercado parado: o timer já está em 15 min
    world.runner._paused_by = lambda: MINE_PAUSE
    await live_for(world, 4 * 3600)
    now = world.runner.ledger_report()["pauses"]["now"]
    assert now is not None and now["causes"][0][0] == "o herói está na mina"
    world.runner._paused_by = lambda: None
    await live_for(world, 60)
    (causes,) = paused(world)
    assert set(causes) <= {"o herói está na mina", pauses.TIMER, pauses.LOOKING}
    assert 0 < causes[pauses.TIMER] <= 15 * 60 + 30
    assert 3.7 * 3600 <= causes["o herói está na mina"] <= 4 * 3600
    got = world.runner.ledger_report()["pauses"]
    assert got["now"] is None and got["count"] == 1 and len(got["last"]) == 1
    assert got["causes"][0] == ("o herói está na mina", causes["o herói está na mina"])


async def test_a_window_in_the_way_is_not_the_timer(world: World) -> None:
    await settle(world)
    world.browser.prepare = {"ok": False, "why": "modal", "detail": "Evento"}
    await live_for(world, 45 * 60)
    world.browser.prepare = {"ok": True}
    await live_for(world, 120)
    (causes,) = paused(world)
    assert causes[pauses.WINDOW] > 25 * 60 and causes.get(pauses.TIMER, 0) <= 15 * 60


async def test_a_look_that_breaks_and_a_routine_off_are_told_apart(world: World) -> None:
    await settle(world)
    world.browser.fail = PlaywrightError("fechou")
    await live_for(world, 40 * 60)
    world.browser.fail = None
    await live_for(world, 120)
    await world.flags.set(market=False)
    await live_for(world, 2 * 3600)
    await world.flags.set(market=True)
    await live_for(world, 60)
    broke, off = paused(world)
    assert max(broke, key=broke.__getitem__) == pauses.FAILED
    assert max(off, key=off.__getitem__) == pauses.OFF


@pytest.mark.parametrize("step_s", [5.0, 62.0, 80.0])
async def test_a_step_that_hangs_is_never_the_timer(world: World, step_s: float) -> None:
    # A próxima tentativa é 1 min depois do COMEÇO da que falhou: um passo travado (até 80 s) acaba
    # com ela já vencida, e a espera até o tique seguinte ia para a conta do timer.
    await settle(world)
    await live_for(world, 3600)
    original = world.browser.evaluate

    async def hang(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        world.clock.now += step_s
        raise TimeoutError

    world.browser.evaluate = hang  # type: ignore[method-assign]
    await live_for(world, 2 * 3600)
    world.browser.evaluate = original  # type: ignore[method-assign]
    await live_for(world, 200)
    (causes,) = paused(world)
    assert causes[pauses.TIMER] <= 15 * 60 + 30 and causes[pauses.FAILED] > 100 * 60


async def test_who_turned_the_market_off_is_told_apart(world: World) -> None:
    await settle(world)
    # A conta entrou em outro aparelho: o keeper desliga as rotinas e guarda quais voltam.
    await world.flags.set(market=False, resume=("market",))
    await live_for(world, 3 * 3600)
    await world.flags.set(market=True, resume=())
    await live_for(world, 60)
    world.feed.view.hunter = "Outro"
    await live_for(world, 3 * 3600)
    world.feed.view.hunter = "mear"
    await live_for(world, 60)
    away, other = paused(world)
    assert pauses.NOT_PLAYING in away and pauses.OFF not in away
    assert pauses.NOT_ALLOWED in other and pauses.OFF not in other


async def test_a_loop_that_dies_says_so_in_the_panel(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise sqlite3.OperationalError("disco cheio")

    await settle(world)
    monkeypatch.setattr(world.ledger, "record_prices", broken)
    world.clock.now = world.runner.state.next_read_at
    with pytest.raises(sqlite3.OperationalError):
        await world.runner.run()
    world.clock.now += 5 * 3600
    now = world.runner.ledger_report()["pauses"]["now"]
    assert now["causes"][0] == (pauses.STOPPED, 5 * 3600)


async def test_another_routine_holding_the_screen_is_named(world: World) -> None:
    await settle(world)
    world.clock.now = world.runner.state.next_read_at
    async with world.runner._ui_lock:
        look = asyncio.create_task(world.runner.tick())
        await asyncio.sleep(0.05)
        world.clock.now += 25 * 60
    await look
    (causes,) = paused(world)
    assert causes[pauses.SCREEN] == 25 * 60


def test_a_restart_keeps_the_pause_and_names_the_hole(tmp_path: Path) -> None:
    before = build(tmp_path)
    asyncio.run(settle(before))
    before.runner._paused_by = lambda: MINE_PAUSE
    asyncio.run(live_for(before, 30 * 60))
    left = before.clock.now
    before.ledger.close()
    after = build(tmp_path)
    after.clock.now = left + 40 * 60
    asyncio.run(after.runner.tick())
    (causes,) = paused(after)
    after.ledger.close()
    assert 39 * 60 <= causes[pauses.DOWN] <= 42 * 60
    assert causes["o herói está na mina"] > 10 * 60


def test_a_restart_right_after_a_look_does_not_repeat_the_pause(tmp_path: Path) -> None:
    before = build(tmp_path)
    asyncio.run(settle(before))
    asyncio.run(live_for(before, 3600))
    before.clock.now = before.runner.state.next_read_at
    asyncio.run(before.runner.tick())
    left = before.clock.now
    before.ledger.close()
    after = build(tmp_path)
    after.clock.now = left + 60
    asyncio.run(after.runner.tick())
    assert paused(after) == []
    after.ledger.close()


async def test_a_measure_that_cannot_be_saved_does_not_stop_the_market(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(*_: Any) -> None:
        raise sqlite3.OperationalError("disco cheio")

    monkeypatch.setattr(world.ledger, "set_meta", broken)
    monkeypatch.setattr(world.ledger, "record_pause", broken)
    await settle(world)
    assert world.ledger.open_orders()


async def test_the_panel_gets_the_real_result(world: World) -> None:
    await settle(world)
    got = world.runner.ledger_report()
    assert "profit" not in got
    assert [p["days"] for p in got["result"]["periods"]] == [1, 7, None]
    assert got["result"]["price"] and got["result"]["selling"] > 0


# --- anúncio de Pedra que venceu fora da lista (25/12) --------------------------------------------


def expire_unseen(w: World, stones: int) -> int:
    """O anúncio de Pedra vence e as pedras voltam, mas "Minhas vendas" não o mostra: ela traz as
    96 encerradas de criação mais nova, e em 48 h o robô cria mais de 250 ordens."""
    listing = next(x for x in w.browser.extra_mine if x["kind"] == "MARKET_KIND_ITEM")
    w.browser.extra_mine.remove(listing)
    bag(w, w.feed.view.materials.get(STONE_ID, 0) + stones)
    return int(listing["id"])


def stone_events(w: World) -> list[str]:
    return [m for m in events(w) if "de Pedra (" in m and "fechei no livro" in m]


async def test_an_expired_stone_listing_does_not_freeze_the_guard(keys: World) -> None:
    w = keys
    w.browser.count_active = True
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 100)
    await w.runner.tick()
    assert guard_kept(w) == 30
    await next_look(w)  # a guarda grava contando o anúncio
    ref = expire_unseen(w, 70)
    for _ in range(4):
        await next_look(w)
    assert ref not in {g.game_id for g in w.ledger.open_goods(ledger_mod.GOOD_LISTING)}
    assert guard_kept(w) == 30  # as 70 que voltaram não são entrada
    assert stone_events(w) == ["Mercado: 1 anúncio de Pedra (70 pedras) não está mais no jogo: "
                               "fechei no livro"]  # fmt: skip
    bag(w, 10)  # o dono usou pedras
    await next_look(w)
    assert guard_kept(w) == 10
    bag(w, 110)  # e entraram 100: 30 para a guarda
    await next_look(w)
    assert guard_kept(w) == 40


def old_listing(w: World, ref: int, stones: int, expires_in_s: float) -> None:
    expires = int((w.clock.now + expires_in_s) * 1000)
    w.ledger.record_good(ledger_mod.GOOD_LISTING, ref, STONE_ID, stones, 150_000,
                         expires - 2 * DAY_MS, expires)  # fmt: skip


def good_status(w: World, ref: int) -> str:
    rows = w.ledger._query("SELECT status FROM goods WHERE game_id = ?", (ref,))
    return str(rows[0]["status"])


async def test_the_old_stone_listings_close_together_and_leave_the_guard_alone(
    keys: World,
) -> None:
    # Os 14 de 25/12: um evento só, e nenhuma pedra deles volta a contar como a caminho.
    w = keys
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    old_listing(w, 580_403, 60, -17 * 86_400)
    old_listing(w, 577_519, 30, -18 * 86_400)
    expired_at = w.clock.now - 17 * 86_400
    bag(w, 100)
    shown = []
    for _ in range(4):
        await next_look(w)
        shown.append(w.runner.status()["materials_info"]["stones_guard"])
    assert shown == [30, 30, 30, 30]
    assert [good_status(w, i) for i in (580_403, 577_519)] == ["fechada", "fechada"]
    # Com a hora em que venceram: fechadas "agora", as 90 contariam como a caminho pelo correio.
    assert w.ledger.closed_goods_quantity("anuncio", STONE_ID, expired_at + 1) == 0
    assert stone_events(w) == ["Mercado: 2 anúncios de Pedra (90 pedras) não estão mais no jogo: "
                               "fechei no livro"]  # fmt: skip


async def test_a_live_stone_listing_out_of_an_incomplete_list_stays_open(world: World) -> None:
    old_listing(world, 681_486, 6, 7 * 3600)
    for _ in range(20):
        await glance(world, active=2)  # falta um ativo na lista: pode ser ele
    assert good_status(world, 681_486) == "aberta" and not stone_events(world)
    # O book não diz nada de item: cortado, a lista inteira de "Minhas vendas" já basta.
    await glance(world, truncated=True)
    await glance(world, truncated=True)
    assert good_status(world, 681_486) == "fechada"


async def test_a_stone_listing_the_history_shows_as_sold_counts_as_sold(
    world: World, tmp_path: Path
) -> None:
    study = MarketStudy.open(tmp_path / "study.db")
    world.runner._study = study
    old_listing(world, 681_486, 6, -3600)
    old_listing(world, 681_487, 6, -3600)
    try:
        sale = Sale(1, 681_486, "MARKET_KIND_ITEM", STONE_ID, "MARKET_CURRENCY_GOLD", 6, 150_000,
                    900_000, 90_000, 810_000, int(world.clock.now * 1000), "", "", 0)  # fmt: skip
        study.record_tape(world.clock.now, [sale])
        await glance(world)
        assert good_status(world, 681_486) == "aberta"
        await glance(world, after=runner_mod.GONE_HISTORY_S)
    finally:
        study.close()
    assert good_status(world, 681_486) == "vendida"
    assert good_status(world, 681_487) == "fechada"


# A venda de Pedra cujo aviso se perdeu (revisão de 25/12): 70 anunciadas e já contadas pela guarda,
# que é de 30, e entram 100. A guarda certa é 60; sem a venda no livro ela caía para 39 e o robô
# vendia pedra dela.


async def counted_listing(w: World) -> dict[str, Any]:
    """30 na bolsa (guarda) e 70 à venda, já contadas pela guarda; devolve o anúncio."""
    w.browser.count_active = True
    w.browser.vitrine = {"Pedra de Encantamento": [stone(255_000, 212, "leozinho")]}
    bag(w, 100)
    await w.runner.tick()
    await next_look(w)
    assert guard_kept(w) == 30
    return next(x for x in w.browser.extra_mine if x["kind"] == "MARKET_KIND_ITEM")


def stone_part(w: World, listing: dict[str, Any], sid: int, quantity: int) -> dict[str, Any]:
    total = quantity * 254_999
    return {"id": str(sid), "listing_id": listing["id"], "kind": "MARKET_KIND_ITEM",
            "def_id": STONE_ID, "currency": "MARKET_CURRENCY_GOLD", "quantity": str(quantity),
            "unit_price": "254999", "total": str(total), "fee": str(total // 10),
            "net": str(total - total // 10), "sold_at_ms": str(int(w.clock.now * 1000)),
            "seller_name": "", "buyer_name": ""}  # fmt: skip


def stone_fills(w: World, listing: dict[str, Any]) -> list[int]:
    return sorted(f["quantity"] for f in w.ledger.fills() if f["listing_id"] == int(listing["id"]))


def stone_notice(w: World, part: dict[str, Any]) -> None:
    """O aviso da venda, como o jogo manda na hora."""
    sold = {k: part[k] for k in ("listing_id", "kind", "def_id", "quantity", "currency", "total",
                                 "fee", "net")}  # fmt: skip
    w.feed.on_frame(encode({"market_push": {"sold": sold}}))


async def test_a_stone_sale_only_the_history_saw_keeps_the_guard(keys: World) -> None:
    w = keys
    listing = await counted_listing(w)
    w.browser.extra_mine.remove(listing)
    w.browser.history = [stone_part(w, listing, 1, 30), stone_part(w, listing, 2, 40)]
    bag(w, 130)
    for _ in range(4):
        await next_look(w)
    assert guard_kept(w) == 60 and stone_fills(w, listing) == [30, 40]
    assert good_status(w, int(listing["id"])) == "vendida"
    fills = [f for f in w.ledger.fills() if f["listing_id"] == int(listing["id"])]
    assert {f["currency"] for f in fills} == {"MARKET_CURRENCY_GOLD"}
    assert sum(f["total"] for f in fills) == 70 * 254_999
    assert all(f["net"] == f["total"] - f["fee"] and f["fee"] for f in fills)


async def test_a_part_with_notice_does_not_hide_a_part_without_it(keys: World) -> None:
    # 30 venderam com aviso num buraco do Histórico; 40, sem aviso, estão nele. Pelos totais (30 no
    # livro, 40 no Histórico) faltariam só 10, e a guarda ficava em 51.
    w = keys
    listing = await counted_listing(w)
    w.clock.now += 60
    stone_notice(w, stone_part(w, listing, 1, 30))
    w.browser.extra_mine.remove(listing)
    w.clock.now += 10
    w.browser.history = [stone_part(w, listing, 2, 40)]
    bag(w, 130)
    for _ in range(4):
        await next_look(w)
    assert guard_kept(w) == 60 and stone_fills(w, listing) == [30, 40]
    assert good_status(w, int(listing["id"])) == "vendida"


async def test_a_sale_with_notice_and_in_the_history_is_booked_once(keys: World) -> None:
    w = keys
    listing = await counted_listing(w)
    w.clock.now += 60
    part = stone_part(w, listing, 1, 40)
    part["sold_at_ms"] = str(int((w.clock.now - 2.4) * 1000))  # a maior distância medida
    stone_notice(w, part)
    w.browser.history = [part]
    w.browser.extra_mine.remove(listing)
    bag(w, 160)
    for _ in range(4):
        await next_look(w)
    assert guard_kept(w) == 60 and stone_fills(w, listing) == [40]


async def test_an_old_sale_the_guard_never_counted_keeps_its_own_time(keys: World) -> None:
    # Vendida há 18 dias: com a hora de agora, a guarda leria 60 pedras a mais entrando.
    w = keys
    await counted_listing(w)
    old_listing(w, 580_403, 60, -17 * 86_400)
    old = stone_part(w, {"id": "580403"}, 9, 60)
    old["sold_at_ms"] = str(int((w.clock.now - 18 * 86_400) * 1000))
    w.browser.history = [old]
    await next_look(w)
    bag(w, 130)  # entram 100
    for _ in range(3):
        await next_look(w)
    assert good_status(w, 580_403) == "vendida" and stone_fills(w, {"id": "580403"}) == [60]
    assert guard_kept(w) == 60


async def test_a_stone_sale_only_our_list_saw_keeps_the_guard(keys: World) -> None:
    w = keys
    listing = await counted_listing(w)
    listing["status"] = "MARKET_STATUS_SOLD"
    bag(w, 130)
    for _ in range(3):
        await next_look(w)
    assert guard_kept(w) == 60 and stone_fills(w, listing) == [70]


async def test_a_listing_sold_in_part_and_expired_counts_each_part_once(keys: World) -> None:
    w = keys
    listing = await counted_listing(w)
    w.browser.extra_mine.remove(listing)
    w.browser.history = [stone_part(w, listing, 1, 40)]
    bag(w, 30 + 30 + 100)  # voltaram as 30 que sobraram, e entraram 100
    for _ in range(4):
        await next_look(w)
    assert guard_kept(w) == 60 and stone_fills(w, listing) == [40]
    assert good_status(w, int(listing["id"])) == "fechada"


async def test_a_sale_notice_still_in_the_queue_is_not_counted_twice(keys: World) -> None:
    # A venda no meio da olhada: a lista já mostra "vendido" e o aviso está na fila.
    w = keys
    listing = await counted_listing(w)
    original = w.browser.evaluate

    async def sells_meanwhile(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.CLOSE_MARKET_JS and listing["status"] == "MARKET_STATUS_ACTIVE":
            listing["status"] = "MARKET_STATUS_SOLD"
            mine = decoded("market_mine")
            mine["market_response"]["mine"]["listings"].extend(w.browser.extra_mine)
            stone_notice(w, stone_part(w, listing, 1, 70))
            w.feed.on_frame(encode(mine))
            w.clock.now += 20  # fora da janela de 5 s do aviso repetido
        return await original(script, arg, wait_s)

    w.browser.evaluate = sells_meanwhile  # type: ignore[method-assign]
    bag(w, 130)
    for _ in range(3):
        await next_look(w)
    assert stone_fills(w, listing) == [70] and guard_kept(w) == 60


async def test_a_listing_counted_after_it_expired_still_counts_with_the_mail_stuck(
    keys: World,
) -> None:
    # Venceu entre a leitura da lista e a gravação da guarda, e a carta das 70 não sai.
    w = keys
    listing = await counted_listing(w)
    ref, stored = int(listing["id"]), w.ledger.stone_guard()
    assert stored is not None and ref in stored[3]
    expires = int((stored[2] - 30) * 1000)
    with w.ledger._tx() as c:
        c.execute("UPDATE goods SET expires_ms = ? WHERE game_id = ?", (expires, ref))
    w.browser.extra_mine.remove(listing)
    w.browser.mail_pending = True
    original = w.browser.evaluate

    async def stuck(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.CLAIM_MAIL_JS:
            return {"ok": True, "why": "preso", "detail": ["igual"]}
        return await original(script, arg, wait_s)

    w.browser.evaluate = stuck  # type: ignore[method-assign]
    bag(w, 130)
    for _ in range(4):
        await next_look(w)
        assert w.runner.status()["materials_info"]["stones_guard"] >= 60
    assert good_status(w, ref) == "fechada"
