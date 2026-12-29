"""Ordem de câmbio trocada em parte (o jogo passou a deixar em 28/12): o livro, o motor e o runner.

Números do aviso (`MarketSold`): na venda de 💎, `quantity` são os 💎 e `total` o ouro; na compra, o
contrário. `remaining` é o que ainda está na ordem, na unidade de `quantity`."""

from __future__ import annotations

import sqlite3
from collections.abc import Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from app.market import engine, guard, ui
from app.market import ledger as ledger_mod
from app.market.engine import Action, Kind
from app.market.ledger import Ledger, Lot, LotState, Order, OrderStatus, Trade
from app.market.model import Bought, ExchangeOrder, Sale, Side, Wallet
from app.market.model import listing as listing_of
from app.market.runner import Attempt, _took
from app.market.study import MarketStudy
from tests.market_fixtures import encode
from tests.test_market_runner import World, build, events

UNIT = 800_000
COST = 659_999
GOLD = "MARKET_CURRENCY_GOLD"
DIAMOND = "MARKET_CURRENCY_DIAMOND"


@pytest.fixture
def book(tmp_path: Path) -> Iterator[Ledger]:
    led = Ledger.open(tmp_path / "market.db")
    led.import_initial(at=1.0, working_diamonds=85, mid_unit=684_000)
    yield led
    led.close()


def lot_of(book: Ledger, lot_id: int | None) -> Lot:
    return next(lot for lot in book.lots() if lot.id == lot_id)


def order_of(book: Ledger, ref: int) -> Order:
    order = book.order(ref)
    assert order is not None
    return order


def sale(book: Ledger, ref: int = 1, diamonds: int = 50) -> int:
    """Uma venda do robô a 800 mil, do lote de 50 (custo 659.999). Devolve o lote da ordem."""
    fifty = next(x for x in book.lots() if x.diamonds == 50)
    return book.record_post(ref, "venda", diamonds, diamonds * UNIT, fifty.id, 0, 0, False,
                            at=2.0)  # fmt: skip


def rebuy(book: Ledger, ref: int = 2, unit: int = 700_000) -> int:
    """Uma recompra de 10💎 de um lote vendido a 800 mil. Devolve o lote."""
    lot = sale(book, 1, 10)
    assert book.record_sold(1, 3.0, True) == "venda"
    book.record_post(ref, "compra", 10, 10 * unit, lot, 0, 0, False, at=4.0)
    return lot


def sell_part(book: Ledger, ref: int, diamonds: int, left: int, at: float = 5.0) -> Trade:
    gold = diamonds * UNIT
    return book.record_trade(ref, "", diamonds, GOLD, gold, 0, gold, left, at)


def buy_part(book: Ledger, ref: int, diamonds: int, left: int, unit: int = 700_000,
             at: float = 5.0) -> Trade:  # fmt: skip
    return book.record_trade(ref, "", diamonds * unit, DIAMOND, diamonds, 0, diamonds, left * unit,
                             at)  # fmt: skip


# --- o livro -------------------------------------------------------------------------------------


def test_a_sale_in_parts_stays_open_until_the_parts_add_up(book: Ledger) -> None:
    lot = sale(book)
    assert sell_part(book, 1, 10, left=40) is Trade.PART
    order = book.open_orders()[0]
    assert (order.diamonds, order.gold) == (40, 40 * UNIT)  # o que ainda está à venda
    assert (order.traded_diamonds, order.traded_gold) == (10, 10 * UNIT)
    bound = lot_of(book, lot)
    assert (bound.state, bound.listing_id, bound.diamonds) == (LotState.SELLING, 1, 50)
    assert (bound.open_diamonds, bound.traded, bound.traded_gold) == (40, 10, 10 * UNIT)
    assert book.profit()["cycles"] == 0  # o ciclo só fecha com a ordem

    assert sell_part(book, 1, 40, left=0) is Trade.WHOLE
    assert book.record_sold(1, 6.0, True) == "venda"
    # Fechou como uma ordem vendida de uma vez.
    done = lot_of(book, lot)
    assert (done.state, done.diamonds, done.sale_unit) == (LotState.BUYING, 50, UNIT)
    assert (done.traded, done.listing_id) == (0, None)
    assert book.profit() == {"cycles": 1, "gold": (UNIT - COST) * 50}
    assert book.open_orders() == [] and order_of(book, 1).diamonds == 50
    assert sorted(f["quantity"] for f in book.fills()) == [10, 40]


def test_equal_parts_count_each_one_and_a_repeated_notice_none(book: Ledger) -> None:
    sale(book)
    assert sell_part(book, 1, 5, left=45, at=5.0) is Trade.PART
    assert sell_part(book, 1, 5, left=45, at=5.1) is Trade.SEEN  # o mesmo aviso de novo
    assert sell_part(book, 1, 5, left=40, at=5.2) is Trade.PART  # outra parte, do mesmo tamanho
    assert sell_part(book, 1, 5, left=45, at=900.0) is Trade.SEEN  # o velho, muito depois
    assert order_of(book, 1).diamonds == 40 and len(book.fills()) == 2


def test_the_whole_notice_twice_closes_once(book: Ledger) -> None:
    sale(book)
    assert sell_part(book, 1, 50, left=0) is Trade.WHOLE
    assert book.record_sold(1, 6.0) == "venda"
    assert sell_part(book, 1, 50, left=0) is Trade.SEEN
    assert book.record_sold(1, 7.0) is None and book.profit()["cycles"] == 1


def test_a_sale_that_expires_with_a_part_splits_its_lot(book: Ledger) -> None:
    lot = sale(book)
    sell_part(book, 1, 7, left=43)
    assert book.record_closed(1, 9.0, True)
    rest = lot_of(book, lot)  # o lote da ordem fica com o resto: é nele que a repostagem aponta
    assert (rest.state, rest.diamonds, rest.cost_unit) == (LotState.STOCK, 43, COST)
    (part,) = [x for x in book.lots() if x.state is LotState.BUYING]
    assert (part.diamonds, part.sale_unit, part.cost_unit) == (7, UNIT, COST)
    assert part.listing_id is None and part.origin == f"parte do lote {lot}"
    assert book.profit() == {"cycles": 1, "gold": (UNIT - COST) * 7}
    order = order_of(book, 1)
    assert (order.status, order.diamonds, order.traded_diamonds) == (OrderStatus.CLOSED, 43, 7)
    assert not book.record_closed(1, 10.0, True)  # de novo não divide outra vez
    assert sum(x.diamonds for x in book.lots()) == 85
    # O resto volta a ser vendido no mesmo lote, e a parte é recomprada no dela.
    assert book.record_post(3, "venda", 43, 43 * UNIT, lot, 0, 1, False, at=11.0) == lot
    assert book.record_post(4, "compra", 7, 7 * 700_000, part.id, 0, 1, False, at=11.0) == part.id


def test_a_rebuy_canceled_with_a_part_keeps_the_rest_waiting(book: Ledger) -> None:
    lot = rebuy(book)
    assert buy_part(book, 2, 3, left=7) is Trade.PART
    order = book.open_orders()[0]
    assert (order.diamonds, order.gold, order.traded_diamonds) == (7, 4_900_000, 3)
    assert lot_of(book, lot).open_diamonds == 7
    assert book.record_closed(2, 6.0, True)
    rest = lot_of(book, lot)
    assert (rest.state, rest.diamonds, rest.sale_unit) == (LotState.BUYING, 7, UNIT)
    (part,) = [x for x in book.lots() if x.origin == f"parte do lote {lot}"
               and x.state is LotState.STOCK and x.diamonds == 3]  # fmt: skip
    # Volta ao estoque com o custo dela e o lucro em ouro que ela deixou.
    assert (part.cost_unit, part.credit_gold) == (700_000, 3 * 100_000)
    assert sum(x.diamonds for x in book.lots()) == 85
    # O resto enche depois: o crédito das duas metades é o da recompra inteira.
    book.record_post(5, "compra", 7, 7 * 700_000, lot, 0, 1, False, at=7.0)
    assert buy_part(book, 5, 7, left=0) is Trade.WHOLE and book.record_sold(5, 8.0, True)
    assert sum(x.credit_gold for x in book.lots()) == 10 * 100_000


def test_gold_profit_leaves_no_credit_on_the_part(book: Ledger) -> None:
    rebuy(book)
    buy_part(book, 2, 3, left=7)
    assert book.record_closed(2, 6.0)
    assert sum(x.credit_gold for x in book.lots()) == 0


def test_a_fresh_buy_canceled_with_a_part_becomes_a_stock_lot(book: Ledger) -> None:
    fresh = book.record_post(2, "compra", 10, 7_000_000, None, 0, 1, False, at=4.0)
    buy_part(book, 2, 5, left=5)
    assert book.record_closed(2, 6.0, True)
    assert all(x.id != fresh for x in book.lots())  # o lote sem cristal some, como sempre
    part = lot_of(book, order_of(book, 2).lot_id)
    assert (part.state, part.diamonds, part.cost_unit, part.origin) == (
        LotState.STOCK, 5, 700_000, "compra")  # fmt: skip
    # A repostagem do que faltava aponta para o lote que sumiu: abre outro, sem erro.
    again = book.record_post(3, "compra", 5, 3_500_000, fresh, 0, 1, False, at=7.0)
    assert lot_of(book, again).state is LotState.BUYING


def test_a_profit_buy_spends_only_the_gold_of_its_part(book: Ledger) -> None:
    lot = rebuy(book)
    book.record_sold(2, 5.0, True)  # deixa 1.000.000 de crédito no lote
    assert lot_of(book, lot).credit_gold == 1_000_000
    book.record_post(3, "compra", 5, 1_000_000, None, 0, 1, False, at=6.0,
                     origin=ledger_mod.PROFIT_BUY_ORIGIN)  # fmt: skip
    assert buy_part(book, 3, 2, left=3, unit=200_000) is Trade.PART
    assert lot_of(book, lot).credit_gold == 1_000_000  # aberta, o crédito ainda é dela
    assert book.record_closed(3, 7.0, True)
    assert lot_of(book, lot).credit_gold == 600_000
    part = lot_of(book, order_of(book, 3).lot_id)
    assert (part.diamonds, part.origin) == (2, ledger_mod.PROFIT_BUY_ORIGIN)


def test_a_lost_notice_comes_back_from_what_the_game_shows(book: Ledger) -> None:
    sale(book)
    sell_part(book, 1, 10, left=40)
    # "Minhas vendas": vendido 25 de 50. A parte de 15 não teve aviso.
    assert book.record_progress(1, 25, 25 * UNIT, 6.0, rest=(25, 25 * UNIT)) is Trade.PART
    assert order_of(book, 1).traded_diamonds == 25
    assert book.record_progress(1, 25, 25 * UNIT, 7.0, rest=(25, 25 * UNIT)) is Trade.SEEN
    assert sell_part(book, 1, 15, left=25, at=8.0) is Trade.SEEN  # chegou atrasado: já contada
    assert sell_part(book, 1, 5, left=20, at=9.0) is Trade.PART
    # Lista mais velha que os avisos não desfaz nada.
    assert book.record_progress(1, 25, 25 * UNIT, 10.0, rest=(25, 25 * UNIT)) is Trade.SEEN
    assert (order_of(book, 1).diamonds, order_of(book, 1).gold) == (20, 20 * UNIT)


def test_a_notice_after_a_lost_one_counts_itself_and_the_list_the_other(book: Ledger) -> None:
    sale(book)
    assert sell_part(book, 1, 5, left=30) is Trade.PART  # faltam 30: 15 saíram sem aviso
    assert order_of(book, 1).traded_diamonds == 5
    assert book.record_progress(1, 20, 20 * UNIT, 6.0, rest=(30, 30 * UNIT)) is Trade.PART
    assert order_of(book, 1).traded_diamonds == 20
    assert sum(f["total"] for f in book.fills()) == 20 * UNIT


def test_a_notice_that_does_not_add_up_is_not_booked(book: Ledger) -> None:
    sale(book)
    assert sell_part(book, 1, 10, left=0) is Trade.UNCLEAR  # "acabou" com 40 sem conta
    assert sell_part(book, 1, 30, left=30) is Trade.UNCLEAR  # mais do que a ordem tem
    assert book.fills() == [] and order_of(book, 1).diamonds == 50
    assert book.record_progress(1, 50, 50 * UNIT, 6.0) is Trade.WHOLE  # a lista diz que acabou


def test_a_late_notice_of_a_closed_order_only_counts_if_it_was_counted(book: Ledger) -> None:
    sale(book)
    sell_part(book, 1, 10, left=40)
    book.record_closed(1, 6.0)
    assert sell_part(book, 1, 10, left=40) is Trade.SEEN
    assert sell_part(book, 1, 10, left=30) is Trade.UNCLEAR
    assert len(book.fills()) == 1


def test_the_rest_follows_the_total_the_game_shows(book: Ledger) -> None:
    # "Baixar preço" (28/12) à mão numa ordem do robô: sem isto o cancelamento procuraria a linha
    # pelo preço velho e a recompra teria um teto que a venda não rendeu.
    lot = sale(book)
    sell_part(book, 1, 10, left=40)
    assert book.record_progress(1, 10, 10 * UNIT, 6.0, rest=(40, 40 * 750_000)) is Trade.SEEN
    order = order_of(book, 1)
    assert (order.diamonds, order.gold) == (40, 40 * 750_000)
    # Quantidade que não fecha com a ordem não é preço novo: não mexe.
    book.record_progress(1, 10, 10 * UNIT, 6.5, rest=(30, 30 * UNIT))
    assert order_of(book, 1).gold == 40 * 750_000
    sold = book.record_trade(1, "", 40, GOLD, 40 * 750_000, 0, 40 * 750_000, 0, 7.0)
    assert sold is Trade.WHOLE and book.record_sold(1, 7.0, True)
    assert lot_of(book, lot).sale_unit == (10 * UNIT + 40 * 750_000) // 50


def test_parts_of_an_order_made_by_hand_are_kept_once_each(book: Ledger) -> None:
    assert sell_part(book, 77, 5, left=5) is Trade.PART
    assert sell_part(book, 77, 5, left=5) is Trade.SEEN
    assert sell_part(book, 77, 5, left=0) is Trade.WHOLE
    assert [(f["quantity"], f["robot"]) for f in book.fills()] == [(5, 0), (5, 0)]


def test_a_part_that_came_before_the_order_was_booked_counts(book: Ledger) -> None:
    # O aviso e a confirmação da postagem podem chegar no mesmo quadro.
    assert sell_part(book, 1, 10, left=40) is Trade.PART
    sale(book)
    assert (order_of(book, 1).diamonds, order_of(book, 1).traded_diamonds) == (40, 10)


def test_an_order_in_parts_is_one_fill_for_the_brain(book: Ledger) -> None:
    # Três ordens cheias em 10 min chamam o cérebro (custa dinheiro): três partes de uma, não.
    sale(book)
    for left in (45, 40, 35):
        sell_part(book, 1, 5, left=left, at=float(100 - left))
    assert book.robot_fill_times(0.0) == [65.0]


def test_the_real_profit_counts_the_parts_and_where_they_are(book: Ledger) -> None:
    sale(book)
    sell_part(book, 1, 10, left=40, at=50.0)
    got = book.exchange_result(100.0).to_dict()
    assert got["since"] == 50.0
    assert [(p["diamonds"], p["gold"]) for p in got["periods"]] == [(-10, 10 * UNIT)] * 3
    assert got["waiting"] == {"diamonds": 10, "gold": 10 * UNIT} and got["selling"] == 40
    # Fechar com a parte não muda o que ela trouxe.
    book.record_closed(1, 60.0, True)
    after = book.exchange_result(100.0).to_dict()
    assert after["periods"] == got["periods"] and after["waiting"] == got["waiting"]
    assert after["selling"] == 0


def test_the_profit_of_a_day_counts_each_part_once(book: Ledger) -> None:
    # 45💎 no dia 1 e 5💎 no dia 2: o resultado de 1 dia contava a ordem inteira de novo no fim.
    day = 86_400.0
    sale(book)
    sell_part(book, 1, 45, left=5, at=1 * day)
    assert book.exchange_result(1 * day + 3600).periods[0][1] == -45
    sell_part(book, 1, 5, left=0, at=2 * day)
    book.record_sold(1, 2 * day)
    one, _, ever = book.exchange_result(2 * day + 3600).periods
    assert (one[1], ever[1]) == (-5, -50)
    assert (one[2], ever[2]) == (5 * UNIT, 50 * UNIT)


def test_a_rebuy_part_above_the_sale_spends_the_credit_of_its_lot(tmp_path: Path) -> None:
    # Recomprar 25 + 25 acima da venda deixa o mesmo crédito que recomprar os 50 de uma vez.
    dear, left = UNIT + 20_000, []
    for at_once in (True, False):
        led = Ledger.open(tmp_path / f"{at_once}.db")
        led.import_initial(at=1.0, working_diamonds=85, mid_unit=684_000)
        lot = sale(led)
        led.record_sold(1, 2.0)
        led._conn.execute("UPDATE lots SET credit_gold = 2000000 WHERE id = ?", (lot,))
        led.record_post(2, "compra", 50, 50 * dear, lot, 0, 0, False, 3.0)
        if at_once:
            led.record_sold(2, 4.0, True)
        else:
            buy_part(led, 2, 25, left=25, unit=dear)
            led.record_closed(2, 4.0, True)
            led.record_post(3, "compra", 25, 25 * dear, lot, 0, 0, False, 5.0)
            led.record_sold(3, 6.0, True)
        left.append(sum(x.credit_gold for x in led.lots()))
        led.close()
    assert left == [1_000_000, 1_000_000]


def test_a_small_rest_never_takes_the_place_of_a_big_buy(book: Ledger) -> None:
    # As 10 vagas de compra cheias (nove recompras de 10💎 e uma compra nova de 50) e 1💎 vendido
    # esperando a recompra: ele espera uma vaga, em vez de derrubar a compra de 50.
    sale(book, ref=1, diamonds=10)
    sell_part(book, 1, 1, left=9)
    book.record_closed(1, 6.0)
    book.record_post(40, "compra", 50, 50 * 650_001, None, 0, 0, False, 1.0)
    snap = snap_of(book, gold=5_000_000)
    big = next(o for o in snap.robot_orders if o.side is Side.BID)
    others = [replace(big, listing_id=100 + n, lot_id=200 + n, diamonds=10, gold=10 * (640_002 + n))
              for n in range(engine.MAX_PER_SIDE - 1)]  # fmt: skip
    lots = [Lot(200 + n, 10, LotState.BUYING, 660_000, 790_000, "x", 100 + n, None, 0, 0)
            for n in range(engine.MAX_PER_SIDE - 1)]  # fmt: skip
    full = replace(snap, robot_orders=(*snap.robot_orders, *others), lots=(*snap.lots, *lots))
    assert [x.diamonds for x in snap.lots if x.sale_unit is not None] == [1]
    assert not [a for a in engine.plan(full).actions if a.listing_id == 40 or a.diamonds == 1]


def test_the_real_profit_of_a_rebuy_in_parts(book: Ledger) -> None:
    rebuy(book)
    buy_part(book, 2, 3, left=7, at=50.0)
    book.record_post(3, "compra", 10, 7_000_000, None, 0, 1, False, at=51.0)
    buy_part(book, 3, 4, left=6, at=52.0)
    got = book.exchange_result(100.0).to_dict()
    assert (got["periods"][2]["diamonds"], got["periods"][2]["gold"]) == (-3, 8_000_000 - 4_900_000)
    assert got["waiting"] == {"diamonds": 7, "gold": 7 * UNIT}
    assert got["buying"] == {"diamonds": 6, "gold": 6 * 700_000}


def test_the_previous_keeper_still_opens_and_writes_the_file(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    led = Ledger.open(path)
    led.import_initial(at=1.0, working_diamonds=85, mid_unit=684_000)
    sale(led)
    sell_part(led, 1, 10, left=40)
    assert led.meta("schema_version") == "2"  # acima disso o keeper anterior recusa o arquivo
    led.close()
    # O INSERT do keeper anterior, sem a coluna nova; a venda dele vale como a ordem inteira.
    raw = sqlite3.connect(path)
    raw.execute(
        "INSERT INTO fills (listing_id, kind, def_id, quantity, currency, total, fee, net, robot, "
        "at) VALUES (9, 'MARKET_KIND_EXCHANGE', '', 10, ?, 1, 0, 1, 1, 9.0)", (GOLD,)
    )  # fmt: skip
    raw.commit()
    raw.close()
    led = Ledger.open(path)
    assert not led.record_fill(9, "MARKET_KIND_EXCHANGE", "", 10, GOLD, 1, 0, 1, 9.0)
    assert order_of(led, 1).diamonds == 40
    led.close()


def test_a_file_from_before_the_parts_gains_the_column(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    led = Ledger.open(path)
    led.import_initial(at=1.0, working_diamonds=85, mid_unit=684_000)
    sale(led)
    led.close()
    raw = sqlite3.connect(path)
    raw.execute("ALTER TABLE fills DROP COLUMN remaining")
    raw.close()
    led = Ledger.open(path)
    assert order_of(led, 1).diamonds == 50
    assert sell_part(led, 1, 10, left=40) is Trade.PART
    led.close()


# --- o motor e a trava ---------------------------------------------------------------------------

NOW = 1_800_000_000.0
MARKET = (
    ("nalla", Side.ASK, 10, 718_000), ("kyfer", Side.ASK, 5, 720_000),
    ("dreiqq", Side.ASK, 100, 800_000), ("torazinho", Side.BID, 30, 650_000),
    ("sue", Side.BID, 10, 640_000),
)  # fmt: skip


def rivals() -> list[ExchangeOrder]:
    return [ExchangeOrder(9_000 + i, side, n, n * unit, seller, False, "MARKET_STATUS_ACTIVE", 0, 0)
            for i, (seller, side, n, unit) in enumerate(MARKET)]  # fmt: skip


def snap_of(
    book: Ledger, diamonds: int = 40, gold: int = 0, market: list[ExchangeOrder] | None = None
) -> engine.Snapshot:
    """O retrato que o runner monta do livro: as ordens com o que ainda está no jogo."""
    robot = tuple(
        engine.RobotOrder(x.listing_id, Side(x.side), x.diamonds, x.gold, x.lot_id, x.expires_ms,
                          x.created_ms)
        for x in book.open_orders()
    )  # fmt: skip
    return engine.Snapshot(
        now=NOW, wallet=Wallet(gold, diamonds), base=engine.Base(0, 0),
        book=tuple(rivals() if market is None else market), lots=tuple(book.lots()),
        robot_orders=robot, listing_headroom=40,
    )  # fmt: skip


def moves(snap: engine.Snapshot, ref: int) -> list[Action]:
    """O que o motor quer com a ordem `ref`, depois da trava (que não pode recusar nada dela)."""
    allowed, refused = guard.check(engine.plan(snap), snap)
    mine = [r for r in refused if ref in (r.action.listing_id, r.action.after)]
    assert mine == []
    return [a for a in allowed if ref in (a.listing_id, a.after)]


def test_the_gold_of_a_sold_part_waits_for_its_rebuy(book: Ledger) -> None:
    sale(book)
    before = engine.plan(snap_of(book, gold=9_000_000))
    assert any(a.side is Side.BID and a.reason == "comprar com ouro de giro"
               for a in before.actions)  # fmt: skip
    sell_part(book, 1, 10, left=40)  # 8.000.000 desse ouro são da recompra desta parte
    after = engine.plan(snap_of(book, gold=9_000_000))
    assert not [a for a in after.actions if a.side is Side.BID]
    assert "ouro guardado para as recompras que esperam (8.000.000)" in after.notes
    assert engine.reserved_gold(book.lots()) == 8_000_000


def test_a_rebuy_in_parts_is_reposted_for_what_is_left(book: Ledger) -> None:
    lot = rebuy(book, unit=600_000)  # abaixo do topo (650.000): sobe
    buy_part(book, 2, 3, left=7, unit=600_000)
    cancel, post = moves(snap_of(book, diamonds=1, gold=400_000), 2)
    assert (cancel.kind, cancel.diamonds, cancel.unit) == (Kind.CANCEL, 7, 600_000)
    assert (post.kind, post.diamonds, post.lot_id) == (Kind.POST, 7, lot)
    # E o livro aceita as duas coisas nessa ordem.
    book.record_closed(2, 6.0, True)
    assert book.record_post(3, "compra", 7, post.gold, lot, 0, 1, False, at=7.0) == lot


@pytest.mark.parametrize(("left", "size"), [(15, 15), (7, None), (3, None)])
def test_what_is_left_of_a_sale_keeps_the_sizes_of_the_robot(
    book: Ledger, left: int, size: int | None
) -> None:
    lot = sale(book)  # a 800 mil: fora da página 1 com dez vendas mais baratas
    sell_part(book, 1, 50 - left, left=left)
    cheap = [ExchangeOrder(8_000 + i, Side.ASK, 10, 10 * (718_000 + i), f"v{i}", False,
                           "MARKET_STATUS_ACTIVE", 0, 0) for i in range(12)]  # fmt: skip
    got = moves(snap_of(book, market=[*rivals(), *cheap]), 1)
    assert got[0].kind is Kind.CANCEL and got[0].diamonds == left
    # 15 é tamanho do robô: reposta. 7 e 3 não: só saem, e o resto volta ao estoque.
    assert [a.diamonds for a in got[1:]] == ([] if size is None else [size])
    book.record_closed(1, 6.0, True)
    assert (lot_of(book, lot).state, lot_of(book, lot).diamonds) == (LotState.STOCK, left)


def test_an_odd_rest_about_to_expire_is_left_to_expire(book: Ledger) -> None:
    fifty = next(x for x in book.lots() if x.diamonds == 50)
    soon = int((NOW + 600) * 1000)
    book.record_post(1, "venda", 10, 10 * UNIT, fifty.id, 0, soon, False, at=2.0)
    assert [a.kind for a in moves(snap_of(book), 1)] == [Kind.CANCEL, Kind.POST]
    sell_part(book, 1, 3, left=7)
    assert moves(snap_of(book), 1) == []


def test_an_odd_rest_of_a_fresh_buy_leaves_and_its_part_stays(book: Ledger) -> None:
    book.record_post(2, "compra", 10, 7_100_000, None, 0, 0, False, at=4.0)
    buy_part(book, 2, 4, left=6, unit=710_000)  # 60 mil acima do topo: cara
    (cancel,) = moves(snap_of(book), 2)
    assert cancel.kind is Kind.CANCEL and "resto de ordem trocada em parte" in cancel.reason
    book.record_closed(2, 6.0, True)
    part = lot_of(book, order_of(book, 2).lot_id)
    assert (part.state, part.diamonds, part.cost_unit) == (LotState.STOCK, 4, 710_000)


def test_a_fresh_buy_is_reposted_in_a_lot_of_its_own(book: Ledger) -> None:
    # Duas compras novas reposicionadas na mesma olhada (bancada, 29/12): canceladas, os lotes delas
    # somem e o número volta a ser usado, pela primeira repostagem ou pela parte de outra ordem.
    for ref, size in ((2, 15), (3, 10)):
        book.record_post(ref, "compra", size, size * 600_000, None, 0, 0, False, at=4.0)
    snap = snap_of(book, diamonds=2, gold=2_000_000)
    reposts = [a for ref in (2, 3) for a in moves(snap, ref) if a.kind is Kind.POST]
    assert [(a.diamonds, a.lot_id) for a in reposts] == [(15, None), (10, None)]
    for ref in (2, 3):
        book.record_closed(ref, 5.0, True)
    for ref, a in zip((5, 4), reversed(reposts), strict=True):
        book.record_post(ref, "compra", a.diamonds, a.gold, a.lot_id, 0, 0, False, at=6.0)
    assert {o.listing_id for o in book.open_orders()} == {4, 5}


def test_odd_lots_go_out_joined_in_a_normal_size(book: Ledger) -> None:
    # Sobras de 7 e 3💎 no estoque: a venda de 10 junta as duas.
    lot = sale(book)
    sell_part(book, 1, 43, left=7)
    book.record_closed(1, 6.0, True)
    ten = next(x for x in book.lots() if x.diamonds == 10)
    book.record_post(3, "venda", 10, 10 * UNIT, ten.id, 0, 1, False, at=7.0)
    sell_part(book, 3, 7, left=3)
    book.record_closed(3, 8.0, True)
    odd = [x for x in book.lots() if x.state is LotState.STOCK and x.diamonds in (7, 3)]
    assert sorted(x.diamonds for x in odd) == [3, 7]
    flat = engine.Trend(0.0, 0)  # sem segurar cristal na alta
    only = replace(snap_of(book, diamonds=11), lots=tuple(odd), trend=flat)
    allowed, refused = guard.check(engine.plan(only), only)
    (post,) = [a for a in allowed if a.side is Side.ASK]
    assert refused == [] and post.diamonds == 10 and dict(post.parts) == {lot: 7, ten.id: 3}
    joined = book.record_post(4, "venda", 10, post.gold, post.lot_id, 0, 1, False, at=9.0,
                              parts=post.parts)  # fmt: skip
    assert lot_of(book, joined).diamonds == 10 and lot_of(book, joined).open_diamonds == 10
    assert sum(x.diamonds for x in book.lots()) == 85


def test_a_crumb_completes_the_next_sale_only_with_profit(book: Ledger) -> None:
    # 3💎 não saem sozinhos e, com lote inteiro para vender, ficavam para sempre no estoque.
    sale(book)
    sell_part(book, 1, 47, left=3)
    book.record_closed(1, 6.0, True)
    crumb = next(x for x in book.lots() if x.diamonds == 3)
    flat = engine.Trend(0.0, 0)
    snap = replace(snap_of(book, diamonds=12), trend=flat)
    (post,) = [a for a in guard.check(engine.plan(snap), snap)[0] if a.side is Side.ASK]
    assert post.diamonds == 10 and post.parts[0] == (crumb.id, 3)
    # Acima do mercado ela fica, e a venda sai como sairia sem ela.
    dear = tuple(replace(x, cost_unit=900_000) if x.id == crumb.id else x for x in snap.lots)
    snap = replace(snap, lots=dear)
    (post,) = [a for a in guard.check(engine.plan(snap), snap)[0] if a.side is Side.ASK]
    assert post.diamonds == 10 and crumb.id not in dict(post.parts) and post.lot_id != crumb.id


def test_the_open_profit_buy_still_owes_the_gold_of_its_part(book: Ledger) -> None:
    rebuy(book)
    book.record_sold(2, 5.0, True)
    book.record_post(3, "compra", 5, 1_000_000, None, 0, 1, False, at=6.0,
                     origin=ledger_mod.PROFIT_BUY_ORIGIN)  # fmt: skip
    buy_part(book, 3, 2, left=3, unit=200_000)
    snap = snap_of(book)
    # O crédito só sai dos lotes quando ela acabar: até lá, o ouro dela toda está comprometido.
    assert engine.profit_engaged(snap.lots, snap.robot_orders) == 1_000_000


# --- o runner ------------------------------------------------------------------------------------


@pytest.fixture
def world(tmp_path: Path) -> Iterator[World]:
    w = build(tmp_path)
    w.ledger.import_initial(at=1.0, working_diamonds=223, mid_unit=684_000)
    yield w
    w.ledger.close()


REF = 700_100


def listing(
    w: World, diamonds: int, gold: int, sold: int = 0, status: str = "ACTIVE", ref: int = REF,
    buying: bool = False,
) -> dict[str, Any]:  # fmt: skip
    """A ordem em "Minhas vendas": `diamonds` e `gold` são o resto; `sold`, os 💎 que já saíram."""
    unit = gold // diamonds
    rest, asked, gone, got = (
        (gold, diamonds, sold * unit, sold) if buying else (diamonds, gold, sold, sold * unit)
    )
    now = int(w.clock.now * 1000)
    return {
        "id": str(ref), "kind": "MARKET_KIND_EXCHANGE", "mine": True,
        "status": f"MARKET_STATUS_{status}", "currency": DIAMOND if buying else GOLD,
        "quantity": str(rest), "total": str(asked), "sold_quantity": str(gone),
        "sold_total": str(got), "sold_net": str(got), "created_at_ms": str(now),
        "expires_at_ms": str(now + 86_400_000),
    }  # fmt: skip


def posted(w: World, diamonds: int = 50, ref: int = REF) -> int:
    """Uma venda do robô a 800 mil, no livro e na lista do jogo. Devolve o lote dela."""
    fifty = next(x for x in w.ledger.lots() if x.diamonds >= 50)
    now = int(w.clock.now * 1000)
    lot = w.ledger.record_post(ref, "venda", diamonds, diamonds * UNIT, fifty.id, now,
                               now + 86_400_000, False, at=w.clock.now)  # fmt: skip
    w.browser.extra_mine = [listing(w, diamonds, diamonds * UNIT, ref=ref)]
    return lot


def notice(w: World, diamonds: int, left: int, ref: int = REF) -> None:
    """O `MarketSold` de uma parte da venda."""
    gold = str(diamonds * UNIT)
    w.feed.on_frame(encode({"market_push": {"sold": {
        "listing_id": str(ref), "kind": "MARKET_KIND_EXCHANGE", "quantity": str(diamonds),
        "currency": GOLD, "total": gold, "net": gold, "remaining": str(left),
    }}}))  # fmt: skip


def told(w: World, ref: int = REF) -> list[str]:
    return [m for m in events(w) if str(ref) in m]


async def reconcile(w: World) -> None:
    w.browser.send_mine()
    await w.runner._reconcile()


async def test_the_panel_and_the_wallet_show_what_is_still_open(world: World) -> None:
    lot = posted(world)
    notice(world, 10, left=40)
    world.browser.extra_mine = [listing(world, 40, 40 * UNIT, sold=10)]
    await world.runner.tick()
    assert told(world) == [f"Mercado: ordem {REF} do robô vendeu 10💎 por 8.000.000 (faltam 40💎)"]
    report = world.runner.ledger_report()
    order = next(o for o in report["orders"] if o["listing_id"] == REF)
    assert (order["diamonds"], order["unit"]) == (40, UNIT)
    shown = next(x for x in report["lots"] if x["id"] == lot)
    assert (shown["diamonds"], shown["traded"], shown["state"]) == (40, 10, "vendendo")
    assert world.ledger.wallet_points(0.0)[-1].ask_diamonds == 40
    assert world.runner.state.interval_s == 120  # vendeu: olha de novo em 2 min, como sempre


async def test_parts_that_add_up_close_the_order(world: World) -> None:
    lot = posted(world, 10)
    notice(world, 4, left=6)
    notice(world, 4, left=6)  # repetido
    notice(world, 6, left=0)
    await world.runner._consume_events()
    done = lot_of(world.ledger, lot)
    assert (done.state, done.diamonds, done.sale_unit) == (LotState.BUYING, 10, UNIT)
    assert world.ledger.profit()["cycles"] == 1
    assert told(world)[0] == f"Mercado: ordem {REF} do robô vendeu"


async def test_a_part_without_its_notice_comes_from_the_list(world: World) -> None:
    posted(world)
    world.browser.extra_mine = [listing(world, 43, 43 * UNIT, sold=7)]
    await reconcile(world)
    await reconcile(world)  # a mesma lista de novo não conta outra vez
    order = order_of(world.ledger, REF)
    assert (order.diamonds, order.traded_diamonds, order.traded_gold) == (43, 7, 7 * UNIT)
    (line,) = told(world)
    assert "vendeu 7💎 por 5.600.000 (faltam 43💎), sem o aviso" in line
    notice(world, 7, left=43)  # o aviso chega depois
    await world.runner._consume_events()
    assert order_of(world.ledger, REF).traded_diamonds == 7


async def test_a_rebuy_part_without_its_notice_comes_from_the_list(world: World) -> None:
    lot = posted(world, 10)
    world.ledger.record_sold(REF, 3.0, True)
    world.ledger.record_post(800_001, "compra", 10, 7_000_000, lot, 0, 0, False, at=4.0)
    row = listing(world, 7, 4_900_000, sold=3, ref=800_001, buying=True)
    world.browser.extra_mine = [row]
    await reconcile(world)
    order = order_of(world.ledger, 800_001)
    assert (order.diamonds, order.gold, order.traded_diamonds) == (7, 4_900_000, 3)
    row["status"] = "MARKET_STATUS_CANCELED"
    await reconcile(world)
    assert lot_of(world.ledger, lot).diamonds == 7
    assert any("foi cancelada depois que comprou 3💎 (sobraram 7💎)" in m
               for m in told(world, 800_001))  # fmt: skip


async def test_an_expired_order_closes_with_the_part_the_list_shows(world: World) -> None:
    lot = posted(world)
    world.browser.extra_mine = [listing(world, 38, 38 * UNIT, sold=12, status="EXPIRED")]
    await reconcile(world)
    assert (lot_of(world.ledger, lot).state, lot_of(world.ledger, lot).diamonds) == (
        LotState.STOCK, 38)  # fmt: skip
    waiting = [x for x in world.ledger.lots() if x.state is LotState.BUYING]
    assert [(x.diamonds, x.sale_unit) for x in waiting] == [(12, UNIT)]
    assert "venceu depois que vendeu 12💎 (sobraram 38💎)" in told(world)[0]


async def test_a_notice_that_does_not_add_up_waits_for_the_list(world: World) -> None:
    lot = posted(world)
    notice(world, 20, left=0)  # acabou, mas 30 saíram sem aviso
    await world.runner._consume_events()
    assert lot_of(world.ledger, lot).state is LotState.SELLING
    assert "não fecha com o livro" in told(world)[0]
    # Vendida até o fim, o jogo mostra só o que saiu: `quantity` pode vir zerado.
    row = listing(world, 50, 50 * UNIT, status="SOLD")
    row |= {"quantity": "0", "total": "0", "sold_quantity": "50", "sold_total": str(50 * UNIT)}
    world.browser.extra_mine = [row]
    await reconcile(world)
    done = lot_of(world.ledger, lot)
    assert (done.state, done.diamonds, done.sale_unit) == (LotState.BUYING, 50, UNIT)


async def test_an_order_made_by_hand_in_parts_is_not_the_robots(world: World) -> None:
    notice(world, 5, left=5, ref=555_001)
    await world.runner._consume_events()
    assert told(world, 555_001) == [] and world.ledger.fills()[0]["robot"] == 0


def cancel_and_repost(w: World, lot: int, size: int) -> list[Action]:
    return [
        Action(Kind.CANCEL, Side.ASK, size, UNIT, "t", lot_id=lot, listing_id=REF),
        Action(Kind.POST, Side.ASK, size, 790_000, "t", lot_id=lot, after=REF),
    ]


def open_by_id(w: World) -> dict[int, Order]:
    return {o.listing_id: o for o in w.ledger.open_orders()}


async def test_the_cancel_looks_for_the_rest_and_reposts_it(world: World) -> None:
    lot = posted(world)
    notice(world, 40, left=10)
    world.browser.extra_mine = [listing(world, 10, 10 * UNIT, sold=40)]
    await reconcile(world)
    world.browser.cancel_emits = [REF]
    await world.runner._execute(cancel_and_repost(world, lot, 10), open_by_id(world))
    # A tela mostra o que resta: é por ele que a linha é achada.
    assert "cancel:10 Diamante:1" in world.browser.calls
    assert "post:Diamante:10:7900000:790.000" in world.browser.calls
    assert (lot_of(world.ledger, lot).state, lot_of(world.ledger, lot).diamonds) == (
        LotState.SELLING, 10)  # fmt: skip
    assert [x.diamonds for x in world.ledger.lots() if x.state is LotState.BUYING] == [40]


@pytest.mark.parametrize("warned", [True, False])
async def test_a_part_traded_while_the_order_is_canceled(world: World, warned: bool) -> None:
    lot = posted(world)
    planned = open_by_id(world)
    world.browser.cancel_emits = [REF]
    original = world.browser.evaluate

    async def raced(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == ui.CANCEL_EXCHANGE_JS:  # 20💎 saem com o confirm na tela
            if warned:
                notice(world, 20, left=30)
            world.browser.extra_mine = [listing(world, 30, 30 * UNIT, sold=20)]
        return await original(script, arg, wait_s)

    world.browser.evaluate = raced  # type: ignore[method-assign]
    await world.runner._execute(cancel_and_repost(world, lot, 50), planned)
    # Não reposta 50💎 (só sobraram 30): replaneja na próxima olhada.
    assert not [c for c in world.browser.calls if c.startswith("post:")]
    assert (lot_of(world.ledger, lot).state, lot_of(world.ledger, lot).diamonds) == (
        LotState.STOCK, 30)  # fmt: skip
    assert [x.diamonds for x in world.ledger.lots() if x.state is LotState.BUYING] == [20]
    assert any("cancelada depois que vendeu 20💎 (sobraram 30💎)" in m for m in told(world))
    assert world.runner._flags.flags.market  # o livro não recusou nada


async def test_a_cancel_without_the_new_list_stays_open_in_the_book(world: World) -> None:
    # Sem a lista de depois do cancelamento não se sabe quanto ela já tinha trocado.
    lot = posted(world)
    await reconcile(world)
    world.browser.cancel_emits = [REF]
    world.browser.send_mine = lambda: None  # type: ignore[method-assign]
    await world.runner._execute(cancel_and_repost(world, lot, 50), open_by_id(world))
    assert "tab:mine" in world.browser.calls  # pediu de novo antes de desistir
    assert not [c for c in world.browser.calls if c.startswith("post:")]
    assert REF in open_by_id(world) and lot_of(world.ledger, lot).state is LotState.SELLING
    del world.browser.send_mine
    world.browser.extra_mine = [listing(world, 45, 45 * UNIT, sold=5, status="CANCELED")]
    await reconcile(world)
    assert lot_of(world.ledger, lot).diamonds == 45 and REF not in open_by_id(world)


def two_moves(w: World) -> tuple[list[Action], dict[int, Order]]:
    """Duas vendas do robô para mover na mesma olhada: a de 50💎 (REF) e a de 10💎 (REF + 1)."""
    big = posted(w)
    ten = next(x for x in w.ledger.lots() if x.diamonds == 10 and x.state is LotState.STOCK)
    small = w.ledger.record_post(REF + 1, "venda", 10, 10 * UNIT, ten.id, 0, 0, False, 1.0)
    w.browser.extra_mine = [listing(w, 50, 50 * UNIT), listing(w, 10, 10 * UNIT, ref=REF + 1)]
    return [
        Action(Kind.CANCEL, Side.ASK, 50, UNIT, "t", lot_id=big, listing_id=REF),
        Action(Kind.CANCEL, Side.ASK, 10, UNIT, "t", lot_id=small, listing_id=REF + 1),
        Action(Kind.POST, Side.ASK, 50, 790_000, "t", lot_id=big, after=REF),
        Action(Kind.POST, Side.ASK, 10, 790_000, "t", lot_id=small, after=REF + 1),
    ], open_by_id(w)


async def test_one_cancel_without_the_list_does_not_hold_the_other_repost(world: World) -> None:
    # 29/12: a lista que não veio depois do 2º cancelamento deixava as duas ordens, já canceladas,
    # fora do mercado por até 15 min.
    actions, planned = two_moves(world)
    await reconcile(world)
    world.browser.cancel_emits = [REF, REF + 1]
    send, sent = world.browser.send_mine, []

    def once() -> None:
        sent.append(1)
        if len(sent) == 1:
            send()

    world.browser.send_mine = once  # type: ignore[method-assign]
    world.runner._activity = False
    await world.runner._execute(actions, planned)
    done = [c for c in world.browser.calls if c.startswith("post:")]
    assert done == ["post:Diamante:50:39500000:790.000"]  # a confirmada volta; a outra espera
    assert REF + 1 in open_by_id(world) and world.runner._activity  # olha de novo em 2 min


async def test_a_refused_post_is_not_waited_for_nor_adopted(world: World) -> None:
    # 29/12: a recusa por escrito virava "postei e o jogo não confirmou", e por 10 min o robô
    # adotava como dele uma ordem igual que o dono postasse.
    fifty = next(x for x in world.ledger.lots() if x.diamonds == 50)
    post = Action(Kind.POST, Side.ASK, 50, UNIT, "t", lot_id=fifty.id)
    other = Action(Kind.POST, Side.BID, 5, 700_000, "t")
    refusal = {"ok": False, "why": "recusado", "detail": ["Este anúncio só pode ser inteiro."]}
    world.browser.post_replies = [refusal]
    await world.runner._execute([post, other], {})
    assert world.runner._uncertain == []
    assert any(c.startswith("post:Ouro:3500000:5") for c in world.browser.calls)  # segue o resto
    world.browser.extra_mine = [listing(world, 50, 50 * UNIT, ref=REF + 7)]
    await reconcile(world)
    await world.runner._adopt()
    assert world.ledger.order(REF + 7) is None
    # "Calma": insistir não passa; para e volta em 2 min.
    world.browser.calls.clear()
    world.runner._activity = False
    world.browser.post_replies = [{**refusal, "detail": ["Calma — muitos anúncios seguidos."]}]
    await world.runner._execute([post, other], {})
    assert len([c for c in world.browser.calls if c.startswith("post:")]) == 1
    assert world.runner._activity and world.runner._uncertain == []


async def test_the_owners_equal_order_is_never_canceled_in_the_robots_place(world: World) -> None:
    # A do robô (50💎) acabou de vender e o dono tem uma criada com 50💎 ao mesmo preço, com 20
    # ainda à venda: na tela sobra uma linha só, e ela não é do robô.
    lot = posted(world)
    planned = open_by_id(world)
    world.browser.extra_mine = [listing(world, 20, 20 * UNIT, sold=30, ref=REF + 7)]
    await reconcile(world)
    await world.runner._execute(cancel_and_repost(world, lot, 50), planned)
    assert not [c for c in world.browser.calls if c.startswith(("cancel:", "post:"))]
    assert any("havia mais de um anúncio igual" in m for m in told(world))


async def test_an_order_closed_in_the_book_and_alive_in_the_game_is_told_once(world: World) -> None:
    # Uma parte lida como a ordem inteira pelo keeper anterior: o livro a deu por vendida e ela
    # segue no jogo. Ninguém mostrava isso.
    posted(world)
    world.ledger.record_sold(REF, 5.0)  # antes da lista de agora
    world.browser.extra_mine = [listing(world, 47, 47 * UNIT, sold=3)]
    await reconcile(world)
    await reconcile(world)
    said = [m for m in told(world) if "fechada no livro e segue ativa" in m]
    assert len(said) == 1
    assert [x["id"] for x in world.runner.state.untracked].count(REF) == 1


@pytest.mark.parametrize("case", ["cancelamento", "recusa", "sem resposta"])
async def test_an_order_left_without_its_new_one_is_looked_at_soon(world: World, case: str) -> None:
    # Cancelou e a ordem nova não saiu: sem isto o ritmo seguia dobrando, com ela fora do mercado
    # por até 15 min.
    actions, planned = two_moves(world)
    await reconcile(world)
    world.browser.cancel_emits = [REF] if case == "cancelamento" else [REF, REF + 1]
    if case == "recusa":
        world.browser.post_replies = [{"ok": False, "why": "cotacao", "detail": ["x"]}] * 2
    world.browser.confirm_posts = case != "sem resposta"
    world.runner._activity = False
    await world.runner._execute(actions, planned)
    assert world.runner._activity
    # E a olhada em que tudo saiu continua no ritmo dela.
    world.runner._activity, world.browser.confirm_posts = False, True
    await world.runner._execute([], {})
    assert not world.runner._activity


async def test_an_unconfirmed_post_that_sold_whole_is_adopted(world: World) -> None:
    # Só a ativa era adotada: a recompra que encheu antes da olhada seguinte ficava fora do livro, e
    # o robô comprava o mesmo lote de novo.
    lot = posted(world, 10)
    world.ledger.record_sold(REF, world.clock.now, True)
    world.runner._uncertain = [
        Attempt(Side.BID, 10, 7_000_000, lot, False, world.clock.now)
    ]  # fmt: skip
    row = listing(world, 10, 7_000_000, ref=REF + 5, buying=True)
    row |= {"status": "MARKET_STATUS_SOLD", "quantity": "7000000", "total": "10",
            "sold_quantity": "7000000", "sold_total": "10"}  # fmt: skip
    world.browser.extra_mine = [row]
    world.browser.send_mine()
    await world.runner._adopt()
    await world.runner._reconcile()
    assert order_of(world.ledger, REF + 5).status is OrderStatus.SOLD
    assert (lot_of(world.ledger, lot).state, lot_of(world.ledger, lot).diamonds) == (
        LotState.STOCK, 10)  # fmt: skip
    assert world.runner._uncertain == []


@pytest.mark.parametrize("warned", [True, False])
async def test_a_price_lowered_by_hand_counts_even_if_it_sold_at_once(
    world: World, warned: bool
) -> None:
    # O dono baixou de 800 para 700 mil e ela vendeu antes da olhada: com o preço velho, a recompra
    # podia pagar até 799.999 pelo que rendeu 700.000.
    lot = posted(world)
    await reconcile(world)
    if warned:
        gold = str(50 * 700_000)
        world.feed.on_frame(encode({"market_push": {"sold": {
            "listing_id": str(REF), "kind": "MARKET_KIND_EXCHANGE", "quantity": "50",
            "currency": GOLD, "total": gold, "net": gold, "remaining": "0"}}}))  # fmt: skip
        await world.runner._consume_events()
    else:
        world.browser.extra_mine = [listing(world, 50, 50 * 700_000, status="SOLD")]
        await reconcile(world)
    assert (lot_of(world.ledger, lot).state, lot_of(world.ledger, lot).sale_unit) == (
        LotState.BUYING, 700_000)  # fmt: skip
    assert world.ledger.exchange_result(world.clock.now).periods[-1][1:] == (-50, 35_000_000)


async def test_an_order_that_sold_after_the_list_is_not_called_lost(world: World) -> None:
    # "Minhas vendas" chegou, e a ordem vendeu antes de o livro conferir: a lista velha não vale.
    posted(world)
    world.browser.extra_mine = [listing(world, 50, 50 * UNIT)]
    world.browser.send_mine()
    world.clock.now += 2
    notice(world, 50, left=0)
    await world.runner._reconcile()
    assert order_of(world.ledger, REF).status is OrderStatus.SOLD
    assert not [m for m in told(world) if "segue ativa" in m]
    assert world.runner.state.untracked == []


def history_part(sid: int, diamonds: int, at: float) -> Sale:
    gold = diamonds * UNIT
    return Sale(sid, REF, "MARKET_KIND_EXCHANGE", "", GOLD, diamonds, UNIT, gold, 0, gold,
                int(at * 1000), "", "", 0)  # fmt: skip


async def vanish(w: World, tmp_path: Path, sales: list[Sale]) -> None:
    """A ordem some de "Minhas vendas" e do book, com `sales` no Histórico; duas olhadas."""
    study = MarketStudy.open(tmp_path / "study.db")
    w.runner._study = study
    w.browser.extra_mine, w.browser.count_active = [], True
    try:
        for _ in range(3):
            w.clock.now += 121
            await w.browser.evaluate(ui.SHOW_TAB_JS, {"name": ui.TAB_EXCHANGE})
            study.record_tape(w.clock.now, sales)
            w.runner._tape_at = w.clock.now
            await reconcile(w)
    finally:
        study.close()


async def test_a_vanished_order_with_a_part_keeps_only_the_part_as_sold(
    world: World, tmp_path: Path
) -> None:
    # 28/12: uma parte no Histórico não prova que a ordem toda vendeu.
    lot = posted(world)
    notice(world, 10, left=40)
    now = world.clock.now
    # O aviso da de 10 chegou; o da de 5 não, e só o Histórico a tem.
    await vanish(world, tmp_path, [history_part(1, 10, now), history_part(2, 5, now)])
    order = order_of(world.ledger, REF)
    assert (order.status, order.traded_diamonds) == (OrderStatus.CLOSED, 15)
    assert (lot_of(world.ledger, lot).state, lot_of(world.ledger, lot).diamonds) == (
        LotState.STOCK, 35)  # fmt: skip
    assert [x.diamonds for x in world.ledger.lots() if x.state is LotState.BUYING] == [15]
    assert any("fechei no livro depois que vendeu 15💎 (sobraram 35💎)" in m for m in told(world))


async def test_a_vanished_order_whose_parts_add_up_was_sold(world: World, tmp_path: Path) -> None:
    lot = posted(world)
    now = world.clock.now
    await vanish(world, tmp_path, [history_part(1, 10, now), history_part(2, 40, now)])
    assert order_of(world.ledger, REF).status is OrderStatus.SOLD
    assert (lot_of(world.ledger, lot).state, lot_of(world.ledger, lot).diamonds) == (
        LotState.BUYING, 50)  # fmt: skip


async def test_a_vanished_sale_counts_the_total_the_history_shows(
    world: World, tmp_path: Path
) -> None:
    # O dono baixou de 800 para 700 mil com o keeper fora do ar, e ela vendeu: só o Histórico sabe.
    lot = posted(world)
    sale_ = replace(history_part(1, 50, world.clock.now), unit_price=700_000, total=35_000_000)
    await vanish(world, tmp_path, [sale_])
    assert order_of(world.ledger, REF).status is OrderStatus.SOLD
    assert lot_of(world.ledger, lot).sale_unit == 700_000


async def test_the_gold_of_a_vanished_buy_is_not_free_until_the_book_closes_it(
    world: World,
) -> None:
    # A compra renovada depois de 24 h não aparece entre as encerradas de "Minhas vendas": some, e o
    # livro só a fecha na 2ª olhada. Até lá, o ouro que voltou é da recompra.
    lot = posted(world, 10)
    world.ledger.record_sold(REF, 5.0, True)
    world.ledger.record_post(REF + 1, "compra", 10, 7_000_000, lot, 0, 0, False, 6.0)
    world.browser.extra_mine, world.browser.count_active = [], True
    await world.browser.evaluate(ui.SHOW_TAB_JS, {"name": ui.TAB_EXCHANGE})
    await reconcile(world)
    assert REF + 1 in open_by_id(world) and world.runner._gold_unsure
    # A venda que sumiu não prende ouro nenhum.
    world.runner._gold_unsure = False
    world.ledger.record_closed(REF + 1, 7.0)
    posted(world, 50, ref=REF + 2)
    world.browser.extra_mine = []
    await reconcile(world)
    assert not world.runner._gold_unsure


async def test_an_unconfirmed_post_already_traded_in_part_is_adopted(world: World) -> None:
    fifty = next(x for x in world.ledger.lots() if x.diamonds == 50)
    world.runner._uncertain = [
        Attempt(Side.ASK, 50, 50 * UNIT, fifty.id, False, world.clock.now)
    ]  # fmt: skip
    world.browser.extra_mine = [listing(world, 45, 45 * UNIT, sold=5)]
    world.browser.send_mine()
    await world.runner._adopt()
    await world.runner._reconcile()
    order = order_of(world.ledger, REF)
    assert (order.diamonds, order.traded_diamonds) == (45, 5) and world.runner._uncertain == []


async def test_a_take_that_brings_less_books_what_came(world: World) -> None:
    lots = [x for x in world.ledger.lots() if x.diamonds in (20, 10)]
    parts = tuple((x.id, x.diamonds) for x in lots)
    sell = Action(Kind.TAKE, Side.ASK, 30, UNIT, "t", listing_id=9, total=30 * UNIT, seller="x",
                  parts=parts)  # fmt: skip
    # Vendendo no lance dele: o jogo responde na unidade do anúncio (ouro por 💎).
    got = _took(sell, Bought(9, 22 * UNIT, 22, 8 * UNIT, False))
    assert got == (22, 22 * UNIT, ((lots[0].id, 20), (lots[1].id, 2)))
    buy = replace(sell, side=Side.BID, parts=())
    assert _took(buy, Bought(9, 4, 4 * UNIT, 26, False)) == (4, 4 * UNIT, ())
    assert _took(buy, Bought(9, 30, 30 * UNIT, 0, False)) == (30, 30 * UNIT, ())


async def test_the_study_keeps_the_whole_size_of_a_sale_in_parts(tmp_path: Path) -> None:
    study = MarketStudy.open(tmp_path / "study.db")
    try:
        study.record_fills(5.0, [listing_of({
            "id": "9", "kind": "MARKET_KIND_EXCHANGE", "status": "MARKET_STATUS_SOLD",
            "currency": GOLD, "quantity": "0", "total": "0", "sold_quantity": "50",
            "sold_total": str(50 * UNIT), "buyer_name": "x"})])  # fmt: skip
        row = study._conn.execute("SELECT diamonds, gold FROM our_fills").fetchone()
        assert tuple(row) == (50, 50 * UNIT)
        study.record_tape(6.0, [history_part(1, 10, 6.0)])
        assert study.traded(REF) == (10, 10 * UNIT)
        assert study.was_sold(REF, 10) and not study.was_sold(REF, 50)
        assert study.was_sold(9, 50)
    finally:
        study.close()
