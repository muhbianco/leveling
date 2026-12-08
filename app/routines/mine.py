"""Rotina da mina vermelha: de madrugada, o bilhete vermelho do dia na Praça (PvP), com o foco na
rubra.

Pedido do dono (08/12): "quero criar um toogle que vai fazer os portais vermelho de madrugada, onde
tem menos players. as 4 da manha por exemplo" e "o foco vai ser o veio vermelho, que só tem 1 no
centro do mapa. assim que o vermelho cair, vc faz um ciclo de azuis e amarelos suficientes pra dar
tempo de vir fazer o vermelho de novo, depois repete o ciclo". O portal azul o dono faz na mão;
no keeper só vai o vermelho.

Uma viagem por dia, na hora escolhida no painel (padrão 04:00 de Brasília):
1. Herói numa caçada comum: guarda de onde saiu (o mesmo arquivo das masmorras) e sai dela.
2. Mineração → Portal vermelho → a sala da própria faixa (nunca a de baixo, que entra como invasor)
   → um bilhete vermelho. Bilhete comprado com diamante ou o Dourado: nunca (é gasto do dono).
3. Dentro: modo Hostil (dono: "vamos jogar sempre no hostil"), o ciclo da rubra
   (`mine_ui.STEP_JS`) e, caído, troca de sala ou "Renascer" (o bilhete corre caído). AFK: para
   sem clicar. Joga o bilhete até o fim (dono: "3 rubras eh pouco. vamos jogar até o fim").
4. O bilhete acabou (o jogo tira o herói e mostra o resumo): fecha e entra com o próximo bilhete
   vermelho, até acabarem (dono: "utilize todos os tickets vermelhos, depois volte a caçada de
   grupo"); aí volta para a caçada do grupo (ou a guardada), como no fim das masmorras.

Enquanto o herói está na mina a rotina de mercado fica pausada e a de masmorras espera (as três
usam a mesma tela; o "Sair" da mina é o mesmo botão do "Sair da caçada" e a de masmorras o
apertaria achando que é uma caçada comum).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market.feed import MarketFeed
from app.policy import Phase
from app.routines.dungeon_ui import DungeonUI, HuntSpot
from app.routines.flags import FlagStore
from app.routines.mine_ui import MineUI
from app.state import StateStore, utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)

BRT = timedelta(hours=-3)  # America/Sao_Paulo, sem horário de verão desde 2019
FOCUS = "rubra"
# No intervalo da rubra (dono, 08/12: "1 rubra, 1 lunar, 1 ambar por ciclo"): ~4 min 45 s dos 5.
FILL = ("lunar", "ambar")
LOAD_S = 62.0  # uma carga de veio colorido (60 s) com a folga do golpe
SPEED = 150.0  # unidades do mundo por segundo andando (medido no portal azul, 08/12)
SLACK_S = 8.0
GATE_CHECK_S = 30.0
STEP_S = 1.0
# Depois da hora marcada, ainda vale começar a viagem do dia por esta janela (keeper reiniciado,
# herói numa luta do Coliseu, uma masmorra no meio).
WINDOW_S = 2 * 3600.0
MAX_TRIP_S = 3 * 3600.0
ENTER_CONFIRM_S = 20.0
RETURN_CONFIRM_S = 20.0
MAX_ENTER_FAILS = 3
FLAG_OFF = "mina vermelha desligada no painel"
AFK = "o jogo perguntou se está aí (AFK): o robô não responde"


def brt_now(ts: float) -> datetime:
    return datetime.fromtimestamp(ts, UTC) + BRT


def due(ts: float, hour: int, last_day: str) -> bool:
    """Hora de começar a viagem do dia: depois de `hour`:00 (Brasília), dentro da janela, e o dia
    ainda sem viagem."""
    now = brt_now(ts)
    day = now.date().isoformat()
    if last_day == day:
        return False
    start = now.replace(hour=hour, minute=0, second=0, microsecond=0)
    return start <= now < start + timedelta(seconds=WINDOW_S)


@dataclass
class MineState:
    state: str = "parado"
    reason: str = ""
    since: str = ""
    phase: str = ""
    card: str = ""
    last_day: str = ""
    rares: dict[str, int] = field(default_factory=dict)
    bag: dict[str, int] = field(default_factory=dict)
    kept: dict[str, int] = field(default_factory=dict)  # raras que chegaram à mochila
    tickets: int = 0
    loads: int = 0
    downs: int = 0
    return_to: str = ""
    trip_day: str = ""  # a viagem em andamento é deste dia (sobrevive a reinício do keeper)
    last_trip: dict[str, Any] = field(default_factory=dict)


class MineRunner:
    def __init__(
        self,
        settings: Settings,
        browser: Any,
        slot: Any,
        store: StateStore,
        feed: MarketFeed,
        flags: FlagStore,
        ui_lock: asyncio.Lock,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        day_path: Path | None = None,
        listed_hunter: bool = True,
    ) -> None:
        self._settings = settings
        self._slot = slot
        self._store = store
        self._feed = feed
        self._flags = flags
        self._ui_lock = ui_lock
        self._clock = clock
        self._sleep = sleep
        self._day_path = day_path
        self._listed_hunter = listed_hunter
        self._mine = MineUI(browser)
        self._hunt = DungeonUI(browser)
        self.state = MineState()
        self.active = False
        self._loaded = False
        self._last_event = ""
        self._fails = 0
        self._spot: HuntSpot | None = None
        self._busy_with: Callable[[], str | None] = lambda: None

    def wait_for(self, busy_with: Callable[[], str | None]) -> None:
        """Outra rotina com o herói (as masmorras gastando chave): a viagem espera."""
        self._busy_with = busy_with

    def pause_reason(self) -> str | None:
        return "pausado: o herói está na mina vermelha" if self.active else None

    def busy_reason(self) -> str | None:
        """Para a rotina de masmorras: não mexe no herói durante a viagem."""
        return "o herói está na mina vermelha" if self.active else None

    async def run(self) -> None:
        while True:
            delay = await self.tick()
            await self._sleep(delay)

    async def tick(self) -> float:
        await self._load()
        reason = self._gate()
        if reason is not None:
            self.active = False
            await self._set("parado", reason)
            return GATE_CHECK_S
        hour = self._flags.flags.mine_hour
        if not self._ours and not due(self._clock(), hour, self.state.last_day):
            self.active = False
            await self._set("esperando", f"próxima viagem às {hour:02d}:00")
            return GATE_CHECK_S
        busy = self._busy_with()
        if busy is not None and not self._ours:
            self.active = False
            await self._set("esperando", f"{busy}; a mina espera")
            return GATE_CHECK_S
        try:
            return await self._trip()
        except (PlaywrightError, TimeoutError) as exc:
            self.active = False
            await self._set("erro", f"tela interrompida ({type(exc).__name__})")
            return GATE_CHECK_S

    def _gate(self) -> str | None:
        if self._settings.market_mode == "off":
            return "rotinas desligadas no servidor (MARKET_MODE=off)"
        if self._slot.phase is not Phase.JOGANDO:
            return f"keeper não está jogando ({self._slot.phase.value})"
        if not self._flags.flags.mine:
            return FLAG_OFF
        if self._listed_hunter:
            hunter = self._feed.view.hunter
            if hunter is None:
                return "esperando o jogo dizer qual é o caçador"
            if hunter.casefold() not in self._settings.market_user_set:
                return f"o caçador {hunter} não está liberado"
        return None

    async def _trip(self) -> float:
        async with self._ui_lock:
            hud = await self._hunt.state()
            inside = await self._mine.state()
        if hud.afk or inside.afk:
            self.active = False
            await self._set("parado", AFK)
            return GATE_CHECK_S
        if inside.in_mine:
            if not self._ours:
                # Não fomos nós que entramos (o dono minerando): não mexe.
                self.active = False
                await self._set("esperando", "herói já está na mina (não fui eu que entrei)")
                return GATE_CHECK_S
            return await self._follow()
        if self._ours:
            # Viagem nossa e o herói fora da mina: um bilhete acabou; o próximo, ou a volta.
            return await self._next_ticket()
        if hud.modals:
            self.active = False
            await self._set("parado", f"modal aberto no jogo: {'; '.join(hud.modals)}")
            return GATE_CHECK_S
        if hud.in_arena or hud.in_dungeon:
            self.active = False
            await self._set("esperando", "herói numa luta (Coliseu ou masmorra); a mina espera")
            return GATE_CHECK_S
        self.active = True
        await self._set("rodando", "indo para a mina vermelha")
        async with self._ui_lock:
            if hud.in_hunt:
                found, spot = await self._hunt.hunt_spot()
                await self._hunt.close_panel()
                if spot is None:
                    logger.info("mine: current hunt not in the atlas (%s)", found.why)
                    spot = HuntSpot("", "", "")
                await self._save_spot(spot)
                left = await self._hunt.leave()
                if not left.ok:
                    self.active = False
                    await self._set("erro", f"não consegui sair da caçada ({left.why})")
                    return GATE_CHECK_S
                await self._sleep(2.0)
        await self._mark_trip()
        return await self._next_ticket()

    async def _next_ticket(self) -> float:
        """Entra com o próximo bilhete vermelho (dono, 08/12: "utilize todos os tickets vermelhos,
        depois volte a caçada de grupo"). Sem bilhete: a viagem do dia acabou e o herói volta."""
        s = self.state
        self.active = True
        await self._set("rodando", f"entrando no portal vermelho (bilhete {s.tickets + 1})")
        async with self._ui_lock:
            hooked, why = await self._mine.hook(reset="ticket")
            if not hooked:
                logger.info("mine: hook failed before entering (%s)", why)
            entered = await self._mine.enter_red()
            await self._mine.close_panel()
        if not entered.ok:
            if entered.why == "sem_bilhete_vermelho":
                return await self._finish_day("sem bilhete vermelho" if not s.tickets
                                              else "bilhetes vermelhos acabaram")  # fmt: skip
            self._fails += 1
            await self._event(f"Mina: não entrei no portal vermelho ({entered.why})")
            if self._fails >= MAX_ENTER_FAILS:
                return await self._finish_day(f"não entrei na mina ({entered.why})")
            return 10.0
        self._fails = 0
        if not await self._wait_inside():
            self._fails += 1
            await self._event("Mina: cliquei em Entrar e o herói não entrou")
            return 10.0
        s.tickets += 1
        left = entered.detail[1] if len(entered.detail) > 1 else "?"
        await self._event(f"Mina: entrei no portal vermelho, bilhete {s.tickets} "
                          f"({entered.why}; havia {left})")  # fmt: skip
        await self._write()
        return await self._follow()

    async def _wait_inside(self) -> bool:
        deadline = self._clock() + ENTER_CONFIRM_S
        while self._clock() < deadline:
            if (await self._mine.state()).in_mine:
                return True
            await self._sleep(0.5)
        return False

    async def _follow(self) -> float:
        """Dentro da mina até o bilhete acabar: Hostil, o ciclo da rubra e o Renascer."""
        s = self.state
        self.active = True
        await self._set("rodando", "minerando na Praça")
        hooked, why = await self._mine.hook()
        if not hooked:
            self.active = False
            await self._set("erro", f"não consegui ler a mina ({why})")
            return GATE_CHECK_S
        # Dono, 08/12: "vamos jogar sempre no hostil" (o AUTO larga a pedra e ataca quem aparecer).
        stance = await self._mine.stance(war=True)
        if not stance.ok:
            await self._event(f"Mina: não consegui pôr o AUTO no Hostil ({stance.why})")
        started = self._clock()
        while True:
            if not self._flags.flags.mine:
                # Desligada no meio: o herói fica na mina com o AUTO até o bilhete acabar.
                await self._mine.auto_on()
                self.active = False
                await self._set("parado", "mina desligada no painel: o herói fica com o AUTO até "
                                "o bilhete acabar")  # fmt: skip
                return GATE_CHECK_S
            async with self._ui_lock:
                st = await self._mine.state()
                if st.afk:
                    self.active = False
                    await self._set("parado", AFK)
                    return GATE_CHECK_S
                if not st.in_mine:
                    break
                if st.down:
                    s.downs += 1
                    # Quem derrubou costuma estar na mesma sala (08/12: 2 quedas seguidas para o
                    # mesmo caçador): troca de sala quando o jogo deixa; senão, renasce.
                    up = await self._mine.rise(swap=True)
                    what = "troquei de sala" if up.why == "trocou_de_sala" else "renasci"
                    if not up.ok:
                        what = f"não consegui levantar ({up.why})"
                    lost = up.detail[0] if up.detail else ""
                    await self._event(f"Mina: o herói caiu na Praça ({s.downs}ª vez); {what}"
                                      + (f" ({lost[:160]})" if lost else ""))  # fmt: skip
                    continue
                step = await self._mine.step(FOCUS, LOAD_S, SPEED, SLACK_S, FILL)
            if step.ok and step.in_mine:
                s.phase, s.card = step.phase, step.card
                s.rares, s.loads, s.bag = dict(step.rares), step.loads, dict(step.bag)
            elif not step.ok:
                logger.info("mine: step failed (%s)", step.why)
            if self._clock() - started > MAX_TRIP_S:
                self.active = False
                await self._set("parado", "mais de 3 h na mina")
                return GATE_CHECK_S
            await self._sleep(STEP_S)
        return await self._end(started)

    async def _end(self, started: float) -> float:
        """Um bilhete acabou (o jogo tira o herói e mostra o resumo): o que ficou na bag foi para a
        mochila. O próximo bilhete é no próximo passo."""
        s = self.state
        async with self._ui_lock:
            summary = await self._mine.summary()
        for item, qty in s.bag.items():
            if item != "pedrinha-da-mina" and qty > 0:
                s.kept[item] = s.kept.get(item, 0) + qty
        s.bag = {}
        minutes = round((self._clock() - started) / 60)
        tiles = " ## ".join(summary.detail)[:300]
        await self._event(f"Mina: bilhete {s.tickets} acabou ({minutes} min)"
                          + (f": {tiles}" if tiles else ""))  # fmt: skip
        await self._write()
        return 2.0

    async def _finish_day(self, cause: str) -> float:
        s = self.state
        trip = {"result": "ok" if s.tickets else cause, "tickets": s.tickets,
                "rares": dict(s.rares), "kept": dict(s.kept), "loads": s.loads,
                "downs": s.downs}  # fmt: skip
        await self._save_day(self._today(), trip)
        got = ", ".join(f"{n} {k}" for k, n in s.rares.items()) or "nenhuma"
        kept = ", ".join(f"{n} {k}" for k, n in s.kept.items()) or "nenhuma"
        await self._event(f"Mina: {cause}; fim da viagem ({s.tickets} bilhetes, {s.loads} cargas; "
                          f"raras pegas: {got}; guardadas: {kept}; {s.downs} quedas)")  # fmt: skip
        return await self._go_back(cause)

    async def _go_back(self, cause: str) -> float:
        """Volta para a caçada do grupo; sem grupo, a caçada guardada (o mesmo das masmorras)."""
        await self._set("rodando", f"{cause}; voltando para a caçada")
        async with self._ui_lock:
            joined = await self._hunt.group_hunt()
        if joined.ok and await self._wait_hunt():
            return await self._back("caçada do grupo", cause)
        why = joined.why or "não entrou"
        spot = self._spot
        if spot is not None and spot.op:
            async with self._ui_lock:
                back = await self._hunt.return_to_hunt(spot)
                await self._hunt.close_panel()
            if back.ok and await self._wait_hunt():
                return await self._back(spot.where, cause)
            why = back.why or "não entrou"
        self.active = False
        await self._save_spot(None)
        await self._set("esperando", f"{cause}; não voltei para a caçada ({why})")
        await self._event(
            f"Mina: {cause}; não voltei para a caçada ({why}); volte pela tela remota"
        )
        return GATE_CHECK_S

    async def _wait_hunt(self) -> bool:
        deadline = self._clock() + RETURN_CONFIRM_S
        while self._clock() < deadline:
            if (await self._hunt.state()).in_hunt:
                return True
            await self._sleep(0.5)
        return False

    async def _back(self, where: str, cause: str) -> float:
        self.active = False
        await self._save_spot(None)
        await self._event(f"Mina: {cause}; voltei para a {where}")
        await self._set("esperando", f"de volta à {where}; próxima viagem às "
                        f"{self._flags.flags.mine_hour:02d}:00")  # fmt: skip
        return GATE_CHECK_S

    @property
    def _ours(self) -> bool:
        """Viagem começada por nós e ainda sem fim (hoje ou ontem: a das 23 h passa da
        meia-noite)."""
        day = self.state.trip_day
        if not day:
            return False
        today = brt_now(self._clock()).date()
        return day in (today.isoformat(), (today - timedelta(days=1)).isoformat())

    def _today(self) -> str:
        return brt_now(self._clock()).date().isoformat()

    async def _mark_trip(self) -> None:
        s = self.state
        s.trip_day = self._today()
        s.rares, s.bag, s.kept = {}, {}, {}
        s.tickets, s.loads, s.downs = 0, 0, 0
        async with self._ui_lock:
            await self._mine.hook(reset="trip")
        await self._write()

    async def _save_spot(self, spot: HuntSpot | None) -> None:
        self._spot = spot
        self.state.return_to = spot.where if spot else ""
        await self._write()

    async def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if self._day_path is None:
            return
        try:
            raw = json.loads(await asyncio.to_thread(self._day_path.read_text, encoding="utf-8"))
        except (OSError, ValueError):
            return
        if isinstance(raw, dict):
            self.state.last_day = str(raw.get("last_day") or "")
            self.state.trip_day = str(raw.get("trip_day") or "")
            progress = raw.get("trip") if isinstance(raw.get("trip"), dict) else {}
            if self.state.trip_day and progress:
                tickets, downs = progress.get("tickets"), progress.get("downs")
                kept = progress.get("kept")
                self.state.tickets = tickets if isinstance(tickets, int) else 0
                self.state.downs = downs if isinstance(downs, int) else 0
                if isinstance(kept, dict):
                    self.state.kept = {str(k): int(v) for k, v in kept.items()
                                       if isinstance(v, int)}  # fmt: skip
            trip = raw.get("last_trip")
            self.state.last_trip = trip if isinstance(trip, dict) else {}
            spot = raw.get("spot")
            if isinstance(spot, dict) and isinstance(spot.get("op"), str):
                self._spot = HuntSpot(spot["op"], str(spot.get("dif") or ""),
                                      str(spot.get("name") or spot["op"]))  # fmt: skip
                self.state.return_to = self._spot.where

    async def _save_day(self, day: str, trip: dict[str, Any]) -> None:
        """Dia feito (a viagem acabou, ou não deu para entrar): só amanhã de novo."""
        self.state.last_day = day
        self.state.last_trip = trip
        self.state.trip_day = ""
        await self._write()

    async def _write(self) -> None:
        if self._day_path is None:
            return
        s = self.state
        data = {"last_day": s.last_day, "trip_day": s.trip_day, "last_trip": s.last_trip,
                "spot": asdict(self._spot) if self._spot else None,
                "trip": {"tickets": s.tickets, "kept": s.kept, "downs": s.downs}}  # fmt: skip
        await asyncio.to_thread(write_json_atomic, self._day_path, data)

    async def _set(self, state: str, reason: str) -> None:
        s = self.state
        if s.state != state or s.reason != reason:
            s.state, s.reason, s.since = state, reason, utcnow_iso()
            if state in ("parado", "erro") and reason != self._last_event and reason != FLAG_OFF:
                await self._event(f"Mina: {reason}")

    async def _event(self, message: str) -> None:
        self._last_event = message.removeprefix("Mina: ")
        await self._store.add_event("mina", message)

    def status(self) -> dict[str, Any]:
        s = self.state
        out = asdict(s)
        out["active"] = self.active
        out["hour"] = self._flags.flags.mine_hour
        return out
