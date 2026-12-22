from __future__ import annotations

from pathlib import Path
from typing import Any

from app.market import currencies, model
from app.market.feed import MarketFeed, MarketView
from tests.market_fixtures import encode, frame, schema


def feed_at(now: float = 1_000.0) -> tuple[MarketFeed, list[float]]:
    clock = [now]
    feed = MarketFeed(lambda: clock[0])
    feed.schema = schema()
    return feed, clock


def test_nothing_read_yet_shows_unknown_not_zero() -> None:
    feed, _ = feed_at()
    card = currencies.snapshot(feed.view, 1_000.0)
    assert card["diamonds"] is None and card["gold"] is None
    assert [c["qty"] for c in card["items"] + card["mining"]] == [None] * 8
    assert card["keys"] == {"total": None, "list": []}
    assert card["age_s"] is None


def test_card_from_the_real_capture() -> None:
    # Resumo de materiais de verdade (laboratório, 29/11): Pedra 25, as insígnias e os núcleos (no
    # painel desde 22/12; Marechal 6, Monarca 1, zero dos outros) e as chaves de masmorra com
    # quantidade (as zeradas vêm na lista e não aparecem).
    feed, clock = feed_at()
    feed.on_frame(frame("character_patch_inventory"))
    card = currencies.snapshot(feed.view, clock[0] + 42)
    assert (card["diamonds"], card["gold"]) == (323, 38_516_201)
    assert {c["id"]: c["qty"] for c in card["items"]} == {
        "pedra-encantamento": 25,
        "insignia-comandante": 0,
        "insignia-marechal": 6,
        "nucleo-monarca": 1,
        "nucleo-absoluto": 0,
    }
    assert [c["name"] for c in card["items"]] == [
        "Pedra de Encantamento", "Insígnia de Comandante", "Insígnia de Marechal",
        "Núcleo do Monarca", "Núcleo Absoluto",
    ]  # fmt: skip
    # Cada moeda do cartão tem a sua linha no painel (22/12: "o inventario ainda nao exibe").
    html = (Path(currencies.__file__).parents[1] / "web" / "index.html").read_text("utf-8")
    rows = card["items"] + card["mining"]
    assert not [c["id"] for c in rows if f'id="coin-{c["id"]}"' not in html]
    # A mina é de dezembro: a captura de 29/11 não traz as pedras. Sem leitura, "—" e não zero.
    assert [(c["id"], c["qty"]) for c in card["mining"]] == [
        ("pedra-rubra", None),
        ("ambar-profundo", None),
        ("lagrima-lunar", None),
    ]
    assert card["keys"]["total"] == 181 + 104 + 49 + 49 + 37 + 37
    assert [(k["name"], k["qty"]) for k in card["keys"]["list"]] == [
        ("Toca do Rei", 181),
        ("Ninho Sombrio", 104),
        ("Exército do Monarca", 49),
        ("Toca Arruinada", 49),
        ("Colmeia Rubra", 37),
        ("Cripta Sem Eco", 37),
    ]
    assert card["age_s"] == 42


def test_mining_stones_from_the_bag_and_unknown_key_names() -> None:
    feed, clock = feed_at()
    feed.on_frame(frame("character_patch_inventory"))
    clock[0] += 10
    feed.on_frame(encode({"inventory_delta": {"scope": "INVENTORY_SCOPE_BAG", "added": [
        {"uid": "31", "def_id": "pedra-rubra", "qty": 18},
        {"uid": "32", "def_id": "lagrima-lunar", "qty": 2},
        {"uid": "33", "def_id": "chave-covil-nova", "qty": 3},
    ]}}))  # fmt: skip
    card = currencies.snapshot(feed.view, clock[0])
    assert {c["id"]: c["qty"] for c in card["mining"]} == {
        "pedra-rubra": 18,
        "ambar-profundo": None,
        "lagrima-lunar": 2,
    }
    assert ("Covil nova", 3) in [(k["name"], k["qty"]) for k in card["keys"]["list"]]
    assert card["age_s"] == 0


def test_key_name_strips_the_chave_prefix() -> None:
    assert currencies.key_name("chave-ogro-tirano") == "Ogro Tirano"
    assert currencies.key_name("chave-ninho-de-kaisel") == "Ninho da Tormenta"
    assert currencies.key_name("chave-sala-do-trono") == "Sala do trono"


# --- No mercado (dono, 15/12: "não consigo ver a currency que está dentro do mercado nem as ordens
# que estão abertas") --------------------------------------------------------------------------


def test_nothing_in_the_market_read_yet() -> None:
    feed, _ = feed_at()
    assert currencies.snapshot(feed.view, 1_000.0)["market"] is None


def test_in_market_from_the_real_capture() -> None:
    # "Minhas vendas" e "Meus pedidos" de verdade: 100 anúncios (4 ativos, todos de item) e 43
    # pedidos (nenhum aberto). Item que não é moeda do cartão só vai para a lista de ordens.
    feed, clock = feed_at()
    feed.on_frame(frame("market_mine"))
    feed.on_frame(frame("market_my_orders"))
    held = currencies.snapshot(feed.view, clock[0] + 60)["market"]
    # A Insígnia de Comandante é moeda do cartão desde 22/12.
    commander = {"id": "insignia-comandante", "name": "Insígnia de Comandante", "qty": 2}
    assert (held["diamonds"], held["gold"], held["items"]) == (0, 0, [commander])
    assert held["listings"] == {"active": 4, "limit": 50} and held["age_s"] == 60
    rows = [(o["kind"], o["name"], o["qty"], o["unit"], o["currency"], o["robot"])
            for o in held["orders"]]  # fmt: skip
    assert rows == [
        ("anuncio", "Essência da Destruição Celestial", 1, 19, "diamante", False),
        ("anuncio", "Essência da Destruição Celestial", 1, 19, "diamante", False),
        ("anuncio", "Insígnia de Comandante", 2, 530_000, "ouro", False),
        ("anuncio", "Louva-a-deus Imperial", 1, 10, "diamante", False),
    ]


def _listing(lid: int, currency: str, quantity: int, total: int, *, kind: str = model.EXCHANGE,
             def_id: str = "cambio:diamante", unit: int = 0,
             status: str = model.ACTIVE) -> model.Listing:  # fmt: skip
    raw: dict[str, Any] = {"id": str(lid), "kind": kind, "status": status, "def_id": def_id,
                           "currency": currency, "quantity": str(quantity), "total": str(total),
                           "unit_price": str(unit), "created_at_ms": "1800000000000",
                           "expires_at_ms": "1800086400000", "mine": True}  # fmt: skip
    return model.listing(raw)


def _request(oid: int, def_id: str, unit: int, quantity: int, remaining: int,
             status: str = model.ORDER_OPEN) -> model.BuyOrder:  # fmt: skip
    return model.buy_order({"id": str(oid), "status": status, "def_id": def_id, "name": "",
                            "currency": model.GOLD, "unit_price": str(unit),
                            "quantity": str(quantity), "remaining": str(remaining),
                            "created_at_ms": "1800000000000",
                            "expires_at_ms": "1800086400000", "mine": True})  # fmt: skip


def test_in_market_holds_the_crystal_the_gold_and_the_stones() -> None:
    gold, diamond = model.GOLD, model.DIAMOND
    view = MarketView(
        mine=(
            _listing(11, gold, 10, 9_599_990),  # venda do robô: 10💎 a 959.999
            _listing(12, gold, 5, 5_000_000),  # venda feita à mão: 5💎 a 1.000.000
            _listing(13, diamond, 7_044_160, 10),  # compra do robô: 10💎 a 704.416
            _listing(
                14, gold, 30, 10_500_000, kind="MARKET_KIND_ITEM", def_id=model.STONE, unit=350_000
            ),
            _listing(15, gold, 10, 9_000_000, status="MARKET_STATUS_SOLD"),
        ),
        mine_at=990.0,
        listing_active=4,
        listing_limit=10,
        my_orders=(
            _request(21, "chave-ogro-tirano", 180_000, 10, 4),
            _request(22, "chave-ogro-tirano", 180_000, 10, 0, status="MARKET_ORDER_STATUS_FILLED"),
        ),
        my_orders_at=995.0,
    )
    owned = currencies.Owned(frozenset({11, 13, 14}), frozenset({21}))
    held = currencies.in_market(view, 1_000.0, owned)
    assert held is not None
    # 💎 nas vendas (10 + 5); ouro na compra de câmbio e no que falta chegar do pedido (4 de 180k).
    assert held["diamonds"] == 15
    assert held["gold"] == 7_044_160 + 4 * 180_000
    assert held["items"] == [{"id": model.STONE, "name": model.STONE_NAME, "qty": 30}]
    rows = [(o["id"], o["kind"], o["name"], o["qty"], o["unit"], o["robot"])
            for o in held["orders"]]  # fmt: skip
    assert rows == [
        (11, "venda", "💎", 10, 959_999, True),
        (12, "venda", "💎", 5, 1_000_000, False),
        (13, "compra", "💎", 10, 704_416, True),
        (14, "anuncio", model.STONE_NAME, 30, 350_000, True),
        (21, "pedido", "Ogro Tirano", 4, 180_000, True),
    ]
    assert held["orders"][-1]["of"] == 10 and held["orders"][-1]["total"] == 720_000
    assert held["listings"] == {"active": 4, "limit": 10} and held["age_s"] == 5
