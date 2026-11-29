from __future__ import annotations

import itertools
import math
from collections.abc import Sequence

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


def test_walls_do_not_set_the_price() -> None:
    book = simple_book()
    # Parede de 50 acima do topo (a 800k do dreiqq no book real): o nosso 50 fica no topo acessível.
    assert competitive_unit([*book, o(Side.ASK, 50, 730_000, "parede")], Side.ASK, 50) == 717_999
    # Parede abaixo do topo: também não puxa o preço (não se disputa parede).
    assert competitive_unit([*book, o(Side.ASK, 60, 700_000, "parede")], Side.ASK, 50) == 717_999


def test_friends_are_never_passed() -> None:
    friends = frozenset({"acais"})
    pal_bid = [*simple_book(), o(Side.BID, 50, 649_000, "Acais")]
    # O topo acessível pediria 650.001; acima do acais (649k) não passa: empata.
    assert competitive_unit(pal_bid, Side.BID, 50, friends) == 649_000
    assert competitive_unit(pal_bid, Side.BID, 50) == 650_001  # sem a lista: topo normal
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
    book = [o(Side.ASK, 10, 700_000), o(Side.BID, 10, 705_000, "doido")]
    assert competitive_unit(book, Side.ASK, 10) == 705_001
    assert competitive_unit(book, Side.BID, 10) == 699_999


# --- plano ---------------------------------------------------------------------------------------


def test_plan_from_the_real_book_respects_costs_base_and_the_cycle_limit() -> None:
    book = real_book()
    lots = [lot(1, 50, 659_999), lot(2, 138, 684_000)]
    s = snap(book, lots)
    proposed = engine.plan(s)
    asks = [a for a in proposed.actions if a.side is Side.ASK]
    bids = [a for a in proposed.actions if a.side is Side.BID]
    assert [a.diamonds for a in asks] == [10, 5, 15, 50, 10, 50]
    # Do lote mais barato primeiro; o 50 não cabe no que sobrou dele e vem do segundo.
    assert [a.lot_id for a in asks] == [1, 1, 1, 2, 1, 2]
    for a in asks:
        cost = 659_999 if a.lot_id == 1 else 684_000
        assert a.unit >= cost + 1
        assert a.unit > 650_000  # acima da melhor compra
    # Ouro de giro: 8,5M -> cabe só um lote de 10 a ~650k.
    assert [(a.diamonds, a.unit) for a in bids] == [(10, 650_001)]
    allowed, refused = guard.check(proposed, s)
    assert len(allowed) == 6
    assert [r.code for r in refused] == ["G7"]


def test_floor_wins_over_page_one_and_flags_the_lot() -> None:
    proposed = engine.plan(snap(simple_book(), [lot(7, 10, 730_000)]))
    ask = next(a for a in proposed.actions if a.side is Side.ASK)
    assert ask.unit == 730_001
    assert proposed.flags[7] is True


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
    # Em alta, segura: piso = custo + 1.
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
