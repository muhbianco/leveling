"""Rotina de masmorras: gasta todas as chaves da bolsa, as de Pedra de Encantamento primeiro.

Pedido do dono (29/11): "assim que o boss morrer, sai da dg e já starta uma chave nova", porque no
fim da masmorra pode nascer um Portal Vermelho que prende o personagem por mais de 1 min.
- Chefe de chave (sozinho): entra com MAX lutas seguidas e a opção do jogo "Pular o Portal Vermelho
  nas chaves" ligada (30/12), e o jogo emenda uma luta na outra: chefe morto, "Voltando para a
  cidade em 4 s", a próxima chave. Antes a rotina saía e entrava de novo a cada chave (~16 s por
  chave além da luta), e o "Sair" que caía junto com a luta seguinte travava a entrada. Portal
  aberto mesmo assim (a opção não pegou): sai e entra de novo.
- Masmorra em grupo (Colmeia, Exército…): o "Auto-masmorra" encadeia as corridas sozinho, sem
  portal no meio; só sai se aparecer Portal Vermelho.
- Saiu da masmorra sem a rotina e ainda há chave = alguém saiu (o dono pela tela remota): a rotina
  desliga a própria chave e avisa (melhoria sobre a trade 1, que já parava nesse caso).
- AFK ou modal desconhecido: para sem clicar. Nunca responde anti-AFK.
- Personagem numa caçada comum (29/11: a rotina confundiu a caçada do dono em grupo com masmorra
  e tirou o personagem dela): com chave na bolsa, guarda a caçada (`hunt-return.json` do slot,
  sobrevive a reinício), sai, gasta as chaves e volta para ela.
- A chave do painel é "gaste todas as chaves agora" (dono, 30/11): acabaram as chaves, o herói volta
  para a caçada do grupo ("Ir para a caçada do grupo") e a rotina DESLIGA a própria chave. Ligada
  sem chave nenhuma, desliga na hora sem mexer no personagem. Para gastar as chaves que chegarem
  depois (a rotina de mercado compra até 200), é só ligar de novo.
- Masmorras Dimensionais (aba própria do painel, Nv 351+; aprendidas na tela em 03/12, todas na
  lista desde 20/12): são masmorras em grupo como a Colmeia (3 ondas e o chefe, o auto-masmorra
  encadeia com "corrida N" no HUD). Gastas depois das de Pedra, a mais alta primeiro, só com a porta
  aberta e com o herói no nível dos monstros (a entrada + `DIM_MARGIN`); a chave das outras fica na
  bolsa, o painel mostra quantas e o aviso do fim diz por quê. Portal Vermelho: sai e entra de novo,
  como nas outras em grupo (dono, 20/12: "se tiver portal vermelho, o keeper pula").
Enquanto gasta chave de chefe, a rotina de mercado fica pausada (a abertura do chefe fecha as
janelas do jogo a cada luta, e uma ordem ficaria pela metade). Na masmorra em grupo, inclusive nas
Dimensionais, o auto-masmorra encadeia sozinho e a rotina só olha o HUD: o mercado segue olhando
(dono, 03/12: "com o mercado funcionando e fazendo masmorra, menos motivo pra eu logar"). Feito na
tela em 03/12: mercado e correio abertos com o herói dentro da Cripta Sem Eco, corridas em 68-72 s
como sem eles. Cada olhada do HUD passa pelo lock da tela, para nunca ver (nem fechar pelo Esc) um
modal que o mercado abriu no meio de um passo dele. Revisão de 03/12: a leitura que abre cada passo
também passa pelo lock, a pausa volta assim que a rotina vai clicar no fim da masmorra (o mercado
que estava na fila da tela não entra) e o tempo na fila não conta no prazo da corrida.
Desde 01/12 toda vaga tem a rotina, mas só uma vaga faz masmorra por vez (`app.routines.turn`): a
chave ligada primeiro tem a vez, e as outras vagas esperam sem clicar.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from collections.abc import Awaitable, Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Protocol

from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market import model
from app.market.feed import MarketFeed
from app.market.ledger import Ledger
from app.market.modals import ModalRules
from app.policy import Phase
from app.reasons import explain, say
from app.routines.dungeon_ui import (
    TAB_DIMENSIONAL,
    DungeonUI,
    HudState,
    HuntSpot,
    Node,
    spot_tab,
)
from app.routines.flags import FlagStore
from app.state import StateStore, utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)

# Ordem: as 4 que dão Pedra de Encantamento (laboratório de 29/11), depois a ordem da trade 1;
# masmorra que não está na lista vem antes da Rei da Ruína (Nv 5), que fica por último.
STONE_DUNGEONS = ("Ogro Tirano", "Matriarca Tumular", "Minotauro do Labirinto", "Colosso Glacial")
# Masmorras Dimensionais que a rotina gasta, a mais alta primeiro. 03/12 (dono: "vamos fazer a
# masmorra dimensional do level 351"): a Cripta Sem Eco, feita na tela com o herói sozinho no
# Nv 396, ~68 s a corrida. 20/12 (dono: "ensina o keeper a fazer masmorra dimensional tbm.
# adiciona essas chaves nas contagens e no painel"): as seis da aba (lidas na tela com o herói no
# Nv 539), todas "MASMORRA EM GRUPO" de 3 ondas, 1-5 caçadores, monstros 15 níveis acima da
# entrada. O Ninho do Wyrm Estilhaçado (entrada 505, monstros 520) foi feito na tela: 3 corridas
# sozinho com o auto-masmorra, 41 a 52 s cada, "Auto-masmorra · corrida N" no HUD, e no fim o
# popup "MASMORRA CONCLUÍDA!" com o herói de volta à caçada de antes.
DIMENSIONAL = (
    "Cemitério dos Dragões Anciões",  # entrada 585, Fenda III
    "Fornalha da Brecha",  # 545, Fenda III
    "Ninho do Wyrm Estilhaçado",  # 505, Fenda II
    "Abismo do Eclipse",  # 440, Fenda II
    "Observatório do Tempo Quebrado",  # 395, Fenda I
    "Cripta Sem Eco",  # 351, Fenda I
)
# A chave é gasta ao começar a corrida e não volta se o herói não fechar: só com o herói no nível
# dos monstros (a entrada + 15). A porta abre no nível de entrada, e a Fornalha da Brecha (545,
# monstros 560) já abriria com o herói no 545. Nível do herói não lido: vale só a porta do jogo.
DIM_MARGIN = 15
PRIORITY = (
    *STONE_DUNGEONS,
    *DIMENSIONAL,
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
UNKNOWN = "?"  # a masmorra em que o herói já estava, sem o nome lido
GROUP_HUD = "Auto-masmorra"  # o contador da masmorra em grupo; o de chefe é "Chefe automático"
FLAG_OFF = "rotina de masmorras desligada no painel"
# Por que a viagem acabou, nos avisos da volta: o fim normal, ou o dono desligou a chave no meio
# (30/11: a volta depois de desligar avisava "chaves gastas" com 39 chaves na bolsa).
KEYS_SPENT = "chaves gastas"
TURNED_OFF = "chave desligada no painel"
# A mina vermelha na vez (dono, 08/12: "as 4 da manha, vc pausa todas as rotinas e faca somente
# mineracao, ateh acabar. depois volte as rotinas que ja estavam"): as masmorras terminam a viagem
# como ao desligar a chave, mas a chave fica ligada e elas voltam quando a mina acabar.
MINE_TURN = "vez da mina"
# O jogo não deixou entrar nem depois da recarga (30/12, vaga 4): a viagem acaba com chave na bolsa.
NO_ENTRY = "o jogo não deixa entrar na masmorra"
NO_KEYS_CHECK_S = 300.0
POLL_S = 1.0
ENTER_CONFIRM_S = 10.0
OUT_GRACE_S = 6.0
BOSS_TIMEOUT_S = 180.0
GROUP_RUN_TIMEOUT_S = 300.0
# Entradas seguidas sem o herói entrar. 30/12, vaga 4: o "Sair" caiu bem quando a luta seguinte da
# série começava; o herói voltou à cidade e o servidor ficou com "uma tentativa de chefe em
# andamento". Cada entrada era recusada, e a rotina repetiu a cada 21 s por mais de 6 h. No limite,
# recarrega o jogo (uma vez por entrada que deu certo); se não resolver, volta para a caçada.
MAX_ENTER_FAILS = 3
# Quanto espera para recarregar (tela remota aberta, jogo sem responder) antes de voltar à caçada.
RELOAD_WAIT_S = 600.0
RELOAD_WHY = "a entrada da masmorra travou"
RUN_RE = re.compile(r"(?:corrida|luta) (\d+)")
# Entre duas lutas da série o herói passa pela cidade com o contador no HUD; quanto a próxima pode
# demorar a começar antes de a rotina voltar a agir.
NEXT_FIGHT_S = 20.0
# Chefe morto e o jogo não levou o herói para a cidade (a conta do HUD é de uns 5 s): a rotina sai.
STAYED_S = 30.0
# Como a janela "Resultado das lutas automáticas" diz que a série acabou (textos do jogo).
# Só o que está em GOES_ON (ou a última luta vencida) deixa a rotina entrar de novo: sem o motivo na
# tela, uma derrota viraria uma chave perdida por entrada, até a bolsa acabar.
RESULT = re.compile(r"Resultado d(?:o chefe|as lutas automáticas)", re.IGNORECASE)
GOES_ON = re.compile(
    r"Acabaram as chaves|conexão caiu|sessão foi interrompida|servidor reiniciou"
    r"|Todas as lutas pedidas|não pôde começar",
    re.IGNORECASE,
)
# O jogo não abre a janela de resultado com o herói morto, e ele fica 10 s assim.
DEAD_WAIT_MS = 12_000
LEFT_BY_HAND = re.compile(r"Você (saiu da dungeon|parou as lutas)", re.IGNORECASE)
DEFEATED = re.compile(r"Terminou com uma derrota", re.IGNORECASE)
# A chave do painel desliga sozinha no fim (30/11), então qualquer chave vale para sair da caçada:
# não há mais o risco de sair a cada chave que cai na caçada (era o motivo do mínimo de 5).
MIN_KEYS_TO_LEAVE_HUNT = 1
LEAVE_CONFIRM_S = 15.0
RETURN_CONFIRM_S = 20.0
# Reinício no meio do auto-masmorra (21/12, vaga 1: o deploy reabriu o jogo às 14:28 com 74
# chaves por gastar): o herói volta numa masmorra com o "Sair" do HUD e sem o contador do
# auto-masmorra, e ela parece uma caçada fora dos atlas. Com a volta guardada (a viagem estava em
# andamento), é a masmorra: espera ela acabar sem clicar em Sair (sair gastaria a chave à toa), por
# até 10 min; depois disso, sai como de uma caçada.
IN_FLIGHT = (
    "o jogo reabriu no meio de uma masmorra: espero ela acabar sem sair (sair perde a chave)"
)
IN_FLIGHT_MAX_S = 600.0
IN_FLIGHT_POLL_S = 5.0
MAX_RETURN_FAILS = 3


class Slot(Protocol):
    phase: Phase

    # Quantos estão na tela remota (02/12: com o dono vendo, modal pode ser dele e não fecha pelo
    # Esc).
    @property
    def viewers(self) -> int: ...

    # O servidor do jogo está mandando dados agora (30/12: no silêncio, a entrada sem resposta não
    # diz nada da masmorra, e o dono pode estar entrando em outro aparelho).
    @property
    def answering(self) -> bool: ...


def kept_why(node: Node) -> str | None:
    """Por que a chave deste nó fica na bolsa (None = a rotina gasta, ou não há chave). Só as
    Dimensionais têm porta e margem: fora da lista, porta fechada (`data-state` locked = nível ou
    Fenda que o herói ainda não alcança) ou herói abaixo do nível dos monstros."""
    if node.keys <= 0 or node.tab != TAB_DIMENSIONAL:
        return None
    if node.name not in DIMENSIONAL:
        return "Masmorra Dimensional fora da lista da rotina"
    if node.state == "locked":
        return "porta fechada"
    if node.hero and node.entry and node.hero < node.entry + DIM_MARGIN:
        return f"herói Nv {node.hero} abaixo dos monstros (Nv {node.entry + DIM_MARGIN})"
    return None


def spendable(node: Node) -> bool:
    """A rotina gasta a chave deste nó?"""
    return node.keys > 0 and kept_why(node) is None


def kept_keys(nodes: list[Node]) -> dict[str, int]:
    """As chaves que ficam na bolsa, por masmorra (o painel mostra ao lado das gastáveis)."""
    return {n.name: n.keys for n in nodes if kept_why(n) is not None}


def left_out(nodes: list[Node]) -> str:
    """As chaves que ficam na bolsa por estarem fora de `spendable`, para o aviso do fim (vazio
    sem nenhuma): senão o painel diria "nenhuma chave" com chave de Dimensional sobrando."""
    kept = [(n, why) for n in nodes if (why := kept_why(n)) is not None]
    if not kept:
        return ""
    names = "; ".join(f"{n.keys} de {n.name}: {why}" for n, why in kept)
    return f" (ficam {names})"


def order_dungeons(nodes: list[Node]) -> list[Node]:
    """As masmorras com chave que a rotina gasta, na ordem de gasto."""

    def rank(node: Node) -> tuple[int, int]:
        if node.name in PRIORITY:
            return (0, PRIORITY.index(node.name))
        if node.name == LAST:
            return (2, 0)
        return (1, 0)

    return sorted((n for n in nodes if spendable(n)), key=rank)


@dataclass
class DungeonState:
    state: str = "parado"
    reason: str = ""
    since: str = field(default_factory=utcnow_iso)
    current: str | None = None
    kind: str = ""
    keys: dict[str, int] = field(default_factory=dict)
    # As chaves que ficam na bolsa (Dimensional trancada ou acima do herói; 20/12).
    kept: dict[str, int] = field(default_factory=dict)
    done: dict[str, int] = field(default_factory=dict)
    portals: int = 0
    stones: int = 0
    hud: str = ""
    last_loot: str = ""
    return_to: str = ""


def _read_spot(path: Path) -> HuntSpot | None:
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        logger.warning("%s ilegível; a volta para a caçada fica sem destino", path.name)
        return None
    if not isinstance(raw, dict):
        return None
    op, dif, name = raw.get("op"), raw.get("dif"), raw.get("name")
    if not isinstance(op, str) or not isinstance(dif, str) or bool(op) != bool(dif):
        return None
    return HuntSpot(op, dif, name if isinstance(name, str) and name else op,
                    spot_tab(raw.get("tab")))  # fmt: skip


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
        spot_path: Path | None = None,
        rules: ModalRules | None = None,
        blocked_by: Callable[[], int | None] = lambda: None,
        listed_hunter: bool = True,
        busy_with: Callable[[], str | None] = lambda: None,
        reload: Callable[[str], Awaitable[bool]] | None = None,
    ) -> None:
        self._settings = settings
        # Pede ao supervisor para recarregar o jogo da vaga, com o motivo (`_cannot_enter`); False =
        # agora não dá.
        self._reload = reload
        # Outra rotina com o herói (a mina vermelha, 08/12): as masmorras esperam.
        self._busy_with = busy_with
        # Uma vaga por vez nas masmorras (dono, 01/12): a vaga que tem a vez, quando é outra.
        self._blocked_by = blocked_by
        # Na vaga do mercado, só o caçador de MARKET_GAME_USERS; nas outras a chave é do jogador da
        # vaga, que liga as masmorras da própria conta pelo painel dele.
        self._listed_hunter = listed_hunter
        self._spot_path = spot_path
        self._spot: HuntSpot | None = None
        self._spot_loaded = False
        self._return_fails = 0
        self._spent_from_town = False
        # Desde quando o herói está na masmorra sem o contador (IN_FLIGHT); None fora disso.
        self._in_flight_since: float | None = None
        # Regras de modal (as do código e as que o cérebro aprendeu), as mesmas do mercado.
        self._ui = DungeonUI(browser, (rules or ModalRules()).as_arg)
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
        self._reloaded = False  # já recarregou o jogo desde a última entrada que deu certo
        self._giving_up = False  # não entra nem recarregando: falta só voltar para a caçada
        self._stuck_since: float | None = None  # desde quando espera para poder recarregar
        self._target = ""  # a última entrada pedida (a que só se confirma no passo seguinte)
        self._skip_told = False  # já avisou que ligou a opção de pular o portal
        self._fighting = False  # a rotina parou no meio de uma luta de chefe que ela começou
        # Acompanhando uma masmorra em grupo: o auto-masmorra encadeia e a rotina só olha o HUD
        # (03/12). Nesse trecho o mercado não pausa.
        self._hands_off = False
        self._last_event = ""
        # Chaves de Dimensional fora da lista já avisadas nesta viagem (um aviso só, não a cada
        # tentativa de voltar para a caçada).
        self._left_told = ""

    def pause_reason(self) -> str | None:
        """Para o mercado: pausado enquanto esta rotina clica (abrir o painel, entrar, sair, chefe
        de chave). Acompanhando o auto-masmorra de uma masmorra em grupo, não pausa."""
        if not self.active or self._hands_off:
            return None
        return "pausado: a rotina de masmorras está gastando chaves"

    def busy_reason(self) -> str | None:
        """Para o Trono (01/01): a viagem inteira, também na cidade entre duas masmorras e no
        instante em que um pedido estourou (o `active` cai, e a volta segue guardada). Entrar no
        meio dela punha as duas rotinas no mesmo herói, e a volta das masmorras o levava sem as
        peças."""
        # A última luta pode acabar sem a rotina ver, e `_fighting` fica de pé: só vale com a chave
        # ligada.
        fighting = self._fighting and self._flags.flags.dungeons
        if self.active or self._spot is not None or self._spent_from_town or fighting:
            return "masmorras gastando chaves"
        if not self._spot_loaded and self._spot_path is not None and self._base_gate() is None:
            return "masmorras lendo a viagem guardada"
        return None

    async def run(self) -> None:
        while True:
            delay = await self.tick()
            await self._sleep(delay)

    async def tick(self) -> float:
        reason = self._gate()
        cause = self._wind_cause(reason)
        if cause is not None:
            # Desligada no painel com a viagem pela metade (dono, 30/11: "vou parar a masmorra,
            # acompanha se ele volta pra caçada"), ou a vez da mina vermelha: termina a viagem
            # antes de parar.
            try:
                wound = await self._wind_down(cause)
            except (PlaywrightError, TimeoutError) as exc:
                self.active = False
                await self._set("erro", f"tela interrompida: {explain(type(exc).__name__)}")
                return GATE_CHECK_S
            if wound is not None:
                return wound
        if reason is not None:
            self.active = False
            if reason == FLAG_OFF or cause == MINE_TURN:  # a viagem acabou, ou acaba para a mina
                self._fresh_start()
            elif self._slot.phase is not Phase.JOGANDO:
                # A sessão nova pode ter destravado a entrada: tenta de novo, sem outra recarga.
                self._fails, self._giving_up, self._stuck_since = 0, False, None
            # A vez da mina é espera, não parada: a chave segue ligada.
            await self._set("esperando" if cause == MINE_TURN else "parado", reason)
            return GATE_CHECK_S
        try:
            return await self._step()
        except (PlaywrightError, TimeoutError) as exc:
            self.active = False
            await self._set("erro", f"tela interrompida: {explain(type(exc).__name__)}")
            return GATE_CHECK_S

    def _fresh_start(self) -> None:
        """A conta das entradas que falharam começa do zero: entrou, ou a viagem acabou."""
        self._fails, self._stuck_since = 0, None
        self._reloaded = self._giving_up = False

    def _gate(self) -> str | None:
        base = self._base_gate()
        if base is not None:
            return base
        if not self._flags.flags.dungeons:
            return FLAG_OFF
        busy = self._busy_with()
        if busy is not None:
            return f"{busy}; as masmorras esperam"
        holder = self._blocked_by()
        if holder is not None:
            return f"masmorra ligada na instância {holder}: uma vaga por vez"
        return None

    def _wind_cause(self, reason: str | None) -> str | None:
        """Por que a viagem pela metade termina agora: a chave desligada ou a vez da mina."""
        if reason is None or self._base_gate() is not None:
            return None
        if reason == FLAG_OFF:
            return TURNED_OFF
        if self._busy_with() is not None:
            return MINE_TURN
        return None

    def _base_gate(self) -> str | None:
        """O que impede qualquer clique, com a chave do painel ligada ou não."""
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

    async def _hud(self) -> HudState:
        """Estado do HUD depois de fechar os modais só informativos (o "De volta do Coliseu" da
        liga automática, que abre sozinho) e, sem ninguém na tela remota, os sem regra pelo Esc
        (02/12). AFK nunca é tocado; o modal que o Esc não fechar fica e para."""
        hud = await self._ui.state()
        if hud.afk or not hud.modals:
            return hud
        closed = await self._ui.close_modals(esc=self._slot.viewers == 0)
        if not closed.detail:
            return hud
        await self._event(f"Masmorras: janelas do jogo: {'; '.join(closed.detail)}")
        return await self._ui.state()

    async def _step(self) -> float:
        await self._load_spot()
        # A leitura que abre o passo também espera a vez na tela (revisão de 03/12): o mercado pode
        # estar no meio de uma olhada (a chave ligada agora, ou a olhada que começou durante o
        # auto-masmorra), e o `_hud` fecharia pelo Esc um modal dele.
        async with self._ui_lock:
            if self._busy_with() is not None:
                return 1.0  # outra rotina pegou o herói enquanto esta esperava a tela
            hud = await self._hud()
        if hud.afk:
            self.active = False
            await self._set("parado", "o jogo perguntou se está aí (AFK): o robô não responde")
            return GATE_CHECK_S
        if hud.modals:
            self.active = False
            await self._set("parado", f"modal aberto no jogo: {'; '.join(hud.modals)}")
            return GATE_CHECK_S
        if hud.in_arena and not hud.in_dungeon:
            # Luta do Coliseu (liga automática, 01/12): o HUD some e o herói não está na caçada
            # nem na cidade. Sair, entrar ou voltar agora mexeria no Coliseu: espera a luta acabar.
            self.active = False
            await self._set("esperando", "herói numa luta do Coliseu; as masmorras esperam")
            return GATE_CHECK_S
        if hud.in_mine:
            # Na mina (a rotina da mina vermelha ou o dono no portal azul, 08/12): sair dela perde o
            # bilhete. Espera o herói sair.
            self.active = False
            await self._set("esperando", "herói na mina; as masmorras esperam")
            return GATE_CHECK_S
        if not hud.in_hunt or hud.in_dungeon:
            self._in_flight_since = None
        if self._giving_up and not hud.in_dungeon:
            if hud.in_hunt:  # chegou depois do prazo de uma volta, ou o dono levou o herói
                return await self._back((self._spot or HuntSpot("", "", "")).where, NO_ENTRY)
            async with self._ui_lock:
                return await self._go_back(self._spot, NO_ENTRY)
        if (hud.in_hunt and self._in_flight_since is not None
                and self._clock() - self._in_flight_since < IN_FLIGHT_MAX_S):  # fmt: skip
            self.active = True
            await self._set("rodando", IN_FLIGHT)
            return IN_FLIGHT_POLL_S
        if hud.in_hunt and hud.in_dungeon:
            # Já dentro (reinício do keeper no meio, ou o dono entrou): acompanha até o fim.
            self.active = True
            self._fresh_start()  # entrou, afinal
            kind = "grupo" if GROUP_HUD in hud.hud else "chefe"
            await self._set("rodando", "acompanhando a masmorra em andamento")
            if kind == "chefe":
                await self._take_over()
                await self._follow(self._target or UNKNOWN, kind, None)
            else:
                await self._follow(self._target or self.state.current or UNKNOWN, kind, None)
            return 1.0
        if hud.in_hunt:
            return await self._from_hunt()
        if hud.in_dungeon and GROUP_HUD not in hud.hud:
            # Na cidade entre duas lutas da série (um passo interrompido): a próxima começa sozinha.
            self.active = True
            await self._set("rodando", "esperando a próxima luta da série")
            if await self._wait_hud(lambda s: s.in_hunt, NEXT_FIGHT_S):
                return 1.0
            await self._ui.stop_auto()
        async with self._ui_lock:
            if self._busy_with() is not None:
                return 1.0
            opened, nodes = await self._ui.open_dungeons()
            if not opened.ok:
                await self._ui.close_panel()
                await self._set("erro", f"tela das masmorras: {say(opened.why)}")
                return GATE_CHECK_S
            self.state.keys = {n.name: n.keys for n in nodes if spendable(n)}
            self.state.kept = kept_keys(nodes)
            queue = order_dungeons(nodes)
            if not queue:
                await self._ui.close_panel()
                kept = left_out(nodes)
                if self._spot is None and not self._spent_from_town:
                    await self._finish("sem chaves", f"nenhuma chave na bolsa{kept}")
                    return GATE_CHECK_S
                if kept and kept != self._left_told:
                    self._left_told = kept
                    await self._event(f"Masmorras: {KEYS_SPENT}{kept}")
                return await self._go_back(self._spot)
            target = queue[0]
            self.active = True
            await self._set("rodando", f"entrando em {target.name} ({target.keys} chaves)")
            if self._spot is None:
                self._spent_from_town = True
            self._target = target.name
            entered = await self._ui.enter(target.name, target.tab)
            if not entered.ok:
                await self._ui.close_panel()
        if not entered.ok:
            return await self._cannot_enter(target, say(entered.why, " ".join(entered.detail[:1])))
        if entered.detail[2:]:
            # Modal inesperado logo depois de entrar: não insiste.
            await self._stop(f"modal depois de entrar: {'; '.join(entered.detail[2:])}")
            return GATE_CHECK_S
        if not await self._wait_inside():
            return await self._cannot_enter(target, "cliquei em entrar e o herói ficou onde estava")
        self._fresh_start()
        self._left_told = ""
        if entered.note == "pular_portal" and not self._skip_told:
            self._skip_told = True
            await self._event(
                "Masmorras: liguei no jogo a opção Pular o Portal Vermelho nas chaves"
            )
        if entered.why != "grupo":
            self.state.keys[target.name] = target.keys - 1  # a da primeira luta já saiu
        await self._follow(target.name, entered.why or "chefe", target.keys)
        return 1.0

    async def _take_over(self) -> None:
        """A série de chefe que já estava em andamento (o dono começou pela tela e ligou a chave)
        vira a viagem da rotina: ela a para e volta para a caçada como se tivesse entrado. O nome
        vem do painel: é por ele que o fim da série confere as chaves."""
        if self._spot is None:
            self._spent_from_town = True
        for _ in range(3):
            if self._target:
                return
            async with self._ui_lock:
                opened, nodes = await self._ui.open_dungeons()
                await self._ui.close_panel()
            if opened.ok:
                self.state.keys = {n.name: n.keys for n in nodes if spendable(n)}
                self._target = next((n.name for n in nodes if n.state == "live"), "")
            if self._target:
                return
            # O painel só marca a masmorra durante a luta, e ela acabou enquanto ele abria: olha de
            # novo na próxima.
            if not await self._wait_hud(lambda s: s.in_hunt, NEXT_FIGHT_S):
                return

    async def _cannot_enter(self, target: Node, why: str) -> float:
        """O herói não entrou. Tenta de novo até `MAX_ENTER_FAILS`; aí recarrega o jogo uma vez e,
        se nem assim, desiste das masmorras e volta para a caçada: parado na cidade ele não ganha
        nada. Com alguém na tela remota o jogo não recarrega sozinho: espera até `RELOAD_WAIT_S`."""
        async with self._ui_lock:
            hud = await self._ui.state()
        if hud.in_hunt:  # entrou depois do prazo: o próximo passo acompanha
            return 1.0
        if not self._slot.answering and self._may_wait():
            self.active = False
            await self._set("esperando", "o jogo parou de responder; as masmorras esperam")
            return 5.0
        # Recusada de fato: a masmorra em que o dono entrar agora pela tela remota não é ela.
        self._target = ""
        self._fails += 1
        logger.info("dungeons: did not enter %s, %s in a row (%s)", target.name, self._fails, why)
        if self._fails <= MAX_ENTER_FAILS:
            await self._event(f"Masmorras: não entrei em {target.name}: {why}")
        if self._fails < MAX_ENTER_FAILS:
            return 5.0
        self.active = False
        if not self._reloaded and self._reload is not None:
            if await self._reload(RELOAD_WHY):
                self._reloaded, self._fails, self._stuck_since = True, 0, None
                await self._set("esperando", "recarregando o jogo para destravar a entrada")
                await self._event(f"Masmorras: {MAX_ENTER_FAILS} tentativas sem entrar em "
                                  f"{target.name}; recarrego o jogo e tento de novo")  # fmt: skip
                return GATE_CHECK_S
            if self._may_wait():
                await self._set("esperando", f"não entrei em {target.name}: {why}. "
                                + ("Recarregue o jogo, ou feche a tela remota que eu recarrego"
                                   if self._slot.viewers else "Vou recarregar o jogo"))  # fmt: skip
                return GATE_CHECK_S
        self._giving_up = True
        await self._event(f"Masmorras: não consigo entrar em {target.name} ({why}); volto para a "
                          f"caçada com {target.keys} chaves dela na bolsa")  # fmt: skip
        return 1.0

    def _may_wait(self) -> bool:
        """Ainda cabe esperar para recarregar? Conta desde a primeira espera desta entrada."""
        now = self._clock()
        if self._stuck_since is None:
            self._stuck_since = now
        return now - self._stuck_since < RELOAD_WAIT_S

    async def _wait_inside(self) -> bool:
        return await self._wait_hud(lambda s: s.in_hunt, ENTER_CONFIRM_S)

    async def _wait_hud(self, done: Callable[[HudState], bool], seconds: float) -> bool:
        deadline = self._clock() + seconds
        while self._clock() < deadline:
            if done(await self._ui.state()):
                return True
            await self._sleep(0.5)
        return False

    async def _from_hunt(self) -> float:
        """Caçada que não é masmorra (comum, Fenda, qualquer uma). Com chave bastante: guarda de
        onde saiu, sai e gasta (a volta é em `_go_back`); com pouca, segue caçando."""
        async with self._ui_lock:
            if self._busy_with() is not None:
                return 1.0
            opened, nodes = await self._ui.open_dungeons()
            if not opened.ok:
                await self._ui.close_panel()
                self.active = False
                await self._set("erro", f"tela das masmorras: {say(opened.why)}")
                return GATE_CHECK_S
            self.state.keys = {n.name: n.keys for n in nodes if spendable(n)}
            self.state.kept = kept_keys(nodes)
            total = sum(self.state.keys.values())
            if total < MIN_KEYS_TO_LEAVE_HUNT:
                await self._ui.close_panel()
                await self._finish(
                    "caçando", f"nenhuma chave na bolsa{left_out(nodes)}; o herói segue caçando"
                )
                return GATE_CHECK_S
            found, spot = await self._ui.hunt_spot()
            await self._ui.close_panel()
            previous = self._spot
            mid_trip = previous is not None or self._reloaded  # a viagem pode ter saído da cidade
            if spot is None and mid_trip and self._in_flight_since is None:
                # Fora dos atlas com a volta guardada: a masmorra de um reinício no meio do
                # auto-masmorra (IN_FLIGHT). Espera ela acabar; nada de Sair.
                logger.info("dungeons: hunt outside the atlas mid-trip (%s): waiting", found.why)
                self._in_flight_since = self._clock()
                self.active = True
                await self._set("rodando", IN_FLIGHT)
                await self._event(f"Masmorras: {IN_FLIGHT}")
                return IN_FLIGHT_POLL_S
            if spot is None:
                # Fora dos atlas (Caçadas, Fenda e Domínios; antes, eles também caíam aqui). O dono:
                # "o robô precisa ser onipotente" e, no fim, volta pelo botão do grupo. Sai do
                # mesmo jeito.
                logger.info("dungeons: current hunt not in the atlas (%s)", found.why)
            here = (spot or HuntSpot("", "", "")).where
            self.active = True
            # A volta já guardada (a viagem em andamento) não é trocada por uma vazia.
            await self._save_spot(spot or previous or HuntSpot("", "", ""))
            await self._set("rodando", f"saindo da {here} para gastar {total} chaves")
            left = await self._ui.leave()
        # Sem o "Sair" no HUD (sumiu entre a leitura e o clique: a corrida acabou e o jogo levou o
        # herói), quem diz se ele saiu é o HUD.
        tried = left.ok or left.why == "sem_sair"
        if not tried or not await self._wait_hud(lambda s: not s.in_hunt, LEAVE_CONFIRM_S):
            # A falha não apaga a volta que já estava guardada (21/12: a da Fenda sumiu assim).
            await self._save_spot(previous)
            self.active = False
            await self._set("erro", "não consegui sair da caçada: "
                            + explain(left.why or "continua nela"))  # fmt: skip
            return NO_KEYS_CHECK_S
        await self._event(f"Masmorras: saí da {here} com {total} chaves; volto quando acabarem")
        return 1.0

    async def _go_back(self, spot: HuntSpot | None, cause: str = KEYS_SPENT) -> float:
        """Fim da viagem (`cause`). Primeiro o botão "Ir para a caçada do grupo" do HUD (dono,
        30/11: "o robô clica em voltar para caçada pra meu herói voltar pro grupo"); sem grupo, a
        caçada guardada no atlas, quando a saída foi de uma comum. Quem começou na cidade e não tem
        grupo caçando fica na cidade e avisa uma vez."""
        self.active = True
        await self._set("rodando", f"{cause}; voltando para a caçada do grupo")
        joined = await self._ui.group_hunt()
        if joined.ok and await self._wait_hud(lambda s: s.in_hunt, RETURN_CONFIRM_S):
            return await self._back("caçada do grupo", cause)
        why = joined.why or "não entrou"
        if spot is not None and spot.op:
            await self._set("rodando", f"voltando para a {spot.where}")
            back = await self._ui.return_to_hunt(spot)
            await self._ui.close_panel()
            if back.ok and await self._wait_hud(lambda s: s.in_hunt, RETURN_CONFIRM_S):
                return await self._back(spot.where, cause)
            why = back.why or "não entrou"
        if spot is None:
            self._spent_from_town = False
            reason = f"{cause}; não fui para a caçada do grupo: {explain(why)}"
            # Desligada pelo dono, as chaves continuam na bolsa: o painel não diz "sem chaves".
            await self._finish("sem chaves" if cause == KEYS_SPENT else "parado", reason, cause)
            return GATE_CHECK_S
        self._return_fails += 1
        if self._return_fails >= MAX_RETURN_FAILS:
            self._return_fails = 0
            await self._save_spot(None)
            await self._finish("parado", f"não consegui voltar para a {spot.where}: "
                               f"{explain(why)}. Volte pela tela remota", cause)  # fmt: skip
            return GATE_CHECK_S
        await self._event(
            f"Masmorras: não consegui voltar para a {spot.where}: {explain(why)}; tento de novo"
        )
        return 10.0

    async def _back(self, where: str, cause: str = KEYS_SPENT) -> float:
        self._return_fails = 0
        self._spent_from_town = False
        await self._save_spot(None)
        await self._event(f"Masmorras: {cause}; voltei para a {where}")
        await self._finish("caçando", f"de volta à {where}", cause)
        return GATE_CHECK_S

    async def _wind_down(self, cause: str = TURNED_OFF) -> float | None:
        """A chave foi desligada no painel no meio da viagem (herói tirado da caçada, ou que
        começou na cidade e gastou chave). Numa masmorra de chefe para a série e espera a luta em
        andamento acabar (a chave dela já foi gasta); na de grupo sai na hora (o auto-masmorra
        seguiria gastando chave). Fora, volta para o grupo pelo `_go_back`. None = nada pendente: só
        para."""
        await self._load_spot()
        if self._spot is None and not self._spent_from_town:
            return None
        # A tela é do mercado enquanto ele olha (03/12: ele pode estar no meio de uma olhada
        # começada durante o auto-masmorra): a saída espera a vez.
        async with self._ui_lock:
            return await self._wind_down_now(cause)

    async def _wind_down_now(self, cause: str = TURNED_OFF) -> float | None:
        hud = await self._hud()
        if hud.afk or hud.modals or hud.in_mine or (hud.in_arena and not hud.in_dungeon):
            return None
        # Com uma chave só, ou depois do "Parar automático", a luta não tem contador: quem sabe que
        # é ela é a rotina, e o mapa confirma (a caçada do dono está nele; a luta de chefe, não).
        fighting = self._fighting
        if fighting and hud.in_hunt and not hud.in_dungeon:
            _, spot = await self._ui.hunt_spot()
            await self._ui.close_panel()
            fighting = spot is None
        if hud.in_hunt and not hud.in_dungeon and not fighting:
            # Já numa caçada (o dono levou o herói): a volta não é mais nossa.
            self._spent_from_town = self._fighting = False
            self._target = ""
            await self._save_spot(None)
            return None
        self.active = True
        boss = GROUP_HUD not in hud.hud
        if (hud.in_hunt or boss) and (hud.in_dungeon or fighting):
            await self._set("rodando", f"{cause}: saindo da masmorra para voltar")
            if boss:
                hud = await self._end_series()
            if hud.in_hunt:
                left = await self._ui.leave()
                if not left.ok or not await self._wait_hud(lambda s: not s.in_hunt,
                                                            LEAVE_CONFIRM_S):  # fmt: skip
                    self.active = False
                    label = "chave desligada" if cause == TURNED_OFF else cause
                    await self._set("erro", f"{label}: não consegui sair da masmorra: "
                                    + explain(left.why or "na masmorra"))  # fmt: skip
                    return GATE_CHECK_S
            self._fighting, self._target = False, ""
            await self._event(f"Masmorras: {cause}; saí da masmorra")
        return await self._go_back(self._spot, cause)

    async def _end_series(self) -> HudState:
        """Para a série de lutas de chefe e espera a que está em andamento acabar: o jogo leva o
        herói para a cidade sozinho. Sair pelo "Sair" no fim da luta é o que travava a entrada
        (30/12). Devolve o HUD do fim; ainda na caçada = portal aberto ou passou do prazo."""
        await self._ui.stop_auto()
        deadline = self._clock() + BOSS_TIMEOUT_S
        out = 0
        while True:
            hud = await self._hud()
            # A próxima luta pode ter começado junto com o clique: só vale fora por 3 olhadas.
            out = 0 if hud.in_hunt else out + 1
            if out >= 3 or "Portal Vermelho" in hud.hud or self._clock() >= deadline:
                await self._ui.close_popups(1000)
                return hud
            await self._sleep(POLL_S)

    async def _finish(self, state: str, reason: str, cause: str = KEYS_SPENT) -> None:
        """Fim do "gaste todas as chaves" (dono, 30/11): a rotina desliga a própria chave. Se quem
        desligou foi o dono, não avisa de novo."""
        self.active = False
        self._fresh_start()
        if cause == MINE_TURN:
            # A chave fica ligada: as masmorras voltam quando a mina acabar.
            await self._set(state, f"{reason}; volto depois da mina")
            return
        await self._flags.set(dungeons=False)
        await self._set(state, f"{reason}; rotina desligada")
        if cause == KEYS_SPENT and state not in ("parado", "erro", "sem chaves"):
            # Os outros estados o `_set` já leva ao painel.
            await self._event(f"Masmorras: rotina desligada ({KEYS_SPENT})")

    async def _load_spot(self) -> None:
        if self._spot_loaded:
            return
        self._spot_loaded = True
        if self._spot_path is not None:
            self._spot = await asyncio.to_thread(_read_spot, self._spot_path)
            self.state.return_to = self._spot.where if self._spot else ""

    async def _save_spot(self, spot: HuntSpot | None) -> None:
        self._spot = spot
        self.state.return_to = spot.where if spot else ""
        if self._spot_path is None:
            return
        if spot is None:
            await asyncio.to_thread(self._spot_path.unlink, missing_ok=True)
        else:
            await asyncio.to_thread(write_json_atomic, self._spot_path, asdict(spot))

    async def _follow(self, name: str, kind: str, keys_before: int | None) -> None:
        """Acompanha a masmorra até sair dela: o jogo encadeia as lutas de chefe e as corridas em
        grupo sozinho, e a rotina só sai em portal."""
        s = self.state
        s.current, s.kind = name, kind
        # Em grupo o auto-masmorra encadeia sozinho: o mercado segue (`pause_reason`) e cada olhada
        # do HUD espera a vez na tela.
        self._hands_off = kind == "grupo"
        self._fighting = kind != "grupo"
        try:
            if await self._watch(name, kind, keys_before):
                self._fighting, self._target = False, ""
        finally:
            self._hands_off = False

    async def _look(self) -> tuple[HudState, float]:
        """O HUD e quanto a leitura esperou a vez na tela (0 fora do auto-masmorra)."""
        if not self._hands_off:
            return await self._hud(), 0.0
        asked = self._clock()
        async with self._ui_lock:
            waited = self._clock() - asked
            return await self._hud(), waited

    async def _watch(self, name: str, kind: str, keys_before: int | None) -> bool:
        """Até a masmorra acabar (True) ou a rotina ter de parar no meio dela (False)."""
        s = self.state
        boss = kind != "grupo"
        won_at: float | None = None  # o chefe desta luta morreu ("Voltando para a cidade em 4 s")
        started = run_started = self._clock()
        stones_before = self._feed.view.materials.get(model.STONE)
        last_run: str | None = None
        out_since: float | None = None
        timeout = GROUP_RUN_TIMEOUT_S if kind == "grupo" else BOSS_TIMEOUT_S
        # Tempo desta corrida na fila da tela, sem ver o HUD (revisão de 03/12): fica fora do prazo
        # dela. Uma olhada longa do mercado no fim da última corrida virava "passou de 300 s".
        blind = 0.0
        while True:
            if not self._flags.flags.dungeons:
                await self._stop(FLAG_OFF)  # a volta é no `_wind_down` do próximo tick
                return False
            if self._busy_with() is not None:
                # A vez da mina: a saída é no `_wind_down` do próximo tick, com o `active` ainda
                # de pé (a mina não entra com o herói na masmorra).
                await self._set("esperando", f"{MINE_TURN}: saindo da masmorra")
                return False
            hud, waited = await self._look()
            blind += waited
            s.hud = hud.hud
            now = self._clock()
            if hud.afk:
                await self._stop("o jogo perguntou se está aí (AFK): o robô não responde")
                return False
            if hud.modals:
                await self._stop(f"modal aberto no jogo: {'; '.join(hud.modals)}")
                return False
            if "Portal Vermelho" in hud.hud:
                s.portals += 1
                await self._leave_and_record(name, "portal", now - run_started, keys_before,
                                             stones_before)  # fmt: skip
                return True
            match = RUN_RE.search(hud.hud)
            if match and match.group(1) != last_run:
                if last_run is not None:  # uma corrida (ou luta) terminou e a próxima começou
                    # A olhada pode ter esperado o mercado e pulado um número: conta todas.
                    runs = max(1, int(match.group(1)) - int(last_run))
                    ended = won_at if won_at is not None and runs == 1 else now
                    for _ in range(runs):
                        await self._record(name, "ok", (ended - run_started) / runs, keys_before,
                                           stones_before, "")  # fmt: skip
                        keys_before = None if keys_before is None else keys_before - 1
                        if boss and name in s.keys:  # o painel mostra a bolsa descendo
                            s.keys[name] = max(0, s.keys[name] - 1)
                            await self._set("rodando", f"{name}: {s.keys[name]} chaves na bolsa")
                        stones_before = self._feed.view.materials.get(model.STONE)
                last_run, run_started, blind, won_at = match.group(1), now, 0.0, None
            if boss and won_at is None and "Voltando" in hud.hud:
                won_at = now
            # Entre duas lutas da série o herói passa pela cidade, com o contador ainda no HUD.
            if not hud.in_hunt and not (boss and hud.in_dungeon):
                out_since = out_since or now
                if now - out_since >= OUT_GRACE_S:
                    seconds = (won_at or now) - run_started
                    if boss:
                        await self._series_over(name, seconds, won_at is not None, keys_before,
                                                stones_before)  # fmt: skip
                    else:
                        await self._outside(name, seconds, stones_before)
                    return True
            else:
                out_since = None
            # Sem o contador no meio da série, alguém a parou e esta já é outra luta: espera acabar.
            counted = hud.in_dungeon or last_run is None
            if won_at is not None and counted and now - won_at > STAYED_S:
                await self._ui.stop_auto()
                if hud.in_hunt:
                    await self._leave_and_record(name, "ok", won_at - run_started, keys_before,
                                                 stones_before)  # fmt: skip
                else:  # na cidade, com o contador, e a próxima luta não começou
                    await self._series_over(name, won_at - run_started, True, keys_before,
                                            stones_before, stopped=True)  # fmt: skip
                return True
            if now - run_started - blind > timeout:
                await self._event(f"Masmorras: {name} passou de {int(timeout)} s; saindo")
                if boss:
                    await self._ui.stop_auto()
                await self._leave_and_record(name, "lenta", now - run_started, keys_before,
                                             stones_before)  # fmt: skip
                return True
            if now - started > 4 * 3600:
                await self._stop(f"{name}: mais de 4 h na mesma masmorra")
                return False
            await self._sleep(POLL_S)

    async def _leave_and_record(
        self, name: str, outcome: str, seconds: float, keys_before: int | None,
        stones_before: int | None,
    ) -> None:  # fmt: skip
        async with self._ui_lock:
            self._hands_off = False  # daqui em diante a rotina clica: o mercado volta a pausar
            left = await self._ui.leave()
            loot = await self._ui.close_popups()
        if not left.ok:
            await self._event(f"Masmorras: não consegui sair de {name}: {explain(left.why)}")
        await self._record(name, outcome, seconds, keys_before, stones_before,
                           " ## ".join(loot.detail))  # fmt: skip

    async def _series_over(
        self, name: str, seconds: float, won: bool, keys_before: int | None,
        stones_before: int | None, stopped: bool = False,
    ) -> None:  # fmt: skip
        """A série de lutas de chefe acabou e o herói está na cidade. O jogo diz por quê na janela
        de resultado: fim das chaves (ou das chaves daquela dificuldade), queda, reinício: a rotina
        segue com o que houver na bolsa. Derrota, alguém que saiu ou parou a série pela tela, ou uma
        luta não vencida sem o jogo dizer o motivo: desliga a rotina. `stopped` =
        quem parou a série foi a própria rotina."""
        async with self._ui_lock:
            loot = await self._ui.close_popups(2500 if won else DEAD_WAIT_MS)
            opened, nodes = await self._ui.open_dungeons()
            await self._ui.close_panel()
        # Sem o nome da masmorra, qualquer chave na bolsa conta como sobra.
        left = sum(n.keys for n in nodes if name in (n.name, UNKNOWN)) if opened.ok else 0
        if opened.ok:
            self.state.keys = {n.name: n.keys for n in nodes if spendable(n)}
        said = " ## ".join(loot.detail)
        await self._record(name, "ok" if won else "fim", seconds, keys_before, stones_before, said)
        logger.info("dungeons: %s series over, %s keys left (%s)", name, left, said[:160])
        if left <= 0 or stopped:
            return
        told = RESULT.search(said) is not None
        by_hand = LEFT_BY_HAND.search(said) or (not told and self._slot.viewers > 0)
        if by_hand or DEFEATED.search(said) or not (won or GOES_ON.search(said)):
            await self._flags.set(dungeons=False)
            self.active = False
            if by_hand:
                what = f"alguém saiu de {name}"
            elif DEFEATED.search(said):
                what = f"o herói perdeu a luta de {name}"
            else:
                what = f"a luta de {name} acabou sem vitória, e o jogo não disse por quê"
            await self._set("parado", f"{what}, com {left} chaves sobrando; rotina desligada")

    async def _outside(self, name: str, seconds: float, stones_before: int | None) -> None:
        """Fora da masmorra em grupo sem a rotina ter saído: acabou a chave (o normal) ou alguém
        saiu. Com chave sobrando, desliga a rotina."""
        async with self._ui_lock:
            # Fim do auto-masmorra: a rotina volta a clicar (conferir as chaves, a próxima masmorra
            # ou a volta para a caçada). O mercado que esperava a tela confere a pausa de novo com
            # ela na mão e encontra a pausa (revisão de 03/12: ele entrava ainda sem pausa).
            self._hands_off = False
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
            "kept": s.kept,
            "done": s.done,
            "portals": s.portals,
            "stones": s.stones,
            "hud": s.hud,
            "last_loot": s.last_loot,
            "return_to": s.return_to,
        }
