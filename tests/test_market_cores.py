"""O estudo das insígnias e núcleos (dono, 22/12: "pescar insignias baratas no mercado pra gerar
nucleos e vender nucleos que está custando 40dd em media"): a conta e o relatório."""

from __future__ import annotations

import ast
import itertools
import sqlite3
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from app.market import core_report as cr
from app.market import model
from app.market.study import REQUEST, VITRINE, ItemOrder, MarketStudy

NOW = 1_800_000_000.0
HOUR = 3600.0
_ids = itertools.count(1)


def sale(def_id: str, unit: int, qty: int, at: float, coin: str = model.GOLD,
         listing_id: int = 0, request_id: int = 0) -> model.Sale:  # fmt: skip
    return model.Sale(id=next(_ids), listing_id=listing_id, kind=model.ITEM, def_id=def_id,
                      currency=coin, quantity=qty, unit_price=unit, total=unit * qty, fee=0,
                      net=0, sold_at_ms=int(at * 1000), seller="", buyer="",
                      buy_order_id=request_id)  # fmt: skip


def exchange(diamonds: int, rate: int, at: float, selling: bool = True) -> model.Sale:
    """Uma venda de câmbio na convenção do anúncio: vender 💎 tem os 💎 em `quantity`."""
    gold = diamonds * rate
    quantity, total = (diamonds, gold) if selling else (gold, diamonds)
    return model.Sale(id=next(_ids), listing_id=0, kind=model.EXCHANGE, def_id="",
                      currency=model.GOLD if selling else model.DIAMOND, quantity=quantity,
                      unit_price=rate, total=total, fee=0, net=0, sold_at_ms=int(at * 1000),
                      seller="", buyer="", buy_order_id=0)  # fmt: skip


@pytest.fixture
def study(tmp_path: Path) -> Iterator[MarketStudy]:
    s = MarketStudy.open(tmp_path / "study.db")
    yield s
    s.close()


def read(path: Path, days: float = 14.0) -> str:
    conn = cr.connect(path)
    try:
        return cr.report(conn, NOW, days)
    finally:
        conn.close()


def test_the_report_and_the_collector_follow_the_same_items() -> None:
    assert dict(cr.NAMES) == dict(model.CORE_ITEMS)
    assert (cr.GOLD, cr.DIAMOND, cr.ITEM, cr.EXCHANGE) == (
        model.GOLD, model.DIAMOND, model.ITEM, model.EXCHANGE)  # fmt: skip


def test_the_report_runs_on_an_image_without_it() -> None:
    # `docker exec -i <container> python - < core_report.py`: só a biblioteca padrão.
    tree = ast.parse(Path(cr.__file__).read_text(encoding="utf-8"))
    names = {a.name.split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.Import)
             for a in n.names}  # fmt: skip
    names |= {str(n.module).split(".")[0] for n in ast.walk(tree) if isinstance(n, ast.ImportFrom)}
    assert names <= set(sys.stdlib_module_names)


def test_the_fee_rounds_up_per_listing_and_the_ceiling_follows_the_exchange() -> None:
    assert [cr.net(p) for p in (40, 42, 43, 45)] == [36, 37, 38, 40]
    assert cr.net(5 * 42) == 189  # 5 num anúncio só: a taxa arredonda uma vez
    # 22/12: 💎 a 1.620.000. Núcleo a 40 empata com a insígnia a 5,832 mi; com 20%, 4,86 mi.
    assert cr.marshal_ceiling(40, 1_620_000) == 5_832_000
    assert cr.marshal_ceiling(40, 1_620_000, 0.20) == 4_860_000
    # Pelo Comandante, um décimo: 100 deles fazem o mesmo núcleo.
    assert cr.commander_ceiling(40, 1_620_000) == 583_200


def test_buying_walks_the_offers_from_the_cheapest() -> None:
    offers = [(4_750_000, 28), (4_699_999, 22), (4_760_000, 17)]
    assert cr.buy_cost(offers, 10) == 46_999_990
    assert cr.buy_cost(offers, 30) == 22 * 4_699_999 + 8 * 4_750_000
    assert cr.buy_cost(offers, 100) is None  # a vitrine não tem tudo isso


def fill(study: MarketStudy) -> None:
    at = NOW - 5 * HOUR
    study.record_tape(NOW - HOUR, [
        exchange(50, 1_600_000, at), exchange(10, 1_600_000, at + 1, selling=False),
        *(sale("insignia-marechal", 4_600_000, 5, at + i) for i in range(4)),
        sale("insignia-marechal", 3_500_000, 6, at + 5, request_id=77),
        # De amigo para amigo: não é preço.
        sale("insignia-marechal", 1, 50, at + 6),
        *(sale("nucleo-monarca", 42, 1, at + 7 + i, model.DIAMOND) for i in range(3)),
        *(sale("nucleo-monarca", 111, 1, at + 20 + i) for i in range(8)),
        sale("nucleo-monarca", 64_000_000, 1, at + 40),
    ])  # fmt: skip


def test_the_day_shows_the_exchange_the_prices_and_the_margin(
    study: MarketStudy, tmp_path: Path
) -> None:
    fill(study)
    text = read(tmp_path / "study.db")
    # 10 Marechal a 4,6 mi = 46 mi = 28,8 💎; núcleo a 42 rende 37 💎 = 59,2 mi: +29%.
    day = next(line for line in text.splitlines() if "| 1,60 mi |" in line)
    cells = [c.strip() for c in day.strip("|").split("|")]
    assert cells[2:5] == ["1,60 mi", "4,60 mi", "26"]
    assert cells[7:13] == ["42", "3", "64,00 mi", "1", "28,8", "+29%"]
    assert "Insígnia de Marechal 1, Núcleo do Monarca 8" in text


def test_the_day_also_counts_the_path_through_the_commander(
    study: MarketStudy, tmp_path: Path
) -> None:
    # Dono, 22/12: "ajusta pra nao ignorar o caminho".
    fill(study)
    study.record_tape(NOW - 1800, [sale("insignia-comandante", 370_000, 20, NOW - 2 * HOUR)])
    text = read(tmp_path / "study.db")
    # 100 Comandante a 370 mil = 37 mi = 23,1 💎; o mesmo núcleo rende 59,2 mi: +60%.
    day = next(line for line in text.splitlines() if "| 1,60 mi |" in line)
    cells = [c.strip() for c in day.strip("|").split("|")]
    assert cells[11:] == ["28,8", "+29%", "0,37 mi", "20", "23,1", "+60%"]
    head = next(line for line in text.splitlines() if line.startswith("| dia |"))
    assert head.count("|") == day.count("|")
    assert "## Pesca da Insígnia de Comandante" in text
    # Teto para o núcleo a 42: empata com Marechal a 5,92 mi e Comandante a 0,59 mi.
    top = next(line for line in text.splitlines() if line.startswith("| 42 💎 |"))
    assert "| 5,92 mi |" in top and "| 0,59 mi |" in top


def test_diamonds_given_to_a_friend_are_not_the_exchange(
    study: MarketStudy, tmp_path: Path
) -> None:
    # 22/12: 465 💎 quase de graça levavam o câmbio do dia de 1,90 para 1,53 mi.
    fill(study)
    real = [exchange(5, 1_600_000, NOW - 2 * HOUR) for _ in range(5)]
    study.record_tape(NOW - 1800, [exchange(465, 1, NOW - 2 * HOUR, selling=False), *real])
    conn = cr.connect(tmp_path / "study.db")
    try:
        assert set(cr.exchange_rates(conn, NOW - 86_400).values()) == {1_600_000}
    finally:
        conn.close()


def test_the_ceiling_uses_what_a_diamond_sells_for_now(study: MarketStudy, tmp_path: Path) -> None:
    fill(study)
    conn = sqlite3.connect(tmp_path / "study.db")
    row = "INSERT INTO book_reads (at, truncated, bids, asks, bid_diamonds, ask_diamonds, " \
          "best_bid, best_ask, real_bid, real_ask, new_orders, gone_orders) " \
          "VALUES (?, 0, 1, 1, 1, 1, ?, 0, ?, 0, 0, 0)"  # fmt: skip
    conn.execute(row, (NOW - 600, 1_900_000, 1_700_000))  # a maior compra é isca
    conn.commit()
    conn.close()
    assert "Com 1 💎 = 1,70 mi" in read(tmp_path / "study.db")
    # Leitura velha (keeper parado): volta para o câmbio do dia.
    conn = sqlite3.connect(tmp_path / "study.db")
    conn.execute("UPDATE book_reads SET at = ?", (NOW - 7 * HOUR,))
    conn.commit()
    conn.close()
    assert "Com 1 💎 = 1,60 mi" in read(tmp_path / "study.db")


def test_requests_and_the_vitrine_are_told_apart(study: MarketStudy, tmp_path: Path) -> None:
    fill(study)
    text = read(tmp_path / "study.db")
    rows = [line for line in text.splitlines() if line.startswith("| Insígnia de Marechal |")]
    assert any("| vitrine | 4 | 20 |" in r and "4,60 mi" in r for r in rows)
    assert any("| pedido | 1 | 6 |" in r and "3,50 mi" in r for r in rows)
    # 4 h vistas (da venda mais velha até a leitura): 6 insígnias = 36 por dia até 3,5 mi.
    fish = next(line for line in text.splitlines() if line.startswith("| 3,50 mi | 3"))
    assert fish == "| 3,50 mi | 36,0 | 36,0 | 3,6 |"


def test_the_shelf_says_what_folding_pays_now_and_how_long_a_core_takes_to_sell(
    study: MarketStudy, tmp_path: Path
) -> None:
    fill(study)

    def offer(oid: int, unit: int, qty: int, who: str, coin: str = model.GOLD) -> ItemOrder:
        return ItemOrder(oid, coin, unit, qty, who, False, int((NOW - 6 * HOUR) * 1000), 0)

    gone = offer(90, 41, 1, "baki", model.DIAMOND)
    study.record_items(NOW - 5 * HOUR, VITRINE, "nucleo-monarca", [gone], False)
    study.record_tape(NOW - 1800, [sale("nucleo-monarca", 41, 1, NOW - 4 * HOUR, model.DIAMOND,
                                        listing_id=90)])  # fmt: skip
    at = NOW - 600
    study.record_items(at, VITRINE, "insignia-marechal", [
        offer(1, 4_699_999, 22, "psauveur"), offer(2, 4_750_000, 28, "solitude"),
        offer(3, 5, 7, "lucas", model.DIAMOND)], False)  # fmt: skip
    study.record_items(at, VITRINE, "nucleo-monarca", [offer(4, 43, 6, "dreamshow",
                                                             model.DIAMOND)], False)  # fmt: skip
    study.record_items(at, REQUEST, "insignia-marechal", [offer(5, 3_500_000, 5, "lula")], False)
    text = read(tmp_path / "study.db")
    assert "| Insígnia de Marechal | pedido | ouro | 3.500.000 | 5 | lula |" in text
    # 47 mi; 1 núcleo a 42 (1 abaixo do menor) rende 37 💎 = 59,2 mi.
    assert ("- 1 núcleo(s) comprando 10 Marechal na vitrine: 47,00 mi (29,4 💎); vendendo a 42 💎 "
            "cada sobra 12,20 mi (+26%)") in text  # fmt: skip
    assert "- em 💎: 1 vendidos de 1; mediana de 2,0 h até vender, a 41" in text


def test_a_cut_list_never_makes_an_offer_disappear(study: MarketStudy) -> None:
    one = ItemOrder(1, model.GOLD, 10, 1, "a", False, 0, 0)
    two = ItemOrder(2, model.GOLD, 11, 1, "b", False, 0, 0)
    assert study.record_items(NOW, VITRINE, "insignia-comandante", [one, two], False) == 0
    assert study.record_items(NOW + 1, VITRINE, "insignia-comandante", [one], True) == 0
    # O mesmo id num pedido é outra ordem; outro item não some por causa deste.
    assert study.record_items(NOW + 2, REQUEST, "insignia-comandante", [one], False) == 0
    assert study.record_items(NOW + 3, VITRINE, "insignia-marechal", [], False) == 0
    assert study.record_items(NOW + 4, VITRINE, "insignia-comandante", [one], False) == 1


def test_a_study_from_before_the_patch_still_reports(study: MarketStudy, tmp_path: Path) -> None:
    fill(study)
    conn = sqlite3.connect(tmp_path / "study.db")
    conn.executescript("DROP TABLE item_orders; DROP TABLE item_reads;")
    conn.close()
    text = read(tmp_path / "study.db")
    assert "a coleta da vitrine e dos pedidos começa com o patch 27" in text
    assert "## Teto das insígnias" in text


def test_an_empty_study_does_not_break(study: MarketStudy, tmp_path: Path) -> None:
    text = read(tmp_path / "study.db")
    assert "nenhuma venda no período" in text and "a coleta ainda não rodou" in text


def test_a_day_is_split_at_midnight_in_brasilia(study: MarketStudy, tmp_path: Path) -> None:
    midnight = (cr.day_of(NOW) * 86_400) + 3 * HOUR
    study.record_tape(midnight + HOUR, [sale("insignia-marechal", 4_600_000, 1,
                                             midnight - 2 * HOUR)])  # fmt: skip
    conn = cr.connect(tmp_path / "study.db")
    try:
        hours = cr.coverage(conn, NOW - 3 * 86_400, NOW)
    finally:
        conn.close()
    assert hours == pytest.approx({cr.day_of(NOW) - 1: 2.0, cr.day_of(NOW): 1.0})


def test_the_command_prints_the_report(
    study: MarketStudy, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:  # fmt: skip
    fill(study)
    monkeypatch.setattr(time, "time", lambda: NOW)
    assert cr.main(["--db", str(tmp_path / "study.db"), "--days", "7"]) == 0
    assert "# Insígnias e núcleos: últimos 7 dias" in capsys.readouterr().out
    assert cr.main(["--db", str(tmp_path / "nada.db")]) == 1
