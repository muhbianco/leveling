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


def _lot_by(book: Ledger, lot_id: int) -> Lot:
    return next(lot for lot in book.lots() if lot.id == lot_id)


def test_crystal_profit_rebuy_keeps_the_lot_and_banks_the_extra_crystal(book: Ledger) -> None:
    # Dono, 02/12: "eu vendo cristal caro e compro barato. O lucro fica em cristal."
    ten = next(lot for lot in _stock(book) if lot.diamonds == 10)
    book.record_post(7, "venda", 10, 7_999_990, ten.id, 0, 1, False, at=2.0)
    book.record_sold(7, at=3.0, crystal_profit=True)
    # A recompra gasta o que a venda rendeu: 11💎 a 720.001 (7.920.011), troco de 79.979.
    book.record_post(8, "compra", 11, 7_920_011, ten.id, 0, 1, False, at=4.0)
    assert book.record_sold(8, at=5.0, crystal_profit=True) == "compra"
    lot = _lot_by(book, ten.id)
    assert (lot.state, lot.diamonds, lot.cost_unit, lot.credit_gold) == (
        LotState.STOCK, 10, 720_001, 79_979)  # fmt: skip
    (profit,) = [lot for lot in book.lots() if lot.origin == ledger_mod.PROFIT_ORIGIN]
    assert (profit.diamonds, profit.cost_unit, profit.state) == (1, 720_001, LotState.STOCK)
    assert book.rebuy_gain(8) == 1
    # Segunda volta: o troco entra no ouro da recompra (8.079.979 a 730.000 = 11💎) e o lucro
    # junta no mesmo lote, com o custo médio arredondado para cima.
    book.record_post(9, "venda", 10, 8_000_000, ten.id, 0, 1, False, at=6.0)
    book.record_sold(9, at=7.0, crystal_profit=True)
    book.record_post(10, "compra", 11, 8_030_000, ten.id, 0, 1, False, at=8.0)
    book.record_sold(10, at=9.0, crystal_profit=True)
    assert (_lot_by(book, ten.id).diamonds, _lot_by(book, ten.id).credit_gold) == (10, 49_979)
    assert (_lot_by(book, profit.id).diamonds, _lot_by(book, profit.id).cost_unit) == (2, 725_001)


def test_gold_profit_rebuy_leaves_the_spare_in_gold(book: Ledger) -> None:
    ten = next(lot for lot in _stock(book) if lot.diamonds == 10)
    book.record_post(7, "venda", 10, 7_999_990, ten.id, 0, 1, False, at=2.0)
    book.record_sold(7, at=3.0)
    book.record_post(8, "compra", 10, 7_200_010, ten.id, 0, 1, False, at=4.0)
    book.record_sold(8, at=5.0)
    lot = _lot_by(book, ten.id)
    assert (lot.diamonds, lot.cost_unit, lot.credit_gold) == (10, 720_001, 0)
    assert not [lot for lot in book.lots() if lot.origin == ledger_mod.PROFIT_ORIGIN]
    assert book.rebuy_gain(8) == 0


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


STONE_ARGS = ("MARKET_KIND_ITEM", "pedra-encantamento")


def test_an_item_listing_sells_in_parts_and_each_part_counts(book: Ledger) -> None:
    # 30/11 10:46: o anúncio de 12 pedras da conta vendeu mais 10 e a 2ª venda se perdia (fills era
    # UNIQUE por anúncio). Cada parte conta; o mesmo push lido duas vezes, não.
    assert book.record_fill(530428, *STONE_ARGS, 12, "MARKET_CURRENCY_GOLD", 3_060_000, 306_000,
                            2_754_000, at=100.0)  # fmt: skip
    assert book.record_fill(530428, *STONE_ARGS, 10, "MARKET_CURRENCY_GOLD", 2_550_000, 255_000,
                            2_295_000, at=2_000.0)  # fmt: skip
    assert not book.record_fill(530428, *STONE_ARGS, 10, "MARKET_CURRENCY_GOLD", 2_550_000,
                                255_000, 2_295_000, at=2_001.0)  # fmt: skip
    rows = [r for r in book.fills() if r["listing_id"] == 530428]
    assert sorted(r["quantity"] for r in rows) == [10, 12]
    assert all(r["robot"] == 0 for r in rows)


def test_the_robot_stone_listing_is_the_robots_and_closes_when_sold_out(book: Ledger) -> None:
    # 30/11 10:46: as 7 pedras do robô venderam e o livro gravou como da conta (só olhava o câmbio).
    assert book.record_good(ledger_mod.GOOD_LISTING, 531_058, "pedra-encantamento", 7, 259_999,
                            1_000, 2_000)  # fmt: skip
    assert book.record_fill(531_058, *STONE_ARGS, 4, "MARKET_CURRENCY_GOLD", 1_039_996, 103_999,
                            935_997, at=10.0)  # fmt: skip
    assert [g.game_id for g in book.open_goods(ledger_mod.GOOD_LISTING)] == [531_058]
    assert book.record_fill(531_058, *STONE_ARGS, 3, "MARKET_CURRENCY_GOLD", 779_997, 78_000,
                            701_997, at=20.0)  # fmt: skip
    assert book.open_goods(ledger_mod.GOOD_LISTING) == []
    assert all(r["robot"] == 1 for r in book.fills() if r["listing_id"] == 531_058)


def test_an_old_book_is_migrated_without_losing_fills(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "slot" / "market.db"
    Ledger.open(path).close()
    # Volta o arquivo para a v2: fills UNIQUE por anúncio e uma venda do robô gravada como da conta.
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("DROP TABLE fills")
    c.execute(
        "CREATE TABLE fills (id INTEGER PRIMARY KEY, listing_id INTEGER NOT NULL UNIQUE, "
        "kind TEXT NOT NULL, def_id TEXT NOT NULL, quantity INTEGER NOT NULL, "
        "currency TEXT NOT NULL, total INTEGER NOT NULL, fee INTEGER NOT NULL, "
        "net INTEGER NOT NULL, robot INTEGER NOT NULL, at REAL NOT NULL)"
    )
    c.execute(
        "INSERT INTO fills VALUES (7, 531058, 'MARKET_KIND_ITEM', 'pedra-encantamento', 7, "
        "'MARKET_CURRENCY_GOLD', 1819993, 182000, 1637993, 0, 50.0)"
    )
    c.execute(
        "INSERT INTO goods (kind, game_id, def_id, quantity, unit_price, status, created_ms, "
        "expires_ms) VALUES ('anuncio', 531058, 'pedra-encantamento', 7, 259999, 'aberta', 1, 2)"
    )
    c.execute("ALTER TABLE lots DROP COLUMN credit_gold")  # lotes de antes de 02/12
    c.close()
    book = Ledger.open(path)
    try:
        assert book.meta("schema_version") == "2"  # sem subir: o keeper anterior ainda abre
        book.import_initial(at=1.0, working_diamonds=10, mid_unit=700_000)
        assert [lot.credit_gold for lot in book.lots()] == [0]
        rows = book.fills()
        assert [(r["id"], r["listing_id"], r["robot"]) for r in rows] == [(7, 531_058, 1)]
        # Sem o UNIQUE: outra parte do mesmo anúncio entra.
        assert book.record_fill(531_058, *STONE_ARGS, 1, "MARKET_CURRENCY_GOLD", 259_999, 26_000,
                                233_999, at=500.0)  # fmt: skip
    finally:
        book.close()


def test_wallet_points_are_kept_for_90_days(book: Ledger) -> None:
    # 30/11: "o robô está lucrando de fato?" O livro passa a guardar a carteira a cada olhada.
    point = ledger_mod.WalletPoint(1_000.0, 32_775_492, 410, 13_000_000, 120, 2_700_000, 1)
    book.record_wallet(point)
    assert book.wallet_points(0.0) == [point]
    later = ledger_mod.WalletPoint(1_000.0 + ledger_mod.WALLET_KEEP_S + 1, 1, 2, 0, 0, 0, None)
    book.record_wallet(later)
    assert book.wallet_points(0.0) == [later]  # o de 90 dias atrás saiu


def test_wallet_keeps_keys_and_listed_stones(book: Ledger) -> None:
    # Revisão de 30/11: sem as chaves da bolsa e as Pedras à venda, o patrimônio caía a cada chave
    # entregue e a cada anúncio de Pedra, e subia quando vendia.
    point = ledger_mod.WalletPoint(1_000.0, 32_775_492, 410, 13_000_000, 120, 2_700_000, 1,
                                   keys=39, listed_stones=12)  # fmt: skip
    book.record_wallet(point)
    assert book.wallet_points(0.0) == [point]


def test_a_wallet_from_15h37_gets_the_new_columns(tmp_path: Path) -> None:
    import sqlite3

    path = tmp_path / "slot" / "market.db"
    Ledger.open(path).close()
    # A carteira como entrou às 15:37 (7 colunas), com um ponto gravado.
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("DROP TABLE wallet")
    c.execute(
        "CREATE TABLE wallet (at REAL PRIMARY KEY, gold INTEGER NOT NULL, "
        "diamonds INTEGER NOT NULL, bid_gold INTEGER NOT NULL, ask_diamonds INTEGER NOT NULL, "
        "request_gold INTEGER NOT NULL, stones INTEGER)"
    )
    c.execute("INSERT INTO wallet VALUES (10.0, 1, 2, 3, 4, 5, 6)")
    c.close()
    book = Ledger.open(path)
    try:
        assert book.meta("schema_version") == "2"  # só expande: o keeper anterior ainda abre
        assert book.wallet_points(0.0) == [ledger_mod.WalletPoint(10.0, 1, 2, 3, 4, 5, 6)]
        book.record_wallet(ledger_mod.WalletPoint(20.0, 1, 2, 3, 4, 5, None, keys=7))
        assert book.wallet_points(15.0)[0].keys == 7
    finally:
        book.close()
    # Abrir de novo não tenta criar as colunas outra vez.
    Ledger.open(path).close()


def test_window_rules_from_before_the_close_place_still_load(tmp_path: Path) -> None:
    # 01/12: regra pelo ✕ do próprio modal ganhou a coluna `place`; as regras antigas eram todas
    # da barra de ações. Só expande: a versão do esquema não sobe e o keeper anterior ainda abre.
    import sqlite3

    path = tmp_path / "slot" / "market.db"
    Ledger.open(path).close()
    c = sqlite3.connect(path, isolation_level=None)
    c.execute("DROP TABLE modal_rules")
    c.execute(
        "CREATE TABLE modal_rules (id INTEGER PRIMARY KEY, cls TEXT NOT NULL, "
        "label TEXT NOT NULL, name TEXT NOT NULL, title TEXT NOT NULL DEFAULT '', "
        "at REAL NOT NULL, call_id INTEGER)"
    )
    c.execute("INSERT INTO modal_rules (cls, label, name, at) VALUES ('aviso', 'ok', 'Aviso', 1)")
    c.close()
    book = Ledger.open(path)
    try:
        assert book.meta("schema_version") == "2"
        assert book.modal_rules() == [("aviso", "ok", "Aviso", "", "acoes")]
        book.add_modal_rule("slShModal", "✕", "Ficha", "", 2.0, None, "fechar")
        assert book.modal_rules()[-1] == ("slShModal", "✕", "Ficha", "", "fechar")
    finally:
        book.close()
    Ledger.open(path).close()


# --- baixa de estoque (03/12): o cristal que o dono gasta jogando sai do livro -------------------


def test_write_off_takes_the_cheapest_whole_lots_first(book: Ledger) -> None:
    book.import_initial(at=10.0, working_diamonds=223, mid_unit=684_000)
    # 50 a 659.999, 10 a 673.001, 20 a 673.996, 5 a 675.701 e 138 a 684.000.
    sold = book.record_post(900, "venda", 10, 7_180_000, 3, 1, 2, False, at=11.0)
    assert sold == 3  # o lote de 10 inteiro está à venda: o cristal dele está dentro da ordem
    gone = book.write_off_stock(78, at=20.0)
    # Do mais barato para o mais caro (50, 20 e o de 5); os 3 que faltam não fecham um passo de 5
    # no lote de 138 e ficam no livro. O lote à venda não entra.
    assert gone == [(1, 50, 659_999), (2, 20, 673_996), (4, 5, 675_701)]
    left = {lot.id: (lot.diamonds, lot.state) for lot in book.lots()}
    assert left == {3: (10, LotState.SELLING), 5: (138, LotState.STOCK)}
    rows = book.writeoffs()
    assert [(r["lot_id"], r["diamonds"], r["origin"]) for r in reversed(rows)] == [
        (1, 50, "herdado"), (2, 20, "herdado"), (4, 5, "herdado")]  # fmt: skip
    # Lote maior que a falta: encolhe em múltiplos de 5 e continua vendável.
    assert book.write_off_stock(44, at=30.0) == [(5, 40, 684_000)]
    assert next(lot for lot in book.lots() if lot.id == 5).diamonds == 98
    # Menos que 5 sem lote pequeno: nada sai.
    assert book.write_off_stock(4, at=40.0) == []


def test_write_off_keeps_the_history_of_a_lot_that_left(book: Ledger) -> None:
    book.import_initial(at=10.0, working_diamonds=15, mid_unit=684_000)  # lotes de 10 e 5
    book.record_post(901, "venda", 10, 7_000_000, 1, 1, 2, False, at=11.0)
    assert book.record_closed(901, at=12.0)  # cancelada: o lote 1 volta ao estoque
    assert book.orders_changed_since(12.0) and not book.orders_changed_since(12.5)
    assert book.write_off_stock(10, at=20.0) == [(1, 10, 673_001)]
    order = book.order(901)
    assert order is not None and order.lot_id is None  # a ordem fica, sem o lote
    assert [lot.id for lot in book.lots()] == [2]


# --- 13/12: venda que junta lotes, lucro em cristal na ordem própria, ordem cruzada ---------------


def test_a_joined_sale_merges_the_lots_at_the_mean_cost(book: Ledger) -> None:
    stock = {lot.diamonds: lot for lot in _stock(book)}  # 50, 20, 10 e 5
    five, ten = stock[5], stock[10]
    book._conn.execute("UPDATE lots SET credit_gold = 300 WHERE id = ?", (five.id,))
    book._conn.execute("UPDATE lots SET credit_gold = 700 WHERE id = ?", (ten.id,))
    # 10💎: os 5 inteiros (675.701) + 5 do lote de 10 (673.001).
    lot_id = book.record_post(
        30, "venda", 10, 7_179_990, five.id, 0, 1, False, at=2.0,
        parts=((five.id, 5), (ten.id, 5)),
    )  # fmt: skip
    joined = _lot_by(book, lot_id)
    assert (joined.diamonds, joined.state, joined.listing_id, joined.cost_unit) == (
        10, LotState.SELLING, 30, -(-(5 * 675_701 + 5 * 673_001) // 10))  # fmt: skip
    assert joined.origin == f"junção dos lotes {five.id}, {ten.id}"
    assert joined.credit_gold == 300  # o crédito do lote que saiu inteiro
    assert all(lot.id != five.id for lot in book.lots())
    assert (_lot_by(book, ten.id).diamonds, _lot_by(book, ten.id).credit_gold) == (5, 700)
    # A venda fecha o ciclo no lote junto e ele espera a recompra de 10.
    assert book.record_sold(30, at=3.0) == "venda"
    assert _lot_by(book, lot_id).state is LotState.BUYING


def test_a_joined_sale_refuses_parts_the_book_cannot_back(book: Ledger) -> None:
    five = next(lot for lot in _stock(book) if lot.diamonds == 5)
    before = book.lots()
    with pytest.raises(ValueError, match="menor que a parte"):
        book.record_post(31, "venda", 10, 1, five.id, 0, 1, False, at=2.0, parts=((five.id, 10),))
    with pytest.raises(ValueError, match="não somam"):
        book.record_post(32, "venda", 10, 1, five.id, 0, 1, False, at=2.0, parts=((five.id, 5),))
    assert book.lots() == before and book.open_orders() == []


def test_the_profit_buy_spends_the_lot_credit_when_it_fills(book: Ledger) -> None:
    stock = {lot.diamonds: lot for lot in _stock(book)}
    book._conn.execute("UPDATE lots SET credit_gold = ? WHERE id = ?", (5_000_000, stock[50].id))
    book._conn.execute("UPDATE lots SET credit_gold = ? WHERE id = ?", (4_000_000, stock[20].id))
    lot_id = book.record_post(40, "compra", 10, 7_200_010, None, 0, 1, False, at=2.0,
                              origin=ledger_mod.PROFIT_BUY_ORIGIN)  # fmt: skip
    assert _lot_by(book, lot_id).origin == ledger_mod.PROFIT_BUY_ORIGIN
    # Cancelada (reposição), o lote sai; a repostagem volta com a mesma origem.
    assert book.record_closed(40, at=3.0)
    lot_id = book.record_post(41, "compra", 10, 7_300_010, None, 0, 1, False, at=4.0,
                              origin=ledger_mod.PROFIT_BUY_ORIGIN)  # fmt: skip
    assert book.record_sold(41, at=5.0, crystal_profit=True) == "compra"
    bought = _lot_by(book, lot_id)
    assert (bought.state, bought.diamonds, bought.cost_unit) == (LotState.STOCK, 10, 730_001)
    # Sai dos maiores créditos primeiro: 5M do lote de 50, o resto do de 20.
    assert _lot_by(book, stock[50].id).credit_gold == 0
    assert _lot_by(book, stock[20].id).credit_gold == 4_000_000 - 2_300_010
    assert book.rebuy_gain(41) == 10


def test_a_taken_sale_opens_a_lot_and_counts_as_a_take(book: Ledger) -> None:
    lot_id = book.record_take(5_001, "compra", 10, 7_000_003, (), at=100.0)
    taken = _lot_by(book, lot_id)
    assert (taken.state, taken.diamonds, taken.cost_unit, taken.origin) == (
        LotState.STOCK, 10, 700_001, ledger_mod.TAKE_ORIGIN)  # fmt: skip
    assert book.takes_since(50.0) == 1 and book.takes_since(101.0) == 0
    assert book.orders_changed_since(99.0)  # o cristal dela pode estar no correio
    assert book.open_orders() == []  # não é ordem do robô
    assert book.recent_activity(0.0).actions == 0  # nem conta no teto de ações por hora
    with pytest.raises(ValueError):
        book.record_take(5_002, "compra", 0, 1, (), at=101.0)


def test_a_taken_bid_closes_a_cycle_from_the_joined_stock(book: Ledger) -> None:
    stock = {lot.diamonds: lot for lot in _stock(book)}
    five, ten = stock[5], stock[10]
    lot_id = book.record_take(6_001, "venda", 10, 7_800_000, ((five.id, 5), (ten.id, 5)),
                              at=100.0)  # fmt: skip
    sold = _lot_by(book, lot_id)
    assert (sold.state, sold.diamonds, sold.sale_unit, sold.listing_id) == (
        LotState.BUYING, 10, 780_000, None)  # fmt: skip
    cost = -(-(5 * 675_701 + 5 * 673_001) // 10)
    assert book.profit() == {"cycles": 1, "gold": 7_800_000 - cost * 10}
    assert book.takes_since(0.0) == 1
