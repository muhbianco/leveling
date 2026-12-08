from __future__ import annotations

import itertools
import sqlite3
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.market import study_report
from app.market.model import ACTIVE, DIAMOND, EXCHANGE, ExchangeOrder, Sale, Side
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
                sold_at_ms=int(sold_at * 1000), seller="jamira", buyer="x",
                buy_order_id=0)  # fmt: skip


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
    filled = Sale(id=9, listing_id=61, kind=EXCHANGE, def_id="", currency=DIAMOND,
                  quantity=8_800_011, unit_price=800_001, total=11, fee=0, net=11,
                  sold_at_ms=int((T0 + 870) * 1000), seller="mear", buyer="paradox69",
                  buy_order_id=0)  # fmt: skip
    study.record_tape(T0 + 900, [filled])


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
