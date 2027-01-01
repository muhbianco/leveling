from __future__ import annotations

import asyncio
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from app.config import Settings
from app.market import model
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.policy import Phase
from app.routines import dungeon_ui as dui
from app.routines.dungeon_ui import HuntSpot, Node
from app.routines.dungeons import (
    IN_FLIGHT,
    IN_FLIGHT_MAX_S,
    DungeonRunner,
    kept_keys,
    left_out,
    order_dungeons,
)
from app.routines.flags import FlagStore
from app.state import StateStore

# Como o STATE_JS lê o modal da liga automática na tela do slot 1 em 01/12 (60 caracteres).
COLISEUM = "DE VOLTA DO COLISEU Sua caçada não parou Enquanto você lutav"


IN_PROGRESS = "Você já tem uma tentativa de chefe em andamento."


@dataclass
class Clock:
    now: float = 1_800_000_000.0

    def __call__(self) -> float:
        return self.now


@dataclass
class FakeSlot:
    phase: Phase = Phase.JOGANDO
    viewers: int = 0
    answering: bool = True


@dataclass
class Game:
    """O jogo de mentira. Chefe de chave (30/12, a série do jogo): cada luta dura `fight_s`, o HUD
    conta `exit_s` ("Voltando para a cidade") ou fica no Portal Vermelho (`portal_on`), o herói
    passa `town_s` na cidade e a próxima começa sozinha, até o fim das lutas pedidas. Em grupo, o
    auto-masmorra encadeia `runs_left`."""

    clock: Clock
    feed: MarketFeed
    keys: dict[str, int]
    group: frozenset[str] = frozenset()
    fight_s: float = 40.0
    exit_s: float = 5.0
    town_s: float = 2.0
    # Uma por chave de chefe gasta, com a masmorra; a série em andamento e a opção do jogo de pular
    # o portal (`skip_portal`; None = cliente sem o botão).
    fights: list[str] = field(default_factory=list)
    run: int = 0
    total: int = 0
    stopped: bool = False
    won: int = 0
    result: str = ""
    skip_portal: bool | None = True
    # A série que o jogo não continua (fica o contador e o herói na cidade) e o herói que não volta.
    stalls: bool = False
    stays: bool = False
    # O herói perde da luta `loses_from` em diante: 10 s morto, sem o "Sair", o contador e a janela
    # de resultado; `mute` = nem depois o jogo diz por quê (outra janela na frente da fila).
    loses_from: int = 0
    mute: bool = False
    # Segundos que o painel das masmorras leva para abrir (CPU no teto).
    panel_s: float = 0.0
    portal_on: set[int] = field(default_factory=set)
    afk: bool = False
    # Luta do Coliseu (html.twBattle): o HUD some.
    arena: bool = False
    # Herói na mina (html.slInMine, 08/12): o "Sair" ali sai da mina e perde o bilhete.
    mining: bool = False
    left_by_owner_at: float | None = None
    calls: list[str] = field(default_factory=list)
    entered: list[str] = field(default_factory=list)
    current: str | None = None
    since: float = 0.0
    runs_left: int = 0
    # Caçada comum em que o personagem está (o `data-op` do atlas), fora das masmorras.
    hunting: str | None = None
    spot_ok: bool = True
    # Aba do atlas da caçada atual: `hunts` ou `rift` (a Fenda, 17/12).
    spot_tab: str = "hunts"
    return_ok: bool = True
    return_args: list[dict[str, Any]] = field(default_factory=list)
    # Grupo com caçada própria: o botão "Ir para a caçada do grupo" aparece no HUD.
    party_hunt: str | None = None
    # Modais abertos na tela; `closable` = só os informativos que o robô sabe fechar (Coliseu).
    modals: list[str] = field(default_factory=list)
    closable: bool = True
    # Hora em que a liga automática do Coliseu volta e abre o "De volta do Coliseu" (uma vez).
    coliseum_at: float | None = None
    # Argumentos de cada fechamento de modais (02/12: `esc` sem ninguém na tela remota).
    close_args: list[Any] = field(default_factory=list)
    # Masmorras Dimensionais (03/12): nomes que estão na aba `dimensional` do painel, as que o
    # herói ainda não alcança (`data-state` locked) e a aba pedida em cada entrada.
    dimensional: frozenset[str] = frozenset()
    locked: frozenset[str] = frozenset()
    entered_tabs: list[str] = field(default_factory=list)
    # 20/12: o nível de entrada de cada masmorra ("Nv X"; sem ela, "Nv 1") e o do herói no selo
    # do HUD (0 = não lido).
    levels: dict[str, int] = field(default_factory=dict)
    hero: int = 0
    # Portal Vermelho no fim desta corrida em grupo, só na 1ª entrada (0 = nunca). Sair no meio
    # devolve as chaves das corridas que não começaram (o jogo gasta 1 por corrida).
    portal_on_run: int = 0
    # 21/12: o jogo reaberto no meio do auto-masmorra. O herói está na masmorra com o "Sair" e sem
    # o contador (até a próxima entrada).
    lost_counter: bool = False
    # O "Sair" sumiu entre a leitura do HUD e o clique: o jogo já tirou o herói da caçada.
    sair_vanishes: bool = False
    # A saída que não confirma: o herói fica na caçada.
    leave_refused: bool = False
    # 30/12: o servidor ficou com uma tentativa de chefe em andamento e recusa cada entrada.
    stuck: bool = False
    # O clique em Entrar que não leva a lugar nenhum e não explica nada.
    silent: bool = False
    # Entrou, mas a entrada foi lida como recusa (um aviso vermelho de outra coisa).
    misread: bool = False

    def boss_hud(self) -> tuple[bool, str]:
        """A série de lutas de chefe até agora: (na luta, o texto do HUD)."""
        while True:
            elapsed = self.clock.now - self.since
            count = (f"Chefe automático · luta {self.run} de {self.total} | Parar automático"
                     if self.total > 1 and not self.stopped else "")  # fmt: skip
            if elapsed < self.fight_s:
                return True, count
            if self.loses_from and len(self.fights) >= self.loses_from:
                if elapsed >= self.fight_s + 10:
                    self.current = None
                    self.result = (
                        "" if self.mute else "RESULTADO DO CHEFE | Terminou com uma derrota."
                    )
                return False, ""
            if self.won < len(self.fights):
                self.won = len(self.fights)
                self.feed.view.materials[model.STONE] = (
                    self.feed.view.materials.get(model.STONE, 0) + 1
                )
            if len(self.fights) in self.portal_on:
                return True, f"{count} | Portal Vermelho · 2x EXP e ouro · 280 s"
            if self.stays or elapsed < self.fight_s + self.exit_s:
                return True, f"{count} | Voltando para a cidade em 4 s"
            assert self.current is not None
            if self.stopped or self.run >= self.total or self.keys[self.current] <= 0:
                self.current = None
                self.result = "RESULTADO DAS LUTAS AUTOMÁTICAS | " + (
                    "Você parou as lutas automáticas." if self.stopped
                    else "Todas as lutas pedidas foram feitas.")  # fmt: skip
                return False, ""
            if self.stalls or elapsed < self.fight_s + self.exit_s + self.town_s:
                return False, count
            self.since += self.fight_s + self.exit_s + self.town_s
            self.run += 1
            self.keys[self.current] -= 1
            self.fights.append(self.current)

    def hud(self) -> tuple[bool, str]:
        if self.current is None:
            return False, ""
        elapsed = self.clock.now - self.since
        if self.left_by_owner_at is not None and self.clock.now >= self.left_by_owner_at:
            self.current = None
            self.result = "RESULTADO DO CHEFE | Você saiu da dungeon."
            return False, ""
        if self.current in self.group or self.current in self.dimensional:
            run = int(elapsed // self.fight_s)
            if self.portal_on_run and len(self.entered) == 1 and run >= self.portal_on_run:
                return True, "Portal Vermelho"
            if run >= self.runs_left:
                self.current = None  # acabaram as chaves: o jogo tira o personagem
                return False, ""
            return True, f"Auto-masmorra · corrida {run + 1}"
        return self.boss_hud()

    async def evaluate(self, script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == dui.STATE_JS:
            if self.coliseum_at is not None and self.clock.now >= self.coliseum_at:
                self.coliseum_at = None
                self.modals.append(COLISEUM)
            inside, hud = self.hud()
            in_hunt = inside or self.hunting is not None
            return {"afk": self.afk, "modals": list(self.modals),
                    "hud": "" if self.lost_counter else hud,
                    "inHunt": in_hunt and not self.mining,
                    "inDg": "automático" in hud or "Auto-masmorra" in hud
                    if not self.lost_counter else False, "arena": self.arena,
                    "inMine": self.mining}  # fmt: skip
        if script == dui.CLOSE_MODALS_JS:
            self.calls.append("close-modals")
            self.close_args.append(arg)
            if not self.closable:
                return {"ok": True, "detail": []}
            closed = ["fechou De volta do Coliseu"] * len(self.modals)
            self.modals.clear()
            return {"ok": True, "detail": closed}
        if script == dui.HUNT_SPOT_JS:
            self.calls.append("spot")
            if self.hunting is None or not self.spot_ok:
                return {"ok": False, "why": "sem_cacada_atual"}
            return {"ok": True, "op": self.hunting, "dif": "d3", "name": f"Arauto · {self.hunting}",
                    "tab": self.spot_tab}  # fmt: skip
        if script == dui.GROUP_HUNT_JS:
            self.calls.append("group-hunt")
            if self.party_hunt is None:
                return {"ok": False, "why": "sem_botao_do_grupo"}
            self.hunting = self.party_hunt
            return {"ok": True}
        if script == dui.RETURN_HUNT_JS:
            self.calls.append(f"return:{arg['op']}:{arg['dif']}")
            self.return_args.append(dict(arg))
            if not self.return_ok:
                return {"ok": False, "why": "estado_locked"}
            self.hunting = arg["op"]
            return {"ok": True, "why": "entrou"}
        if script == dui.OPEN_DUNGEONS_JS:
            self.calls.append("open")
            self.clock.now += self.panel_s
            nodes = [
                {"name": n, "keys": k, "level": f"Nv {self.levels.get(n, 1)}",
                 "tab": "dimensional" if n in self.dimensional else "dungeons",
                 "state": ("live" if n == self.current and self.hud()[0]
                           else "locked" if n in self.locked or not k else "available")}
                for n, k in self.keys.items()
            ]  # fmt: skip
            return {"ok": True, "nodes": nodes, "hero": self.hero}
        if script == dui.ENTER_JS:
            name = arg["name"]
            if self.stuck:
                self.calls.append("recusou")
                return {"ok": False, "why": "recusado", "detail": [IN_PROGRESS]}
            if self.silent:
                self.calls.append("nada")
                return {"ok": True, "why": "chefe", "detail": ["Entrar", "1"]}
            self.calls.append(f"enter:{name}")
            self.entered.append(name)
            self.entered_tabs.append(arg["tab"])
            self.lost_counter = False
            grouped = name in self.group or name in self.dimensional
            self.current, self.since = name, self.clock.now
            if grouped:
                self.runs_left, self.keys[name] = self.keys[name], 0
            else:
                self.run, self.total, self.stopped = 1, self.keys[name], False
                self.keys[name] -= 1
                self.fights.append(name)
            note = ""
            if not grouped and self.skip_portal is False:
                self.skip_portal, note = True, "pular_portal"
            if self.misread:
                return {"ok": False, "why": "recusado", "detail": ["Fulano saiu do grupo."]}
            return {"ok": True, "why": "grupo" if grouped else "chefe",
                    "detail": ["Entrar", "1"], "note": note}  # fmt: skip
        if script == dui.STOP_AUTO_JS:
            self.calls.append("stop-auto")
            if "automático" not in self.hud()[1]:
                return {"ok": False, "why": "sem_automatico"}
            self.stopped = True
            return {"ok": True}
        if script == dui.LEAVE_JS:
            if self.leave_refused:
                self.calls.append("leave-refused")
                return {"ok": False, "why": "sem_confirmacao"}
            if self.sair_vanishes and self.current is None and self.hunting is not None:
                self.calls.append("sair-sumiu")
                self.hunting = None
                return {"ok": False, "why": "sem_sair"}
            if self.current is None and self.hunting is not None:
                self.calls.append("leave-hunt")
                self.hunting = None
                return {"ok": True}
            self.calls.append("leave")
            if self.current is None:
                return {"ok": False, "why": "sem_sair"}
            self.result = "RESULTADO DO CHEFE | Você saiu da dungeon."
            if self.current in self.group or self.current in self.dimensional:
                done = min(self.runs_left, int((self.clock.now - self.since) // self.fight_s))
                self.keys[self.current] += self.runs_left - done
            self.current = None
            return {"ok": True}
        if script == dui.POPUPS_JS:
            self.clock.now += 0 if self.result else (arg or 2500) / 1000  # espera a janela abrir
            self.hud()
            said, self.result = self.result, ""
            return {"ok": True, "detail": [said] if said else []}
        if script == dui.CLOSE_PANEL_JS:
            self.calls.append("close")
            return {"ok": True}
        raise AssertionError("script inesperado")


@dataclass
class World:
    runner: DungeonRunner
    game: Game
    flags: FlagStore
    store: StateStore
    ledger: Ledger
    clock: Clock
    dir: Path


def build(tmp_path: Path, keys: dict[str, int], **game: Any) -> World:
    settings = Settings(
        market_emails="mear.mind@gmail.com", market_game_users="Mear", market_mode="live",
        data_dir=tmp_path,
    )  # fmt: skip
    clock = Clock()
    feed = MarketFeed(clock)
    feed.view.hunter = game.pop("hunter", "mear")
    feed.view.materials[model.STONE] = 10
    runner_opts: dict[str, Any] = game.pop("runner_opts", {})
    g = Game(clock, feed, dict(keys), **game)
    store = StateStore(tmp_path / "state.json")
    ledger = Ledger.open(tmp_path / "market.db")
    tmp_path.mkdir(parents=True, exist_ok=True)
    (tmp_path / "routines.json").write_text('{"dungeons": true}', encoding="utf-8")
    flags = FlagStore(tmp_path / "routines.json")
    flags.load()

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    runner = DungeonRunner(settings, g, FakeSlot(), store, feed, ledger, flags, asyncio.Lock(),
                           clock=clock, sleep=sleep,
                           spot_path=tmp_path / "hunt-return.json", **runner_opts)  # fmt: skip
    return World(runner, g, flags, store, ledger, clock, tmp_path)


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    built: list[World] = []

    def _make(keys: dict[str, int], **game: Any) -> World:
        w = build(tmp_path / str(len(built)), keys, **game)
        built.append(w)
        return w

    yield _make
    for w in built:
        w.ledger.close()


async def run_until_idle(w: World, ticks: int = 60) -> None:
    for _ in range(ticks):
        await w.runner.tick()
        if w.runner.state.state in ("sem chaves", "parado", "caçando"):
            return
    raise AssertionError(f"não parou: {w.runner.status()}")


def events(w: World) -> list[str]:
    return [e.message for e in w.store.events(100)]


def test_order_puts_stone_keys_first_and_the_ruin_king_last() -> None:
    nodes = [
        Node("Rei da Ruína", 3, "Nv 5"), Node("Colmeia Rubra", 2, "Nv 30"),
        Node("Masmorra Nova", 1, "Nv 9"), Node("Colosso Glacial", 1, "Nv 60"),
        Node("Ogro Tirano", 4, "Nv 20"), Node("Matriarca Naga", 0, "Nv 40"),
    ]  # fmt: skip
    assert [n.name for n in order_dungeons(nodes)] == [
        "Ogro Tirano", "Colosso Glacial", "Colmeia Rubra", "Masmorra Nova", "Rei da Ruína",
    ]  # fmt: skip


async def test_one_entry_spends_every_key_and_the_game_chains_the_fights(make: Any) -> None:
    # 30/12: até aqui a rotina saía no "Voltando" e entrava de novo, 16 s a mais por chave.
    w = make({"Colmeia Rubra": 0, "Ogro Tirano": 2, "Rei da Ruína": 1})
    began = w.clock.now
    await run_until_idle(w)
    assert w.game.fights == ["Ogro Tirano", "Ogro Tirano", "Rei da Ruína"]
    assert w.game.entered == ["Ogro Tirano", "Rei da Ruína"]
    assert "leave" not in w.game.calls and "stop-auto" not in w.game.calls
    assert w.clock.now - began < 3 * 47 + 30
    assert [r["keys_before"] for r in reversed(w.ledger.runs())] == [2, 1, 1]
    assert w.runner.state.state == "sem chaves" and not w.runner.active
    # Dono, 30/11: a chave é "gaste todas agora"; acabaram, ela desliga sozinha.
    assert not w.flags.flags.dungeons and "rotina desligada" in w.runner.state.reason
    assert w.runner.state.done == {"Ogro Tirano": 2, "Rei da Ruína": 1}
    assert w.runner.state.stones == 3
    runs = w.ledger.runs()
    assert [r["outcome"] for r in runs] == ["ok", "ok", "ok"]
    # O tempo de cada uma é o da luta: até o "Voltando", sem a conta e a cidade.
    assert all(40 <= r["seconds"] <= 42 for r in runs)


async def test_red_portal_is_skipped(make: Any) -> None:
    # A opção do jogo não pegou (ou o cliente não a tem): portal aberto, sai e entra de novo.
    w = make({"Ogro Tirano": 4}, portal_on={2}, skip_portal=None)
    await run_until_idle(w)
    assert [r["outcome"] for r in reversed(w.ledger.runs())] == ["ok", "portal", "ok", "ok"]
    assert w.runner.state.portals == 1 and w.game.calls.count("leave") == 1
    assert w.game.entered == ["Ogro Tirano"] * 2 and w.game.keys == {"Ogro Tirano": 0}


async def test_the_option_that_skips_the_portal_is_turned_on_once(make: Any) -> None:
    w = make({"Ogro Tirano": 2, "Rei da Ruína": 2}, skip_portal=False)
    await run_until_idle(w)
    assert w.game.skip_portal is True and "leave" not in w.game.calls
    assert sum("Pular o Portal Vermelho" in e for e in events(w)) == 1


async def test_an_option_the_game_does_not_keep_is_told_only_once(make: Any) -> None:
    w = make({"Ogro Tirano": 3}, skip_portal=False, portal_on={1, 2, 3})
    original = w.game.evaluate

    async def forgets(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        w.game.skip_portal = False
        return out

    w.game.evaluate = forgets  # type: ignore[method-assign]
    await run_until_idle(w)
    assert w.runner.state.portals == 3 and w.game.keys == {"Ogro Tirano": 0}
    assert sum("Pular o Portal Vermelho" in e for e in events(w)) == 1


async def test_the_series_the_game_ends_early_is_started_again(make: Any) -> None:
    # "Acabaram as chaves para a dificuldade da luta": sobram chaves de outra dificuldade.
    w = make({"Ogro Tirano": 5})
    original = w.game.evaluate

    async def short(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        if script == dui.ENTER_JS and len(w.game.entered) == 1:
            w.game.total = 2
        if script == dui.POPUPS_JS and out["detail"] and len(w.game.entered) == 1:
            out["detail"] = ["RESULTADO DO CHEFE | Acabaram as chaves para a dificuldade da luta."]
        return out

    w.game.evaluate = short  # type: ignore[method-assign]
    await run_until_idle(w)
    assert w.game.entered == ["Ogro Tirano"] * 2 and len(w.game.fights) == 5
    assert not any("alguém saiu" in e for e in events(w))


@pytest.mark.parametrize(
    ("said", "told"),
    [("Você saiu da dungeon.", "alguém saiu de Ogro Tirano, com 3 chaves"),
     ("Você parou as lutas automáticas.", "alguém saiu de Ogro Tirano, com 3 chaves"),
     ("Terminou com uma derrota.", "o herói perdeu a luta de Ogro Tirano, com 3 chaves")],
)  # fmt: skip
async def test_a_series_someone_ended_or_lost_turns_the_routine_off(
    make: Any, said: str, told: str
) -> None:
    w = make({"Ogro Tirano": 5})
    original = w.game.evaluate

    async def ended(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == dui.STATE_JS and len(w.game.fights) == 2:
            w.game.current, w.game.result = None, f"RESULTADO DO CHEFE | {said}"
        return await original(script, arg, wait_s)

    w.game.evaluate = ended  # type: ignore[method-assign]
    await run_until_idle(w)
    assert not w.flags.flags.dungeons and any(told in e for e in events(w))
    assert w.game.entered == ["Ogro Tirano"]


async def test_a_series_that_stalls_in_town_is_stopped_and_started_again(make: Any) -> None:
    w = make({"Ogro Tirano": 3}, stalls=True)
    began = w.clock.now
    await run_until_idle(w)
    assert w.game.entered == ["Ogro Tirano"] * 3 and w.game.keys == {"Ogro Tirano": 0}
    assert w.game.calls.count("stop-auto") == 2 and "leave" not in w.game.calls
    assert w.clock.now - began < 3 * 90
    assert not any("alguém saiu" in e for e in events(w))


async def test_a_hero_the_game_does_not_take_back_to_town_leaves_by_himself(make: Any) -> None:
    w = make({"Ogro Tirano": 2}, stays=True)
    await run_until_idle(w)
    assert w.game.calls.count("leave") == 2 and w.game.keys == {"Ogro Tirano": 0}
    assert [r["outcome"] for r in w.ledger.runs()] == ["ok", "ok"]


async def test_a_step_interrupted_between_two_fights_waits_for_the_next(make: Any) -> None:
    w = make({"Ogro Tirano": 3})
    original = w.game.evaluate
    failed: list[bool] = []

    async def glitch(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        if script == dui.STATE_JS and out["inDg"] and not out["inHunt"] and not failed:
            failed.append(True)
            raise TimeoutError
        return out

    w.game.evaluate = glitch  # type: ignore[method-assign]
    await run_until_idle(w)
    assert failed and w.game.entered == ["Ogro Tirano"] and len(w.game.fights) == 3


async def test_market_is_paused_while_keys_are_being_spent(make: Any) -> None:
    w = make({"Ogro Tirano": 1})
    assert w.runner.pause_reason() is None
    seen: list[str | None] = []
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        seen.append(w.runner.pause_reason())
        return await original(script, arg, wait_s)

    w.game.evaluate = spy  # type: ignore[method-assign]
    await run_until_idle(w)
    assert any(r and "masmorras" in r for r in seen)
    assert w.runner.pause_reason() is None  # sem chave: o mercado volta


async def test_group_dungeon_chains_runs_and_ends_with_the_keys(make: Any) -> None:
    w = make({"Colmeia Rubra": 3}, group=frozenset({"Colmeia Rubra"}))
    await run_until_idle(w)
    assert w.game.entered == ["Colmeia Rubra"]  # o auto-masmorra encadeia sozinho
    assert "leave" not in w.game.calls
    # Acabou a chave: não é alguém saindo; a rotina desliga por ter gastado tudo (30/11).
    assert not w.flags.flags.dungeons
    assert not any("alguém saiu" in m for m in events(w))
    outcomes = [r["outcome"] for r in reversed(w.ledger.runs())]
    assert outcomes == ["ok", "ok", "fim"]


def test_dimensional_dungeons_after_the_stone_keys_the_highest_first() -> None:
    # 03/12: a aba das Dimensionais entra na leitura. 20/12 (dono: "ensina o keeper a fazer
    # masmorra dimensional tbm"): as seis da aba, a mais alta primeiro, com o herói (Nv 539) no
    # nível dos monstros (a entrada + 15).
    dim = "dimensional"
    nodes = [
        Node("Rei da Ruína", 3, "Nv 5"),
        Node("Cripta Sem Eco", 67, "Nv 351", dim, "available", 539),
        Node("Ninho do Wyrm Estilhaçado", 86, "Nv 505", dim, "available", 539),
        Node("Abismo do Eclipse", 0, "Nv 440", dim, "locked", 539),
        Node("Fornalha da Brecha", 4, "Nv 545", dim, "locked", 539),
        Node("Matriarca Naga", 2, "Nv 181", "dungeons", "available", 539),
        Node("Ogro Tirano", 4, "Nv 141", "dungeons", "available", 539),
    ]  # fmt: skip
    assert [n.name for n in order_dungeons(nodes)] == [
        "Ogro Tirano", "Ninho do Wyrm Estilhaçado", "Cripta Sem Eco", "Matriarca Naga",
        "Rei da Ruína",
    ]  # fmt: skip
    # Porta fechada (o nível de entrada ou a Fenda acima do herói): fica, e o aviso diz por quê.
    assert left_out(nodes) == " (ficam 4 de Fornalha da Brecha: porta fechada)"
    assert kept_keys(nodes) == {"Fornalha da Brecha": 4}
    # A porta já abre no nível de entrada: com o herói abaixo dos monstros, a chave fica.
    near = [Node("Fornalha da Brecha", 4, "Nv 545", dim, "available", 552)]
    assert order_dungeons(near) == []
    assert left_out(near) == (
        " (ficam 4 de Fornalha da Brecha: herói Nv 552 abaixo dos monstros (Nv 560))"
    )
    assert order_dungeons([Node("Fornalha da Brecha", 4, "Nv 545", dim, "available", 560)])
    # Nível do herói não lido: vale a porta do jogo, como antes.
    assert order_dungeons([Node("Fornalha da Brecha", 4, "Nv 545", dim, "available")])
    # Uma Dimensional nova do jogo, fora da lista: fica.
    new = [Node("Abismo Novo", 9, "Nv 620", dim, "available", 640)]
    assert order_dungeons(new) == []
    assert left_out(new) == (
        " (ficam 9 de Abismo Novo: Masmorra Dimensional fora da lista da rotina)"
    )
    # Fora da aba das Dimensionais nada muda: lá o `locked` é só o nó sem chave.
    old_tab = [Node("Ogro Tirano", 1, "Nv 141", "dungeons", "locked")]
    assert order_dungeons(old_tab) == old_tab and left_out(old_tab) == ""


async def test_dimensional_dungeon_is_entered_by_its_own_tab_and_chains_the_runs(
    make: Any,
) -> None:
    dim = frozenset({"Cripta Sem Eco", "Fornalha da Brecha"})
    w = make({"Cripta Sem Eco": 3, "Fornalha da Brecha": 17, "Ogro Tirano": 1},
             dimensional=dim, levels={"Cripta Sem Eco": 351, "Fornalha da Brecha": 545},
             hero=539, locked=frozenset({"Fornalha da Brecha"}))  # fmt: skip
    await run_until_idle(w)
    # A de Pedra primeiro; a Dimensional pela aba dela, uma entrada só (o auto-masmorra encadeia).
    assert w.game.entered == ["Ogro Tirano", "Cripta Sem Eco"]
    assert w.game.entered_tabs == ["dungeons", "dimensional"]
    assert w.runner.state.done == {"Ogro Tirano": 1, "Cripta Sem Eco": 3}
    # As 17 da Fornalha (porta fechada) ficam: a rotina desliga sem tentar entrar e avisa uma vez
    # quantas; o painel mostra.
    assert not w.flags.flags.dungeons and w.game.keys["Fornalha da Brecha"] == 17
    told = [m for m in events(w) if "ficam 17 de Fornalha da Brecha" in m]
    assert told == ["Masmorras: chaves gastas (ficam 17 de Fornalha da Brecha: porta fechada)"]
    assert w.runner.status()["kept"] == {"Fornalha da Brecha": 17}
    assert not any("alguém saiu" in m for m in events(w))


async def test_only_unlisted_dimensional_keys_do_not_take_the_hero_out_of_the_hunt(
    make: Any,
) -> None:
    w = make({"Fornalha da Brecha": 17}, hunting="arauto",
             dimensional=frozenset({"Fornalha da Brecha"}), levels={"Fornalha da Brecha": 545},
             hero=552)  # fmt: skip
    await run_until_idle(w)
    assert w.game.entered == [] and "leave-hunt" not in w.game.calls
    assert w.game.hunting == "arauto" and w.runner.state.state == "caçando"
    assert "ficam 17 de Fornalha da Brecha: herói Nv 552" in w.runner.state.reason
    assert w.runner.state.keys == {} and w.runner.state.kept == {"Fornalha da Brecha": 17}


async def test_the_dimensional_dungeon_skips_the_red_portal_and_goes_back_in(make: Any) -> None:
    # Dono, 20/12: "mesmo esquema, se tiver portal vermelho, o keeper pula".
    w = make({"Ninho do Wyrm Estilhaçado": 3}, dimensional=frozenset({"Ninho do Wyrm Estilhaçado"}),
             levels={"Ninho do Wyrm Estilhaçado": 505}, hero=539, portal_on_run=1)  # fmt: skip
    await run_until_idle(w)
    assert w.game.entered == ["Ninho do Wyrm Estilhaçado", "Ninho do Wyrm Estilhaçado"]
    assert "leave" in w.game.calls and w.runner.state.portals == 1
    assert w.game.keys["Ninho do Wyrm Estilhaçado"] == 0


async def test_market_keeps_looking_while_the_auto_dungeon_chains(make: Any) -> None:
    # Dono, 03/12: na masmorra em grupo o auto-masmorra encadeia sozinho; o mercado não pausa e
    # cada olhada do HUD passa pelo lock da tela (o mercado pode estar no meio de um passo).
    w = make({"Colmeia Rubra": 3, "Ogro Tirano": 1}, group=frozenset({"Colmeia Rubra"}))
    lock = w.runner._ui_lock
    seen: dict[str, set[tuple[bool, bool]]] = {"Ogro Tirano": set(), "Colmeia Rubra": set()}
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        name = w.game.current
        if script == dui.STATE_JS and name in seen and w.runner.state.current == name:
            seen[name].add((w.runner.pause_reason() is None, lock.locked()))
        return await original(script, arg, wait_s)

    w.game.evaluate = spy  # type: ignore[method-assign]
    await run_until_idle(w)
    # Chefe de chave: mercado pausado, olhadas sem o lock (como sempre).
    assert seen["Ogro Tirano"] == {(False, False)}
    # Em grupo: mercado livre, e toda olhada do HUD com o lock da tela.
    assert seen["Colmeia Rubra"] == {(True, True)}
    assert w.runner.pause_reason() is None and not lock.locked()


async def test_a_look_that_waited_for_the_market_still_counts_every_run(make: Any) -> None:
    w = make({"Colmeia Rubra": 4}, group=frozenset({"Colmeia Rubra"}))
    original = w.game.evaluate
    looks = 0

    async def slow(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        nonlocal looks
        if script == dui.STATE_JS and w.game.current == "Colmeia Rubra":
            looks += 1
            if looks == 5:  # esta olhada esperou o mercado por duas corridas inteiras
                w.clock.now += 2 * w.game.fight_s
        return await original(script, arg, wait_s)

    w.game.evaluate = slow  # type: ignore[method-assign]
    await run_until_idle(w)
    # O HUD pulou de "corrida 1" para "corrida 3": as duas contam, e as 4 chaves fecham em 4.
    assert w.runner.state.done == {"Colmeia Rubra": 4}
    assert [r["outcome"] for r in reversed(w.ledger.runs())] == ["ok", "ok", "ok", "fim"]


async def test_the_hud_look_waits_while_the_market_holds_the_screen(make: Any) -> None:
    w = make({"Colmeia Rubra": 3}, group=frozenset({"Colmeia Rubra"}))
    lock = w.runner._ui_lock
    held: list[bool] = []
    free = asyncio.Event()
    original = w.game.evaluate

    async def no_state_under_the_market(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        assert not (held and held[-1]), "o HUD foi lido com o mercado no meio da olhada dele"
        if w.runner.active and w.runner.pause_reason() is None:
            free.set()
        return await original(script, arg, wait_s)

    async def market() -> None:
        # Como o runner do mercado: só entra sem pausa e segura a tela a olhada inteira.
        await free.wait()
        async with lock:
            held.append(True)
            w.clock.now += 50.0
            await asyncio.sleep(0.02)
            held.append(False)

    w.game.evaluate = no_state_under_the_market  # type: ignore[method-assign]
    look = asyncio.create_task(market())
    await run_until_idle(w)
    await asyncio.wait_for(look, 5)
    assert held == [True, False]
    assert w.runner.state.done == {"Colmeia Rubra": 3} and not w.flags.flags.dungeons


# --- revisão do patch 14 (03/12) -----------------------------------------------------------------


async def test_market_queued_at_the_end_of_the_dungeon_sees_the_pause_again(make: Any) -> None:
    # O mercado que entrou na fila da tela enquanto a rotina conferia o fim da masmorra pegava a
    # tela logo depois, ainda sem pausa, e o passo seguinte da rotina lia o HUD (e fechava modal
    # pelo Esc) no meio da olhada dele.
    w = make({"Colmeia Rubra": 2}, group=frozenset({"Colmeia Rubra"}))
    lock = w.runner._ui_lock
    held = False
    looks: list[str] = []
    queued: list[asyncio.Task[None]] = []
    original = w.game.evaluate

    async def market() -> None:
        # Como o `tick` do mercado: espera a tela e confere a pausa de novo com ela na mão.
        nonlocal held
        async with lock:
            if w.runner.pause_reason() is not None:
                looks.append("pausado")
                return
            looks.append("olhou")
            held = True
            await asyncio.sleep(0.05)
            held = False

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        assert not held, "a rotina mexeu na tela no meio da olhada do mercado"
        if script == dui.POPUPS_JS and w.game.current is None and not queued:
            queued.append(asyncio.create_task(market()))
            await asyncio.sleep(0)  # o mercado chega à fila com a rotina segurando a tela
        return await original(script, arg, wait_s)

    w.game.evaluate = spy  # type: ignore[method-assign]
    await run_until_idle(w)
    await asyncio.wait_for(queued[0], 5)
    assert looks == ["pausado"]
    assert w.runner.state.done == {"Colmeia Rubra": 2} and not w.flags.flags.dungeons


async def test_the_first_look_of_a_step_waits_for_the_market_look_in_progress(make: Any) -> None:
    # A chave das masmorras ligada (ou o passo seguinte ao fim de uma masmorra) com o mercado no
    # meio de uma olhada: a leitura do HUD que abre o passo também espera a vez na tela.
    w = make({"Ogro Tirano": 1})
    lock = w.runner._ui_lock
    held = True
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        assert not held, "a rotina mexeu na tela no meio da olhada do mercado"
        return await original(script, arg, wait_s)

    w.game.evaluate = spy  # type: ignore[method-assign]
    await lock.acquire()
    tick = asyncio.create_task(w.runner.tick())
    await asyncio.sleep(0.05)
    assert not tick.done() and w.game.calls == []
    held = False
    lock.release()
    await asyncio.wait_for(tick, 5)
    await run_until_idle(w)
    assert w.runner.state.done == {"Ogro Tirano": 1}


async def test_time_waiting_for_the_market_is_not_a_slow_run(make: Any) -> None:
    # Olhada longa do mercado (materiais, compra de chaves) com a última corrida acabando: o tempo
    # na fila da tela não conta no prazo da corrida, senão a rotina "saía" de uma masmorra que já
    # tinha acabado e gravava a corrida como lenta.
    w = make({"Colmeia Rubra": 1}, group=frozenset({"Colmeia Rubra"}))
    lock = w.runner._ui_lock
    free = asyncio.Event()
    original = w.game.evaluate

    waited: list[float] = []

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        hands_off = w.runner.active and w.runner.pause_reason() is None
        if script == dui.STATE_JS and hands_off and not free.is_set():
            free.set()
            await asyncio.sleep(0)  # o mercado chega à fila da tela durante esta olhada
        return await original(script, arg, wait_s)

    async def market() -> None:
        await free.wait()
        async with lock:
            assert w.game.current == "Colmeia Rubra"  # a corrida ainda estava em andamento
            w.clock.now += 400.0
            waited.append(400.0)
            await asyncio.sleep(0.02)

    w.game.evaluate = spy  # type: ignore[method-assign]
    look = asyncio.create_task(market())
    await run_until_idle(w)
    await asyncio.wait_for(look, 5)
    assert waited == [400.0]
    assert not any("passou de" in m for m in events(w))
    assert [r["outcome"] for r in w.ledger.runs()] == ["fim"]
    assert "leave" not in w.game.calls


async def test_someone_leaving_with_keys_left_turns_the_routine_off(make: Any) -> None:
    w = make({"Colmeia Rubra": 3}, group=frozenset({"Colmeia Rubra"}))
    w.game.left_by_owner_at = w.clock.now + 50
    w.game.keys["Colmeia Rubra"] = 3  # o dono saiu; as chaves continuam na bolsa
    original = w.game.evaluate

    async def keep_keys(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        if script == dui.ENTER_JS:
            w.game.keys["Colmeia Rubra"] = 2
        return out

    w.game.evaluate = keep_keys  # type: ignore[method-assign]
    await run_until_idle(w)
    assert not w.flags.flags.dungeons
    assert any("alguém saiu de Colmeia Rubra com 2 chaves" in m for m in events(w))


async def test_afk_stops_without_clicking(make: Any) -> None:
    w = make({"Ogro Tirano": 2}, afk=True)
    await w.runner.tick()
    assert w.game.calls == []
    assert "AFK" in w.runner.state.reason and not w.runner.active


async def test_flag_off_does_nothing(make: Any) -> None:
    w = make({"Ogro Tirano": 2})
    await w.flags.set(dungeons=False)
    await w.runner.tick()
    assert w.game.calls == []
    assert "desligada no painel" in w.runner.state.reason


async def test_another_slot_with_the_turn_keeps_this_one_waiting(make: Any) -> None:
    # Dono, 01/12: uma vaga por vez nas masmorras; esta tem a chave ligada, mas a vez é da 1.
    holder: list[int | None] = [1]
    w = make({"Ogro Tirano": 2}, runner_opts={"blocked_by": lambda: holder[0]})
    await w.runner.tick()
    assert w.game.calls == [] and not w.runner.active
    assert w.runner.state.reason == "masmorra ligada na instância 1: uma vaga por vez"
    assert w.flags.flags.dungeons  # a chave fica ligada: a vez chega quando a outra desligar
    holder[0] = None
    await run_until_idle(w)
    assert w.game.fights == ["Ogro Tirano", "Ogro Tirano"]


async def test_other_slots_spend_keys_of_any_hunter(make: Any) -> None:
    # Vaga sem mercado: a chave é do jogador da vaga, sem a lista MARKET_GAME_USERS.
    w = make({"Ogro Tirano": 1}, hunter="outro", runner_opts={"listed_hunter": False})
    await run_until_idle(w)
    assert w.game.fights == ["Ogro Tirano"]
    # Na vaga do mercado a lista continua valendo.
    listed = make({"Ogro Tirano": 1}, hunter="outro")
    await listed.runner.tick()
    assert listed.game.calls == [] and "não está liberado" in listed.runner.state.reason


async def test_restart_inside_a_dungeon_follows_it_to_the_end(make: Any) -> None:
    # A série que já estava em andamento (o dono entrou pela tela): acompanha sem entrar de novo.
    w = make({"Ogro Tirano": 1})
    w.game.current, w.game.since = "Ogro Tirano", w.clock.now - 10
    w.game.run, w.game.total = 1, 2
    await run_until_idle(w)
    assert w.game.fights == ["Ogro Tirano"] and w.game.entered == []
    assert "leave" not in w.game.calls and w.game.keys == {"Ogro Tirano": 0}


async def test_a_hunt_is_not_a_dungeon_keys_are_spent_and_the_character_goes_back(
    make: Any,
) -> None:
    # 29/11 21:19: o personagem caçava em grupo; o botão "Sair da caçada" foi lido como masmorra e
    # a rotina tirou ele da caçada sem volta. Agora: guarda a caçada, sai, gasta e volta (sem
    # grupo caçando, pelo atlas).
    w = make({"Ogro Tirano": 5}, hunting="op-arauto")
    await run_until_idle(w)
    assert w.game.calls[:3] == ["open", "spot", "close"]
    assert w.game.calls[3] == "leave-hunt"
    assert w.game.fights == ["Ogro Tirano"] * 5
    assert w.game.calls[-3:] == ["group-hunt", "return:op-arauto:d3", "close"]
    assert w.game.hunting == "op-arauto"
    assert w.runner.state.state == "caçando" and not w.runner.active
    assert not (w.dir / "hunt-return.json").exists()
    said = events(w)
    assert any("saí da caçada Arauto · op-arauto com 5 chaves" in m for m in said)
    assert any("voltei para a caçada Arauto · op-arauto" in m for m in said)


async def test_any_key_takes_the_hero_out_of_the_hunt_and_back(make: Any) -> None:
    # 30/11: a chave do painel é "gaste todas as chaves agora" e desliga sozinha no fim, então o
    # mínimo de 5 para sair da caçada caiu: 4 chaves também saem, são gastas e o herói volta.
    w = make({"Ogro Tirano": 2, "Rei da Ruína": 2}, hunting="op-arauto")
    await run_until_idle(w)
    assert "leave-hunt" in w.game.calls
    assert w.game.fights == ["Ogro Tirano", "Ogro Tirano", "Rei da Ruína", "Rei da Ruína"]
    assert w.game.hunting == "op-arauto"
    assert not w.flags.flags.dungeons and w.runner.pause_reason() is None


async def test_no_keys_while_hunting_turns_off_and_keeps_hunting(make: Any) -> None:
    w = make({"Ogro Tirano": 0}, hunting="op-arauto")
    await w.runner.tick()
    assert "leave-hunt" not in w.game.calls and w.game.entered == []
    assert w.game.hunting == "op-arauto"
    assert w.runner.state.state == "caçando" and "rotina desligada" in w.runner.state.reason
    assert not w.flags.flags.dungeons
    assert w.runner.pause_reason() is None  # o mercado segue


async def test_with_the_party_the_way_back_is_the_party_button(make: Any) -> None:
    w = make({"Ogro Tirano": 5}, hunting="op-arauto", party_hunt="op-arauto")
    await run_until_idle(w)
    assert w.game.fights == ["Ogro Tirano"] * 5
    assert w.game.calls[-1] == "group-hunt" and w.game.hunting == "op-arauto"
    assert not [c for c in w.game.calls if c.startswith("return:")]
    assert any("voltei para a caçada do grupo" in m for m in events(w))


async def test_a_hunt_outside_the_atlas_is_left_too_and_the_party_brings_him_back(
    make: Any,
) -> None:
    # 30/11 06:50: o personagem estava na Fenda com o grupo; a rotina não achou a caçada no atlas e
    # não saiu. Dono: "o robô precisa ser onipotente"; no fim, volta pelo botão do grupo.
    w = make({"Ogro Tirano": 9}, hunting="op-fenda", spot_ok=False, party_hunt="op-fenda")
    await run_until_idle(w)
    assert "leave-hunt" in w.game.calls and w.game.fights == ["Ogro Tirano"] * 9
    assert w.game.calls[-1] == "group-hunt" and w.game.hunting == "op-fenda"
    assert w.runner.state.state == "caçando" and not w.runner.active
    assert not (w.dir / "hunt-return.json").exists()
    said = events(w)
    assert any("saí da caçada do grupo com 9 chaves" in m for m in said)
    assert any("voltei para a caçada do grupo" in m for m in said)


async def test_outside_the_atlas_without_a_party_gives_up_after_three_tries(make: Any) -> None:
    w = make({"Ogro Tirano": 5}, hunting="op-fenda", spot_ok=False)
    await run_until_idle(w, ticks=80)
    assert w.game.calls.count("group-hunt") == 3
    assert not [c for c in w.game.calls if c.startswith("return:")]
    assert w.runner.state.state == "parado" and "Volte pela tela remota" in w.runner.state.reason


async def test_the_way_back_survives_a_restart(make: Any) -> None:
    w = make({"Ogro Tirano": 6}, hunting="op-arauto")
    await w.runner.tick()  # sai da caçada
    spot = w.dir / "hunt-return.json"
    assert '"op-arauto"' in spot.read_text(encoding="utf-8")
    assert w.runner.status()["return_to"] == "caçada Arauto · op-arauto"
    # O keeper reinicia no meio: o runner novo lê o destino do arquivo e volta no fim.
    reborn = DungeonRunner(w.runner._settings, w.game, FakeSlot(), w.store, w.runner._feed,
                           w.ledger, w.flags, asyncio.Lock(), clock=w.clock,
                           sleep=w.runner._sleep, spot_path=spot)  # fmt: skip
    w.runner = reborn
    await run_until_idle(w)
    assert w.game.hunting == "op-arauto" and not spot.exists()


async def test_the_leader_goes_back_to_the_fenda_without_the_party_button(make: Any) -> None:
    # 17/12: o herói da vaga 2 é o líder do grupo, que caça na Fenda. O líder nunca tem o botão
    # "Ir para a caçada do grupo" e a Fenda não era lida: ficava na cidade. Agora o destino
    # guarda a aba da Fenda e a volta entra por ela.
    w = make({"Ogro Tirano": 2}, hunting="op-fenda", spot_tab="rift")
    await w.runner.tick()  # sai da caçada
    saved = json.loads((w.dir / "hunt-return.json").read_text(encoding="utf-8"))
    assert saved["op"] == "op-fenda" and saved["tab"] == "rift"
    assert w.runner.status()["return_to"] == "Fenda Arauto · op-fenda"
    await run_until_idle(w)
    assert w.game.calls.count("group-hunt") == 1
    assert w.game.return_args == [{"op": "op-fenda", "dif": "d3", "tab": "rift"}]
    assert w.game.hunting == "op-fenda" and w.runner.state.state == "caçando"
    assert any("voltei para a Fenda Arauto · op-fenda" in m for m in events(w))


async def test_failed_return_gives_up_after_three_tries(make: Any) -> None:
    w = make({"Ogro Tirano": 5}, hunting="op-arauto", return_ok=False)
    await run_until_idle(w, ticks=80)
    assert [c for c in w.game.calls if c.startswith("return:")] == ["return:op-arauto:d3"] * 3
    assert w.runner.state.state == "parado" and "Volte pela tela remota" in w.runner.state.reason
    assert w.game.hunting is None


async def test_keys_spent_from_town_end_in_the_party_hunt(make: Any) -> None:
    # 29/11: o dono ligou a rotina com o personagem na cidade e perguntou se ele volta a caçar
    # sozinho. Sem caçada guardada, vai para a do grupo pelo botão do HUD.
    w = make({"Ogro Tirano": 2}, party_hunt="op-grupo")
    await run_until_idle(w)
    assert w.game.fights == ["Ogro Tirano"] * 2
    assert w.game.calls[-1] == "group-hunt" and w.game.hunting == "op-grupo"
    assert w.runner.state.state == "caçando"
    assert any("voltei para a caçada do grupo" in m for m in events(w))
    assert not w.flags.flags.dungeons  # gastou tudo e voltou: a chave do painel desliga
    assert "Masmorras: rotina desligada (chaves gastas)" in events(w)


async def test_no_party_means_staying_in_town_after_the_keys(make: Any) -> None:
    w = make({"Ogro Tirano": 1})
    await run_until_idle(w)
    assert w.game.calls[-1] == "group-hunt" and w.game.hunting is None
    assert w.runner.state.state == "sem chaves"
    assert "o líder do grupo nunca tem esse botão" in w.runner.state.reason
    # Na volta seguinte, sem chave nova, não tenta de novo.
    await w.runner.tick()
    assert w.game.calls.count("group-hunt") == 1


async def test_turning_on_without_keys_does_not_move_the_character(make: Any) -> None:
    w = make({"Ogro Tirano": 0}, party_hunt="op-grupo")
    await run_until_idle(w)
    assert "group-hunt" not in w.game.calls and w.game.hunting is None
    assert not w.flags.flags.dungeons  # ligou sem chave: desliga na hora


async def test_turning_off_mid_boss_ends_the_fight_and_goes_back_to_the_party(make: Any) -> None:
    # 30/11 12:18: o dono desligou a chave no meio da Imperatriz ("luta 1 de 46") e perguntou se o
    # herói volta para a caçada. Termina a luta em andamento, sai e vai para o grupo; as outras
    # chaves ficam na bolsa.
    w = make({"Ogro Tirano": 5}, hunting="op-fenda", spot_ok=False, party_hunt="op-fenda")
    original = w.game.evaluate

    async def owner_turns_off(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if (script == dui.STATE_JS and w.game.current is not None and len(w.game.fights) == 2
                and w.clock.now - w.game.since > 10):  # fmt: skip
            await w.flags.set(dungeons=False)
        return await original(script, arg, wait_s)

    w.game.evaluate = owner_turns_off  # type: ignore[method-assign]
    await run_until_idle(w, ticks=80)
    assert w.runner.state.state == "parado"  # viu a chave desligada no meio da luta
    await run_until_idle(w)  # o tick seguinte termina a viagem
    assert w.game.fights == ["Ogro Tirano", "Ogro Tirano"]
    assert w.game.keys["Ogro Tirano"] == 3  # a 2ª luta terminou; as outras ficaram
    assert w.game.current is None and w.game.hunting == "op-fenda"
    assert w.game.calls[-1] == "group-hunt"
    assert w.runner.state.state == "caçando" and not w.runner.active
    assert not (w.dir / "hunt-return.json").exists()
    said = events(w)
    assert any("chave desligada no painel; saí da masmorra" in m for m in said)
    assert any("chave desligada no painel; voltei para a caçada do grupo" in m for m in said)
    # 30/11 12:23: o aviso dizia "chaves gastas" com 39 chaves na bolsa.
    assert not any("chaves gastas" in m for m in said)


async def test_turning_off_in_town_after_leaving_a_hunt_goes_back_to_the_party(make: Any) -> None:
    w = make({"Ogro Tirano": 3}, hunting="op-fenda", spot_ok=False, party_hunt="op-fenda")
    await w.runner.tick()  # sai da caçada
    assert w.game.hunting is None and (w.dir / "hunt-return.json").exists()
    await w.flags.set(dungeons=False)
    await run_until_idle(w)
    assert w.game.entered == [] and w.game.hunting == "op-fenda"
    assert w.game.keys["Ogro Tirano"] == 3


async def test_turning_off_with_the_hero_already_hunting_only_forgets_the_way_back(
    make: Any,
) -> None:
    w = make({"Ogro Tirano": 3}, hunting="op-fenda", spot_ok=False, party_hunt="op-fenda")
    await w.runner.tick()
    w.game.hunting = "op-outra"  # o dono levou o herói para outra caçada
    await w.flags.set(dungeons=False)
    await w.runner.tick()
    assert "group-hunt" not in w.game.calls and w.game.hunting == "op-outra"
    assert not (w.dir / "hunt-return.json").exists()
    assert w.runner.state.state == "parado"


async def test_turning_off_with_no_party_to_join_stops_without_saying_no_keys(make: Any) -> None:
    # Revisão de 30/11: desligada pelo dono com a volta sem grupo, o painel dizia "sem chaves" com
    # as chaves na bolsa. Fica "parado", com o motivo.
    w = make({"Ogro Tirano": 3}, hunting=None, spot_ok=False, party_hunt=None)
    w.runner._spent_from_town = True  # saiu da cidade e gastou chave
    await w.flags.set(dungeons=False)
    await w.runner.tick()
    assert w.runner.state.state == "parado"
    assert "chave desligada no painel; não fui para a caçada do grupo" in w.runner.state.reason
    assert w.game.keys["Ogro Tirano"] == 3


async def test_the_coliseum_summary_is_closed_and_the_keys_are_spent(make: Any) -> None:
    # 30/11 21:34: a liga automática do Coliseu voltou e abriu dois "De volta do Coliseu"
    # empilhados; o modal desconhecido parava as rotinas. Agora fecha pelo "Continuar" e segue.
    w = make({"Ogro Tirano": 2}, hunting="op-arauto", modals=[COLISEUM, COLISEUM])
    await run_until_idle(w)
    assert w.game.calls[0] == "close-modals" and w.game.modals == []
    assert w.game.fights == ["Ogro Tirano", "Ogro Tirano"]
    assert w.game.hunting == "op-arauto" and w.runner.state.state == "caçando"
    said = events(w)
    assert any("janelas do jogo: fechou De volta do Coliseu; fechou De volta do Coliseu" in m
               for m in said)  # fmt: skip
    assert not any("modal aberto" in m for m in said)


async def test_the_coliseum_summary_in_the_middle_of_a_fight_does_not_stop_it(make: Any) -> None:
    w = make({"Ogro Tirano": 2})
    w.game.coliseum_at = w.clock.now + 20  # no meio da 1ª luta (40 s)
    await run_until_idle(w)
    assert "close-modals" in w.game.calls
    assert w.game.fights == ["Ogro Tirano", "Ogro Tirano"]
    assert [r["outcome"] for r in w.ledger.runs()] == ["ok", "ok"]
    assert w.runner.state.state == "sem chaves"


async def test_an_unknown_modal_still_stops_without_clicking(make: Any) -> None:
    w = make({"Ogro Tirano": 2}, modals=["ALGO NOVO Escolha uma opção"], closable=False)
    await w.runner.tick()
    assert w.game.calls == ["close-modals"]  # tentou só o fechamento dos conhecidos
    assert w.runner.state.state == "parado" and "modal aberto no jogo: ALGO NOVO" in (
        w.runner.state.reason
    )


async def test_a_coliseum_fight_makes_the_dungeons_wait(make: Any) -> None:
    # Liga automática (01/12): na luta o HUD some e o herói não está na caçada nem na cidade.
    w = make({"Ogro Tirano": 1}, hunting="op-arauto", arena=True)
    await w.runner.tick()
    assert w.game.calls == [] and w.runner.state.state == "esperando"
    assert "luta do Coliseu" in w.runner.state.reason
    w.game.arena = False
    await run_until_idle(w)
    assert w.game.fights == ["Ogro Tirano"] and w.game.hunting == "op-arauto"


async def test_unknown_modals_close_by_escape_only_without_a_viewer(make: Any) -> None:
    # 02/12: o modal sem regra fecha pelo Esc, menos o "Sair da caçada" do fluxo; com o dono na tela
    # remota, não.
    w = make({"Ogro Tirano": 1}, modals=["ALGO NOVO Escolha uma opção"], closable=False)
    await w.runner.tick()
    arg = w.game.close_args[-1]
    assert arg["esc"] is True and arg["skip"] == "Sair da caçada"
    w.runner._slot.viewers = 1
    await w.runner.tick()
    assert w.game.close_args[-1]["esc"] is False


async def test_hero_in_the_mine_is_left_alone(make: Any) -> None:
    # 08/12: o "Sair" da mina é o mesmo botão da caçada; sair perde o bilhete.
    w = make({"Ogro Tirano": 2}, hunting="op-1", mining=True)
    await w.runner.tick()
    assert w.runner.state.state == "esperando" and "mina" in w.runner.state.reason
    assert w.game.calls == [] and w.game.entered == []


async def test_dungeons_wait_while_the_red_mine_routine_has_the_hero(make: Any) -> None:
    w = make({"Ogro Tirano": 2}, runner_opts={"busy_with": lambda: "o herói está na mina vermelha"})
    await w.runner.tick()
    assert "mina vermelha" in w.runner.state.reason and w.game.calls == []


async def test_the_red_mine_turn_ends_the_dungeon_and_keeps_the_key_on(make: Any) -> None:
    # Dono, 08/12: "as 4 da manha, vc pausa todas as rotinas e faca somente mineracao, ateh
    # acabar. depois volte as rotinas que ja estavam".
    mine: list[str | None] = [None]
    w = make({"Ogro Tirano": 5}, hunting="op-fenda", spot_ok=False, party_hunt="op-fenda",
             runner_opts={"busy_with": lambda: mine[0]})  # fmt: skip
    original = w.game.evaluate

    async def four_am(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if (script == dui.STATE_JS and w.game.current is not None and len(w.game.fights) == 2
                and w.clock.now - w.game.since > 10):  # fmt: skip
            mine[0] = "hora da mina vermelha"
        return await original(script, arg, wait_s)

    w.game.evaluate = four_am  # type: ignore[method-assign]
    await run_until_idle(w, ticks=80)
    # Terminou a luta em andamento, saiu e voltou para o grupo; a chave segue ligada.
    assert w.game.fights == ["Ogro Tirano", "Ogro Tirano"]
    assert w.game.keys["Ogro Tirano"] == 3
    assert w.game.current is None and w.game.hunting == "op-fenda"
    assert w.game.calls[-1] == "group-hunt"
    assert w.flags.flags.dungeons and not w.runner.active
    said = events(w)
    assert any("vez da mina; saí da masmorra" in m for m in said)
    assert any("vez da mina; voltei para a caçada do grupo" in m for m in said)
    assert not any("rotina desligada" in m for m in said)
    # Enquanto a mina tem o herói: espera, sem clicar.
    mine[0] = "o herói está na mina vermelha"
    before = list(w.game.calls)
    await w.runner.tick()
    assert w.game.calls == before and w.runner.state.state == "esperando"
    # A mina acabou: as masmorras voltam sozinhas e gastam o resto das chaves.
    mine[0] = None
    await run_until_idle(w, ticks=200)
    assert w.game.fights == ["Ogro Tirano"] * 5 and w.game.keys["Ogro Tirano"] == 0
    assert w.game.hunting == "op-fenda"


FENDA = {"op": "op-fenda", "dif": "d3", "name": "Arauto · op-fenda", "tab": "rift"}


def saved_way_back(w: World) -> dict[str, Any] | None:
    spot = w.dir / "hunt-return.json"
    return json.loads(spot.read_text(encoding="utf-8")) if spot.exists() else None


async def test_a_reload_mid_auto_dungeon_waits_for_the_run_and_keeps_the_way_back(
    make: Any,
) -> None:
    # 21/12, vaga 1: o deploy reabriu o jogo no meio do auto-masmorra (74 chaves, saída da Fenda).
    # O herói voltou na masmorra com o "Sair" e sem o contador; a rotina leu uma caçada fora dos
    # atlas, tentou sair ("o botão Sair não apareceu") e, na falha, apagou a volta para a Fenda.
    w = make({"Colmeia Rubra": 2, "Ogro Tirano": 1}, group=frozenset({"Colmeia Rubra"}),
             lost_counter=True)  # fmt: skip
    (w.dir / "hunt-return.json").write_text(json.dumps(FENDA), encoding="utf-8")
    w.game.current, w.game.since, w.game.runs_left = "Colmeia Rubra", w.clock.now - 10, 1
    for _ in range(80):  # entre um passo e outro, o tempo que o passo pediu
        w.clock.now += await w.runner.tick()
        if w.runner.state.state == "caçando":
            break
    calls = w.game.calls
    first_enter = next(i for i, c in enumerate(calls) if c.startswith("enter:"))
    # Nenhum Sair na masmorra em andamento: esperou ela acabar e seguiu com as chaves.
    assert "leave" not in calls[:first_enter] and "leave-hunt" not in calls[:first_enter]
    assert sorted(w.game.entered) == ["Colmeia Rubra", "Ogro Tirano"]
    assert any(IN_FLIGHT in m for m in events(w))
    # A volta guardada valeu no fim: a Fenda.
    assert w.game.return_args == [{"op": "op-fenda", "dif": "d3", "tab": "rift"}]
    assert w.runner.state.state == "caçando" and saved_way_back(w) is None


async def test_a_run_that_never_ends_is_left_after_ten_minutes_keeping_the_way_back(
    make: Any,
) -> None:
    w = make({"Ogro Tirano": 1}, lost_counter=True, fight_s=5000.0)
    (w.dir / "hunt-return.json").write_text(json.dumps(FENDA), encoding="utf-8")
    w.game.current, w.game.since = "Ogro Tirano", w.clock.now
    start = w.clock.now
    for _ in range(300):
        w.clock.now += await w.runner.tick()
        if "leave" in w.game.calls:
            break
    assert "leave" in w.game.calls and w.clock.now - start >= IN_FLIGHT_MAX_S
    # A caçada fora dos atlas não troca a volta guardada por uma vazia.
    assert saved_way_back(w) == FENDA


async def test_the_sair_that_vanished_with_the_hero_out_is_a_way_out(make: Any) -> None:
    w = make({"Ogro Tirano": 1}, hunting="op-arauto", sair_vanishes=True)
    await run_until_idle(w)
    assert "sair-sumiu" in w.game.calls and w.game.fights == ["Ogro Tirano"]
    assert any("saí da caçada Arauto · op-arauto com 1 chaves" in m for m in events(w))
    assert w.game.hunting == "op-arauto"


async def test_a_failed_exit_keeps_the_way_back_already_saved(make: Any) -> None:
    w = make({"Ogro Tirano": 1}, hunting="op-arauto", leave_refused=True)
    (w.dir / "hunt-return.json").write_text(json.dumps(FENDA), encoding="utf-8")
    await w.runner.tick()
    assert w.runner.state.state == "erro" and "não consegui sair" in w.runner.state.reason
    assert saved_way_back(w) == FENDA


# --- a entrada que o jogo recusa (30/12) ----------------------------------------------------------


def reloading(w: World, cures: bool) -> list[float]:
    """Liga a recarga de mentira na rotina; `cures` = recarregar destrava o jogo."""
    at: list[float] = []

    async def reload(why: str) -> bool:
        if w.runner._slot.viewers or not w.runner._slot.answering:
            return False
        assert why == "a entrada da masmorra travou"
        at.append(w.clock.now)
        if cures:
            w.game.stuck = w.game.silent = False
        return True

    w.runner._reload = reload
    return at


@pytest.mark.parametrize("how", ["stuck", "silent"])
async def test_an_entry_refused_three_times_reloads_the_game_and_goes_on(
    make: Any, how: str
) -> None:
    w = make({"Colosso Glacial": 2}, hunting="gate-9", **{how: True})
    reloads = reloading(w, cures=True)
    await run_until_idle(w)
    assert len(reloads) == 1 and w.game.calls.count("recusou" if how == "stuck" else "nada") == 3
    assert w.game.fights == ["Colosso Glacial"] * 2 and w.game.keys == {"Colosso Glacial": 0}
    assert w.game.hunting == "gate-9"  # e volta para a caçada, como sempre
    said = events(w)
    assert any("recarrego o jogo" in e for e in said)
    if how == "stuck":
        assert any(IN_PROGRESS in e for e in said)


async def test_still_refused_after_the_reload_the_hero_goes_back_to_the_hunt(make: Any) -> None:
    w = make({"Colosso Glacial": 178}, hunting="gate-9", stuck=True)
    reloads = reloading(w, cures=False)
    await run_until_idle(w)
    assert len(reloads) == 1 and w.game.calls.count("recusou") == 6
    assert w.game.hunting == "gate-9" and w.flags.flags.dungeons is False
    assert w.runner.state.state == "caçando" and saved_way_back(w) is None
    assert any("178 chaves" in e and "volto para a caçada" in e for e in events(w))
    # Ligada de novo pelo dono, com o jogo já bom: começa do zero.
    w.game.stuck = False
    await w.flags.set(dungeons=True)
    w.game.keys = {"Colosso Glacial": 1}
    await run_until_idle(w)
    assert w.game.fights == ["Colosso Glacial"] and len(reloads) == 1


async def test_giving_up_never_takes_the_hero_out_of_the_hunt_again(make: Any) -> None:
    # A volta que não confirmou a tempo: no passo seguinte o herói já está caçando, com chave na
    # bolsa. Não sai de novo para gastar.
    w = make({"Colosso Glacial": 5}, hunting="gate-9", stuck=True, return_ok=False)
    reloading(w, cures=False)
    for _ in range(60):
        await w.runner.tick()
        if w.runner._giving_up:
            break
    w.game.hunting = "gate-9"
    leaves = w.game.calls.count("leave-hunt")
    await w.runner.tick()
    assert w.game.calls.count("leave-hunt") == leaves and w.flags.flags.dungeons is False


async def test_with_someone_on_the_remote_screen_the_game_is_not_reloaded(make: Any) -> None:
    w = make({"Colosso Glacial": 5}, stuck=True)
    reloads = reloading(w, cures=True)
    w.runner._slot.viewers = 1
    for _ in range(12):
        await w.runner.tick()
    assert reloads == [] and w.runner.state.state == "esperando" and w.runner.pause_reason() is None
    assert sum("não entrei em" in e for e in events(w)) == 3  # não enche os eventos
    w.runner._slot.viewers = 0
    await run_until_idle(w)
    assert len(reloads) == 1 and w.game.keys == {"Colosso Glacial": 0}


async def test_a_remote_screen_left_open_does_not_keep_the_hero_in_town(make: Any) -> None:
    w = make({"Colosso Glacial": 5}, hunting="gate-9", stuck=True)
    reloads = reloading(w, cures=True)
    w.runner._slot.viewers = 1
    began = w.clock.now
    while w.runner.state.state != "caçando":
        w.clock.now += await w.runner.tick()
        assert w.clock.now - began < 3600
    assert reloads == [] and w.game.hunting == "gate-9" and w.flags.flags.dungeons is False
    assert 600 <= w.clock.now - began < 900


async def test_an_entry_read_as_refused_is_followed_and_never_counts(make: Any) -> None:
    w = make({"Colosso Glacial": 5}, misread=True)
    reloads = reloading(w, cures=True)
    await run_until_idle(w)
    assert reloads == [] and w.game.keys == {"Colosso Glacial": 0}
    assert w.runner.state.done == {"Colosso Glacial": 5}  # com o nome certo, não "?"
    assert not any("não entrei em" in e for e in events(w))


async def test_with_the_game_silent_a_failed_entry_says_nothing(make: Any) -> None:
    # O servidor calado pode ser o dono entrando em outro aparelho: não conta e não recarrega (a
    # recarga tomaria a sessão dele); quem decide é o supervisor.
    w = make({"Colosso Glacial": 5}, silent=True)
    reloads = reloading(w, cures=True)
    w.runner._slot.answering = False
    for _ in range(8):
        await w.runner.tick()
    assert reloads == [] and w.runner._fails == 0 and w.runner.state.state == "esperando"
    assert events(w) == []
    w.runner._slot.answering = True
    await run_until_idle(w)
    assert len(reloads) == 1 and w.game.keys == {"Colosso Glacial": 0}


async def test_the_count_starts_over_when_the_owner_turns_the_routine_off(make: Any) -> None:
    w = make({"Colosso Glacial": 5}, stuck=True)
    reloads = reloading(w, cures=False)
    w.runner._slot.viewers = 1
    for _ in range(5):
        await w.runner.tick()
    assert w.runner._fails > 3
    # O dono leva o herói para a caçada e desliga a chave; ligar de novo é uma viagem nova.
    w.game.hunting = "gate-9"
    await w.flags.set(dungeons=False)
    await w.runner.tick()
    assert (w.runner._fails, w.runner._stuck_since) == (0, None)
    w.runner._slot.viewers = 0
    w.game.stuck, w.game.silent = False, True
    await w.flags.set(dungeons=True)
    await w.runner.tick()
    await w.runner.tick()
    assert w.runner._fails == 1 and reloads == []


async def test_a_new_session_gives_the_entry_another_chance(make: Any) -> None:
    w = make({"Colosso Glacial": 2}, hunting="gate-9", stuck=True, return_ok=False)
    reloading(w, cures=False)
    for _ in range(60):
        await w.runner.tick()
        if w.runner._giving_up:
            break
    w.runner._slot.phase = Phase.ASSUMIDO  # a conta entrou em outro aparelho
    await w.runner.tick()
    w.runner._slot.phase = Phase.JOGANDO
    w.game.stuck, w.game.return_ok = False, True
    await run_until_idle(w)
    assert w.game.fights == ["Colosso Glacial"] * 2 and w.game.hunting == "gate-9"


async def test_the_reload_that_puts_the_hero_back_inside_waits_for_the_fight(make: Any) -> None:
    # Viagem que saiu da cidade (sem volta guardada): a recarga devolve o herói à luta, sem o
    # contador. Sair ali perderia a chave.
    w = make({"Colosso Glacial": 3}, stuck=True, spot_ok=False)
    reloading(w, cures=True)
    while not w.runner._reloaded:
        await w.runner.tick()
    w.game.current, w.game.since, w.game.lost_counter = "Colosso Glacial", w.clock.now, True
    before = w.game.calls.count("leave")
    await w.runner.tick()
    assert w.runner.state.reason == IN_FLIGHT and w.game.calls.count("leave") == before


async def test_the_mine_turn_ends_the_count_too(make: Any) -> None:
    busy: list[str] = []
    w = make({"Colosso Glacial": 5}, hunting="gate-9", stuck=True, return_ok=False,
             runner_opts={"busy_with": lambda: busy[0] if busy else None})  # fmt: skip
    reloading(w, cures=False)
    for _ in range(60):
        await w.runner.tick()
        if w.runner._giving_up:
            break
    w.game.hunting = "gate-9"  # a volta confirmou tarde, e a mina entrou na vez
    busy.append("hora da mina vermelha")
    await w.runner.tick()
    assert not w.runner._giving_up and w.flags.flags.dungeons is True
    busy.clear()
    w.game.stuck, w.game.return_ok = False, True
    await run_until_idle(w)
    assert w.game.keys == {"Colosso Glacial": 0} and w.game.hunting == "gate-9"


async def test_a_dungeon_the_owner_enters_is_not_the_refused_one(make: Any) -> None:
    w = make({"Colosso Glacial": 5}, stuck=True, group=frozenset({"Colmeia Rubra"}))
    reloading(w, cures=True)
    w.runner._slot.viewers = 1
    for _ in range(4):
        await w.runner.tick()
    # Pela tela remota, o dono entra na Colmeia; quando ela acaba, as chaves do Colosso seguem.
    w.game.stuck = False
    w.game.current, w.game.since, w.game.runs_left = "Colmeia Rubra", w.clock.now, 2
    await run_until_idle(w)
    assert w.game.keys == {"Colosso Glacial": 0}
    assert w.runner.state.done["Colosso Glacial"] == 5
    assert not any("alguém saiu" in e for e in events(w))


# --- parar a série no meio (30/12) ----------------------------------------------------------------


async def turned_off(w: World, when: Any) -> None:
    """Desliga a chave quando `when(estado do HUD)` for verdade e roda até a viagem terminar."""
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        if script == dui.STATE_JS and w.flags.flags.dungeons and when(out):
            await w.flags.set(dungeons=False)
        return out

    w.game.evaluate = spy  # type: ignore[method-assign]
    for _ in range(30):
        await w.runner.tick()
        if w.runner.state.state == "caçando":
            return
    raise AssertionError(w.runner.status())


async def test_turning_off_stops_the_series_and_never_clicks_sair(make: Any) -> None:
    # O "Sair" no fim da luta caía junto com a luta seguinte e travava a entrada.
    w = make({"Ogro Tirano": 5}, hunting="op-x")
    await turned_off(w, lambda hud: len(w.game.fights) == 2 and "Voltando" in hud["hud"])
    assert w.game.fights == ["Ogro Tirano"] * 2 and w.game.keys == {"Ogro Tirano": 3}
    assert w.game.calls.count("stop-auto") == 1 and "leave" not in w.game.calls
    assert w.game.hunting == "op-x" and w.game.result == ""


async def test_turning_off_in_town_between_two_fights_starts_no_other(make: Any) -> None:
    w = make({"Ogro Tirano": 5}, hunting="op-x")
    await turned_off(w, lambda hud: hud["inDg"] and not hud["inHunt"])
    assert w.game.fights == ["Ogro Tirano"] and w.game.keys == {"Ogro Tirano": 4}
    assert w.game.hunting == "op-x" and "leave" not in w.game.calls


async def test_turning_off_in_a_fight_of_a_single_key_still_goes_back(make: Any) -> None:
    # Com uma chave só o HUD não tem o contador, e a luta parecia uma caçada: o herói ficava na
    # cidade depois dela.
    w = make({"Ogro Tirano": 1}, hunting="op-x")
    await turned_off(w, lambda hud: len(w.game.fights) == 1 and w.clock.now - w.game.since > 10)
    assert w.game.fights == ["Ogro Tirano"] and w.game.hunting == "op-x"


async def test_turning_off_with_the_portal_open_leaves_it(make: Any) -> None:
    w = make({"Ogro Tirano": 5}, hunting="op-x", portal_on={1}, skip_portal=None)
    await turned_off(w, lambda hud: len(w.game.fights) == 1 and w.clock.now - w.game.since > 38)
    assert w.game.calls.count("leave") == 1 and w.game.keys == {"Ogro Tirano": 4}
    assert w.game.hunting == "op-x"


# --- os achados da revisão da série (30/12) ------------------------------------------------------


@pytest.mark.parametrize("mute", [False, True])
async def test_a_defeat_costs_one_key_even_when_the_game_does_not_tell(
    make: Any, mute: bool
) -> None:
    w = make({"Ogro Tirano": 20}, hunting="op-x", loses_from=2, mute=mute)
    for _ in range(12):
        await w.runner.tick()
        if w.runner.state.state == "caçando":
            break
    assert len(w.game.fights) == 2 and w.game.keys == {"Ogro Tirano": 18}
    assert not w.flags.flags.dungeons and w.game.hunting == "op-x"
    told = "sem vitória, e o jogo não disse por quê" if mute else "o herói perdeu a luta"
    assert sum(told in e and "18 chaves" in e for e in events(w)) == 1


def by_hand(w: World, name: str, total: int) -> None:
    """O dono começou a série pela tela, antes de ligar a chave."""
    w.game.current, w.game.since = name, w.clock.now
    w.game.run, w.game.total = 1, total
    w.game.keys[name] -= 1
    w.game.fights.append(name)


async def test_a_series_the_owner_started_becomes_the_trip_of_the_routine(make: Any) -> None:
    w = make({"Ogro Tirano": 4}, party_hunt="op-grupo")
    by_hand(w, "Ogro Tirano", 4)
    await run_until_idle(w)
    assert w.game.entered == [] and w.runner.state.done == {"Ogro Tirano": 4}
    assert w.game.hunting == "op-grupo"  # acabou a série: volta para o grupo, não fica na cidade
    # Desligada no meio: para a série dele também, e volta.
    w = make({"Ogro Tirano": 10}, party_hunt="op-grupo")
    by_hand(w, "Ogro Tirano", 10)
    await turned_off(w, lambda hud: len(w.game.fights) == 3)
    assert len(w.game.fights) == 3 and w.game.keys == {"Ogro Tirano": 7}
    assert w.game.hunting == "op-grupo"


async def test_the_owner_leaving_his_own_series_is_respected(make: Any) -> None:
    w = make({"Ogro Tirano": 10})
    by_hand(w, "Ogro Tirano", 10)
    w.game.left_by_owner_at = w.clock.now + 100
    await run_until_idle(w)
    assert w.game.entered == [] and not w.flags.flags.dungeons
    assert any("alguém saiu de Ogro Tirano" in e for e in events(w))


async def test_the_hunt_of_the_owner_is_never_taken_for_a_fight(make: Any) -> None:
    # A conta entrou em outro aparelho no meio da série; o dono deixou o herói numa caçada dele.
    w = make({"Ogro Tirano": 5}, hunting="op-x")
    original = w.game.evaluate

    async def taken(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == dui.STATE_JS and len(w.game.fights) == 2:
            await w.flags.set(dungeons=False)
        return await original(script, arg, wait_s)

    w.game.evaluate = taken  # type: ignore[method-assign]
    while w.flags.flags.dungeons:
        await w.runner.tick()
    assert w.runner._fighting
    w.game.current, w.game.hunting = None, "op-do-dono"
    began, calls = w.clock.now, len(w.game.calls)
    await w.runner.tick()
    assert w.game.hunting == "op-do-dono" and w.clock.now - began < 5
    assert "leave-hunt" not in w.game.calls[calls:] and "stop-auto" not in w.game.calls[calls:]
    assert not (w.dir / "hunt-return.json").exists()


async def test_a_screen_error_while_the_fight_ends_keeps_the_way_back(make: Any) -> None:
    w = make({"Ogro Tirano": 5}, hunting="op-x", fight_s=90.0)
    original = w.game.evaluate
    failed: list[bool] = []

    async def glitch(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        if script == dui.STATE_JS and w.game.stopped and not failed:
            failed.append(True)
            raise TimeoutError
        return await original(script, arg, wait_s)

    w.game.evaluate = glitch  # type: ignore[method-assign]
    await turned_off(w, lambda hud: len(w.game.fights) == 2)
    assert failed and w.game.hunting == "op-x" and len(w.game.fights) == 2


@pytest.mark.parametrize("offset", [0.0, 4.0, 10.5, 11.5, 13.0])
async def test_the_name_of_the_series_is_read_even_between_two_fights(
    make: Any, offset: float
) -> None:
    # O painel só marca a masmorra durante a luta: a leitura que cai na cidade espera a próxima.
    w = make({"Ogro Tirano": 12, "Rei da Ruína": 3}, fight_s=11.0, panel_s=6.0)
    by_hand(w, "Ogro Tirano", 12)
    w.game.since -= offset
    w.game.left_by_owner_at = w.clock.now + 150
    await run_until_idle(w)
    assert w.game.entered == [] and "?" not in w.runner.state.done
    assert any("alguém saiu de Ogro Tirano" in e for e in events(w))


async def test_the_next_series_does_not_carry_the_name_of_the_last_one(make: Any) -> None:
    w = make({"Ogro Tirano": 1, "Rei da Ruína": 6}, hunting="op-x")
    await turned_off(w, lambda hud: len(w.game.fights) == 1 and w.clock.now - w.game.since > 10)
    w.game.hunting = None
    by_hand(w, "Rei da Ruína", 6)
    w.game.left_by_owner_at = w.clock.now + 100
    await w.flags.set(dungeons=True)
    await run_until_idle(w)
    assert w.game.fights.count("Rei da Ruína") == 3 and w.game.keys["Rei da Ruína"] == 3
    assert "Rei da Ruína" in w.runner.state.done
    assert any("alguém saiu de Rei da Ruína" in e for e in events(w))


async def test_a_fight_without_the_counter_is_never_left_in_the_middle(make: Any) -> None:
    # O dono parou a série logo no começo da 3ª luta, antes de a rotina ler o número dela.
    w = make({"Ogro Tirano": 6}, fight_s=60.0)
    original = w.game.evaluate

    async def owner(script: str, arg: Any = None, wait_s: float = 30.0) -> Any:
        out = await original(script, arg, wait_s)
        if script == dui.STATE_JS and len(w.game.fights) == 3 and not w.game.stopped:
            w.game.stopped = True
            return await original(script, arg, wait_s)
        return out

    w.game.evaluate = owner  # type: ignore[method-assign]
    await run_until_idle(w)
    assert "leave" not in w.game.calls and w.game.entered == ["Ogro Tirano"]
    assert w.game.keys == {"Ogro Tirano": 3} and not w.flags.flags.dungeons


async def test_the_panel_shows_the_bag_going_down(make: Any) -> None:
    w = make({"Ogro Tirano": 5}, hunting="op-x")
    seen: list[tuple[int, int]] = []

    def look(hud: Any) -> bool:
        if w.game.run and "Voltando" in hud["hud"]:
            seen.append((w.runner.state.keys["Ogro Tirano"], w.game.keys["Ogro Tirano"]))
        return len(w.game.fights) == 4

    await turned_off(w, look)
    assert seen and all(shown == real for shown, real in seen)
    assert "chaves na bolsa" not in w.runner.state.reason  # acabou: o motivo é o da volta


async def test_the_whole_trip_keeps_the_throne_waiting(make: Any) -> None:
    # 01/01: entre duas masmorras, ou com um pedido que estourou, o `active` cai, e o Trono entrava
    # no meio da viagem delas: a volta das masmorras levava o herói sem as peças.
    w = make({"Ogro Tirano": 2})
    assert w.runner.busy_reason() is not None  # a viagem guardada ainda não foi lida
    await w.runner._load_spot()
    assert w.runner.busy_reason() is None
    w.runner._spot = HuntSpot("op-7", "d3", "Arauto")
    assert not w.runner.active and w.runner.busy_reason() == "masmorras gastando chaves"
    # A última luta que acabou sem a rotina ver não prende o Trono para sempre.
    w.runner._spot = None
    w.runner._fighting = True
    assert w.runner.busy_reason() is not None
    await w.flags.set(dungeons=False)
    assert w.runner.busy_reason() is None


async def test_the_hero_taken_while_waiting_for_the_screen(make: Any) -> None:
    busy: list[str] = []
    w = make({"Ogro Tirano": 2}, runner_opts={"busy_with": lambda: busy[0] if busy else None})
    lock = w.runner._ui_lock
    await lock.acquire()
    step = asyncio.ensure_future(w.runner.tick())
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    busy.append("o herói está no Trono da Tormenta")
    lock.release()
    assert await step == 1.0
    assert not w.runner.active and w.runner.busy_reason() is None
