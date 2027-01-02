from __future__ import annotations

import asyncio
import json
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market.feed import MarketFeed
from app.policy import Phase
from app.routines import dungeon_ui as dui
from app.routines import mine_ui as mui
from app.routines.flags import FlagStore
from app.routines.mine import (
    MineRefused,
    MineRunner,
    done_portals,
    due,
    games_text,
    plan,
    tried_portals,
)
from app.state import StateStore

# 08/12/2026 04:00 em Brasília = 07:00 UTC.
FOUR_AM = datetime(2026, 12, 8, 7, 0, tzinfo=UTC).timestamp()


@dataclass
class Clock:
    now: float = FOUR_AM - 3600

    def __call__(self) -> float:
        return self.now


# As casas do resumo do fim do bilhete.
TILES = ["5.485 | Pedrinha da Mina", "3 | Pedra Rubra"]


@dataclass
class FakeSlot:
    viewers: int = 0
    clock: Clock | None = None
    # A conexão caída (19/12): até este instante o keeper está em "Conexão com o jogo em dúvida".
    down_until: float = 0.0
    base: Phase = Phase.JOGANDO

    @property
    def phase(self) -> Phase:
        if self.clock is not None and self.clock.now < self.down_until:
            return Phase.RECONECTANDO
        return self.base

    @phase.setter
    def phase(self, value: Phase) -> None:
        self.base = value


@dataclass
class Game:
    """O jogo de mentira da mina: o bilhete dura `ticket_s` depois da entrada; `downs` são os
    instantes (desde a entrada) em que o herói cai, no máximo uma vez por bilhete."""

    clock: Clock
    hunting: str | None = "op-7"
    party_hunt: str | None = "op-7"
    # Aba do atlas da caçada atual: `hunts` ou `rift` (a Fenda, 17/12).
    spot_tab: str = "hunts"
    return_args: list[dict[str, Any]] = field(default_factory=list)
    # O laço da Fornalha (BOSS_JS) quebrando na página (19/12).
    boss_error: bool = False
    red_tickets: int = 1
    blue_tickets: int = 0
    gold_tickets: int = 0
    # A bag da Praça (17/12): o que cada olhada responde (na ordem; vazia: "folga").
    bag_answers: list[dict[str, Any]] = field(default_factory=list)
    discard_calls: list[tuple[bool, dict[str, Any]]] = field(default_factory=list)
    diamonds: int = 0
    gold_price: int = 10
    # COMPRAR clicado e o Dourado não sobe no painel (19/12, vaga 3): os diamantes saem igual.
    gold_lost: bool = False
    ticket_s: float = 3600.0
    downs: list[float] = field(default_factory=list)
    afk: bool = False
    # Rubras que entram na bag a cada N passos (0 = nunca).
    rubra_every: int = 0
    in_mine: bool = False
    pvp: bool = True  # o bilhete atual é do vermelho
    owner_inside: bool = False
    # A Praça carregando depois do Entrar (CPU apertada): o herói só aparece dentro depois disso.
    enter_delay: float = 0.0
    # Portais cujo Entrar do bilhete do dia o jogo recusa (o bilhete fica na conta).
    refused: tuple[str, ...] = ()
    # Caçada em que o herói aparece quando um bilhete acaba (o jogo ou alguém levou).
    hunt_after_ticket: str | None = None
    entered_at: float = 0.0
    is_down: bool = False
    rare_in_bag: bool = False
    calls: list[str] = field(default_factory=list)
    steps: int = 0
    entry_steps: int = 0  # passos no início do bilhete atual (a bag é de cada bilhete)
    entries: int = 0
    games: dict[str, int] = field(default_factory=dict)  # mini-jogos do bilhete (o laço da página)
    fell_in: int = -1  # o bilhete (contado em `entries`) da última queda
    step_args: list[dict[str, Any]] = field(default_factory=list)
    # A Fornalha (19/12): o que o laço da página diz, por passo do bilhete (vale até o próximo).
    fights: dict[int, dict[str, Any]] = field(default_factory=dict)
    # A conexão caindo no meio do bilhete (19/12, vaga 2): instantes desde a entrada. O jogo tira
    # o herói sem o resumo e guarda o bilhete "em uso" (o tempo parado), que volta pelo Entrar do
    # portal até `back_s` depois; o keeper fica `drop_s` em "Conexão com o jogo em dúvida".
    drops: list[float] = field(default_factory=list)
    drop_s: float = 15.0
    back_s: float = 300.0
    held: dict[str, Any] | None = None
    # A classe da mina sumindo por 3 s sem a conexão cair (a reconexão do cliente), desde a entrada.
    blinks: list[float] = field(default_factory=list)
    slot: FakeSlot | None = None
    over_unseen: bool = False  # o resumo do fim do bilhete na tela
    # O resumo atrasado (02/01, vaga 3): abre tantos segundos depois do fim do bilhete.
    summary_delay: float = 0.0
    shown_at: float = 0.0
    # O que cada Entrar do vermelho responde, na ordem: "" normal; "lido-errado", o jogo aceita e a
    # tela diz que recusou; outro texto, a recusa com esse motivo.
    enter_answers: list[str] = field(default_factory=list)
    return_answers: list[str] = field(default_factory=list)  # recusas da volta, antes do ok
    # Janelas abertas no jogo: (texto, nome da regra que a fecha ou None, sem regra: só pelo Esc).
    modals: list[tuple[str, str | None]] = field(default_factory=list)

    def inside(self) -> bool:
        if self.owner_inside:
            return True
        if self.in_mine and self.clock.now < self.entered_at:
            return False
        if self.in_mine and self.clock.now - self.entered_at >= self.ticket_s:
            self.in_mine = False
            self.over_unseen = True
            self.shown_at = self.entered_at + self.ticket_s + self.summary_delay
            self.calls.append("ticket-over")
            if self.hunt_after_ticket:
                self.hunting = self.hunt_after_ticket
        if self.in_mine and self.drops and self.clock.now - self.entered_at >= self.drops[0]:
            self.drops.pop(0)
            self.in_mine = False
            self.held = {"portal": "red" if self.pvp else "blue",
                         "left": self.ticket_s - (self.clock.now - self.entered_at),
                         "until": self.clock.now + self.back_s}  # fmt: skip
            self.calls.append("drop")
            if self.slot is not None:
                self.slot.down_until = self.clock.now + self.drop_s
            return False
        here = self.clock.now - self.entered_at
        if self.in_mine and any(b <= here < b + 3 for b in self.blinks):
            return False
        if (self.in_mine and self.downs and self.fell_in != self.entries
                and self.clock.now - self.entered_at >= self.downs[0]):  # fmt: skip
            self.downs.pop(0)
            self.is_down, self.fell_in = True, self.entries
        return self.in_mine

    def summary_shows(self, within: float = 0.0) -> bool:
        return self.over_unseen and self.clock.now + within >= self.shown_at

    async def evaluate(self, script: str, arg: Any = None) -> Any:
        raw = await self._answer(script, arg)
        # A entrada e a volta levam uns segundos e fecham o resumo que abrir no meio delas.
        closes = script in (mui.ENTER_JS, dui.GROUP_HUNT_JS, dui.RETURN_HUNT_JS)
        if closes and self.summary_shows(3):
            self.over_unseen = False
            return {**raw, "summary": TILES}
        return raw

    async def _answer(self, script: str, arg: Any = None) -> Any:
        if script == dui.STATE_JS:
            mine = self.inside()
            return {"afk": self.afk, "modals": [t for t, _ in self.modals], "hud": "",
                    "arena": False, "inHunt": self.hunting is not None and not mine, "inDg": False,
                    "inMine": mine}  # fmt: skip
        if script == dui.CLOSE_MODALS_JS:
            closed = [f"fechou {rule}" if rule else f"fechou {text[:40]} (Esc)"
                      for text, rule in self.modals if rule or arg["esc"]]  # fmt: skip
            self.modals = [(t, r) for t, r in self.modals if not (r or arg["esc"])]
            return {"ok": True, "detail": closed}
        if script == dui.HUNT_SPOT_JS:
            self.calls.append("spot")
            return {"ok": True, "op": self.hunting, "dif": "d3", "name": f"Arauto · {self.hunting}",
                    "tab": self.spot_tab}  # fmt: skip
        if script == dui.CLOSE_PANEL_JS:
            return {"ok": True}
        if script == dui.LEAVE_JS:
            if self.in_mine:
                # 19/12: o "Sair" do HUD na mina perde o bilhete; o script nunca confirma.
                self.calls.append("leave-refused")
                return {"ok": False, "why": "na_mina"}
            self.calls.append("leave-hunt")
            self.hunting = None
            return {"ok": True}
        if script == mui.LEAVE_MINE_JS:
            self.calls.append("leave-mine")
            if not self.inside():
                return {"ok": False, "why": "fora_da_mina"}
            self.in_mine = False
            return {"ok": True, "why": "saiu"}
        if script == dui.GROUP_HUNT_JS:
            self.calls.append("group-hunt")
            if self.party_hunt is None:
                return {"ok": False, "why": "sem_botao_do_grupo"}
            self.hunting = self.party_hunt
            return {"ok": True}
        if script == dui.RETURN_HUNT_JS:
            self.calls.append(f"return:{arg['op']}")
            self.return_args.append(dict(arg))
            if self.return_answers:
                return {"ok": False, "why": self.return_answers.pop(0)}
            self.hunting = arg["op"]
            return {"ok": True}
        if script == mui.HOOK_JS:
            self.calls.append(f"hook:{arg['reset']}") if arg["reset"] else None
            return {"ok": True, "veins": 46}
        if script == mui.BOSS_JS:
            if self.boss_error:
                raise PlaywrightError("TypeError: x is undefined")
            return {"ok": True, "why": "posto"}
        if script == mui.STATE_JS:
            mine = self.inside()
            left = max(0, int(self.ticket_s - (self.clock.now - self.entered_at)))
            plate = f"Tempo {left // 60}:{left % 60:02d} | Bag 3/28" if mine else ""
            return {"inMine": mine, "pvp": mine and self.pvp, "afk": self.afk, "modals": [],
                    "plate": plate, "card": "", "down": mine and self.is_down,
                    "over": self.summary_shows()}  # fmt: skip
        if script == mui.ENTER_JS:
            red = arg["portal"] == "red"
            assert arg["maxPrice"] == 10 and arg["buy"] is arg["gold"]
            if self.held is not None and self.clock.now > self.held["until"]:
                self.held = None  # "volte em até {tempo} ou ele se perde"
            if self.held is not None and self.held["portal"] == arg["portal"]:
                # 19/12: o portal com o bilhete em uso só tem o Entrar, que continua o mesmo.
                self.calls.append("resume-" + arg["portal"])
                left, self.held = int(self.held["left"]), None
                self.in_mine, self.pvp = True, red
                self.entered_at = self.clock.now - (self.ticket_s - left)
                text = (f"Bilhete em uso: {left // 3600}:{left % 3600 // 60:02d}:{left % 60:02d} "
                        "Sua conexão caiu: volte em até 4:59 ou ele se perde.")  # fmt: skip
                return {"ok": True, "why": "retomado", "detail": ["Entrar", text, "0"]}
            if arg["resume"]:
                self.calls.append("resume-none")
                return {"ok": False, "why": "sem_bilhete_em_uso", "detail": ["", "", "0"]}
            if self.held is not None and arg["aside"]:
                self.calls.append("held-elsewhere")
                where = "vermelho" if self.held["portal"] == "red" else "azul"
                return {"ok": False, "why": "bilhete_no_outro_portal",
                        "detail": [f"Bilhete {where} guardado: 1:00:00", self.held["portal"],
                                   "0"]}  # fmt: skip
            if arg["gold"]:
                # O dourado (17/12): sem nenhum, compra 1 se o saldo e o teto deixarem.
                self.calls.append("enter-gold-" + arg["portal"])
                # Só os bilhetes do dia das chaves ligadas seguram o dourado (17/12).
                reds = self.red_tickets if "red" in arg["commons"] else 0
                blues = self.blue_tickets if "blue" in arg["commons"] else 0
                if reds > 0 or blues > 0:
                    detail = [str(reds), str(blues), "0"]
                    return {"ok": False, "why": "tem_bilhete_comum", "detail": detail}
                bought = 0
                if self.gold_tickets < 1:
                    money = [str(self.diamonds), str(self.gold_price), "0"]
                    if self.gold_price > arg["maxPrice"]:
                        return {"ok": False, "why": "preco_mudou", "detail": money}
                    if self.diamonds < self.gold_price:
                        return {"ok": False, "why": "sem_diamante", "detail": money}
                    if self.gold_lost:
                        self.diamonds -= self.gold_price
                        self.calls.append("buy-gold")
                        paid = [str(self.diamonds), str(self.gold_price), str(self.gold_price)]
                        return {"ok": False, "why": "compra_falhou", "detail": paid}
                    self.diamonds -= self.gold_price
                    self.gold_tickets += 1
                    bought = self.gold_price
                    self.calls.append("buy-gold")
                left = self.gold_tickets
                self.gold_tickets -= 1
                self.in_mine, self.pvp = True, red
                self.entered_at = self.clock.now + self.enter_delay
                self.entry_steps, self.entries = self.steps, self.entries + 1
                return {"ok": True, "why": "Entrar 1h de mina",
                        "detail": ["Entrar 1h de mina", str(left), str(bought)]}  # fmt: skip
            self.calls.append("enter-red" if red else "enter-blue")
            answer = self.enter_answers.pop(0) if red and self.enter_answers else ""
            if answer not in ("", "lido-errado"):
                return {"ok": False, "why": answer}
            if arg["portal"] in self.refused:
                return {"ok": False, "why": "entrar_desligado"}
            if (self.red_tickets if red else self.blue_tickets) < 1:
                return {"ok": False, "why": "sem_bilhete_" + ("vermelho" if red else "azul")}
            if red:
                self.red_tickets -= 1
            else:
                self.blue_tickets -= 1
            self.in_mine, self.pvp = True, red
            self.entered_at = self.clock.now + self.enter_delay
            self.entry_steps, self.entries = self.steps, self.entries + 1
            if answer:
                return {"ok": False, "why": "confirmacao_inesperada", "detail": ["?", ""]}
            return {"ok": True, "why": "Entrar 400+ · 1h", "detail": ["Entrar 400+ · 1h", "1"]}
        if script == mui.DISCARD_JS:
            self.discard_calls.append((self.pvp, arg))
            if self.bag_answers:
                return self.bag_answers.pop(0)
            return {"ok": True, "why": "folga", "detail": ["0", "3/28"]}
        if script == mui.CLOSE_PANEL_JS:
            return {"ok": True}
        if script == mui.STANCE_JS:
            mode = "hostil" if arg["war"] else "pacifico"
            self.calls.append("modo:" + mode)
            return {"ok": True, "why": mode}
        if script == mui.RISE_JS:
            # 18/12: com pedra rara na bag o jogo não troca de sala; renasce na hora.
            assert arg["swap"] is (self.pvp and not self.rare_in_bag)
            self.calls.append("rise")
            self.is_down = False
            return {"ok": True, "why": "trocou_de_sala" if arg["swap"] else "renasceu",
                    "detail": ["VOCÊ CAIU | DERRUBADO POR | Shikigami"]}  # fmt: skip
        if script == mui.STEP_JS:
            self.step_args.append(arg)
            self.steps += 1
            if not self.inside():
                return {"ok": True, "inMine": False}
            here = self.steps - self.entry_steps
            bag = here // self.rubra_every if self.rubra_every else 0
            self.rare_in_bag = bag > 0
            fight = (
                self.fights[max(k for k in self.fights if k <= here)]
                if any(k <= here for k in self.fights)
                else {}
            )
            return {"ok": True, "inMine": True, "phase": "minerando rubra",
                    "card": "Veio Rubro Grande 0:36 restantes 164 / 245 1 70%",
                    "rares": {"pedra-rubra": self.steps // 600},
                    "bag": {"pedra-rubra": bag, "pedrinha-da-mina": 900},
                    "loads": self.steps // 60, "games": self.games, "fight": fight}  # fmt: skip
        if script == mui.SUMMARY_JS:
            self.calls.append("summary")
            if not self.summary_shows(arg / 1000):
                if self.over_unseen:
                    self.clock.now += arg / 1000  # esperou o prazo todo
                return {"ok": False, "why": "sem_resumo"}
            self.over_unseen = False
            return {"ok": True, "detail": TILES}
        if script == mui.AUTO_ON_JS:
            self.calls.append("auto-on")
            return {"ok": True}
        raise AssertionError("script inesperado")


@dataclass
class World:
    runner: MineRunner
    game: Game
    flags: FlagStore
    store: StateStore
    clock: Clock
    dir: Path


def build(
    tmp_path: Path,
    flags: str = '{"mine": true}',
    account: Callable[[], str] | None = None,
    **game: Any,
) -> World:
    settings = Settings(
        market_emails="mear.mind@gmail.com", market_game_users="Mear", market_mode="live",
        data_dir=tmp_path,
    )  # fmt: skip
    clock = Clock()
    feed = MarketFeed(clock)
    feed.view.hunter = "mear"
    slot = FakeSlot(clock=clock)
    g = Game(clock, slot=slot, **game)
    tmp_path.mkdir(parents=True, exist_ok=True)
    store = StateStore(tmp_path / "state.json")
    (tmp_path / "routines.json").write_text(flags, encoding="utf-8")
    store_flags = FlagStore(tmp_path / "routines.json")
    store_flags.load()

    async def sleep(seconds: float) -> None:
        clock.now += seconds

    runner = MineRunner(settings, g, slot, store, feed, store_flags, asyncio.Lock(),
                        clock=clock, sleep=sleep, day_path=tmp_path / "mine.json",
                        account=account)  # fmt: skip
    return World(runner, g, store_flags, store, clock, tmp_path)


@pytest.fixture
def make(tmp_path: Path) -> Iterator[Any]:
    count = [0]

    def _make(**kwargs: Any) -> World:
        count[0] += 1
        return build(tmp_path / str(count[0]), **kwargs)

    yield _make


def events(w: World) -> list[str]:
    return [e.message for e in w.store.events(100)]


def test_due_only_after_the_hour_inside_the_window_and_once_a_day() -> None:
    assert not due(FOUR_AM - 60, 4, "")
    assert due(FOUR_AM, 4, "")
    assert due(FOUR_AM + 3600, 4, "")
    assert not due(FOUR_AM + 2 * 3600 + 1, 4, "")  # janela de 2 h
    assert not due(FOUR_AM + 60, 4, "2026-12-08")  # já foi hoje
    assert due(FOUR_AM + 60, 4, "2026-12-07")
    # Meia-noite de Brasília = 03:00 UTC.
    assert due(datetime(2026, 12, 9, 3, 5, tzinfo=UTC).timestamp(), 0, "2026-12-08")


async def test_waits_for_the_hour_without_touching_the_hero(make: Any) -> None:
    w = make()
    await w.runner.tick()
    assert w.runner.state.state == "esperando"
    assert "04:00" in w.runner.state.reason
    assert w.game.calls == [] and not w.runner.active


async def test_flag_off_never_touches_the_hero(make: Any) -> None:
    w = make(flags='{"mine": false}')
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.runner.state.state == "parado" and w.game.calls == []


async def run_trip(w: World, ticks: int = 20) -> None:
    """Um tick joga um bilhete até o fim; o próximo entra com o seguinte ou volta."""
    for _ in range(ticks):
        await w.runner.tick()
        if w.runner.state.last_day:
            return
    raise AssertionError(f"não terminou: {w.runner.status()}")


async def test_dawn_trip_plays_every_red_ticket_then_goes_back_to_the_group_hunt(
    make: Any,
) -> None:
    w = make(red_tickets=2, downs=[600.0], rubra_every=400)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    # Saiu da caçada guardando de onde, zerou as contas da viagem e entrou no vermelho, no
    # Pacífico (o padrão, 18/12), sem mexer na Prioridade do AUTO do jogo (o keeper não usa o AUTO).
    assert calls[:6] == ["spot", "leave-hunt", "hook:trip", "hook:ticket", "enter-red",
                         "modo:pacifico"]  # fmt: skip
    # O ciclo da rubra, com lunar e âmbar no intervalo e cristal nas esperas.
    assert w.game.step_args[0] == {"focus": "rubra", "load": 45.0, "speed": 150.0, "slack": 8.0,
                                   "fill": ["lunar", "ambar"], "crystal": True,
                                   "near": [], "boss": False}  # fmt: skip
    # Caiu uma vez na Praça.
    assert calls.count("rise") == 1 and w.runner.state.downs == 1
    # Os dois bilhetes até o fim, cada um com o resumo; o terceiro não existe: volta para o grupo.
    assert calls.count("ticket-over") == 2 and calls.count("summary") == 2
    assert calls.count("enter-red") == 3 and calls.count("modo:pacifico") == 2
    # Sem bilhete novo, o keeper ainda olha se há bilhete em uso (19/12) antes de voltar.
    assert calls[-3:] == ["enter-red", "resume-none", "group-hunt"]
    assert "enter-blue" not in calls
    assert w.game.hunting == "op-7" and not w.runner.active
    saved = json.loads((w.dir / "mine.json").read_text(encoding="utf-8"))
    assert saved["last_day"] == "2026-12-08" and saved["trip_day"] == ""
    trip = saved["last_trip"]
    assert trip["result"] == "ok" and trip["tickets"] == 2 and trip["downs"] == 1
    assert trip["used"] == {"red": 2}
    # A bag de cada bilhete foi para a mochila: 3600 passos / 400 = 9 rubras por bilhete.
    assert trip["kept"] == {"pedra-rubra": 18}
    msgs = events(w)
    assert any("entrei no portal vermelho, bilhete 1" in m for m in msgs)
    assert any("entrei no portal vermelho, bilhete 2" in m for m in msgs)
    # Caído com rubra na bag (o jogo não troca de sala com pedra rara): renasceu na hora.
    assert any("caiu na Praça (1ª vez); renasci" in m and "Shikigami" in m for m in msgs)
    assert any("bilhete 2 acabou" in m for m in msgs)
    assert any("bilhetes acabaram; fim da viagem (2 bilhetes: 2 vermelho" in m for m in msgs)
    # O keeper não mexe na Prioridade do AUTO do jogo (18/12: "não quero mais que utilizemos o auto
    # e a prioridade da mineração, a que o jogo oferece").
    assert not any("Prioridade do AUTO" in m for m in msgs)
    # Mesmo dia: não volta.
    calls_before = len(calls)
    await w.runner.tick()
    assert len(w.game.calls) == calls_before and w.runner.state.state == "esperando"


async def test_market_pauses_and_dungeons_wait_during_the_trip(make: Any) -> None:
    w = make(ticket_s=30.0)
    w.clock.now = FOUR_AM + 60
    seen: list[tuple[str | None, str | None]] = []
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None) -> Any:
        if script == mui.STEP_JS:
            seen.append((w.runner.pause_reason(), w.runner.busy_reason()))
        return await original(script, arg)

    w.game.evaluate = spy
    await w.runner.tick()
    # Entre um bilhete e outro a rotina segue com o herói; só solta na volta para a caçada.
    assert seen and all(p and b for p, b in seen) and w.runner.pause_reason()
    await run_trip(w)
    assert w.runner.pause_reason() is None and w.runner.busy_reason() is None


async def test_no_red_ticket_marks_the_day_and_returns_to_the_hunt(make: Any) -> None:
    w = make(red_tickets=0)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert "enter-red" in w.game.calls and w.game.hunting == "op-7"
    assert w.runner.state.last_day == "2026-12-08"
    assert w.runner.state.last_trip["result"] == (
        "nada para minerar · vermelho: o jogo não tem bilhete"
    )
    assert w.runner.state.last_trip["tickets"] == 0
    assert any("vermelho: o jogo não tem bilhete" in m for m in events(w))
    # O painel mostra o que o jogo disse (0) e não recusa o Minerar agora: o vermelho só a
    # viagem confere; avisa que hoje o jogo mostrou 0.
    day = w.runner.status()["day"]
    red = next(t for t in day["tickets"] if t["key"] == "red")
    assert red["left"] == 0 and red["used"] == 0 and not red["played"]
    assert day["now_blocked"] == "" and "0 bilhete vermelho" in day["now_hint"]


async def test_the_trip_closes_the_shadow_sheet_the_game_opened(make: Any) -> None:
    # 21/12, vaga 4: a ficha de uma sombra, aberta sozinha na caçada, parou a viagem das 6h até o
    # jogador pedir à mão. A ficha tem regra: fecha pelo ✕ e a viagem sai na hora.
    w = make(
        modals=[("✕ Guarda de Vulcan ✎ Cavaleiro de Elite Guerreiro · Físico", "Ficha de sombra")]
    )
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert "Mina: janelas do jogo: fechou Ficha de sombra" in events(w)
    assert "enter-red" in w.game.calls and w.game.modals == []


async def test_a_window_without_rule_waits_while_someone_watches_the_remote_view(
    make: Any,
) -> None:
    w = make(modals=[("CONVITE DO JOGADOR", None)])
    assert w.game.slot is not None
    w.game.slot.viewers = 1
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.runner.state.state == "parado" and "modal aberto" in w.runner.state.reason
    assert "enter-red" not in w.game.calls
    # A tela remota fechou: a janela sai pelo Esc e a viagem segue.
    w.game.slot.viewers = 0
    await w.runner.tick()
    assert "Mina: janelas do jogo: fechou CONVITE DO JOGADOR (Esc)" in events(w)
    assert "enter-red" in w.game.calls


async def test_afk_stops_without_clicking(make: Any) -> None:
    w = make(afk=True)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.runner.state.state == "parado" and "AFK" in w.runner.state.reason
    assert w.game.calls == []


async def test_owner_already_in_the_mine_is_left_alone(make: Any) -> None:
    w = make(owner_inside=True)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.runner.state.state == "esperando" and w.game.calls == []
    assert w.game.steps == 0


async def test_keeper_restart_in_the_middle_follows_its_own_trip(make: Any) -> None:
    w = make(ticket_s=120.0)
    w.clock.now = FOUR_AM + 60
    # Viagem começada antes do reinício (o arquivo do dia diz) e o herói dentro.
    w.game.hunting = None
    w.game.in_mine, w.game.entered_at = True, w.clock.now - 60
    w.game.party_hunt, w.game.red_tickets = None, 0
    (w.dir / "mine.json").write_text(
        json.dumps({"last_day": "", "trip_day": "2026-12-08",
                    "spot": {"op": "op-7", "dif": "d3", "name": "Arauto"},
                    "trip": {"tickets": 1, "kept": {"pedra-rubra": 2}, "downs": 3}}),
        encoding="utf-8",
    )  # fmt: skip
    await run_trip(w)
    # Segue o bilhete em andamento (sem entrar de novo); acabou e não há outro: volta.
    assert w.game.calls.count("enter-red") == 1 and w.game.steps > 0
    assert w.game.calls[:3] == ["modo:pacifico", "ticket-over", "summary"]
    # Sem grupo: volta para a caçada guardada antes do reinício.
    assert w.game.calls[-2:] == ["group-hunt", "return:op-7"]
    # Arquivo de antes de 17/12, sem a aba: a das Caçadas.
    assert w.game.return_args == [{"op": "op-7", "dif": "d3", "tab": "hunts"}]
    trip = w.runner.state.last_trip
    assert trip["tickets"] == 1 and trip["downs"] == 3 and trip["kept"] == {"pedra-rubra": 2}


async def test_turning_the_flag_off_mid_trip_leaves_the_auto_on(make: Any) -> None:
    w = make(red_tickets=2)
    w.clock.now = FOUR_AM + 60
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None) -> Any:
        if script == mui.STEP_JS and w.game.steps == 5:
            await w.flags.set(mine=False)
        return await original(script, arg)

    w.game.evaluate = spy
    await w.runner.tick()
    assert "auto-on" in w.game.calls and not w.runner.active
    assert "AUTO" in w.runner.state.reason
    # Ainda na mina: não mexe.
    before = list(w.game.calls)
    await w.runner.tick()
    assert w.game.calls == before and "AUTO" in w.runner.state.reason
    # O bilhete acabou: fecha o resumo e volta para a caçada, sem o 2º bilhete e sem ficar
    # parado fora da caçada.
    w.clock.now = w.game.entered_at + w.game.ticket_s
    await w.runner.tick()
    assert w.game.calls[-3:] == ["ticket-over", "summary", "group-hunt"]
    assert w.game.calls.count("enter-red") == 1 and w.game.red_tickets == 1
    assert w.game.hunting == "op-7" and not w.runner.active
    assert w.runner.state.last_day == "2026-12-08" and w.runner.state.trip_day == ""
    assert w.runner.state.last_trip["tickets"] == 1


BLUE = '{"mine": false, "mine_blue": true}'


async def test_a_dropped_link_goes_back_to_the_same_ticket_without_spending_another(
    make: Any,
) -> None:
    # 19/12, vaga 2 (Acais): os dois azuis do dia "acabaram" com 98 e 51 min, logo depois de
    # "Conexão com o jogo em dúvida", sem o resumo do jogo. O jogo tinha tirado o herói e guardado o
    # bilhete em uso. Dono: "Se ainda existe tempo na mesma mineração. O keeper precisa reentrar.
    # Sem gastar ticket".
    w = make(flags=BLUE, blue_tickets=2, ticket_s=7200.0, drops=[3000.0])
    w.clock.now = FOUR_AM + 60
    paused: list[bool] = []
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None) -> Any:
        if script == mui.ENTER_JS:
            paused.append(w.runner.pause_reason() is not None)
        return await original(script, arg)

    w.game.evaluate = spy
    await run_trip(w)
    calls = w.game.calls
    # Voltou para o mesmo bilhete e jogou os dois inteiros; o 3º Entrar é o "sem bilhete".
    assert calls.count("drop") == 1 and calls.count("resume-blue") == 1
    assert calls.count("enter-blue") == 3 and w.game.blue_tickets == 0
    assert calls.count("ticket-over") == 2 and "leave-refused" not in calls
    trip = w.runner.state.last_trip
    assert trip["tickets"] == 2 and trip["used"] == {"blue": 2}
    msgs = events(w)
    assert any("saiu da mina no meio do bilhete 1 sem o resumo" in m for m in msgs)
    assert any("voltei para o bilhete 1 no portal azul, sem gastar outro" in m
               and "Bilhete em uso: 1:10:00" in m for m in msgs)  # fmt: skip
    # O 1º bilhete conta o tempo todo, com a queda no meio (120 min de jogo + a volta).
    assert any(m.startswith("Mina: bilhete 1 acabou (121 min)") for m in msgs)
    assert not any("bilhete 1 acabou (50 min)" in m for m in msgs)
    # O mercado ficou pausado o tempo todo da volta.
    assert paused and all(paused)


async def test_a_blink_of_the_mine_class_is_not_the_end_of_the_ticket(make: Any) -> None:
    # A classe da mina some por segundos na reconexão do cliente (sem o jogo tirar o herói): o
    # bilhete segue, sem abrir o portal nem apertar "Sair".
    w = make(flags=BLUE, blue_tickets=1, ticket_s=600.0, blinks=[200.0])
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    assert calls.count("enter-blue") == 2 and calls.count("ticket-over") == 1
    assert "resume-blue" not in calls
    assert "leave-mine" not in calls and "leave-refused" not in calls
    assert calls.count("summary") == 2  # na piscada (sem resumo) e no fim
    assert w.runner.state.last_trip["tickets"] == 1
    assert not any("sem o resumo" in m for m in events(w))


@pytest.mark.parametrize("delay", [12.0, 23.0], ids=["na-espera", "na-entrada-de-volta"])
async def test_a_late_summary_still_ends_the_ticket_with_its_tiles(make: Any, delay: float) -> None:
    # 02/01/2027, vaga 3: o resumo abriu depois dos 8 s de espera; o bilhete "acabou sem o resumo".
    w = make(red_tickets=2, ticket_s=600.0, summary_delay=delay)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.runner.state.last_trip["used"] == {"red": 2} and w.game.red_tickets == 0
    msgs = events(w)
    for n in (1, 2):
        assert any(f"bilhete {n} acabou" in m and "5.485 | Pedrinha da Mina" in m for m in msgs)
    assert not any("acabou sem o resumo" in m or "atrasado" in m for m in msgs)
    # Na tela antes da volta ao bilhete: nem diz que a conexão caiu.
    assert any("sem o resumo do jogo (a conexão caiu?)" in m for m in msgs) is (delay > 20)


async def test_a_summary_that_opens_in_the_next_entry_is_kept_and_every_ticket_is_played(
    make: Any,
) -> None:
    # A janela abre no Entrar do bilhete seguinte (05:01:28 daquele dia): nem recusa, nem perdida.
    w = make(red_tickets=2, ticket_s=600.0, summary_delay=31.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.runner.state.last_trip["used"] == {"red": 2} and w.game.red_tickets == 0
    msgs = events(w)
    for n in (1, 2):
        assert any(f"o resumo do bilhete {n} chegou atrasado: 5.485" in m for m in msgs)
    assert w.game.hunting == "op-7"


async def test_the_old_summary_inside_the_next_ticket_does_not_end_it(make: Any) -> None:
    # O resumo do 1º abre com o herói já no 2º; a classe da mina pisca depois, e o 2º segue.
    w = make(red_tickets=2, ticket_s=600.0, summary_delay=120.0, blinks=[300.0])
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    assert calls.count("ticket-over") == 2 and w.runner.state.last_trip["used"] == {"red": 2}
    msgs = events(w)
    assert sum("o resumo do bilhete 1 chegou atrasado" in m for m in msgs) == 1
    assert any(m.startswith("Mina: bilhete 2 acabou (1") for m in msgs)
    assert calls.index("group-hunt") > calls.index("ticket-over", calls.index("ticket-over") + 1)


async def test_an_entry_read_as_refused_never_leaves_the_hero_in_the_mine(make: Any) -> None:
    # O jogo aceitou o Entrar e a tela disse que não, na última tentativa: a viagem acabava e o
    # keeper ia buscar a caçada com o herói na mina.
    w = make(red_tickets=1, ticket_s=600.0,
             enter_answers=["bilhete_errado", "bilhete_errado", "lido-errado"])  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    assert calls.count("ticket-over") == 1
    assert calls.index("group-hunt") > calls.index("ticket-over")
    assert any("acabou" in m and "5.485 | Pedrinha da Mina" in m for m in events(w))


async def test_old_entry_failures_do_not_drop_the_portal_after_a_ticket(make: Any) -> None:
    # Vaga 3, 02/01: duas falhas antes do 1º bilhete e uma depois dele tiraram o portal da viagem.
    answers = ["bilhete_errado", "lido-errado", "bilhete_errado", ""]
    w = make(red_tickets=2, ticket_s=600.0, enter_answers=answers)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.red_tickets == 0 and w.game.calls.count("ticket-over") == 2


async def test_the_way_back_is_tried_again_when_the_screen_does_not_open(make: Any) -> None:
    # 05:01:58 daquele dia: "sem_cacadas" uma vez e o herói parado fora da caçada por horas.
    w = make(red_tickets=1, ticket_s=600.0, party_hunt=None,
             return_answers=["sem_cacadas", "sem_dock"])  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.calls.count("return:op-7") == 3 and w.game.hunting == "op-7"
    assert any("voltei para a caçada Arauto" in m for m in events(w))
    # O dono levou o herói entre duas tentativas: fica onde ele o pôs.
    w = make(red_tickets=1, ticket_s=600.0, party_hunt=None, return_answers=["sem_cacadas"])
    w.clock.now = FOUR_AM + 60
    original = w.game.evaluate

    async def owner(script: str, arg: Any = None) -> Any:
        raw = await original(script, arg)
        if script == dui.RETURN_HUNT_JS:
            w.game.hunting = "op-do-dono"
        return raw

    w.game.evaluate = owner
    await run_trip(w)
    assert w.game.calls.count("return:op-7") == 1 and w.game.hunting == "op-do-dono"
    # O que não é da tela (a caçada trancada) não se repete; e a tela que nunca abre tem limite.
    for answers, tries in ((["estado_locked"] * 9, 1), (["sem_cacadas"] * 9, 5)):
        w = make(red_tickets=1, ticket_s=600.0, party_hunt=None, return_answers=answers)
        w.clock.now = FOUR_AM + 60
        await run_trip(w)
        assert w.game.calls.count("return:op-7") == tries
        assert any("não voltei para a caçada" in m for m in events(w))


async def test_keeper_restart_while_the_link_was_down_goes_back_to_the_held_ticket(
    make: Any,
) -> None:
    # O keeper reiniciou com o herói fora da mina e o bilhete em uso: o próximo passo não é um
    # bilhete novo (às 14:05 de 19/12 o Entrar leu "sem bilhete azul" com 1 azul na conta: o
    # portal com bilhete em uso não mostra os bilhetes).
    w = make(flags=BLUE, blue_tickets=1, ticket_s=600.0, hunting=None, party_hunt=None)
    w.clock.now = FOUR_AM + 60
    w.game.pvp = False
    w.game.held = {"portal": "blue", "left": 300.0, "until": w.clock.now + 300}
    (w.dir / "mine.json").write_text(
        json.dumps({"last_day": "", "trip_day": "2026-12-08",
                    "spot": {"op": "op-7", "dif": "d3", "name": "Arauto"},
                    "trip": {"tickets": 1, "used": {"blue": 1}, "ticket": "blue",
                             "portal": "blue", "live": True}}),
        encoding="utf-8",
    )  # fmt: skip
    await run_trip(w)
    calls = w.game.calls
    assert calls.index("resume-blue") < calls.index("enter-blue")
    assert calls.count("ticket-over") == 2 and w.game.blue_tickets == 0
    assert w.runner.state.last_trip["used"] == {"blue": 2}


async def test_a_held_ticket_in_the_other_portal_comes_first(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_blue": true}', red_tickets=1, blue_tickets=0,
             ticket_s=600.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    w.game.held = {"portal": "blue", "left": 300.0, "until": w.clock.now + 3600}
    await run_trip(w)
    calls = w.game.calls
    # O vermelho é o 1º da viagem, mas o azul em uso vem antes, sem gastar bilhete.
    assert calls.index("held-elsewhere") < calls.index("resume-blue") < calls.index("enter-red")
    assert w.game.red_tickets == 0 and calls.count("ticket-over") == 2
    assert any("voltei para o bilhete em uso no portal azul, sem gastar outro" in m
               for m in events(w))  # fmt: skip


async def test_a_held_ticket_of_a_switched_off_portal_stays_with_the_game(make: Any) -> None:
    # As chaves são isoladas (17/12): o azul desligado não entra, nem no bilhete em uso.
    w = make(red_tickets=1, ticket_s=600.0)
    w.clock.now = FOUR_AM + 60
    w.game.held = {"portal": "blue", "left": 300.0, "until": w.clock.now + 3600}
    await run_trip(w)
    calls = w.game.calls
    assert "resume-blue" not in calls and calls.count("ticket-over") == 1
    assert w.game.held is not None and w.game.red_tickets == 0
    assert any("bilhete em uso no outro portal: Bilhete azul guardado" in m
               and "chave daquele portal está desligada" in m for m in events(w))  # fmt: skip


async def test_switching_the_ticket_flag_off_with_the_loss_confirmed_leaves_the_mine(
    make: Any,
) -> None:
    # Dono, 19/12: "O keeper nunca sai de uma mineração. Se a flag for desligada durante a
    # mineração. Exigir confirmação no keeper e avisar que vai perder x tempo de mineração".
    w = make(red_tickets=2)
    w.clock.now = FOUR_AM + 60
    asked: list[tuple[str | None, int | None]] = []
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None) -> Any:
        if script == mui.STEP_JS and w.game.steps == 600:
            asked.append((w.runner.live_flag(), w.runner.ticket_left()))
            ask = w.runner.leave_ask()
            asked.append((ask.portal, ask.minutes))
            w.runner.allow_leave()
            await w.flags.set(mine=False)
        return await original(script, arg)

    w.game.evaluate = spy
    await run_trip(w)
    calls = w.game.calls
    # ~10 min jogados de 60: o painel diria "perde 50 min".
    assert asked[0][0] == "mine" and asked[0][1] is not None and 2900 < asked[0][1] < 3100
    assert asked[1] == ("vermelho", 50)
    assert calls.count("leave-mine") == 1 and "auto-on" not in calls
    assert calls.count("enter-red") == 1 and w.game.red_tickets == 1
    assert calls[-1] == "group-hunt" and w.game.hunting == "op-7"
    assert any("desligado no painel, com a confirmação: saí da mina e perdi 50 min" in m
               for m in events(w))  # fmt: skip
    assert w.runner.live_flag() is None


async def test_the_leader_goes_back_to_the_fenda_after_the_mine(make: Any) -> None:
    # 17/12 13:39: a vaga 2 (o líder do grupo, caçando na Fenda) voltou da mina e ficou na cidade
    # com "sem_botao_do_grupo": o líder nunca tem o botão e a Fenda não era lida no atlas.
    w = make(hunting="op-fenda", party_hunt=None, spot_tab="rift", ticket_s=120.0)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    saved = json.loads((w.dir / "mine.json").read_text(encoding="utf-8"))
    assert saved["spot"] == {"op": "op-fenda", "dif": "d3", "name": "Arauto · op-fenda",
                             "tab": "rift"}  # fmt: skip
    await run_trip(w)
    assert w.game.calls[-2:] == ["group-hunt", "return:op-fenda"]
    assert w.game.return_args == [{"op": "op-fenda", "dif": "d3", "tab": "rift"}]
    assert w.game.hunting == "op-fenda" and not w.runner.active
    assert any("voltei para a Fenda Arauto · op-fenda" in m for m in events(w))
    # A volta limpa a caçada guardada, mas a última conhecida fica (19/12).
    saved = json.loads((w.dir / "mine.json").read_text(encoding="utf-8"))
    assert saved["spot"] is None
    assert saved["home"] == {"op": "op-fenda", "dif": "d3", "name": "Arauto · op-fenda",
                             "tab": "rift", "account": ""}  # fmt: skip


def _home_file(w: Any, account: str, home_account: str) -> None:
    (w.dir / "mine.json").write_text(
        json.dumps({"last_day": "", "trip_day": "", "account": account, "spot": None,
                    "home": {"op": "op-7", "dif": "d3", "name": "Arauto · op-7", "tab": "hunts",
                             "account": home_account}}),
        encoding="utf-8",
    )  # fmt: skip


async def test_the_leader_starting_in_town_goes_back_to_the_last_hunt_seen(make: Any) -> None:
    # 19/12, vaga 2: o Acais é o líder do grupo (nunca tem o botão). Uma volta falhou e o herói
    # ficou na cidade; cada viagem seguinte começou ali, sem caçada guardada, e falhou de novo
    # ("sem_botao_do_grupo"), o dia todo. Dono: "pode consertar agora. Antes do deploy".
    w = make(hunting=None, party_hunt=None, ticket_s=120.0)
    _home_file(w, "conta-a", "conta-a")
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    assert "spot" not in calls and "leave-hunt" not in calls  # começou na cidade
    assert calls[-2:] == ["group-hunt", "return:op-7"] and w.game.hunting == "op-7"
    assert any("voltei para a caçada Arauto · op-7 (a última em que o vi; a viagem começou fora "
               "de caçada)" in m for m in events(w))  # fmt: skip


async def test_the_last_hunt_of_another_account_is_not_used(make: Any) -> None:
    w = make(hunting=None, party_hunt=None, ticket_s=120.0)
    _home_file(w, "conta-a", "conta-b")
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.calls[-1] == "group-hunt" and w.game.hunting is None
    # O código cru virou frase, com o que o jogador faz (19/12, vaga 2).
    told = [m for m in events(w) if "não voltei para a caçada" in m]
    assert told and "o líder do grupo nunca tem esse botão" in told[-1]
    assert MineRunner.NO_HOME_HINT in told[-1] and "sem_botao_do_grupo" not in told[-1]
    assert MineRunner.NO_HOME_HINT in w.runner.state.reason


async def test_a_held_gold_ticket_after_a_restart_is_played_without_another(make: Any) -> None:
    # O deploy reinicia o keeper. Com o `mine.json` de antes do `live` (o do keeper de agora), o
    # dourado do dia já contado não tem "próximo bilhete": a viagem acabava com ele em uso.
    w = make(flags='{"mine": false, "mine_gold": true, "mine_gold_count": 1, '
                   '"mine_gold_portal": "red"}', ticket_s=600.0, hunting=None)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    w.game.held = {"portal": "red", "left": 400.0, "until": w.clock.now + 300}
    (w.dir / "mine.json").write_text(
        json.dumps({"last_day": "", "trip_day": "2026-12-08", "spot": None,
                    "trip": {"tickets": 1, "used": {"gold": 1}, "ticket": "gold"}}),
        encoding="utf-8",
    )  # fmt: skip
    await run_trip(w)
    calls = w.game.calls
    assert calls.count("resume-red") == 1 and calls.count("ticket-over") == 1
    assert not any(c.startswith("enter-gold") for c in calls) and w.game.gold_tickets == 0
    assert calls[-2:] == ["resume-none", "group-hunt"] and w.game.hunting == "op-7"
    trip = w.runner.state.last_trip
    assert trip["used"] == {"gold": 1} and trip["tickets"] == 1
    assert any("voltei para o bilhete em uso no portal vermelho, sem gastar outro" in m
               for m in events(w))  # fmt: skip


async def test_a_broken_fornalha_loop_does_not_stop_the_mine(make: Any) -> None:
    # 19/12: o laço da Fornalha entrou no gancho da mina. Ele é opcional (a chave vem desligada):
    # quebrando na página, o bilhete segue igual.
    w = make(boss_error=True, ticket_s=120.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.calls.count("enter-red") == 2 and w.game.steps > 0
    assert w.runner.state.last_trip["tickets"] == 1


async def test_slow_entry_is_still_our_ticket(make: Any) -> None:
    # Com a CPU apertada a Praça demora a carregar: o herói chega depois da espera do Entrar.
    w = make(enter_delay=75.0, ticket_s=120.0)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.game.calls == ["spot", "leave-hunt", "hook:trip", "hook:ticket", "enter-red"]
    assert w.runner.active  # o mercado segue pausado enquanto o herói pode chegar
    w.clock.now += 30
    await run_trip(w)
    calls = w.game.calls
    assert calls.count("modo:pacifico") == 1 and w.game.steps > 0
    assert calls.count("enter-red") == 2  # o 2º não existe: volta
    assert calls[-1] == "group-hunt" and not w.runner.active
    trip = w.runner.state.last_trip
    assert trip["result"] == "ok" and trip["tickets"] == 1
    assert any("entrei no portal vermelho, bilhete 1" in m for m in events(w))


async def test_entry_that_never_lands_gives_up_after_three_clicks(make: Any) -> None:
    # Antes, as falhas zeravam a cada Entrar aceito: clicaria sem fim enquanto houvesse bilhete.
    w = make(enter_delay=1e9, red_tickets=5)
    w.clock.now = FOUR_AM + 60
    for _ in range(3):
        w.clock.now += await w.runner.tick()
    assert w.game.calls.count("enter-red") == 3
    assert w.game.hunting == "op-7" and not w.runner.active
    trip = w.runner.state.last_trip
    assert trip["result"] == (
        "nada para minerar · vermelho: cliquei em Entrar e o herói não entrou"
    )
    assert trip["tickets"] == 0
    # Dia fechado: não entra de novo.
    before = list(w.game.calls)
    await w.runner.tick()
    assert w.game.calls == before


async def test_trip_past_midnight_keeps_its_own_day(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_hour": 23}')
    w.clock.now = datetime(2026, 12, 9, 2, 30, tzinfo=UTC).timestamp()  # 08/12 23:30 em Brasília
    await run_trip(w)
    assert "ticket-over" in w.game.calls
    assert w.runner.state.last_day == "2026-12-08"
    # A das 23 h de 09/12 sai normalmente.
    assert due(datetime(2026, 12, 10, 2, 5, tzinfo=UTC).timestamp(), 23, w.runner.state.last_day)


async def test_hero_in_a_hunt_between_tickets_still_plays_the_next_one(make: Any) -> None:
    w = make(red_tickets=2, ticket_s=120.0, hunt_after_ticket="op-9")
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    # Saiu da caçada no começo, depois de cada bilhete (o último inclusive, para ver se havia
    # outro) e, sem bilhete, voltou para a caçada do grupo.
    assert calls.count("leave-hunt") == 3 and calls.count("modo:pacifico") == 2
    assert calls.count("enter-red") == 3 and calls[-1] == "group-hunt"
    assert w.runner.state.last_trip["tickets"] == 2
    assert w.game.hunting == "op-7"


async def test_dungeons_busy_holds_the_trip(make: Any) -> None:
    w = make()
    w.runner.wait_for(lambda: "masmorras gastando chaves")
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.runner.state.state == "esperando" and w.game.calls == []


async def test_flags_keep_the_hour_and_fall_back_to_four(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    path.write_text('{"mine": true, "mine_hour": 3}', encoding="utf-8")
    flags = FlagStore(path)
    flags.load()
    assert flags.flags.mine and flags.flags.mine_hour == 3
    await flags.set(mine_hour=23)
    assert json.loads(path.read_text(encoding="utf-8"))["mine_hour"] == 23
    await flags.set(mine_hour=99)
    assert flags.flags.mine_hour == 4
    path.write_text('{"mine_hour": "x"}', encoding="utf-8")
    flags.load()
    assert flags.flags.mine_hour == 4 and not flags.flags.mine


async def test_the_hour_claims_the_hero_until_the_tickets_end(make: Any) -> None:
    # Dono, 08/12: "as 4 da manha, vc pausa todas as rotinas e faca somente mineracao, ateh
    # acabar. depois volte as rotinas que ja estavam".
    w = make(red_tickets=2, ticket_s=120.0)
    await w.runner.tick()  # 03:00: lê o arquivo do dia e espera
    assert w.runner.busy_reason() is None
    w.clock.now = FOUR_AM + 60
    assert w.runner.busy_reason() == "hora da mina"
    seen: list[str | None] = []
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None) -> Any:
        if script == mui.STEP_JS:
            seen.append(w.runner.busy_reason())
        return await original(script, arg)

    w.game.evaluate = spy
    await run_trip(w)
    assert seen and all(b == "o herói está na mina" for b in seen)
    # Bilhetes acabados e o herói de volta: as masmorras e o mercado voltam.
    assert w.runner.busy_reason() is None and w.runner.pause_reason() is None


async def test_mine_switched_off_never_claims_the_hero(make: Any) -> None:
    w = make(flags='{"mine": false}')
    await w.runner.tick()
    w.clock.now = FOUR_AM + 60
    assert w.runner.busy_reason() is None


# --- a viagem do dia é de cada conta (10/12) ----------------------------------------------------


async def test_each_game_account_of_the_slot_gets_its_own_trip(make: Any) -> None:
    # 10/12: o Acais minerou às 03:00; a margot, ativa depois na mesma vaga, ficou sem a viagem
    # dela às 07:00 porque o dia feito era da vaga.
    active = ["acais"]
    w = make(red_tickets=2, ticket_s=120.0, account=lambda: active[0])
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.runner.state.last_day == "2026-12-08" and w.game.calls.count("enter-red") == 3
    # Troca para a margot (com os bilhetes dela) dentro da janela: ela faz a viagem dela.
    active[0] = "margot"
    w.game.red_tickets = 2
    w.clock.now += 600
    assert w.runner.state.account == "acais"
    await w.runner.tick()
    assert w.runner.state.account == "margot" and w.game.calls.count("enter-red") == 4
    await run_trip(w)
    assert w.game.calls.count("enter-red") == 6 and w.runner.state.last_trip["tickets"] == 2
    saved = json.loads((w.dir / "mine.json").read_text(encoding="utf-8"))
    assert saved["accounts"]["acais"]["last_day"] == "2026-12-08"
    assert saved["accounts"]["margot"]["last_day"] == "2026-12-08"
    assert saved["account"] == "margot" and saved["last_day"] == "2026-12-08"
    # De volta ao Acais no mesmo dia: a dele já foi.
    active[0] = "acais"
    w.game.red_tickets = 2
    calls = len(w.game.calls)
    await w.runner.tick()
    assert w.runner.state.state == "esperando" and len(w.game.calls) == calls
    assert w.runner.state.last_trip["tickets"] == 2
    # E o arquivo, relido depois de um reinício, guarda as duas.
    again = build(w.dir, account=lambda: "margot")
    again.clock.now = w.clock.now
    await again.runner.tick()
    assert again.runner.state.state == "esperando" and again.game.calls == []


async def test_an_old_day_file_does_not_hold_any_account(make: Any) -> None:
    # O arquivo de antes de 10/12 não diz de qual conta era o dia: não segura nenhuma.
    w = make(red_tickets=1, account=lambda: "margot")
    (w.dir / "mine.json").write_text(
        json.dumps({"last_day": "2026-12-08", "trip_day": "", "last_trip": {"tickets": 3}}),
        encoding="utf-8",
    )
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.calls.count("enter-red") == 2 and w.runner.state.account == "margot"
    # Sem conta (uma só), o arquivo antigo segura o dia, como antes.
    old = make(red_tickets=1)
    (old.dir / "mine.json").write_text(
        json.dumps({"last_day": "2026-12-08", "trip_day": "", "last_trip": {"tickets": 3}}),
        encoding="utf-8",
    )
    old.clock.now = FOUR_AM + 60
    await old.runner.tick()
    assert old.runner.state.state == "esperando" and old.game.calls == []


async def test_switching_account_mid_trip_closes_the_old_account_trip(make: Any) -> None:
    active = ["acais"]
    w = make(red_tickets=2, ticket_s=1800.0, account=lambda: active[0])
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()  # sai da caçada e entra com o 1º bilhete
    assert w.runner.state.trip_day == "2026-12-08" and w.runner.state.tickets == 1
    active[0] = "margot"
    w.game.in_mine = False
    await w.runner.tick()
    saved = json.loads((w.dir / "mine.json").read_text(encoding="utf-8"))
    assert saved["accounts"]["acais"]["last_day"] == "2026-12-08"
    assert saved["accounts"]["acais"]["last_trip"]["result"] == "conta trocada no meio da viagem"
    assert any("a conta da vaga mudou no meio da viagem" in m for m in events(w))
    assert w.runner.state.account == "margot"


def test_plan_follows_the_panel_priority() -> None:
    # Dono, 13/12: "fazer as toogles seguir prioridade por ordem. ex. 1 - cristal bruto 2 - ambar".
    # O padrão: as três raras buscadas (a rubra é o alvo) e o cristal nas esperas.
    assert plan(("rubra", "lunar", "ambar", "cristal")) == ("rubra", ("lunar", "ambar"), (), True)
    # A ordem manda: âmbar em 1º é o alvo; a lunar vai no intervalo.
    assert plan(("ambar", "lunar", "cristal")) == ("ambar", ("lunar",), (), True)
    # Abaixo do cristal, só perto do herói.
    assert plan(("rubra", "cristal", "ambar", "lunar")) == ("rubra", (), ("ambar", "lunar"), True)
    # Cristal em 1º: o AUTO do jogo (as raras de baixo pela prioridade dele).
    assert plan(("cristal", "ambar")) == ("", (), ("ambar",), True)
    assert plan(("cristal",)) == ("", (), (), True)
    # Sem cristal: todas as ligadas buscadas, esperas paradas.
    assert plan(("lunar", "ambar")) == ("lunar", ("ambar",), (), False)


async def test_blue_tickets_come_after_the_red_ones_on_the_same_trip(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_blue": true}', red_tickets=1, blue_tickets=2,
             downs=[600.0, 600.0, 600.0], ticket_s=1800.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    entries = [c for c in calls if c.startswith("enter-")]
    # O vermelho até acabar, depois os azuis até acabar; aí a volta.
    assert entries == ["enter-red", "enter-red", "enter-blue", "enter-blue", "enter-blue"]
    assert calls[-1] == "group-hunt" and calls.count("summary") == 3
    # Hostil só no vermelho; no azul não há sala para trocar (renasce).
    assert calls.count("modo:pacifico") == 1 and calls.count("rise") == 3
    trip = w.runner.state.last_trip
    assert trip["result"] == "ok" and trip["tickets"] == 3
    assert trip["used"] == {"red": 1, "blue": 2}
    msgs = events(w)
    assert any("entrei no portal azul, bilhete 2" in m for m in msgs)
    assert any("caiu na Praça (1ª vez)" in m for m in msgs)
    assert any("caiu no portal azul (3ª vez)" in m for m in msgs)
    assert any("fim da viagem (3 bilhetes: 1 vermelho + 2 azul" in m for m in msgs)


async def test_only_the_blue_portal(make: Any) -> None:
    w = make(flags='{"mine_blue": true}', red_tickets=3, blue_tickets=1, ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert "enter-red" not in w.game.calls and w.game.calls.count("enter-blue") == 2
    assert w.game.red_tickets == 3 and w.runner.state.last_trip["used"] == {"blue": 1}


async def test_no_ticket_anywhere_names_both_portals(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_blue": true}', red_tickets=0)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.runner.state.last_trip["result"] == (
        "nada para minerar · vermelho: o jogo não tem bilhete · azul: o jogo não tem bilhete"
    )
    assert w.game.hunting == "op-7"


async def test_the_priority_drives_the_cycle(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_prio": ["ambar", "lunar"]}', ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    original = w.game.evaluate

    async def spy(script: str, arg: Any = None) -> Any:
        if script == mui.STEP_JS and w.game.steps == 10:
            # Trocou no painel no meio do bilhete: o ciclo acompanha no passo seguinte.
            await w.flags.set(mine_prio=["rubra", "cristal", "lunar"])
        return await original(script, arg)

    w.game.evaluate = spy
    await run_trip(w)
    first, last = w.game.step_args[0], w.game.step_args[-1]
    assert (first["focus"], first["fill"], first["near"], first["crystal"]) == (
        "ambar", ["lunar"], [], False)  # fmt: skip
    assert (last["focus"], last["fill"], last["near"], last["crystal"]) == (
        "rubra", [], ["lunar"], True)  # fmt: skip


async def test_crystal_first_mines_crystal_and_the_rares_nearby(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_prio": ["cristal", "ambar"]}', ticket_s=30.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    arg = w.game.step_args[0]
    assert (arg["focus"], arg["fill"], arg["near"], arg["crystal"]) == ("", [], ["ambar"], True)


async def test_keeper_restart_inside_a_blue_ticket_stays_peaceful(make: Any) -> None:
    w = make(flags='{"mine_blue": true}', ticket_s=120.0, downs=[90.0])
    w.clock.now = FOUR_AM + 60
    w.game.hunting, w.game.party_hunt = None, "op-7"
    w.game.in_mine, w.game.pvp, w.game.entered_at = True, False, w.clock.now - 60
    (w.dir / "mine.json").write_text(
        json.dumps({"last_day": "", "trip_day": "2026-12-08",
                    "trip": {"tickets": 2, "used": {"red": 1, "blue": 1}, "empty": ["red"]}}),
        encoding="utf-8",
    )  # fmt: skip
    await run_trip(w)
    # Nada de Hostil no azul; caído, renasce (sem trocar de sala); o vermelho já estava sem bilhete.
    assert not any(c.startswith("modo:") for c in w.game.calls)
    assert w.game.calls.count("rise") == 1
    assert w.game.calls.count("enter-blue") == 1 and "enter-red" not in w.game.calls
    assert w.runner.state.last_trip["used"] == {"red": 1, "blue": 1}


async def test_flags_keep_the_priority_in_the_given_order(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    path.write_text('{"mine_prio": ["cristal", "xx", "ambar", "cristal"], "mine_blue": true}',
                    encoding="utf-8")  # fmt: skip
    flags = FlagStore(path)
    flags.load()
    assert flags.flags.mine_prio == ("cristal", "ambar") and flags.flags.mine_blue
    await flags.set(mine_prio=["lunar", "rubra"])
    assert flags.flags.mine_prio == ("lunar", "rubra")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mine_prio"] == ["lunar", "rubra"] and "mine_ores" not in saved
    await flags.set(mine_prio=[])
    assert flags.flags.mine_prio == ("rubra", "lunar", "ambar", "cristal")
    path.write_text("{}", encoding="utf-8")
    flags.load()
    assert flags.flags.mine_prio == ("rubra", "lunar", "ambar", "cristal")
    assert not flags.flags.mine_blue


async def test_the_patch_17_ores_become_the_default_order(tmp_path: Path) -> None:
    # `mine_ores` (só quais, sem ordem) gravado com o padrão do patch 17: a rotina segue igual
    # (rubra alvo, lunar e âmbar no intervalo, cristal nas esperas).
    path = tmp_path / "routines.json"
    path.write_text('{"mine": true, "mine_ores": ["cristal", "ambar", "rubra", "lunar"]}',
                    encoding="utf-8")  # fmt: skip
    flags = FlagStore(path)
    flags.load()
    assert flags.flags.mine_prio == ("rubra", "lunar", "ambar", "cristal")
    path.write_text('{"mine_ores": ["ambar", "cristal"]}', encoding="utf-8")
    flags.load()
    assert flags.flags.mine_prio == ("ambar", "cristal")


# --- o azul ligado depois da viagem do dia (dono, 13/12: "libera a mina azul no mesmo dia") -----


async def finish_second_trip(w: World, ticks: int = 20) -> None:
    """Joga a 2ª viagem do mesmo dia até o fim (o `last_day` já vem marcado pela 1ª)."""
    started = False
    for _ in range(ticks):
        await w.runner.tick()
        started = started or bool(w.runner.state.trip_day)
        if started and not w.runner.state.trip_day:
            return
    raise AssertionError(f"não terminou: {w.runner.status()}")


async def test_blue_switched_on_after_the_red_trip_runs_the_same_day(make: Any) -> None:
    w = make(red_tickets=1, blue_tickets=1, ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.runner.state.last_trip["done"] == ["red"]
    assert w.runner.state.reason.endswith("próxima viagem amanhã às 04:00")
    reds = w.game.calls.count("enter-red")
    # 13/12: o dono ligou o azul depois da viagem vermelha das 02h; a viagem dele é na hora marcada,
    # no mesmo dia, sem passar de novo pelo vermelho.
    await w.flags.set(mine_blue=True)
    await finish_second_trip(w)
    assert w.game.calls.count("enter-red") == reds and w.game.calls.count("enter-blue") == 2
    assert w.runner.state.last_day == "2026-12-08"
    assert w.runner.state.last_trip["done"] == ["red", "blue"]
    assert w.runner.state.last_trip["used"] == {"blue": 1}
    assert w.game.calls[-1] == "group-hunt"
    # Os dois feitos: só amanhã, mesmo dentro da janela.
    before = list(w.game.calls)
    await w.runner.tick()
    assert w.game.calls == before
    assert w.runner.state.reason == "próxima viagem amanhã às 04:00"


async def test_a_portal_switched_on_after_the_window_waits_for_tomorrow(make: Any) -> None:
    w = make(red_tickets=1, ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    await w.flags.set(mine_blue=True)
    w.clock.now = FOUR_AM + 3 * 3600  # 07h: a janela das 04h já fechou
    before = list(w.game.calls)
    await w.runner.tick()
    assert w.game.calls == before and w.runner.state.reason == "próxima viagem amanhã às 04:00"


def write_day(w: World, last_trip: dict[str, Any]) -> None:
    (w.dir / "mine.json").write_text(
        json.dumps({"last_day": "2026-12-08", "trip_day": "", "last_trip": last_trip}),
        encoding="utf-8",
    )


async def test_a_day_saved_before_the_portals_counts_as_red_only(make: Any) -> None:
    # A viagem da vaga 1 em 13/12 (02h, código de antes do patch 17): sem `used` nem `portals`.
    blue = make(flags='{"mine": true, "mine_blue": true}', blue_tickets=1, ticket_s=60.0)
    write_day(blue, {"result": "ok", "tickets": 3})
    blue.clock.now = FOUR_AM + 60
    await finish_second_trip(blue)
    assert "enter-red" not in blue.game.calls and blue.game.calls.count("enter-blue") == 2
    # Com o patch 17 (`used`): os portais com bilhete.
    red_used = make(flags='{"mine_blue": true}', blue_tickets=1, ticket_s=60.0)
    write_day(red_used, {"result": "ok", "tickets": 3, "used": {"red": 3}})
    red_used.clock.now = FOUR_AM + 60
    await finish_second_trip(red_used)
    assert red_used.game.calls.count("enter-blue") == 2
    # O dia sem bilhete gravado antes do `tried` não diz a hora: não segura nenhuma (a vaga 2 em
    # 14/12, sem bilhete à 01h, com `portals` dos dois).
    empty = make(flags='{"mine": true, "mine_blue": true}', blue_tickets=1, ticket_s=60.0)
    why = "sem bilhete vermelho; não entrei no portal azul (entrar_desligado)"
    write_day(empty, {"result": why, "tickets": 0, "used": {}, "portals": ["red", "blue"]})
    empty.clock.now = FOUR_AM + 60
    await finish_second_trip(empty)
    assert empty.game.calls.count("enter-red") == 2 and empty.game.calls.count("enter-blue") == 2


def test_done_portals_reads_every_day_format() -> None:
    assert done_portals({"done": ["blue"], "used": {"red": 1}}) == ("blue",)
    assert done_portals({"used": {"red": 2, "blue": 0}}) == ("red",)
    # O `portals` de 13/12 misturava os sem bilhete: vale o `used`.
    assert done_portals({"used": {}, "portals": ["red", "blue"]}) == ()
    assert done_portals({"tickets": 3}) == ("red",)
    assert done_portals({"tickets": 0}) == ()
    assert tried_portals({"tried": {"red": 16, "blue": "x", "xx": 4}}) == {"red": 16}
    # O dourado (17/12) conta como um bilhete a mais do dia.
    assert done_portals({"done": ["red", "gold"]}) == ("red", "gold")
    assert tried_portals({"tried": {"gold": 4}}) == {"gold": 4}
    assert tried_portals({"portals": ["red"]}) == {}


# --- dia sem bilhete (14/12, vaga 2: "a mineração fica pra sempre 'próxima amanhã'") -------------


async def test_no_ticket_holds_only_that_hour_and_a_new_hour_tries_again(make: Any) -> None:
    w = make(red_tickets=0, ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.runner.state.last_trip["tried"] == {"red": 4}
    assert w.runner.state.last_trip["done"] == []
    # Na mesma hora não tenta de novo (sair da caçada a cada volta), e o painel diz o porquê.
    before = list(w.game.calls)
    for _ in range(3):
        w.clock.now += 600
        await w.runner.tick()
    assert w.game.calls == before
    assert w.runner.state.reason == (
        "sem bilhete no portal vermelho às 04:00; próxima viagem amanhã às 04:00, ou Minerar agora"
    )
    # O jogador pegou bilhete e mudou a hora para as 06h: a viagem sai hoje.
    w.game.red_tickets = 1
    await w.flags.set(mine_hour=6)
    w.clock.now = FOUR_AM + 5400  # 05:30
    await w.runner.tick()
    assert w.runner.state.reason == "próxima viagem às 06:00"
    w.clock.now = FOUR_AM + 2 * 3600 + 60
    await finish_second_trip(w)
    assert w.game.calls.count("enter-red") == 3
    trip = w.runner.state.last_trip
    assert trip["used"] == {"red": 1} and trip["done"] == ["red"] and trip["tried"] == {}
    assert w.runner.state.last_day == "2026-12-08"


async def test_tickets_played_still_close_the_day_at_any_hour(make: Any) -> None:
    w = make(red_tickets=1, ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    await w.flags.set(mine_hour=6)
    w.clock.now = FOUR_AM + 2 * 3600 + 60
    before = list(w.game.calls)
    await w.runner.tick()
    assert w.game.calls == before
    assert w.runner.state.reason == "próxima viagem amanhã às 06:00"


async def test_a_portal_without_ticket_keeps_its_hour_while_the_other_is_done(make: Any) -> None:
    # Vermelho jogado e azul sem bilhete às 04h: mudar a hora só traz o azul de volta.
    w = make(flags='{"mine": true, "mine_blue": true}', red_tickets=1, blue_tickets=0,
             ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    trip = w.runner.state.last_trip
    assert trip["done"] == ["red"] and trip["tried"] == {"blue": 4}
    w.game.blue_tickets = 1
    await w.flags.set(mine_hour=6)
    w.clock.now = FOUR_AM + 2 * 3600 + 60
    reds = w.game.calls.count("enter-red")
    await finish_second_trip(w)
    assert w.game.calls.count("enter-red") == reds and w.game.calls.count("enter-blue") == 3
    assert w.runner.state.last_trip["done"] == ["red", "blue"]
    assert w.runner.state.last_trip["tried"] == {}


# --- Minerar agora (dono, 14/12: "coloca uma opção no dropdown de 'minerar agora'") ------------

TWO_AM = FOUR_AM - 2 * 3600  # fora da janela das 04h


async def test_mine_now_runs_out_of_the_hour_and_only_once(make: Any) -> None:
    w = make(red_tickets=1, ticket_s=60.0)
    w.clock.now = TWO_AM
    await w.runner.tick()
    assert w.game.calls == [] and w.runner.state.reason == "próxima viagem às 04:00"
    await w.runner.request_now()
    # As masmorras terminam a que está no meio e esperam, como na hora marcada.
    assert w.runner.busy_reason() == "mina pedida agora no painel"
    await run_trip(w)
    assert w.game.calls.count("enter-red") == 2 and w.game.calls[-1] == "group-hunt"
    assert w.runner.state.last_trip["done"] == ["red"]
    assert any("viagem pedida agora no painel" in m for m in events(w))
    # O pedido foi gasto, e a hora marcada do mesmo dia não repete o vermelho jogado.
    assert w.runner.busy_reason() is None
    before = list(w.game.calls)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.game.calls == before


async def test_mine_now_plays_a_new_ticket_after_the_day_was_done(make: Any) -> None:
    w = make(red_tickets=1, ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    w.game.red_tickets = 1  # bilhete novo depois da viagem do dia
    w.clock.now = FOUR_AM + 3 * 3600
    await w.runner.request_now()
    await finish_second_trip(w)
    assert w.game.calls.count("enter-red") == 4
    assert w.runner.state.last_trip["used"] == {"red": 1}
    assert w.runner.state.last_trip["done"] == ["red"]


async def test_mine_now_without_a_ticket_goes_back_and_does_not_loop(make: Any) -> None:
    w = make(red_tickets=0)
    w.clock.now = TWO_AM
    await w.runner.request_now()
    await run_trip(w)
    assert w.game.calls[-1] == "group-hunt"
    # Fica como tentado na hora marcada: nem o tick seguinte nem a janela das 04h repetem.
    assert w.runner.state.last_trip["tried"] == {"red": 4}
    before = list(w.game.calls)
    for _ in range(3):
        w.clock.now += 600
        await w.runner.tick()
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()
    assert w.game.calls == before
    assert w.runner.state.reason.endswith("ou Minerar agora")


async def test_mine_now_is_refused_with_the_reason(make: Any) -> None:
    off = make(flags='{"mine": false}')
    with pytest.raises(MineRefused) as flag:
        await off.runner.request_now()
    assert flag.value.reason == "mina desligada no painel"
    away = make()
    away.runner._slot.phase = Phase.ASSUMIDO
    with pytest.raises(MineRefused) as gone:
        await away.runner.request_now()
    assert gone.value.reason == "keeper não está jogando (assumido)"
    w = make(red_tickets=2, ticket_s=1800.0)
    w.clock.now = FOUR_AM + 60
    await w.runner.tick()  # sai da caçada e entra com o 1º bilhete
    with pytest.raises(MineRefused) as running:
        await w.runner.request_now()
    assert running.value.reason == "a mina já está rodando"
    assert not any("viagem pedida agora" in m for m in events(off) + events(away) + events(w))


async def test_mine_now_waits_for_the_dungeon_then_expires(make: Any) -> None:
    w = make(red_tickets=1)
    busy: list[str | None] = ["masmorra no meio"]
    w.runner.wait_for(lambda: busy[0])
    w.clock.now = TWO_AM
    await w.runner.request_now()
    await w.runner.tick()
    assert w.game.calls == [] and w.runner.state.reason == "masmorra no meio; a mina espera"
    # 30 min sem poder sair: o pedido caduca e a mina volta a esperar a hora marcada.
    w.clock.now += 31 * 60
    busy[0] = None
    await w.runner.tick()
    assert w.game.calls == [] and w.runner.state.reason == "próxima viagem às 04:00"


async def test_mine_now_survives_a_keeper_restart(make: Any) -> None:
    w = make(red_tickets=1, ticket_s=60.0)
    w.clock.now = TWO_AM
    await w.runner.request_now()
    saved = json.loads((w.dir / "mine.json").read_text(encoding="utf-8"))
    assert saved["now_until"] == TWO_AM + 30 * 60
    again = build(w.dir, red_tickets=1, ticket_s=60.0)
    again.clock.now = TWO_AM + 60
    await again.runner.tick()
    assert "enter-red" in again.game.calls


async def test_mine_now_wakes_the_runner_before_the_next_tick(make: Any) -> None:
    w = make()
    w.runner._sleep = asyncio.sleep
    rest = asyncio.create_task(w.runner._rest(30.0))
    await asyncio.sleep(0.01)
    assert not rest.done()
    w.runner._wake.set()
    await asyncio.wait_for(rest, 1.0)


# --- bilhete dourado (17/12) ------------------------------------------------------------------
# Dono: "a toogle vai entrar em qualquer mineracao com ticket dourado ligado. caso a conta nao tenha
# ticket dourado, fica entendido que precisa comprar. custa 10 diamante. só não vai comprar se não
# tiver diamante disponivel" e "o keeper deve primeiro consumir as viagens free. e depois usar
# dourado. mas o usuario decide se vai usar e quantos vai usar".


async def test_gold_tickets_come_after_the_daily_ones_and_buy_when_missing(make: Any) -> None:
    w = make(flags='{"mine_blue": true, "mine_gold": true, "mine_gold_count": 2}',
             red_tickets=0, blue_tickets=1, gold_tickets=1, diamonds=12,
             ticket_s=600.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    entries = [c for c in w.game.calls if c.startswith(("enter-", "buy-"))]
    # O azul do dia primeiro; os dourados (no azul, o padrão) depois: o da bolsa e 1 comprado.
    assert entries == ["enter-blue", "enter-blue", "enter-gold-blue", "enter-gold-blue",
                       "buy-gold"]  # fmt: skip
    assert w.game.diamonds == 2 and w.game.gold_tickets == 0
    trip = w.runner.state.last_trip
    assert trip["used"] == {"blue": 1, "gold": 2} and trip["done"] == ["blue", "gold"]
    msgs = events(w)
    assert "Mina: comprei 1 bilhete dourado por 10 diamantes" in msgs
    assert any("entrei no portal azul, dourado 2" in m for m in msgs)
    assert any("fim da viagem (3 bilhetes: 1 azul + 2 dourado" in m for m in msgs)
    assert w.game.hunting == "op-7"


async def test_gold_without_diamonds_is_skipped(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_gold": true}', red_tickets=1, diamonds=9, ticket_s=60.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert "buy-gold" not in w.game.calls and w.game.diamonds == 9
    assert "Mina: sem diamante para o dourado (9 diamantes; custa 10)" in events(w)
    trip = w.runner.state.last_trip
    assert trip["used"] == {"red": 1} and trip["tried"] == {"gold": 4}
    assert w.game.hunting == "op-7"


async def test_a_gold_bought_that_does_not_show_is_not_bought_again(make: Any) -> None:
    # 19/12, vaga 3: "comprei 1 bilhete dourado por 10 diamantes" + compra_falhou três vezes, uma
    # compra por tentativa.
    w = make(flags='{"mine_gold": true}', red_tickets=0, diamonds=50, gold_lost=True,
             ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.calls.count("buy-gold") == 1 and w.game.diamonds == 40
    assert "Mina: comprei 1 bilhete dourado por 10 diamantes" in events(w)
    assert ("Mina: comprei o dourado e ele não apareceu no painel; não compro outro nesta "
            "viagem") in events(w)  # fmt: skip


async def test_gold_price_above_ten_is_not_bought(make: Any) -> None:
    w = make(flags='{"mine_gold": true}', red_tickets=0, diamonds=500, gold_price=50,
             ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert "buy-gold" not in w.game.calls and w.game.diamonds == 500
    trip = w.runner.state.last_trip
    assert trip["result"] == (
        "nada para minerar · dourado: o dourado subiu de preço (500 diamantes; custa 50)"
    )


async def test_gold_in_the_red_portal_sets_the_mode(make: Any) -> None:
    w = make(flags='{"mine_gold": true, "mine_gold_portal": "red"}', red_tickets=0,
             gold_tickets=1, ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.calls
    assert "enter-gold-red" in calls and "enter-red" not in calls and "enter-blue" not in calls
    assert calls.count("modo:pacifico") == 1 and "buy-gold" not in calls
    assert w.runner.state.last_trip["used"] == {"gold": 1}


async def test_switches_are_isolated_red_then_gold_with_blue_tickets_left(make: Any) -> None:
    # Dono, 17/12: "se eu ligar soh vermelho e 5 dourados por exemplo, ele vai fazer os comuns
    # do vermelho e depois dourado no vermelho. os tickets azuis só com a toogle do azul ligado".
    w = make(flags='{"mine": true, "mine_gold": true, "mine_gold_count": 5, '
             '"mine_gold_portal": "red"}', red_tickets=2, blue_tickets=2, gold_tickets=0,
             diamonds=50, ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w, ticks=40)
    entries = [c for c in w.game.calls if c.startswith(("enter-", "buy-"))]
    assert entries == ["enter-red"] * 3 + ["enter-gold-red", "buy-gold"] * 5
    assert w.game.blue_tickets == 2 and w.game.diamonds == 0
    trip = w.runner.state.last_trip
    assert trip["used"] == {"red": 2, "gold": 5} and trip["gold_day"] == 5
    assert w.game.hunting == "op-7"


async def test_only_blue_and_gold_ignores_the_red_tickets(make: Any) -> None:
    # O mesmo do outro lado ("isso vale pro vermelho tbm"): a Mina vermelha desligada não segura
    # o dourado no vermelho, nem gasta os vermelhos.
    w = make(flags='{"mine_blue": true, "mine_gold": true, "mine_gold_portal": "red"}',
             red_tickets=2, blue_tickets=1, gold_tickets=1, ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    entries = [c for c in w.game.calls if c.startswith(("enter-", "buy-"))]
    assert entries == ["enter-blue", "enter-blue", "enter-gold-red"]
    assert w.game.red_tickets == 2 and w.game.gold_tickets == 0
    assert w.runner.state.last_trip["used"] == {"blue": 1, "gold": 1}


async def test_gold_waits_for_a_daily_ticket_of_a_switched_on_portal(make: Any) -> None:
    # Dono, 17/12: "enquanto houver tickets comuns, o keeper nao consome nem compra dourado".
    # A Mina vermelha ligada e o Entrar recusado 3 vezes: os 2 vermelhos seguram o dourado.
    w = make(flags='{"mine": true, "mine_gold": true}', red_tickets=2, gold_tickets=0,
             diamonds=50, refused=("red",), ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert "buy-gold" not in w.game.calls and w.game.diamonds == 50
    assert w.game.red_tickets == 2 and w.game.gold_tickets == 0
    trip = w.runner.state.last_trip
    assert trip["used"] == {} and "gold_day" not in trip
    assert "Mina: dourado guardado: ainda há bilhete do dia (vermelho 2)" in events(w)


async def test_mine_now_keeps_the_daily_gold_limit(make: Any) -> None:
    # Dono, 17/12: "ele mesmo define o limite": o "Minerar agora" usa só o que falta do dia.
    w = make(flags='{"mine_gold": true, "mine_gold_count": 2}', red_tickets=0,
             gold_tickets=1, diamonds=0, ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    # O da bolsa entrou; o 2º não tinha diamante para comprar.
    assert w.game.calls.count("enter-gold-blue") == 2 and "buy-gold" not in w.game.calls
    assert w.runner.state.last_trip["gold_day"] == 1
    w.game.diamonds = 50
    w.clock.now = FOUR_AM + 3 * 3600
    await w.runner.request_now()
    await finish_second_trip(w)
    assert w.game.calls.count("buy-gold") == 1 and w.game.diamonds == 40
    assert w.runner.state.last_trip["used"] == {"gold": 1}
    assert w.runner.state.last_trip["gold_day"] == 2
    # Os contadores do dia somam as duas viagens (o `used` é só da última).
    assert w.runner.state.last_trip["day_used"] == {"gold": 2}
    gold = next(t for t in w.runner.status()["day"]["tickets"] if t["key"] == "gold")
    assert (gold["used"], gold["limit"]) == (2, 2) and "limite do dia no painel" in gold["note"]
    # O limite do dia acabou e só o dourado está ligado: o "Minerar agora" é recusado na hora,
    # com o motivo (19/12, vaga 2: 7 cliques que acabavam em 5 s com "sem bilhete").
    entered = w.game.calls.count("enter-gold-blue")
    w.clock.now = FOUR_AM + 5 * 3600
    assert "dourado de hoje já foi (2 de 2" in w.runner.status()["day"]["now_blocked"]
    with pytest.raises(MineRefused) as refused:
        await w.runner.request_now()
    assert "dourado de hoje já foi (2 de 2 no painel)" in refused.value.reason
    await w.runner.tick()
    assert w.game.calls.count("enter-gold-blue") == entered and w.game.diamonds == 40
    assert w.runner.state.last_trip["gold_day"] == 2


async def test_trip_with_nothing_left_names_the_panel_gold_limit(make: Any) -> None:
    # 19/12, vaga 2: o vermelho ligado de novo depois do dia feito, e o dourado no limite do
    # painel: a viagem diz os dois motivos, não "sem bilhete vermelho".
    w = make(flags='{"mine": true, "mine_gold": true}', red_tickets=0, gold_tickets=1,
             ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    w.runner.state.last_day = "2026-12-08"
    w.runner.state.last_trip = {"result": "ok", "done": ["red", "gold"], "gold_day": 1,
                                "day_used": {"red": 3, "gold": 1}}  # fmt: skip
    w.runner._loaded = True
    day = w.runner.status()["day"]
    red = next(t for t in day["tickets"] if t["key"] == "red")
    assert red["used"] == 3 and red["played"] and "já jogado hoje" in red["note"]
    await w.runner.request_now()
    await w.runner.tick()  # sem bilhete nenhum, a viagem começa e acaba no mesmo passo
    assert w.runner.state.last_trip["result"] == (
        "nada para minerar · vermelho: o jogo não tem bilhete · dourado: limite do painel, 1 de "
        "1 hoje"
    )
    assert w.game.calls.count("enter-gold-blue") == 0
    assert w.runner.state.last_trip["day_used"] == {"red": 3, "gold": 1}


async def test_gold_off_never_touches_the_gold_ticket(make: Any) -> None:
    w = make(flags='{"mine_blue": true}', blue_tickets=1, gold_tickets=3, diamonds=50,
             ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert not any(c.startswith(("enter-gold", "buy-")) for c in w.game.calls)
    assert w.game.gold_tickets == 3 and w.game.diamonds == 50


async def test_flags_keep_the_gold_settings(tmp_path: Path) -> None:
    path = tmp_path / "routines.json"
    path.write_text('{"mine_gold": true, "mine_gold_count": 99, "mine_gold_portal": "x"}',
                    encoding="utf-8")  # fmt: skip
    flags = FlagStore(path)
    flags.load()
    assert flags.flags.mine_gold and flags.flags.mine_gold_count == 1
    assert flags.flags.mine_gold_portal == "blue"
    await flags.set(mine_gold_count=3, mine_gold_portal="red")
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["mine_gold_count"] == 3 and saved["mine_gold_portal"] == "red"


# --- bag cheia no vermelho (17/12) -------------------------------------------------------------
# Dono: "sempre que a bag no portal vermelho encher ... o keeper precisa desprezar as pedrinhas
# comuns, para caber mais pedra rara" e "desprezo somente no portal vermelho (ticket dourado ou
# comum, mas somente no vermelho)".


async def test_red_bag_throws_pedrinhas_away_when_almost_full(make: Any) -> None:
    w = make(flags='{"mine": true}', ticket_s=60.0)
    w.game.bag_answers = [
        {"ok": True, "why": "jogou", "detail": ["630", "27/28", "25/28"]},
        {"ok": True, "why": "folga", "detail": ["0", "25/28"]},
        {"ok": True, "why": "jogou", "detail": ["310", "26/28", "24/28"]},
    ]
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    calls = w.game.discard_calls
    assert calls and all(pvp for pvp, _ in calls)
    assert calls[0][1] == {"below": 2, "keep": 4, "margin": 30}
    assert w.runner.state.last_trip["dropped"] == 940
    msgs = events(w)
    # Um aviso no primeiro descarte do bilhete; o total no fim do bilhete e da viagem.
    assert sum("joguei fora" in m for m in msgs) == 1
    assert "Mina: bag quase cheia na Praça (27/28): joguei fora 630 pedrinhas (25/28)" in msgs
    assert any("bilhete 1 acabou" in m and "940 pedrinhas jogadas fora" in m for m in msgs)
    assert any("fim da viagem" in m and "940 pedrinhas jogadas fora" in m for m in msgs)


async def test_blue_bag_is_never_touched(make: Any) -> None:
    w = make(flags='{"mine_blue": true, "mine_gold": true}', red_tickets=0, blue_tickets=1,
             gold_tickets=1, ticket_s=60.0)  # fmt: skip
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.calls.count("enter-gold-blue") == 1 and w.game.discard_calls == []


async def test_gold_ticket_in_the_red_portal_also_throws_pedrinhas(make: Any) -> None:
    w = make(flags='{"mine_gold": true, "mine_gold_portal": "red"}', red_tickets=0,
             gold_tickets=1, ticket_s=30.0)  # fmt: skip
    w.game.bag_answers = [{"ok": True, "why": "jogou", "detail": ["300", "26/28", "25/28"]}]
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.discard_calls and w.runner.state.last_trip["dropped"] == 300


async def test_a_failed_throw_is_reported_once(make: Any) -> None:
    w = make(flags='{"mine": true}', ticket_s=30.0)
    w.game.bag_answers = [{"ok": False, "why": "sem_pergunta", "detail": ["0", "27/28"]}] * 4
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    msgs = events(w)
    told = "não joguei pedrinha fora: a pergunta de quantas jogar fora não apareceu"
    assert sum(told in m for m in msgs) == 1
    assert w.runner.state.last_trip["dropped"] == 0


# --- modo na Praça e mini-jogos (18/12) -----------------------------------------------------------
# Dono: "não quero mais entrar hostil, vamos sempre pacífico. ou coloque toogle pra isso tbm" e os
# mini-jogos do veio ("uma bola aparece se fechando ... um bônus vai se acumulando").


async def test_the_hostile_switch_sets_hostil_in_the_red_portal(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_hostile": true}', ticket_s=30.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    assert w.game.calls.count("modo:hostil") == 1 and "modo:pacifico" not in w.game.calls


async def test_the_mini_games_of_each_ticket_go_in_the_events(make: Any) -> None:
    w = make(flags='{"mine": true}', red_tickets=2, ticket_s=30.0)
    w.game.games = {"crack": 40, "rachar": 9, "perfect": 38, "bursts": 4, "broke": 2, "ore": 6}
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    msgs = events(w)
    line = ("mini-jogos: 40 bolinhas (38 perfeitas, 4 combos cheios), 2 sequências quebradas "
            "(+6 pedras)")  # fmt: skip
    assert sum(line in m and "acabou" in m for m in msgs) == 2
    trip = w.runner.state.last_trip
    assert trip["games"]["crack"] == 80 and trip["games"]["ore"] == 12
    assert any("fim da viagem" in m and "80 bolinhas" in m for m in msgs)


# --- a Fornalha Viva (19/12) ----------------------------------------------------------------------
# Dono: "quando o banner dela aparecer, vamos segui-la e vc vai aprender a desviar, mata-la sem
# morrer". A luta é do laço da página; a rotina passa a chave, abre a bag e conta nos eventos.


async def test_the_fornalha_switch_goes_to_the_step_only_in_the_red_portal(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_blue": true, "mine_boss": true}', ticket_s=30.0)
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    reds = [a["boss"] for a in w.game.step_args if a.get("boss")]
    assert reds and all(a["boss"] is False for a in w.game.step_args[len(reds) :])
    off = make(flags='{"mine": true}', ticket_s=30.0)
    off.clock.now = FOUR_AM + 60
    await run_trip(off)
    assert off.game.step_args and not any(a["boss"] for a in off.game.step_args)


async def test_a_fornalha_fight_goes_in_the_events_and_keeps_room_in_the_bag(make: Any) -> None:
    w = make(flags='{"mine": true, "mine_boss": true}', ticket_s=60.0)
    stats = {"fights": 2, "kills": 1, "dodges": 50, "rolls": 9, "kites": 2, "hits": 3, "bags": 2}
    base: dict[str, Any] = {"on": True, "stats": stats}
    awake = {**base, "fight": True, "awake": True, "hp": 0.5,
             "stats": {**stats, "fights": 3, "dodges": 60}}  # fmt: skip
    fallen = {**stats, "fights": 3, "kills": 2, "dodges": 162, "rolls": 52, "kites": 8, "hits": 11}
    fell = {**base, "collecting": True, "killMs": 360000, "stats": fallen}
    done = {**base, "stats": {**fallen, "bags": 5}}
    w.game.fights = {0: base, 3: awake, 12: fell, 15: done}
    w.clock.now = FOUR_AM + 60
    await run_trip(w)
    msgs = events(w)
    assert any("a Fornalha Viva acordou" in m for m in msgs)
    assert any("a Fornalha Viva caiu (6.0 min de luta; 102 desvios, 43 rolamentos, 6 afastadas, "
               "8 golpes levados); pegando os sacos" in m for m in msgs)  # fmt: skip
    assert any("sacos da Fornalha: 3 pegos" in m for m in msgs)
    assert w.runner.state.last_trip["boss"] == {"lutas": 1, "golpes": 8, "quedas": 1, "sacos": 3}
    assert any("Fornalha: 1 lutas, 1 quedas dela, 8 golpes levados, 3 sacos" in m for m in msgs)
    # Com ela acordada, a bag fica com 8 casas livres; fora da luta, as 4 de sempre.
    keeps = {arg["keep"] for _, arg in w.game.discard_calls}
    assert keeps == {4, 8}


def test_the_potions_go_with_the_mini_games() -> None:
    assert games_text({"pots": 3}) == "3 poções de vida"
    both = games_text({"crack": 2, "perfect": 2, "pots": 1})
    assert both.startswith("mini-jogos: 2 bolinhas") and both.endswith("; 1 poções de vida")
    assert games_text({}) == ""
