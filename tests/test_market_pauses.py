"""O medidor de pausas do mercado e o resultado do câmbio do robô (dono, 25/12)."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path

import pytest

from app.market import ledger as ledger_mod
from app.market import pauses
from app.market.ledger import Ledger
from app.market.pauses import Pause, PauseMeter

MIN = 60.0
MINE = "o herói está na mina"


def test_the_timer_and_the_mine_are_told_apart() -> None:
    meter = PauseMeter(start=0.0, at=0.0)
    meter.mark(15 * MIN, MINE)  # até aqui, o timer
    meter.mark(240 * MIN, pauses.LOOKING)
    pause = meter.looked(241 * MIN)
    assert pause is not None and pause.seconds == 241 * MIN
    assert pause.ranked() == [(MINE, 225 * 60), (pauses.TIMER, 15 * 60), (pauses.LOOKING, 60)]
    assert sum(pause.causes.values()) == pause.seconds


def test_a_look_within_the_limit_is_no_pause_and_starts_over() -> None:
    meter = PauseMeter(start=0.0, at=0.0)
    assert meter.looked(20 * MIN) is None
    assert (meter.start, meter.causes) == (20 * MIN, {})
    meter.mark(21 * MIN, pauses.TIMER)
    pause = meter.looked(41 * MIN)
    assert pause is not None
    assert pause.causes == {pauses.LOOKING: MIN, pauses.TIMER: 20 * MIN}


def test_the_failed_try_belongs_to_what_made_it_fail() -> None:
    meter = PauseMeter(start=0.0, at=0.0, cause=pauses.LOOKING)
    meter.mark(3 * MIN, pauses.FAILED, spent=pauses.FAILED)
    assert meter.causes == {pauses.FAILED: 3 * MIN} and meter.cause == pauses.FAILED


def test_a_clock_that_goes_back_takes_nothing_away() -> None:
    meter = PauseMeter(start=100.0, at=100.0)
    meter.mark(40.0, MINE)
    assert (meter.at, meter.causes) == (100.0, {})


def test_after_a_restart_the_hole_counts_as_down_and_the_rest_is_kept() -> None:
    meter = PauseMeter(start=0.0, at=0.0)
    meter.mark(10 * MIN, MINE)
    again = PauseMeter.load(meter.dump(), now=14 * MIN)
    pause = again.looked(25 * MIN)
    assert pause is not None and pause.start == 0.0
    assert pause.causes == {pauses.TIMER: 10 * MIN, pauses.DOWN: 15 * MIN}


@pytest.mark.parametrize("raw", [
    None, "", "{", "[]", "3", '{"start": 1}',
    '{"since": 0, "start": 5, "at": 1, "causes": {}}',
    '{"since": 0, "start": 0, "at": 99999, "causes": {}}',
    '{"since": 0, "start": 0, "at": 1, "causes": []}',
    '{"since": 0, "start": NaN, "at": 1, "causes": {}}',
])  # fmt: skip
def test_what_cannot_be_read_starts_now(raw: str | None) -> None:
    meter = PauseMeter.load(raw, now=1000.0)
    assert (meter.start, meter.at, meter.causes, meter.since) == (1000.0, 1000.0, {}, 1000.0)


def test_the_running_pause_shows_only_past_the_limit() -> None:
    meter = PauseMeter(start=0.0, at=0.0, cause=MINE)
    assert meter.running(20 * MIN) is None
    now = meter.running(21 * MIN)
    assert now is not None and now.causes == {MINE: 21 * MIN}
    assert meter.causes == {}  # só mostra


@pytest.fixture
def ledger(tmp_path: Path) -> Iterator[Ledger]:
    book = Ledger.open(tmp_path / "market.db")
    yield book
    book.close()


def test_pauses_are_kept_newest_first_and_old_ones_go(ledger: Ledger) -> None:
    day = 86_400.0
    for start in (0.0, 80 * day, 95 * day):
        ledger.record_pause(Pause(start, start + 3600, {MINE: 3600.0}))
    assert [p.start for p in ledger.pauses(0.0)] == [95 * day, 80 * day]
    assert [p.start for p in ledger.pauses(95 * day)] == [95 * day]
    assert ledger.pauses(0.0)[0].causes == {MINE: 3600.0}


def test_an_empty_book_has_no_result(ledger: Ledger) -> None:
    got = ledger.exchange_result(1000.0).to_dict()
    assert got["since"] is None and got["price"] is None
    assert got["periods"] == [{"days": d, "diamonds": 0, "gold": 0, "worth": None}
                              for d in (1, 7, None)]  # fmt: skip


def test_the_result_is_what_the_robot_bought_minus_what_it_sold(ledger: Ledger) -> None:
    day = 86_400.0
    now = 100 * day
    ledger.import_initial(at=1.0, working_diamonds=60, mid_unit=1_000_000)
    lots = sorted(ledger.lots(), key=lambda x: -x.diamonds)
    # Vendeu 10 a 1,5 mi há 20 dias e recomprou a 1,2 mi há 3; o lucro (3 mi) fica de crédito.
    ledger.record_post(1, "venda", 10, 15_000_000, lots[0].id, 0, 1, False, at=now - 21 * day)
    ledger.record_sold(1, now - 20 * day, True)
    lot = next(x for x in ledger.lots() if x.sale_unit == 1_500_000)
    ledger.record_post(2, "compra", 10, 12_000_000, lot.id, 0, 1, False, at=now - 4 * day)
    ledger.record_sold(2, now - 3 * day, True)
    # Vendeu 5 a 1,6 mi hoje (espera a recompra) e tem 5 à venda; uma cancelada não conta.
    ledger.record_post(3, "venda", 5, 8_000_000, lots[0].id, 0, 1, False, at=now - 3600)
    ledger.record_sold(3, now - 1800, True)
    ledger.record_post(4, "venda", 5, 9_000_000, lots[0].id, 0, 1, False, at=now - 900)
    ledger.record_post(5, "venda", 5, 9_000_000, lots[0].id, 0, 1, False, at=now - 900)
    ledger.record_closed(5, now - 600)
    # Uma compra nova aberta (nem recompra, nem do lucro) e uma do lucro, que já está no crédito.
    ledger.record_post(6, "compra", 10, 14_000_000, None, 0, 1, False, at=now - 300)
    ledger.record_post(7, "compra", 5, 7_000_000, None, 0, 1, False, at=now - 300,
                       origin=ledger_mod.PROFIT_BUY_ORIGIN)  # fmt: skip
    ledger.record_prices(now - 60, 1_600_000, 1_400_000)
    ledger.record_prices(now, None, 1_400_000)  # sem os dois lados não há meio
    got = ledger.exchange_result(now).to_dict()
    assert got["since"] == now - 20 * day and got["price"] == 1_500_000
    assert got["periods"] == [
        {"days": 1, "diamonds": -5, "gold": 8_000_000, "worth": 0},
        {"days": 7, "diamonds": 5, "gold": -4_000_000, "worth": 2},
        {"days": None, "diamonds": -5, "gold": 11_000_000, "worth": 2},
    ]
    assert got["waiting"] == {"diamonds": 5, "gold": 8_000_000}
    assert got["selling"] == 5 and got["credit"] == 3_000_000
    assert got["buying"] == {"diamonds": 10, "gold": 14_000_000}
