"""O Trono da Tormenta (01/01): a viagem inteira com um jogo de mentira, e o que não pode dar
errado, as peças do herói, em cada jeito de a luta acabar."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market.feed import MarketFeed
from app.policy import Phase
from app.routines import dungeon_ui as dui
from app.routines import throne
from app.routines import throne_ui as tui
from app.routines.flags import OWNER_BUILDS, FlagStore
from app.routines.throne import (
    AFK,
    MAX_TRIES,
    MAX_TRIPS,
    RETRY_S,
    ThroneRefused,
    ThroneRunner,
    day_of,
    next_boss,
)
from app.routines.throne_ui import BossCard, can_trick
from app.state import StateStore

# 01/01/2027 20:00 em Brasília = 23:00 UTC.
EVENING = datetime(2027, 1, 1, 23, 0, tzinfo=UTC).timestamp()
ARCHER = ["Tiro Preciso", "Disparo Duplo", "Chuva de Flechas", "Foco do Caçador",
          "Sentença do Julgamento", "Rolamento"]  # fmt: skip
GEAR = {
    "CAPACETE": ("Coroa da Ruína +11", "MONARCA", "5.306"),
    "PEITORAL": ("Armadura do Dente Real (Arqueiro) +6", "MONARCA", "15.084"),
    "ARMA": ("Arco da Corte Congelada (Arqueiro) +15", "ABSOLUTO", "30.522"),
    "LUVAS": ("Luvas de Arqueiro +14", "ABSOLUTO", "10.674"),
    "COLAR": ("Colar do Âmbar Profundo", "INCOMUM", ""),
    "ANEL": ("Anel da Pedra Rubra", "INCOMUM", ""),
}
COMBAT = {"CAPACETE", "PEITORAL", "ARMA", "LUVAS"}


@dataclass
class Clock:
    now: float = EVENING

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeSlot:
    viewers: int = 0
    phase: Phase = Phase.JOGANDO


@dataclass
class Game:
    """O jogo de mentira: cada luta dura `fight_s` e acaba como `results` manda (ganha, no fim da
    lista). As peças saem do corpo, e o script da luta veste as de combate no meio dela."""

    clock: Clock
    hunting: str | None = "op-7"
    party_hunt: str | None = None
    afk: bool = False
    done_today: bool = False
    dark: bool = False
    results: list[bool] = field(default_factory=list)
    fight_s: float = 45.0
    skills: list[str] = field(default_factory=lambda: list(ARCHER))
    worn: dict[str, tuple[str, str, str]] = field(default_factory=lambda: dict(GEAR))
    bag: list[tuple[str, str, str]] = field(default_factory=list)
    lost: set[str] = field(default_factory=set)  # peças que o jogo não deixa vestir
    talents: int = 1
    status: int = 2
    seoul: bool = True
    tree_unseen: bool = False
    start_why: str = ""
    off_why: str = ""
    dress_in_fight: bool = True
    veil: str = ""  # a janela que o jogo abriu por cima
    crash_at: float | None = None  # a tela quebra neste instante da luta (e segue quebrada)
    crashing: int = 0
    bosses: tuple[str, ...] = ("Abyron",)
    beaten: set[str] = field(default_factory=set)
    boss: str = "Abyron"
    vanish: bool = False  # a luta some da tela sem o fim
    slow: dict[str, int] = field(default_factory=dict)  # script -> quantos pedidos estouram
    leaves_at: float | None = None  # 0: a saída da caçada só se confirma 40 s depois
    opens_late: float = 0.0  # a arena abre tantos segundos depois do botão
    on_watch: Callable[[], None] = lambda: None  # o que o dono faz no meio da luta
    strangers: int = 0  # quantas contagens um estranho para, entrando no grupo
    group: str = ""  # "nosso", "do dono" ou "" (sem grupo)
    members: int = 0
    stalled: bool = False
    hiccups: int = 0  # pedidos à página que estouram no meio da luta
    started_at: float | None = None
    ended: bool = False
    won: bool = False
    plans: list[str] = field(default_factory=list)
    worn_at_start: list[int] = field(default_factory=list)
    talents_at_start: list[int] = field(default_factory=list)
    calls: list[str] = field(default_factory=list)

    late_until: float = 0.0

    def fighting(self) -> bool:
        if self.started_at is None or self.clock.now < self.late_until:
            return False
        if self.clock.now - self.started_at >= self.fight_s and not self.ended:
            if self.vanish:
                self.started_at, self.hunting = None, None
                return False
            self.ended = True
            self.won = self.results.pop(0) if self.results else True
            if self.won:
                self.beaten.add(self.boss)
                self.done_today = self.beaten >= set(self.bosses)
        return True

    def wear(self, slot: str, item: tuple[str, str, str]) -> None:
        if slot in self.worn:
            self.bag.append(self.worn[slot])
        self.bag.remove(item)
        self.worn[slot] = item

    async def evaluate(self, script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if self.slow.get(script):
            self.slow[script] -= 1
            self.clock.now += 30
            raise TimeoutError
        inside = self.fighting()
        if self.leaves_at and self.clock.now >= self.leaves_at:
            self.hunting, self.leaves_at = None, None
        if script == dui.STATE_JS:
            return {"afk": self.afk, "modals": [], "hud": "", "arena": False, "inDg": False,
                    # O "Sair da caçada" aparece na arena também.
                    "inMine": False, "inHunt": self.hunting is not None or inside}  # fmt: skip
        if script == dui.HUNT_SPOT_JS:
            return {"ok": True, "op": self.hunting, "dif": "d3", "name": "Arauto", "tab": "hunts"}
        if script == dui.CLOSE_PANEL_JS:
            return {"ok": True}
        if script == dui.CLOSE_MODALS_JS:
            return {"ok": True, "detail": []}
        if script == tui.CLEAR_JS:
            closed, self.veil = ([self.veil] if self.veil else []), ""
            return {"ok": True, "detail": closed}
        if script == dui.LEAVE_JS:
            self.calls.append("leave-hunt")
            if self.leaves_at is not None:
                self.leaves_at = self.clock.now + 40
                return {"ok": True}
            self.hunting = None
            return {"ok": True}
        if script == dui.GROUP_HUNT_JS:
            if self.party_hunt is None:
                return {"ok": False, "why": "sem_botao_do_grupo"}
            self.hunting = self.party_hunt
            return {"ok": True}
        if script == dui.RETURN_HUNT_JS:
            # O que não pode acontecer: o herói na caçada sem as peças de combate.
            self.calls.append(f"return:{arg['op']}:{len(COMBAT & set(self.worn))}")
            self.hunting = arg["op"]
            return {"ok": True}
        if script == tui.STATE_JS:
            return {"inThrone": inside, "afk": self.afk, "ended": self.ended, "won": self.won,
                    "text": "VITÓRIA NO TRONO 1 Pedra da Maré" if self.ended else "",
                    "skills": self.skills}  # fmt: skip
        if script == tui.READ_PANEL_JS:
            self.calls.append("panel")
            cards = [{"text": f"{i} {b} Normal, Desafio 2", "dark": self.dark, "name": b,
                      "stage": f"Normal, Desafio {3 if b in self.beaten else 2}",
                      "road": [2 if b in self.beaten else 1, 50],
                      "done": self.done_today or b in self.beaten}
                     for i, b in enumerate(self.bosses, 1)]  # fmt: skip
            cards.append({"text": "2 ??? Chega em 3 dias", "done": False, "dark": True,
                          "name": "???", "stage": "Chega em 3 dias", "road": []})  # fmt: skip
            return {"ok": True, "stage": "Normal, Desafio 2", "count": self.members,
                    "cards": cards}  # fmt: skip
        if script == tui.START_JS:
            assert arg["boss"] in self.bosses and arg["ours"] is (self.group == "nosso")
            if self.start_why:
                return {"ok": False, "why": self.start_why}
            self.calls.append("start")
            self.group = self.group or "nosso"
            note = "nosso" if self.group == "nosso" else ""
            self.stalled = self.strangers > 0
            if self.stalled:
                self.strangers -= 1
                return {"ok": True, "detail": ["Normal, Desafio 2"], "note": note}
            self.boss = arg["boss"]
            self.late_until = self.clock.now + self.opens_late
            self.started_at, self.ended = self.clock.now, False
            self.worn_at_start.append(len(self.worn))
            self.talents_at_start.append(self.talents)
            return {"ok": True, "detail": ["Normal, Desafio 2"], "note": note}
        if script == tui.STALLED_JS:
            return self.stalled
        if script == tui.LEAVE_GROUP_JS:
            self.calls.append("leave-group")
            self.group = ""
            return {"ok": True}
        if script == tui.BRAIN_JS:
            self.plans.append(arg["plan"] + (" (segue)" if arg["keep"] else ""))
            return {"ok": True}
        if script == tui.WATCH_JS:
            self.on_watch()
            took = 0.0 if self.started_at is None else self.clock.now - self.started_at
            if self.hiccups and took > 10:
                self.hiccups -= 1
                self.clock.now += 5
                raise TimeoutError
            if self.crash_at is not None and took >= self.crash_at:
                if self.crash_at >= 0:
                    self.crash_at, self.crashing = -1.0, 4
                self.crashing -= 1
                if not self.crashing:
                    self.crash_at = None
                raise PlaywrightError("Target closed")
            bare = bool(self.plans) and self.plans[-1].split()[0] in ("truque", "vestir")
            if bare and self.dress_in_fight and took > 20:
                for slot in COMBAT - set(self.worn):
                    self.wear(slot, GEAR[slot])
                bare = False
            return {"ok": True, "phase": "espera" if bare else "normal", "hp": 50, "max": 100,
                    "bare": bare, "mecs": [{"c": "mare", "ok": True, "perf": False}],
                    "stats": {"downs": 1, "by": ["cauda"]}, "log": ["0 mecanica mare"]}  # fmt: skip
        if script == tui.STOP_JS:
            return {"ok": True}
        if script == tui.CLOSE_END_JS:
            self.started_at, self.ended = None, False
            return {"ok": True}
        if script == tui.GEAR_READ_JS:
            return {"ok": True, "pieces": [{"slot": s, "name": n, "rank": r, "power": p}
                                           for s, (n, r, p) in self.worn.items()]}  # fmt: skip
        if script == tui.GEAR_OFF_JS:
            if self.off_why:
                # A bolsa encheu no meio: uma saiu, as outras não.
                slot, item = self.worn.popitem()
                self.bag.append(item)
                return {"ok": False, "why": self.off_why, "detail": [slot]}
            self.calls.append("undress")
            self.bag += self.worn.values()
            self.worn = {}
            return {"ok": True, "detail": []}
        if script in (tui.GEAR_BEST_JS, tui.GEAR_PIECE_JS) and self.veil:
            return {"ok": False, "why": "sem_bolsa"}
        if script == tui.GEAR_BEST_JS:
            self.calls.append("best")
            for slot in COMBAT - set(self.worn) - self.lost:
                self.wear(slot, GEAR[slot])
            return {"ok": True}
        if script == tui.GEAR_PIECE_JS:
            piece = arg["piece"]
            item = (piece["name"], piece["rank"], piece["power"])
            if self.worn.get(piece["slot"]) == item:
                return {"ok": True, "why": "ja_estava"}
            if piece["slot"] in self.lost:
                return {"ok": False, "why": "peca_nao_vestiu", "detail": [piece["name"]]}
            self.wear(piece["slot"], item)
            return {"ok": True}
        if script == tui.SLOT_JS:
            if not self.seoul and arg["want"]:
                return {"ok": False, "why": "slot_nao_trocou", "detail": ["Só em Seul."]}
            name = "talents" if arg["kind"] == tui.SLOT_TALENTS else "status"
            was = getattr(self, name)
            if not arg["want"]:
                if self.tree_unseen:
                    return {"ok": False, "why": "sem_painel"}
                return {"ok": True, "note": str(was)}
            setattr(self, name, arg["want"])
            self.calls.append(f"{name}:{arg['want']}")
            return {"ok": True, "why": "ja_estava" if was == arg["want"] else "trocou"}
        raise AssertionError("script inesperado")


@dataclass
class World:
    runner: ThroneRunner
    game: Game
    flags: FlagStore
    store: StateStore
    clock: Clock
    slot: FakeSlot
    dir: Path
    busy: list[str | None]


def build(
    path: Path,
    flags: str = '{"throne": true}',
    account: Callable[[], str] | None = None,
    game: Game | None = None,
    **more: Any,
) -> World:
    settings = Settings(
        market_emails="mear.mind@gmail.com", market_game_users="Mear", market_mode="live",
        data_dir=path,
    )  # fmt: skip
    clock = game.clock if game else Clock()
    feed = MarketFeed(clock)
    feed.view.hunter = "mear"
    slot = FakeSlot()
    g = game or Game(clock, **more)
    path.mkdir(parents=True, exist_ok=True)
    store = StateStore(path / "state.json")
    (path / "routines.json").write_text(flags, encoding="utf-8")
    store_flags = FlagStore(path / "routines.json", builds=OWNER_BUILDS)
    store_flags.load()
    busy: list[str | None] = [None]

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    runner = ThroneRunner(settings, g, slot, store, feed, store_flags, asyncio.Lock(),
                          clock=clock, sleep=sleep, path=path / "throne.json", account=account,
                          busy_with=lambda: busy[0])  # fmt: skip
    return World(runner, g, store_flags, store, clock, slot, path, busy)


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    count = [0]

    def _make(**kwargs: Any) -> World:
        count[0] += 1
        return build(tmp_path / str(count[0]), **kwargs)

    yield _make


def events(w: World) -> list[str]:
    return [e.message for e in w.store.events(100)]


def saved(w: World) -> dict[str, Any]:
    raw: dict[str, Any] = json.loads((w.dir / "throne.json").read_text(encoding="utf-8"))
    return raw


def test_the_prize_day_turns_at_midnight_with_some_slack() -> None:
    midnight = datetime(2027, 1, 2, 3, 0, tzinfo=UTC).timestamp()
    assert day_of(midnight - 1) == "2027-01-01"
    assert day_of(midnight + 60) == "2027-01-01"  # a tela do jogo pode demorar a virar
    assert day_of(midnight + 301) == "2027-01-02"


def test_only_the_boss_it_knows() -> None:
    abyron = BossCard("1 Abyron Normal, Desafio 2")
    assert next_boss([abyron, BossCard("2 Outro Normal, Desafio 1")])[0] == "Abyron"
    assert next_boss([BossCard("1 Abyron Vencido hoje", done=True)]) == (
        None, "o prêmio de hoje já foi",
    )  # fmt: skip
    assert next_boss([BossCard("2 Outro")])[1] == "nenhum chefe que eu conheça na tela"


def test_the_trick_needs_the_archer_skills() -> None:
    assert can_trick(ARCHER)
    assert not can_trick(["Bola de Fogo", "Foco do Caçador"])


async def test_the_trick_fight_from_the_hunt_and_back(make: Any) -> None:
    w = make()
    await w.runner.tick()
    g = w.game
    assert g.plans == ["truque"] and g.worn_at_start == [0]
    # Dono: "pra hunt uso talento tree 1. pra esse boss, vamos usar talento tree 2. status é
    # sempre o 2".
    assert g.talents_at_start == [2] and g.talents == 1 and g.status == 2
    assert g.worn == GEAR and g.bag == []
    assert g.calls[-1] == "return:op-7:4" and g.hunting == "op-7"
    assert not w.runner.active and w.runner.busy_reason() is None
    assert saved(w)["pieces"] == [] and saved(w)["trip_account"] is None
    won = next(e for e in events(w) if "venci" in e)
    assert "Abyron (Normal, Desafio 2)" in won and "1 de 1 mecânicas certas" in won
    assert "1 queda (Giro da Cauda)" in won
    assert "1 Pedra da Maré" in won
    # A próxima olhada lê "Vencido hoje" na tela e para até a virada.
    await w.runner.tick()
    await w.runner.tick()
    assert g.calls.count("start") == 1 and g.calls.count("panel") == 2
    assert w.runner.status()["done_today"] is True
    assert "renova à meia-noite" in w.runner.state.reason


async def test_the_next_day_fights_again(make: Any) -> None:
    w = make()
    await w.runner.tick()
    await w.runner.tick()
    w.clock.now += 5 * 3600
    w.game.beaten, w.game.done_today = set(), False
    await w.runner.tick()
    assert w.game.calls.count("start") == 2


async def test_flag_off_or_prize_done_never_moves_the_hero(make: Any) -> None:
    w = make(flags="{}")
    await w.runner.tick()
    assert w.game.calls == [] and w.runner.state.state == "parado"
    w = make(done_today=True)
    await w.runner.tick()
    assert w.game.calls == ["panel"] and w.game.hunting == "op-7"


async def test_waits_for_the_mine_the_dungeons_and_the_cards(make: Any) -> None:
    w = make()
    w.busy[0] = "hora da mina"
    await w.runner.tick()
    assert w.game.calls == [] and w.runner.state.reason == "hora da mina; o Trono espera"
    assert w.runner.busy_reason() is None  # esperando, não segura ninguém


async def test_losing_costs_nothing_and_the_last_try_is_naked(make: Any) -> None:
    # Dono, 01/01: "é melhor bater sem item? kkkk coloca isso como fallback do keeper".
    w = make(results=[False, False])
    await w.runner.tick()
    g = w.game
    assert g.plans == ["truque", "truque", "pelado"] and g.worn_at_start == [0, 0, 0]
    assert g.worn == GEAR and g.hunting == "op-7"
    assert sum("perdi" in e for e in events(w)) == 2
    assert w.flags.flags.throne  # ganhou: a chave fica


async def test_after_every_try_lost_it_gives_up_and_switches_itself_off(make: Any) -> None:
    # Dono, 01/01: "se fizer algumas tentivas e nao conseguir, o keeper precisa desistir. volta pra
    # hunt e toogle desliga auto".
    w = make(results=[False] * 9)
    await w.runner.tick()
    g = w.game
    assert g.calls.count("start") == MAX_TRIES == 3
    assert not w.flags.flags.throne
    assert g.worn == GEAR and g.talents == 1 and g.hunting == "op-7"
    gave_up = next(e for e in events(w) if "desisti" in e)
    assert "3 lutas sem ganhar" in gave_up and "Desliguei a chave" in gave_up
    await w.runner.tick()
    assert g.calls.count("start") == MAX_TRIES and w.runner.state.state == "parado"
    assert w.runner.state.reason.startswith("desisti")
    assert sum("desisti" in e for e in events(w)) == 1
    # Ligada de novo pelo dono, as tentativas recomeçam.
    g.results = []
    await w.flags.set(throne=True)
    w.runner.wake(switched_on=True)
    await w.runner.tick()
    assert g.plans[-1] == "truque" and any("venci" in e for e in events(w))


async def test_trips_that_never_end_also_give_up(make: Any) -> None:
    # O jogo caindo no meio de toda luta: sem derrota para contar, mas não fica nisso o dia todo.
    w = make()
    for _ in range(40):
        w.game.crash_at = 5.0
        await w.runner.tick()
        w.game.started_at = None
        await w.runner.tick()
        w.clock.now += RETRY_S
        if not w.flags.flags.throne:
            break
    assert not w.flags.flags.throne and w.game.calls.count("start") == MAX_TRIPS
    assert w.game.worn == GEAR and w.game.hunting == "op-7"


async def test_without_the_trick_it_fights_dressed(make: Any) -> None:
    w = make(flags='{"throne": true, "throne_trick": false}')
    await w.runner.tick()
    assert w.game.plans == ["normal"] and w.game.worn_at_start == [len(GEAR)]
    assert "undress" not in w.game.calls
    # Sem os golpes do Arqueiro, nunca sem as peças, nem na última tentativa.
    w = make(skills=["Bola de Fogo"], results=[False, False, False])
    await w.runner.tick()
    assert w.game.plans == ["normal"] * 3 and "undress" not in w.game.calls
    assert sum("golpes do Arqueiro" in e for e in events(w)) == 1


async def test_a_full_bag_means_fighting_dressed(make: Any) -> None:
    # Uma peça saiu e a bolsa encheu: ela volta antes da luta.
    w = make(off_why="sobrou_peca")
    await w.runner.tick()
    assert w.game.worn_at_start == [len(GEAR)] and w.game.plans == ["normal"]
    assert w.game.worn == GEAR


async def test_the_pieces_are_on_file_before_they_come_off(make: Any) -> None:
    w = make()
    real = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == tui.GEAR_OFF_JS:
            assert {p["slot"] for p in saved(w)["pieces"]} == set(GEAR)
            assert saved(w)["trip_account"] is not None
        if script == tui.SLOT_JS and arg == {"kind": tui.SLOT_TALENTS, "want": 2}:
            assert saved(w)["talents_back"] == 1
        return await real(script, arg)

    w.game.evaluate = spy
    await w.runner.tick()
    assert w.game.worn == GEAR


async def test_a_crash_mid_fight_dresses_the_hero_before_anything(make: Any) -> None:
    w = make(crash_at=5.0)
    await w.runner.tick()
    assert w.runner.state.state == "erro" and w.game.worn == {}
    assert w.runner.busy_reason() is not None  # ninguém leva o herói sem as peças
    # O keeper reiniciou com o jogo na cidade: a luta se perdeu. O jogo recarregado abre o aviso do
    # evento por cima, e com ele a bolsa não abre (visto em 01/01).
    w.game.started_at, w.game.veil = None, "A ESTÁTUA DE DEUS"
    again = build(w.dir, flags="{}", game=w.game)
    assert again.runner.busy_reason() is None  # ainda sem ler o arquivo
    await again.runner.tick()
    # Com a chave desligada também: primeiro as peças, os talentos e a caçada.
    assert w.game.worn == GEAR and w.game.talents == 1 and w.game.hunting == "op-7"
    await again.runner.tick()
    assert again.runner.state.state == "parado" and w.game.calls.count("start") == 1


async def test_a_restart_inside_the_arena_goes_on_with_the_fight(make: Any) -> None:
    w = make(crash_at=5.0, fight_s=200.0)
    await w.runner.tick()
    again = build(w.dir, game=w.game)
    await again.runner.tick()
    # Se o script ainda está vivo na página, ele só segue; senão, veste.
    assert w.game.plans == ["truque", "vestir (segue)"] and w.game.calls.count("start") == 1
    assert w.game.worn == GEAR and any("venci" in e for e in events(again))


async def test_the_fight_gone_from_the_screen(make: Any) -> None:
    w = make(vanish=True, dress_in_fight=False)
    await w.runner.tick()
    assert w.game.calls.count("start") == 1 and w.game.worn == GEAR
    assert w.game.hunting == "op-7"


async def test_a_lost_accessory_warns_and_keeps_trying(make: Any) -> None:
    w = make(lost={"ANEL"})
    await w.runner.tick()
    assert set(w.game.worn) == set(GEAR) - {"ANEL"}
    # Sem o anel o herói caça; a peça segue na lista e no painel.
    assert w.game.hunting == "op-7"
    assert w.runner.status()["missing"] == ["Anel da Pedra Rubra"]
    assert any("ATENÇÃO" in e and "Anel da Pedra Rubra" in e for e in events(w))
    w.game.lost = set()
    await w.runner.tick()
    assert w.game.worn == GEAR and w.runner.status()["missing"] == []


async def test_without_the_bow_the_hero_stays_in_town(make: Any) -> None:
    w = make(lost={"ARMA"}, dress_in_fight=False)
    await w.runner.tick()
    assert w.game.hunting is None and w.runner.state.state == "erro"
    assert "Arco da Corte Congelada" in w.runner.state.reason
    # As outras todas voltaram.
    assert set(w.game.worn) == set(GEAR) - {"ARMA"}
    # Ninguém leva o herói sem a arma: a mina e as masmorras gastariam o bilhete e as chaves à toa.
    assert w.runner.busy_reason() == "o herói está sem uma peça de combate"
    # Nem a hora da mina, que espera por esta rotina, segura a volta da peça.
    w.busy[0] = "hora da mina"
    w.game.lost = set()
    w.clock.now += 60
    await w.runner.tick()
    assert w.game.worn == GEAR and w.runner.busy_reason() is None
    # E com ela no corpo o herói volta para a caçada de onde a viagem o tirou.
    assert w.game.hunting == "op-7"


@pytest.mark.parametrize("script", [dui.GROUP_HUNT_JS, dui.RETURN_HUNT_JS, tui.LEAVE_GROUP_JS,
                                    tui.GEAR_PIECE_JS, tui.GEAR_READ_JS])  # fmt: skip
async def test_a_slow_request_on_the_way_back_is_taken_up_again(make: Any, script: str) -> None:
    # A hel1 cheia estoura os 30 s: o herói ficava na cidade até o dia seguinte.
    w = make(slow={script: 0})
    w.game.on_watch = lambda: w.game.slow.update({script: 1})
    await w.runner.tick()
    w.game.on_watch = lambda: None
    for _ in range(4):
        await w.runner.tick()
    assert w.game.hunting == "op-7" and w.game.worn == GEAR and w.game.talents == 1
    assert w.game.calls.count("start") == 1 and w.runner.busy_reason() is None


async def test_the_way_back_has_an_end(make: Any) -> None:
    w = make()
    w.game.on_watch = lambda: w.game.slow.update({dui.GROUP_HUNT_JS: 99})
    for _ in range(8):
        await w.runner.tick()
    assert w.game.hunting is None and w.runner.busy_reason() is None
    assert sum("Volte pela tela remota" in e for e in events(w)) == 1


async def test_the_arena_is_not_taken_for_the_hunt(make: Any) -> None:
    # Ela abriu depois do prazo, com a volta já começada, e o jogo mostra nela o mesmo "Sair".
    w = make(opens_late=999.0, fight_s=200.0)
    real = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == tui.GEAR_BEST_JS:
            w.game.late_until = 0.0
        return await real(script, arg)

    w.game.evaluate = spy
    for _ in range(6):
        await w.runner.tick()
    assert any("venci" in e for e in events(w))
    assert w.game.hunting == "op-7" and w.game.worn == GEAR


async def test_leaving_the_hunt_slowly_keeps_the_way_back(make: Any) -> None:
    w = make(leaves_at=0.0)
    for _ in range(4):
        await w.runner.tick()
        w.clock.now += 20
    assert w.game.hunting == "op-7" and w.runner.busy_reason() is None


@pytest.mark.parametrize("script", [tui.SLOT_JS, tui.LEAVE_GROUP_JS, tui.GEAR_PIECE_JS])
async def test_a_step_that_always_times_out_does_not_hold_everyone(make: Any, script: str) -> None:
    w = make()
    w.game.on_watch = lambda: w.game.slow.update({script: 10_000})
    for _ in range(12):
        await w.runner.tick()
    if (
        script == tui.GEAR_PIECE_JS
    ):  # os acessórios ficam para depois; as de combate voltaram na luta
        assert set(w.game.worn) >= COMBAT
    assert w.runner.pause_reason() is None


async def test_a_missing_bow_outlives_the_switch_and_a_restart(make: Any) -> None:
    w = make(lost={"ARMA"}, dress_in_fight=False, results=[False, False, False])
    await w.runner.tick()
    assert not w.flags.flags.throne  # desistiu e desligou a própria chave
    again = build(w.dir, flags="{}", game=w.game)
    for _ in range(12):
        w.clock.now += RETRY_S
        await again.runner.tick()
    assert again.runner.busy_reason() == "o herói está sem uma peça de combate"
    assert again.runner.status()["missing"] == ["Arco da Corte Congelada (Arqueiro) +15"]


async def test_switched_off_mid_fight_there_is_no_second_try(make: Any) -> None:
    # O painel diz: "a luta no meio termina, e as peças voltam".
    w = make(results=[False, False, False])

    def off() -> None:
        object.__setattr__(w.flags, "flags", replace(w.flags.flags, throne=False))

    w.game.on_watch = off
    await w.runner.tick()
    assert w.game.calls.count("start") == 1 and w.game.worn == GEAR
    assert w.game.hunting == "op-7" and not any("desisti" in e for e in events(w))
    assert not any("tento de novo" in e for e in events(w))


async def test_a_tree_that_cannot_be_read_is_never_changed(make: Any) -> None:
    w = make(flags='{"throne": true, "throne_talent": 2, "hunt_talent": 0, "status_slot": 0}',
             tree_unseen=True)  # fmt: skip
    await w.runner.tick()
    assert w.game.talents_at_start == [1] and w.game.talents == 1
    assert any("não vi qual árvore" in e for e in events(w))


async def test_the_group_stays_ours_when_the_panel_does_not_open(make: Any) -> None:
    w = make(results=[False])
    real = w.game.evaluate
    entries = [0]

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == tui.START_JS:
            entries[0] += 1
            if entries[0] == 2:
                return {"ok": False, "why": "sem_trono"}
        return await real(script, arg)

    w.game.evaluate = spy
    await w.runner.tick()
    assert w.game.calls.count("leave-group") == 1 and w.game.group == ""


async def test_the_market_waits_through_a_slow_page(make: Any) -> None:
    w = make(hiccups=4)
    await w.runner.tick()
    assert w.runner.state.state == "erro" and not w.runner.active
    assert w.runner.pause_reason() is not None  # a luta segue na página
    await w.runner.tick()
    assert w.runner.pause_reason() is None and any("venci" in e for e in events(w))


async def test_a_full_disk_never_leaves_the_hero_bare(
    make: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    w = make()

    def full(path: Path, data: Any) -> None:
        raise OSError("No space left on device")

    w.game.on_watch = lambda: monkeypatch.setattr(throne, "write_json_atomic", full)
    await w.runner.tick()
    assert w.game.worn == GEAR and w.game.hunting == "op-7"
    # Sem poder gravar a lista, a luta do dia seguinte é com as peças.
    w.clock.now += 5 * 3600
    w.game.beaten, w.game.done_today = set(), False
    await w.runner.tick()
    assert w.game.plans[-1] == "normal" and w.game.calls.count("undress") == 1


async def test_a_slot_the_owner_filled_leaves_the_list(make: Any) -> None:
    w = make(lost={"ANEL"})
    await w.runner.tick()
    w.game.worn["ANEL"] = ("Anel Novo", "RARO", "")
    for _ in range(12):
        w.clock.now += RETRY_S
        await w.runner.tick()
    assert w.runner.status()["missing"] == [] and w.game.worn["ANEL"][0] == "Anel Novo"


async def test_a_day_without_a_boss_is_not_a_prize(make: Any) -> None:
    w = make(dark=True)
    await w.runner.tick()
    status = w.runner.status()
    assert status["today"] == "nada a lutar hoje" and status["done_today"] is False
    assert "nenhum chefe que eu conheça" in status["now_refusal"]
    # Ligar a chave de novo relê a tela.
    w.game.dark = False
    w.runner.wake(switched_on=True)
    await w.runner.tick()
    assert any("venci" in e for e in events(w))
    await w.runner.tick()
    assert w.runner.status()["today"] == "prêmio ganho"


async def test_afk_is_never_answered(make: Any) -> None:
    w = make(afk=True)
    await w.runner.tick()
    assert w.game.calls == [] and w.runner.state.reason == AFK
    w = make(crash_at=5.0)
    await w.runner.tick()
    w.game.started_at, w.game.afk = None, True
    await w.runner.tick()
    assert w.game.worn == {} and w.runner.state.reason == AFK
    w.game.afk = False
    await w.runner.tick()
    assert w.game.worn == GEAR


async def test_outside_the_first_town_it_fights_with_the_current_tree(make: Any) -> None:
    w = make(seoul=False)
    await w.runner.tick()
    assert w.game.talents_at_start == [1] and w.game.hunting == "op-7"
    assert any("não troquei para a árvore de talentos 2" in e for e in events(w))


async def test_choices_of_zero_never_touch_the_trees(make: Any) -> None:
    w = make(flags='{"throne": true, "throne_talent": 0, "hunt_talent": 0, "status_slot": 0}')
    await w.runner.tick()
    assert not [c for c in w.game.calls if c.startswith(("talents", "status"))]


async def test_from_the_town_it_stays_in_the_town(make: Any) -> None:
    w = make(hunting=None)
    await w.runner.tick()
    assert w.game.hunting is None and "leave-hunt" not in w.game.calls
    assert "como estava" in w.runner.state.reason


async def test_a_refused_entry_says_why(make: Any) -> None:
    w = make(start_why="grupo_com_outros")
    await w.runner.tick()
    assert w.game.worn == GEAR and w.game.hunting == "op-7"
    assert any("só luta sozinho" in e for e in events(w))
    # Não entrar não é perder: uma vez por viagem, e a chave segue ligada.
    assert sum("última tentativa" in e for e in events(w)) == 0 and w.flags.flags.throne
    assert "tento de novo às" in (await settled(w))


async def test_a_stranger_in_the_open_group_never_stops_the_trip(make: Any) -> None:
    # O grupo nasce aberto na lista do jogo: quem entra nos 10 s para a contagem.
    w = make(strangers=2)
    await w.runner.tick()
    g = w.game
    assert g.calls.count("start") == 3 and any("venci" in e for e in events(w))
    # E no fim ele sai do grupo: aberto, teria um estranho amanhã.
    assert g.calls.count("leave-group") == 1 and g.group == ""
    assert saved(w)["our_group"] is False
    w = make(strangers=9)
    await w.runner.tick()
    assert any("a contagem parou" in e for e in events(w)) and w.game.group == ""
    assert w.game.worn == GEAR and w.game.hunting == "op-7" and w.flags.flags.throne


async def test_the_owners_group_is_left_alone(make: Any) -> None:
    w = make(group="do dono")
    await w.runner.tick()
    assert any("venci" in e for e in events(w))
    assert "leave-group" not in w.game.calls and w.game.group == "do dono"


async def test_others_in_the_owners_group_never_take_the_hero_from_the_hunt(make: Any) -> None:
    # 01/01: o grupo aberto de uma luta do dono encheu de estranhos. A viagem saía da caçada, tirava
    # as peças, era recusada, e em quatro a chave se desligava.
    w = make(group="do dono", members=4)
    for _ in range(5):
        await w.runner.tick()
        w.clock.now += RETRY_S
    assert w.game.hunting == "op-7" and set(w.game.calls) == {"panel"}
    assert "saia dele na tela do Trono" in w.runner.state.reason and w.flags.flags.throne
    assert w.runner.status()["next"]["when"] == "quando você sair do grupo do Trono"
    w.game.group, w.game.members = "", 0
    await w.runner.tick()
    assert any("venci" in e for e in events(w))


async def test_the_panel_knows_the_level_and_the_next_fight(make: Any) -> None:
    # Dono, 01/01: "que nivel que estou? que nivel que o keeper vai tentar?"
    w = make(done_today=True)
    assert w.runner.status()["next"] == {} and w.runner.status()["road"] == {}
    await w.runner.tick()
    status = w.runner.status()
    assert status["next"] == {"boss": "Abyron", "stage": "Normal, Desafio 2",
                              "when": "depois da meia-noite"}  # fmt: skip
    abyron, other = status["road"]["bosses"]
    assert (abyron["won"], abyron["total"], abyron["done"]) == (1, 50, True)
    assert other["dark"] and other["stage"] == "Chega em 3 dias"
    # Sobrevive ao reinício, e no dia seguinte a luta é "agora" até a tela dizer outra coisa.
    again = build(w.dir, game=w.game)
    await again.runner._load()
    assert again.runner.status()["next"]["stage"] == "Normal, Desafio 2"
    w.clock.now += 5 * 3600
    assert again.runner.status()["next"]["when"] == "assim que o herói estiver livre"
    w.game.done_today = False
    await again.runner.tick()
    await again.runner.tick()
    assert again.runner.status()["next"]["stage"] == "Normal, Desafio 3"  # venceu e subiu
    assert again.runner.status()["road"]["bosses"][0]["won"] == 2


async def test_a_day_already_done_reads_the_progress_once(make: Any) -> None:
    # O arquivo de antes desta versão: o dia feito, e o progresso nunca lido.
    w = make(done_today=True)
    await w.runner.tick()
    raw = saved(w)
    for entry in raw["accounts"].values():
        del entry["road"]
    (w.dir / "throne.json").write_text(json.dumps(raw), encoding="utf-8")
    again = build(w.dir, game=w.game)
    for _ in range(4):
        await again.runner.tick()
    assert w.game.calls.count("panel") == 2 and again.runner.status()["next"] != {}
    assert sum("o prêmio de hoje já foi" in e for e in events(again)) <= 1


async def test_with_the_prize_won_a_closed_screen_is_not_hammered(make: Any) -> None:
    w = make(done_today=True)
    await w.runner.tick()
    for entry in w.runner._days.values():
        entry["road"] = {}
    w.runner._crowd_at = 0.0
    w.game.slow[tui.READ_PANEL_JS] = 99
    for _ in range(20):
        await w.runner.tick()
    assert w.game.slow[tui.READ_PANEL_JS] == 98


async def test_a_boss_found_on_a_second_look_is_a_day_of_fighting(make: Any) -> None:
    # No grupo de outro jogador o jogo fecha os chefes, e o dia parecia feito.
    w = make(done_today=True, group="alheio", members=3, results=[True])
    await w.runner.tick()
    w.game.group, w.game.members, w.game.done_today = "", 0, False
    w.game.vanish = True
    w.clock.now += 31 * 60
    await w.runner.tick()
    assert w.game.calls.count("start") == 1
    assert "tento de novo às" in (await settled(w))  # e não "o prêmio de hoje já foi"
    w.game.vanish = False
    w.clock.now += RETRY_S
    await w.runner.tick()
    await w.runner.tick()
    assert w.runner.status()["next"]["stage"] == "Normal, Desafio 3"


async def test_people_in_the_open_group_are_told_before_midnight(make: Any) -> None:
    w = make(done_today=True, group="do dono", members=4)
    await w.runner.tick()
    assert "há 4 pessoas: saia dele" in w.runner.state.reason
    for _ in range(3):
        await w.runner.tick()
    assert w.game.calls.count("panel") == 1  # só relê a cada meia hora
    w.game.members = 0
    w.clock.now += 31 * 60
    await w.runner.tick()
    await w.runner.tick()
    assert "pessoas" not in w.runner.state.reason and w.game.calls.count("panel") == 2


async def test_a_slow_page_does_not_end_the_fight(make: Any) -> None:
    # A hel1 cheia: três pedidos seguidos estouram, e o script segue lutando sozinho.
    w = make(hiccups=3)
    await w.runner.tick()
    assert w.game.plans == ["truque"] and any("venci" in e for e in events(w))


async def test_another_routine_took_the_hero_meanwhile(make: Any) -> None:
    w = make()
    real = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == tui.READ_PANEL_JS:
            w.busy[0] = "masmorras gastando chaves"
        return await real(script, arg)

    w.game.evaluate = spy
    await w.runner.tick()
    assert w.game.hunting == "op-7" and not w.runner.active
    assert w.runner.state.reason == "masmorras gastando chaves; o Trono espera"


async def test_the_next_boss_is_fought_after_the_first(make: Any) -> None:
    w = make(bosses=("Abyron", "Zefira"))
    await w.runner.tick()
    await w.runner.tick()
    assert w.game.beaten == {"Abyron", "Zefira"}
    await w.runner.tick()
    assert w.runner.status()["done_today"] is True


async def test_a_new_boss_that_does_not_fall_never_switches_the_routine_off(make: Any) -> None:
    w = make(bosses=("Abyron", "Zefira"), results=[True, False, False, False])
    await w.runner.tick()
    await w.runner.tick()
    assert w.flags.flags.throne and any("Zefira não caiu hoje" in e for e in events(w))
    await w.runner.tick()
    assert "desisti por hoje" in w.runner.state.reason and w.game.calls.count("start") == 4
    # Amanhã, os dois de novo.
    w.clock.now += 5 * 3600
    w.game.beaten, w.game.done_today = set(), False
    await w.runner.tick()
    await w.runner.tick()
    assert w.game.calls.count("start") == 6


async def test_without_a_hunt_tree_chosen_the_one_before_comes_back(make: Any) -> None:
    w = make(flags='{"throne": true, "throne_talent": 2, "hunt_talent": 0, "status_slot": 0}')
    await w.runner.tick()
    assert w.game.talents_at_start == [2] and w.game.talents == 1


async def test_fight_now(make: Any) -> None:
    w = make(vanish=True)
    await w.runner.tick()
    assert "tento de novo às" in (await settled(w))
    w.game.vanish = False
    await w.runner.request_now()  # não espera os 10 minutos
    await w.runner.tick()
    assert w.game.calls.count("start") == 2
    await w.runner.tick()
    with pytest.raises(ThroneRefused) as refused:
        await w.runner.request_now()
    assert refused.value.reason == "o prêmio de hoje já foi; renova à meia-noite"
    w = make(flags="{}")
    with pytest.raises(ThroneRefused) as refused:
        await w.runner.request_now()
    assert refused.value.reason == "ligue a chave Trono da Tormenta primeiro"


async def settled(w: World) -> str:
    await w.runner.tick()
    return w.runner.state.reason


async def test_each_account_has_its_own_day_and_pieces(make: Any) -> None:
    who = ["mear"]
    w = make(account=lambda: who[0], crash_at=5.0)
    await w.runner.tick()
    assert w.game.worn == {}
    # Trocou a conta da vaga com as peças da mear na bolsa dela: a lista espera por ela.
    other = Game(w.clock, done_today=True)
    who[0] = "margot"
    again = build(w.dir, game=other, account=lambda: who[0])
    await again.runner.tick()
    assert "best" not in other.calls and other.worn == GEAR
    who[0] = "mear"
    w.game.started_at = None
    back = build(w.dir, game=w.game, account=lambda: who[0])
    await back.runner.tick()
    assert w.game.worn == GEAR


def test_the_result_names_what_knocked_the_hero_down() -> None:
    mecs = ({"c": "mare", "ok": True}, {"c": "selo", "ok": False})
    view = tui.FightView(True, mecs=mecs, stats={"downs": 4},
                         blows=("cauda", "", "cauda", "salto"))  # fmt: skip
    assert throne.fight_text(view, 110) == (
        "1:50, 1 de 2 mecânicas certas, 4 quedas (2x Giro da Cauda, Salto)"
    )
    assert throne.fight_text(tui.FightView(True), 65) == "1:05, 0 de 0 mecânicas certas, 0 quedas"
