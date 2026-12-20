from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.market import study_report
from app.market.model import (
    ACTIVE,
    DIAMOND,
    EXCHANGE,
    GOLD,
    ITEM,
    SOLD,
    ExchangeOrder,
    Listing,
    Sale,
    Side,
)
from app.market.study import MarketStudy, real_level

T0 = 1_800_000_000.0
_ids = itertools.count(1_000)


def order(side: Side, diamonds: int, unit: int, seller: str, oid: int | None = None,
          mine: bool = False) -> ExchangeOrder:  # fmt: skip
    return ExchangeOrder(
        id=next(_ids) if oid is None else oid, side=side, diamonds=diamonds, gold=unit * diamonds,
        seller=seller, mine=mine, status=ACTIVE, created_ms=int(T0 * 1000),
        expires_ms=int((T0 + 86_400) * 1000),
    )  # fmt: skip


def sale(sid: int, sold_at: float, listing_id: int = 0) -> Sale:
    return Sale(id=sid, listing_id=listing_id, kind=EXCHANGE, def_id="", currency=DIAMOND,
                quantity=7_102_010, unit_price=710_201, total=10, fee=0, net=10,
                sold_at_ms=int(sold_at * 1000), seller="", buyer="",
                buy_order_id=0)  # fmt: skip


def mine(lid: int, status: str, currency: str, quantity: int, total: int, buyer: str = "",
         closed_at: float = 0.0, kind: str = EXCHANGE) -> Listing:  # fmt: skip
    return Listing(id=lid, kind=kind, status=status, name="", def_id="", currency=currency,
                   unit_price=0, quantity=quantity, total=total, created_ms=int(T0 * 1000),
                   expires_ms=int((T0 + 86_400) * 1000), closed_ms=int(closed_at * 1000),
                   deposit=0, seller="mear", buyer=buyer, mine=True)  # fmt: skip


@pytest.fixture
def study(tmp_path: Path) -> Iterator[MarketStudy]:
    s = MarketStudy.open(tmp_path / "study.db")
    yield s
    s.close()


def rows(path: Path, sql: str) -> list[sqlite3.Row]:
    conn = study_report.connect(path)
    try:
        return conn.execute(sql).fetchall()
    finally:
        conn.close()


# 08/12: o resto da compra a 710.201 (170💎) e a venda a 899.400.
def level_book() -> list[ExchangeOrder]:
    return [
        order(Side.ASK, 10, 899_400, "sardinha"), order(Side.ASK, 50, 905_000, "tubarao"),
        *(order(Side.BID, 10, 710_201, "jamira") for _ in range(7)),
        *(order(Side.BID, 10, 710_201, "jamiro") for _ in range(10)),
        order(Side.BID, 10, 710_000, "outro"),
    ]  # fmt: skip


def test_real_level_skips_loose_orders_on_both_sides() -> None:
    book = [*level_book(), order(Side.BID, 10, 800_000, "paradox69")]
    assert real_level(book, Side.BID) == 710_201
    # A venda a 899.400 tem só 10💎 até 2,5% acima, mas o tubarão de 50💎 a 905.000 entra junto.
    assert real_level(book, Side.ASK) == 899_400
    cheap = [*book, order(Side.ASK, 10, 850_000, "barato")]
    assert real_level(cheap, Side.ASK) == 899_400
    # As nossas não contam; book ralo não tem nível.
    ours = [order(Side.BID, 50, 790_000, "mear", mine=True), *book]
    assert real_level(ours, Side.BID) == 710_201
    assert real_level([order(Side.BID, 10, 700_000, "só")], Side.BID) is None


def test_orders_are_followed_from_first_to_last_sight(study: MarketStudy, tmp_path: Path) -> None:
    a, b = order(Side.BID, 10, 700_000, "a", oid=1), order(Side.ASK, 10, 900_000, "b", oid=2)
    first = study.record_book(T0, [a, b], truncated=False, hunter="mear")
    assert (first.new_orders, first.gone_orders) == (2, 0)
    second = study.record_book(T0 + 120, [b], truncated=False)
    assert (second.new_orders, second.gone_orders) == (0, 1)
    # Book truncado não diz que a ordem sumiu.
    assert study.record_book(T0 + 240, [], truncated=True).gone_orders == 0
    # A que sumiu e voltou fica aberta de novo.
    assert study.record_book(T0 + 360, [a, b], truncated=False).new_orders == 1
    got = {r["id"]: r for r in rows(tmp_path / "study.db", "SELECT * FROM book_orders")}
    assert (got[1]["first_seen"], got[1]["last_seen"], got[1]["gone_at"]) == (T0, T0 + 360, None)
    assert (got[2]["first_seen"], got[2]["last_seen"]) == (T0, T0 + 360)
    # Nível do lado e o topo do outro lado na 1ª vez vista (book ralo: sem nível).
    assert (got[1]["first_level"], got[1]["first_other"]) == (None, 900_000)
    reads = rows(tmp_path / "study.db", "SELECT * FROM book_reads ORDER BY at")
    assert [r["truncated"] for r in reads] == [0, 0, 1, 0]
    assert rows(tmp_path / "study.db", "SELECT value FROM meta")[0]["value"] == "mear"


def test_a_full_history_newer_than_the_last_one_flags_a_gap(
    study: MarketStudy, tmp_path: Path
) -> None:
    first = study.record_tape(T0, [sale(i, T0 - 1000 + i) for i in range(1, 101)])
    assert (first.new, first.gap) == (100, False)
    again = study.record_tape(T0 + 60, [sale(i, T0 - 1000 + i) for i in range(1, 101)])
    assert (again.new, again.gap) == (0, False)  # a mesma página: nada novo, sem buraco
    jumped = study.record_tape(T0 + 600, [sale(i, T0 - 500 + i) for i in range(201, 301)])
    assert (jumped.new, jumped.gap) == (100, True)
    partial = study.record_tape(T0 + 900, [sale(i, T0 + i) for i in range(301, 351)])
    assert (partial.new, partial.gap) == (50, False)  # menos de 100: veio tudo
    assert len(rows(tmp_path / "study.db", "SELECT id FROM tape")) == 250


def paradox_db(study: MarketStudy) -> None:
    """08/12, 09:25-09:40: o paradox69 solta um lance a 800.000, o robô cobre a 800.001, ele troca
    o dele por 720.000 e vende 11💎 na nossa."""
    base = level_book()
    ours = order(Side.BID, 12, 710_101, "mear", oid=60, mine=True)
    study.record_book(T0, [*base, ours], truncated=False, hunter="mear")
    lure = order(Side.BID, 10, 800_000, "paradox69", oid=50)
    high = order(Side.BID, 11, 800_001, "mear", oid=61, mine=True)
    study.record_book(T0 + 300, [*base, lure, high], truncated=False, hunter="mear")
    swapped = order(Side.BID, 10, 720_000, "paradox69", oid=51)
    study.record_book(T0 + 600, [*base, swapped, high], truncated=False, hunter="mear")
    study.record_book(T0 + 900, [*base, swapped], truncated=False, hunter="mear")
    # O Histórico vem sem nomes; quem levou a nossa vem de "Minhas vendas".
    filled = Sale(id=9, listing_id=61, kind=EXCHANGE, def_id="", currency=DIAMOND,
                  quantity=8_800_011, unit_price=800_001, total=11, fee=0, net=11,
                  sold_at_ms=int((T0 + 870) * 1000), seller="", buyer="",
                  buy_order_id=0)  # fmt: skip
    other = Sale(id=10, listing_id=40, kind=EXCHANGE, def_id="", currency=GOLD, quantity=33,
                 unit_price=29_680_200, total=29_680_200, fee=0, net=29_680_200,
                 sold_at_ms=int((T0 + 880) * 1000), seller="", buyer="",
                 buy_order_id=0)  # fmt: skip
    study.record_tape(T0 + 900, [filled, other])
    study.record_fills(T0 + 900, [mine(61, SOLD, DIAMOND, 8_800_011, 11, "paradox69",
                                       T0 + 870)])  # fmt: skip


def test_item_trades_give_the_gold_sales_of_the_items_asked(study: MarketStudy) -> None:
    # Chaves e pedras (20/12): o preço da Pedra e das chaves vem destas vendas.
    def item(sid: int, def_id: str, unit: int, at: float, currency: str = GOLD) -> Sale:
        return Sale(id=sid, listing_id=sid, kind=ITEM, def_id=def_id, currency=currency,
                    quantity=10, unit_price=unit, total=10 * unit, fee=unit, net=9 * unit,
                    sold_at_ms=int(at * 1000), seller="", buyer="", buy_order_id=0)  # fmt: skip

    study.record_tape(T0, [
        item(1, "pedra-encantamento", 110_000, T0 - 100),
        item(2, "chave-ogro-tirano", 90_000, T0 - 50),
        item(3, "pedra-encantamento", 5, T0 - 40, currency=DIAMOND),  # em 💎: fora
        item(4, "cinto-de-mago", 1_000_000, T0 - 30),  # outro item: fora
        item(5, "pedra-encantamento", 99_000, T0 - 10_000),  # antes do corte: fora
        sale(6, T0 - 20),  # câmbio: fora
    ])  # fmt: skip
    since = int((T0 - 1_000) * 1000)
    got = study.item_trades(("pedra-encantamento", "chave-ogro-tirano"), since)
    assert got == [("chave-ogro-tirano", 90_000, 10, int((T0 - 50) * 1000)),
                   ("pedra-encantamento", 110_000, 10, int((T0 - 100) * 1000))]  # fmt: skip
    assert study.item_trades(("pedra-encantamento",), since, limit=1) == [got[1]]
    assert study.item_trades((), since) == []


def test_our_sold_exchange_orders_keep_who_took_them(study: MarketStudy, tmp_path: Path) -> None:
    seen = [
        mine(61, SOLD, DIAMOND, 8_800_011, 11, "paradox69", T0 + 870),  # compra de 💎
        mine(62, SOLD, GOLD, 10, 8_990_000, "sardinha", T0 + 880),  # venda de 💎
        mine(63, ACTIVE, GOLD, 10, 9_000_000),  # aberta: ainda não
        mine(64, SOLD, GOLD, 5, 1_750_000, "x", T0 + 890, kind=ITEM),  # item, não câmbio
        mine(65, SOLD, GOLD, 0, 0, "y", T0 + 890),  # não fecha: fora
    ]
    assert study.record_fills(T0 + 900, seen) == 2
    assert study.record_fills(T0 + 1200, seen) == 0  # a mesma venda na olhada seguinte
    got = rows(tmp_path / "study.db", "SELECT listing_id, side, diamonds, gold, buyer, closed_ms "
                                      "FROM our_fills ORDER BY listing_id")  # fmt: skip
    assert [tuple(r) for r in got] == [
        (61, "compra", 11, 8_800_011, "paradox69", int((T0 + 870) * 1000)),
        (62, "venda", 10, 8_990_000, "sardinha", int((T0 + 880) * 1000)),
    ]


def test_report_finds_the_loose_bid_its_swap_and_the_bait(
    study: MarketStudy, tmp_path: Path
) -> None:
    paradox_db(study)
    conn = study_report.connect(tmp_path / "study.db")
    try:
        loose = study_report.loose_orders(conn, T0 - 60)
        text = study_report.report(conn, T0 + 1000, days=1)
    finally:
        conn.close()
    assert [(x.id, x.seller, x.side, x.level) for x in loose] == [(50, "paradox69", Side.BID,
                                                                    710_201)]  # fmt: skip
    lure = loose[0]
    assert lure.outcome == "trocada (nova a 720.000)"
    assert round(lure.gap, 3) == 0.126
    assert lure.edge == (800_000 - 710_202) * 10
    assert (
        "| paradox69 | 10 | 800.000 | 710.201 | 12,6% | 0 min | trocada (nova a 720.000) |" in text
    )
    assert "paradox69 levou 11💎 da nossa compra a 800.001" in text
    assert "ele tinha uma compra solta a 800.000 (12,6% fora)" in text
    assert "- fatia do câmbio: 11💎 de 44💎 vendidos no Histórico (25,0%)" in text
    assert "- leituras do book: 4" in text


def test_report_cli_reads_the_file_without_writing(
    study: MarketStudy, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    paradox_db(study)
    assert study_report.main(["--db", str(tmp_path / "study.db"), "--days", "3650"]) == 0
    out = capsys.readouterr().out
    assert out.startswith("# Estudo do mercado")
    assert study_report.main(["--db", str(tmp_path / "nada.db")]) == 1
    assert not (tmp_path / "nada.db").exists()
