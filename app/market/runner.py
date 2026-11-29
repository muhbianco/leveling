"""Laço do mercado de um slot. F1 = modo sombra: lê (protocolo + navegação na tela), alimenta o
livro, calcula o plano, passa na trava e registra o que faria. Não posta nem cancela nada.

Só roda com tudo isto ao mesmo tempo (o resto do tempo fica parado e diz por quê no painel):
- MARKET_MODE diferente de `off` e o e-mail do slot em MARKET_EMAILS (decidido na montagem);
- a conta ativa em MARKET_GAME_USERS (relida a cada ciclo: trocar de conta para o mercado);
- o supervisor jogando (o dono no PC = keeper desligado = mercado parado);
- ninguém na tela remota (tela remota = modo manual, como no supervisor);
- sem AFK, modal desconhecido ou janela aberta no jogo (G10).
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import statistics
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any, Protocol

from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market import engine, guard
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.market.model import Side, Sold
from app.market.ui import TAB_EXCHANGE, TAB_MINE, MarketUI, Page
from app.policy import Phase
from app.state import StateStore, utcnow_iso

logger = logging.getLogger(__name__)

GATE_CHECK_S = 30.0
DATA_WAIT_S = 15.0
SCHEMA_GRACE_S = 60.0
SELL_WINDOW_S = 7 * 86_400.0
TREND_WINDOW_S = 3 * 86_400.0


class Slot(Protocol):
    """O que o mercado lê do supervisor do slot."""

    phase: Phase

    @property
    def viewers(self) -> int: ...


class Browser(Page, Protocol):
    async def fetch_proto_bundle(self) -> str | None: ...


@dataclass
class RunnerState:
    state: str = "parado"
    reason: str = ""
    since: str = field(default_factory=utcnow_iso)
    last_read_at: str | None = None
    next_read_at: float = 0.0
    last_plan: list[dict[str, Any]] = field(default_factory=list)
    last_refused: list[dict[str, Any]] = field(default_factory=list)
    last_notes: list[str] = field(default_factory=list)
    best_ask: int | None = None
    best_bid: int | None = None
    trend_per_day: float | None = None
    error: str = ""


class MarketRunner:
    def __init__(
        self,
        settings: Settings,
        slot_id: int,
        browser: Browser,
        slot: Slot,
        store: StateStore,
        feed: MarketFeed,
        ledger: Ledger,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._slot_id = slot_id
        self._browser = browser
        self._slot = slot
        self._store = store
        self.feed = feed
        self.ledger = ledger
        self._clock = clock
        self._sleep = sleep
        self._ui = MarketUI(browser)
        self.state = RunnerState()
        self._playing_since: float | None = None
        self._fetched_bundle = False
        self._interval = settings.market_interval_s
        self._last_signature = ""
        self._last_event = ""

    # --- laço ------------------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            delay = await self.tick()
            await self._sleep(delay)

    async def tick(self) -> float:
        now = self._clock()
        await self._consume_events()
        reason = self._gate()
        if reason is not None:
            self._playing_since = None
            await self._set("parado", reason)
            return GATE_CHECK_S
        if self._playing_since is None:
            self._playing_since = now
        if self.feed.schema is None:
            await self._load_schema(now)
            if self.feed.schema is None:
                await self._set(
                    "esperando", self.feed.schema_error or "esperando o esquema do jogo"
                )
                return GATE_CHECK_S
        # O caçador vem do próprio jogo (estado do personagem no login), não do arquivo de segredos.
        hunter = self.feed.view.hunter
        if hunter is None:
            await self._set("esperando", "esperando o jogo dizer qual é o caçador")
            return GATE_CHECK_S
        if hunter.casefold() not in self._settings.market_user_set:
            await self._set("parado", f"o caçador {hunter} não está liberado para o mercado")
            return GATE_CHECK_S
        if self.feed.view.wallet is None:
            await self._set("esperando", "esperando o saldo")
            return GATE_CHECK_S
        if now < self.state.next_read_at:
            return min(GATE_CHECK_S, self.state.next_read_at - now)
        try:
            read = await self._read()
        except (PlaywrightError, TimeoutError) as exc:
            # Recarga ou navegador fechado no meio: o próximo ciclo tenta de novo.
            await self._set("erro", f"leitura interrompida ({type(exc).__name__})")
            self.state.next_read_at = now + GATE_CHECK_S * 2
            return GATE_CHECK_S
        if not read:
            self.state.next_read_at = now + GATE_CHECK_S * 2
            return GATE_CHECK_S
        await self._decide(self._clock())
        self.state.next_read_at = now + self._interval
        self._interval = min(self._interval * 1.5, self._settings.market_max_interval_s)
        return GATE_CHECK_S

    def _gate(self) -> str | None:
        if self._settings.market_mode == "off":
            return "mercado desligado (MARKET_MODE=off)"
        if self._slot.phase is not Phase.JOGANDO:
            return f"keeper não está jogando ({self._slot.phase.value})"
        if self._slot.viewers > 0:
            return "tela remota aberta: o mercado só olha"
        return None

    async def _load_schema(self, now: float) -> None:
        """O bundle chega sozinho com a página; se não chegou depois de um minuto, busca uma vez."""
        playing = self._playing_since or now
        if self._fetched_bundle or now - playing < SCHEMA_GRACE_S:
            return
        self._fetched_bundle = True
        try:
            text = await self._browser.fetch_proto_bundle()
        except (PlaywrightError, TimeoutError) as exc:
            self.feed.schema_error = f"bundle do esquema indisponível ({type(exc).__name__})"
            return
        if text:
            self.feed.load_bundle(text)

    # --- leitura ---------------------------------------------------------------------------------

    async def _read(self) -> bool:
        step = await self._ui.prepare()
        if not step.ok:
            if step.why == "afk":
                await self._set("parado", "o jogo perguntou se está aí (AFK): o robô não responde")
            elif step.why in ("modal", "janela"):
                await self._set("parado", f"{step.why} aberto no jogo: {step.detail}")
            else:
                await self._set("erro", f"tela: {step.why}")
            return False
        await self._set("lendo", "abrindo o mercado")
        started = self._clock()
        try:
            for step_call in (self._ui.open_market, lambda: self._ui.show_tab(TAB_EXCHANGE)):
                result = await step_call()
                if not result.ok:
                    await self._set("erro", f"tela: {result.why}")
                    return False
            book_ok = await self._wait(lambda: self.feed.view.book_at >= started)
            mine_step = await self._ui.show_tab(TAB_MINE)
            mine_ok = mine_step.ok and await self._wait(lambda: self.feed.view.mine_at >= started)
        finally:
            with contextlib.suppress(PlaywrightError, TimeoutError):
                await self._ui.close_market()
        if not book_ok or not mine_ok:
            await self._set("erro", "o jogo não mandou o book ou as minhas vendas")
            return False
        self.state.last_read_at = utcnow_iso()
        return True

    async def _wait(self, ready: Callable[[], bool]) -> bool:
        deadline = self._clock() + DATA_WAIT_S
        while self._clock() < deadline:
            if ready():
                return True
            await asyncio.sleep(0.25)
        return ready()

    # --- decisão ---------------------------------------------------------------------------------

    async def _decide(self, now: float) -> None:
        view = self.feed.view
        wallet = view.wallet
        if wallet is None:
            return
        base = engine.Base(self._settings.market_base_diamonds, self._settings.market_base_gold)
        market = [o for o in view.book if o.active and not o.mine]
        if not self.ledger.imported:
            reference = engine.mid(market)
            if reference is None:
                await self._set("esperando", "book sem os dois lados para importar o livro")
                return
            lots = await asyncio.to_thread(
                self.ledger.import_initial, now, wallet.diamonds - base.diamonds, round(reference)
            )
            total = sum(lot.diamonds for lot in lots)
            await self._event(
                f"Mercado: livro iniciado com {total}💎 de giro em {len(lots)} lotes "
                f"(base {base.diamonds}💎 + {base.gold:,} de ouro)".replace(",", ".")
            )
        lots = await asyncio.to_thread(self.ledger.lots)
        points = await asyncio.to_thread(self.ledger.prices, now - TREND_WINDOW_S)
        sells = await asyncio.to_thread(self.ledger.sell_units, now - SELL_WINDOW_S)
        config = view.config
        snap = engine.Snapshot(
            now=now,
            wallet=wallet,
            base=base,
            book=view.book,
            lots=tuple(lots),
            robot_orders=(),
            deposit=(config.diamond_deposit if config and config.diamond_deposit else 1),
            listing_headroom=max(0, view.listing_limit - view.listing_active),
            fresh_ceiling=int(statistics.mean(sells)) - 1 if sells else None,
            trend=engine.trend(points, now),
            friends=self._settings.market_friend_set,
        )
        proposed = engine.plan(snap)
        allowed, refused = guard.check(proposed, snap)
        for lot in lots:
            stuck = proposed.flags.get(lot.id)
            if stuck and lot.flag_since is None:
                await asyncio.to_thread(self.ledger.set_flag_since, lot.id, now, now)
            elif stuck is False and lot.flag_since is not None:
                await asyncio.to_thread(self.ledger.set_flag_since, lot.id, None, now)
        best_ask = engine.best(market, Side.ASK)
        best_bid = engine.best(market, Side.BID)
        await asyncio.to_thread(
            self.ledger.record_prices,
            now,
            None if best_ask is None else round(best_ask),
            None if best_bid is None else round(best_bid),
        )
        plan_rows = [a.to_dict() for a in allowed]
        refused_rows = [r.to_dict() for r in refused]
        await asyncio.to_thread(
            self.ledger.record_decision,
            now,
            self._settings.market_mode,
            "motor",
            plan_rows,
            refused_rows,
            list(proposed.notes),
        )
        s = self.state
        s.last_plan, s.last_refused, s.last_notes = plan_rows, refused_rows, list(proposed.notes)
        s.best_ask = None if best_ask is None else round(best_ask)
        s.best_bid = None if best_bid is None else round(best_bid)
        s.trend_per_day = snap.trend.per_day
        await self._set("sombra", "calculando sem agir (F1)")
        signature = "|".join(
            f"{a.kind.value}:{a.side.value}:{a.diamonds}@{a.unit}" for a in allowed
        )
        if signature != self._last_signature:
            self._last_signature = signature
            await self._event(_summary(allowed, refused))

    async def _consume_events(self) -> None:
        for at, event in self.feed.drain_events():
            if isinstance(event, Sold):
                await asyncio.to_thread(
                    self.ledger.record_fill,
                    event.listing_id,
                    event.kind,
                    event.def_id,
                    event.quantity,
                    event.currency,
                    event.total,
                    event.fee,
                    event.net,
                    at,
                )
                # Venda: o mercado está vivo, volta a olhar logo (regra 15).
                self._interval = self._settings.market_min_interval_s
                self.state.next_read_at = min(
                    self.state.next_read_at, at + self._settings.market_min_interval_s
                )

    # --- estado ----------------------------------------------------------------------------------

    def close(self) -> None:
        self.ledger.close()

    def ledger_report(self) -> dict[str, Any]:
        """O que o painel mostra do livro (síncrono: o painel chama com `asyncio.to_thread`)."""
        lots = self.ledger.lots()
        return {
            "imported": self.ledger.imported,
            "lots": [
                {"id": lot.id, "diamonds": lot.diamonds, "state": lot.state.value,
                 "cost_unit": lot.cost_unit, "sale_unit": lot.sale_unit, "origin": lot.origin,
                 "stuck_since": lot.flag_since}
                for lot in lots
            ],
            "profit": self.ledger.profit(),
            "decisions": self.ledger.decisions(10),
            "fills": self.ledger.fills(20),
        }  # fmt: skip

    async def _set(self, state: str, reason: str) -> None:
        s = self.state
        if s.state != state or s.reason != reason:
            s.state, s.reason, s.since = state, reason, utcnow_iso()
            if state in ("parado", "erro") and reason != self._last_event:
                await self._event(f"Mercado: {reason}")

    async def _event(self, message: str) -> None:
        self._last_event = message
        await self._store.add_event("mercado", message)

    def status(self) -> dict[str, Any]:
        s = self.state
        view = self.feed.view
        wallet = view.wallet
        base_d, base_g = self._settings.market_base_diamonds, self._settings.market_base_gold
        return {
            "mode": self._settings.market_mode,
            "state": s.state,
            "reason": s.reason,
            "since": s.since,
            "last_read_at": s.last_read_at,
            "schema": None if self.feed.schema is None else self.feed.schema.version,
            "wallet": None
            if wallet is None
            else {"gold": wallet.gold, "diamonds": wallet.diamonds},
            "base": {"diamonds": base_d, "gold": base_g},
            "working": None
            if wallet is None
            else {"diamonds": wallet.diamonds - base_d, "gold": wallet.gold - base_g},
            "best_ask": s.best_ask,
            "best_bid": s.best_bid,
            "trend_per_day": s.trend_per_day,
            "plan": s.last_plan,
            "refused": s.last_refused,
            "notes": s.last_notes,
            "materials": {k: v for k, v in view.materials.items() if k in _SHOWN_MATERIALS},
            "feed": {
                "frames": self.feed.stats.frames,
                "decoded": self.feed.stats.decoded,
                "errors": self.feed.stats.wire_errors + self.feed.stats.decode_errors,
                "last_error": self.feed.stats.last_error,
            },
        }


_SHOWN_MATERIALS = frozenset(
    {"pedra-encantamento", "chave-ogro-tirano", "chave-matriarca-tumular",
     "chave-minotauro-do-labirinto", "chave-colosso-glacial"}
)  # fmt: skip


def _summary(allowed: list[engine.Action], refused: list[guard.Refusal]) -> str:
    if not allowed:
        tail = f" ({len(refused)} recusadas pela trava)" if refused else ""
        return f"Sombra: nada a fazer{tail}"
    parts = []
    for a in allowed[:6]:
        verb = "vender" if a.side is Side.ASK else "comprar"
        parts.append(f"{verb} {a.diamonds}💎 a {a.unit:,}".replace(",", "."))
    tail = f"; {len(refused)} recusadas pela trava" if refused else ""
    return "Sombra: faria " + ", ".join(parts) + tail
