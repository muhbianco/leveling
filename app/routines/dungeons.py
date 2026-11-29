"""Rotina de masmorras: gasta todas as chaves da bolsa, as de Pedra de Encantamento primeiro.

Pedido do dono (29/11): "assim que o boss morrer, sai da dg e já starta uma chave nova", porque no
fim da masmorra pode nascer um Portal Vermelho que prende o personagem por mais de 1 min.
- Chefe de chave (sozinho): entra com MAX lutas seguidas; quando o HUD mostra "Voltando" (boss
  morto) ou "Portal Vermelho", sai e entra de novo.
- Masmorra em grupo (Colmeia, Exército…): o "Auto-masmorra" encadeia as corridas sozinho, sem
  portal no meio; só sai se aparecer Portal Vermelho.
- Saiu da masmorra sem a rotina e ainda há chave = alguém saiu (o dono pela tela remota): a rotina
  desliga a própria chave e avisa (melhoria sobre a trade 1, que já parava nesse caso).
- AFK ou modal desconhecido: para sem clicar. Nunca responde anti-AFK.
Enquanto gasta chave, a rotina de mercado fica pausada (as duas usam a mesma tela).
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market import model
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.policy import Phase
from app.routines.dungeon_ui import DungeonUI, Node
from app.routines.flags import FlagStore
from app.state import StateStore, utcnow_iso

logger = logging.getLogger(__name__)

# Ordem: as 4 que dão Pedra de Encantamento (laboratório de 29/11), depois a ordem da trade 1;
# masmorra que não está na lista vem antes da Rei da Ruína (Nv 5), que fica por último.
STONE_DUNGEONS = ("Ogro Tirano", "Matriarca Tumular", "Minotauro do Labirinto", "Colosso Glacial")
PRIORITY = (
    *STONE_DUNGEONS,
    "Matriarca Naga",
    "Ninho da Tormenta",
    "Colmeia Rubra",
    "Exército do Monarca",
    "Imperatriz Louva-a-deus",
    "Capitão Amaldiçoado",
    "Cavaleiro Comandante",
    "Conde Sanguinário",
    "Toca do Urso Alfa",
    "Fortaleza Orc",
)
LAST = "Rei da Ruína"

GATE_CHECK_S = 30.0
NO_KEYS_CHECK_S = 300.0
POLL_S = 1.0
ENTER_CONFIRM_S = 10.0
OUT_GRACE_S = 6.0
BOSS_TIMEOUT_S = 180.0
GROUP_RUN_TIMEOUT_S = 300.0
MAX_ENTER_FAILS = 3
RUN_RE = re.compile(r"corrida (\d+)")


class Slot(Protocol):
    phase: Phase


def order_dungeons(nodes: list[Node]) -> list[Node]:
    """As masmorras com chave, na ordem de gasto."""

    def rank(node: Node) -> tuple[int, int]:
        if node.name in PRIORITY:
            return (0, PRIORITY.index(node.name))
        if node.name == LAST:
            return (2, 0)
        return (1, 0)

    return sorted((n for n in nodes if n.keys > 0), key=rank)


@dataclass
class DungeonState:
    state: str = "parado"
    reason: str = ""
    since: str = field(default_factory=utcnow_iso)
    current: str | None = None
    kind: str = ""
    keys: dict[str, int] = field(default_factory=dict)
    done: dict[str, int] = field(default_factory=dict)
    portals: int = 0
    stones: int = 0
    hud: str = ""
    last_loot: str = ""


class DungeonRunner:
    def __init__(
        self,
        settings: Settings,
        browser: Any,
        slot: Slot,
        store: StateStore,
        feed: MarketFeed,
        ledger: Ledger,
        flags: FlagStore,
        ui_lock: asyncio.Lock,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._ui = DungeonUI(browser)
        self._slot = slot
        self._store = store
        self._feed = feed
        self._ledger = ledger
        self._flags = flags
        self._ui_lock = ui_lock
        self._clock = clock
        self._sleep = sleep
        self.state = DungeonState()
        self.active = False
        self._fails = 0
        self._last_event = ""

    def pause_reason(self) -> str | None:
        """Para o mercado: pausado enquanto esta rotina gasta chave."""
        return "pausado: a rotina de masmorras está gastando chaves" if self.active else None

    async def run(self) -> None:
        while True:
            delay = await self.tick()
            await self._sleep(delay)

    async def tick(self) -> float:
        reason = self._gate()
        if reason is not None:
            self.active = False
            await self._set("parado", reason)
            return GATE_CHECK_S
        try:
            return await self._step()
        except (PlaywrightError, TimeoutError) as exc:
            self.active = False
            await self._set("erro", f"tela interrompida ({type(exc).__name__})")
            return GATE_CHECK_S

    def _gate(self) -> str | None:
        if self._settings.market_mode == "off":
            return "rotinas desligadas no servidor (MARKET_MODE=off)"
        if not self._flags.flags.dungeons:
            return "rotina de masmorras desligada no painel"
        if self._slot.phase is not Phase.JOGANDO:
            return f"keeper não está jogando ({self._slot.phase.value})"
        hunter = self._feed.view.hunter
        if hunter is None:
            return "esperando o jogo dizer qual é o caçador"
        if hunter.casefold() not in self._settings.market_user_set:
            return f"o caçador {hunter} não está liberado"
        return None

    async def _step(self) -> float:
        hud = await self._ui.state()
        if hud.afk:
            self.active = False
            await self._set("parado", "o jogo perguntou se está aí (AFK): o robô não responde")
            return GATE_CHECK_S
        if hud.modals:
            self.active = False
            await self._set("parado", f"modal aberto no jogo: {'; '.join(hud.modals)}")
            return GATE_CHECK_S
        if hud.in_dungeon:
            # Já dentro (reinício do keeper no meio, ou o dono entrou): acompanha até o fim.
            self.active = True
            kind = "grupo" if "Auto-masmorra" in hud.hud else "chefe"
            await self._set("rodando", "acompanhando a masmorra em andamento")
            await self._follow(self.state.current or "?", kind, None)
            return 1.0
        async with self._ui_lock:
            opened, nodes = await self._ui.open_dungeons()
            if not opened.ok:
                await self._ui.close_panel()
                await self._set("erro", f"tela das masmorras: {opened.why}")
                return GATE_CHECK_S
            self.state.keys = {n.name: n.keys for n in nodes if n.keys > 0}
            queue = order_dungeons(nodes)
            if not queue:
                await self._ui.close_panel()
                self.active = False
                await self._set("sem chaves", "nenhuma chave na bolsa")
                return NO_KEYS_CHECK_S
            target = queue[0]
            self.active = True
            await self._set("rodando", f"entrando em {target.name} ({target.keys} chaves)")
            entered = await self._ui.enter(target.name)
            if not entered.ok:
                await self._ui.close_panel()
        if not entered.ok:
            self._fails += 1
            await self._event(f"Masmorras: não entrei em {target.name} ({entered.why})")
            if self._fails >= MAX_ENTER_FAILS:
                await self._stop(f"{MAX_ENTER_FAILS} tentativas sem entrar em {target.name}")
            return 5.0
        if entered.detail[2:]:
            # Modal inesperado logo depois de entrar: não insiste.
            await self._stop(f"modal depois de entrar: {'; '.join(entered.detail[2:])}")
            return GATE_CHECK_S
        if not await self._wait_inside():
            self._fails += 1
            await self._event(f"Masmorras: cliquei em entrar e não entrei em {target.name}")
            return 5.0
        self._fails = 0
        await self._follow(target.name, entered.why or "chefe", target.keys)
        return 1.0

    async def _wait_inside(self) -> bool:
        deadline = self._clock() + ENTER_CONFIRM_S
        while self._clock() < deadline:
            if (await self._ui.state()).in_dungeon:
                return True
            await self._sleep(0.5)
        return False

    async def _follow(self, name: str, kind: str, keys_before: int | None) -> None:
        """Acompanha a masmorra até sair dela. Chefe: sai no "Voltando"/portal. Grupo: deixa o
        auto-masmorra encadear e só sai em portal."""
        s = self.state
        s.current, s.kind = name, kind
        started = run_started = self._clock()
        stones_before = self._feed.view.materials.get(model.STONE)
        last_run: str | None = None
        out_since: float | None = None
        timeout = GROUP_RUN_TIMEOUT_S if kind == "grupo" else BOSS_TIMEOUT_S
        while True:
            if not self._flags.flags.dungeons:
                await self._stop("rotina de masmorras desligada no painel")
                return
            hud = await self._ui.state()
            s.hud = hud.hud
            now = self._clock()
            if hud.afk:
                await self._stop("o jogo perguntou se está aí (AFK): o robô não responde")
                return
            if hud.modals:
                await self._stop(f"modal aberto no jogo: {'; '.join(hud.modals)}")
                return
            if "Portal Vermelho" in hud.hud:
                s.portals += 1
                await self._leave_and_record(name, "portal", now - run_started, keys_before,
                                             stones_before)  # fmt: skip
                return
            if kind != "grupo" and "Voltando" in hud.hud:
                await self._leave_and_record(name, "ok", now - run_started, keys_before,
                                             stones_before)  # fmt: skip
                return
            match = RUN_RE.search(hud.hud)
            if match and match.group(1) != last_run:
                if last_run is not None:  # uma corrida em grupo terminou e a próxima começou
                    await self._record(name, "ok", now - run_started, None, stones_before, "")
                    stones_before = self._feed.view.materials.get(model.STONE)
                last_run, run_started = match.group(1), now
            if not hud.in_dungeon:
                out_since = out_since or now
                if now - out_since >= OUT_GRACE_S:
                    await self._outside(name, now - run_started, stones_before)
                    return
            else:
                out_since = None
            if now - run_started > timeout:
                await self._event(f"Masmorras: {name} passou de {int(timeout)} s; saindo")
                await self._leave_and_record(name, "lenta", now - run_started, keys_before,
                                             stones_before)  # fmt: skip
                return
            if now - started > 4 * 3600:
                await self._stop(f"{name}: mais de 4 h na mesma masmorra")
                return
            await self._sleep(POLL_S)

    async def _leave_and_record(
        self, name: str, outcome: str, seconds: float, keys_before: int | None,
        stones_before: int | None,
    ) -> None:  # fmt: skip
        async with self._ui_lock:
            left = await self._ui.leave()
            loot = await self._ui.close_popups()
        if not left.ok:
            await self._event(f"Masmorras: não consegui sair de {name} ({left.why})")
        await self._record(name, outcome, seconds, keys_before, stones_before,
                           " ## ".join(loot.detail))  # fmt: skip

    async def _outside(self, name: str, seconds: float, stones_before: int | None) -> None:
        """Fora da masmorra sem a rotina ter saído: acabou a chave (normal no grupo) ou alguém
        saiu. Com chave sobrando, desliga a rotina."""
        async with self._ui_lock:
            await self._ui.close_popups(1000)
            opened, nodes = await self._ui.open_dungeons()
            await self._ui.close_panel()
        left = next((n.keys for n in nodes if n.name == name), 0) if opened.ok else 0
        await self._record(name, "fim", seconds, None, stones_before, "")
        if left > 0:
            await self._flags.set(dungeons=False)
            self.active = False
            await self._set("parado", f"saíram de {name} com {left} chaves sobrando")
            await self._event(
                f"Masmorras: alguém saiu de {name} com {left} chaves sobrando; "
                "rotina de masmorras desligada"
            )

    async def _record(
        self, name: str, outcome: str, seconds: float, keys_before: int | None,
        stones_before: int | None, loot: str,
    ) -> None:  # fmt: skip
        s = self.state
        s.done[name] = s.done.get(name, 0) + 1
        stones_after = self._feed.view.materials.get(model.STONE)
        stones = (
            max(0, stones_after - stones_before)
            if stones_after is not None and stones_before is not None
            else 0
        )
        s.stones += stones
        if loot:
            s.last_loot = loot[:300]
        await asyncio.to_thread(
            self._ledger.record_run, self._clock(), name, outcome, seconds, keys_before,
            None if keys_before is None else keys_before - 1, stones, loot,
        )  # fmt: skip

    async def _stop(self, reason: str) -> None:
        self.active = False
        await self._set("parado", reason)

    async def _set(self, state: str, reason: str) -> None:
        s = self.state
        if s.state != state or s.reason != reason:
            s.state, s.reason, s.since = state, reason, utcnow_iso()
            if state in ("parado", "erro", "sem chaves") and reason != self._last_event:
                await self._event(f"Masmorras: {reason}")

    async def _event(self, message: str) -> None:
        self._last_event = message.removeprefix("Masmorras: ")
        await self._store.add_event("masmorras", message)

    def status(self) -> dict[str, Any]:
        s = self.state
        return {
            "state": s.state,
            "reason": s.reason,
            "since": s.since,
            "active": self.active,
            "current": s.current,
            "kind": s.kind,
            "keys": s.keys,
            "done": s.done,
            "portals": s.portals,
            "stones": s.stones,
            "hud": s.hud,
            "last_loot": s.last_loot,
        }
