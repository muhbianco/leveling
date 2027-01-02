"""Rotina da mina: de madrugada, os bilhetes do dia do portal vermelho (Praça, PvP) e do azul, com o
foco nas pedras raras escolhidas no painel.

Pedido do dono (08/12): "quero criar um toogle que vai fazer os portais vermelho de madrugada, onde
tem menos players. as 4 da manha por exemplo" e "o foco vai ser o veio vermelho, que só tem 1 no
centro do mapa. assim que o vermelho cair, vc faz um ciclo de azuis e amarelos suficientes pra dar
tempo de vir fazer o vermelho de novo, depois repete o ciclo". Em 13/12: "criar toogle pra fazer o
portal azul tbm" e "sub toogles pra escolher qual minerio focar: cristal bruto, ambar, rubro,
lunar".

Uma viagem por dia, na hora escolhida no painel (padrão 04:00 de Brasília):
1. Herói numa caçada comum: guarda de onde saiu (o mesmo arquivo das masmorras) e sai dela.
2. Mineração → Portal vermelho → a sala da própria faixa (nunca a de baixo, que entra como invasor)
   → um bilhete vermelho. O Dourado (e a compra dele com diamante) só com a chave do dourado,
   depois dos bilhetes do dia das chaves ligadas (17/12).
3. Dentro: no vermelho, modo Pacífico (dono, 18/12: "nao quero mais entrar hostil, vamos sempre
   pacifico. ou coloque toogle pra isso tbm"; Hostil só com a chave); sem o AUTO do jogo (dono,
   18/12: ele "acaba abandonando o veio na metade ... a pedra rara só no dropa no fim do veio"); o
   ciclo da rara na ordem do painel (`mine_ui.STEP_JS`: o percurso até a 1ª, as outras no
   intervalo, cada carga até o fim), os dois mini-jogos dos veios tocados pela página
   (`mine_ui.HOOK_JS`) e, caído, troca de sala ou "Renascer" (o bilhete corre caído). AFK: para
   sem clicar. Joga o bilhete até o fim (dono: "3 rubras eh pouco. vamos jogar até o fim").
4. O bilhete acabou (o jogo tira o herói e mostra o resumo): fecha e entra com o próximo bilhete
   vermelho, até acabarem (dono: "utilize todos os tickets vermelhos, depois volte a caçada de
   grupo"); depois os azuis, com a chave do azul ligada; depois os dourados do dia (quantos e em
   qual portal o painel diz; sem dourado na conta, compra 1 por 10 diamantes, se o saldo der); aí
   volta para a caçada do grupo (ou a guardada), como no fim das masmorras. Dono, 17/12:
   "enquanto houver tickets comuns, o keeper nao consome nem compra dourado", contando só os
   portais de chave ligada ("se a toogle de mina azul estiver desligada, o keeper não pode me
   impedir de fazer dourado vermelho. as toogles devem ser isoladas"), e o limite é do dia: o
   "Minerar agora" não ganha outra cota.
5. A conexão caiu no meio do bilhete (19/12, vaga 2): o jogo tira o herói sem o resumo e guarda o
   bilhete "em uso" (o tempo parado), que volta pelo Entrar do mesmo portal até uns minutos
   depois. A rotina espera a conexão voltar e entra de novo no mesmo bilhete, sem gastar outro
   (dono: "Se ainda existe tempo na mesma mineração. O keeper precisa reentrar. Sem gastar
   ticket"); bilhete em uso no outro portal vem antes do próximo bilhete novo. Sem bilhete novo
   (o dourado do dia já contado, o keeper reiniciado por um deploy), o bilhete em uso ainda entra.
6. A volta sem o botão do grupo (o líder nunca o tem) é para a caçada guardada; com a viagem
   começada na cidade, a última caçada em que a rotina viu o herói, daquela conta (19/12, vaga
   2: cada viagem do dia começava na cidade e voltava para ela).

O keeper nunca sai da mina sozinho (dono, 19/12): desligar no painel a chave do portal do bilhete
em andamento pede a confirmação com os minutos que se perdem (`MineLeaveAsk`); só com ela a
rotina aperta o "Sair da mina" (`mine_ui.LEAVE_MINE_JS`). Sem a confirmação, ou com outra chave,
o bilhete segue até o fim.

Enquanto o herói está na mina a rotina de mercado fica pausada e a de masmorras espera (as três
usam a mesma tela; o "Sair" da mina é o mesmo botão do "Sair da caçada", e o `LEAVE_JS` das
masmorras recusa na mina, mesmo com a classe da mina sumida na reconexão).
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError

from app.config import Settings
from app.market.feed import MarketFeed
from app.policy import Phase
from app.reasons import explain
from app.routines.dungeon_ui import DungeonUI, HudState, HuntSpot, Result, spot_tab
from app.routines.flags import FlagStore
from app.routines.mine_ui import HELD_ELSEWHERE, NO_HELD, RESUMED, Fight, MineUI, time_left
from app.state import StateStore, utcnow_iso, write_json_atomic

logger = logging.getLogger(__name__)

BRT = timedelta(hours=-3)  # America/Sao_Paulo, sem horário de verão desde 2019
# Os portais na ordem da viagem: o vermelho de madrugada (menos gente na Praça), depois o azul.
PORTALS = ("red", "blue")
PORTAL_NAMES = {"red": "vermelho", "blue": "azul"}
# Os bilhetes na ordem da viagem: os do dia (vermelho, azul) e, depois, o dourado (17/12, dono: "o
# keeper deve primeiro consumir as viagens free. e depois usar dourado"), que vale em qualquer
# portal (o do painel) e, sem nenhum na conta, é comprado com diamante.
TICKETS = (*PORTALS, "gold")
TICKET_NAMES = {**PORTAL_NAMES, "gold": "dourado"}
# As raras com o id do item (o que a bag do jogo mostra).
RARES = {"rubra": "pedra-rubra", "lunar": "lagrima-lunar", "ambar": "ambar-profundo"}
ORE_NAMES = {"rubra": "rubra", "lunar": "lunar", "ambar": "âmbar", "cristal": "cristal bruto"}
# Uma carga de veio colorido sem medida ainda (o passo mede no cartão: 18/12, ~45 s com a Picareta
# Nobre; 08/12, ~60 s).
LOAD_S = 45.0
SPEED = 150.0  # unidades do mundo por segundo andando (medido no portal azul, 08/12)
SLACK_S = 8.0
GATE_CHECK_S = 30.0
STEP_S = 1.0
# Bag do vermelho (dono, 17/12: "sempre que a bag no portal vermelho encher ... o keeper precisa
# desprezar as pedrinhas comuns, para caber mais pedra rara"; "≤2 livres → deixa 4"): com
# `DISCARD_BELOW` casas livres ou menos, joga fora as pedrinhas que deixam `DISCARD_KEEP` livres.
# Só no portal vermelho (bilhete do dia ou dourado); no azul nada se perde.
DISCARD_BELOW = 2
DISCARD_KEEP = 4
DISCARD_EVERY_S = 5.0
# Com a Fornalha acordada (19/12): ela cai em sacos de ~1.690 pedrinhas (6 casas) e 2-3 rubras "para
# quem pegar primeiro", e com a bag cheia de pedrinha o saco não entra (ao vivo, outro caçador levou
# os 8). Durante a luta a bag fica com `BOSS_KEEP` casas livres.
BOSS_BELOW = 7
BOSS_KEEP = 8
# Depois da hora marcada, ainda vale começar a viagem do dia por esta janela (keeper reiniciado,
# herói numa luta do Coliseu, uma masmorra no meio).
WINDOW_S = 2 * 3600.0
# "Minerar agora" (dono, 14/12): o pedido vale por este tempo se a viagem não puder sair já (as
# masmorras terminando a que está no meio, uma luta, um modal); depois disso caduca.
NOW_S = 30 * 60.0
MAX_TRIP_S = 3 * 3600.0
# A entrada carrega a Praça inteira: com a CPU da hel1 apertada (WebGL em software, 3 vagas) passa
# dos 20 s. Se nem assim o herói aparecer, a viagem já é nossa (`trip_day`): chegando depois, o
# próximo passo segue com ele.
ENTER_CONFIRM_S = 60.0
RETURN_CONFIRM_S = 20.0
MAX_ENTER_FAILS = 3
FLAG_OFF = "mina desligada no painel"
ASKED = "mina pedida agora no painel"
AFK = "o jogo perguntou se está aí (AFK): o robô não responde"
OFF_MID_TRIP = "mina desligada no painel: o herói fica com o AUTO até o bilhete acabar"
# O herói fora da mina no meio do bilhete e sem o resumo do jogo (19/12, vaga 2: os dois azuis do
# dia cortados com 98 e 51 min, 13-18 s depois de "Conexão com o jogo em dúvida"). A classe da mina
# some por segundos na reconexão; e, com a conexão caída, o jogo tira o herói e guarda o bilhete
# "em uso" no portal ("Sua conexão caiu: volte em até {tempo} ou ele se perde"). Dono, 19/12: "Se
# ainda existe tempo na mesma mineração. O keeper precisa reentrar. Sem gastar ticket". O fim só
# vale com o resumo, ou com o portal sem bilhete em uso; fora por `SETTLE_S` com o jogo conectado,
# o keeper entra de novo no mesmo bilhete (tentando por `REJOIN_S`).
SETTLE_S = 20.0
REJOIN_S = 15 * 60.0
REJOIN_EVERY_S = 15.0
# O resumo atrasado (02/01/2027, vaga 3): ele pode abrir bem depois do fim do bilhete, até com o
# herói já no seguinte. Uma olhada de `LAST_LOOK_MS` antes de achar que a conexão caiu; e, com o
# herói na mina e mais de `LATE_LEFT_S` de bilhete, o resumo na tela é o do anterior: fecha, senão
# uma piscada da classe da mina daria este por acabado.
LAST_LOOK_MS = 1000
LATE_LEFT_S = 30
# A volta que não abriu a tela (a gaveta ou a janela das Caçadas não apareceu): tenta de novo, para
# o herói não ficar parado fora da caçada até alguém o levar.
SCREEN_NOT_READY = frozenset({"sem_dock", "sem_cacadas", "sem_painel"})
RETURN_TRIES = 5
RETURN_EVERY_S = 15.0
# Com o keeper nestas fases a conexão está voltando: a mina espera, sem ler nem clicar.
LINK_PHASES = frozenset({Phase.ABRINDO, Phase.ENTRANDO, Phase.RECONECTANDO, Phase.MANUTENCAO})
WAIT_LINK = "conexão com o jogo em dúvida: o bilhete fica; espero ela voltar"
# Sair da mina só com a chave do bilhete desligada e a perda confirmada no painel (dono, 19/12: "O
# keeper nunca sai de uma mineração. Se a flag for desligada durante a mineração. Exigir
# confirmação no keeper e avisar que vai perder x tempo de mineração"); a confirmação vale por
# este tempo.
LEAVE_OK_S = 120.0
# A chave do painel de cada bilhete.
TICKET_FLAGS = {"red": "mine", "blue": "mine_blue", "gold": "mine_gold"}


def games_text(games: dict[str, int]) -> str:
    """Os mini-jogos e as poções de um bilhete, para os eventos ("" sem nada)."""
    crack, rachar, pots = games.get("crack", 0), games.get("rachar", 0), games.get("pots", 0)
    potions = f"{pots} poções de vida" if pots else ""
    if not crack and not rachar:
        return potions
    played = (f"mini-jogos: {crack} bolinhas ({games.get('perfect', 0)} perfeitas, "
              f"{games.get('bursts', 0)} combos cheios), {games.get('broke', 0)} sequências "
              f"quebradas (+{games.get('ore', 0)} pedras)")  # fmt: skip
    return f"{played}; {potions}" if potions else played


def fight_text(stats: dict[str, int]) -> str:
    """As contas de uma luta com a Fornalha, para os eventos."""
    dodges, rolls = stats.get("dodges", 0), stats.get("rolls", 0)
    kites, hits = stats.get("kites", 0), stats.get("hits", 0)
    return f"{dodges} desvios, {rolls} rolamentos, {kites} afastadas, {hits} golpes levados"


def boss_text(boss: dict[str, int]) -> str:
    """A Fornalha numa viagem, para o fim do dia."""
    return (f"Fornalha: {boss.get('lutas', 0)} lutas, {boss.get('quedas', 0)} quedas dela, "
            f"{boss.get('golpes', 0)} golpes levados, {boss.get('sacos', 0)} sacos")  # fmt: skip


def _since(now: dict[str, int], mark: dict[str, int]) -> dict[str, int]:
    """As contas da página desde a marca (a página recarregada zera: nunca negativo)."""
    return {k: max(0, v - mark.get(k, 0)) for k, v in now.items()}


def plan(prio: tuple[str, ...]) -> tuple[str, tuple[str, ...], tuple[str, ...], bool]:
    """Da prioridade do painel (os minérios ligados, o 1º primeiro; dono, 13/12: "fazer as toogles
    seguir prioridade por ordem"): o alvo do ciclo, as raras que ele vai buscar no intervalo (na
    ordem), as que só pega perto do herói e se o cristal enche as esperas.

    As raras acima do Cristal bruto o herói vai buscar onde estiverem: a 1ª é o alvo (como a rubra
    de 08/12, "1 rubra, 1 lunar, 1 ambar por ciclo"), as outras no intervalo. As abaixo dele, só
    perto (cerca de uma tela). Cristal no topo: sem alvo, o cristal mais perto (e as raras de baixo
    quando estão perto). Cristal desligado: busca todas as raras ligadas e espera parado. Sem o
    AUTO do jogo (dono, 18/12): ele larga o veio no meio, e a rara só cai no fim da carga."""
    if "cristal" in prio:
        cut = prio.index("cristal")
        hunt = [ore for ore in prio[:cut] if ore in RARES]
        near = tuple(ore for ore in prio[cut + 1 :] if ore in RARES)
    else:
        hunt, near = [ore for ore in prio if ore in RARES], ()
    return (hunt[0] if hunt else ""), tuple(hunt[1:]), near, "cristal" in prio


def done_portals(trip: Mapping[str, Any]) -> tuple[str, ...]:
    """Os portais que o dia já fez: os que tiveram bilhete jogado (dono, 13/12: "libera a mina azul
    no mesmo dia quando ela for ligada depois da viagem"). Portal sem bilhete não entra: ele está
    em `tried_portals`, que só segura a hora em que foi tentado. Viagem gravada antes de `done`: os
    portais com bilhete em `used` (o `portals` de 13/12 misturava os sem bilhete e travava o dia);
    sem `used`, o vermelho se teve bilhete (o azul não existia)."""
    done = trip.get("done")
    if isinstance(done, list):
        return tuple(p for p in TICKETS if p in done)
    used = trip.get("used")
    if isinstance(used, dict):
        return tuple(p for p in TICKETS if used.get(p))
    return ("red",) if trip.get("tickets") else ()


def tried_portals(trip: Mapping[str, Any]) -> dict[str, int]:
    """Os portais tentados hoje sem bilhete (ou sem conseguir entrar), com a hora da tentativa.
    Seguram só aquela hora: mudar a hora no painel tenta de novo no mesmo dia (14/12, vaga 2: sem
    bilhete à 01h, a viagem das 14h e a das 16h ficaram em "próxima viagem amanhã")."""
    tried = trip.get("tried")
    if not isinstance(tried, dict):
        return {}
    return {p: h for p, h in tried.items() if p in TICKETS and isinstance(h, int)}


def day_used(trip: Mapping[str, Any]) -> dict[str, int]:
    """Os bilhetes jogados no dia da viagem, por tipo: `day_used` (desde 20/12, a soma das
    viagens do dia); antes dele, os da última viagem (`used`) e o `gold_day`."""
    raw = trip.get("day_used")
    if not isinstance(raw, dict):
        used = trip.get("used")
        raw = used if isinstance(used, dict) else {}
    out = {p: n for p in TICKETS if isinstance(n := raw.get(p), int) and n > 0}
    gold = trip.get("gold_day")
    if isinstance(gold, int) and gold > out.get("gold", 0):
        out["gold"] = gold
    return out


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


class MineRefused(Exception):
    """'Minerar agora' recusado: o motivo vai para o painel."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class MineLeaveAsk(Exception):
    """Desligar a chave do bilhete em andamento tira o herói da mina: o painel pede a confirmação
    com o tempo que se perde (`minutes`, None sem leitura) e o portal."""

    def __init__(self, portal: str, minutes: int | None) -> None:
        super().__init__(portal)
        self.portal = portal
        self.minutes = minutes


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
    used: dict[str, int] = field(default_factory=dict)  # bilhetes de cada portal nesta viagem
    empty: list[str] = field(default_factory=list)  # portais sem bilhete (ou sem entrar) hoje
    portal: str = ""  # o do bilhete atual (ou o último)
    ticket: str = ""  # o bilhete atual: "red", "blue" ou "gold" (o dourado entra em `portal`)
    # Bilhete nosso começado e sem fim confirmado (o resumo, ou o portal sem bilhete em uso): com o
    # herói fora da mina, a conexão caiu e o keeper entra de novo nele.
    live: bool = False
    left_s: int = -1  # o tempo do bilhete na placa da mina, na última leitura (-1: sem leitura)
    loads: int = 0
    downs: int = 0
    dropped: int = 0  # pedrinhas jogadas fora na Praça nesta viagem (bag cheia)
    # Os mini-jogos do veio (18/12): os do bilhete atual (`games`) e a soma da viagem.
    games: dict[str, int] = field(default_factory=dict)
    games_trip: dict[str, int] = field(default_factory=dict)
    # A Fornalha Viva nesta viagem (19/12): lutas, quedas dela, golpes levados e sacos pegos.
    boss: dict[str, int] = field(default_factory=dict)
    drops: int = 0
    return_to: str = ""
    trip_day: str = ""  # a viagem em andamento é deste dia (sobrevive a reinício do keeper)
    last_trip: dict[str, Any] = field(default_factory=dict)
    # Conta do jogo ativa na vaga (id do painel): `last_day` e `last_trip` são dela.
    account: str = ""


class MineRunner:
    # A volta sem caminho do líder do grupo (19/12, vaga 2): o que o jogador faz.
    NO_HOME_HINT = ("Ponha o herói na caçada pela tela remota: a próxima viagem que começar "
                    "nela ensina o keeper, e daí em diante ele volta sozinho.")  # fmt: skip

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
        account: Callable[[], str] | None = None,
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
        # A viagem do dia é de cada conta do jogo, não da vaga (10/12: o Acais minerou às 03:00 e
        # a margot, ativa depois na mesma vaga, ficou sem a dela às 07:00). Sem `account`, uma
        # conta só ("").
        self._account = account
        self._days: dict[str, dict[str, Any]] = {}
        self._trip_account = ""
        self._mine = MineUI(browser)
        self._hunt = DungeonUI(browser)
        self.state = MineState()
        self.active = False
        self._loaded = False
        self._last_event = ""
        self._fails = 0
        # O Entrar aceito, à espera do herói aparecer na mina: o bilhete conta quando ele chega.
        self._entering: Result | None = None
        self._entering_ticket = ""
        # Por que cada bilhete ficou de fora nesta viagem: a viagem sem bilhete jogado diz
        # (19/12, vaga 2: "sem bilhete" escondia o limite do dourado no painel).
        self._empty_why: dict[str, str] = {}
        # Quantos bilhetes o jogo mostrou hoje, por tipo: {"day", "account", tipo: {"left",
        # "at"}} (os contadores do dia no painel, 20/12).
        self._seen: dict[str, Any] = {}
        self._spot: HuntSpot | None = None
        # A última caçada em que a rotina viu o herói, da conta dela (19/12): a volta do líder
        # do grupo quando a viagem começou fora de caçada.
        self._home: HuntSpot | None = None
        self._home_account = ""
        self._trip_hour: int | None = None  # a hora da viagem em andamento (o `tried` grava ela)
        self._fight_mark: dict[str, int] = {}  # as contas da página no começo da luta
        self._ticket_t0: float | None = None  # quando o bilhete atual entrou (as voltas contam)
        self._left_ts: float | None = None  # quando `state.left_s` foi lido
        self._leave_until: float | None = None  # saída da mina confirmada no painel, até quando
        self._now_until: float | None = None  # "Minerar agora" pedido, até quando vale
        self._wake = asyncio.Event()  # o pedido não espera o próximo tick (30 s)
        self._busy_with: Callable[[], str | None] = lambda: None

    def wait_for(self, busy_with: Callable[[], str | None]) -> None:
        """Outra rotina com o herói (as masmorras gastando chave): a viagem espera."""
        self._busy_with = busy_with

    def pause_reason(self) -> str | None:
        return "pausado: o herói está na mina" if self.active else None

    def hero_reason(self) -> str | None:
        """Para as cartas (20/12): o herói na mina agora, ou num bilhete nosso que volta depois de
        uma queda. A hora da mina sem o herói lá não conta (a mina espera as cartas)."""
        return "o herói está na mina" if self.active or self._ours else None

    def busy_reason(self) -> str | None:
        """Para a rotina de masmorras (dono, 08/12: "as 4 da manha, vc pausa todas as rotinas e
        faca somente mineracao, ateh acabar. depois volte as rotinas que ja estavam"): da hora
        marcada até o fim dos bilhetes o herói é da mina. As masmorras terminam a que está no meio
        e esperam, com a chave ligada; o mercado pausa com o `active`."""
        if self.active or self._ours:
            return "o herói está na mina"
        if self._loaded and self._gate() is None and self._due():
            return ASKED if self._asked() else "hora da mina"
        return None

    def _asked(self) -> bool:
        return self._now_until is not None and self._clock() < self._now_until

    def _still_live(self) -> bool:
        """O bilhete segue no jogo (relido depois de um await: o mypy não vê a troca)."""
        return self.state.live

    def live_flag(self) -> str | None:
        """A chave do painel do bilhete que o herói está jogando (ou com a conexão caída no meio
        dele): desligá-la tira o herói da mina, e o painel pede a confirmação antes."""
        s = self.state
        if not (s.live and self._ours):
            return None
        return TICKET_FLAGS.get(s.ticket or s.portal)

    def leave_ask(self) -> MineLeaveAsk:
        s = self.state
        left = self.ticket_left()
        minutes = None if left is None else -(-left // 60)
        return MineLeaveAsk(PORTAL_NAMES.get(s.portal, ""), minutes)

    def allow_leave(self) -> None:
        """A chave do bilhete desligada com a perda confirmada no painel: a mina sai dele (só
        então; desligada sem a confirmação, o herói fica com o AUTO até o bilhete acabar)."""
        self._leave_until = self._clock() + LEAVE_OK_S
        self._wake.set()

    def _leave_asked(self) -> bool:
        return self._leave_until is not None and self._clock() < self._leave_until

    def ticket_left(self) -> int | None:
        """Os segundos que restam do bilhete, pela última leitura da placa (None sem leitura)."""
        s = self.state
        if s.left_s < 0 or self._left_ts is None:
            return None
        return max(0, round(s.left_s - (self._clock() - self._left_ts)))

    def _note_left(self, text: str) -> None:
        left = time_left(text)
        if left is not None:
            self.state.left_s, self._left_ts = left, self._clock()

    def _left_text(self) -> str:
        left = self.ticket_left()
        return "" if left is None else f"{-(-left // 60)} min"

    async def request_now(self) -> None:
        """'Minerar agora' (dono, 14/12: "coloca uma opção no dropdown de 'minerar agora'"): a
        viagem sai já, fora da hora marcada, com todos os portais ligados, mesmo os que o dia já
        fez (bilhete novo); o portal sem bilhete é pulado, como na viagem da hora. Sobe
        `MineRefused` com o motivo quando não dá (keeper fora do jogo, mina desligada, viagem já
        rodando). As masmorras terminam a que está no meio, como na hora marcada."""
        await self._load()
        reason = self.mine_now_refusal()
        if reason is not None:
            raise MineRefused(reason)
        self._now_until = self._clock() + NOW_S
        await self._write()
        await self._event("Mina: viagem pedida agora no painel")
        self._wake.set()

    def _held(self) -> tuple[tuple[str, ...], tuple[str, ...]]:
        """Os portais que hoje não têm mais viagem: (feitos, tentados sem bilhete nesta hora)."""
        s = self.state
        if s.last_day != self._today():
            return (), ()
        hour = self._flags.flags.mine_hour
        done = done_portals(s.last_trip)
        tried = tried_portals(s.last_trip)
        return done, tuple(p for p in TICKETS if tried.get(p) == hour and p not in done)

    def _pending(self) -> tuple[str, ...]:
        """Os portais ligados que hoje ainda têm viagem (vazio: o dia está feito nesta hora)."""
        done, tried = self._held()
        return tuple(p for p in TICKETS if self._enabled(p) and p not in done + tried)

    def _due(self) -> bool:
        """Hora da viagem: o dia ainda sem viagem ou, com ela feita, um portal ligado depois dela
        (o azul ligado à tarde roda no mesmo dia, na hora marcada)."""
        if self._asked():
            return True
        day = self.state.last_day if not self._pending() else ""
        return due(self._clock(), self._flags.flags.mine_hour, day)

    def _wait_reason(self) -> str:
        hour = self._flags.flags.mine_hour
        now = brt_now(self._clock())
        start = now.replace(hour=hour, minute=0, second=0, microsecond=0)
        pending = self._pending()
        if pending and now < start + timedelta(seconds=WINDOW_S):
            return f"próxima viagem às {hour:02d}:00"
        _, tried = self._held()
        empty = [TICKET_NAMES[p] for p in tried if self._enabled(p)]
        if not pending and empty:
            # Sem isso o painel só dizia "amanhã" e parecia travado (14/12, vaga 2).
            return (f"sem bilhete no portal {' e '.join(empty)} às {hour:02d}:00; próxima viagem "
                    f"amanhã às {hour:02d}:00, ou Minerar agora")  # fmt: skip
        return f"próxima viagem amanhã às {hour:02d}:00"

    def _enabled(self, portal: str) -> bool:
        flags = self._flags.flags
        if portal == "red":
            return flags.mine
        if portal == "blue":
            return flags.mine_blue
        if portal == "gold":
            return flags.mine_gold
        return flags.mine or flags.mine_blue or flags.mine_gold

    async def run(self) -> None:
        while True:
            self._wake.clear()
            delay = await self.tick()
            await self._rest(delay)

    async def _rest(self, delay: float) -> None:
        """Espera `delay`, ou até o "Minerar agora" do painel (pedido durante o tick também)."""
        nap = asyncio.ensure_future(self._sleep(delay))
        wake = asyncio.ensure_future(self._wake.wait())
        try:
            await asyncio.wait({nap, wake}, return_when=asyncio.FIRST_COMPLETED)
        finally:
            nap.cancel()
            wake.cancel()

    async def tick(self) -> float:
        await self._load()
        await self._sync_account()
        reason = self._gate()
        if reason == FLAG_OFF and self._ours and self._hunter_gate() is None:
            # Desligada no meio da viagem: o herói fica com o AUTO até o bilhete acabar, e depois
            # volta para a caçada (sem isso ficaria parado fora dela até alguém levar).
            return await self._after_off()
        if reason is not None:
            self.active = False
            await self._set("parado", reason)
            return GATE_CHECK_S
        if not self._ours and not self._due():
            self.active = False
            await self._set("esperando", self._wait_reason())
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
            await self._set("erro", f"tela interrompida: {explain(type(exc).__name__)}")
            return GATE_CHECK_S

    def _gate(self) -> str | None:
        if self._settings.market_mode == "off":
            return "rotinas desligadas no servidor (MARKET_MODE=off)"
        if self._slot.phase is not Phase.JOGANDO:
            return f"keeper não está jogando ({self._slot.phase.value})"
        if not self._enabled(""):
            return FLAG_OFF
        return self._hunter_gate()

    def _hunter_gate(self) -> str | None:
        if self._listed_hunter:
            hunter = self._feed.view.hunter
            if hunter is None:
                return "esperando o jogo dizer qual é o caçador"
            if hunter.casefold() not in self._settings.market_user_set:
                return f"o caçador {hunter} não está liberado"
        return None

    async def _close_windows(self, hud: HudState) -> HudState:
        """Antes de sair para a mina, as janelas do jogo que atrapalham fecham (21/12: a ficha de
        uma sombra, aberta sozinha na caçada, parou a viagem das 6h da vaga 4 até o jogador pedir
        à mão; numa vaga sem mercado e com as masmorras desligadas, ninguém fechava). As com regra
        (a ficha de sombra, os avisos) sempre; sem ninguém na tela remota, as sem regra pelo Esc,
        como as masmorras. AFK nunca é tocado; a que não fechar segue parando a viagem."""
        closed = await self._hunt.close_modals(esc=self._slot.viewers == 0)
        if not closed.detail:
            return hud
        await self._event(f"Mina: janelas do jogo: {'; '.join(closed.detail)}")
        return await self._hunt.state()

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
            if self.state.live:
                # Bilhete nosso sem fim confirmado e o herói fora da mina: a conexão caiu no meio
                # dele (ou o keeper reiniciou nesse meio). O acompanhamento confere o resumo e
                # entra de novo no mesmo bilhete; nunca sai de uma caçada achando que é a mina.
                return await self._follow()
            # Viagem nossa e o herói fora da mina: um bilhete acabou; o próximo, ou a volta.
            if hud.in_hunt:
                # Numa caçada entre dois bilhetes (o jogo ou alguém levou): com a chave ligada a
                # viagem segue, e sai dela como no começo; a volta é para a caçada guardada lá.
                # Para largar o herói, é desligar a chave.
                self.active = True
                async with self._ui_lock:
                    left = await self._hunt.leave()
                if not left.ok:
                    self.active = False
                    await self._set("erro", f"não consegui sair da caçada: {self._why(left)}")
                    return GATE_CHECK_S
                await self._sleep(2.0)
            return await self._next_ticket()
        if hud.modals:
            async with self._ui_lock:
                hud = await self._close_windows(hud)
        if hud.modals:
            self.active = False
            await self._set("parado", f"modal aberto no jogo: {'; '.join(hud.modals)}")
            return GATE_CHECK_S
        if hud.in_arena or hud.in_dungeon:
            self.active = False
            await self._set("esperando", "herói numa luta (Coliseu ou masmorra); a mina espera")
            return GATE_CHECK_S
        self.active = True
        await self._set("rodando", "indo para a mina")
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
                    await self._set("erro", f"não consegui sair da caçada: {self._why(left)}")
                    return GATE_CHECK_S
                await self._sleep(2.0)
        await self._mark_trip()
        return await self._next_ticket()

    async def _next_ticket(self) -> float:
        """Entra com o próximo bilhete: os vermelhos primeiro, depois os azuis (só os portais com a
        chave ligada) e, por último, os dourados do dia (dono, 17/12: "primeiro consumir as viagens
        free. e depois usar dourado"). Dono, 08/12: "utilize todos os tickets vermelhos, depois
        volte a caçada de grupo". Sem bilhete em nenhum: a viagem do dia acabou e o herói volta.
        O limite de dourados é do dia (`_gold_today`), com o "Minerar agora" incluso."""
        s = self.state
        flags = self._flags.flags
        async with self._ui_lock:
            here = await self._mine.state()
        if here.in_mine:
            # Um Entrar que demorou, ou que a tela deu por recusado, pôs o herói na mina: o bilhete
            # está correndo. Joga ele; nem outro bilhete, nem a volta para a caçada.
            return await self._follow()
        ticket = next((t for t in TICKETS if self._enabled(t) and t not in s.empty
                       and (t != "gold" or self._gold_today() < flags.mine_gold_count)),
                      None)  # fmt: skip
        if ticket is None:
            rejoined = await self._held_ticket()
            if rejoined is not None:
                return rejoined
            cause = "bilhetes acabaram" if s.tickets else self._empty_cause()
            return await self._finish_day(cause)
        gold = ticket == "gold"
        portal = flags.mine_gold_portal if gold else ticket
        name = PORTAL_NAMES[portal]
        what = f"portal {name}" + (" com o dourado" if gold else "")
        self.active = True
        await self._set("rodando", f"entrando no {what} (bilhete {s.used.get(ticket, 0) + 1})")
        async with self._ui_lock:
            hooked, why = await self._mine.hook(reset="ticket")
            if not hooked:
                logger.info("mine: hook failed before entering (%s)", why)
            # Sem dourado na conta, o painel compra 1 (dono: "caso a conta nao tenha ticket
            # dourado, fica entendido que precisa comprar. custa 10 diamante. só não vai comprar
            # se não tiver diamante disponivel").
            # Só os bilhetes do dia das chaves ligadas seguram o dourado (dono, 17/12: "as
            # toogles devem ser isoladas").
            commons = tuple(p for p in PORTALS if self._enabled(p))
            entered = await self._enter(portal, gold=gold, buy=gold, commons=commons)
            held = ""
            if entered.why == HELD_ELSEWHERE:
                # Bilhete em uso no outro portal (a conexão caiu no meio dele): ele primeiro, sem
                # gastar outro, se a chave dele está ligada (as chaves são isoladas, 17/12); com
                # ela desligada, o jogo o guarda até a meia-noite e a viagem segue com um novo.
                other = entered.detail[1] if len(entered.detail) > 1 else ""
                held = (entered.detail[0] if entered.detail else "")[:120] or "?"
                if other in PORTALS and other != portal and self._may_resume(other):
                    back = await self._enter(other, resume=True)
                    if back.ok:
                        entered, portal, held = back, other, ""
                    else:
                        held += f" (não entrei nele: {self._why(back)})"
                else:
                    held += " (a chave daquele portal está desligada)"
                if entered.why == HELD_ELSEWHERE:
                    entered = await self._enter(portal, gold=gold, buy=gold, commons=commons,
                                                aside=False)  # fmt: skip
            await self._mine.close_panel()
        if held:
            await self._event(f"Mina: bilhete em uso no outro portal: {held}; a viagem segue "
                              "com um bilhete novo (o jogo guarda o outro até a "
                              "meia-noite)")  # fmt: skip
        name = PORTAL_NAMES[portal]
        what = f"portal {name}" + (" com o dourado" if gold else "")
        bought = entered.detail[2] if gold and len(entered.detail) > 2 else "0"
        if bought not in ("", "0"):
            await self._event(f"Mina: comprei 1 bilhete dourado por {bought} diamantes")
        if not entered.ok:
            self._note_refusal(ticket, entered)
            skip = self._gold_skip(entered) if gold else ""
            if skip:
                # O motivo vai para o histórico: com bilhete do dia jogado antes, o fim da viagem
                # só diria "bilhetes acabaram" e o dono não veria por que o dourado não entrou.
                await self._event(f"Mina: {skip}")
                return await self._skip(ticket, skip)
            if entered.why == f"sem_bilhete_{name}" and not gold:
                return await self._skip(ticket, "o jogo não tem bilhete")
            self._fails += 1
            await self._event(f"Mina: não entrei no {what}: {self._why(entered)}")
            if self._fails >= MAX_ENTER_FAILS:
                return await self._skip(ticket, f"não entrei: {self._why(entered)}")
            return 10.0
        # As falhas só zeram com o herói dentro (`_follow`): zerando a cada Entrar aceito, um
        # Entrar sem efeito seria clicado de novo sem fim, a cada bilhete que sobrasse.
        self._entering = entered
        self._entering_ticket = ticket
        if not await self._wait_inside():
            self._fails += 1
            await self._event(
                f"Mina: cliquei em Entrar no {what} e o herói não entrou em {ENTER_CONFIRM_S:.0f} s"
            )
            if self._fails >= MAX_ENTER_FAILS:
                return await self._skip(ticket, "cliquei em Entrar e o herói não entrou")
            return GATE_CHECK_S
        return await self._follow()

    async def _enter(
        self,
        portal: str,
        gold: bool = False,
        buy: bool = False,
        commons: tuple[str, ...] = (),
        resume: bool = False,
        aside: bool = True,
    ) -> Result:
        """O Entrar do portal. O resumo do bilhete anterior que abriu no meio dele não é recusa: a
        tela o fecha, e aqui ele vai para os eventos."""
        entered = await self._mine.enter(portal, gold=gold, buy=buy, commons=commons,
                                         resume=resume, aside=aside)  # fmt: skip
        await self._late_summary(entered.summary, self.state.tickets)
        return entered

    async def _late_summary(self, tiles: tuple[str, ...], ticket: int) -> None:
        """O resumo de um bilhete já dado por acabado, que o jogo só mostrou agora."""
        if tiles:
            which = f"do bilhete {ticket}" if ticket > 0 else "de um bilhete anterior"
            await self._event(f"Mina: o resumo {which} chegou atrasado: "
                              + " ## ".join(tiles)[:200])  # fmt: skip

    async def _held_ticket(self) -> float | None:
        """Sem bilhete novo para gastar: o bilhete em uso de um portal que pode voltar entra
        sem gastar outro. É o caso do keeper reiniciado (um deploy) no meio de um bilhete com o
        `mine.json` de antes do `live`, e o do dourado do dia já contado. None: nenhum."""
        for portal in PORTALS:
            if not self._may_resume(portal):
                continue
            async with self._ui_lock:
                entered = await self._enter(portal, resume=True)
                await self._mine.close_panel()
            if entered.why != RESUMED:
                continue
            self.active = True
            self.state.portal = portal
            self._entering = entered
            if await self._wait_inside():
                return await self._follow()
            self._entering = None
            self._fails += 1
            await self._event(f"Mina: cliquei em Entrar no bilhete em uso do portal "
                              f"{PORTAL_NAMES[portal]} e o herói não entrou em "
                              f"{ENTER_CONFIRM_S:.0f} s")  # fmt: skip
            if self._fails < MAX_ENTER_FAILS:
                return GATE_CHECK_S
        return None

    def _may_resume(self, portal: str) -> bool:
        """Entrar no bilhete em uso deste portal: com a chave dele ligada (ou a do dourado,
        nele)."""
        flags = self._flags.flags
        return self._enabled(portal) or (flags.mine_gold and flags.mine_gold_portal == portal)

    @staticmethod
    def _gold_skip(entered: Result) -> str:
        """O dourado que fica para outro dia, com o motivo (vazio: uma falha comum do Entrar)."""
        if entered.why in ("sem_diamante", "preco_mudou"):
            dia, price = [*entered.detail, "?", "?"][:2]
            why = ("sem diamante para o dourado" if entered.why == "sem_diamante"
                   else "o dourado subiu de preço")  # fmt: skip
            return f"{why} ({dia} diamantes; custa {price})"
        if entered.why == "tem_bilhete_comum":
            # Dono, 17/12: "enquanto houver tickets comuns, o keeper nao consome nem compra
            # dourado": um bilhete do dia de chave ligada que não entrou (o de chave desligada
            # não conta: "as toogles devem ser isoladas").
            reds, blues = [*entered.detail, "0", "0"][:2]
            left = ", ".join(f"{name} {n}" for name, n in (("vermelho", reds), ("azul", blues))
                             if n not in ("", "0"))  # fmt: skip
            return f"dourado guardado: ainda há bilhete do dia ({left or '?'})"
        if entered.why == "sem_compra":
            # O jogo não deixa comprar (botão desligado ou sumido): nada a tentar hoje.
            return "sem dourado e o jogo não deixou comprar"
        if entered.why == "compra_falhou":
            # Cliquei em COMPRAR e o dourado não apareceu no painel: tentar de novo compraria outro
            # (19/12, vaga 3: 3 compras seguidas, uma por tentativa). O comprado, se chegar, é
            # usado na próxima viagem sem compra.
            return "comprei o dourado e ele não apareceu no painel; não compro outro nesta viagem"
        return ""

    def _gold_today(self) -> int:
        """Dourados usados hoje nesta conta: os das viagens anteriores do dia (`gold_day` no
        `last_trip`, que só muda no fim da viagem) e os desta."""
        s = self.state
        day = s.trip_day or self._today()
        before = s.last_trip if s.last_day == day else {}
        prev = before.get("gold_day")
        if not isinstance(prev, int):
            used = before.get("used")
            prev = used.get("gold") if isinstance(used, dict) else 0
        return (prev if isinstance(prev, int) else 0) + s.used.get("gold", 0)

    @staticmethod
    def _why(result: Result) -> str:
        """O motivo de uma tela em português (o código vai para o log): o jogador via
        `sem_botao_do_grupo` e não sabia se era com ele (dono, 20/12)."""
        logger.info("mine: screen said %s %s", result.why, result.detail[:2])
        text = explain(result.why)
        shown = result.detail[0] if result.detail else ""
        if result.why in ("entrar_desligado", "sala_de_invasor") and shown:
            text += f" ({shown[:80]})"  # "Praça de novo em 3:20", "Entradas encerradas hoje"
        return text

    def _note_seen(self, ticket: str, left: int) -> None:
        """Quantos bilhetes `ticket` o jogo mostrou agora, para os contadores do dia."""
        day, account = self._today(), self.state.account
        if self._seen.get("day") != day or self._seen.get("account") != account:
            self._seen = {"day": day, "account": account}
        self._seen[ticket] = {"left": max(0, left), "at": utcnow_iso()}

    def _note_refusal(self, ticket: str, entered: Result) -> None:
        """O Entrar recusado que diz quantos bilhetes há: sem bilhete (0), sem dourado para
        comprar (0) ou o dourado segurado pelos bilhetes do dia (quantos)."""
        if entered.why.startswith("sem_bilhete_") or (
            ticket == "gold" and entered.why in ("sem_diamante", "preco_mudou", "sem_compra")
        ):
            self._note_seen(ticket, 0)
        elif entered.why == "tem_bilhete_comum":
            for portal, n in zip(PORTALS, entered.detail, strict=False):
                if n.isdigit() and self._enabled(portal):
                    self._note_seen(portal, int(n))

    def _empty_cause(self) -> str:
        """A viagem sem bilhete jogado: por que cada bilhete ligado ficou de fora (19/12, vaga
        2: "sem bilhete", e a conta ainda tinha 1 dourado; o limite era o do painel)."""
        flags = self._flags.flags
        parts = []
        for ticket in TICKETS:
            if not self._enabled(ticket):
                continue
            gold = self._gold_today()
            if ticket == "gold" and gold >= flags.mine_gold_count:
                why = f"limite do painel, {gold} de {flags.mine_gold_count} hoje"
            else:
                why = self._empty_why.get(ticket, "")
            if why:
                parts.append(f"{TICKET_NAMES[ticket]}: {why}")
        # " · " e não parênteses: o motivo do dourado já traz os dele ("custa 50").
        return " · ".join(["nada para minerar", *parts])

    def mine_now_refusal(self) -> str | None:
        """Por que o Minerar agora não sai (None: sai). Só o que o keeper sabe sem o jogo: o
        bilhete vermelho ou azul só a viagem confere (19/12, vaga 2: 7 cliques que acabavam
        em 5 s com "sem bilhete", e o motivo era o limite do dourado no painel)."""
        if self.active or self._ours:
            return "a mina já está rodando"
        reason = self._gate()
        if reason is not None:
            return reason
        flags = self._flags.flags
        # Fora de viagem: o `used` da viagem acabada já está no `gold_day` (não somar de novo).
        gold = self._used_today().get("gold", 0)
        if not any(self._enabled(p) for p in PORTALS) and gold >= flags.mine_gold_count:
            return (f"só a Mina com dourado está ligada e o dourado de hoje já foi ({gold} de "
                    f"{flags.mine_gold_count} no painel). Para outro, suba o número ao lado de "
                    "\"por dia\"; ou ligue a Mina vermelha ou a azul")  # fmt: skip
        return None

    def _used_today(self) -> dict[str, int]:
        """Os bilhetes jogados hoje nesta conta: os das viagens acabadas e, com uma em
        andamento hoje, os dela."""
        s = self.state
        today = self._today()
        used = day_used(s.last_trip if s.last_day == today else {})
        if (self.active or self._ours) and s.trip_day == today:
            used = {p: n for p in TICKETS if (n := used.get(p, 0) + s.used.get(p, 0)) > 0}
        return used

    def day_view(self) -> dict[str, Any]:
        """Os contadores do dia para o painel (dono, 20/12: "Deixando claro os contadores do
        dia"): por bilhete, os jogados hoje, o limite do painel, o que o jogo mostrou por
        último e uma nota; o bilhete em uso, a próxima viagem e o Minerar agora."""
        s = self.state
        flags = self._flags.flags
        today = self._today()
        running = self.active or self._ours
        used = self._used_today()
        done, tried = self._held()
        seen = self._seen if (self._seen.get("day"), self._seen.get("account")) == (
            today, s.account) else {}  # fmt: skip
        live = (s.ticket or s.portal) if s.live and self._ours else ""
        left_s = self.ticket_left()
        hour = flags.mine_hour
        tickets = []
        for ticket in TICKETS:
            on = self._enabled(ticket)
            n = used.get(ticket, 0)
            limit = flags.mine_gold_count if ticket == "gold" else None
            got = seen.get(ticket)
            left = got.get("left") if isinstance(got, dict) else None
            at = got.get("at") if isinstance(got, dict) else None
            if ticket == live:
                note = "em uso agora" + (f", faltam {-(-left_s // 60)} min" if left_s else "")
            elif not on:
                note = "chave desligada"
            elif limit is not None and n >= limit:
                note = "chegou ao limite do dia no painel"
                if isinstance(left, int) and left > 0:
                    note += f'; a conta tem mais {left}: para usar, suba o "por dia"'
            elif running and ticket in s.empty:
                # O motivo some com o keeper reiniciado no meio da viagem: o dia ainda diz.
                note = self._empty_why.get(ticket) or (
                    "já jogado hoje" if ticket in done else "fora desta viagem")  # fmt: skip
            elif ticket in done and not running:
                note = "já jogado hoje; o Minerar agora tenta de novo, se houver bilhete"
            elif ticket in tried and not running:
                note = f"sem bilhete às {hour:02d}:00; tenta de novo amanhã"
            elif running:
                note = "nesta viagem"
            else:
                note = "na próxima viagem"
            tickets.append({"key": ticket, "on": on, "used": n,
                            "played": n > 0 or ticket in done, "limit": limit,
                            "left": left if isinstance(left, int) else None,
                            "seen_at": at if isinstance(at, str) else None,
                            "note": note})  # fmt: skip
        gate = self._gate()
        if running:
            nxt = "viagem em andamento"
        elif self._asked():
            nxt = "Minerar agora pedido: sai em instantes"
        elif gate is not None:
            nxt = gate
        else:
            # O rótulo do painel já diz "Próxima viagem": só quando.
            nxt = self._wait_reason()
            if nxt.startswith("próxima viagem às "):
                nxt = "hoje " + nxt.removeprefix("próxima viagem ")
            nxt = nxt.removeprefix("próxima viagem ")
        commons = [p for p in PORTALS if self._enabled(p)]
        gold_out = not flags.mine_gold or used.get("gold", 0) >= flags.mine_gold_count
        empty = [TICKET_NAMES[p] for p in commons
                 if isinstance(seen.get(p), dict) and seen[p].get("left") == 0]  # fmt: skip
        hint = ""
        if commons and len(empty) == len(commons) and gold_out:
            hint = (f"hoje o jogo mostrou 0 bilhete {' e '.join(empty)}; o Minerar agora "
                    "confere de novo, e sem bilhete volta para a caçada")  # fmt: skip
        refused = self.mine_now_refusal()
        return {"day": today, "tickets": tickets, "next": nxt, "running": running,
                "now_asked": self._asked(),
                "now_blocked": "" if refused is None or running else refused,
                "now_hint": hint,
                "live": live, "live_left_s": left_s if live else None}  # fmt: skip

    async def _skip(self, portal: str, why: str) -> float:
        """Sem bilhete (ou sem conseguir entrar) neste portal hoje: o próximo portal, ou a volta."""
        s = self.state
        self._fails = 0
        s.empty.append(portal)
        if not s.used.get(portal):
            self._empty_why[portal] = why
        await self._write()
        return await self._next_ticket()

    async def _wait_inside(self) -> bool:
        deadline = self._clock() + ENTER_CONFIRM_S
        while self._clock() < deadline:
            if (await self._mine.state()).in_mine:
                return True
            await self._sleep(0.5)
        return False

    async def _follow(self) -> float:
        """Dentro da mina até o bilhete acabar: o modo (no vermelho), o ciclo das raras escolhidas
        (sem o AUTO), os mini-jogos e o Renascer."""
        s = self.state
        self.active = True
        async with self._ui_lock:
            hooked, why = await self._mine.hook()
            # O portal pelo que a tela diz (o do Entrar, ou o de um keeper reiniciado no meio do
            # bilhete).
            here = await self._mine.state() if hooked else None
        if here is None:
            self.active = False
            await self._set("erro", f"não consegui ler a mina: {explain(why)}")
            return GATE_CHECK_S
        if here.in_mine:
            s.portal = "red" if here.pvp else "blue"
        name = PORTAL_NAMES.get(s.portal, "")
        if self._entering is not None:
            # O herói chegou com o bilhete que entrou (na hora ou depois da espera do Entrar).
            entered, self._entering = self._entering, None
            self._fails = 0
            if entered.why == RESUMED:
                # O bilhete em uso do portal (a conexão caiu no meio dele): o mesmo, sem contar.
                if s.ticket not in TICKETS or (s.ticket != "gold" and s.ticket != s.portal):
                    s.ticket = s.portal
                held = entered.detail[1] if len(entered.detail) > 1 else ""
                self._note_left(held)
                extra = f" ({held[:120]})" if held else ""
                await self._event(f"Mina: voltei para o bilhete em uso no portal {name}, sem "
                                  f"gastar outro{extra}")  # fmt: skip
            else:
                s.ticket = self._entering_ticket or s.portal
                s.tickets += 1
                s.used[s.ticket] = s.used.get(s.ticket, 0) + 1
                self._ticket_t0 = self._clock()
                left = entered.detail[1] if len(entered.detail) > 1 else "?"
                if left.isdigit():
                    self._note_seen(s.ticket, int(left) - 1)
                kind = "dourado" if s.ticket == "gold" else "bilhete"
                await self._event(f"Mina: entrei no portal {name}, {kind} {s.used[s.ticket]} "
                                  f"({entered.why}; havia {left})")  # fmt: skip
            s.live = True
            await self._write()
        elif s.ticket not in TICKETS:
            # Keeper reiniciado no meio de um bilhete de antes do dourado: o do portal.
            s.ticket = s.portal
        if here.in_mine and not s.live:
            # Keeper reiniciado no meio de um bilhete (arquivo de antes do `live`).
            s.live = True
            await self._write()
        ticket = s.ticket
        red = s.portal == "red"
        if self._ticket_t0 is None:
            self._ticket_t0 = self._clock()  # keeper reiniciado no meio: conta daqui
        started = self._ticket_t0
        checked = 0.0  # a última olhada na bag (vermelho)
        fought = Fight()  # a Fornalha no passo anterior
        dropped = 0  # pedrinhas jogadas fora neste bilhete
        complained: set[str] = set()
        landed = True  # herói (de novo) dentro: o modo da Praça e o estado do painel
        relink = False  # a conexão caiu: a página pode ter recarregado (o gancho de novo)
        out_since: float | None = None  # o herói fora da mina, sem o resumo, desde quando
        told = False  # o resumo atrasado do bilhete anterior já foi fechado (uma vez por bilhete)
        while True:
            phase = self._slot.phase
            if phase is not Phase.JOGANDO:
                if phase not in LINK_PHASES:
                    # Keeper desligado, assumido em outro aparelho, login: o herói não é mais nosso
                    # agora. O bilhete segue `live`: voltando a jogar, o keeper confere.
                    self.active = False
                    await self._set("parado", f"keeper não está jogando ({phase.value})")
                    return GATE_CHECK_S
                # Reconexão: nada de ler a tela (a classe da mina some) nem de clicar.
                await self._set("rodando", WAIT_LINK)
                relink, out_since = True, None
                if self._clock() - started > MAX_TRIP_S:
                    self.active = False
                    await self._set("parado", "mais de 3 h na mina")
                    return GATE_CHECK_S
                await self._sleep(STEP_S)
                continue
            if relink:
                relink = False
                async with self._ui_lock:
                    hooked, why = await self._mine.hook()
                if not hooked:
                    logger.info("mine: hook failed after the link came back (%s)", why)
            prio = self._flags.flags.mine_prio
            focus, fill, near, crystal = plan(prio)
            async with self._ui_lock:
                st = await self._mine.state()
            if st.afk:
                self.active = False
                await self._set("parado", AFK)
                return GATE_CHECK_S
            if not self._enabled(ticket):
                return await self._switched_off(name, started, dropped, inside=st.in_mine)
            if not st.in_mine:
                if out_since is None:
                    # O fim de verdade: o jogo tira o herói e mostra o resumo.
                    out_since = self._clock()
                    async with self._ui_lock:
                        summary = await self._mine.summary()
                    if summary.ok:
                        return await self._end(started, dropped, summary)
                elif self._clock() - out_since >= SETTLE_S:
                    async with self._ui_lock:
                        summary = await self._mine.summary(LAST_LOOK_MS)
                    if summary.ok:
                        return await self._end(started, dropped, summary)
                    back = await self._rejoin(name)
                    if isinstance(back, Result):
                        return await self._end(started, dropped, back)
                    if back == "end":
                        return await self._end(started, dropped)
                    if not isinstance(back, str):
                        return back
                    out_since, landed, relink = None, True, True
                await self._sleep(STEP_S)
                continue
            out_since = None
            self._note_left(st.plate)
            if st.over and not told and (self.ticket_left() or 0) > LATE_LEFT_S:
                told = True
                async with self._ui_lock:
                    old = await self._mine.summary(LAST_LOOK_MS)
                await self._late_summary(old.detail, s.tickets - 1)
            if landed:
                landed = False
                where = "na Praça" if red else "no portal azul"
                await self._set("rodando", f"minerando {where}")
                if red:
                    # Dono, 18/12: "não quero mais entrar hostil, vamos sempre pacífico. ou coloque
                    # toogle pra isso tbm": Pacífico, ou Hostil com a chave. O azul não tem modo.
                    war = self._flags.flags.mine_hostile
                    async with self._ui_lock:
                        stance = await self._mine.stance(war=war)
                    if not stance.ok:
                        mode = "Hostil" if war else "Pacífico"
                        await self._event(f"Mina: não consegui pôr o modo {mode}: "
                                          f"{self._why(stance)}")  # fmt: skip
            async with self._ui_lock:
                if st.down:
                    s.downs += 1
                    # Quem derrubou costuma estar na mesma sala (08/12: 2 quedas seguidas para o
                    # mesmo caçador): troca de sala quando o jogo deixa; senão, renasce. No azul
                    # não há sala para trocar, e com pedra rara na bag o jogo não troca ("não com
                    # pedra rara ou Coração na bag"): renasce na hora (18/12: esperando a troca, o
                    # herói ficou 30 s caído até o jogo o levantar sozinho, com o bilhete correndo).
                    rare = any(s.bag.get(item, 0) > 0 for item in RARES.values())
                    up = await self._mine.rise(swap=red and not rare)
                    what = "troquei de sala" if up.why == "trocou_de_sala" else "renasci"
                    if not up.ok:
                        what = f"não consegui levantar: {self._why(up)}"
                    lost = up.detail[0] if up.detail else ""
                    where = "na Praça" if red else "no portal azul"
                    await self._event(f"Mina: o herói caiu {where} ({s.downs}ª vez); {what}"
                                      + (f" ({lost[:160]})" if lost else ""))  # fmt: skip
                    continue
                bag = None
                if red and self._clock() - checked >= DISCARD_EVERY_S:
                    checked = self._clock()
                    if fought.fight:
                        bag = await self._mine.discard(BOSS_BELOW, BOSS_KEEP)
                    else:
                        bag = await self._mine.discard(DISCARD_BELOW, DISCARD_KEEP)
                # A Fornalha (19/12, dono: "quando o banner dela aparecer, vamos segui-la"): só na
                # Praça e com a chave; quem luta é o laço da página.
                boss = red and self._flags.flags.mine_boss
                step = await self._mine.step(focus, LOAD_S, SPEED, SLACK_S, fill, crystal, near,
                                             boss=boss)  # fmt: skip
            if bag is not None and bag.why == "jogou":
                qty = int(bag.detail[0]) if bag.detail and bag.detail[0].isdigit() else 0
                s.dropped += qty
                s.drops += 1
                if not dropped:
                    before, after = [*bag.detail, "?", "?", "?"][1:3]
                    await self._event(f"Mina: bag quase cheia na Praça ({before}): joguei fora "
                                      f"{qty} pedrinhas ({after})")  # fmt: skip
                dropped += qty
            elif bag is not None and not bag.ok and bag.why not in complained:
                complained.add(bag.why)
                await self._event("Mina: bag quase cheia e não joguei pedrinha fora: "
                                  + self._why(bag))  # fmt: skip
            if step.ok and step.in_mine:
                s.phase, s.card = step.phase, step.card
                s.rares, s.loads, s.bag = dict(step.rares), step.loads, dict(step.bag)
                s.games = dict(step.games)
                await self._fight_news(fought, step.fight)
                fought = step.fight
            elif not step.ok:
                logger.info("mine: step failed (%s)", step.why)
            if self._clock() - started > MAX_TRIP_S:
                self.active = False
                await self._set("parado", "mais de 3 h na mina")
                return GATE_CHECK_S
            await self._sleep(STEP_S)

    async def _rejoin(self, name: str) -> str | float | Result:
        """O herói fora da mina no meio do bilhete, sem o resumo, há `SETTLE_S` com o jogo
        conectado: a conexão caiu e o jogo tirou o herói, com o bilhete em uso no portal. Entra de
        novo nele, sem gastar outro. "back": o herói está na mina de novo; "end": o portal não tem
        bilhete em uso (o bilhete acabou sem o resumo, ou não deu para voltar a tempo); o resumo, se
        ele abriu no meio desta entrada (o bilhete acabou); um número: parar e esperar esse
        tempo."""
        s = self.state
        portal = s.portal if s.portal in PORTALS else "blue"
        await self._event(f"Mina: o herói saiu da mina no meio do bilhete {s.tickets} sem o "
                          "resumo do jogo (a conexão caiu?); entrando de novo no mesmo "
                          "bilhete")  # fmt: skip
        await self._set("rodando", f"voltando para o bilhete em uso no portal {name}")
        deadline = self._clock() + REJOIN_S
        why = ""
        while self._clock() < deadline:
            phase = self._slot.phase
            if phase is not Phase.JOGANDO:
                if phase not in LINK_PHASES:
                    self.active = False
                    await self._set("parado", f"keeper não está jogando ({phase.value})")
                    return GATE_CHECK_S
                await self._sleep(STEP_S)
                continue
            if not self._enabled(s.ticket):
                # Chave do bilhete desligada nesse meio: não volta (a perda foi confirmada).
                await self._event(f"Mina: portal {name} desligado no painel: não voltei para o "
                                  "bilhete em uso")  # fmt: skip
                return "end"
            async with self._ui_lock:
                hud = await self._hunt.state()
                here = await self._mine.state()
            if here.in_mine:
                return "back"
            if hud.afk or here.afk:
                self.active = False
                await self._set("parado", AFK)
                return GATE_CHECK_S
            if hud.in_hunt:
                # O herói numa caçada (alguém levou): sai dela, como entre dois bilhetes. O
                # `LEAVE_JS` não confirma a saída da mina, se a leitura estiver errada.
                async with self._ui_lock:
                    left = await self._hunt.leave()
                if not left.ok:
                    why = f"não saí da caçada: {self._why(left)}"
                    await self._sleep(REJOIN_EVERY_S)
                    continue
                await self._sleep(2.0)
            async with self._ui_lock:
                await self._mine.hook()
                entered = await self._mine.enter(portal, resume=True)
                await self._mine.close_panel()
            if entered.ok:
                if await self._wait_inside():
                    held = entered.detail[1] if len(entered.detail) > 1 else ""
                    self._note_left(held)
                    await self._event(f"Mina: voltei para o bilhete {s.tickets} no portal {name}, "
                                      "sem gastar outro"
                                      + (f" ({held[:120]})" if held else ""))  # fmt: skip
                    return "back"
                why = "cliquei em Entrar e o herói não entrou"
            elif entered.summary:
                return Result(True, "", entered.summary)
            elif entered.why == NO_HELD:
                await self._event(f"Mina: o portal {name} não tem bilhete em uso: o bilhete "
                                  f"{s.tickets} acabou sem o resumo do jogo")  # fmt: skip
                return "end"
            else:
                why = self._why(entered)
            await self._sleep(REJOIN_EVERY_S)
        await self._event(f"Mina: não voltei para o bilhete em uso no portal {name} em "
                          f"{REJOIN_S / 60:.0f} min ({why}); a viagem segue")  # fmt: skip
        return "end"

    async def _switched_off(self, name: str, started: float, dropped: int, inside: bool) -> float:
        """A chave do bilhete desligada no meio dele. Com a perda confirmada no painel: sai da
        mina (o único caso em que o keeper sai) e o resto do bilhete se perde. Sem a confirmação
        (o arquivo das chaves mexido, por exemplo): o herói fica com o AUTO até o bilhete acabar,
        como antes. Fora da mina (a conexão caiu): não volta para o bilhete."""
        confirmed = self._leave_asked()
        if not inside:
            if confirmed:
                self._leave_until = None
                await self._event(f"Mina: portal {name} desligado no painel: não voltei para o "
                                  "bilhete em uso")  # fmt: skip
            return await self._end(started, dropped)
        if confirmed:
            self._leave_until = None
            lost = self._left_text()
            async with self._ui_lock:
                out = await self._mine.leave()
            if not out.ok:
                self.active = False
                await self._set("erro", f"não consegui sair da mina: {self._why(out)}")
                return GATE_CHECK_S
            await self._event(f"Mina: portal {name} desligado no painel, com a confirmação: saí da "
                              "mina" + (f" e perdi {lost} do bilhete" if lost else ""))  # fmt: skip
            return await self._end(started, dropped)
        async with self._ui_lock:
            await self._mine.auto_on()
        self.active = False
        await self._set("parado", f"portal {name} desligado no painel: o herói fica com o AUTO "
                        "até o bilhete acabar")  # fmt: skip
        return GATE_CHECK_S

    async def _fight_news(self, before: Fight, now: Fight) -> None:
        """Os marcos da Fornalha nos eventos (19/12): acordou, caiu (ou voltou a dormir) e os
        sacos."""
        s = self.state
        if now.fight and not before.fight:
            self._fight_mark = dict(now.stats)
            s.boss["lutas"] = s.boss.get("lutas", 0) + 1
            await self._event("Mina: a Fornalha Viva acordou; o herói segue o banner e desvia dos "
                              "golpes dela")  # fmt: skip
            return
        if before.fight and not now.fight:
            got = _since(now.stats, self._fight_mark)
            s.boss["golpes"] = s.boss.get("golpes", 0) + got.get("hits", 0)
            if now.collecting or got.get("kills", 0):
                s.boss["quedas"] = s.boss.get("quedas", 0) + 1
                took = f"{round(now.kill_ms / 60000, 1)} min de luta; " if now.kill_ms else ""
                await self._event(f"Mina: a Fornalha Viva caiu ({took}{fight_text(got)}); "
                                  "pegando os sacos")  # fmt: skip
            else:
                await self._event(f"Mina: a luta com a Fornalha acabou sem ela cair "
                                  f"({fight_text(got)})")  # fmt: skip
        if before.collecting and not now.collecting and not now.fight:
            bags = _since(now.stats, self._fight_mark).get("bags", 0)
            s.boss["sacos"] = s.boss.get("sacos", 0) + bags
            await self._event(f"Mina: sacos da Fornalha: {bags} pegos; de volta aos veios")

    async def _after_off(self) -> float:
        """Chave desligada com a viagem nossa pela metade. Na mina: com a saída confirmada no
        painel, sai e perde o resto do bilhete; sem ela, espera o bilhete acabar sem mexer. Fora:
        fecha o resumo e volta para a caçada sem entrar com outro bilhete (nem no bilhete em uso
        de uma conexão caída), como as masmorras ao desligar."""
        try:
            async with self._ui_lock:
                hud = await self._hunt.state()
                inside = await self._mine.state()
            if inside.in_mine and self._leave_asked() and self.state.live:
                name = PORTAL_NAMES.get(self.state.portal, "")
                started = self._ticket_t0 if self._ticket_t0 is not None else self._clock()
                delay = await self._switched_off(name, started, 0, inside=True)
                if self._still_live():
                    return delay  # não saiu: o motivo está no painel
                async with self._ui_lock:
                    hud = await self._hunt.state()
                return await self._finish_day("mina desligada no painel", back=not hud.in_hunt)
            if inside.in_mine:
                self.active = False
                await self._set("parado", OFF_MID_TRIP)
                return GATE_CHECK_S
            if hud.afk or inside.afk:
                self.active = False
                await self._set("parado", AFK)
                return GATE_CHECK_S
            self.active = True
            # O bilhete acabou com a chave desligada: fecha o resumo (senão a volta esbarra nele)
            # e guarda a bag na conta.
            await self._end(None)
            return await self._finish_day("mina desligada no painel", back=not hud.in_hunt)
        except (PlaywrightError, TimeoutError) as exc:
            self.active = False
            await self._set("erro", f"tela interrompida: {explain(type(exc).__name__)}")
            return GATE_CHECK_S

    async def _end(
        self, started: float | None, dropped: int = 0, summary: Result | None = None
    ) -> float:
        """Um bilhete acabou (o jogo tira o herói e mostra o resumo): o que ficou na bag foi para a
        mochila. O próximo bilhete é no próximo passo. `summary`: o resumo já lido."""
        s = self.state
        if summary is None:
            async with self._ui_lock:
                summary = await self._mine.summary()
        s.live, s.left_s = False, -1
        # As falhas do Entrar são seguidas: as de antes deste bilhete não tiram o portal da viagem.
        self._fails = 0
        self._ticket_t0 = self._left_ts = None
        for item, qty in s.bag.items():
            if item != "pedrinha-da-mina" and qty > 0:
                s.kept[item] = s.kept.get(item, 0) + qty
        s.bag = {}
        minutes = "" if started is None else f" ({round((self._clock() - started) / 60)} min)"
        tiles = " ## ".join(summary.detail)[:300]
        thrown = f"; {dropped} pedrinhas jogadas fora (bag cheia)" if dropped else ""
        played = games_text(s.games)
        for key, n in s.games.items():
            s.games_trip[key] = s.games_trip.get(key, 0) + n
        s.games = {}
        if started is not None or summary.ok:
            await self._event(f"Mina: bilhete {s.tickets} acabou{minutes}{thrown}"
                              + (f"; {played}" if played else "")
                              + (f": {tiles}" if tiles else ""))  # fmt: skip
        await self._write()
        return 2.0

    async def _finish_day(self, cause: str, back: bool = True) -> float:
        """Fim da viagem do dia. O dia gravado é o da viagem, não o de agora: a das 23 h que passa
        da meia-noite não apaga a do dia seguinte."""
        s = self.state
        # `done`: os portais com bilhete jogado hoje (nesta viagem ou numa anterior do mesmo dia);
        # `tried`: os sem bilhete, com a hora da tentativa (só ela fica segura). A viagem anterior
        # de hoje ainda está no `last_trip` até o `_save_day`.
        day = s.trip_day or self._today()
        before = s.last_trip if s.last_day == day else {}
        done = set(done_portals(before)) | {p for p in TICKETS if s.used.get(p)}
        tried = {p: h for p, h in tried_portals(before).items() if p not in done}
        hour = self._trip_hour if self._trip_hour is not None else self._flags.flags.mine_hour
        tried.update({p: hour for p in s.empty if p not in done})
        trip = {"result": "ok" if s.tickets else cause, "tickets": s.tickets,
                "used": dict(s.used), "done": [p for p in TICKETS if p in done],
                "tried": {p: tried[p] for p in TICKETS if p in tried}, "rares": dict(s.rares),
                "kept": dict(s.kept), "loads": s.loads, "downs": s.downs,
                "dropped": s.dropped, "games": dict(s.games_trip)}  # fmt: skip
        if s.boss:
            trip["boss"] = dict(s.boss)
        gold_day = self._gold_today()
        if gold_day:
            trip["gold_day"] = gold_day
        # Os bilhetes do dia somados (o `used` é só desta viagem): os contadores do painel.
        prev = day_used(before)
        trip["day_used"] = {p: n for p in TICKETS
                            if (n := prev.get(p, 0) + s.used.get(p, 0)) > 0}  # fmt: skip
        await self._save_day(day, trip)
        got = ", ".join(f"{n} {k}" for k, n in s.rares.items()) or "nenhuma"
        kept = ", ".join(f"{n} {k}" for k, n in s.kept.items()) or "nenhuma"
        used = " + ".join(f"{n} {TICKET_NAMES[p]}" for p, n in s.used.items() if n)
        await self._event(f"Mina: {cause}; fim da viagem ({s.tickets} bilhetes"
                          + (f": {used}" if used else "") + f", {s.loads} cargas; "
                          f"raras pegas: {got}; guardadas: {kept}; {s.downs} quedas"
                          + (f"; {s.dropped} pedrinhas jogadas fora" if s.dropped else "")
                          + (f"; {games_text(s.games_trip)}" if s.games_trip else "")
                          + (f"; {boss_text(s.boss)}" if s.boss else "")
                          + ")")  # fmt: skip
        if not back:
            # O herói já está numa caçada (o dono levou): a volta não é mais nossa.
            self.active = False
            await self._save_spot(None)
            await self._set("esperando", f"{cause}; não mexi no herói")
            return GATE_CHECK_S
        return await self._go_back(cause)

    async def _go_back(self, cause: str) -> float:
        """Volta para a caçada do grupo; sem grupo, a caçada guardada (o mesmo das masmorras) ou,
        com a viagem começada fora de caçada, a última em que a rotina viu o herói."""
        await self._set("rodando", f"{cause}; voltando para a caçada")
        async with self._ui_lock:
            joined = await self._hunt.group_hunt()
        await self._late_summary(joined.summary, self.state.tickets)
        if joined.ok and await self._wait_hunt():
            return await self._back("caçada do grupo", cause)
        why = joined.why or "não entrou"
        spot, last = self._spot, ""
        if spot is None and self._home is not None and self._home_account == self.state.account:
            # 19/12, vaga 2: o líder do grupo nunca tem o botão; com a viagem começada na
            # cidade (depois de uma volta que falhou), não havia para onde voltar, e cada viagem
            # seguinte começava na cidade também. A última caçada em que o vimos quebra a fila.
            spot, last = self._home, " (a última em que o vi; a viagem começou fora de caçada)"
        if spot is not None and spot.op:
            for left in reversed(range(RETURN_TRIES)):
                async with self._ui_lock:
                    back = await self._hunt.return_to_hunt(spot)
                    await self._hunt.close_panel()
                await self._late_summary(back.summary, self.state.tickets)
                if back.ok and await self._wait_hunt():
                    return await self._back(spot.where + last, cause)
                why = back.why or "não entrou"
                if why not in SCREEN_NOT_READY or not left:
                    break
                logger.info("mine: hunts panel did not open (%s), %s tries left", why, left)
                await self._sleep(RETURN_EVERY_S)
                hud = await self._hunt.state()
                if hud.in_hunt:  # alguém o levou nesse meio: fica onde está
                    return await self._back("caçada", cause)
                if hud.afk:
                    break
        self.active = False
        await self._save_spot(None)
        logger.info("mine: no way back to the hunt (%s)", why)
        # O líder sem o botão e sem caçada guardada: o jogador precisa saber que é com ele, e
        # o que ensina o keeper (19/12, vaga 2: "sem_botao_do_grupo" não dizia nada).
        lost = why == "sem_botao_do_grupo" and (spot is None or not spot.op)
        told = f"não voltei para a caçada: {explain(why)}. "
        told += self.NO_HOME_HINT if lost else "Volte pela tela remota."
        await self._set("esperando", f"{cause}; {told}")
        await self._event(f"Mina: {cause}; {told}")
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
        await self._set("esperando", f"de volta à {where}; {self._wait_reason()}")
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
        # Os portais que hoje já foram (feitos, ou sem bilhete nesta hora) ficam de fora desta.
        today = self._today()
        # "Minerar agora": todos os portais ligados de novo (bilhete novo); o que não tiver é
        # pulado e fica em `tried` nesta hora, então a viagem da hora não repete a tentativa.
        done, tried = ((), ()) if self._asked() else self._held()
        self._now_until = None
        self._trip_hour = self._flags.flags.mine_hour
        s.trip_day = today
        self._trip_account = s.account
        s.rares, s.bag, s.kept, s.used = {}, {}, {}, {}
        s.empty = [p for p in TICKETS if p in done + tried]
        s.tickets, s.loads, s.downs, s.portal, s.ticket = 0, 0, 0, "", ""
        s.dropped, s.drops, s.games, s.games_trip = 0, 0, {}, {}
        s.boss, s.live, s.left_s = {}, False, -1
        self._ticket_t0 = self._left_ts = None
        self._empty_why = dict.fromkeys(done, "já jogado hoje")
        self._empty_why.update(dict.fromkeys(tried, f"sem bilhete às {self._trip_hour:02d}:00"))
        async with self._ui_lock:
            await self._mine.hook(reset="trip")
        await self._write()

    async def _save_spot(self, spot: HuntSpot | None) -> None:
        self._spot = spot
        if spot is not None and spot.op:
            self._home, self._home_account = spot, self.state.account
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
            days = raw.get("accounts")
            if isinstance(days, dict):
                self._days = {str(k): _day_entry(v) for k, v in days.items() if isinstance(v, dict)}
                self._trip_account = str(raw.get("trip_account") or "")
            else:
                # Arquivo de antes de 10/12, sem conta: o dia dele fica na conta "" (sem `account`
                # é a única; com ela, não segura conta nenhuma, porque não se sabe de qual era).
                self._days = {"": _day_entry(raw)}
            self.state.account = str(raw.get("account") or "")
            current = self._days.get(self.state.account, {})
            self.state.last_day = str(current.get("last_day") or "")
            self.state.last_trip = dict(current.get("last_trip") or {})
            self.state.trip_day = str(raw.get("trip_day") or "")
            until = raw.get("now_until")
            if isinstance(until, int | float) and until > self._clock():
                self._now_until = float(until)
            seen = raw.get("seen")
            if isinstance(seen, dict):
                self._seen = seen
            progress = raw.get("trip") if isinstance(raw.get("trip"), dict) else {}
            if self.state.trip_day and progress:
                tickets, downs = progress.get("tickets"), progress.get("downs")
                kept, used = progress.get("kept"), progress.get("used")
                empty = progress.get("empty")
                self.state.tickets = tickets if isinstance(tickets, int) else 0
                self.state.downs = downs if isinstance(downs, int) else 0
                if isinstance(kept, dict):
                    self.state.kept = {str(k): int(v) for k, v in kept.items()
                                       if isinstance(v, int)}  # fmt: skip
                if isinstance(used, dict):
                    self.state.used = {p: int(used[p]) for p in TICKETS
                                       if isinstance(used.get(p), int)}  # fmt: skip
                if isinstance(empty, list):
                    self.state.empty = [p for p in TICKETS if p in empty]
                ticket, dropped = progress.get("ticket"), progress.get("dropped")
                self.state.ticket = ticket if ticket in TICKETS else ""
                self.state.dropped = dropped if isinstance(dropped, int) else 0
                portal = progress.get("portal")
                self.state.portal = portal if portal in PORTALS else ""
                self.state.live = progress.get("live") is True
            home = raw.get("home")
            if isinstance(home, dict) and isinstance(home.get("op"), str) and home["op"]:
                self._home = HuntSpot(home["op"], str(home.get("dif") or ""),
                                      str(home.get("name") or home["op"]),
                                      spot_tab(home.get("tab")))  # fmt: skip
                self._home_account = str(home.get("account") or "")
            spot = raw.get("spot")
            if isinstance(spot, dict) and isinstance(spot.get("op"), str):
                self._spot = HuntSpot(spot["op"], str(spot.get("dif") or ""),
                                      str(spot.get("name") or spot["op"]),
                                      spot_tab(spot.get("tab")))  # fmt: skip
                self.state.return_to = self._spot.where

    async def _sync_account(self) -> None:
        """A conta ativa da vaga mudou (troca no painel): o dia e a última viagem passam a ser os
        dela. Viagem de outra conta pela metade fica como feita no dia dela (o navegador fechou
        na troca; o herói agora é outro)."""
        if self._account is None:
            return
        key = await asyncio.to_thread(self._account)
        s = self.state
        if self._trip_account == "" and s.trip_day:
            self._trip_account = s.account or key  # viagem de arquivo antigo: da conta de agora
        if key == s.account:
            return
        if s.trip_day and self._trip_account not in ("", key):
            trip = {"result": "conta trocada no meio da viagem", "tickets": s.tickets,
                    "done": list(TICKETS), "rares": dict(s.rares), "kept": dict(s.kept),
                    "loads": s.loads, "downs": s.downs}  # fmt: skip
            self._days[self._trip_account] = {"last_day": s.trip_day, "last_trip": trip}
            s.trip_day, self._trip_account = "", ""
            s.rares, s.bag, s.kept = {}, {}, {}
            s.tickets, s.loads, s.downs = 0, 0, 0
            s.live, s.left_s, self._ticket_t0 = False, -1, None
            self.active = False
            self._fails, self._entering = 0, None
            self._spot, s.return_to = None, ""
            await self._event("Mina: a conta da vaga mudou no meio da viagem; a viagem de hoje da "
                              "conta anterior ficou como feita")  # fmt: skip
        s.account = key
        current = self._days.get(key, {})
        s.last_day = str(current.get("last_day") or "")
        s.last_trip = dict(current.get("last_trip") or {})
        await self._write()

    async def _save_day(self, day: str, trip: dict[str, Any]) -> None:
        """Dia feito (a viagem acabou, ou não deu para entrar): só amanhã de novo, nesta conta."""
        self.state.last_day = day
        self.state.last_trip = trip
        self.state.trip_day = ""
        self.state.live = False
        self._days[self.state.account] = {"last_day": day, "last_trip": trip}
        self._trip_account = ""
        self._fails, self._entering = 0, None
        await self._write()

    async def _write(self) -> None:
        if self._day_path is None:
            return
        s = self.state
        # `last_day` e `last_trip` no topo são os da conta ativa (o formato de antes, para um
        # rollback ler); `accounts` guarda o dia de cada conta.
        data = {"last_day": s.last_day, "trip_day": s.trip_day, "last_trip": s.last_trip,
                "account": s.account, "trip_account": self._trip_account,
                "accounts": self._days, "now_until": self._now_until, "seen": self._seen,
                "spot": asdict(self._spot) if self._spot else None,
                "home": ({**asdict(self._home), "account": self._home_account}
                         if self._home else None),
                "trip": {"tickets": s.tickets, "kept": s.kept, "downs": s.downs, "used": s.used,
                         "empty": s.empty, "ticket": s.ticket, "dropped": s.dropped,
                         "live": s.live, "portal": s.portal}}  # fmt: skip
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
        out["portals"] = [p for p in TICKETS if self._enabled(p)]
        # Para o painel pedir a confirmação ao desligar a chave do bilhete em andamento.
        out["ticket_flag"] = self.live_flag()
        out["ticket_left_s"] = self.ticket_left()
        out["day"] = self.day_view()
        return out


def _day_entry(raw: dict[str, Any]) -> dict[str, Any]:
    trip = raw.get("last_trip")
    return {"last_day": str(raw.get("last_day") or ""),
            "last_trip": trip if isinstance(trip, dict) else {}}  # fmt: skip
