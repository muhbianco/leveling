"""Rotina das cartas: sobe a carta equipada numa sombra, fundindo as cartas livres até ter os dois
materiais da raridade dela (dono, 20/12: "nossa missao, eh dar upgrade no maximo de cartas de
ataques equipadas possiveis. exemplo. nossa formiga-soldado esta roxa, precisa de mais cartas roxas
pra upar ela. entao tu vai fundir carta ateh ter o suficiente pra tentar a formiga-soldado. depois
tu vai ensinar o keeper a fazer isso. uma toogle que faz o keeper a upar a carta de ataque mais
'proxima'"; e "precisa ter uma caixa pra selecionar qual das sombras/cartas upar. mostrar quantas
tentativas ja tem cada selecao").

As regras do jogo (painel FUSÃO, 20/12): três cartas livres da mesma raridade, a principal (define o
monstro e o atributo) e 2 materiais de monstros de área até 50 níveis abaixo da área da principal.
Sucesso: nasce uma carta da raridade seguinte; falha: os materiais somem e a principal fica. Comum →
Incomum 80%, → Raro 75%, → Épico 70%, → Lendário 30% (e Monarca 20%, Absoluto 10%); a 10ª tentativa
seguida da passagem é garantida. A carta equipada não entra na fusão: sai da sombra, funde e volta.

O alvo é a sombra escolhida no painel ou, sem escolha, a carta de ATK equipada mais perto de subir:
a de raridade mais baixa (a que pede menos cartas), no empate a sombra de mais ATK (o mesmo % rende
mais). Cada olhada (a cada 30 min, e logo depois de ligar ou trocar a escolha):
- sombra vazia com carta de ATK livre da espécie: equipa a melhor (a carta de ATK que o dono está
  caçando entra assim que cai);
- há 2 materiais da raridade do alvo, de área alta o bastante: tira a carta da sombra, funde com
  eles e põe de volta o que saiu (a nova ou a mesma);
- senão, sobe as cartas livres de raridade menor, três a três, com a principal de área que ainda
  sirva de material para o alvo (a de área mais baixa entre essas) e os materiais de área mais
  baixa primeiro (os que menos servem).
Nunca entram como material as cartas livres de uma espécie que tem sombra (são da sombra: equipar,
trocar). A carta que saiu da sombra fica anotada no arquivo da vaga até voltar: um reinício no meio
a põe de volta na olhada seguinte. Fundir não usa o herói, mas usa a tela: a sessão segura a tela
(o mercado pausa) e espera a mina e as masmorras; com alguém na tela remota, janela ou modal
aberto no jogo, a olhada espera (nunca fecha janela do jogador). Anti-AFK: para sem clicar.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import time
from collections.abc import Awaitable, Callable, Iterable
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Protocol

from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market.feed import MarketFeed
from app.market.modals import ModalRules
from app.policy import Phase
from app.reasons import explain, say
from app.routines.cards_ui import Card, CardsUI, Fused, Shadow
from app.routines.flags import FlagStore
from app.state import StateStore, utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)

RANKS = ("Comum", "Incomum", "Raro", "Épico", "Lendário", "Monarca", "Absoluto")
# O plural feminino ("2 épicas livres"), como o jogo fala das cartas.
RANK_CARDS = ("comuns", "incomuns", "raras", "épicas", "lendárias", "monarcas", "absolutas")
TOP = len(RANKS) - 1
MARGIN = 50  # materiais de área até 50 níveis abaixo da principal (fusaoMargemNivel)
CHECK_S = 1800.0  # uma olhada a cada 30 min
GATE_CHECK_S = 60.0
BUSY_RETRY_S = 300.0  # janela, modal ou alguém na tela: tenta de novo em 5 min
MAX_FUSIONS = 30  # por sessão (~4 s cada): depois a tela volta para as outras rotinas
MORE_S = 60.0  # ainda há o que fundir depois do teto da sessão
FLAG_OFF = "chave Cartas desligada no painel"
BRT = timezone(timedelta(hours=-3))


def rank_name(rank: int) -> str:
    return RANKS[rank] if 0 <= rank < len(RANKS) else "sem carta"


def passage(rank: int) -> str:
    """A passagem que sobe uma carta de `rank` ("Épico → Lendário")."""
    return f"{rank_name(rank)} → {rank_name(rank + 1)}" if 0 <= rank < TOP else ""


@dataclass(frozen=True, slots=True)
class Fusion:
    principal: Card
    materials: tuple[Card, Card]
    upgrade: bool  # a principal é a carta da sombra-alvo


def pick_target(shadows: Iterable[Shadow], choice: str) -> tuple[Shadow | None, str]:
    """A sombra cuja carta sobe agora e, sem ela, por quê."""
    shadows = list(shadows)
    if choice:
        s = next((x for x in shadows if x.species == choice), None)
        if s is None:
            return None, f"a sombra escolhida ({choice}) não apareceu no painel das cartas"
        if not s.card:
            return None, f"{choice} está sem carta na sombra"
        if s.rank >= TOP:
            return None, f"a carta de {choice} já é {RANKS[TOP]}"
        return s, ""
    atk = [s for s in shadows if s.card and s.attr == "ATK" and s.rank < TOP]
    if not atk:
        return None, "nenhuma carta de ATK equipada para subir"
    return min(atk, key=lambda s: (s.rank, -s.atk, s.species)), ""


def _units(cards: Iterable[Card]) -> list[Card]:
    return [Card(c.species, c.rank, c.attr) for c in cards for _ in range(max(1, c.qty))]


def fodder(free: Iterable[Card], areas: dict[str, int], shadows: Iterable[Shadow]) -> list[Card]:
    """As cartas livres que podem ser material: fora das espécies com sombra e de área conhecida."""
    own = {s.species for s in shadows}
    return [c for c in _units(free) if c.species not in own and c.species in areas]


def plan(target: Shadow, free: list[Card], areas: dict[str, int],
         shadows: list[Shadow]) -> Fusion | None:  # fmt: skip
    """A próxima fusão para subir a carta de `target` (None = nada a fundir agora)."""
    if target.species not in areas or not target.card or target.rank >= TOP:
        return None
    floor = areas[target.species] - MARGIN
    pool = fodder(free, areas, shadows)

    def by_area(c: Card) -> tuple[int, str, str]:
        return (areas[c.species], c.species, c.attr)

    mats = sorted((c for c in pool if c.rank == target.rank and areas[c.species] >= floor),
                  key=by_area)  # fmt: skip
    if len(mats) >= 2:
        head = Card(target.species, target.rank, target.attr)
        return Fusion(head, (mats[0], mats[1]), True)
    for rank in range(target.rank):
        same = [c for c in pool if c.rank == rank]
        for head in sorted((c for c in same if areas[c.species] >= floor), key=by_area):
            rest = list(same)
            rest.remove(head)
            ok = sorted((c for c in rest if areas[c.species] >= areas[head.species] - MARGIN),
                        key=by_area)  # fmt: skip
            if len(ok) >= 2:
                return Fusion(head, (ok[0], ok[1]), False)
    return None


def need_text(target: Shadow, free: list[Card], areas: dict[str, int],
              shadows: list[Shadow]) -> str:  # fmt: skip
    """O que falta para a próxima tentativa do alvo, para o painel."""
    if target.species not in areas:
        return "área da espécie não lida"
    floor = areas[target.species] - MARGIN
    have = sum(1 for c in fodder(free, areas, shadows)
               if c.rank == target.rank and areas[c.species] >= floor)  # fmt: skip
    return f"{min(have, 2)} de 2 {RANK_CARDS[target.rank]} livres (área Nv {max(floor, 1)}+)"


def best_card(free: Iterable[Card], species: str, attr: str) -> Card | None:
    """A carta livre de maior raridade da espécie com o atributo."""
    mine = [c for c in free if c.species == species and c.attr == attr]
    return max(mine, key=lambda c: c.rank) if mine else None


class Slot(Protocol):
    phase: Phase

    @property
    def viewers(self) -> int: ...


@dataclass
class CardState:
    state: str = "parado"
    reason: str = ""
    since: str = field(default_factory=utcnow_iso)
    # O alvo da última olhada ("Formiga-Soldado") e o que falta para tentar.
    target: str = ""
    need: str = ""
    # As sombras da última leitura: espécie, raridade, atributo, ATK e as tentativas do keeper.
    shadows: list[dict[str, Any]] = field(default_factory=list)
    # A garantia de cada passagem como o jogo mostrou por último: {"Épico → Lendário": {"fails",
    # "of", "at"}}.
    passes: dict[str, dict[str, Any]] = field(default_factory=dict)
    fusions: int = 0  # nesta sessão do keeper
    ups: int = 0
    last: str = ""
    next_at: str = ""


class CardRunner:
    def __init__(
        self,
        settings: Settings,
        browser: Any,
        slot: Slot,
        store: StateStore,
        feed: MarketFeed,
        flags: FlagStore,
        ui_lock: asyncio.Lock,
        *,
        path: Path | None = None,
        listed_hunter: bool = True,
        busy_with: Callable[[], str | None] = lambda: None,
        clock: Callable[[], float] = time.time,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        rules: ModalRules | None = None,
        ui: Any = None,
    ) -> None:
        self._settings = settings
        # Regras de modal (as do código e as que o cérebro aprendeu), as mesmas das masmorras.
        self._ui = ui if ui is not None else CardsUI(browser, (rules or ModalRules()).as_arg)
        self._slot = slot
        self._store = store
        self._feed = feed
        self._flags = flags
        self._ui_lock = ui_lock
        self._path = path
        self._listed_hunter = listed_hunter
        self._busy_with = busy_with
        self._clock = clock
        self._sleep = sleep
        self.state = CardState()
        self.active = False
        self._loaded = False
        self._areas: dict[str, int] = {}
        # Tentativas do keeper por espécie e raridade: {"Formiga-Soldado": {"3": [tentou, subiu]}}.
        self._tries: dict[str, dict[str, list[int]]] = {}
        # A carta que saiu da sombra e ainda não voltou: {"species", "attr"}.
        self._pending: dict[str, str] | None = None
        self._next = 0.0
        self._seen: tuple[bool, str] | None = None
        self._wake = asyncio.Event()

    # --- o que as outras rotinas e o painel veem ------------------------------------------------

    def pause_reason(self) -> str | None:
        return "pausado: o keeper está fundindo cartas" if self.active else None

    def busy_reason(self) -> str | None:
        return "o keeper está fundindo cartas" if self.active else None

    def wait_for(self, busy_with: Callable[[], str | None]) -> None:
        self._busy_with = busy_with

    def wake(self) -> None:
        """Ligou ou trocou a escolha: a olhada não espera os 30 min."""
        self._next = 0.0
        self._wake.set()

    def status(self) -> dict[str, Any]:
        s = self.state
        return {"state": s.state, "reason": s.reason, "since": s.since, "active": self.active,
                "target": s.target, "need": s.need, "shadows": s.shadows, "passes": s.passes,
                "fusions": s.fusions, "ups": s.ups, "last": s.last,
                "next_at": s.next_at}  # fmt: skip

    # --- laço --------------------------------------------------------------------------------

    async def run(self) -> None:
        while True:
            delay = await self.tick()
            self._wake.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)

    async def tick(self) -> float:
        await self._load()
        reason = self._gate()
        if reason is not None:
            self.active = False
            if reason == FLAG_OFF:
                self._seen = None  # religar faz a olhada na hora
            waiting = reason != FLAG_OFF and self._base_gate() is None
            await self._set("esperando" if waiting else "parado", reason)
            return GATE_CHECK_S
        flags = self._flags.flags
        seen = (flags.cards, flags.cards_target)
        if seen != self._seen:
            self._next = 0.0  # ligou agora ou trocou a sombra escolhida
        now = self._clock()
        if self._next > now:
            return min(self._next - now, GATE_CHECK_S)
        try:
            delay = await self._session()
        except (PlaywrightError, TimeoutError) as exc:
            self.active = False
            await self._set("erro", f"tela interrompida: {explain(type(exc).__name__)}")
            delay = BUSY_RETRY_S
        self._seen = seen
        self._next = self._clock() + delay
        self.state.next_at = datetime.fromtimestamp(self._next, BRT).strftime("%H:%M")
        return min(delay, GATE_CHECK_S)

    def _base_gate(self) -> str | None:
        if self._settings.market_mode == "off":
            return "rotinas desligadas no servidor (MARKET_MODE=off)"
        if self._slot.phase is not Phase.JOGANDO:
            return f"keeper não está jogando ({self._slot.phase.value})"
        if not self._listed_hunter:
            return None
        hunter = self._feed.view.hunter
        if hunter is None:
            return "esperando o jogo dizer qual é o caçador"
        if hunter.casefold() not in self._settings.market_user_set:
            return f"o caçador {hunter} não está liberado"
        return None

    def _gate(self) -> str | None:
        base = self._base_gate()
        if base is not None:
            return base
        if not self._flags.flags.cards:
            return FLAG_OFF
        busy = self._busy_with()
        if busy is not None:
            return f"{busy}; as cartas esperam"
        if self._slot.viewers > 0:
            return "alguém na tela remota; as cartas esperam"
        return None

    # --- a sessão ----------------------------------------------------------------------------

    async def _session(self) -> float:
        async with self._ui_lock:
            screen = await self._ui.screen()
            if screen.afk:
                await self._set("parado", "o jogo perguntou se está aí (AFK): o robô não responde")
                return BUSY_RETRY_S
            if screen.modals or screen.windows:
                # Ninguém na tela remota (o portão confere): fecha o que sobrou, como as masmorras.
                cleared = await self._ui.clear()
                if cleared.detail:
                    await self._event(f"Cartas: janelas do jogo: {'; '.join(cleared.detail)}")
                screen = await self._ui.screen()
            if screen.afk:
                await self._set("parado", "o jogo perguntou se está aí (AFK): o robô não responde")
                return BUSY_RETRY_S
            if screen.modals or screen.windows:
                shown = "; ".join((*screen.modals, *screen.windows))[:120]
                await self._set("esperando", f"janela aberta no jogo ({shown}); as cartas esperam")
                return BUSY_RETRY_S
            self.active = True
            try:
                return await self._work()
            finally:
                self.active = False
                closed = await self._ui.close()
                if not closed.ok:
                    logger.warning("cards panel not closed: %s", closed.why)

    async def _work(self) -> float:
        await self._set("rodando", "lendo as sombras e as cartas")
        shadows, free = await self._read()
        if shadows is None or free is None:
            return BUSY_RETRY_S
        if self._pending is not None:
            shadows, free = await self._restore(shadows, free)
            if shadows is None or free is None:
                return BUSY_RETRY_S
        shadows, free = await self._equip_empty(shadows, free)
        if shadows is None or free is None:
            return BUSY_RETRY_S
        done = ups = 0
        built: dict[int, int] = {}
        while True:
            target, why = pick_target(shadows, self._flags.flags.cards_target)
            self._show(shadows, target)
            if target is None:
                self.state.need = ""
                await self._finish(done, ups, built, why)
                return CHECK_S
            if not await self._know_areas(target, free):
                return BUSY_RETRY_S
            step = plan(target, free, self._areas, shadows)
            if step is None:
                self.state.need = need_text(target, free, self._areas, shadows)
                await self._finish(done, ups, built, f"{target.species}: {self.state.need}")
                return CHECK_S
            if done >= MAX_FUSIONS:
                await self._finish(done, ups, built, "pausa no teto da olhada; continua em 1 min")
                return MORE_S
            fused = await (self._upgrade(target, step) if step.upgrade else self._build(step))
            if fused is None:
                return BUSY_RETRY_S
            done += 1
            ups += fused.up
            if not step.upgrade:
                built[step.principal.rank] = built.get(step.principal.rank, 0) + 1
            shadows, free = await self._read()
            if shadows is None or free is None:
                return BUSY_RETRY_S

    async def _read(self) -> tuple[list[Shadow] | None, list[Card] | None]:
        read = await self._ui.read()
        if not read.result.ok:
            await self._set("erro", f"painel das cartas: {say(read.result.why)}")
            return None, None
        for rank, (fails, of) in read.passes.items():
            self.state.passes[passage(rank)] = {"fails": fails, "of": of, "at": utcnow_iso()}
        return read.shadows, read.free

    async def _know_areas(self, target: Shadow, free: list[Card]) -> bool:
        """O nível da área das espécies em jogo (pela busca do Álbum; gravado, não muda)."""
        names = sorted({target.species, *(c.species for c in free)} - set(self._areas))
        if not names:
            return True
        result, found = await self._ui.areas(names)
        if not result.ok:
            await self._set("erro", f"álbum das cartas: {say(result.why)}")
            return False
        self._areas.update(found)
        await self._save()
        return True

    async def _build(self, step: Fusion) -> Fused | None:
        p = step.principal
        await self._set("rodando", f"fundindo {RANK_CARDS[p.rank]}: {p.species} {p.attr}")
        fused = await self._ui.fuse(p, step.materials)
        if not fused.ok:
            await self._set("erro", f"fusão: {say(fused.why)}")
            return None
        self._note_pass(p.rank, fused)
        return fused

    async def _upgrade(self, target: Shadow, step: Fusion) -> Fused | None:
        name, rank = target.species, target.rank
        await self._set("rodando", f"tentando {name} {passage(rank)}")
        self._pending = {"species": name, "attr": target.attr}
        await self._save()
        out = await self._ui.unequip(name)
        if not out.ok:
            self._pending = None
            await self._save()
            await self._set("erro", f"tirar a carta de {name}: {say(out.why)}")
            return None
        fused = await self._ui.fuse(step.principal, step.materials)
        back = rank + 1 if fused.up else rank
        put = await self._ui.equip(name, back, target.attr)
        if not put.ok and fused.ok:
            # A carta nova (ou a mesma) não voltou: a próxima olhada tenta pela melhor livre.
            await self._event(f"Cartas: a carta de {name} ficou fora da sombra "
                              f"({say(put.why)}); volta na próxima olhada")  # fmt: skip
        if put.ok:
            self._pending = None
            await self._save()
        if not fused.ok:
            if not put.ok:
                await self._event(f"Cartas: a carta de {name} ficou fora da sombra; volta na "
                                  "próxima olhada")  # fmt: skip
            await self._set("erro", f"fusão de {name}: {say(fused.why)}")
            return None
        self._note_pass(rank, fused)
        tally = self._tries.setdefault(name, {}).setdefault(str(rank), [0, 0])
        tally[0] += 1
        tally[1] += 1 if fused.up else 0
        await self._save()
        chance = f"{fused.chance}%" if fused.chance >= 0 else "?"
        if fused.up:
            text = f"Cartas: {name} subiu para {rank_name(rank + 1)} ({target.attr}, {chance})"
        else:
            text = (f"Cartas: {name} ficou no {rank_name(rank)} (falhou com {chance}; "
                    f"{passage(rank)}: {self._pass_text(rank)})")  # fmt: skip
        self.state.last = text.removeprefix("Cartas: ")
        await self._event(text)
        return fused

    async def _restore(self, shadows: list[Shadow], free: list[Card]
                       ) -> tuple[list[Shadow] | None, list[Card] | None]:  # fmt: skip
        """A carta que saiu da sombra numa sessão interrompida volta (a melhor livre dela)."""
        pend = self._pending or {}
        name, attr = pend.get("species", ""), pend.get("attr", "")
        here = next((s for s in shadows if s.species == name), None)
        if here is None or here.card:
            self._pending = None
            await self._save()
            return shadows, free
        best = best_card(free, name, attr)
        if best is None:
            await self._set("erro", f"a carta de {name} saiu da sombra e não está entre as livres")
            return None, None
        put = await self._ui.equip(name, best.rank, attr)
        if not put.ok:
            await self._set("erro", f"pôr de volta a carta de {name}: {say(put.why)}")
            return None, None
        self._pending = None
        await self._save()
        await self._event(f"Cartas: a carta {rank_name(best.rank)} de {name} voltou para a "
                          "sombra")  # fmt: skip
        return await self._read()

    async def _equip_empty(self, shadows: list[Shadow], free: list[Card]
                           ) -> tuple[list[Shadow] | None, list[Card] | None]:  # fmt: skip
        """Sombra vazia com carta de ATK livre da espécie: entra a melhor."""
        changed = False
        for s in shadows:
            best = None if s.card else best_card(free, s.species, "ATK")
            if best is None:
                continue
            put = await self._ui.equip(s.species, best.rank, "ATK")
            if not put.ok:
                await self._event(f"Cartas: a carta de ATK de {s.species} não entrou na sombra "
                                  f"({say(put.why)})")  # fmt: skip
                continue
            changed = True
            await self._event(f"Cartas: carta {rank_name(best.rank)} de ATK equipada na sombra "
                              f"{s.species}")  # fmt: skip
        return await self._read() if changed else (shadows, free)

    async def _finish(self, done: int, ups: int, built: dict[int, int], why: str) -> None:
        if done:
            self.state.fusions += done
            self.state.ups += ups
            if built:
                parts = " · ".join(f"{n} de {RANK_CARDS[r]}" for r, n in sorted(built.items()))
                await self._event(f"Cartas: {done} fusões nesta olhada ({ups} subiram): {parts}")
        await self._save()  # as sombras lidas: a caixa do painel lista mesmo depois de reiniciar
        await self._set("esperando", why)

    # --- o que fica gravado e o que o painel mostra ---------------------------------------------

    def _note_pass(self, rank: int, fused: Fused) -> None:
        """A garantia da passagem depois desta fusão: o sucesso zera as falhas seguidas."""
        fails = 0 if fused.up else fused.fails + 1
        of = fused.of if fused.of > 0 else 10
        self.state.passes[passage(rank)] = {"fails": fails, "of": of, "at": utcnow_iso()}

    def _pass_text(self, rank: int) -> str:
        p = self.state.passes.get(passage(rank))
        if not p:
            return "garantia não lida"
        nxt = int(p["fails"]) + 1
        of = int(p["of"])
        return "a próxima é garantida" if nxt >= of else f"próxima é a tentativa {nxt} de {of}"

    def _show(self, shadows: list[Shadow], target: Shadow | None) -> None:
        self.state.target = target.species if target is not None else ""
        rows = []
        for s in shadows:
            tally = self._tries.get(s.species, {})
            tried = sum(t[0] for t in tally.values())
            upped = sum(t[1] for t in tally.values())
            now = tally.get(str(s.rank), [0, 0]) if s.card else [0, 0]
            open_pass = s.card and s.rank < TOP
            seen = self.state.passes.get(passage(s.rank)) if open_pass else None
            rows.append({"species": s.species, "rank": s.rank, "rank_name": rank_name(s.rank),
                         "attr": s.attr, "atk": s.atk, "passage": passage(s.rank) if s.card else "",
                         "tries": now[0], "ups": now[1], "tries_all": tried, "ups_all": upped,
                         "guarantee": self._pass_text(s.rank) if open_pass else "",
                         "next_try": int(seen["fails"]) + 1 if seen else None,
                         "of": int(seen["of"]) if seen else None})  # fmt: skip
        self.state.shadows = rows

    async def _load(self) -> None:
        if self._loaded:
            return
        self._loaded = True
        if self._path is None:
            return
        try:
            raw = json.loads(await asyncio.to_thread(self._path.read_text, encoding="utf-8"))
        except FileNotFoundError:
            return
        except (OSError, ValueError):
            logger.warning("%s ilegível; as cartas começam do zero", self._path.name)
            return
        if not isinstance(raw, dict):
            return
        areas = raw.get("areas")
        if isinstance(areas, dict):
            self._areas = {str(k): v for k, v in areas.items()
                           if isinstance(v, int) and not isinstance(v, bool) and v > 0}  # fmt: skip
        tries = raw.get("tries")
        if isinstance(tries, dict):
            for name, by_rank in tries.items():
                if not isinstance(by_rank, dict):
                    continue
                for rank, pair in by_rank.items():
                    if (isinstance(pair, list) and len(pair) == 2
                            and all(isinstance(n, int) and n >= 0 for n in pair)):  # fmt: skip
                        self._tries.setdefault(str(name), {})[str(rank)] = [pair[0], pair[1]]
        passes = raw.get("passes")
        if isinstance(passes, dict):
            for name, p in passes.items():
                if (
                    isinstance(p, dict)
                    and isinstance(p.get("fails"), int)
                    and isinstance(p.get("of"), int)
                ):
                    self.state.passes[str(name)] = {"fails": p["fails"], "of": p["of"],
                                                    "at": str(p.get("at") or "")}  # fmt: skip
        shadows = raw.get("shadows")
        if isinstance(shadows, list):
            self.state.shadows = [s for s in shadows if isinstance(s, dict)]
        pend = raw.get("pending")
        if isinstance(pend, dict) and isinstance(pend.get("species"), str):
            self._pending = {"species": pend["species"], "attr": str(pend.get("attr") or "")}

    async def _save(self) -> None:
        if self._path is None:
            return
        payload = {"areas": self._areas, "tries": self._tries, "passes": self.state.passes,
                   "shadows": self.state.shadows, "pending": self._pending}  # fmt: skip
        try:
            await asyncio.to_thread(write_json_atomic, self._path, payload)
        except OSError as exc:
            logger.warning("cards file not saved: %s", type(exc).__name__)

    async def _set(self, state: str, reason: str) -> None:
        if (state, reason) == (self.state.state, self.state.reason):
            return
        self.state.state = state
        self.state.reason = reason
        self.state.since = utcnow_iso()
        if state == "erro":
            await self._event(f"Cartas: {reason}")

    async def _event(self, text: str) -> None:
        await self._store.add_event("cartas", text)
