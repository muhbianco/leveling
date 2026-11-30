from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from app.market import ledger as ledger_mod
from app.market.ledger import Ledger, Lot, LotState


@pytest.fixture
def book(tmp_path: Path) -> Ledger:
    led = Ledger.open(tmp_path / "slot" / "market.db")
    yield led
    led.close()


def test_import_seeds_then_the_rest_at_mid(book: Ledger) -> None:
    assert not book.imported
    lots = book.import_initial(at=10.0, working_diamonds=223, mid_unit=684_000)
    assert [(lot.diamonds, lot.cost_unit, lot.origin) for lot in lots] == [
        (50, 659_999, "herdado"),
        (20, 673_996, "herdado"),
        (10, 673_001, "herdado"),
        (5, 675_701, "herdado"),
        (138, 684_000, "importado"),
    ]
    assert all(lot.state is LotState.STOCK for lot in lots)
    assert book.imported


def test_import_runs_once(book: Ledger) -> None:
    book.import_initial(at=10.0, working_diamonds=223, mid_unit=684_000)
    again = book.import_initial(at=20.0, working_diamonds=999, mid_unit=1)
    assert sum(lot.diamonds for lot in again) == 223


def test_import_with_little_crystal_skips_seeds_that_do_not_fit(book: Ledger) -> None:
    lots = book.import_initial(at=1.0, working_diamonds=17, mid_unit=700_000)
    assert [(lot.diamonds, lot.origin) for lot in lots] == [
        (10, "herdado"),
        (5, "herdado"),
        (2, "importado"),
    ]


def test_import_below_base_creates_nothing(book: Ledger) -> None:
    assert book.import_initial(at=1.0, working_diamonds=-5, mid_unit=700_000) == []
    assert book.imported


def test_fills_are_unique_per_listing(book: Ledger) -> None:
    args = ("MARKET_KIND_EXCHANGE", "cambio:diamante", 10, "MARKET_CURRENCY_GOLD", 7_180_000, 0)
    assert book.record_fill(900, *args, 7_180_000, at=5.0)
    assert not book.record_fill(900, *args, 7_180_000, at=6.0)
    rows = book.fills()
    assert len(rows) == 1 and rows[0]["robot"] == 0 and rows[0]["net"] == 7_180_000


def test_prices_and_decisions_are_bounded(book: Ledger, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(ledger_mod, "DECISIONS_KEEP", 3)
    for i in range(6):
        book.record_decision(float(i), "shadow", "motor", [{"i": i}], [], ["nota"])
    assert [d["plan"][0]["i"] for d in book.decisions()] == [5, 4, 3]
    book.record_prices(0.0, 700_000, 650_000)
    book.record_prices(ledger_mod.PRICES_KEEP_S + 10.0, 710_000, 660_000)
    assert [p.best_ask for p in book.prices(since=0.0)] == [710_000]


def test_flag_since_is_kept_per_lot(book: Ledger) -> None:
    lot = book.import_initial(at=1.0, working_diamonds=5, mid_unit=1)[0]
    book.set_flag_since(lot.id, 123.0, at=124.0)
    assert book.lots()[0].flag_since == 123.0
    book.set_flag_since(lot.id, None, at=125.0)
    assert book.lots()[0].flag_since is None


def test_reopen_keeps_the_book(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    first = Ledger.open(path)
    first.import_initial(at=1.0, working_diamonds=15, mid_unit=700_000)
    first.close()
    second = Ledger.open(path)
    assert second.imported and len(second.lots()) == 2
    assert second.profit() == {"cycles": 0, "gold": 0}
    second.close()


@pytest.mark.skipif(sys.platform == "win32", reason="permissão POSIX")
def test_file_is_private(tmp_path: Path) -> None:
    path = tmp_path / "market.db"
    Ledger.open(path).close()
    assert os.stat(path).st_mode & 0o777 == 0o600


# --- ciclo de vida das ordens do robô ------------------------------------------------------------


def _stock(book: Ledger) -> list[Lot]:
    book.import_initial(at=1.0, working_diamonds=85, mid_unit=684_000)
    return book.lots()


def test_partial_sale_splits_the_lot_and_keeps_its_cost(book: Ledger) -> None:
    fifty = _stock(book)[0]
    assert (fifty.diamonds, fifty.cost_unit) == (50, 659_999)
    lot_id = book.record_post(1, "venda", 10, 7_179_990, fifty.id, 0, 86_400_000, False, at=2.0)
    by_id = {lot.id: lot for lot in book.lots()}
    assert by_id[fifty.id].diamonds == 40 and by_id[fifty.id].state is LotState.STOCK
    part = by_id[lot_id]
    assert (part.diamonds, part.state, part.cost_unit, part.listing_id) == (
        10, LotState.SELLING, 659_999, 1,
    )  # fmt: skip
    assert part.origin == f"parte do lote {fifty.id}"
    assert [o.listing_id for o in book.open_orders()] == [1]


def test_sale_closes_a_cycle_and_the_rebuy_restocks(book: Ledger) -> None:
    ten = next(lot for lot in _stock(book) if lot.diamonds == 10)
    book.record_post(7, "venda", 10, 7_180_000, ten.id, 0, 1, False, at=2.0)
    assert book.record_sold(7, at=3.0) == "venda"
    lot = next(lot for lot in book.lots() if lot.id == ten.id)
    assert lot.state is LotState.BUYING and lot.sale_unit == 718_000 and lot.listing_id is None
    assert book.profit() == {"cycles": 1, "gold": (718_000 - 673_001) * 10}
    # Recompra no mesmo lote: volta ao estoque com o custo novo.
    assert book.record_post(8, "compra", 10, 6_500_000, ten.id, 0, 1, False, at=4.0) == ten.id
    assert book.record_sold(8, at=5.0) == "compra"
    lot = next(lot for lot in book.lots() if lot.id == ten.id)
    assert lot.state is LotState.STOCK and lot.cost_unit == 650_000
    assert book.record_sold(8, at=6.0) is None  # o push repetido não conta duas vezes


def test_closed_orders_return_their_lot(book: Ledger) -> None:
    five = next(lot for lot in _stock(book) if lot.diamonds == 5)
    book.record_post(11, "venda", 5, 3_500_000, five.id, 0, 1, False, at=2.0)
    assert book.record_closed(11, at=3.0)
    assert next(lot for lot in book.lots() if lot.id == five.id).state is LotState.STOCK
    # Compra com ouro novo cancelada: o lote nunca teve cristal e some.
    fresh = book.record_post(12, "compra", 15, 9_750_000, None, 0, 1, False, at=4.0)
    assert any(lot.id == fresh for lot in book.lots())
    assert book.record_closed(12, at=5.0)
    assert all(lot.id != fresh for lot in book.lots())
    assert not book.record_closed(12, at=6.0)
    assert book.open_orders() == []


def test_post_refuses_what_the_book_cannot_back(book: Ledger) -> None:
    five = next(lot for lot in _stock(book) if lot.diamonds == 5)
    with pytest.raises(ValueError, match="lote menor"):
        book.record_post(20, "venda", 10, 1, five.id, 0, 1, False, at=2.0)
    with pytest.raises(ValueError, match="sem lote em estoque"):
        book.record_post(21, "venda", 1, 1, 999, 0, 1, False, at=2.0)
    with pytest.raises(ValueError, match="recompra"):
        book.record_post(22, "compra", 5, 1, five.id, 0, 1, False, at=2.0)


def test_pivots_are_counted_per_side(book: Ledger) -> None:
    five = next(lot for lot in _stock(book) if lot.diamonds == 5)
    book.record_post(30, "venda", 5, 3_000_000, five.id, 100_000, 1, True, at=100.0)
    assert book.pivots_since(50.0) == {"venda": 1}
    assert book.pivots_since(200.0) == {}


def test_recent_activity_counts_posts_cancels_and_moves(book: Ledger) -> None:
    # 30/11: o teto por hora e a guerra de +1 contam pelo livro (sobrevive a deploy e reinício).
    ten = next(lot for lot in _stock(book) if lot.diamonds == 10)
    five = next(lot for lot in _stock(book) if lot.diamonds == 5)
    book.record_post(40, "venda", 5, 3_500_000, five.id, 10_000, 1, False, at=10.0)  # antiga
    book.record_post(41, "venda", 10, 7_200_000, ten.id, 1_000_000, 1, False, at=1_000.0)
    assert book.record_closed(41, at=1_100.0)  # reposição: cancela e posta de novo
    book.record_post(42, "venda", 10, 7_150_000, ten.id, 1_100_000, 1, False, at=1_100.0)
    fresh = book.record_post(43, "compra", 5, 3_000_000, None, 1_200_000, 1, False, at=1_200.0)
    assert book.record_sold(43, at=1_300.0) == "compra"  # fill não é cancelamento
    assert fresh
    hour = book.recent_activity(500.0)
    assert (hour.actions, hour.cancels) == (4, 1)
    assert hour.moves == {("venda", 10): 1}
    assert book.recent_activity(2_000.0).actions == 0


def test_dungeon_runs_are_kept_and_summarized(book: Ledger) -> None:
    book.record_run(10.0, "Ogro Tirano", "ok", 41.0, 3, 2, 1, "Pedra x1")
    book.record_run(20.0, "Ogro Tirano", "portal", 45.0, 2, 1, 0, "")
    rows = book.runs()
    assert [r["outcome"] for r in rows] == ["portal", "ok"]
    assert book.runs_summary(0.0) == [
        {"dungeon": "Ogro Tirano", "runs": 2, "stones": 1, "portals": 1}
    ]


def test_goods_are_the_robot_listings_and_requests(book: Ledger) -> None:
    # Materiais (30/11): anúncios de Pedra e pedidos de chave têm ids de espaços diferentes.
    assert book.record_good("anuncio", 500, "pedra-encantamento", 25, 254_999, 1_000, 2_000)
    assert book.record_good("pedido", 500, "chave-ogro-tirano", 48, 175_001, 1_000, 2_000)
    assert not book.record_good("pedido", 500, "chave-ogro-tirano", 48, 175_001, 1_000, 2_000)
    assert [(g.kind, g.game_id, g.quantity, g.unit) for g in book.open_goods("pedido")] == [
        ("pedido", 500, 48, 175_001)
    ]
    assert book.close_good("pedido", 500, ledger_mod.OrderStatus.SOLD, at=5.0)
    assert not book.close_good("pedido", 500, ledger_mod.OrderStatus.CLOSED, at=6.0)
    assert book.open_goods("pedido") == []
    assert [g.def_id for g in book.open_goods("anuncio")] == ["pedra-encantamento"]
    # Fora do câmbio: não entram na contagem por hora nem nas ordens do motor.
    assert book.recent_activity(0.0).actions == 0 and book.open_orders() == []
