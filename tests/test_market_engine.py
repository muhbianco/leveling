from __future__ import annotations

import itertools
import math
from collections.abc import Sequence
from dataclasses import replace

import pytest

from app.market import engine, guard
from app.market.engine import (
    DAY_S,
    Action,
    Base,
    Kind,
    Plan,
    RobotOrder,
    Snapshot,
    Trend,
    competitive_unit,
)
from app.market.feed import MarketFeed
from app.market.ledger import Lot, LotState, PricePoint
from app.market.model import ACTIVE, ExchangeOrder, Side, Wallet
from tests.market_fixtures import frame, schema

NOW = 1_800_000_000.0
_ids = itertools.count(1)


def o(side: Side, diamonds: int, unit: int, seller: str = "rival", **kw: object) -> ExchangeOrder:
    return ExchangeOrder(
        id=int(kw.get("id", next(_ids))),  # type: ignore[call-overload]
        side=side,
        diamonds=diamonds,
        gold=unit * diamonds,
        seller=seller,
        mine=bool(kw.get("mine", False)),
        status=ACTIVE,
        created_ms=0,
        expires_ms=int(kw.get("expires_ms", 0)),  # type: ignore[call-overload]
    )


def lot(
    lot_id: int,
    diamonds: int,
    cost: int | None = None,
    state: LotState = LotState.STOCK,
    sale: int | None = None,
    flag_since: float | None = None,
) -> Lot:
    return Lot(lot_id, diamonds, state, cost, sale, None, "teste", flag_since, 0.0, 0.0)


def snap(
    book: Sequence[ExchangeOrder],
    lots: Sequence[Lot] = (),
    wallet: Wallet = Wallet(gold=38_500_000, diamonds=323),
    robot: Sequence[RobotOrder] = (),
    trend: Trend = Trend(),
    pivots: dict[str, int] | None = None,
    headroom: int = 46,
) -> Snapshot:
    return Snapshot(
        now=NOW,
        wallet=wallet,
        base=Base(100, 30_000_000),
        book=tuple(book),
        lots=tuple(lots),
        robot_orders=tuple(robot),
        listing_headroom=headroom,
        trend=trend,
        pivots_today=pivots or {},
    )


def simple_book() -> list[ExchangeOrder]:
    return [
        o(Side.ASK, 10, 718_000, "nalla"),
        o(Side.ASK, 5, 720_000, "kyfer"),
        o(Side.ASK, 9, 718_000, "nawkz"),
        o(Side.ASK, 100, 800_000, "dreiqq"),
        o(Side.BID, 30, 650_000, "torazinho"),
        o(Side.BID, 10, 640_000, "sue"),
        o(Side.BID, 5, 641_000, "whisky"),
    ]


def real_book() -> tuple[ExchangeOrder, ...]:
    feed = MarketFeed()
    feed.schema = schema()
    feed.on_frame(frame("market_exchange_book"))
    return feed.view.book


# --- preço -------------------------------------------------------------------------------------


def test_ask_tops_the_accessible_book() -> None:
    book = simple_book()
    # O melhor lote de até 30💎 é 718.000 (nalla e nawkz): todo tamanho sai 1 abaixo.
    for size in (5, 10, 15):
        assert competitive_unit(book, Side.ASK, size) == 717_999
    # A parede de 100 a 800k não conta como topo acessível.
    assert competitive_unit([o(Side.ASK, 100, 600_000, "baleia"), *book], Side.ASK, 10) == 717_999


def test_bid_tops_the_accessible_book() -> None:
    book = simple_book()
    # O lote de 30 do torazinho é acessível (parede é acima de 30): 1 acima dele.
    for size in (5, 10, 15):
        assert competitive_unit(book, Side.BID, size) == 650_001
    assert competitive_unit([o(Side.BID, 100, 690_000, "baleia"), *book], Side.BID, 5) == 650_001


def test_sardines_fight_sardines_sharks_fight_sharks_and_whales_are_left_alone() -> None:
    book = simple_book()  # sardinhas de venda a 718k e 720k; baleia (dreiqq, 100💎) a 800k
    # Dono, 29/11: quem quer 10💎 não fecha o lote de 60 nem o de 150. A nossa sardinha ignora os
    # dois, mesmo mais baratos.
    whales = [o(Side.ASK, 60, 700_000, "tubarao"), o(Side.ASK, 150, 690_000, "baleia")]
    assert competitive_unit([*book, *whales], Side.ASK, 10) == 717_999
    # O nosso 50 disputa com o tubarão (31 a 99💎), acima ou abaixo das sardinhas.
    assert competitive_unit([*book, o(Side.ASK, 50, 730_000, "t")], Side.ASK, 50) == 729_999
    assert competitive_unit([*book, *whales], Side.ASK, 50) == 699_999
    # Baleia (100💎 ou mais) ninguém cobre: sem tubarão, o 50 fica no topo das sardinhas.
    assert competitive_unit([*book, o(Side.ASK, 150, 690_000, "baleia")], Side.ASK, 50) == 717_999
    bids = [*book, o(Side.BID, 120, 660_000, "baleia"), o(Side.BID, 40, 645_000, "tubarao")]
    assert competitive_unit(bids, Side.BID, 10) == 650_001  # torazinho (30💎) é sardinha
    assert competitive_unit(bids, Side.BID, 50) == 645_001
    assert engine.size_class(30) == 0 and engine.size_class(31) == 1
    assert engine.size_class(99) == 1 and engine.size_class(100) == 2


def test_friends_are_never_passed() -> None:
    friends = frozenset({"acais"})
    pal_bid = [*simple_book(), o(Side.BID, 50, 649_000, "Acais")]
    # O topo acessível pediria 650.001; acima do acais (649k) não passa: empata.
    assert competitive_unit(pal_bid, Side.BID, 50, friends) == 649_000
    assert competitive_unit(pal_bid, Side.BID, 50) == 649_001  # sem a lista: passa o tubarão
    pal_ask = [*simple_book(), o(Side.ASK, 10, 725_000, "acais")]
    assert competitive_unit(pal_ask, Side.ASK, 10, friends) == 725_000


def test_page_one_cutoff_limits_the_price() -> None:
    walls = [o(Side.ASK, 40, 700_000 + i, f"w{i}") for i in range(12)]
    book = [*walls, o(Side.ASK, 10, 760_000, "x"), o(Side.BID, 5, 600_000)]
    # 12 paredes mais baratas: o topo acessível (759.999) ficaria na página 2. Para entrar: 700.008.
    assert competitive_unit(book, Side.ASK, 10) == 700_008
    assert engine.on_page_one(book, Side.ASK, 700_008)
    assert not engine.on_page_one(book, Side.ASK, 700_010)


def test_identical_orders_are_one_row_like_the_screen() -> None:
    book = [o(Side.ASK, 1, 949_999, "vvanderlei") for _ in range(12)]
    assert len(engine.rows(book, Side.ASK)) == 1


def test_never_crosses_the_other_side() -> None:
    # Cada rival está colado no outro lado (cruzou): sem outro, o robô fica a 1% dele.
    book = [o(Side.ASK, 10, 700_000), o(Side.BID, 10, 705_000, "doido")]
    assert competitive_unit(book, Side.ASK, 10) == math.ceil(705_000 * 1.01) == 712_050
    assert competitive_unit(book, Side.BID, 10) == math.floor(700_000 * 0.99) == 693_000


# --- plano ---------------------------------------------------------------------------------------


FLAT = Trend(per_day=0.0)
RISING = Trend(per_day=0.05)


def test_plan_from_the_real_book_respects_costs_base_and_the_cycle_limit() -> None:
    book = real_book()
    lots = [lot(1, 50, 659_999), lot(2, 138, 684_000)]
    s = snap(book, lots, trend=FLAT)  # mercado parado: sem teto de estoque vendido
    proposed = engine.plan(s)
    asks = [a for a in proposed.actions if a.side is Side.ASK]
    bids = [a for a in proposed.actions if a.side is Side.BID]
    # Escada de 1% (30/11): as vendas cabem abaixo do teto da escada. Venda em 10 e 50 primeiro
    # e a de 5 por último (estudo de 08 a 13/12). Com 10 por lado (15/12), 9 saem: o 3º 50 não
    # cabe no que sobra dos lotes.
    assert [a.diamonds for a in asks] == [10, 50, 10, 10, 5, 50, 10, 10, 5]
    # O lote mais caro com lucro primeiro (30/11): os 138💎 do lote 2 cobrem as seis primeiras.
    assert [a.lot_id for a in asks] == [2, 2, 2, 2, 2, 2, 1, 1, 1]
    for a in asks:
        cost = 659_999 if a.lot_id == 1 else 684_000
        assert a.unit >= cost + 1
        assert a.unit > 650_000  # acima da melhor compra
    # Escada: a 1ª de cada tamanho no topo - 1 e as seguintes do mesmo tamanho nunca abaixo.
    assert asks[0].unit == 717_999
    for size in (5, 10, 50):
        same = [a.unit for a in asks if a.diamonds == size]
        assert same[0] == 717_999 and same == sorted(same)
    # Ouro de giro: 8,5M -> cabe só um lote de 10 a ~650k.
    assert [(a.diamonds, a.unit) for a in bids] == [(10, 650_001)]
    allowed, refused = guard.check(proposed, s)
    assert len(allowed) == 6  # o resto fica para a olhada seguinte (6 ações por ciclo)
    assert [(r.code, r.action.side) for r in refused] == [
        ("G7", Side.ASK),
        ("G7", Side.ASK),
        ("G7", Side.ASK),
        ("G7", Side.BID),
    ]


def test_rivals_below_the_floor_do_not_set_the_price_and_flag_the_lot() -> None:
    # 718k/720k vendem abaixo do piso (730.001): não dá para passar. A venda fica 1 abaixo do
    # próximo acima do piso, não no piso (29/11: venda a custo + 1 encheu com 10 de ouro de lucro).
    book = [*simple_book(), o(Side.ASK, 5, 760_000, "kyfer2")]
    proposed = engine.plan(snap(book, [lot(7, 10, 730_000)]))
    assert next(a for a in proposed.actions if a.side is Side.ASK).unit == 759_999
    assert proposed.flags[7] is True
    # Acima do piso só a baleia de 800k, que não é da classe: nenhuma sardinha para ficar abaixo,
    # a venda fica no piso.
    proposed = engine.plan(snap(simple_book(), [lot(7, 10, 730_000)]))
    assert next(a for a in proposed.actions if a.side is Side.ASK).unit == 730_001


def test_base_is_never_touched() -> None:
    wallet = Wallet(gold=30_500_000, diamonds=110)  # giro: 10💎 e 0,5M
    proposed = engine.plan(snap(simple_book(), [lot(1, 50, 600_000)], wallet=wallet))
    # 10 não cabe (10 + 1 de garantia); 5 cabe; depois sobram 4 (nada de 5 + garantia).
    assert [(a.side, a.diamonds) for a in proposed.actions] == [(Side.ASK, 5)]


def test_robot_order_off_page_one_is_repositioned() -> None:
    cheap = [o(Side.ASK, 3, 700_000 + i, f"r{i}") for i in range(12)]
    mine = RobotOrder(listing_id=55, side=Side.ASK, diamonds=10, gold=7_600_000, lot_id=1,
                      expires_ms=int((NOW + 10 * 3600) * 1000))  # fmt: skip
    book = [*cheap, o(Side.ASK, 10, 760_000, "mear", id=55, mine=True), o(Side.BID, 5, 600_000)]
    proposed = engine.plan(snap(book, [lot(1, 10, 650_000, LotState.SELLING)], robot=[mine]))
    cancel, post = proposed.actions[:2]
    assert (cancel.kind, cancel.listing_id) == (Kind.CANCEL, 55)
    assert (post.kind, post.diamonds, post.unit) == (Kind.POST, 10, 699_999)
    assert post.reason == "saiu da página 1"


def test_robot_order_on_page_one_stays_until_it_is_about_to_expire() -> None:
    book = simple_book()
    keep = RobotOrder(55, Side.ASK, 10, 7_179_990, 1, int((NOW + 10 * 3600) * 1000))
    proposed = engine.plan(snap([*book, o(Side.ASK, 10, 717_999, "mear", id=55, mine=True)],
                                [lot(1, 10, 650_000, LotState.SELLING)], robot=[keep]))  # fmt: skip
    assert not [a for a in proposed.actions if a.kind is Kind.CANCEL]
    expiring = RobotOrder(55, Side.ASK, 10, 7_179_990, 1, int((NOW + 600) * 1000))
    ours = o(Side.ASK, 10, 717_999, "mear", id=55, mine=True)
    proposed = engine.plan(
        snap([*book, ours], [lot(1, 10, 650_000, LotState.SELLING)], robot=[expiring])
    )
    assert proposed.actions[0].reason == "vence em menos de 30 min"


def test_empty_side_means_no_plan() -> None:
    proposed = engine.plan(snap([o(Side.ASK, 10, 700_000)], [lot(1, 50, 600_000)]))
    assert proposed.actions == ()


# --- tendência e pivô ----------------------------------------------------------------------------


def series(day_asks: Sequence[int]) -> list[PricePoint]:
    """Um preço por janela de 24 h, do mais antigo ao mais novo."""
    n = len(day_asks)
    return [PricePoint(NOW - (n - i) * DAY_S + 3600, ask, None) for i, ask in enumerate(day_asks)]


def test_trend_up_and_down() -> None:
    up = engine.trend(series([600_000, 630_000, 661_500]), NOW)
    assert up.per_day == pytest.approx(0.05, abs=1e-6) and up.down_days == 0
    down = engine.trend(series([700_000, 680_000, 650_000]), NOW)
    assert down.per_day is not None and down.per_day < 0 and down.down_days == 2
    assert engine.trend(series([700_000, 690_000]), NOW) == Trend()  # falta um dia


def test_sell_pivot_only_with_a_real_fall_and_72h_stuck() -> None:
    book = simple_book()
    stuck = lot(3, 10, 750_000, flag_since=NOW - 80 * 3600)
    falling = Trend(per_day=-0.03, down_days=2)
    a = next(x for x in engine.plan(snap(book, [stuck], trend=falling)).actions if x.lot_id == 3)
    assert a.pivot and a.unit == 717_999  # o preço de mercado já está dentro dos 5%
    assert a.unit >= math.ceil(750_000 * 0.95)
    # Em alta, segura: piso = custo + 1 (acima dele só a baleia de 800k, que não é da classe).
    held = next(x for x in engine.plan(snap(book, [stuck], trend=Trend(0.05, 0))).actions
                if x.lot_id == 3)  # fmt: skip
    assert not held.pivot and held.unit == 750_001


def test_buy_pivot_after_12h_in_an_uptrend_within_3_percent() -> None:
    book = simple_book()
    sold = lot(4, 10, None, LotState.BUYING, sale=635_000, flag_since=NOW - 13 * 3600)
    rising = Trend(per_day=0.04, down_days=0)
    a = next(x for x in engine.plan(snap(book, [sold], trend=rising)).actions if x.lot_id == 4)
    assert a.pivot and a.unit == 650_001  # ≤ 635.000 x 1,03 = 654.050
    # Mais de 3% acima: espera no teto.
    far = lot(4, 10, None, LotState.BUYING, sale=600_000, flag_since=NOW - 13 * 3600)
    b = next(x for x in engine.plan(snap(book, [far], trend=rising)).actions if x.lot_id == 4)
    assert not b.pivot and b.unit == 599_999
    # Menos de 12 h: também espera.
    early = lot(4, 10, None, LotState.BUYING, sale=635_000, flag_since=NOW - 3600)
    c = next(x for x in engine.plan(snap(book, [early], trend=rising)).actions if x.lot_id == 4)
    assert not c.pivot and c.unit == 634_999


# --- trava ---------------------------------------------------------------------------------------


def post(
    side: Side, diamonds: int, unit: int, lot_id: int | None = 1, pivot: bool = False
) -> Action:
    return Action(Kind.POST, side, diamonds, unit, "teste", lot_id=lot_id, pivot=pivot)


def check(actions: Sequence[Action], lots: Sequence[Lot] = (), **kw: object) -> list[str]:
    s = snap(simple_book(), lots, **kw)  # type: ignore[arg-type]
    allowed, refused = guard.check(Plan(tuple(actions), (), {}), s)
    return ["ok" if a in allowed else "" for a in actions if a in allowed] + [
        r.code for r in refused
    ]


def test_guard_refuses_selling_below_cost() -> None:
    assert check([post(Side.ASK, 10, 700_000)], [lot(1, 10, 700_000)]) == ["G1"]
    assert check([post(Side.ASK, 10, 700_001)], [lot(1, 10, 700_000)]) == ["ok"]
    assert check([post(Side.ASK, 10, 700_001, lot_id=None)]) == ["G1"]


def test_guard_refuses_rebuying_above_the_sale() -> None:
    sold = lot(1, 10, None, LotState.BUYING, sale=640_000)
    assert check([post(Side.BID, 10, 640_000)], [sold]) == ["G2"]
    assert check([post(Side.BID, 10, 639_999)], [sold]) == ["ok"]


def test_guard_protects_the_base() -> None:
    poor = Wallet(gold=31_000_000, diamonds=111)
    assert check([post(Side.ASK, 10, 720_000)], [lot(1, 10, 1)], wallet=poor) == ["ok"]
    assert check([post(Side.ASK, 15, 720_000)], [lot(1, 15, 1)], wallet=poor) == ["G3"]
    assert check([post(Side.BID, 5, 641_000, lot_id=None)], wallet=poor) == ["G3"]


def test_guard_limits_sizes_band_and_crossing() -> None:
    assert check([post(Side.ASK, 7, 720_000)], [lot(1, 10, 1)]) == ["G8"]
    assert check([post(Side.ASK, 10, 900_000)], [lot(1, 10, 1)]) == ["G9"]
    assert check([post(Side.ASK, 10, 650_000)], [lot(1, 10, 1)]) == ["G9"]  # na melhor compra
    assert check([post(Side.BID, 10, 718_000, lot_id=None)]) == ["G9"]  # na melhor venda
    assert check([post(Side.ASK, 10, 720_000)], [lot(1, 10, 1)], headroom=0) == ["G8"]


def test_guard_never_cancels_what_the_robot_did_not_create() -> None:
    cancel = Action(Kind.CANCEL, Side.ASK, 10, 718_000, "teste", listing_id=999)
    assert check([cancel]) == ["G5"]


def test_guard_caps_pivots() -> None:
    stuck = lot(1, 10, 750_000)
    pivot = post(Side.ASK, 10, 712_500, pivot=True)  # exatamente 5% abaixo do custo
    assert check([pivot], [stuck]) == ["ok"]
    assert check([post(Side.ASK, 10, 712_499, pivot=True)], [stuck]) == ["G1"]
    assert check([pivot], [stuck], pivots={"venda": 1}) == ["G1"]
    sold = lot(1, 10, None, LotState.BUYING, sale=630_000)
    assert check([post(Side.BID, 10, 648_900, pivot=True)], [sold]) == ["ok"]
    assert check([post(Side.BID, 10, 648_901, pivot=True)], [sold]) == ["G2"]


# --- recompra no topo, vagas e venda na alta (29/11) ------------------------------------------


def bid_order(listing_id: int, diamonds: int, unit: int, lot_id: int) -> RobotOrder:
    return RobotOrder(listing_id=listing_id, side=Side.BID, diamonds=diamonds,
                      gold=unit * diamonds, lot_id=lot_id,
                      expires_ms=int((NOW + 20 * 3600) * 1000))  # fmt: skip


def rebuy_book(top_bid: int) -> list[ExchangeOrder]:
    return [o(Side.ASK, 10, 850_000, "a"), o(Side.ASK, 5, 860_000, "b"),
            o(Side.BID, 10, top_bid, "c"), o(Side.BID, 5, 640_000, "d")]  # fmt: skip


def thick_rebuy_book(top_bid: int) -> list[ExchangeOrder]:
    """O mesmo book com o topo da compra grosso (40💎 de rivais no nível): todas as compras do
    robô vão nele, como era com qualquer topo até 03/12."""
    return [*rebuy_book(top_bid), o(Side.BID, 30, top_bid - 1, "e")]


RICH = Wallet(gold=400_000_000, diamonds=323)


def test_rebuy_that_lost_the_top_climbs_to_one_above() -> None:
    mine = bid_order(70, 10, 655_001, lot_id=6)
    lots = [lot(6, 10, 659_999, LotState.BUYING, sale=799_999)]
    proposed = engine.plan(snap(rebuy_book(666_000), lots, wallet=RICH, robot=[mine], trend=FLAT))
    cancel, post = proposed.actions[:2]
    assert (cancel.kind, cancel.listing_id) == (Kind.CANCEL, 70)
    assert (post.kind, post.side, post.unit) == (Kind.POST, Side.BID, 666_001)
    assert post.reason == "perdeu o topo da compra"


def test_rebuy_on_top_stays_put() -> None:
    mine = bid_order(70, 10, 666_001, lot_id=6)
    lots = [lot(6, 10, 659_999, LotState.BUYING, sale=799_999)]
    proposed = engine.plan(snap(rebuy_book(666_000), lots, wallet=RICH, robot=[mine], trend=FLAT))
    assert not any(a.listing_id == 70 for a in proposed.actions)


def test_rebuy_never_climbs_past_the_sale() -> None:
    mine = bid_order(70, 10, 790_000, lot_id=6)
    lots = [lot(6, 10, 659_999, LotState.BUYING, sale=799_999)]
    book = rebuy_book(805_000)
    book.append(o(Side.ASK, 10, 900_000, "e"))
    proposed = engine.plan(snap(book, lots, wallet=RICH, robot=[mine], trend=FLAT))
    post = next(a for a in proposed.actions if a.kind is Kind.POST and a.lot_id == 6)
    # O lance de 805k passou do teto (799.998): não se disputa. A compra desce para 1 acima do
    # próximo (640k), presa no piso da faixa da trava (meio 827.500 - 14,9%).
    assert post.unit == 704_203 <= 799_998
    assert post.reason == "compra acima do necessário"


def test_at_most_three_repositions_per_look() -> None:
    robot = [bid_order(80 + i, 10, 655_001, lot_id=10 + i) for i in range(5)]
    lots = [replace(lot(10 + i, 10, 659_999, LotState.BUYING, sale=799_999), listing_id=80 + i)
            for i in range(5)]  # fmt: skip
    # Lucro em ouro: sem compra nova de cristal ocupando as vagas livres (com 10 por lado, 15/12,
    # elas iriam antes das reposições e levariam as 6 ações do ciclo).
    s = replace(snap(rebuy_book(666_000), lots, wallet=RICH, robot=robot, trend=FLAT),
                gold_profit=True)  # fmt: skip
    proposed = engine.plan(s)
    assert sum(a.kind is Kind.CANCEL for a in proposed.actions) == 3
    assert any("próxima olhada" in n for n in proposed.notes)
    allowed, _refused = guard.check(proposed, s)
    assert sum(a.kind is Kind.POST for a in allowed) == 3  # cada cancelada volta na mesma olhada


def test_rebuy_slots_go_to_the_bigger_lots_first() -> None:
    # 12 lotes esperando recompra para 10 vagas (15/12): os dois menores de 5 esperam.
    sizes = [5, 10, 50, 15, 10, 50, 5, 5, 10, 5, 15, 5]
    lots = [lot(20 + i, d, 659_999, LotState.BUYING, sale=799_999) for i, d in enumerate(sizes)]
    s = snap(thick_rebuy_book(655_000), lots, wallet=RICH, trend=FLAT)
    gold = replace(s, gold_profit=True)
    assert [a.diamonds for a in engine.plan(gold).actions] == [50, 50, 15, 15, 10, 10, 10, 5, 5, 5]
    # Lucro em cristal: o mesmo (13/12: a recompra é do tamanho do lote; o lucro tem ordem própria).
    assert [a.diamonds for a in engine.plan(s).actions] == [50, 50, 15, 15, 10, 10, 10, 5, 5, 5]


def test_full_slots_give_way_to_a_bigger_waiting_lot() -> None:
    small = [5, 10, 10, 10, 15, 10, 10, 10, 15, 10]  # as 10 vagas cheias (15/12)
    robot = [bid_order(90 + i, d, 655_001, lot_id=30 + i) for i, d in enumerate(small)]
    lots = [lot(30 + i, d, 659_999, LotState.BUYING, sale=799_999) for i, d in enumerate(small)]
    lots = [Lot(x.id, x.diamonds, x.state, x.cost_unit, x.sale_unit, 90 + i, x.origin,
                x.flag_since, 0.0, 0.0) for i, x in enumerate(lots)]  # fmt: skip
    lots.append(lot(99, 50, 750_000, LotState.BUYING, sale=799_999))
    book = thick_rebuy_book(655_000)
    proposed = engine.plan(snap(book, lots, wallet=RICH, robot=robot, trend=FLAT))
    cancel = next(a for a in proposed.actions if a.kind is Kind.CANCEL)
    post = next(a for a in proposed.actions if a.kind is Kind.POST and a.lot_id == 99)
    assert (cancel.listing_id, cancel.diamonds) == (90, 5)  # a menor compra dá a vaga
    # A recompra é do tamanho do lote (13/12): 50💎.
    assert post.diamonds == 50 and "vaga para o lote 99" in cancel.reason


def test_rising_market_holds_part_of_the_working_crystal() -> None:
    lots = [lot(1, 100, 600_000), lot(2, 60, 650_000, LotState.BUYING, sale=700_000)]
    proposed = engine.plan(snap(simple_book(), lots, wallet=RICH, trend=RISING))
    asks = [a.diamonds for a in proposed.actions if a.side is Side.ASK]
    # Giro 160, 60 já vendidos: cabem mais 68 até 80% (128; era metade até 15/12): 10 + 50 + 5;
    # o 2º 10 passaria do teto e espera.
    assert engine.HOLD_SHARE == 0.8
    assert asks == [10, 50, 5]
    note = "segurando cristal na alta: 125💎 de 160 vendidos ou à venda (teto 80%)"
    assert note in proposed.notes


def test_unknown_trend_also_holds_and_flat_market_does_not() -> None:
    lots = [lot(1, 100, 600_000)]
    held = engine.plan(snap(simple_book(), lots, wallet=RICH))  # sem série: segura
    flat = engine.plan(snap(simple_book(), lots, wallet=RICH, trend=FLAT))
    assert sum(a.diamonds for a in held.actions if a.side is Side.ASK) <= 80
    # Parado: vende tudo o que cabe nos tamanhos da regra (10+50+10+10+5, o 2º 50 não cabe, e com
    # 10 por lado, 15/12, mais 10+5: o lote de 100 inteiro).
    assert sum(a.diamonds for a in flat.actions if a.side is Side.ASK) == 100


def test_ladder_climbs_inside_page_one_and_the_guard_band() -> None:
    lots = [lot(1, 200, 600_000)]
    s = snap(simple_book(), lots, wallet=RICH, trend=FLAT)
    proposed = engine.plan(s)
    units = [a.unit for a in proposed.actions if a.side is Side.ASK]
    # Uma escada por tamanho (30/11): o 1º de cada tamanho no topo, o 2º do mesmo tamanho +1%, o 3º
    # +2%. Na ordem do plano: 10, 50, 10, 10, 5, 50, 10, 50, 5 (o 5º 10 não tem degrau livre).
    assert units == [717_999, 717_999, 725_179, 732_359, 717_999, 725_179, 739_539, 732_359,
                     725_179]  # fmt: skip
    assert max(units) <= int(684_000 * 1.149)  # meio do book 684.000, faixa da trava
    _allowed, refused = guard.check(proposed, s)
    assert not [r for r in refused if r.code == "G9"]


def test_same_size_rebuys_never_share_a_price() -> None:
    robot = [bid_order(71, 10, 655_001, lot_id=6), bid_order(72, 10, 655_001, lot_id=7)]
    lots = [lot(6, 10, 659_999, LotState.BUYING, sale=799_999),
            lot(7, 10, 659_999, LotState.BUYING, sale=799_999)]  # fmt: skip
    book = thick_rebuy_book(666_000)
    proposed = engine.plan(snap(book, lots, wallet=RICH, robot=robot, trend=FLAT))
    reposts = [a for a in proposed.actions if a.kind is Kind.POST and a.after is not None]
    assert sorted(a.unit for a in reposts) == [666_001, 666_002]
    assert {a.after for a in reposts} == {71, 72}  # cada repostagem depende do seu cancelamento
    tens = [a.unit for a in proposed.actions if a.kind is Kind.POST and a.diamonds == 10]
    assert len(tens) == len(set(tens))  # nenhum 10💎 do robô no mesmo preço


def test_new_post_steps_off_a_price_the_robot_already_uses() -> None:
    mine = bid_order(73, 10, 650_001, lot_id=None)  # type: ignore[arg-type]
    proposed = engine.plan(snap(simple_book(), [], wallet=RICH, robot=[mine], trend=FLAT))
    fresh = [a for a in proposed.actions if a.kind is Kind.POST and a.diamonds == 10]
    assert fresh and all(a.unit != 650_001 for a in fresh)


# --- trava: ordem de execução e pares (29/11) --------------------------------------------------


def test_guard_runs_independent_posts_first_and_keeps_pairs_together() -> None:
    robot = [bid_order(60 + i, 10, 655_001, lot_id=40 + i) for i in range(3)]
    lots = [lot(40 + i, 10, 659_999, LotState.BUYING, sale=799_999) for i in range(3)]
    lots += [lot(50 + i, 10, 659_999, LotState.BUYING, sale=799_999) for i in range(3)]
    s = snap(rebuy_book(666_000), lots, wallet=RICH, robot=robot, trend=FLAT)
    actions = [
        *(a for i in range(3) for a in (
            Action(Kind.CANCEL, Side.BID, 10, 655_001, "t", lot_id=40 + i, listing_id=60 + i),
            Action(Kind.POST, Side.BID, 10, 666_001 + i, "t", lot_id=40 + i, after=60 + i))),
        *(Action(Kind.POST, Side.BID, 10, 666_010 + i, "novo", lot_id=50 + i) for i in range(3)),
    ]  # fmt: skip
    allowed, refused = guard.check(Plan(tuple(actions), (), {}), s)
    # 3 recompras novas primeiro; sobra lugar para 1 par; o 2º e o 3º par ficam inteiros de fora.
    assert [(a.kind, a.reason) for a in allowed[:3]] == [(Kind.POST, "novo")] * 3
    assert [(a.kind, a.listing_id, a.after) for a in allowed[3:]] == [
        (Kind.CANCEL, 60, None), (Kind.POST, None, 60)]  # fmt: skip
    assert sum(r.code == "G7" for r in refused) == 4


def test_guard_does_not_cancel_when_the_repost_would_be_refused() -> None:
    robot = [bid_order(61, 10, 655_001, lot_id=41)]
    lots = [lot(41, 10, 659_999, LotState.BUYING, sale=799_999)]
    s = snap(rebuy_book(666_000), lots, wallet=RICH, robot=robot, trend=FLAT)
    bad = [Action(Kind.CANCEL, Side.BID, 10, 655_001, "t", lot_id=41, listing_id=61),
           Action(Kind.POST, Side.BID, 10, 900_000, "t", lot_id=41, after=61)]  # fmt: skip
    allowed, refused = guard.check(Plan(tuple(bad), (), {}), s)
    assert allowed == []  # cruzaria o book: nem cancela
    assert {r.action.kind for r in refused} == {Kind.CANCEL, Kind.POST}


# --- só rival alcançável e volta para perto do topo (29/11) -------------------------------------


def ask_order(listing_id: int, diamonds: int, unit: int, lot_id: int) -> RobotOrder:
    return RobotOrder(listing_id=listing_id, side=Side.ASK, diamonds=diamonds,
                      gold=unit * diamonds, lot_id=lot_id,
                      expires_ms=int((NOW + 20 * 3600) * 1000))  # fmt: skip


def test_a_bid_above_a_whale_ask_does_not_drag_the_rebuys() -> None:
    # 18:12 de 29/11: lance de 809.000 acima da venda de 750.000 de uma baleia. Passar dele
    # cruzaria o book; as recompras foram a 749.999 (sem chegar ao topo) e encheram lá, com o
    # topo alcançável em 681.013. Agora o 50 passa o tubarão do_marin (37💎) e o 10 fica 1 acima do
    # 681.013. Até 08/12 o 10 ficava preso no piso da faixa da trava (692.709: o meio incluía a
    # isca); o meio agora ignora o lance solto (salto), e a faixa sai do caminho.
    lots = [lot(9, 50, 750_267, LotState.BUYING, sale=799_999),
            lot(8, 10, 750_267, LotState.BUYING, sale=799_999)]  # fmt: skip
    book = [o(Side.ASK, 50, 750_000, "baleia"), o(Side.ASK, 10, 818_987, "a"),
            o(Side.BID, 10, 809_000, "isca"), o(Side.BID, 37, 702_703, "do_marin"),
            o(Side.BID, 10, 681_013, "r")]  # fmt: skip
    actions = engine.plan(snap(book, lots, wallet=RICH, trend=FLAT)).actions
    assert next(a for a in actions if a.lot_id == 9).unit == 702_704
    assert engine.mid(book) == (818_987 + 681_013) / 2  # sem a isca de 809.000
    ten = next(a for a in actions if a.lot_id == 8)
    assert ten.unit == 681_014
    lots = lots[:1]
    # Com o meio mais perto, sem a faixa no caminho: exatamente 1 acima do 681.013.
    book = [o(Side.ASK, 50, 750_000, "baleia"), o(Side.ASK, 10, 770_000, "a"),
            o(Side.BID, 10, 760_000, "isca"), o(Side.BID, 10, 681_013, "r")]  # fmt: skip
    post = next(a for a in engine.plan(snap(book, lots, wallet=RICH, trend=FLAT)).actions
                if a.lot_id == 9)  # fmt: skip
    assert post.unit == 681_014
    assert competitive_unit(book, Side.BID, 10) == 681_014  # sem teto: o outro lado já barra


def test_a_bid_left_far_above_the_top_steps_back() -> None:
    # 19:14 de 29/11: o rival de 744.900 saiu e as nossas compras ficaram a 744.90x, 64k acima
    # do 2º lugar (681.010).
    lots = [lot(15, 10, 750_267, LotState.BUYING, sale=750_268)]
    book = [o(Side.ASK, 10, 745_000, "a"), o(Side.BID, 10, 681_010, "r")]
    mine = bid_order(526_127, 10, 744_901, lot_id=15)
    proposed = engine.plan(snap(book, lots, wallet=RICH, robot=[mine], trend=FLAT))
    cancel, post = proposed.actions[:2]
    assert (cancel.kind, cancel.listing_id) == (Kind.CANCEL, 526_127)
    assert (post.kind, post.unit, post.after) == (Kind.POST, 681_011, 526_127)
    assert post.reason == "compra acima do necessário"
    # Até 0,3% acima do topo: fica (não compensa cancelar e repostar). Era 1% até 03/12 (dono:
    # "ok, pode apertar pra 0,3"): a compra a 765.001 ficava com o lance seguinte a 761.000.
    near = bid_order(526_127, 10, 681_011 + 2_000, lot_id=15)
    proposed = engine.plan(snap(book, lots, wallet=RICH, robot=[near], trend=FLAT))
    assert not [a for a in proposed.actions if a.listing_id == 526_127]
    half = bid_order(526_127, 10, 681_011 + 3_500, lot_id=15)
    s = snap(book, lots, wallet=RICH, robot=[half], trend=FLAT)
    post = next(a for a in engine.plan(s).actions if a.kind is Kind.POST)
    assert (post.unit, post.reason) == (681_011, "compra acima do necessário")
    # O cérebro mexeu na folga: o valor dele vale também para a compra.
    loose = replace(s, knobs=engine.Knobs(step_back=0.02))
    assert not [a for a in engine.plan(loose).actions if a.listing_id == 526_127]


# --- compra em dois níveis (03/12) --------------------------------------------------------------
# 03/12: as 4 recompras a 775.001/775.002 cobriam um rival sozinho (kazumitsu, 775.000); o nível
# seguinte era 760k, com ~85💎. O hexatombe despejou 41💎 nas quatro de uma vez.


def thin_top_book() -> list[ExchangeOrder]:
    return [
        o(Side.ASK, 30, 814_999, "rokisab"), o(Side.ASK, 10, 814_999, "quejeiro"),
        o(Side.BID, 10, 775_000, "kazumitsu"),
        o(Side.BID, 10, 760_015, "lokobrizado"), o(Side.BID, 10, 760_012, "kesko"),
        o(Side.BID, 10, 760_008, "kesko"), o(Side.BID, 10, 760_007, "kesko"),
        o(Side.BID, 25, 760_000, "igoeira"),
        o(Side.BID, 13, 750_385, "toukinha"), o(Side.BID, 10, 734_000, "whisky"),
    ]  # fmt: skip


def rebuys(sizes: Sequence[int], units: Sequence[int]) -> tuple[list[RobotOrder], list[Lot]]:
    """Recompras abertas (ordem 60+i do lote 40+i), vendidas a 814.998."""
    robot = [
        bid_order(60 + i, d, u, lot_id=40 + i)
        for i, (d, u) in enumerate(zip(sizes, units, strict=True))
    ]
    lots = [Lot(40 + i, d, LotState.BUYING, 750_000, 814_998, 60 + i, "teste", None, 0.0, 0.0)
            for i, d in enumerate(sizes)]  # fmt: skip
    return robot, lots


def test_bid_price_has_two_levels_only_under_a_thin_top() -> None:
    book = thin_top_book()
    for size in (5, 10, 15):
        assert competitive_unit(book, Side.BID, size) == 775_001
        assert competitive_unit(book, Side.BID, size, tier=1) == 760_016
    # Venda não tem nível de baixo aqui: a escada dela é outra regra.
    assert competitive_unit(book, Side.ASK, 10, tier=1) == competitive_unit(book, Side.ASK, 10)
    # Topo com mais de 30💎 de rivais (a até 0,5% do melhor) é nível de verdade: todas nele.
    thick = [*book, o(Side.BID, 25, 774_000, "outro")]
    assert competitive_unit(thick, Side.BID, 10, tier=1) == 775_001
    # Topo fino sem nada abaixo: não há onde ficar, vai no topo.
    alone = [x for x in book if x.side is Side.ASK or x.seller == "kazumitsu"]
    assert competitive_unit(alone, Side.BID, 10, tier=1) == 775_001
    # Book ralo: o nível de baixo está longe, a compra fica a 2,5% do topo, não lá embaixo. Nenhum
    # lance tem companhia (mais de 30💎 até 2,5% abaixo), então o salto (08/12) não vale aqui.
    sparse = [x for x in book if x.side is Side.ASK or x.seller in ("kazumitsu", "whisky")]
    assert competitive_unit(sparse, Side.BID, 10, tier=1) == math.floor(775_000 * 0.975) == 755_625
    # Amigo no nível de baixo: empata com ele, não passa.
    pal = [o(Side.BID, 10, 760_020, "acais") if x.seller == "lokobrizado" else x for x in book]
    assert competitive_unit(pal, Side.BID, 10, frozenset({"acais"}), tier=1) == 760_020


def test_only_the_dearest_bid_covers_a_thin_top_the_others_step_down() -> None:
    robot, lots = rebuys([5, 10, 10, 15], [775_001, 775_001, 775_002, 775_001])
    s = replace(snap(thin_top_book(), lots, wallet=RICH, robot=robot, trend=FLAT),
                gold_profit=True)  # fmt: skip
    proposed = engine.plan(s)
    # A de 775.002 (a mais cara) segue cobrindo o kazumitsu; as outras três descem para o nível de
    # 760k, cada uma num preço, 1 acima do melhor rival de lá.
    assert {a.listing_id for a in proposed.actions if a.kind is Kind.CANCEL} == {60, 61, 63}
    posts = [a for a in proposed.actions if a.kind is Kind.POST]
    assert sorted(a.unit for a in posts) == [760_016, 760_016, 760_016]
    assert {(a.diamonds, a.unit) for a in posts} == {(5, 760_016), (10, 760_016), (15, 760_016)}
    assert {a.reason for a in posts} == {"compra acima do necessário"}
    assert any(n == "compra em dois níveis: topo fino a 775.000, uma compra cobre; as outras "
               "ficam a 760.016" for n in proposed.notes)  # fmt: skip
    allowed, refused = guard.check(proposed, s)
    assert len(allowed) == 6 and not refused


def test_new_rebuys_take_the_top_once_and_then_the_level_below() -> None:
    lots = [lot(40 + i, 10, 750_000, LotState.BUYING, sale=814_998) for i in range(3)]
    s = replace(snap(thin_top_book(), lots, wallet=RICH, trend=FLAT), gold_profit=True)
    units = [a.unit for a in engine.plan(s).actions if a.side is Side.BID]
    assert units == [775_001, 760_016, 760_017]
    # Já há uma compra do robô cobrindo o topo: a recompra nova entra no nível de baixo.
    mine = bid_order(70, 5, 775_001, lot_id=40)
    held = [Lot(40, 5, LotState.BUYING, 750_000, 814_998, 70, "teste", None, 0.0, 0.0), lots[1]]
    s = replace(snap(thin_top_book(), held, wallet=RICH, robot=[mine], trend=FLAT),
                gold_profit=True)  # fmt: skip
    assert [(a.kind, a.unit) for a in engine.plan(s).actions] == [(Kind.POST, 760_016)]


def test_only_the_bid_on_top_fights_the_plus_one_war() -> None:
    book = [o(Side.BID, 10, 775_005, "kazumitsu") if x.seller == "kazumitsu" else
            o(Side.BID, 10, 760_030, "lokobrizado") if x.seller == "lokobrizado" else x
            for x in thin_top_book()]  # fmt: skip
    robot, lots = rebuys([10, 10], [775_001, 760_016])
    s = replace(snap(book, lots, wallet=RICH, robot=robot, trend=FLAT), gold_profit=True)
    proposed = engine.plan(s)
    # O rival do topo passou de 1 em 1: a que cobre o topo vai atrás. No nível de baixo o rival
    # também passou (760.030), mas por menos de 0,3%: a de lá fica, sem cancelamento.
    assert [(a.kind, a.listing_id, a.unit) for a in proposed.actions] == [
        (Kind.CANCEL, 60, 775_001), (Kind.POST, None, 775_006)]  # fmt: skip
    # Com mais de 0,3% de distância do nível, a de baixo sobe.
    far = [o(Side.BID, 10, 763_000, "lokobrizado") if x.seller == "lokobrizado" else x
           for x in book]  # fmt: skip
    moved = engine.plan(replace(s, book=tuple(far))).actions
    assert (Kind.POST, 763_001) in [(a.kind, a.unit) for a in moved if a.after == 61]


# --- salto (08/12) ------------------------------------------------------------------------------
# 09:30 de 08/12: o paradox69 pôs 10💎 a 800.000 com o resto a 710.201 (170💎). A recompra do lote
# 117 foi a 800.001, ele baixou para 720.000 e às 09:39 venderam 11💎 nela.


_jump_ids = itertools.count(900_000)


def j(side: Side, diamonds: int, unit: int, seller: str) -> ExchangeOrder:
    """Ordem com id próprio, sem passar pelo contador comum (o `o` gasta um id dele mesmo com
    `id=`): os 20 lances a mais levavam os ids de outros testes até as ordens do robô deles (501,
    502...), e a ordem do rival sumia do book como se fosse nossa."""
    return ExchangeOrder(id=next(_jump_ids), side=side, diamonds=diamonds, gold=unit * diamonds,
                         seller=seller, mine=False, status=ACTIVE, created_ms=0,
                         expires_ms=0)  # fmt: skip


def jump_book(*extra: ExchangeOrder) -> list[ExchangeOrder]:
    return [
        j(Side.ASK, 10, 899_400, "sardinha"), j(Side.ASK, 50, 905_000, "tubarao"),
        j(Side.BID, 10, 800_000, "paradox69"),
        *(j(Side.BID, 10, 710_201, "jamira") for _ in range(7)),
        *(j(Side.BID, 10, 710_201, "jamiro") for _ in range(10)),
        j(Side.BID, 10, 710_000, "outro"),
        *extra,
    ]  # fmt: skip


def test_a_loose_bid_far_above_the_rest_does_not_set_the_price() -> None:
    book = jump_book()
    for size in (5, 10, 15):
        assert competitive_unit(book, Side.BID, size) == 710_202
        assert competitive_unit(book, Side.BID, size, tier=1) == 710_202
    assert engine.bid_jump(book) == (800_000, 710_201)
    # Dois lances soltos (20💎 nos 2,5% abaixo do de cima) também não puxam.
    assert competitive_unit(jump_book(j(Side.BID, 10, 790_000, "par")), Side.BID, 10) == 710_202
    # Com companhia (mais de 30💎 até 2,5% abaixo) é nível de verdade: a compra cobre.
    backed = jump_book(j(Side.BID, 25, 790_000, "par"))
    assert competitive_unit(backed, Side.BID, 10) == 800_001
    assert engine.bid_jump(backed) is None
    # Venda não muda: o salto é regra da compra.
    assert competitive_unit(book, Side.ASK, 10) == 899_399


def test_the_rebuy_that_followed_a_loose_bid_steps_back_down() -> None:
    lots = [lot(117, 10, 806_802, LotState.BUYING, sale=899_399)]
    mine = bid_order(599_428, 11, 800_001, lot_id=117)
    # Sem ouro de giro: só a recompra se mexe, com o ouro dela mesma.
    s = snap(jump_book(), lots, wallet=Wallet(gold=30_000_000, diamonds=323), robot=[mine],
             trend=FLAT)  # fmt: skip
    proposed = engine.plan(s)
    cancel, post = proposed.actions[:2]
    assert (cancel.kind, cancel.listing_id) == (Kind.CANCEL, 599_428)
    assert (post.kind, post.after, post.unit) == (Kind.POST, 599_428, 710_202)
    assert post.reason == "compra acima do necessário"
    assert ("salto: lance solto a 800.000 não define o preço da compra; conta a partir de "
            "710.201") in proposed.notes  # fmt: skip
    allowed, refused = guard.check(proposed, s)
    assert len(allowed) == 2 and not refused
    # A recompra inchada de antes (11💎) volta no tamanho do lote (13/12).
    assert (post.diamonds, post.gold) == (10, 10 * 710_202)
    # Sem o salto (o paradox69 com companhia), a recompra fica cobrindo o topo.
    backed = replace(s, book=tuple(jump_book(j(Side.BID, 25, 790_000, "par"))))
    assert not [a for a in engine.plan(backed).actions if 599_428 in (a.listing_id, a.after)]


def test_a_bid_glued_to_the_lowest_ask_is_bait() -> None:
    # 18:45 de 29/11: lance de 744.900 com venda a 745.000 (100 de ouro entre os dois). As compras
    # saíram de 681.014 para 744.901 ("perdeu o topo"); o lance sumiu às 19:14 e às 19:19 venderam
    # 45💎 nelas. Cobrir lance colado na venda é comprar pelo preço de venda.
    book = [o(Side.ASK, 10, 745_000, "a"), o(Side.ASK, 5, 760_000, "b"),
            o(Side.BID, 10, 744_900, "isca"), o(Side.BID, 10, 681_013, "r")]  # fmt: skip
    assert competitive_unit(book, Side.BID, 10) == 681_014
    lots = [lot(15, 10, 750_267, LotState.BUYING, sale=799_999)]
    top = bid_order(526_127, 10, 681_014, lot_id=15)
    proposed = engine.plan(snap(book, lots, wallet=RICH, robot=[top], trend=FLAT))
    assert not [a for a in proposed.actions if 526_127 in (a.listing_id, a.after)]
    assert all(a.unit < 690_000 for a in proposed.actions if a.side is Side.BID)
    # A compra que já seguiu a isca desce de volta na olhada seguinte, com ela ainda no book.
    high = bid_order(526_127, 10, 744_901, lot_id=15)
    proposed = engine.plan(snap(book, lots, wallet=RICH, robot=[high], trend=FLAT))
    cancel, post = proposed.actions[:2]
    assert (cancel.listing_id, post.after, post.unit) == (526_127, 526_127, 681_014)
    assert post.reason == "compra acima do necessário"
    # Mais de 1% abaixo da venda ainda se disputa (linha: 745.000 - 1% = 737.550).
    fair = [*book[:2], o(Side.BID, 10, 737_000, "r2"), book[3]]
    assert competitive_unit(fair, Side.BID, 10) == 737_001


def test_an_ask_glued_to_the_highest_bid_is_bait_too() -> None:
    # O espelho: venda a 705.000 com lance a 700.000 não puxa as nossas vendas para 704.999.
    book = [o(Side.ASK, 10, 705_000, "isca"), o(Side.ASK, 10, 760_000, "a"),
            o(Side.BID, 10, 700_000, "r")]  # fmt: skip
    assert competitive_unit(book, Side.ASK, 10) == 759_999
    # Sem nenhuma venda fora da linha, a nossa fica nela (700.000 + 1%).
    assert competitive_unit([book[0], book[2]], Side.ASK, 10) == 707_000


def test_an_ask_left_far_below_the_top_climbs_back_to_its_rung() -> None:
    # O rival de 750k da venda saiu: o próximo está em 819k. A mais barata volta ao topo e a de
    # cima ao seu degrau da escada (+1%), não as duas no mesmo lugar.
    lots = [Lot(i, 10, LotState.SELLING, 681_015, None, 500 + i, "teste", None, 0.0, 0.0)
            for i in (1, 2)]  # fmt: skip
    book = [o(Side.ASK, 10, 819_000, "a"), o(Side.BID, 10, 700_000, "r")]
    robot = [ask_order(501, 10, 750_000, lot_id=1), ask_order(502, 10, 768_750, lot_id=2)]
    no_gold = Wallet(gold=30_000_000, diamonds=323)  # sem ouro de giro: nenhuma compra nova
    proposed = engine.plan(snap(book, lots, wallet=no_gold, robot=robot, trend=FLAT))
    reposts = {a.after: a for a in proposed.actions if a.kind is Kind.POST and a.after}
    assert reposts[501].unit == 818_999
    assert reposts[502].unit == math.ceil(818_999 * 1.01) == 827_189
    assert {a.reason for a in reposts.values()} == {"venda abaixo do necessário"}
    allowed, refused = guard.check(proposed, snap(book, lots, wallet=no_gold, robot=robot,
                                                  trend=FLAT))  # fmt: skip
    assert not refused and len(allowed) == 4
    # Até 1% abaixo: fica.
    calm = [ask_order(501, 10, 818_999 - 8_000, lot_id=1)]
    proposed = engine.plan(snap(book, lots[:1], wallet=no_gold, robot=calm, trend=FLAT))
    assert not [a for a in proposed.actions if a.listing_id == 501]


# --- sem vai e vem (30/11) ----------------------------------------------------------------------
# Madrugada de 29-30/11: 61 cancelamentos de venda para 10 vendas. A escada parava na 10ª linha da
# página 1, os degraus de cima iam todos para o mesmo preço colado nela, e qualquer venda nova de
# rival abaixo empurrava as nossas para a linha 11 (cancela e reposta 3 por olhada).


def ladder_book() -> list[ExchangeOrder]:
    asks = [o(Side.ASK, 10, 720_000 + 2_000 * i, f"r{i}") for i in range(10)]  # até 738k
    return [*asks, o(Side.BID, 10, 650_000, "b")]


def test_ladder_stops_at_the_seventh_row_and_never_stacks() -> None:
    proposed = engine.plan(snap(ladder_book(), [lot(1, 100, 600_000)], wallet=RICH, trend=FLAT))
    units = [a.unit for a in proposed.actions if a.side is Side.ASK]
    # 7ª linha = 732.000: o teto é 731.999. Uma escada por tamanho (30/11): o 1º de cada tamanho
    # no topo; o 2º de 10 no degrau +1% (727.199), o 3º achatado no teto e o 4º espera; o 2º de 50
    # já não cabe no lote de 100; o 2º de 5 (10 por lado, 15/12) no degrau dele.
    assert units == [719_999, 719_999, 727_199, 731_999, 719_999, 727_199]
    assert any(n.startswith("escada cheia") for n in proposed.notes)


def test_each_size_keeps_one_sell_at_the_ceiling_and_waits_after_it() -> None:
    # Duas vendas de 10 já no topo e achatada no teto: a 3ª de 10 espera ("escada cheia"); os
    # outros tamanhos têm a sua própria escada e entram no topo da classe.
    lots = [lot(1, 20, 600_000, LotState.SELLING), lot(2, 100, 600_000)]
    robot = [ask_order(801, 10, 719_999, lot_id=1), ask_order(802, 10, 731_999, lot_id=1)]
    proposed = engine.plan(snap(ladder_book(), lots, wallet=RICH, robot=robot, trend=FLAT))
    new = [(a.diamonds, a.unit) for a in proposed.actions
           if a.kind is Kind.POST and a.side is Side.ASK and not a.after]  # fmt: skip
    assert (10, 734_399) not in new and not [d for d, _ in new if d == 10]
    assert sorted(d for d, _ in new if d != 10) == [5, 5, 50]
    assert any(n.startswith("escada cheia") for n in proposed.notes)


def test_a_new_rival_below_no_longer_pushes_our_asks_off_page_one() -> None:
    # O motor posta a escada; na olhada seguinte entra uma venda de rival abaixo das nossas.
    first = engine.plan(snap(ladder_book(), [lot(1, 20, 600_000)], wallet=RICH, trend=FLAT))
    asks = [a for a in first.actions if a.side is Side.ASK]
    assert len(asks) == 2
    robot = [ask_order(700 + i, a.diamonds, a.unit, lot_id=10 + i) for i, a in enumerate(asks)]
    lots = [Lot(10 + i, a.diamonds, LotState.SELLING, 600_000, None, 700 + i, "teste", None,
                0.0, 0.0) for i, a in enumerate(asks)]  # fmt: skip
    book = [*ladder_book(), o(Side.ASK, 10, 721_000, "novo")]
    no_gold = Wallet(gold=30_000_000, diamonds=323)
    proposed = engine.plan(snap(book, lots, wallet=no_gold, robot=robot, trend=FLAT))
    # Com a escada na 10ª linha a 2ª venda ia a 737.999 e, com o rival novo, para a linha 11
    # (cancela e reposta); na 7ª ela só desce para a 8ª e fica.
    assert not [a for a in proposed.actions if a.kind is Kind.CANCEL]


def aged(order: RobotOrder, minutes: float) -> RobotOrder:
    return replace(order, created_ms=int((NOW - minutes * 60) * 1000))


def test_fresh_orders_do_not_move() -> None:
    cheap = [o(Side.ASK, 3, 700_000 + i, f"r{i}") for i in range(12)]
    mine = RobotOrder(listing_id=55, side=Side.ASK, diamonds=10, gold=7_600_000, lot_id=1,
                      expires_ms=int((NOW + 10 * 3600) * 1000))  # fmt: skip
    book = [*cheap, o(Side.ASK, 10, 760_000, "mear", id=55, mine=True), o(Side.BID, 5, 600_000)]
    lots = [lot(1, 10, 650_000, LotState.SELLING)]
    fresh = engine.plan(snap(book, lots, robot=[aged(mine, 10)]))
    assert not [a for a in fresh.actions if a.listing_id == 55]  # venda com 10 min: fica
    old = engine.plan(snap(book, lots, robot=[aged(mine, 31)]))
    assert next(a for a in old.actions if a.listing_id == 55).reason == "saiu da página 1"
    # Compra: 10 min.
    rebuy = [lot(6, 10, 659_999, LotState.BUYING, sale=799_999)]
    bid = bid_order(70, 10, 655_001, lot_id=6)
    early = engine.plan(snap(rebuy_book(666_000), rebuy, wallet=RICH, robot=[aged(bid, 5)],
                             trend=FLAT))  # fmt: skip
    assert not [a for a in early.actions if a.listing_id == 70]
    late = engine.plan(snap(rebuy_book(666_000), rebuy, wallet=RICH, robot=[aged(bid, 11)],
                            trend=FLAT))  # fmt: skip
    assert next(a for a in late.actions if a.listing_id == 70).reason == "perdeu o topo da compra"


def test_an_ask_steps_up_only_past_three_percent_after_an_hour() -> None:
    lots = [Lot(1, 10, LotState.SELLING, 681_015, None, 501, "teste", None, 0.0, 0.0)]
    book = [o(Side.ASK, 10, 819_000, "a"), o(Side.BID, 10, 700_000, "r")]
    no_gold = Wallet(gold=30_000_000, diamonds=323)

    def moves(order: RobotOrder) -> list[Action]:
        proposed = engine.plan(snap(book, lots, wallet=no_gold, robot=[order], trend=FLAT))
        return [a for a in proposed.actions if 501 in (a.listing_id, a.after)]

    assert not moves(ask_order(501, 10, 800_000, lot_id=1))  # 2,4% abaixo do degrau: fica
    far = ask_order(501, 10, 790_000, lot_id=1)  # 3,7% abaixo
    assert not moves(aged(far, 30))
    post = next(a for a in moves(aged(far, 61)) if a.kind is Kind.POST)
    assert (post.unit, post.reason) == (818_999, "venda abaixo do necessário")


def test_price_war_stops_chasing_after_three_moves_in_the_hour() -> None:
    rebuy = [lot(6, 10, 659_999, LotState.BUYING, sale=799_999)]
    war = {(Side.BID, 10): engine.MAX_MOVES_HOUR}
    s = replace(snap(rebuy_book(666_000), rebuy, wallet=RICH, robot=[bid_order(70, 10, 655_001,
                                                                              lot_id=6)],
                     trend=FLAT), moves_last_hour=war)  # fmt: skip
    proposed = engine.plan(s)
    assert not [a for a in proposed.actions if a.listing_id == 70]
    assert any(n.startswith("guerra de +1: compra de 10💎") for n in proposed.notes)
    # Renovar a que vai vencer continua valendo.
    expiring = replace(bid_order(70, 10, 666_001, lot_id=6), expires_ms=int((NOW + 600) * 1000))
    renew = engine.plan(replace(s, robot_orders=(expiring,)))
    assert next(a for a in renew.actions if a.listing_id == 70).reason == "vence em menos de 30 min"
    # Descer a compra que ficou cara também (a isca saiu).
    lots = [lot(15, 10, 750_267, LotState.BUYING, sale=750_268)]
    book = [o(Side.ASK, 10, 745_000, "a"), o(Side.BID, 10, 681_010, "r")]
    high = replace(snap(book, lots, wallet=RICH, robot=[bid_order(9, 10, 744_901, lot_id=15)],
                        trend=FLAT), moves_last_hour=war)  # fmt: skip
    step_back = engine.plan(high)
    assert next(a for a in step_back.actions if a.listing_id == 9).reason == (
        "compra acima do necessário"
    )


def test_guard_caps_actions_and_cancels_per_hour() -> None:
    robot = [bid_order(61, 10, 655_001, lot_id=41)]
    lots = [lot(41, 10, 659_999, LotState.BUYING, sale=799_999)]
    pair = [Action(Kind.CANCEL, Side.BID, 10, 655_001, "t", lot_id=41, listing_id=61),
            Action(Kind.POST, Side.BID, 10, 666_001, "t", lot_id=41, after=61)]  # fmt: skip
    s = snap(rebuy_book(666_000), lots, wallet=RICH, robot=robot, trend=FLAT)
    allowed, refused = guard.check(Plan(tuple(pair), (), {}), s)
    assert len(allowed) == 2 and not refused
    allowed, refused = guard.check(Plan(tuple(pair), (), {}), replace(s, cancels_last_hour=12))
    assert allowed == []
    assert {(r.code, r.detail) for r in refused} == {("G7", "limite de 12 cancelamentos por hora")}
    fresh = [Action(Kind.POST, Side.BID, 10, 666_010 + i, "novo") for i in range(3)]
    allowed, refused = guard.check(Plan(tuple(fresh), (), {}), replace(s, actions_last_hour=38))
    assert len(allowed) == 2
    assert [(r.code, r.detail) for r in refused] == [("G7", "limite de 40 ações por hora")]


# --- ouro da recompra antes do ouro novo (30/11) ------------------------------------------------
# A compra de 5💎 com sobra de ouro segurava o ouro de que o lote 2 precisava para a recompra.


def test_a_fresh_gold_bid_gives_way_to_a_rebuy_without_gold() -> None:
    waiting = lot(6, 10, 659_999, LotState.BUYING, sale=799_999)
    fresh_lot = Lot(90, 5, LotState.BUYING, None, None, 80, "compra", None, 0.0, 0.0)
    robot = [bid_order(80, 5, 666_002, lot_id=90)]
    tight = Wallet(gold=34_000_000, diamonds=323)  # 4M de giro: não paga a recompra de 6,66M
    s = snap(rebuy_book(666_000), [waiting, fresh_lot], wallet=tight, robot=robot, trend=FLAT)
    proposed = engine.plan(s)
    cancel, post = proposed.actions[:2]
    assert (cancel.kind, cancel.listing_id, cancel.reason) == (
        Kind.CANCEL, 80, "ouro para a recompra do lote 6")  # fmt: skip
    # A recompra traz os 10 vendidos (13/12), com o ouro livre mais o da compra nova.
    assert (post.kind, post.lot_id, post.diamonds, post.unit, post.after) == (
        Kind.POST, 6, 10, 666_001, 80)  # fmt: skip
    allowed, refused = guard.check(proposed, s)
    assert allowed[:2] == [cancel, post] and not refused
    # Uma recompra de lote vendido nunca sai para dar lugar a outra coisa que não seja lote maior.
    rebuy_lot = lot(91, 5, 659_999, LotState.BUYING, sale=799_999)
    rebuy_lot = replace(rebuy_lot, listing_id=81)
    s2 = snap(rebuy_book(666_000), [waiting, rebuy_lot], wallet=tight,
              robot=[bid_order(81, 5, 666_002, lot_id=91)], trend=FLAT)  # fmt: skip
    assert not [a for a in engine.plan(s2).actions if a.listing_id == 81]


def test_fresh_gold_waits_for_the_rebuys_that_cannot_post_yet() -> None:
    big = lot(7, 50, 659_999, LotState.BUYING, sale=700_000)  # recompra de ~33M
    wallet = Wallet(gold=40_000_000, diamonds=323)  # 10M de giro
    proposed = engine.plan(snap(rebuy_book(666_000), [big], wallet=wallet, trend=FLAT))
    assert not [a for a in proposed.actions if a.side is Side.BID]
    assert any(n.startswith("ouro guardado para as recompras") for n in proposed.notes)
    # Sem recompra esperando, o mesmo ouro abre compras novas.
    free = engine.plan(snap(rebuy_book(666_000), [], wallet=wallet, trend=FLAT))
    assert [a for a in free.actions if a.side is Side.BID]


def test_fresh_gold_waits_for_the_keys_still_to_buy() -> None:
    # Chaves primeiro (dono, 20/12): o ouro que as chaves ainda vão usar até as 400 não abre compra
    # nova de cristal.
    wallet = Wallet(gold=40_000_000, diamonds=323)  # 10M de giro
    s = replace(snap(rebuy_book(666_000), [], wallet=wallet, trend=FLAT), held_gold=9_000_000)
    proposed = engine.plan(s)
    assert not [a for a in proposed.actions if a.side is Side.BID]
    assert "ouro guardado para as chaves (9.000.000)" in proposed.notes
    # Com ouro para os dois, a compra nova sai.
    richer = replace(s, held_gold=1_000_000)
    assert [a for a in engine.plan(richer).actions if a.side is Side.BID]


def test_guard_lets_a_renewal_through_the_cancel_cap() -> None:
    robot = [bid_order(61, 10, 666_001, lot_id=41)]
    lots = [lot(41, 10, 659_999, LotState.BUYING, sale=799_999)]
    renew = [
        Action(Kind.CANCEL, Side.BID, 10, 666_001, engine.RENEW_REASON, lot_id=41, listing_id=61),
        Action(Kind.POST, Side.BID, 10, 666_002, engine.RENEW_REASON, lot_id=41, after=61),
    ]
    s = snap(rebuy_book(666_000), lots, wallet=RICH, robot=robot, trend=FLAT)
    allowed, refused = guard.check(Plan(tuple(renew), (), {}), replace(s, cancels_last_hour=12))
    assert len(allowed) == 2 and not refused


# --- o lote caro primeiro (30/11) ---------------------------------------------------------------
# Dono: "não tem como a gente ficar segurando o cristal pra sempre". Os lotes de 745-750k nunca
# ganhavam vaga com o mais barato primeiro, mesmo com o mercado acima do custo deles.


def test_the_dearest_lot_that_still_profits_sells_first() -> None:
    lots = [lot(1, 10, 660_000), lot(2, 10, 715_000), lot(3, 10, 760_000)]
    proposed = engine.plan(snap(simple_book(), lots, wallet=RICH, trend=FLAT))
    first = next(a for a in proposed.actions if a.side is Side.ASK)
    # Topo a 717.999: o de 760k não tem lucro ali; o de 715k tem e é o mais caro com lucro.
    assert (first.lot_id, first.unit) == (2, 717_999)


def test_every_idle_lot_above_the_market_starts_the_pivot_clock() -> None:
    # O lote caro que nunca ganhava vaga nunca travava, e o pivô de venda (prejuízo aceito depois
    # de 72 h com o mercado caindo) nunca o alcançava.
    lots = [lot(1, 10, 660_000), lot(3, 50, 760_000)]
    proposed = engine.plan(snap(simple_book(), lots, wallet=RICH, trend=FLAT))
    assert proposed.flags[3] is True and proposed.flags[1] is False


def test_with_no_lot_in_profit_the_one_that_may_pivot_sells_at_a_loss() -> None:
    old = NOW - 80 * 3600  # travado há 80 h
    lots = [lot(1, 10, 740_000), replace(lot(2, 10, 730_000), flag_since=old)]
    falling = Trend(per_day=-0.03, down_days=3)
    proposed = engine.plan(snap(simple_book(), lots, wallet=RICH, trend=falling))
    ask = next(a for a in proposed.actions if a.side is Side.ASK)
    assert ask.lot_id == 2 and ask.pivot  # o travado vende com até 5% de prejuízo
    assert ask.unit >= math.ceil(730_000 * (1 - engine.PIVOT_SELL_LOSS))


# --- lucro em ouro (30/11) -----------------------------------------------------------------------
# Dono: "o script do keeper lucra em diamante, vamos lucrar em ouro agora pra equilibrar". A sobra
# de cada volta virava compra nova de cristal; com a chave ligada ela fica em ouro.


def test_gold_profit_keeps_the_spare_gold_and_still_rebuys() -> None:
    wallet = Wallet(gold=50_000_000, diamonds=323)  # 20M de giro, nenhuma recompra esperando
    crystal = engine.plan(snap(rebuy_book(666_000), [], wallet=wallet, trend=FLAT))
    first = next(a for a in crystal.actions if a.side is Side.BID)
    assert first.reason == "comprar com ouro de giro"
    gold = engine.plan(replace(snap(rebuy_book(666_000), [], wallet=wallet, trend=FLAT),
                               gold_profit=True))  # fmt: skip
    assert not [a for a in gold.actions if a.side is Side.BID]
    assert "lucro em ouro: a sobra fica em ouro, sem compra nova de cristal" in gold.notes
    # A recompra do lote vendido segue: é ela que fecha a volta e deixa a diferença em ouro.
    sold = lot(6, 10, 659_999, LotState.BUYING, sale=799_999)
    s = replace(snap(rebuy_book(666_000), [sold], wallet=wallet, trend=FLAT), gold_profit=True)
    (post,) = [a for a in engine.plan(s).actions if a.side is Side.BID]
    assert (post.kind, post.lot_id, post.diamonds, post.unit) == (Kind.POST, 6, 10, 666_001)


def test_gold_profit_cancels_the_open_fresh_bid_and_leaves_the_rebuy() -> None:
    fresh_lot = Lot(90, 5, LotState.BUYING, None, None, 80, "compra", None, 0.0, 0.0)
    rebuy_lot = replace(lot(91, 10, 659_999, LotState.BUYING, sale=799_999), listing_id=81)
    robot = [bid_order(80, 5, 666_001, lot_id=90), bid_order(81, 10, 666_001, lot_id=91),
             replace(bid_order(82, 5, 666_001, lot_id=0), lot_id=None)]  # fmt: skip
    s = replace(snap(rebuy_book(666_000), [fresh_lot, rebuy_lot], wallet=RICH, robot=robot,
                     trend=FLAT), gold_profit=True)  # fmt: skip
    proposed = engine.plan(s)
    cancels = [(a.kind, a.listing_id, a.reason) for a in proposed.actions]
    assert cancels == [(Kind.CANCEL, 80, engine.GOLD_PROFIT_REASON),
                       (Kind.CANCEL, 82, engine.GOLD_PROFIT_REASON)]  # fmt: skip
    allowed, refused = guard.check(proposed, s)
    assert len(allowed) == 2 and not refused


# --- lucro em cristal (02/12; ordem separada desde 13/12) ---------------------------------------
# Dono: "eu vendo cristal caro e compro barato. O lucro fica em cristal." A recompra traz o mesmo
# cristal que vendeu e o ouro a mais fica de crédito nos lotes; o crédito junto compra cristal numa
# ordem própria de 10 (ou 5) no topo.


def test_rebuy_brings_back_the_same_crystal_in_both_profit_modes() -> None:
    sold = lot(6, 10, 716_006, LotState.BUYING, sale=799_999)
    s = snap(rebuy_book(720_000), [sold], wallet=RICH, trend=FLAT)
    proposed = engine.plan(s)
    post = next(a for a in proposed.actions if a.lot_id == 6)
    assert (post.kind, post.diamonds, post.unit) == (Kind.POST, 10, 720_001)
    assert post.reason == "recomprar lote 6 (vendido a 799999)"
    allowed, refused = guard.check(proposed, s)
    # As compras com ouro de giro além das 6 ações do ciclo esperam; a recompra não.
    assert post in allowed and not [r for r in refused if r.action.lot_id == 6]
    gold = engine.plan(replace(s, gold_profit=True))
    assert next(a for a in gold.actions if a.lot_id == 6).diamonds == 10


def test_a_rebuy_that_lost_the_top_reposts_with_the_same_crystal() -> None:
    mine = bid_order(70, 11, 715_001, lot_id=6)  # recompra inchada de antes de 13/12
    sold = replace(lot(6, 10, 716_006, LotState.BUYING, sale=799_999), listing_id=70)
    tight = Wallet(gold=31_000_000, diamonds=323)
    s = snap(rebuy_book(720_000), [sold], wallet=tight, robot=[mine], trend=FLAT)
    proposed = engine.plan(s)
    cancel, post = proposed.actions
    assert (cancel.kind, cancel.listing_id) == (Kind.CANCEL, 70)
    assert (post.diamonds, post.unit, post.after) == (10, 720_001, 70)
    allowed, refused = guard.check(proposed, s)
    assert cancel in allowed and post in allowed and not refused


def test_the_guard_takes_only_the_lot_size_outside_the_standard_sizes() -> None:
    sold = lot(6, 7, 716_006, LotState.BUYING, sale=799_999)  # 7💎 de uma tomada
    s = snap(rebuy_book(720_000), [sold], wallet=RICH, trend=FLAT)

    def refused(action: Action, where: Snapshot = s) -> list[tuple[str, str]]:
        return [(r.code, r.detail) for r in guard.check(Plan((action,), (), {}), where)[1]]

    ok = Action(Kind.POST, Side.BID, 7, 720_001, "x", lot_id=6)
    assert refused(ok) == []
    assert next(a for a in engine.plan(s).actions if a.lot_id == 6).diamonds == 7
    # Maior que o lote (a recompra inchada de 02 a 13/12) não passa mais.
    assert refused(replace(ok, diamonds=8)) == [("G8", "tamanho 8 fora de 5/10/15/50")]
    fresh = replace(ok, lot_id=None)  # compra com ouro novo: só 5/10/15/50
    assert refused(fresh) == [("G8", "tamanho 7 fora de 5/10/15/50")]


def test_the_rebuy_gold_and_the_lot_credit_stay_out_of_fresh_buys() -> None:
    lots = [lot(6, 10, 716_006, LotState.BUYING, sale=799_999),
            replace(lot(7, 10, 716_000), credit_gold=500_000)]  # fmt: skip
    assert engine.reserved_gold(lots) == 7_999_990 + 500_000
    assert engine.reserved_gold(lots, skip=[6]) == 500_000


def credited(credits: Sequence[int]) -> list[Lot]:
    return [replace(lot(40 + i, 5, 700_000 + i), credit_gold=c) for i, c in enumerate(credits)]


def test_the_lot_credit_buys_crystal_in_its_own_order() -> None:
    # 14,7M de crédito parado em 40 lotes em 13/12; aqui 8M em quatro lotes paga 10💎 a 720.001.
    lots = credited([2_500_000, 2_500_000, 2_000_000, 1_000_000])
    s = snap(rebuy_book(720_000), lots, wallet=RICH, trend=FLAT)
    proposed = engine.plan(s)
    profit = [a for a in proposed.actions if a.reason == engine.PROFIT_REASON]
    assert [(a.diamonds, a.unit, a.lot_id, a.origin) for a in profit] == [
        (10, 720_001, None, engine.PROFIT_BUY_ORIGIN)]  # fmt: skip
    allowed, refused = guard.check(proposed, s)
    assert profit[0] in allowed and not [r for r in refused if r.action is profit[0]]
    # Crédito que não paga 10 paga 5; o que não paga nem 5 espera.
    five = engine.plan(snap(rebuy_book(720_000), credited([4_000_000]), wallet=RICH, trend=FLAT))
    assert [a.diamonds for a in five.actions if a.reason == engine.PROFIT_REASON] == [5]
    none = engine.plan(snap(rebuy_book(720_000), credited([3_000_000]), wallet=RICH, trend=FLAT))
    assert not [a for a in none.actions if a.reason == engine.PROFIT_REASON]
    # Lucro em ouro: o crédito fica em ouro.
    gold = engine.plan(replace(s, gold_profit=True))
    assert not [a for a in gold.actions if a.reason == engine.PROFIT_REASON]


def test_the_profit_order_never_spends_what_a_waiting_rebuy_needs() -> None:
    # 8M de crédito, mas só 8,5M livres e uma recompra de 10💎 esperando que a venda pagou com 8M.
    waiting = lot(6, 10, 716_006, LotState.BUYING, sale=799_999)
    lots = [waiting, *credited([8_000_000])]
    tight = Wallet(gold=38_500_000, diamonds=323)
    s = snap(rebuy_book(720_000), lots, wallet=tight, trend=FLAT)
    proposed = engine.plan(s)
    assert [a.lot_id for a in proposed.actions if a.side is Side.BID] == [6]
    assert not [a for a in proposed.actions if a.reason == engine.PROFIT_REASON]


def test_open_profit_orders_hold_their_credit_and_stop_at_two() -> None:
    profit_lot = Lot(90, 10, LotState.BUYING, None, None, 80, engine.PROFIT_BUY_ORIGIN, None, 0.0,
                     0.0)  # fmt: skip
    robot = [bid_order(80, 10, 720_001, lot_id=90)]
    lots = [profit_lot, *credited([9_000_000, 7_000_000])]  # 16M - 7,2M presos = 8,8M livres
    s = snap(rebuy_book(720_000), lots, wallet=RICH, robot=robot, trend=FLAT)
    assert engine.profit_engaged(s.lots, s.robot_orders) == 7_200_010
    proposed = engine.plan(s)
    assert [a.diamonds for a in proposed.actions if a.reason == engine.PROFIT_REASON] == [10]
    second = replace(lots[0], id=91, listing_id=81)
    full = replace(s, lots=(*lots, second),
                   robot_orders=(*robot, bid_order(81, 10, 720_002, lot_id=91)))  # fmt: skip
    assert not [a for a in engine.plan(full).actions if a.reason == engine.PROFIT_REASON]


def test_a_profit_order_that_lost_the_top_keeps_its_origin() -> None:
    profit_lot = Lot(90, 10, LotState.BUYING, None, None, 80, engine.PROFIT_BUY_ORIGIN, None, 0.0,
                     0.0)  # fmt: skip
    robot = [bid_order(80, 10, 715_001, lot_id=90)]
    s = snap(rebuy_book(720_000), [profit_lot, *credited([8_000_000])], wallet=RICH, robot=robot,
             trend=FLAT)  # fmt: skip
    post = next(a for a in engine.plan(s).actions if a.after == 80)
    assert (post.unit, post.origin) == (720_001, engine.PROFIT_BUY_ORIGIN)


# --- venda em 10 e 50 juntando lotes (13/12) -----------------------------------------------------
# Em 13/12 o estoque era 27 lotes de 5 em 31: venda de 10 só saía de 3 lotes e a de 50 de nenhum.


def test_a_stock_of_fives_sells_in_tens_and_fifty_by_joining_lots() -> None:
    lots = [lot(10 + i, 5, 690_000 + 1_000 * i) for i in range(20)]  # 100💎, custo 690k a 709k
    s = snap(simple_book(), lots, wallet=RICH, trend=FLAT)
    proposed = engine.plan(s)
    asks = [a for a in proposed.actions if a.side is Side.ASK]
    assert [a.diamonds for a in asks] == [10, 50, 10, 10, 5, 10, 5]
    # Os mais caros primeiro (como a venda de um lote só), inteiros.
    assert asks[0].parts == ((29, 5), (28, 5)) and asks[0].lot_id == 29
    assert asks[0].reason == "vender 10💎 juntando os lotes 29, 28 (custo médio 708500)"
    assert sum(n for a in asks for _, n in a.parts) == 90
    assert asks[-1].parts == () and asks[-1].diamonds == 5  # a de 5 sai de um lote só
    allowed, refused = guard.check(proposed, s)
    # 6 ações por ciclo: a 7ª venda fica para a olhada seguinte.
    assert all(a in allowed for a in asks[:6])
    assert [r.action for r in refused if r.action.side is Side.ASK] == asks[6:]


def test_joining_takes_only_lots_with_profit_at_the_top() -> None:
    # Topo a 717.999: o lote de 720k não entra na junção (custo + 1 acima do topo).
    lots = [lot(1, 5, 720_000), lot(2, 5, 700_000), lot(3, 5, 650_000)]
    proposed = engine.plan(snap(simple_book(), lots, wallet=RICH, trend=FLAT))
    ten = next(a for a in proposed.actions if a.side is Side.ASK and a.diamonds == 10)
    assert ten.parts == ((2, 5), (3, 5)) and ten.unit == 717_999
    # Só um lote de 5 com lucro no topo: a venda de 10 não sai (a de 5 sai dele). O de 720k vai
    # sozinho no 2º degrau dos 5 (10 por lado, 15/12), acima do custo.
    alone = engine.plan(snap(simple_book(), lots[:2], wallet=RICH, trend=FLAT))
    sells = [(a.diamonds, a.lot_id, a.unit) for a in alone.actions if a.side is Side.ASK]
    assert sells == [(5, 2, 717_999), (5, 1, 727_202)]


def test_the_guard_checks_every_part_of_a_joined_sale() -> None:
    lots = [lot(1, 5, 700_000), lot(2, 5, 650_000)]
    s = snap(simple_book(), lots, wallet=RICH, trend=FLAT)

    def refused(action: Action) -> list[tuple[str, str]]:
        return [(r.code, r.detail) for r in guard.check(Plan((action,), (), {}), s)[1]]

    ok = Action(Kind.POST, Side.ASK, 10, 717_999, "x", lot_id=1, parts=((1, 5), (2, 5)))
    assert refused(ok) == []
    cheap = [("G1", "lote 1 sem lucro a 700000 (custo 700000)")]
    assert refused(replace(ok, unit=700_000)) == cheap
    assert refused(replace(ok, parts=((1, 5), (2, 6)))) == [("G1", "as partes não somam a venda")]
    assert refused(replace(ok, parts=((1, 5), (3, 5)))) == [("G1", "lote 3 não está em estoque")]
    assert refused(replace(ok, parts=((1, 10),))) == [("G1", "lote 1 menor que a parte")]
    assert refused(replace(ok, pivot=True)) == [("G1", "venda que junta lotes não pivota")]


# --- ordem cruzada (13/12) -----------------------------------------------------------------------
# Estudo de 08 a 13/12: tomar ordem dos outros para fechar recompra perde ~12% por 💎; só vale a
# ordem do lado errado do book. Lance de verdade = o que tem mais de 30💎 de rivais nos 2,5% abaixo.


def crossed_book(*extra: ExchangeOrder) -> list[ExchangeOrder]:
    return [
        o(Side.ASK, 10, 760_000, "a1"), o(Side.ASK, 20, 765_000, "a2"),
        o(Side.ASK, 15, 770_000, "a3"),
        o(Side.BID, 20, 720_000, "b1"), o(Side.BID, 15, 715_000, "b2"),
        o(Side.BID, 10, 712_000, "b3"),
        *extra,
    ]  # fmt: skip


def test_a_sale_below_the_real_bid_is_taken() -> None:
    cheap = o(Side.ASK, 10, 700_000, "pressa", id=5_001)
    s = snap(crossed_book(cheap), wallet=RICH, trend=FLAT)
    proposed = engine.plan(s)
    take = proposed.actions[0]
    assert (take.kind, take.side, take.listing_id, take.diamonds, take.gold, take.seller) == (
        Kind.TAKE, Side.BID, 5_001, 10, 7_000_000, "pressa")  # fmt: skip
    assert take.reason == "venda de pressa abaixo do lance de verdade (720.000)"
    allowed, refused = guard.check(proposed, s)
    assert allowed[0] == take and not [r for r in refused if r.action is take]


def test_crossed_orders_only() -> None:
    # Venda acima do lance de verdade (o resto do book) não é tomada.
    fair = snap(crossed_book(o(Side.ASK, 10, 721_000, "x")), wallet=RICH, trend=FLAT)
    assert not [a for a in engine.plan(fair).actions if a.kind is Kind.TAKE]
    # Lance solto (sem companhia) acima dela não é nível de verdade: 722k sozinho, 30💎 nos 2,5%.
    loose = snap([o(Side.ASK, 10, 760_000, "a"), o(Side.BID, 10, 760_500, "solto"),
                  o(Side.BID, 30, 700_000, "b"), o(Side.ASK, 10, 730_000, "x")],
                 wallet=RICH, trend=FLAT)  # fmt: skip
    assert not [a for a in engine.plan(loose).actions if a.kind is Kind.TAKE]


def test_no_take_from_friends_the_account_whales_or_far_from_the_book() -> None:
    def takes(*extra: ExchangeOrder, **kw: object) -> list[Action]:
        s = replace(snap(crossed_book(*extra), wallet=RICH, trend=FLAT), **kw)  # type: ignore[arg-type]
        return [a for a in engine.plan(s).actions if a.kind is Kind.TAKE]

    assert takes(o(Side.ASK, 10, 700_000, "Acais"), friends=frozenset({"acais"})) == []
    assert takes(o(Side.ASK, 10, 700_000, "dono", mine=True)) == []
    assert takes(o(Side.ASK, 51, 700_000, "baleia")) == []
    assert takes(o(Side.ASK, 10, 1, "presente")) == []  # 1 de ouro: presente entre contas
    assert takes(o(Side.ASK, 10, 700_000, "x"), gold_profit=True) == []
    assert takes(o(Side.ASK, 10, 700_000, "x"), takes_last_hour=engine.TAKE_PER_HOUR) == []
    assert takes(o(Side.ASK, 10, 700_000, "x"), takes_today=engine.TAKE_PER_DAY) == []
    assert takes(o(Side.ASK, 10, 700_000, "x"),
                 knobs=engine.Knobs(paused=frozenset({Side.BID}))) == []  # fmt: skip
    assert len(takes(o(Side.ASK, 10, 700_000, "x"))) == 1


def test_a_take_never_uses_the_gold_of_a_waiting_rebuy() -> None:
    waiting = lot(6, 10, 700_000, LotState.BUYING, sale=799_999)
    tight = Wallet(gold=12_000_000, diamonds=323)  # 12M livres, 8M da venda esperando a recompra
    s = replace(snap(crossed_book(o(Side.ASK, 10, 700_000, "x")), [waiting], wallet=tight,
                     trend=FLAT), base=Base(0, 0))  # fmt: skip
    assert not [a for a in engine.plan(s).actions if a.kind is Kind.TAKE]


def test_a_bid_above_the_real_ask_is_sold_into_from_profitable_stock() -> None:
    rich_bid = o(Side.BID, 10, 780_000, "compra_cara", id=6_001)
    lots = [lot(1, 5, 790_000), lot(2, 5, 760_000), lot(3, 5, 740_000)]
    s = snap(crossed_book(rich_bid), lots, wallet=RICH, trend=FLAT)
    proposed = engine.plan(s)
    take = proposed.actions[0]
    assert (take.kind, take.side, take.listing_id, take.diamonds, take.gold) == (
        Kind.TAKE, Side.ASK, 6_001, 10, 7_800_000)  # fmt: skip
    # O lote de 790k não tem lucro a 780k: entram os dois de baixo, o mais caro primeiro.
    assert take.parts == ((2, 5), (3, 5)) and take.lot_id == 2
    allowed, refused = guard.check(proposed, s)
    assert allowed[0] == take and not [r for r in refused if r.action is take]
    # Sem cristal com lucro no lance, nada.
    poor = snap(crossed_book(rich_bid), [lot(1, 10, 790_000)], wallet=RICH, trend=FLAT)
    assert not [a for a in engine.plan(poor).actions if a.kind is Kind.TAKE]


def test_the_guard_rechecks_a_take_against_the_book() -> None:
    cheap = o(Side.ASK, 10, 700_000, "pressa", id=5_001)
    s = snap(crossed_book(cheap), wallet=RICH, trend=FLAT)
    take = next(a for a in engine.plan(s).actions if a.kind is Kind.TAKE)

    def refused(action: Action, where: Snapshot = s) -> list[tuple[str, str]]:
        return [(r.code, r.detail) for r in guard.check(Plan((action,), (), {}), where)[1]]

    assert refused(take) == []
    gone = snap(crossed_book(), wallet=RICH, trend=FLAT)
    assert refused(take, gone) == [("G11", "ordem que não está no book")]
    assert refused(replace(take, total=6_900_000)) == [
        ("G11", "a ordem não tem mais os números que o motor viu")]  # fmt: skip
    assert refused(take, replace(s, takes_today=engine.TAKE_PER_DAY)) == [
        ("G11", "limite de 6 tomadas por dia")]  # fmt: skip
    assert refused(take, replace(s, friends=frozenset({"pressa"}))) == [("G11", "ordem de amigo")]
    poor = replace(s, wallet=Wallet(gold=36_000_000, diamonds=323))  # 6M livres
    assert refused(take, poor) == [("G3", "sem ouro livre para levar a venda")]
    two = guard.check(Plan((take, take), (), {}), s)
    assert len(two[0]) == 1 and [(r.code, r.detail) for r in two[1]] == [
        ("G11", "uma tomada por ciclo")]  # fmt: skip


# --- cérebro (F5): botões com faixa e validade --------------------------------------------------


def with_knobs(s: Snapshot, **kw: object) -> Snapshot:
    return replace(s, knobs=engine.Knobs(**kw))  # type: ignore[arg-type]


def test_default_knobs_change_nothing() -> None:
    s = snap(simple_book(), [lot(1, 200, 600_000)], wallet=RICH, trend=FLAT)
    assert engine.plan(s) == engine.plan(with_knobs(s))


def test_brain_pauses_a_side_without_touching_the_other() -> None:
    lots = [lot(1, 100, 600_000), lot(2, 10, 650_000, LotState.BUYING, sale=700_000)]
    s = snap(simple_book(), lots, wallet=RICH, trend=FLAT)
    bids = with_knobs(s, paused=frozenset({Side.BID}))
    plan = engine.plan(bids)
    assert plan.actions and all(a.side is Side.ASK for a in plan.actions)
    assert any("compra pausada" in n for n in plan.notes)
    asks = engine.plan(with_knobs(s, paused=frozenset({Side.ASK})))
    assert asks.actions and all(a.side is Side.BID for a in asks.actions)


def test_brain_moves_the_hold_share_and_the_ladder_step() -> None:
    lots = [lot(1, 100, 600_000), lot(2, 60, 650_000, LotState.BUYING, sale=700_000)]
    s = snap(simple_book(), lots, wallet=RICH, trend=RISING)
    # Metade em 0,6: cabem 96 - 60 = 36 (antes, 20 até 80): 10 + 10 + 10 + 5; o 50 espera.
    wider = engine.plan(with_knobs(s, hold_share=0.6))
    assert sum(a.diamonds for a in wider.actions if a.side is Side.ASK) == 35
    flat = snap(simple_book(), [lot(1, 200, 600_000)], wallet=RICH, trend=FLAT)
    units = [a.unit for a in engine.plan(with_knobs(flat, ladder_step=0.02)).actions
             if a.side is Side.ASK]  # fmt: skip
    # 2º degrau do mesmo tamanho a +2%, o 3º a +4%.
    assert units == [717_999, 717_999, 732_359, 746_719, 717_999, 732_359, 761_079, 746_719,
                     732_359]  # fmt: skip


def test_brain_decides_the_pivot_of_a_stuck_lot() -> None:
    stuck = lot(3, 10, 750_000, flag_since=NOW - 30 * 3600)
    s = snap(simple_book(), [stuck], trend=Trend(0.05, 0))  # em alta: a regra fixa segura
    held = next(a for a in engine.plan(s).actions if a.lot_id == 3)
    assert not held.pivot and held.unit == 750_001
    allowed = next(a for a in engine.plan(with_knobs(s, pivots={3: 0.05})).actions
                   if a.lot_id == 3)  # fmt: skip
    assert allowed.pivot and allowed.unit == 717_999
    # Perda menor que o necessário: fica no piso do pivô; negado: no custo + 1.
    tight = next(a for a in engine.plan(with_knobs(s, pivots={3: 0.02})).actions
                 if a.lot_id == 3)  # fmt: skip
    assert tight.pivot and tight.unit == 735_000
    falling = replace(s, trend=Trend(per_day=-0.03, down_days=2))
    stuck_old = replace(falling, lots=(lot(3, 10, 750_000, flag_since=NOW - 80 * 3600),))
    denied = next(a for a in engine.plan(with_knobs(stuck_old, pivots={3: None})).actions
                  if a.lot_id == 3)  # fmt: skip
    assert not denied.pivot and denied.unit == 750_001


def test_brain_pivot_waits_for_the_lot_to_be_stuck_long_enough() -> None:
    # Revisão de 01/12: o pivô do cérebro dispensa a tendência e as 72 h, mas não um lote que caiu
    # há pouco: venda travada há 24 h, recompra há 6 h.
    fresh = lot(3, 10, 750_000, flag_since=NOW - 10 * 3600)
    s = with_knobs(snap(simple_book(), [fresh], trend=Trend(0.05, 0)), pivots={3: 0.05})
    early = next(a for a in engine.plan(s).actions if a.lot_id == 3)
    assert not early.pivot and early.unit == 750_001
    ripe = replace(s, lots=(replace(fresh, flag_since=NOW - engine.BRAIN_PIVOT_SELL_AFTER_S),))
    assert next(a for a in engine.plan(ripe).actions if a.lot_id == 3).pivot


def test_brain_bait_line_is_used_by_the_quote() -> None:
    book = [o(Side.ASK, 10, 750_000), o(Side.BID, 10, 735_000), o(Side.BID, 10, 700_000)]
    # Linha de 1%: o lance de 735.000 está a 2% da venda e conta; com 3%, é isca e não conta.
    assert competitive_unit(book, Side.BID, 10) == 735_001
    assert competitive_unit(book, Side.BID, 10, bait=0.03) == 700_001


# --- sem base (03/12) ----------------------------------------------------------------------------


def no_base(s: Snapshot) -> Snapshot:
    return replace(s, base=Base(0, 0))


def test_without_a_base_the_whole_wallet_is_free_and_not_one_more() -> None:
    # Dono, 03/12: "o keeper pode usar todo meu dinheiro". Com a base antiga (100💎 + 30M de ouro)
    # esta carteira não postava nada; sem base, o que está nela é giro.
    def refused(action: Action, s: Snapshot) -> list[tuple[str, str]]:
        return [(r.code, r.detail) for r in guard.check(Plan((action,), (), {}), s)[1]]

    sell = post(Side.ASK, 15, 720_000)
    buy = post(Side.BID, 5, 641_000, lot_id=None)
    old = snap(simple_book(), [lot(1, 15, 1)], wallet=Wallet(gold=3_300_000, diamonds=16))
    assert [code for code, _ in refused(sell, old) + refused(buy, old)] == ["G3", "G3"]
    free = no_base(old)  # 15 + 1 de garantia = os 16💎; 5 x 641.000 = 3.205.000 de ouro
    assert refused(sell, free) == [] and refused(buy, free) == []
    # Nem 1 a mais do que há: a garantia de 1💎 por ordem também sai da carteira.
    short = replace(free, wallet=Wallet(gold=3_204_999, diamonds=15))
    assert refused(sell, short) == [("G3", "sem cristal livre para a venda e a garantia")]
    assert refused(buy, short) == [
        ("G3", "sem ouro livre para a compra (ou sem cristal para a garantia)")
    ]
    # E o motor não propõe o que a carteira não paga: sem ouro, nenhuma compra nova.
    broke = replace(free, wallet=Wallet(gold=0, diamonds=16))
    assert not [a for a in engine.plan(broke).actions if a.side is Side.BID]


def test_without_a_base_the_limit_is_ten_orders_per_side() -> None:
    # Dono, 03/12: "até 12 ordens no mercado. 6 pra cada lado"; 15/12: "10 pra cada lado, total
    # 20". Com a carteira inteira no giro, cristal e ouro para muito mais do que isso, o motor
    # propõe 10 de cada lado e para.
    rich = Wallet(gold=10_000_000_000, diamonds=2_000)
    stock = [lot(i, 50, 600_000) for i in range(1, 11)]
    s = no_base(snap(simple_book(), stock, wallet=rich, trend=FLAT))
    posts = [a for a in engine.plan(s).actions if a.kind is Kind.POST]
    assert [a.side for a in posts].count(Side.ASK) == engine.MAX_PER_SIDE == 10
    assert [a.side for a in posts].count(Side.BID) == 10
    # Com as 20 no book, nada de ordem nova (só reposição de uma que já existe), e a trava
    # recusa a 11ª de cada lado mesmo com saldo sobrando.
    selling = [lot(20 + i, 10, 600_000, LotState.SELLING) for i in range(10)]
    robot = [RobotOrder(900 + i, Side.ASK, 10, 10 * (717_990 + i), 20 + i, 0) for i in range(10)]
    robot += [RobotOrder(950 + i, Side.BID, 10, 10 * (641_010 + i), None, 0) for i in range(10)]
    full = no_base(snap(simple_book(), [*stock, *selling], wallet=rich, robot=robot, trend=FLAT))
    assert not [a for a in engine.plan(full).actions if a.kind is Kind.POST and a.after is None]
    extra = Plan((post(Side.ASK, 10, 717_900), post(Side.BID, 10, 641_100, lot_id=None)), (), {})
    assert [(r.code, r.detail) for r in guard.check(extra, full)[1]] == [
        ("G8", "já há 10 ordens do lado de venda"),
        ("G8", "já há 10 ordens do lado de compra"),
    ]
