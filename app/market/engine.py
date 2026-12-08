"""Motor do câmbio: dado o book, os lotes e o saldo, as ordens que o robô quer agora. Função pura
(sem I/O nem relógio próprio), como `policy.py`: a tabela inteira cabe em teste.

Regras do dono (docs/mercado/plano.md, seção 4b):
- sem base (dono, 03/12: "o keeper pode usar todo meu dinheiro"): a carteira inteira é giro, sem
  teto de %. O que limita são as 6 ordens por lado (12 no câmbio) e, nos materiais, as 200 chaves.
  A `Base` segue no `Snapshot` (0 e 0 por padrão; era 100💎 + 30M de ouro até 03/12) para quem
  quiser voltar a guardar um tanto fora do giro pelo Env;
- vende só lote com custo, a custo + 1 no mínimo; recompra no máximo à média das vendas - 1;
- preço: 1 melhor que o melhor rival da mesma classe de tamanho, na página 1 (10 linhas por
  lado): sardinha (até 30💎, os nossos 5/10/15) com sardinha, tubarão (31 a 99, o nosso 50) com
  tubarão; baleia (100+) não se cobre (dono, 29/11);
- saiu da página 1 (ou vai vencer, 24 h) → reposiciona; a COMPRA sobe também quando perde o topo
  (29/11: as recompras paradas em 5º lugar não enchiam), até 3 por olhada;
- só se disputa rival que dá para passar (além do teto/piso ou do outro lado do book, não define o
  preço) e ordem nossa mais de 1% melhor que o topo pede volta para perto dele (29/11: compras a
  749.999 com o 2º lugar em 681.013);
- isca: rival colado no outro lado do book (lance a menos de 1% da menor venda, venda a menos de
  1% do maior lance) não define preço, e o robô nunca chega a 1% do outro lado (29/11 18:45: o
  lance de 744.900 com venda a 745.000 levou as compras de 681k a 744.901, e às 19:19 venderam
  45💎 nelas);
- salto (08/12): lance sem companhia (até 30💎 de rivais nos 2,5% abaixo dele) não define o preço
  da compra (o paradox69 a 800.000 com o resto a 710.201: venderam 11💎 na nossa a 800.001);
- as vagas de compra vão primeiro para os lotes maiores;
- na alta (ou sem série ainda) no máximo metade do cristal de giro fica vendido ou à venda, e as
  vendas novas sobem em escada a partir do topo (29/11: o robô ficou 76% em ouro com o cristal
  subindo, e a varredura levou as nossas vendas, as mais baratas do book);
- pivô: na venda segura (perda só com queda forte e lote > 72 h); na recompra entra com até 3% de
  perda depois de 12 h de alta;
- lucro em cristal (chave "Lucro em ouro" desligada, 02/12): a recompra gasta todo o ouro que a
  venda rendeu, e o cristal a mais vai para o lote "lucro em cristal";
- sem vai e vem (30/11): a escada para na 7ª linha da página 1 e venda nova sem degrau livre não
  entra; ordem recém-postada não se mexe (venda 30 min, compra 10 min); venda só sobe com o degrau
  3% acima e 1 h de book; o mesmo lado e tamanho reposicionado 3 vezes na hora para de correr
  atrás do topo (na madrugada de 29-30/11 foram 61 cancelamentos de venda para 10 vendas).

A trava (`guard.py`) confere tudo de novo antes de qualquer clique.
"""

from __future__ import annotations

import math
import statistics
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass, field
from enum import StrEnum
from typing import Any

from app.market.ledger import Lot, LotState, PricePoint
from app.market.model import ExchangeOrder, Side, Wallet

SIZES = frozenset({5, 10, 15, 50})
# Ordem de preferência dos lotes de cada lado (regra 8: 5/10/15/50, até 6 por lado).
SIZE_PRIORITY = (10, 5, 15, 50, 10, 50)
MAX_PER_SIDE = 6
PAGE_ROWS = 10
# Classes de tamanho (dono, 29/11): sardinha até 30💎, tubarão de 31 a 99, baleia de 100 para cima.
# Cada lote nosso disputa preço só com a sua classe; o "topo acessível" (melhor lote de até 30💎)
# segue sendo o das sardinhas, que fixa o meio do book e a faixa da trava.
WALL = 30
WHALE = 100
RENEW_BEFORE_S = 30 * 60
# Motivo da renovação antes de vencer: a trava deixa ela passar do teto de cancelamentos por hora.
RENEW_REASON = "vence em menos de 30 min"
# Lucro em ouro (30/11): a compra de ouro novo abriria lote (a sobra viraria cristal); a aberta sai.
GOLD_PROFIT_REASON = "lucro em ouro: compra de cristal novo sai"
# Quanto o desempate de preço (`_Prices.free`) anda a partir do alvo: a trava usa para conferir que
# a recompra com lucro em cristal não paga mais do que a venda rendeu.
PRICE_NUDGE = 5
DAY_S = 86_400.0
# Cada reposição é cancelar + postar e a trava deixa 6 ações por ciclo: até 3 por olhada, senão a
# trava aceitaria só os cancelamentos e o lado ficaria vazio até a olhada seguinte.
MAX_REPOSITIONS = 3
# Venda na alta (dono, 29/11, "implementar os três"): com a tendência acima de +2%/dia, ou sem os
# 3 dias de série ainda, no máximo metade do cristal de giro fica vendido ou à venda.
HOLD_TREND_PER_DAY = 0.02
HOLD_SHARE = 0.5
# Escada de venda: a 1ª venda no topo - 1, cada uma seguinte 1% acima, até a 7ª linha da página 1
# e dentro da faixa da trava (±15% do meio do book; 14,9% para não encostar). Era 2,5% até 30/11:
# com o topo a 784k e a 7ª linha perto de 800k cabiam 1 ou 2 vendas, e o robô tinha 15💎 à venda de
# 293 (dono: "não tem como a gente ficar segurando o cristal pra sempre").
LADDER_STEP = 0.01
LADDER_BAND = 0.149
# Ordem nossa melhor que o topo pede por mais de 1% (o rival que ela passava saiu) volta para perto
# dele: compra desce, venda sobe (dono, 29/11: "a margem que estamos deixando na mesa"). Abaixo de
# 1% não compensa cancelar e repostar.
STEP_BACK_SHARE = 0.01
# Na compra a folga é 0,3% (dono, 03/12: "ok, pode apertar pra 0,3"). Às 11:15 a compra do robô
# estava a 765.001 com o lance seguinte a 761.000: 0,5% acima do necessário, e com 1% ficava. Vale
# enquanto o cérebro não mexe no `step_back`; mexeu, o valor dele vale para os dois lados.
BID_STEP_BACK_SHARE = 0.003
# Compra em dois níveis (dono, 03/12: "sim, 1, 2 e 3"). Toda compra do robô ia para o topo + 1 (a
# venda tem escada, a compra não tinha). Em 03/12 as 4 recompras estavam a 775.001/775.002 para
# cobrir um rival sozinho (kazumitsu, 775.000); o nível seguinte era 760k, com ~85💎 de lances. O
# hexatombe despejou 41💎 nas quatro de uma vez: até ~0,4M pagos a mais. E cada +1 de um rival
# movia todas: 38 cancelamentos para 20 compras nas últimas 93 ordens (a venda: 4 para 26).
# - Nível = lances a até 0,5% do melhor rival da classe. Topo fino = nível com até 30💎 de rivais.
# - Com o topo fino e um nível abaixo, só UMA compra do robô (a mais cara) cobre o topo. As outras
#   ficam 1 acima do nível de baixo, no máximo 2,5% abaixo do topo (book ralo não vira lance morto).
# - Topo com mais de 30💎 de rivais é nível de verdade: todas vão nele, como antes.
# - As de baixo só se mexem com mais de `BID_STEP_BACK_SHARE` de distância do alvo, para cima ou
#   para baixo: a guerra de +1 fica só com a que cobre o topo.
BID_TIER_GAP = 0.005
BID_TIER_THIN = 30
BID_TIER_MAX_DROP = 0.025
# Salto (dono, 08/12: "mais uma ordem completamente fora"). Às 09:30 o paradox69 pôs 10💎 a 800.000,
# 12,6% acima de todo o resto (710.201, com 170💎). A recompra, sozinha na classe e por isso a que
# cobre o topo, foi a 800.001; ele baixou o dele para 720.000 e às 09:39 venderam 11💎 na nossa:
# ~0,99M a mais. Em 06/12 foi igual com um lance de 891.177 e o seguinte a 836.015. Lance de verdade
# tem companhia: o topo só define preço com mais de `BID_TIER_THIN`💎 de rivais até `BID_JUMP`
# abaixo dele. Sem isso ele sai da conta (e o seguinte é testado do mesmo jeito: dois lances soltos
# não puxam), para todas as compras. Book sem nenhum nível assim (ralo): vale o topo, como antes.
BID_JUMP = 0.025
# Isca (dono, 29/11: "proteção contra isca"): lance a menos de 1% da menor venda (ou venda a menos
# de 1% do maior lance) não é topo para disputar. Cobrir ele é comprar pelo preço de venda: às 18:45
# um lance de 744.900, com venda a 745.000, levou as nossas compras de 681k a 744.901; ele sumiu às
# 19:14 e às 19:19 venderam 45💎 nelas. O robô também nunca chega a 1% do outro lado.
BAIT_SPREAD = 0.01
# Sem vai e vem (30/11). Na madrugada de 29-30/11 o robô cancelou 61 vendas para vender 10: a
# escada parava na 10ª linha da página 1, os degraus de cima caíam todos no mesmo preço colado
# nela, e qualquer venda nova de um rival abaixo empurrava as nossas para a linha 11 ("saiu da
# página 1": cancela e reposta 3 por olhada; a 10ª linha saindo, "venda abaixo do necessário" subia
# todas de novo). Agora:
# - o último degrau fica na 7ª linha (3 de folga) e venda nova sem degrau livre até ela não entra
#   (o cristal espera em vez de empilhar no mesmo preço);
LADDER_ROW = 7
# - ordem recém-postada não se mexe: venda com menos de 30 min, compra com menos de 10 min (vencer
#   em 30 min continua valendo sempre);
ASK_MIN_AGE_S = 30 * 60.0
BID_MIN_AGE_S = 10 * 60.0
# - venda só sobe para o seu degrau se ele estiver mais de 3% acima e ela tiver 1 h de book;
STEP_UP_SHARE = 0.03
STEP_UP_MIN_AGE_S = 60 * 60.0
# - guerra de +1: o mesmo lado e tamanho reposicionado 3 vezes na última hora não corre mais atrás
#   do topo nem da página 1 (só renova antes de vencer e desce a compra que ficou cara) até a hora
#   esfriar. É o que a trade 1 fazia na mão com os lotes pequenos que passavam a gente de 1 em 1.
MAX_MOVES_HOUR = 3

# Pivô (seção 4b, decidido pelo histórico de 21-29/11).
PIVOT_SELL_LOSS = 0.05
PIVOT_SELL_AFTER_S = 72 * 3600.0
PIVOT_SELL_DROP_PER_DAY = -0.02
PIVOT_SELL_PER_DAY = 1
PIVOT_BUY_LOSS = 0.03
PIVOT_BUY_AFTER_S = 12 * 3600.0
PIVOT_BUY_PER_DAY = 2
# Pivô decidido pelo cérebro (revisão de 01/12): ele dispensa a tendência e as 72 h/12 h da regra
# fixa, mas não um lote que caiu há minutos. Travado há pelo menos 24 h (venda) ou 6 h (recompra).
BRAIN_PIVOT_SELL_AFTER_S = 24 * 3600.0
BRAIN_PIVOT_BUY_AFTER_S = 6 * 3600.0


@dataclass(frozen=True, slots=True)
class Knobs:
    """Os botões do motor que o cérebro (F5, plano seção 7) mexe, cada um com validade e faixa
    (`app/brain/advice.py` corta). O padrão é o motor de sempre: sem cérebro, nada muda.

    - `hold_share`: metade segurada na alta (0,3 a 0,8);
    - `ladder_step`: degrau da escada de venda (1% a 5%);
    - `bait_spread`: linha da isca (0,5% a 3%);
    - `step_back`: volta para perto do topo (0,5% a 3%);
    - `paused`: lado sem ordem nova nem corrida atrás do topo (renovar e descer compra cara seguem);
    - `pivots`: lote -> perda máxima aceita no pivô (dentro de 5% venda / 3% compra) ou None
      (pivô negado). Lote fora do mapa segue a regra fixa da seção 4b.
    O teto de compra nova do cérebro entra no `Snapshot.fresh_ceiling` (o runner junta)."""

    hold_share: float = HOLD_SHARE
    ladder_step: float = LADDER_STEP
    bait_spread: float = BAIT_SPREAD
    step_back: float = STEP_BACK_SHARE
    paused: frozenset[Side] = frozenset()
    pivots: Mapping[int, float | None] = field(default_factory=dict)


class Kind(StrEnum):
    POST = "postar"
    CANCEL = "cancelar"


@dataclass(frozen=True, slots=True)
class Base:
    diamonds: int
    gold: int


@dataclass(frozen=True, slots=True)
class RobotOrder:
    """Ordem de câmbio aberta que o robô criou (o livro guarda o id do `MarketCreated`)."""

    listing_id: int
    side: Side
    diamonds: int
    gold: int
    lot_id: int | None
    expires_ms: int
    # Hora de criação que o jogo devolveu no `MarketCreated` (0 = desconhecida: conta como antiga).
    created_ms: int = 0

    @property
    def unit(self) -> int:
        return self.gold // self.diamonds

    def age(self, now: float) -> float:
        """Segundos no book; sem a hora de criação, conta como antiga (pode se mexer)."""
        return now - self.created_ms / 1000 if self.created_ms else math.inf


@dataclass(frozen=True, slots=True)
class Trend:
    """Variação diária do menor ask acessível nos últimos 3 dias (fração; 0,05 = +5%/dia) e quantos
    dos últimos 2 dias caíram mais que 2%. None quando falta série."""

    per_day: float | None = None
    down_days: int = 0


@dataclass(frozen=True, slots=True)
class Snapshot:
    now: float
    wallet: Wallet
    base: Base
    book: tuple[ExchangeOrder, ...]
    lots: tuple[Lot, ...]
    robot_orders: tuple[RobotOrder, ...] = ()
    deposit: int = 1
    listing_headroom: int = 0
    fresh_ceiling: int | None = None
    trend: Trend = field(default_factory=Trend)
    pivots_today: Mapping[str, int] = field(default_factory=dict)
    # Jogadores que o robô nunca ultrapassa no book (minúsculas): MARKET_FRIENDS.
    friends: frozenset[str] = frozenset()
    # O que o robô fez na última hora (o runner conta): reposições por (lado, tamanho) para a
    # guerra de +1, e ações e cancelamentos para o teto por hora da trava (G7).
    moves_last_hour: Mapping[tuple[Side, int], int] = field(default_factory=dict)
    actions_last_hour: int = 0
    cancels_last_hour: int = 0
    # Lucro em ouro (chave do painel, 30/11): a sobra de cada volta fica em ouro. Sem compra nova
    # com o ouro de giro e a compra nova aberta sai; a recompra traz o mesmo cristal que vendeu.
    # Desligada é lucro em cristal (02/12): a recompra gasta todo o ouro da venda (`rebuy_size`).
    gold_profit: bool = False
    knobs: Knobs = field(default_factory=Knobs)


@dataclass(frozen=True, slots=True)
class Action:
    kind: Kind
    side: Side
    diamonds: int
    unit: int
    reason: str
    lot_id: int | None = None
    listing_id: int | None = None
    pivot: bool = False
    # Postagem que só vale se o cancelamento desta ordem (listing_id) acontecer: a repostagem de
    # uma ordem reposicionada e o lote que ganha a vaga de outro.
    after: int | None = None

    @property
    def gold(self) -> int:
        return self.unit * self.diamonds

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["kind"] = self.kind.value
        data["side"] = self.side.value
        data["gold"] = self.gold
        return data


@dataclass(frozen=True, slots=True)
class Plan:
    actions: tuple[Action, ...]
    notes: tuple[str, ...]
    # Lote -> está "travado" (sem venda com lucro / acima do teto) agora? O runner guarda desde
    # quando.
    flags: Mapping[int, bool]


# --- book ------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Row:
    """Uma linha da tela: ordens iguais do mesmo jogador viram uma linha ("x3" na tela)."""

    price: float
    diamonds: int
    seller: str
    count: int


def rows(orders: Iterable[ExchangeOrder], side: Side) -> list[Row]:
    grouped: Counter[tuple[float, int, str]] = Counter(
        (o.price, o.diamonds, o.seller) for o in orders if o.side is side and o.active
    )
    out = [Row(p, d, s, n) for (p, d, s), n in grouped.items()]
    out.sort(key=lambda r: r.price, reverse=side is Side.BID)
    return out


def best(orders: Iterable[ExchangeOrder], side: Side, accessible: bool = True) -> float | None:
    prices = [
        o.price
        for o in orders
        if o.side is side and o.active and (not accessible or o.diamonds <= WALL)
    ]
    if not prices:
        return None
    return min(prices) if side is Side.ASK else max(prices)


def mid(orders: Sequence[ExchangeOrder]) -> float | None:
    """Meio do book entre os topos acessíveis (até 30💎). Lance solto acima do resto (salto, 08/12)
    não entra: com o paradox69 a 800.000 e o resto a 710.201, o meio subia 45k e a faixa da trava
    (±15%) barrava a compra no nível de verdade."""
    bids = [o for o in orders if o.side is Side.BID and o.active]
    real = _real_bid_top(bids)
    ask = best(orders, Side.ASK)
    bid = best((o for o in bids if real is None or o.price <= real), Side.BID)
    if ask is None or bid is None:
        return None
    return (ask + bid) / 2


def size_class(diamonds: int) -> int:
    """Classe de quem negocia um lote deste tamanho (dono, 29/11: "sardinha briga com sardinha,
    tubarão contra tubarão"): 0 = sardinha (até 30💎: os nossos 5/10/15), 1 = tubarão (31 a 99💎:
    o nosso 50), 2 = baleia (100💎 ou mais: nenhum lote nosso é desse tamanho)."""
    return 0 if diamonds <= WALL else 1 if diamonds < WHALE else 2


def competitive_unit(
    market: Sequence[ExchangeOrder],
    side: Side,
    size: int,
    friends: frozenset[str] = frozenset(),
    limit: int | None = None,
    bait: float = BAIT_SPREAD,
    tier: int = 0,
) -> int | None:
    """O preço por 💎 que põe o nosso lote de `size` no topo da sua classe de tamanho: 1 melhor que
    o melhor rival da mesma classe (`size_class`). Quem negocia 10💎 não fecha o lote de 37 nem o
    de 150, então só se cobre quem disputa o mesmo comprador (ou vendedor): sardinha com sardinha,
    tubarão com tubarão, e baleia nunca. Sem rival da classe, vale o topo das sardinhas (a regra de
    todo tamanho até 29/11) e, sem elas, o lado inteiro. Fica na página 1 se der para entrar nela,
    dentro da faixa da trava (±14,9% do meio), e nunca chega a 1% do outro lado (isca, abaixo).

    Amigo (`friends`, em minúsculas; o acais em 25/11: "deixa igual, somos amigos") nunca é
    ultrapassado: no máximo empata.

    Só se disputa quem dá para passar (29/11): rival além do outro lado do book (lance acima da
    menor venda, mesmo de baleia) ou além de `limit` (teto da recompra, piso da venda) não define o
    preço. Pagar o máximo para ficar atrás dele é margem na mesa: às 18:12 um lance de 809.000,
    acima da venda de 750.000 de uma baleia, levou as recompras a 749.999 com o topo alcançável em
    681.013, e elas encheram lá. Sem nenhum rival alcançável, o cálculo de sempre (o chamador corta
    no limite).

    Isca (`BAIT_SPREAD`): rival a menos de 1% do outro lado do book (lance colado na menor venda,
    venda colada no maior lance) nem entra na conta, e o alvo nunca passa dessa linha. Só ele colado
    lá: o robô fica na linha (o mais competitivo que ela deixa).

    Salto (só na compra, 08/12): lance sem companhia (`_real_bid_top`) não define preço; a conta
    segue do primeiro lance que tem mais de `BID_TIER_THIN`💎 de rivais até `BID_JUMP` abaixo dele.

    `tier` (só na compra, 03/12): 0 é a compra que cobre o topo; 1 são as outras, que com o topo
    fino ficam 1 acima do nível de baixo (`BID_TIER_GAP`, `BID_TIER_THIN`, `BID_TIER_MAX_DROP`). Sem
    topo fino ou sem nível abaixo, as duas dão o mesmo preço."""
    rivals, line = _contenders(market, side, bait)
    if not rivals:
        return None
    mine = size_class(size)
    peers = (
        [o for o in rivals if size_class(o.diamonds) == mine]
        or [o for o in rivals if size_class(o.diamonds) == 0]
        or rivals
    )
    bound = limit
    if line is not None:
        if bound is None:
            bound = line
        else:
            bound = max(bound, line) if side is Side.ASK else min(bound, line)
    reach = peers
    if bound is not None:
        beatable = [o for o in peers if (o.price > bound if side is Side.ASK else o.price < bound)]
        reach = beatable or peers
    if side is Side.BID:
        real = _real_bid_top(rivals)
        if real is not None:
            reach = [o for o in reach if o.price <= real] or reach
    pals = [o.price for o in reach if o.seller.casefold() in friends]
    page = rows(market, side)
    if side is Side.ASK:
        target = math.ceil(min(o.price for o in reach)) - 1
        if len(page) >= PAGE_ROWS:
            cut = math.ceil(page[PAGE_ROWS - 1].price) - 1
            if bound is None or cut >= bound:
                target = min(target, cut)
        if pals:
            target = max(target, math.ceil(min(pals)))
    else:
        target = math.floor(max(o.price for o in reach)) + 1
        cut = None
        if len(page) >= PAGE_ROWS:
            cut = math.floor(page[PAGE_ROWS - 1].price) + 1
            if bound is None or cut <= bound:
                target = max(target, cut)
            else:
                cut = None
        below = _level_below(reach) if tier > 0 else None
        if below is not None:
            top = max(o.price for o in reach)
            lower = max(math.floor(below) + 1, math.floor(top * (1 - BID_TIER_MAX_DROP)))
            if cut is not None:
                lower = max(lower, cut)
            target = min(target, lower)
        if pals:
            target = min(target, math.floor(max(pals)))
    reference = mid(market)
    if reference is not None:
        low = math.ceil(reference * (1 - LADDER_BAND))
        high = math.floor(reference * (1 + LADDER_BAND))
        target = min(max(target, low), high)
    if line is not None:
        target = max(target, line) if side is Side.ASK else min(target, line)
    return target if target > 0 else None


def _contenders(
    market: Sequence[ExchangeOrder], side: Side, bait: float
) -> tuple[list[ExchangeOrder], int | None]:
    """Os rivais de `side` que contam para o preço e a linha da isca (None sem o outro lado):
    rival a menos de `bait` do outro lado do book sai, a não ser que sejam todos."""
    rivals = [o for o in market if o.side is side and o.active and not o.mine]
    other_side = best(market, Side.BID if side is Side.ASK else Side.ASK, accessible=False)
    if not rivals or other_side is None:
        return rivals, None
    line = (math.ceil(other_side * (1 + bait)) if side is Side.ASK
            else math.floor(other_side * (1 - bait)))  # fmt: skip
    kept = [o for o in rivals if (o.price > line if side is Side.ASK else o.price < line)]
    return kept or rivals, line


def _real_bid_top(bids: Sequence[ExchangeOrder]) -> float | None:
    """O lance mais alto que tem companhia: mais de `BID_TIER_THIN`💎 de rivais (de qualquer
    tamanho, ele incluído) entre ele e `BID_JUMP` abaixo. Os de cima dele são salto e não definem
    preço. None = nenhum lance tem (book ralo): vale o topo de sempre."""
    for top in sorted({o.price for o in bids}, reverse=True):
        floor = top * (1 - BID_JUMP)
        if sum(o.diamonds for o in bids if floor <= o.price <= top) > BID_TIER_THIN:
            return top
    return None


def bid_jump(
    market: Sequence[ExchangeOrder], bait: float = BAIT_SPREAD
) -> tuple[float, float] | None:
    """(maior lance, lance que vale) quando o topo da compra é salto; None quando não é."""
    rivals, _ = _contenders(market, Side.BID, bait)
    real = _real_bid_top(rivals)
    if real is None:
        return None
    top = max(o.price for o in rivals)
    return (top, real) if top > real else None


def _level_below(bids: Sequence[ExchangeOrder]) -> float | None:
    """Com o topo da compra fino (até `BID_TIER_THIN`💎 de rivais a `BID_TIER_GAP` do melhor), o
    melhor preço do nível de baixo. None com o topo grosso ou sem nada abaixo dele."""
    top = max(o.price for o in bids)
    edge = top * (1 - BID_TIER_GAP)
    if sum(o.diamonds for o in bids if o.price >= edge) > BID_TIER_THIN:
        return None
    return max((o.price for o in bids if o.price < edge), default=None)


def on_page_one(market: Sequence[ExchangeOrder], side: Side, unit: int) -> bool:
    """Um lote nosso a `unit` por 💎 entraria nas 10 primeiras linhas? Empate fica atrás de quem já
    estava (a ordem mais nova entra depois)."""
    page = rows(market, side)
    if side is Side.ASK:
        ahead = sum(1 for r in page if r.price <= unit)
    else:
        ahead = sum(1 for r in page if r.price >= unit)
    return ahead < PAGE_ROWS


# --- tendência -------------------------------------------------------------------------------


def trend(points: Sequence[PricePoint], now: float, days: int = 3) -> Trend:
    """Mediana diária do menor ask acessível nas últimas `days` janelas de 24 h."""
    medians: list[float] = []
    for i in range(days, 0, -1):
        lo, hi = now - i * DAY_S, now - (i - 1) * DAY_S
        window = [p.best_ask for p in points if lo <= p.at < hi and p.best_ask]
        if not window:
            return Trend()
        medians.append(float(statistics.median(window)))
    per_day = (medians[-1] / medians[0]) ** (1 / (days - 1)) - 1 if days > 1 else 0.0
    down = 0
    for prev, cur in zip(medians[-2::-1], medians[:0:-1], strict=False):
        if cur / prev - 1 < PIVOT_SELL_DROP_PER_DAY:
            down += 1
        else:
            break
    return Trend(per_day=per_day, down_days=down)


# --- plano -----------------------------------------------------------------------------------


class _Prices:
    """Preços já usados por ordens do robô, por lado e tamanho. Duas ordens iguais não se
    distinguem em "Minhas vendas" e o cancelamento fica ambíguo (29/11: duas vendas de 10💎 a
    850.000 travaram o ciclo), então cada postagem procura o preço livre mais perto do alvo: para
    o lado mais competitivo (venda desce, compra sobe) até o piso/teto do lote e sem cruzar o book;
    não cabendo, para o outro lado."""

    def __init__(self, orders: Sequence[RobotOrder], market: Sequence[ExchangeOrder]) -> None:
        self.taken = {(o.side, o.diamonds, o.unit) for o in orders}
        bid = best(market, Side.BID, accessible=False)
        ask = best(market, Side.ASK, accessible=False)
        self._ask_min = math.floor(bid) + 1 if bid is not None else 1
        self._bid_max = math.ceil(ask) - 1 if ask is not None else None

    def free(
        self, side: Side, diamonds: int, unit: int, limit: int | None,
        own: tuple[Side, int, int] | None = None,
    ) -> int:  # fmt: skip
        taken = self.taken - {own} if own else self.taken
        toward = -1 if side is Side.ASK else 1
        for direction in (toward, -toward):
            for k in range(PRICE_NUDGE + 1):
                price = unit + direction * k
                if price <= 0:
                    break
                if side is Side.ASK and price < max(limit or 1, self._ask_min):
                    break
                if side is Side.BID and (
                    (limit is not None and price > limit)
                    or (self._bid_max is not None and price > self._bid_max)
                ):
                    break
                if (side, diamonds, price) not in taken:
                    return price
        return unit

    def take(self, side: Side, diamonds: int, unit: int) -> None:
        self.taken.add((side, diamonds, unit))

    def release(self, side: Side, diamonds: int, unit: int) -> None:
        self.taken.discard((side, diamonds, unit))


def _limit(snap: Snapshot, side: Side, lot: Lot | None, target: int) -> int | None:
    """O piso (venda) ou teto (compra) que o desempate de preço não pode passar; no pivô, o próprio
    alvo (que já passou do piso/teto normal de propósito)."""
    if side is Side.ASK:
        floor = (lot.cost_unit + 1) if lot is not None and lot.cost_unit is not None else 1
        return min(floor, target)
    if lot is not None and lot.sale_unit is not None:
        return max(lot.sale_unit - 1, target)
    if snap.fresh_ceiling is not None:
        return max(snap.fresh_ceiling, target)
    return None


# --- lucro em cristal (02/12) ------------------------------------------------------------------
# Dono, 02/12: "Se a gente quer lucrar em ouro, você compra cristal barato e vende caro. A diferença
# do lote fica em ouro (...) Se você quer lucrar em cristal (...) eu vendo cristal caro e compro
# barato. O lucro fica em cristal." Até aqui a recompra trazia o mesmo cristal que vendeu e a sobra
# só virava cristal pela compra com ouro de giro, que vinha depois das recompras: na madrugada de
# 01-02/12 as 6 vagas de compra foram todas de recompra, a compra nova nunca saiu e os 13,3M de
# lucro de 26 voltas ficaram em ouro (e nos pedidos de chave). Agora a recompra gasta o que a venda
# rendeu: vendeu 10💎 a 800k, recompra 11💎 a 720k. O cristal a mais vai para o lote "lucro em
# cristal" (o livro separa) e o troco que não paga 1💎 fica de crédito no lote para a volta
# seguinte.


def rebuy_budget(lot: Lot) -> int:
    """Ouro que a recompra do lote pode gastar: o que a venda rendeu mais o crédito da volta
    anterior."""
    return (lot.sale_unit or 0) * lot.diamonds + lot.credit_gold


def rebuy_size(snap: Snapshot, lot: Lot, unit: int) -> int:
    """Quantos 💎 a recompra do lote compra a `unit`. Lucro em ouro: o mesmo que vendeu (a diferença
    fica em ouro). Lucro em cristal: tudo o que a venda rendeu, nunca menos que o lote (no pivô a
    perda sai do ouro de giro, como antes) e sem mudar de classe de tamanho."""
    n = lot.diamonds
    if snap.gold_profit or lot.sale_unit is None or unit <= 0:
        return n
    cap = WALL if n <= WALL else WHALE - 1
    return max(n, min(cap, rebuy_budget(lot) // unit))


def reserved_gold(lots: Iterable[Lot], skip: Iterable[int] = ()) -> int:
    """Ouro do giro que já tem dono: a recompra que espera sem ordem (o que a venda rendeu, mais o
    crédito) e o crédito dos lotes em estoque ou à venda. A recompra postada já prendeu o dela."""
    skipped = set(skip)
    total = 0
    for lot in lots:
        if lot.id in skipped:
            continue
        if lot.state is LotState.BUYING:
            if lot.listing_id is None and lot.sale_unit is not None:
                total += rebuy_budget(lot)
        else:
            total += lot.credit_gold
    return total


def _rebuy_quote(
    snap: Snapshot, prices: _Prices, lot: Lot, target: int, gold: int,
    own: tuple[Side, int, int] | None = None,
) -> tuple[int, int]:  # fmt: skip
    """(💎, preço) da recompra do lote perto de `target`. A que o ouro livre não paga inteira (o
    dono gastou ouro, por exemplo) encolhe até caber, nunca abaixo do lote: aí ela espera, como
    antes."""
    limit = _limit(snap, Side.BID, lot, target)
    size = rebuy_size(snap, lot, target)
    unit = prices.free(Side.BID, size, target, limit, own)
    if size > lot.diamonds and unit * size > gold:
        size = max(lot.diamonds, gold // unit)
        unit = prices.free(Side.BID, size, target, limit, own)
    return size, unit


def _rebuy_reason(lot: Lot, size: int) -> str:
    reason = f"recomprar lote {lot.id} (vendido a {lot.sale_unit})"
    if size > lot.diamonds:
        reason += f" com o ouro da venda: +{size - lot.diamonds}💎"
    return reason


def _is_rebuy(lot: Lot | None) -> bool:
    return lot is not None and lot.state is LotState.BUYING and lot.sale_unit is not None


def plan(snap: Snapshot) -> Plan:
    robot_ids = {o.listing_id for o in snap.robot_orders}
    market = tuple(o for o in snap.book if o.active and o.id not in robot_ids)
    notes: list[str] = []
    k = snap.knobs
    for side in sorted(k.paused):
        notes.append(f"cérebro: {side.value} pausada (sem ordem nova nem corrida atrás do topo)")
    flags: dict[int, bool] = {}
    if best(market, Side.ASK, accessible=False) is None or best(market, Side.BID, False) is None:
        return Plan((), ("book sem os dois lados: nada a fazer",), {})

    lots = {lot.id: lot for lot in snap.lots}
    actions: list[Action] = []
    free_diamonds = snap.wallet.diamonds - snap.base.diamonds
    free_gold = snap.wallet.gold - snap.base.gold
    per_side: Counter[Side] = Counter(o.side for o in snap.robot_orders)
    sell_pivots = snap.pivots_today.get("venda", 0)
    buy_pivots = snap.pivots_today.get("compra", 0)
    prices = _Prices(snap.robot_orders, market)

    # 1. Ordens abertas do robô: renovar antes de vencer, reposicionar fora da página 1, na compra
    #    subir quando perdeu o topo e, dos dois lados, voltar para perto do topo quando o rival que
    #    ela passava saiu (29/11: compras 64k acima do 2º lugar). As maiores primeiro.
    repositions = 0
    moved: set[int] = set()
    warring: set[tuple[Side, int]] = set()
    if snap.gold_profit:
        for order in snap.robot_orders:
            if order.side is Side.BID and _fresh(order, lots):
                actions.append(Action(Kind.CANCEL, Side.BID, order.diamonds, order.unit,
                                      GOLD_PROFIT_REASON, lot_id=order.lot_id,
                                      listing_id=order.listing_id))  # fmt: skip
                prices.release(Side.BID, order.diamonds, order.unit)
                moved.add(order.listing_id)
    ladder_cap = _ladder_cap(market)
    # Compra em dois níveis (03/12): em cada classe de tamanho, a compra mais cara do robô é a que
    # cobre o topo (nível 0); as outras ficam no nível de baixo quando o topo é fino. 0 = uma
    # compra nova desta olhada tomou o lugar.
    chaser: dict[int, int] = {}
    for order in sorted(
        (o for o in snap.robot_orders if o.side is Side.BID and o.listing_id not in moved),
        key=lambda o: (-o.unit, o.listing_id),
    ):
        chaser.setdefault(size_class(order.diamonds), order.listing_id)
    bid_back = k.step_back if k.step_back != STEP_BACK_SHARE else BID_STEP_BACK_SHARE
    tiered: set[int] = set()

    def bid_tier(size: int, replacing: RobotOrder | None = None) -> int:
        """Nível da compra nova de `size`: 0 se a classe ainda não tem quem cubra o topo (ou se
        ela entra no lugar de quem cobria), senão 1."""
        cls = size_class(size)
        if replacing is not None and chaser.get(cls) == replacing.listing_id:
            return 0
        return 1 if cls in chaser else 0

    def took_top(size: int, tier: int) -> None:
        if tier == 0:
            chaser[size_class(size)] = 0
        else:
            tiered.add(size_class(size))

    robot_asks = sorted((o for o in snap.robot_orders if o.side is Side.ASK), key=lambda o: o.unit)
    # O degrau é contado dentro do mesmo tamanho (30/11): quem compra 10💎 não leva o lote de 50, e
    # com a escada única só cabiam 2 vendas abaixo da 7ª linha (15💎 à venda de 293).
    rank_of: dict[int, int] = {}
    for size in {o.diamonds for o in robot_asks}:
        same = [o for o in robot_asks if o.diamonds == size]
        rank_of.update({o.listing_id: i for i, o in enumerate(same)})
    for order in sorted(snap.robot_orders, key=lambda o: -o.diamonds):
        if order.listing_id in moved:
            continue
        lot = lots.get(order.lot_id) if order.lot_id is not None else None
        tier = int(
            order.side is Side.BID and chaser.get(size_class(order.diamonds)) != order.listing_id
        )
        target, pivot = _target(snap, market, order.side, order.diamonds, lot, sell_pivots,
                                buy_pivots, flags, tier)  # fmt: skip
        if target is None:
            continue
        if tier:
            tiered.add(size_class(order.diamonds))
        slack = math.ceil(order.unit * (bid_back if order.side is Side.BID else k.step_back))
        if order.side is Side.ASK and not pivot:
            # Cada venda tem o seu degrau da escada (a mais barata, o topo) e é para ele que
            # reposiciona; senão a que saiu da página voltava ao topo e desmontava a escada.
            target = _ladder(target, rank_of.get(order.listing_id, 0), ladder_cap, k.ladder_step)
        age = order.age(snap.now)
        # Ordem recém-postada não se mexe (30/11): venda 30 min, compra 10 min.
        settled = age >= (ASK_MIN_AGE_S if order.side is Side.ASK else BID_MIN_AGE_S)
        cheap = (
            order.side is Side.ASK
            and target - order.unit > math.ceil(order.unit * STEP_UP_SHARE)
            and age >= STEP_UP_MIN_AGE_S
        )
        own = (order.side, order.diamonds, order.unit)
        if order.side is Side.BID and lot is not None and _is_rebuy(lot):
            # A recompra reposicionada leva o cristal que o ouro da venda paga no preço novo.
            size, target = _rebuy_quote(snap, prices, lot, target, free_gold + order.gold, own)
        else:
            size = order.diamonds
            target = prices.free(order.side, size, target,
                                 _limit(snap, order.side, lot, target), own)  # fmt: skip
        expiring = order.expires_ms and order.expires_ms / 1000 - snap.now < RENEW_BEFORE_S
        off_page = (
            settled and target != order.unit and not on_page_one(market, order.side, order.unit)
        )
        # A que cobre o topo sobe com qualquer +1 de um rival; as do nível de baixo só com mais
        # que a folga (a guerra de +1 lá embaixo não vale um cancelamento).
        outbid = (order.side is Side.BID and settled
                  and target - order.unit > (slack if tier else 0))  # fmt: skip
        overpaid = order.side is Side.BID and settled and order.unit - target > slack
        if order.side in k.paused and not (expiring or overpaid):
            continue  # lado pausado pelo cérebro: não corre atrás do topo
        if not (expiring or outbid or overpaid or cheap or off_page):
            continue
        if not (expiring or overpaid) and (
            snap.moves_last_hour.get((order.side, order.diamonds), 0) >= MAX_MOVES_HOUR
        ):
            # Guerra de +1: já correu atrás 3 vezes na hora; espera a hora esfriar. Descer a compra
            # que ficou cara (a isca saiu) e renovar a que vai vencer continuam valendo.
            warring.add((order.side, order.diamonds))
            continue
        if repositions >= MAX_REPOSITIONS:
            notes.append("reposições além de 3 ficam para a próxima olhada")
            break
        reason = (RENEW_REASON if expiring
                  else "perdeu o topo da compra" if outbid
                  else "compra acima do necessário" if overpaid
                  else "venda abaixo do necessário" if cheap
                  else "saiu da página 1")  # fmt: skip
        actions.append(Action(Kind.CANCEL, order.side, order.diamonds, order.unit, reason,
                              lot_id=order.lot_id, listing_id=order.listing_id))  # fmt: skip
        actions.append(Action(Kind.POST, order.side, size, target, reason,
                              lot_id=order.lot_id, pivot=pivot,
                              after=order.listing_id))  # fmt: skip
        if order.side is Side.BID:
            free_gold -= target * size - order.gold
        prices.release(*own)
        prices.take(order.side, size, target)
        repositions += 1
        moved.add(order.listing_id)
    for side, size in sorted(warring):
        notes.append(f"guerra de +1: {side.value} de {size}💎 já foi reposicionada "
                     f"{MAX_MOVES_HOUR} vezes na hora; fica onde está")  # fmt: skip

    # 2. Venda: o lote mais caro que ainda dá lucro no preço do degrau (30/11: os de 745-750k nunca
    #    ganhavam vaga com o mais barato primeiro, mesmo com o mercado a 784k); sem nenhum com
    #    lucro, o que pode pivotar (prejuízo aceito, seção 4b) e, sem ele, o mais barato. Na alta
    #    segura metade do giro e as vendas novas sobem em escada.
    stock = sorted(
        (lot for lot in snap.lots if lot.state is LotState.STOCK and lot.cost_unit is not None),
        key=lambda lot: lot.cost_unit or 0,
    )
    left = {lot.id: lot.diamonds for lot in stock}
    working, committed = _exposure(snap.lots)
    hold = snap.trend.per_day is None or snap.trend.per_day > HOLD_TREND_PER_DAY
    hold_cap = k.hold_share * working if hold else None
    held = crowded = False
    # Uma escada por tamanho (30/11): cada tamanho tem a sua 1ª venda no topo da classe dele e as
    # seguintes do mesmo tamanho sobem 1% cada. Só uma venda de cada tamanho fica achatada no teto:
    # com ele ocupado, venda nova sem degrau próprio espera (antes os degraus de cima iam todos para
    # o mesmo preço colado nele).
    ask_rank: Counter[int] = Counter(o.diamonds for o in robot_asks)
    capped: set[int] = (
        set()
        if ladder_cap is None
        else {o.diamonds for o in robot_asks if o.unit >= ladder_cap * (1 - k.ladder_step)}
    )
    # Todo lote parado acima do mercado fica marcado (o relógio do pivô de venda), não só o que
    # ganhou vaga: antes o lote caro nunca era escolhido, nunca travava e o pivô nunca o alcançava.
    floor_quote = competitive_unit(market, Side.ASK, min(SIZES), snap.friends,
                                   bait=k.bait_spread)  # fmt: skip
    if floor_quote is not None:
        for lot in stock:
            if lot.diamonds >= min(SIZES):
                flags[lot.id] = floor_quote < (lot.cost_unit or 0) + 1
    for size in () if Side.ASK in k.paused else SIZE_PRIORITY:
        if per_side[Side.ASK] >= MAX_PER_SIDE:
            break
        fit = [s for s in stock if left[s.id] >= size]
        if not fit or free_diamonds < size + snap.deposit:
            continue
        rank = ask_rank[size]
        lot = _sell_lot(snap, market, size, fit, rank, ladder_cap, sell_pivots)
        if hold_cap is not None and committed + size > hold_cap:
            held = True
            continue
        target, pivot = _target(snap, market, Side.ASK, size, lot, sell_pivots, buy_pivots, flags)
        if target is None:
            continue
        if not pivot:
            if not _rung_fits(target, rank, ladder_cap, k.ladder_step):
                if size in capped:
                    # Sem degrau livre até a 7ª linha e o teto já ocupado: não empilha no mesmo
                    # preço colado na borda (era o que ia para a linha 11 com qualquer venda nova).
                    crowded = True
                    continue
                capped.add(size)
            target = _ladder(target, rank, ladder_cap, k.ladder_step)
        target = prices.free(Side.ASK, size, target, _limit(snap, Side.ASK, lot, target))
        prices.take(Side.ASK, size, target)
        actions.append(Action(Kind.POST, Side.ASK, size, target,
                              f"vender lote {lot.id} (custo {lot.cost_unit})", lot_id=lot.id,
                              pivot=pivot))  # fmt: skip
        left[lot.id] -= size
        free_diamonds -= size + snap.deposit
        per_side[Side.ASK] += 1
        ask_rank[size] += 1
        committed += size
        sell_pivots += int(pivot)
    if held:
        notes.append(f"segurando cristal na alta: {committed}💎 de {working} vendidos ou à venda "
                     f"(teto {k.hold_share:.0%})")  # fmt: skip
    if crowded:
        notes.append(f"escada cheia: venda nova só com degrau livre até a {LADDER_ROW}ª linha "
                     "(uma de cada tamanho fica no teto)")  # fmt: skip

    # 3. Recompra dos lotes vendidos (teto = venda - 1), os maiores primeiro, e depois ouro novo.
    buying = sorted(
        (lot for lot in snap.lots if lot.state is LotState.BUYING and lot.listing_id is None),
        key=lambda lot: (-lot.diamonds, -(lot.sale_unit or 0)),
    )
    posted: set[int] = set()
    for lot in () if Side.BID in k.paused else buying:
        if per_side[Side.BID] >= MAX_PER_SIDE:
            break
        tier = bid_tier(lot.diamonds)
        target, pivot = _target(snap, market, Side.BID, lot.diamonds, lot, sell_pivots,
                                buy_pivots, flags, tier)  # fmt: skip
        if target is None:
            continue
        size, target = _rebuy_quote(snap, prices, lot, target, free_gold)
        if target * size > free_gold or free_diamonds < snap.deposit:
            continue
        prices.take(Side.BID, size, target)
        actions.append(Action(Kind.POST, Side.BID, size, target, _rebuy_reason(lot, size),
                              lot_id=lot.id, pivot=pivot))  # fmt: skip
        took_top(lot.diamonds, tier)
        free_gold -= target * size
        free_diamonds -= snap.deposit
        per_side[Side.BID] += 1
        buy_pivots += int(pivot)
        posted.add(lot.id)
    # Recompra esperando (sem ouro ou sem vaga) tira a compra de ouro novo: o ciclo do lote vendido
    # vem antes de abrir lote novo (30/11: a compra de 5💎 com sobra de ouro segurava o ouro de que
    # o lote 2 precisava). Sai a menor compra de ouro novo que, somada ao ouro livre, paga a
    # recompra; uma troca por olhada.
    waiting = [lot for lot in buying if lot.id not in posted and lot.sale_unit is not None]
    swapped = False
    fresh_bids = sorted(
        (o for o in snap.robot_orders
         if o.side is Side.BID and o.listing_id not in moved and _fresh(o, lots)),
        key=lambda o: o.gold,
    )  # fmt: skip
    if waiting and fresh_bids and repositions < MAX_REPOSITIONS and Side.BID not in k.paused:
        lot = waiting[0]
        for victim in fresh_bids:
            tier = bid_tier(lot.diamonds, victim)
            target, pivot = _target(snap, market, Side.BID, lot.diamonds, lot, sell_pivots,
                                    buy_pivots, flags, tier)  # fmt: skip
            if target is None:
                break
            prices.release(Side.BID, victim.diamonds, victim.unit)
            size, unit = _rebuy_quote(snap, prices, lot, target, free_gold + victim.gold)
            if unit * size > free_gold + victim.gold:
                prices.take(Side.BID, victim.diamonds, victim.unit)  # não serve: fica como estava
                continue
            prices.take(Side.BID, size, unit)
            actions.append(Action(Kind.CANCEL, Side.BID, victim.diamonds, victim.unit,
                                  f"ouro para a recompra do lote {lot.id}",
                                  lot_id=victim.lot_id, listing_id=victim.listing_id))  # fmt: skip
            actions.append(Action(Kind.POST, Side.BID, size, unit, _rebuy_reason(lot, size),
                                  lot_id=lot.id, pivot=pivot,
                                  after=victim.listing_id))  # fmt: skip
            took_top(lot.diamonds, tier)
            free_gold -= unit * size - victim.gold
            moved.add(victim.listing_id)
            posted.add(lot.id)
            swapped = True
            break
        waiting = [w for w in waiting if w.id not in posted]
    # Vagas cheias com lote maior esperando: a menor compra dá lugar a ele (uma troca por olhada).
    if (not swapped and waiting and per_side[Side.BID] >= MAX_PER_SIDE
            and repositions < MAX_REPOSITIONS and Side.BID not in k.paused):  # fmt: skip
        bids = [o for o in snap.robot_orders if o.side is Side.BID and o.listing_id not in moved]
        smallest = min(bids, key=lambda o: o.diamonds, default=None)
        big = waiting[0]
        if smallest is not None and big.diamonds > smallest.diamonds:
            tier = bid_tier(big.diamonds, smallest)
            target, pivot = _target(snap, market, Side.BID, big.diamonds, big, sell_pivots,
                                    buy_pivots, flags, tier)  # fmt: skip
            size = big.diamonds
            if target is not None:
                prices.release(Side.BID, smallest.diamonds, smallest.unit)
                size, target = _rebuy_quote(snap, prices, big, target,
                                            free_gold + smallest.gold)  # fmt: skip
            if target is not None and target * size - smallest.gold <= free_gold:
                prices.take(Side.BID, size, target)
                reason = f"vaga para o lote {big.id} ({big.diamonds}💎)"
                actions.append(Action(Kind.CANCEL, Side.BID, smallest.diamonds, smallest.unit,
                                      reason, lot_id=smallest.lot_id,
                                      listing_id=smallest.listing_id))  # fmt: skip
                actions.append(Action(Kind.POST, Side.BID, size, target, _rebuy_reason(big, size),
                                      lot_id=big.id, pivot=pivot,
                                      after=smallest.listing_id))  # fmt: skip
                took_top(big.diamonds, tier)
                free_gold -= target * size - smallest.gold
                posted.add(big.id)
    # Ouro novo só com o que sobra depois das recompras que ainda esperam (o que a venda rendeu) e
    # do crédito dos lotes: senão a compra pequena de agora leva o ouro do lote vendido e ele nunca
    # fecha o ciclo.
    reserved = reserved_gold(snap.lots, skip=posted)
    kept = False
    if snap.gold_profit:
        notes.append("lucro em ouro: a sobra fica em ouro, sem compra nova de cristal")
    for size in () if snap.gold_profit or Side.BID in k.paused else SIZE_PRIORITY:
        if per_side[Side.BID] >= MAX_PER_SIDE:
            break
        tier = bid_tier(size)
        target, _pivot = _target(snap, market, Side.BID, size, None, sell_pivots, buy_pivots,
                                 flags, tier)  # fmt: skip
        if target is None:
            continue
        target = prices.free(Side.BID, size, target, _limit(snap, Side.BID, None, target))
        if target * size > free_gold - reserved or free_diamonds < snap.deposit:
            kept = kept or target * size <= free_gold
            continue
        prices.take(Side.BID, size, target)
        actions.append(Action(Kind.POST, Side.BID, size, target, "comprar com ouro de giro"))
        took_top(size, tier)
        free_gold -= target * size
        free_diamonds -= snap.deposit
        per_side[Side.BID] += 1

    if kept:
        notes.append(f"ouro guardado para as recompras que esperam ({reserved:,})"
                     .replace(",", "."))  # fmt: skip
    for cls in sorted(tiered):
        size = min(SIZES) if cls == 0 else max(SIZES)
        top = competitive_unit(market, Side.BID, size, snap.friends, bait=k.bait_spread)
        low = competitive_unit(market, Side.BID, size, snap.friends, bait=k.bait_spread, tier=1)
        if top is not None and low is not None and low < top:
            thin, lower = f"{top - 1:,}".replace(",", "."), f"{low:,}".replace(",", ".")
            notes.append(f"compra em dois níveis: topo fino a {thin}, uma compra cobre; "
                         f"as outras ficam a {lower}")  # fmt: skip
    jump = bid_jump(market, k.bait_spread)
    if jump is not None:
        high, real = (f"{math.floor(p):,}".replace(",", ".") for p in jump)
        notes.append(f"salto: lance solto a {high} não define o preço da compra; "
                     f"conta a partir de {real}")  # fmt: skip
    if not actions:
        notes.append("nada a fazer: ordens no lugar ou sem capital de giro livre")
    if free_gold < 0 or free_diamonds < 0:  # o laço acima não deixa, mas fica o registro
        notes.append("saldo de giro negativo no plano")
    return Plan(tuple(actions), tuple(notes), flags)


def _fresh(order: RobotOrder, lots: Mapping[int, Lot]) -> bool:
    """Compra com ouro novo (abre lote, não fecha ciclo de lote vendido)."""
    lot = lots.get(order.lot_id) if order.lot_id is not None else None
    return lot is None or lot.sale_unit is None


def _exposure(lots: Sequence[Lot]) -> tuple[int, int]:
    """(cristal de giro, quanto dele está vendido esperando recompra ou à venda). O lote de compra
    com ouro novo não conta: nunca teve cristal."""
    working = committed = 0
    for lot in lots:
        if lot.state is LotState.BUYING and lot.sale_unit is None:
            continue
        working += lot.diamonds
        if lot.state in (LotState.BUYING, LotState.SELLING):
            committed += lot.diamonds
    return working, committed


def _ladder_cap(market: Sequence[ExchangeOrder]) -> int | None:
    """O mais alto que um degrau da escada vai: a 7ª linha da página 1 (`LADDER_ROW`, 3 linhas de
    folga para uma venda nova de rival não empurrar a nossa para fora dela) e a faixa da trava em
    volta do meio do book."""
    caps: list[int] = []
    page = rows(market, Side.ASK)
    if len(page) >= LADDER_ROW:
        caps.append(math.ceil(page[LADDER_ROW - 1].price) - 1)
    reference = mid(market)
    if reference is not None:
        caps.append(math.floor(reference * (1 + LADDER_BAND)))
    return min(caps) if caps else None


def _rung_fits(target: int, rank: int, cap: int | None, step: float = LADDER_STEP) -> bool:
    """O degrau de posição `rank` cabe abaixo do teto da escada sem ser achatado nele?"""
    return rank <= 0 or cap is None or math.ceil(target * (1 + step * rank)) <= cap


def _sell_lot(
    snap: Snapshot,
    market: Sequence[ExchangeOrder],
    size: int,
    fit: Sequence[Lot],
    rank: int,
    cap: int | None,
    sell_pivots: int,
) -> Lot:
    """Que lote vende neste degrau. `fit` vem do mais barato para o mais caro. O mais caro com
    lucro no preço do degrau; sem nenhum, o mais barato que pode pivotar; sem ele, o mais barato
    (fica no piso, travado, como antes)."""
    quote = competitive_unit(market, Side.ASK, size, snap.friends, bait=snap.knobs.bait_spread)
    if quote is not None:
        price = _ladder(quote, rank, cap, snap.knobs.ladder_step)
        profitable = [lot for lot in fit if (lot.cost_unit or 0) + 1 <= price]
        if profitable:
            return max(profitable, key=lambda lot: (lot.cost_unit or 0, -lot.id))
    loss = [lot for lot in fit if _sell_pivot_ok(snap, lot, sell_pivots)]
    return loss[0] if loss else fit[0]


def _ladder(target: int, rank: int, cap: int | None, step: float = LADDER_STEP) -> int:
    """Preço da venda de posição `rank` (0 = a mais barata do robô); nunca abaixo do alvo."""
    if rank <= 0 or cap is None:
        return target
    return max(target, min(cap, math.ceil(target * (1 + step * rank))))


def _target(
    snap: Snapshot,
    market: Sequence[ExchangeOrder],
    side: Side,
    size: int,
    lot: Lot | None,
    sell_pivots: int,
    buy_pivots: int,
    flags: dict[int, bool],
    tier: int = 0,
) -> tuple[int | None, bool]:
    """Preço alvo com piso (venda) ou teto (recompra) e a regra de pivô. (preço, é pivô?) `tier`
    é o nível da compra (0 cobre o topo, 1 fica no nível de baixo quando o topo é fino)."""
    bait = snap.knobs.bait_spread
    competitive = competitive_unit(market, side, size, snap.friends, bait=bait, tier=tier)
    if competitive is None:
        return None, False
    if side is Side.ASK:
        if lot is None or lot.cost_unit is None:
            return None, False
        floor = lot.cost_unit + 1
        stuck = competitive < floor
        flags[lot.id] = stuck
        if stuck and _sell_pivot_ok(snap, lot, sell_pivots):
            pivot_floor = math.ceil(lot.cost_unit * (1 - _pivot_loss(snap, lot, PIVOT_SELL_LOSS)))
            return max(competitive, pivot_floor), True
        if stuck:  # quem vende abaixo do piso não se disputa: 1 abaixo do próximo acima dele
            competitive = (competitive_unit(market, side, size, snap.friends, floor, bait)
                           or floor)  # fmt: skip
        return max(competitive, floor), False
    # compra
    if lot is not None and lot.sale_unit is not None:
        ceiling = lot.sale_unit - 1
        stuck = competitive > ceiling
        flags[lot.id] = stuck
        if stuck and _buy_pivot_ok(snap, lot, competitive, buy_pivots):
            return competitive, True
        if stuck:  # quem paga acima do teto não se disputa: 1 acima do próximo abaixo dele
            competitive = (competitive_unit(market, side, size, snap.friends, ceiling, bait, tier)
                           or ceiling)  # fmt: skip
        return min(competitive, ceiling), False
    if snap.fresh_ceiling is not None:
        if competitive > snap.fresh_ceiling:
            competitive = (
                competitive_unit(market, side, size, snap.friends, snap.fresh_ceiling, bait, tier)
                or snap.fresh_ceiling
            )
        return min(competitive, snap.fresh_ceiling), False
    return competitive, False


def _pivot_loss(snap: Snapshot, lot: Lot, cap: float) -> float:
    """Perda aceita no pivô do lote: a que o cérebro disse (nunca acima do teto) ou o teto."""
    told = snap.knobs.pivots.get(lot.id)
    return cap if told is None else min(cap, max(0.0, told))


def _sell_pivot_ok(snap: Snapshot, lot: Lot, done_today: int) -> bool:
    if lot.id in snap.knobs.pivots:
        # O cérebro decidiu este lote (seção 7, item 4): None = sem pivô; com perda, pivota quando
        # o lote está travado há 24 h (a tendência foi o que ele pesou), no limite do dia.
        return (snap.knobs.pivots[lot.id] is not None and done_today < PIVOT_SELL_PER_DAY
                and lot.flag_since is not None
                and snap.now - lot.flag_since >= BRAIN_PIVOT_SELL_AFTER_S)  # fmt: skip
    t = snap.trend
    return (
        done_today < PIVOT_SELL_PER_DAY
        and t.per_day is not None
        and t.down_days >= 2
        and lot.flag_since is not None
        and snap.now - lot.flag_since >= PIVOT_SELL_AFTER_S
    )


def _buy_pivot_ok(snap: Snapshot, lot: Lot, competitive: int, done_today: int) -> bool:
    sale = lot.sale_unit or 0
    if lot.id in snap.knobs.pivots:
        return (
            snap.knobs.pivots[lot.id] is not None
            and done_today < PIVOT_BUY_PER_DAY
            and lot.flag_since is not None
            and snap.now - lot.flag_since >= BRAIN_PIVOT_BUY_AFTER_S
            and competitive <= math.floor(sale * (1 + _pivot_loss(snap, lot, PIVOT_BUY_LOSS)))
        )
    t = snap.trend
    return (
        done_today < PIVOT_BUY_PER_DAY
        and t.per_day is not None
        and t.per_day > 0
        and lot.flag_since is not None
        and snap.now - lot.flag_since >= PIVOT_BUY_AFTER_S
        and competitive <= math.floor(sale * (1 + PIVOT_BUY_LOSS))
    )
