from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from app.market import ledger as ledger_mod
from app.market.ledger import Ledger, LotState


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
