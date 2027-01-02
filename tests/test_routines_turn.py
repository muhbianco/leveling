"""Uma vaga por vez nas masmorras (dono, 01/12): "a chave que ligar primeiro, bloqueia o outro
slot"; a CPU de rotina vai para quem tem a vez; e o keeper desligado desliga as rotinas (02/12)."""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Iterator
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, cast

import pytest

import app.routines.flags as flags_module
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.routines.flags import Flags, FlagStore
from app.routines.manager import CardsBusy, KeeperOff, Routines, RoutineUnavailable
from app.routines.mine import MineLeaveAsk
from app.routines.turn import DungeonBusy, DungeonTurn
from app.state import OffReason, StateStore
from tests.market_fixtures import frame, schema


@dataclass
class FakeDungeons:
    started: int = 0

    def status(self) -> dict[str, Any]:
        return {"state": "parado", "reason": ""}

    async def run(self) -> None:
        self.started += 1


@dataclass
class FakeMarket:
    woke: list[int] = field(default_factory=list)

    def status(self) -> dict[str, Any]:
        return {"state": "ativo", "reason": "", "mode": "live"}

    def ledger_report(self) -> dict[str, Any]:
        return {"lots": []}

    def wake(self) -> None:
        self.woke.append(1)

    async def run(self) -> None:
        return None


@pytest.fixture
def world(tmp_path: Path) -> Iterator[Any]:
    turn = DungeonTurn()
    ledgers: list[Ledger] = []

    async def slot(
        slot_id: int,
        market: bool = False,
        on: bool = True,
        store: StateStore | None = None,
        feed: MarketFeed | None = None,
    ) -> Routines:
        base = tmp_path / str(slot_id)
        base.mkdir()
        flags = FlagStore(base / "routines.json")
        flags.load()
        ledger = Ledger.open(base / "market.db")
        ledgers.append(ledger)
        store = store or StateStore(base / "state.json")
        if on:
            await store.set_power(True)  # rotina só liga com o keeper ligado (02/12)
        return Routines(flags, cast(Any, FakeMarket()) if market else None,
                        cast(Any, FakeDungeons()), store,
                        slot_id=slot_id, ledger=ledger, turn=turn, feed=feed)  # fmt: skip

    yield turn, slot
    for ledger in ledgers:
        ledger.close()


async def test_every_slot_shows_its_own_currency_card(world: Any) -> None:
    # Dono, 21/12: "o painel mostra o que está acontecendo in-game. coloque-o em todas as vagas".
    # A vaga sem mercado monta o cartão com o que o jogo dela mandou; sem robô, nada é dele.
    _turn, slot = world
    feed = MarketFeed()
    feed.schema = schema()
    feed.on_frame(frame("character_patch_inventory"))
    two = await slot(2, feed=feed)
    card = two.status()["currencies"]
    assert (card["diamonds"], card["gold"]) == (323, 38_516_201)
    assert {c["id"]: c["qty"] for c in card["items"]} == {
        "pedra-encantamento": 25,
        "insignia-comandante": 0,
        "insignia-marechal": 6,
        "nucleo-monarca": 1,
        "nucleo-absoluto": 0,
    }
    assert card["market"] is None  # o jogo só manda as ordens com o mercado aberto
    assert 0 <= card["age_s"] <= 5
    # Ainda sem nada do jogo: o cartão aparece com "—", nunca zero.
    blank = (await slot(3, feed=MarketFeed())).status()["currencies"]
    assert blank["diamonds"] is None and blank["age_s"] is None
    # Sem feed (MARKET_MODE=off não chega aqui, mas o contrato fica): sem cartão.
    assert "currencies" not in (await slot(4)).status()


async def test_market_slot_keeps_the_card_from_the_market(world: Any) -> None:
    # A vaga do mercado segue com o cartão do MarketRunner (com as ordens do robô marcadas).
    _turn, slot = world
    feed = MarketFeed()
    feed.schema = schema()
    feed.on_frame(frame("character_patch_inventory"))
    one = await slot(1, market=True, feed=feed)
    assert "currencies" not in one.status()  # o FakeMarket não manda: o Routines não sobrepõe


async def test_first_switch_on_blocks_the_other_slots(world: Any) -> None:
    turn, slot = world
    one, two, three = await slot(1, market=True), await slot(2), await slot(3)
    await two.set_flags(None, True)
    assert turn.holder() == 2
    with pytest.raises(DungeonBusy) as busy:
        await one.set_flags(None, True)
    assert busy.value.holder == 2 and not one.flags.flags.dungeons
    with pytest.raises(DungeonBusy):
        await three.set_flags(None, True)
    # Desligar (pelo painel ou a rotina no fim das chaves) libera a vez.
    await two.set_flags(None, False)
    assert turn.holder() is None
    await three.set_flags(None, True)
    assert turn.holder() == 3
    assert one.status()["dungeon_turn"] == {"blocked_by": 3}
    assert three.status()["dungeon_turn"] == {"blocked_by": None}


async def test_two_clicks_at_the_same_time_switch_only_one_on(world: Any) -> None:
    _turn, slot = world
    two, three = await slot(2), await slot(3)
    results = await asyncio.gather(
        two.set_flags(None, True), three.set_flags(None, True), return_exceptions=True
    )
    assert sum(isinstance(r, DungeonBusy) for r in results) == 1
    assert [two.flags.flags.dungeons, three.flags.flags.dungeons].count(True) == 1


async def test_two_switches_left_on_the_older_one_has_the_turn(tmp_path: Path) -> None:
    # Arquivos de antes da regra (ou mexidos à mão): a vez é da chave ligada há mais tempo; empate,
    # a vaga de número menor.
    turn = DungeonTurn()
    for slot_id, at in ((2, "2026-12-01T18:00:00Z"), (3, "2026-12-01T17:00:00Z")):
        path = tmp_path / f"{slot_id}.json"
        path.write_text(json.dumps({"dungeons": True, "dungeons_at": at}), encoding="utf-8")
        flags = FlagStore(path)
        flags.load()
        turn.register(slot_id, flags)
    assert turn.holder() == 3
    assert turn.blocked_by(2) == 3 and turn.blocked_by(3) is None
    tie = FlagStore(tmp_path / "1.json")
    (tmp_path / "1.json").write_text(
        json.dumps({"dungeons": True, "dungeons_at": "2026-12-01T17:00:00Z"}), encoding="utf-8"
    )
    tie.load()
    turn.register(1, tie)
    assert turn.holder() == 1
    turn.unregister(1)
    assert turn.holder() == 3


async def test_slot_without_market_only_has_the_dungeon_switch(world: Any) -> None:
    _turn, slot = world
    two = await slot(2)
    for kwargs in ({"market": True}, {"gold_profit": False}, {"brain": True},
                   {"brain_auto": True}):  # fmt: skip
        with pytest.raises(RoutineUnavailable):
            await two.set_flags(kwargs.pop("market", None), None, **kwargs)
    assert not two.flags.flags.market
    status = two.status()
    assert status["has_market"] is False and status["flags"]["dungeons"] is False
    report = await asyncio.to_thread(two.ledger_report)
    assert report == {"runs": [], "brain": None}
    two.start(lambda _t: None)
    await asyncio.gather(*two.tasks)
    assert [t.get_name() for t in two.tasks] == ["dungeons-2"]


async def test_cpu_keeps_the_market_slot_above_the_other_dungeon(world: Any) -> None:
    # Dono, 01/12: "embora o Acais possa ligar a masmorra, o mercado e o cérebro vão ficar ligados
    # na minha conta. cuidado com as prioridades de cpu".
    _turn, slot = world
    one, two, three = await slot(1, market=True), await slot(2), await slot(3)
    assert [r.cpu_tier() for r in (one, two, three)] == [None, None, None]
    await one.set_flags(True, None)
    await two.set_flags(None, True)
    assert [r.cpu_tier() for r in (one, two, three)] == ["rotina", "masmorra", None]
    # Duas chaves ligadas (arquivo antigo): só a que tem a vez sobe.
    await three.flags.set(dungeons=True)
    assert three.cpu_tier() is None
    await two.set_flags(None, False)
    assert three.cpu_tier() == "masmorra"
    # Mercado desligado: a vaga do dono só sobe se ela mesma tiver a masmorra com a vez.
    await one.set_flags(False, None)
    assert one.cpu_tier() is None
    await three.set_flags(None, False)
    await one.set_flags(None, True)
    assert one.cpu_tier() == "rotina"


async def test_stopping_a_slot_gives_the_turn_back(world: Any) -> None:
    turn, slot = world
    two, three = await slot(2), await slot(3)
    await two.set_flags(None, True)
    await two.stop()  # instância removida ou trocada: sai da conta da vez
    assert turn.holder() is None
    await three.set_flags(None, True)
    assert turn.holder() == 3


async def test_switching_the_keeper_off_switches_every_routine_off(
    world: Any, tmp_path: Path
) -> None:
    # Dono, 02/12: "quando eu desligar o jogo, tudo precisa desligar junto".
    _turn, slot = world
    store = StateStore(tmp_path / "state-1.json")
    one = await slot(1, market=True, store=store)
    await one.set_flags(True, True, gold_profit=True, brain=True)
    await store.set_power(False)  # pelo painel
    flags = one.flags.flags
    assert not (flags.market or flags.dungeons or flags.brain or flags.brain_auto)
    assert flags.gold_profit  # a moeda do lucro é escolha, não rotina: fica
    assert store.events(1)[0].message == (
        "Rotinas desligadas junto com o keeper: mercado, masmorras e cérebro (voltam quando ele "
        "religar)"
    )
    again = FlagStore(tmp_path / "1" / "routines.json")
    again.load()
    assert not again.flags.market and not again.flags.dungeons and again.flags.gold_profit
    assert again.flags.resume == ("market", "dungeons", "brain")
    # Só muda o motivo, já com tudo desligado: nenhum evento a mais, e a lista fica.
    await store.set_power(False, OffReason.ERROR, "teste")
    assert store.events(1)[0].kind == "erro"
    assert one.flags.flags.resume == ("market", "dungeons", "brain")
    # Dono, 20/12: "quando a gente religar a flag central. é faça as flags religarem como estavam
    # antes de desligar".
    await store.set_power(True)
    flags = one.flags.flags
    assert flags.market and flags.dungeons and flags.brain and not flags.brain_auto
    assert flags.resume == ()
    assert (
        store.events(1)[0].message == "Rotinas religadas como estavam: mercado, masmorras e cérebro"
    )
    # A conta entrou em outro aparelho (o keeper sai sozinho): desliga junto também.
    await one.set_flags(False, None, brain=False)
    await store.set_power(False, OffReason.REPLACED, "outro aparelho")
    assert not one.flags.flags.dungeons
    assert (
        store.events(1)[0].message
        == "Rotinas desligadas junto com o keeper: masmorras (voltam quando ele religar)"
    )


async def test_the_dungeons_stay_off_when_another_slot_took_the_turn(
    world: Any, tmp_path: Path
) -> None:
    # A volta das rotinas (20/12) respeita a vez das masmorras: uma vaga por vez.
    turn, slot = world
    store = StateStore(tmp_path / "state-1.json")
    one = await slot(1, market=True, store=store)
    two = await slot(2)
    await one.set_flags(True, True, materials=True)
    await store.set_power(False)
    assert not one.flags.flags.materials
    await two.set_flags(None, True)
    await store.set_power(True)
    flags = one.flags.flags
    assert flags.market and flags.materials
    assert not flags.dungeons and turn.holder() == 2
    messages = [e.message for e in store.events(2)]
    assert messages == ["Ficou desligada: masmorras (a vez é da instância 2)",
                        "Rotinas religadas como estavam: mercado e chaves e pedras"]  # fmt: skip
    # A lista já foi usada: desligar e religar com tudo desligado não religa nada.
    await one.set_flags(False, None, materials=False)
    await store.set_power(False)
    await store.set_power(True)
    assert not one.flags.flags.market and store.events(1)[0].message.startswith("Ligado")


async def test_a_routine_does_not_switch_on_with_the_keeper_off(world: Any) -> None:
    turn, slot = world
    one = await slot(1, market=True, on=False)
    for args, kwargs in (((True, None), {}), ((None, True), {}),
                         ((None, None), {"brain": True}),
                         ((None, None), {"brain_auto": True})):  # fmt: skip
        with pytest.raises(KeeperOff):
            await one.set_flags(*args, **kwargs)
    assert one.flags.flags == Flags() and turn.holder() is None
    # Desligar e escolher a moeda do lucro valem sempre.
    await one.set_flags(False, False, gold_profit=True)
    assert one.flags.flags.gold_profit


async def test_the_boot_switches_off_what_an_old_file_left_on(tmp_path: Path) -> None:
    # Arquivo de antes de 02/12: keeper desligado e rotinas ligadas (o painel do dono, 02/12).
    path = tmp_path / "routines.json"
    path.write_text(json.dumps({"market": True, "dungeons": True, "brain": True}), "utf-8")
    flags = FlagStore(path)
    flags.load()
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    try:
        routines = Routines(flags, cast(Any, FakeMarket()), cast(Any, FakeDungeons()), store,
                            slot_id=1, ledger=ledger)  # fmt: skip
        await routines.keeper_off()  # o que o boot faz com o keeper desligado
        assert flags.flags == replace(Flags(), changed_at=flags.flags.changed_at,
                                      dungeons_at=flags.flags.dungeons_at,
                                      resume=("market", "dungeons", "brain"))  # fmt: skip
        await routines.keeper_off()  # de novo: nada a fazer, nenhum evento a mais
        assert len(store.events(10)) == 1
    finally:
        ledger.close()


async def test_a_routine_being_switched_on_while_the_keeper_goes_off_ends_off(
    world: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A chave "ligada" está gravando quando o keeper desliga (erro ou outro aparelho): a desligada
    # entra no lock das chaves atrás dela e não lê o estado de antes.
    _turn, slot = world
    store = StateStore(tmp_path / "state-1.json")
    one = await slot(1, market=True, store=store)
    gate = threading.Event()
    real = flags_module.write_json_atomic

    def slow(path: Path, data: Any) -> None:
        gate.wait(2)
        real(path, data)

    monkeypatch.setattr(flags_module, "write_json_atomic", slow)
    switching = asyncio.create_task(one.set_flags(None, True))
    await asyncio.sleep(0.05)
    off = asyncio.create_task(store.set_power(False, OffReason.REPLACED, "outro aparelho"))
    await asyncio.sleep(0.05)
    gate.set()
    await asyncio.gather(switching, off)
    assert not one.flags.flags.dungeons


@dataclass
class FakeMine:
    active: bool = False
    asked: int = 0
    live: str | None = None  # a chave do bilhete que o herói está jogando (19/12)
    leaves: int = 0

    async def request_now(self) -> None:
        self.asked += 1

    def live_flag(self) -> str | None:
        return self.live

    def leave_ask(self) -> MineLeaveAsk:
        return MineLeaveAsk("azul", 37)

    def allow_leave(self) -> None:
        self.leaves += 1

    def status(self) -> dict[str, Any]:
        return {"state": "parado", "reason": ""}

    async def run(self) -> None:
        return None


async def test_the_blue_mine_and_the_ore_priority(tmp_path: Path) -> None:
    # Dono, 13/12: "criar toogle pra fazer o portal azul tbm" e os minérios.
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    await store.set_power(True)
    ledger = Ledger.open(tmp_path / "market.db")
    try:
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=1,
                            ledger=ledger, mine=cast(Any, FakeMine()))  # fmt: skip
        await routines.set_flags(None, None, mine_blue=True, mine_prio=["lunar", "cristal"])
        assert flags.flags.mine_blue and not flags.flags.mine
        assert flags.flags.mine_prio == ("lunar", "cristal")
        assert routines.status()["flags"]["mine_prio"] == ["lunar", "cristal"]
        messages = [e.message for e in store.events(10)]
        assert "Mina ligada (portal azul): viagem às 04:00" in messages
        assert "Mina: prioridade dos minérios: 1 lunar · 2 cristal bruto" in messages
        await store.set_power(False)
        assert not flags.flags.mine_blue and flags.flags.mine_prio == ("lunar", "cristal")
        assert store.events(1)[0].message == (
            "Rotinas desligadas junto com o keeper: mina azul (voltam quando ele religar)"
        )
        # Com o keeper desligado, o portal não liga; a prioridade muda.
        with pytest.raises(KeeperOff):
            await routines.set_flags(None, None, mine_blue=True)
        await routines.set_flags(None, None, mine_prio=["rubra"])
        assert flags.flags.mine_prio == ("rubra",) and not flags.flags.mine_blue
    finally:
        ledger.close()


async def test_the_ticket_flag_goes_off_only_with_the_loss_confirmed(tmp_path: Path) -> None:
    # Dono, 19/12: "O keeper nunca sai de uma mineração. Se a flag for desligada durante a
    # mineração. Exigir confirmação no keeper e avisar que vai perder x tempo de mineração".
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    await store.set_power(True)
    ledger = Ledger.open(tmp_path / "market.db")
    try:
        mine = FakeMine(live="mine_blue")
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=1,
                            ledger=ledger, mine=cast(Any, mine))  # fmt: skip
        await routines.set_flags(None, None, mine=True, mine_blue=True)
        with pytest.raises(MineLeaveAsk) as ask:
            await routines.set_flags(None, None, mine_blue=False)
        assert (ask.value.portal, ask.value.minutes) == ("azul", 37)
        assert flags.flags.mine_blue and mine.leaves == 0
        # As outras chaves (a do vermelho, a hora) não perguntam.
        await routines.set_flags(None, None, mine=False, mine_hour=5)
        assert not flags.flags.mine and flags.flags.mine_hour == 5 and mine.leaves == 0
        await routines.set_flags(None, None, mine_blue=False, confirm_leave=True)
        assert not flags.flags.mine_blue and mine.leaves == 1
        # Sem bilhete em andamento, nada a confirmar.
        mine.live = None
        await routines.set_flags(None, None, mine_blue=True)
        await routines.set_flags(None, None, mine_blue=False)
        assert not flags.flags.mine_blue and mine.leaves == 1
    finally:
        ledger.close()


async def test_mine_now_goes_to_the_mine_routine(tmp_path: Path) -> None:
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    await store.set_power(True)
    ledger = Ledger.open(tmp_path / "market.db")
    try:
        mine = FakeMine()
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=1,
                            ledger=ledger, mine=cast(Any, mine))  # fmt: skip
        await routines.mine_now()
        assert mine.asked == 1
        await store.set_power(False)
        with pytest.raises(KeeperOff):
            await routines.mine_now()
        assert mine.asked == 1
        bare = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=2, ledger=ledger)
        with pytest.raises(RoutineUnavailable):
            await bare.mine_now()
    finally:
        ledger.close()


async def test_the_gold_mine_switch_and_its_choices(tmp_path: Path) -> None:
    # Dono, 17/12: a chave do dourado; quantos e em qual portal valem com o keeper desligado.
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    await store.set_power(True)
    ledger = Ledger.open(tmp_path / "market.db")
    try:
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=1,
                            ledger=ledger, mine=cast(Any, FakeMine()))  # fmt: skip
        await routines.set_flags(None, None, mine_gold=True, mine_gold_count=2)
        assert flags.flags.mine_gold and flags.flags.mine_gold_count == 2
        status = routines.status()["flags"]
        assert status["mine_gold"] is True and status["mine_gold_portal"] == "blue"
        assert store.events(1)[0].message == (
            "Mina com dourado ligada: 2 por dia no portal azul, depois dos bilhetes do dia das "
            "chaves ligadas (sem dourado, compra com diamante)"
        )
        await store.set_power(False)
        assert not flags.flags.mine_gold and flags.flags.mine_gold_count == 2
        off = "Rotinas desligadas junto com o keeper: mina com dourado (voltam quando ele religar)"
        assert store.events(1)[0].message == off
        with pytest.raises(KeeperOff):
            await routines.set_flags(None, None, mine_gold=True)
        await routines.set_flags(None, None, mine_gold_count=3, mine_gold_portal="red")
        assert (flags.flags.mine_gold_count, flags.flags.mine_gold_portal) == (3, "red")
    finally:
        ledger.close()


async def test_the_red_mine_mode_switch(tmp_path: Path) -> None:
    # Dono, 18/12: "nao quero mais entrar hostil, vamos sempre pacifico. ou coloque toogle pra isso
    # tbm". Pacífico por padrão; a chave vale com o keeper desligado (é escolha, não rotina).
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    try:
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=1,
                            ledger=ledger, mine=cast(Any, FakeMine()))  # fmt: skip
        assert routines.status()["flags"]["mine_hostile"] is False
        await routines.set_flags(None, None, mine_hostile=True)
        assert flags.flags.mine_hostile and store.events(1)[0].message == "Mina vermelha no Hostil"
        await routines.set_flags(None, None, mine_hostile=False)
        assert store.events(1)[0].message == "Mina vermelha no Pacífico"
        reloaded = FlagStore(tmp_path / "routines.json")
        reloaded.load()
        assert reloaded.flags.mine_hostile is False
        bare = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=2, ledger=ledger)
        with pytest.raises(RoutineUnavailable):
            await bare.set_flags(None, None, mine_hostile=True)
    finally:
        ledger.close()


async def test_the_fornalha_switch(tmp_path: Path) -> None:
    # Dono, 19/12: "quando o banner dela aparecer, vamos segui-la". Desligada por padrão; é escolha
    # (vale com o keeper desligado), como o modo da Praça.
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    try:
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=1,
                            ledger=ledger, mine=cast(Any, FakeMine()))  # fmt: skip
        assert routines.status()["flags"]["mine_boss"] is False
        await routines.set_flags(None, None, mine_boss=True)
        assert flags.flags.mine_boss
        assert store.events(1)[0].message.startswith("Mina vermelha: luta com a Fornalha Viva")
        await routines.set_flags(None, None, mine_boss=False)
        assert store.events(1)[0].message.startswith("Mina vermelha: sem luta com a Fornalha")
        reloaded = FlagStore(tmp_path / "routines.json")
        reloaded.load()
        assert reloaded.flags.mine_boss is False
    finally:
        ledger.close()


@dataclass
class FakeCards:
    woke: int = 0
    refusal: str | None = None

    def start_refusal(self) -> str | None:
        return self.refusal

    def status(self) -> dict[str, Any]:
        return {"state": "esperando", "reason": "", "shadows": []}

    def wake(self) -> None:
        self.woke += 1

    async def run(self) -> None:
        return None


async def test_the_cards_switch_and_the_chosen_shadow(tmp_path: Path) -> None:
    # Dono, 20/12: "uma toogle que faz o keeper a upar a carta de ataque mais 'proxima'" e "precisa
    # ter uma caixa pra selecionar qual das sombras/cartas upar". A chave é rotina (só com o keeper
    # ligado, desliga junto com ele); a escolha da sombra vale sempre.
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    cards = FakeCards()
    try:
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=2,
                            ledger=ledger, cards=cast(Any, cards))  # fmt: skip
        status = routines.status()
        assert status["flags"]["cards"] is False and status["flags"]["cards_target"] == ""
        assert status["cards"]["state"] == "esperando"
        with pytest.raises(KeeperOff):
            await routines.set_flags(None, None, cards=True)
        await routines.set_flags(None, None, cards_target="Formiga-Soldado")
        assert flags.flags.cards_target == "Formiga-Soldado" and cards.woke == 1
        assert store.events(1)[0].message == "Cartas: a sombra escolhida agora é Formiga-Soldado"
        await store.set_power(True)
        # Com o herói na mina ou numa masmorra (20/12), não começa.
        cards.refusal = "o herói está na mina"
        with pytest.raises(CardsBusy) as busy:
            await routines.set_flags(None, None, cards=True)
        assert busy.value.reason == "o herói está na mina" and not flags.flags.cards
        cards.refusal = None
        await routines.set_flags(None, None, cards=True)
        assert flags.flags.cards and cards.woke == 2
        assert store.events(1)[0].message == (
            "Cartas: começou a subir a carta de Formiga-Soldado (a chave desliga sozinha no fim)"
        )
        await routines.set_flags(None, None, cards_target="")
        assert store.events(1)[0].message == (
            "Cartas: sem escolha, sobe a carta de ATK mais perto de subir"
        )
        await store.set_power(False)
        assert not flags.flags.cards
        assert store.events(1)[0].message == (
            "Rotinas desligadas junto com o keeper: cartas (voltam quando ele religar)"
        )
        # Religou: o processo volta (estava no meio quando o keeper desligou).
        await store.set_power(True)
        assert flags.flags.cards and cards.woke == 4
        await routines.set_flags(None, None, cards=False)
        assert store.events(1)[0].message == "Cartas: desligada no painel"
        bare = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=3, ledger=ledger)
        assert bare.status()["cards"] is None
        with pytest.raises(RoutineUnavailable):
            await bare.set_flags(None, None, cards_target="Formiga-Soldado")
    finally:
        ledger.close()


@dataclass
class FakeThrone:
    woke: int = 0
    restarts: int = 0
    active: bool = False
    asked: int = 0

    def status(self) -> dict[str, Any]:
        return {"state": "esperando", "reason": ""}

    def pause_reason(self) -> str | None:
        return "pausado: o herói está no Trono da Tormenta" if self.active else None

    def wake(self, switched_on: bool = False) -> None:
        self.woke += 1
        self.restarts += switched_on

    async def request_now(self) -> None:
        self.asked += 1

    async def run(self) -> None:
        return None


async def test_the_throne_switch_and_its_choices(tmp_path: Path) -> None:
    # 01/01: a chave é rotina (só com o keeper ligado, desliga e volta com ele); o truque, os
    # talentos e o Status são escolhas e valem sempre.
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    throne = FakeThrone()
    try:
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=2,
                            ledger=ledger, throne=cast(Any, throne))  # fmt: skip
        status = routines.status()
        assert status["throne"]["state"] == "esperando" and status["flags"]["throne"] is False
        assert status["flags"]["throne_trick"] is True
        with pytest.raises(KeeperOff):
            await routines.set_flags(None, None, throne=True)
        with pytest.raises(KeeperOff):
            await routines.throne_now()
        await routines.set_flags(None, None, status_slot=2)
        assert store.events(1)[0].message == (
            "Talentos: no Trono, não troco; na caçada, não troco. Status: 2"
        )
        await routines.set_flags(None, None, throne_trick=False)
        assert not flags.flags.throne_trick
        await store.set_power(True)
        await routines.set_flags(None, None, throne=True)
        assert flags.flags.throne and throne.woke == 1 and throne.restarts == 1
        await routines.throne_now()
        assert throne.asked == 1
        # Lutando, a vaga sobe na fila da CPU como na mina.
        assert routines.cpu_tier() is None
        throne.active = True
        assert routines.cpu_tier() == "masmorra"
        await store.set_power(False)
        assert not flags.flags.throne and flags.flags.resume == ("throne",)
        await store.set_power(True)
        assert flags.flags.throne and throne.restarts == 1  # voltou, não foi ligada de novo
        bare = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=3, ledger=ledger)
        assert bare.status()["throne"] is None
        with pytest.raises(RoutineUnavailable):
            await bare.set_flags(None, None, throne_talent=1)
        with pytest.raises(RoutineUnavailable):
            await bare.throne_now()
    finally:
        ledger.close()


async def test_the_light_drawing_switch(tmp_path: Path) -> None:
    # 02/01: escolha da vaga, não rotina. Vale com o keeper desligado e não sai do lugar com ele.
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    draw = FakeDraw()
    try:
        routines = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=2,
                            ledger=ledger, draw=cast(Any, draw))  # fmt: skip
        status = routines.status()
        assert status["flags"]["light_draw"] is False and status["draw"] == {"state": "off"}
        await routines.set_flags(None, None, light_draw=True)
        assert flags.flags.light_draw and draw.woke == 1
        assert store.events(1)[0].message.startswith("Desenho econômico ligado")
        await store.set_power(True)
        await store.set_power(False)
        assert flags.flags.light_draw and "light_draw" not in flags.flags.resume
        again = FlagStore(tmp_path / "routines.json")
        again.load()
        assert again.flags.light_draw
        await routines.set_flags(None, None, light_draw=False)
        assert not flags.flags.light_draw and draw.woke == 2
        bare = Routines(flags, None, cast(Any, FakeDungeons()), store, slot_id=3, ledger=ledger)
        assert bare.status()["draw"] is None
        with pytest.raises(RoutineUnavailable):
            await bare.set_flags(None, None, light_draw=True)
    finally:
        ledger.close()


class FakeDraw:
    def __init__(self) -> None:
        self.woke = 0

    def wake(self) -> None:
        self.woke += 1

    def status(self) -> dict[str, str]:
        return {"state": "off"}
