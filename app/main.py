"""Aplicação: sobe o Playwright, uma instância por slot (tela + Chromium + supervisor) e o painel;
desce na ordem inversa.

Um supervisor morrer por exceção inesperada derruba o /healthz (503) e o Swarm reinicia o
container, em vez de o painel ficar no ar com o robô parado.
"""

from __future__ import annotations

import asyncio
import logging
import sqlite3
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from playwright.async_api import Playwright, async_playwright

from app import cpuprio
from app.access import AccessService
from app.api import Services, build_router
from app.auth import AuthService
from app.brain.client import ClaudeAdvisor
from app.brain.runner import BrainRunner, KnobBoard
from app.config import Settings, read_secrets
from app.display import Display
from app.draw import LightDraw
from app.game import GameDriver
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.market.modals import ModalRules
from app.market.runner import MarketRunner
from app.market.study import MarketStudy
from app.oidc import OidcClient
from app.routines.cards import CardRunner
from app.routines.dungeons import DungeonRunner
from app.routines.flags import OWNER_BUILDS, FlagStore
from app.routines.manager import Routines
from app.routines.mine import MineRunner
from app.routines.throne import ThroneRunner
from app.routines.turn import DungeonTurn
from app.slots import (
    SERVER_ACCOUNT_ID,
    AccountStore,
    RuntimeFactory,
    SlotManager,
    SlotRecord,
    SlotRegistry,
    SlotRuntime,
    credentials_provider,
)
from app.slots import has_market as slot_has_market
from app.state import StateStore
from app.supervisor import Supervisor
from app.takeover import TakeoverRelay, TakeoverService
from app.whatsapp import WuzapiMessenger

logger = logging.getLogger("app")


def _open_study(path: Path) -> MarketStudy | None:
    """Estudo do mercado (08/12): arquivo à parte; sem ele o trading segue igual."""
    try:
        return MarketStudy.open(path)
    except (sqlite3.Error, OSError) as exc:
        logger.warning("market study disabled (%s): %s", path.name, type(exc).__name__)
        return None


def _log_supervisor_end(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("supervisor %s stopped: %r", task.get_name(), exc, exc_info=exc)


def _log_priority_end(task: asyncio.Task[None]) -> None:
    # A prioridade do desenho parar não derruba o keeper: as vagas seguem, só sem o ajuste.
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("cpu priority stopped: %r", exc, exc_info=exc)


def _log_market_end(task: asyncio.Task[None]) -> None:
    if task.cancelled():
        return
    exc = task.exception()
    if exc is not None:
        logger.error("market %s stopped: %r", task.get_name(), exc, exc_info=exc)


def runtime_factory(
    cfg: Settings,
    pw: Playwright,
    registry: SlotRegistry,
    accounts: AccountStore,
    relay: TakeoverRelay,
    turn: DungeonTurn,
) -> RuntimeFactory:
    async def build(record: SlotRecord) -> SlotRuntime:
        slot_dir = registry.slot_dir(record.id)
        display_name = cfg.display_for(record.id)
        vnc_port = cfg.vnc_port_for(record.id)
        display = Display(cfg, display_name, vnc_port) if cfg.manage_display else None
        if display is not None:
            await display.start()
        # Rotinas (MARKET_MODE diferente de off): masmorras em toda vaga (01/12); mercado e cérebro
        # só na vaga principal do dono em MARKET_EMAILS, nunca na conta extra dele (o caçador é
        # conferido a cada ciclo do runner). O feed recebe os quadros do jogo em toda vaga desde
        # 21/12 (dono: "o painel mostra o que está acontecendo in-game. coloque-o em todas as
        # vagas"): o cartão de Moedas de cada vaga, que só o dono da vaga vê, e a Pedra contada na
        # corrida das masmorras. Só lê; mercado e cérebro continuam só na vaga do mercado.
        has_market = slot_has_market(cfg, record)
        feed = MarketFeed() if cfg.market_mode != "off" else None
        driver = GameDriver(
            cfg,
            pw,
            slot_dir / "profile",
            display_name,
            proxy_pac=cfg.proxy_pac(record.id),
            market=feed,
        )
        store = StateStore(slot_dir / "state.json")
        await store.load()
        supervisor = Supervisor(
            store,
            driver,
            credentials_provider(cfg, accounts, record),
            tick_seconds=cfg.tick_seconds,
            name=f"slot {record.id}",
            on_takeover=relay.for_slot(record.id),
        )
        task = asyncio.create_task(supervisor.run(), name=f"supervisor-{record.id}")
        task.add_done_callback(_log_supervisor_end)
        logger.info("slot %s started (desired_on=%s, egress %s)", record.id,
                    store.power.desired_on, cfg.egress_for(record.id) or "direto")  # fmt: skip
        runtime = SlotRuntime(record, store, supervisor, driver, vnc_port, display, task)
        if feed is not None:
            ledger = await asyncio.to_thread(Ledger.open, slot_dir / "market.db")
            flags = FlagStore(slot_dir / "routines.json",
                              builds=OWNER_BUILDS if has_market else (0, 0, 0))  # fmt: skip
            await asyncio.to_thread(flags.load)
            ui_lock = asyncio.Lock()
            # Cérebro (F5): regras de janela e ajustes em vigor, os mesmos para as duas rotinas.
            rules = ModalRules()
            slot_id = record.id
            # Mina vermelha (08/12): em toda vaga, como as masmorras; enquanto ela está com o herói
            # as masmorras esperam e o mercado pausa (a mesma tela).
            # A viagem do dia é de cada conta do jogo (10/12): a conta escolhida no painel, ou a
            # do servidor sem escolha.
            mine = MineRunner(cfg, driver, supervisor, store, feed, flags, ui_lock,
                              day_path=slot_dir / "mine.json",
                              listed_hunter=has_market,
                              account=lambda: (accounts.load(slot_id).active
                                               or SERVER_ACCOUNT_ID))  # fmt: skip
            # As masmorras também esperam o processo das cartas (a `cards` de baixo, lida a cada
            # olhada).
            dungeons = DungeonRunner(cfg, driver, supervisor, store, feed, ledger, flags, ui_lock,
                                     spot_path=slot_dir / "hunt-return.json", rules=rules,
                                     blocked_by=lambda: turn.blocked_by(slot_id),
                                     listed_hunter=has_market,
                                     busy_with=lambda: (mine.busy_reason()
                                                        or cards.busy_reason()
                                                        or throne.busy_reason()),
                                     reload=supervisor.routine_reload)  # fmt: skip
            # Cartas (20/12): em toda vaga; usam a tela, não o herói. A chave começa o processo e
            # desliga sozinha no fim; ligar com o herói na mina (ou na hora dela) ou numa masmorra
            # é recusado, e o herói entrando numa delas no meio para o processo. Enquanto ele
            # roda o mercado pausa e a mina e as masmorras esperam.
            cards = CardRunner(cfg, driver, supervisor, store, feed, flags, ui_lock,
                               path=slot_dir / "cards.json", listed_hunter=has_market,
                               busy_with=lambda: mine.hero_reason() or throne.busy_reason(),
                               wait_with=lambda: ("masmorras terminando a viagem"
                                                  if dungeons.active else None),
                               refuse_with=lambda: (mine.busy_reason() or throne.busy_reason()
                                                    or ("o herói está numa masmorra"
                                                        if dungeons.active else None)),
                               rules=rules)  # fmt: skip
            # Trono da Tormenta (01/01): a luta do dia, em toda vaga. Espera a mina, as masmorras e
            # as cartas; enquanto o herói está nele (ou com peça por vestir), elas esperam.
            throne = ThroneRunner(cfg, driver, supervisor, store, feed, flags, ui_lock,
                                  path=slot_dir / "throne.json", listed_hunter=has_market,
                                  account=lambda: (accounts.load(slot_id).active
                                                   or SERVER_ACCOUNT_ID),
                                  busy_with=lambda: (mine.busy_reason() or cards.busy_reason()
                                                     or dungeons.busy_reason()))  # fmt: skip
            mine.wait_for(lambda: "masmorras gastando chaves" if dungeons.active
                          else cards.busy_reason() or throne.busy_reason())  # fmt: skip
            market: MarketRunner | None = None
            brain: BrainRunner | None = None
            if has_market:
                board = KnobBoard()
                study = await asyncio.to_thread(_open_study, slot_dir / "study.db")
                market = MarketRunner(cfg, record.id, driver, supervisor, store, feed, ledger,
                                      flags, ui_lock,
                                      paused_by=lambda: (mine.pause_reason()
                                                         or dungeons.pause_reason()
                                                         or cards.pause_reason()
                                                         or throne.pause_reason()),
                                      rules=rules, knobs=board.knobs, study=study)  # fmt: skip
                # A chave vem do arquivo de segredos, relida a cada uso (nunca do Env da stack).
                secrets_file = cfg.secrets_file
                advisor = ClaudeAdvisor(lambda: read_secrets(secrets_file).anthropic_api_key,
                                        cfg.brain_model, cfg.brain_effort)  # fmt: skip
                brain = BrainRunner(ledger, feed, market, flags, store, rules, board, advisor,
                                    cfg.brain_daily_usd, cfg.brain_monthly_usd)  # fmt: skip
                await brain.load()
            # Desenho econômico (02/01): em toda vaga, com a chave dela. Mais imagens enquanto a
            # vaga está num dos níveis com rotina da prioridade de CPU.
            draw = LightDraw(driver, supervisor, flags, lambda: routines.cpu_tier() is not None,
                             name=f"slot {record.id}")  # fmt: skip
            routines = Routines(flags, market, dungeons, store, brain, slot_id=record.id,
                                ledger=ledger, turn=turn, mine=mine, cards=cards,
                                throne=throne, feed=feed, draw=draw)  # fmt: skip
            if not store.power.desired_on:
                # Desligou antes de as rotinas ouvirem (o supervisor já roda) ou o arquivo é de
                # antes de 02/12 (keeper desligado com rotina ligada): tudo desliga junto.
                await routines.keeper_off()
            routines.start(_log_market_end)
            runtime.market = routines
            logger.info("slot %s routines %s market=%s (flags %s)", record.id, cfg.market_mode,
                        has_market, flags.flags)  # fmt: skip
        return runtime

    return build


def create_app(settings: Settings | None = None, prebuilt: Services | None = None) -> FastAPI:
    cfg = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI) -> AsyncIterator[None]:
        if prebuilt is not None:  # testes: componentes falsos, nada em segundo plano
            app.state.services = prebuilt
            yield
            return

        pw = await async_playwright().start()
        registry = SlotRegistry(cfg.data_dir, cfg.max_slots)
        accounts = AccountStore(registry)
        relay = TakeoverRelay()
        turn = DungeonTurn()  # uma vaga por vez nas masmorras (dono, 01/12)
        factory = runtime_factory(cfg, pw, registry, accounts, relay, turn)
        slots = SlotManager(cfg, registry, accounts, factory)
        messenger = WuzapiMessenger(cfg)
        # Antes dos supervisores começarem: uma saída por "assumido" no boot já ganha a oferta.
        takeover = TakeoverService(cfg, slots, messenger)
        relay.target = takeover
        await slots.start()
        auth = AuthService(cfg, OidcClient(cfg))
        await auth.load()
        access = AccessService(cfg, slots, messenger)
        await access.load()
        app.state.services = Services(auth, slots, access, takeover)
        logger.info("started with %s/%s slots", slots.used, cfg.max_slots)
        priority: asyncio.Task[None] | None = None
        if cfg.gpu_priority:
            # Três níveis de desenho: a vaga do dono com rotina (mercado ou masmorra), a outra vaga
            # com a masmorra e a vez, e as só de sessão (app/cpuprio.py).
            tier_nice = {"rotina": cfg.gpu_nice_feature, "masmorra": cfg.gpu_nice_dungeon}

            def boosted() -> dict[int, int]:
                out: dict[int, int] = {}
                for rt in slots.running():
                    tier = None if rt.market is None else rt.market.cpu_tier()
                    if tier is not None and tier in tier_nice:
                        out[rt.record.id] = tier_nice[tier]
                return out

            priority = asyncio.create_task(
                cpuprio.run(Path("/proc"), boosted, cfg.gpu_nice_session),
                name="cpu-priority",
            )
            priority.add_done_callback(_log_priority_end)
        try:
            yield
        finally:
            if priority is not None:
                priority.cancel()
                await asyncio.gather(priority, return_exceptions=True)
            await access.stop()
            await takeover.stop()
            await slots.stop_all()
            await pw.stop()
            logger.info("stopped")

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.include_router(build_router(cfg))
    return app


def _configure_logging() -> None:
    logging.basicConfig(
        level=Settings().log_level.upper(),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )


_configure_logging()
app = create_app()
