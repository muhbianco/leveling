"""Chaves e pedras (dono, 29-30/11; refeito em 20/12): chaves das 4 masmorras de Pedra e venda das
Pedras, na chave "Chaves e pedras" do painel (sub-rotina do mercado, só na vaga do dono).

Dono, 20/12: "quero que o keeper volte a dar atenção pras compras de chaves e venda de pedras.
deixa 30% das pedras na bag, pois agora o repair automatico do jogo, gasta pedra de encantamento";
"teto de 400 chaves no total. se eu gastar 50. tu compra mais 50"; "olhe o 'menor preço' antes de
comprar chave e/ou vender pedra"; "nao precisa reposcionar pedra, a gente esperar 1 dia vencer e a
rotina cuida de por de novo"; e, sobre o preço, "vai ter que ser algo mais sofisticado. o valor da
pedra ta oscilando bastante, podendo cair até 90k ou quem sabe até menos. temos definir tetos e
pisos mais inteligentes, com base no historico. tbm não podemos cair em iscas".

**Preços pelo histórico** (as vendas do jogo que o estudo grava, `study.tape`), com peso pela
quantidade, sem as vendas fora de metade a dobro da mediana por venda (o despejo de 98 chaves a
10.000 num pedido, em 11/12, é uma venda só e não puxa nada):
- Pedra: mediana das vendas das últimas 72 h e a do dia, das últimas 24 h (7 dias se forem poucas).
- Chaves (as 4 juntas): mediana das vendas dos últimos 7 dias.

**Pedra à venda:** fica a guarda na bolsa (abaixo); o resto vai à
vitrine em ouro, num anúncio, a 1 abaixo do menor anúncio de outro jogador (lido em "Menor preço")
que não esteja isolado bem abaixo dos outros (mais de 10% abaixo da mediana dos 5 mais baratos: a
isca de 1 pedra). O preço fica na faixa do dia (24/12): de 0,90 a 1,20 da mediana de 24 h, nunca
abaixo de `STONE_FLOOR_MIN`. Menor anúncio abaixo da faixa: a pedra espera. Acima (24/12: 6 pedras
a 644.999 atrás de um anúncio absurdo): sai no alto da faixa. Sem anúncio de outro jogador, sai na
mediana do dia. Anúncio do robô não é reposicionado: vence em 2 dias, as pedras voltam pelo
correio e saem de novo no preço do dia.

**Chaves:** alvo de 400 no total, as 4 somadas (bolsa + o que falta chegar dos pedidos do robô).
Refeito em 24/12 (dono: "não estamos conseguindo pescar chave nenhum nesse valor", "manualmente eu
conseguia comprar chave a 90k cada" e "Sim, implementa"). Em 14 dias, nenhuma chave saiu na vitrine
abaixo de 88.000; 1.051 saíram a 88-90 mil e 1.360 a 90-100 mil, quase tudo na vitrine.
- Teto (o máximo que o robô paga): `KEY_MAX` (100.000, só o dono sobe), sem passar do empate:
  1,167 x Pedra. A chave dá 0 ou 3 Pedras, 1,297 na média de 1.990 corridas até 24/12, e a venda
  paga 10% de taxa. A Pedra é a menor entre a mediana de 72 h, a de 24 h e o menor anúncio de
  agora: se ela cai, o teto cai junto. O cérebro só baixa a fração, e nunca o teto para menos de
  90.000 enquanto o empate deixar (abaixo disso não há chave à venda).
- **A vitrine vem primeiro:** anúncio até o teto é comprado, do mais barato para o mais caro (os de
  menos de 5 chaves por último). Se falta vaga nas 400 ou ouro, pedidos nossos saem para abrir
  lugar, os de menor preço primeiro, desde que a troca traga 5 chaves ou mais (ou o pedido
  inteiro) ou o anúncio seja mais barato que o pedido.
- Pedido: a 90.000 (`KEY_BID`), no máximo 50 de cada chave (`KEY_LOT`), para sobrar ouro para a
  vitrine. Sempre 3% abaixo do teto (colado nele, cada queda da Pedra cancelaria os quatro) e
  nunca acima da mediana das vendas das chaves nem do menor anúncio da mesma
  chave. Não segue o pedido de outro jogador: cobrir por 1 deixaria o rival nos levar ao teto.
  Só pede a chave cuja vitrine voltou nesta olhada, e nada de chave sem a vitrine da Pedra.
- Pedido aberto acima do teto sai; com 1 h no book, sobe o que está mais de 2% abaixo do preço de
  agora, e cresce o que pode ganhar 20 chaves ou mais (o ouro chega aos poucos).
- **Chaves primeiro** (dono, 20/12): o ouro da carteira, fora o das recompras que esperam, é das
  chaves até as 400; o câmbio não abre compra nova com o ouro que ainda falta para elas, contado
  no teto (`Plan.hold_gold`). O cérebro pode limitar o ouro das chaves a uma fração do ouro total.

Chave cujo id na bolsa ainda não foi confirmado pelo protocolo não é comprada (com o id errado a
bolsa leria 0 e o robô compraria sem parar), mas conta para as 400. Bolsa + pedidos acima de 400:
um pedido encolhe por olhada.

**Guarda das pedras** (dono, 21/12: "hoje entrou na bag 100. eu vendi 70 e fiquei com 30. desses
30 o keeper nao mexe nunca mais. é guarda. amanha entrou mais 500, eu vendo 70% e deixo a sobra
guardada junto com os 30 de ontem"): a guarda é um número gravado que cresce 30% de cada entrada
(`StoneGuard`); só o que passa dela vai à venda. Entrada = bolsa + anunciadas pelo robô, menos o
da olhada anterior, mais o que os anúncios do robô venderam nesse meio. A pedra que sai (o reparo
do jogo, o dono) não mexe na guarda, mas a guarda nunca passa das pedras da bolsa. Pedra que
pode estar a caminho pelo correio (anúncio do robô vencido ou cancelado, carta que não saiu)
não conta como entrada: a olhada usa a guarda sem gravar (`guard_peek`). Até 21/12 a conta era
30% de (bolsa + anunciadas) a cada olhada, e a guarda ia esvaziando (29 pedras e depois 6 da
guarda foram à venda na vaga 1).

Função pura, como `engine.py`; `check` é a trava e confere tudo de novo.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from app.market.model import GOLD, STONE

KEY_TARGET = 400
# A chave dá 0 ou 3 Pedras: 1,297 na média de 1.990 corridas até 24/12 (Ogro 1,31, Matriarca 1,21,
# Colosso 1,31). Com a taxa de 10%, ela empata em 1,167 x Pedra; acima disso, prejuízo.
STONES_PER_KEY = 1.297
KEY_CEILING_SHARE = 1.167
# O máximo por chave, em qualquer caso (24/12). Só o dono sobe.
KEY_MAX = 100_000
# Preço do pedido (dono, 24/12: "manualmente eu conseguia comprar chave a 90k cada") e a fração
# dele que o cérebro mexe (`pesca_fracao`).
KEY_BID = 90_000
KEY_BID_SHARE = 1.0
# Chaves por pedido, no máximo (até 200 nos 4): o resto do ouro fica para a vitrine.
KEY_LOT = 50
# O pedido fica esta fração abaixo do teto.
KEY_BID_GAP = 0.03
# Trocar um pedido por um anúncio da vitrine tem de trazer isto (ou o pedido inteiro).
KEY_SWAP_MIN = 5
# Um pedido aberto só é refeito maior se ganhar isto.
KEY_GROW_MIN = 20
STONE_KEEP_SHARE = 0.30
# Começo da regra dos 30% (deploy #86, 20/12 20:40 UTC): a 1ª guarda gravada refaz a conta desde
# aqui pelo livro (`guard_replay`).
STONE_GUARD_FROM = 1_797_799_200.0
STONE_FLOOR_MIN = 50_000
STONE_HOURS = 72
# A Pedra vai à venda nesta faixa em volta da mediana das vendas do dia (24/12).
STONE_DAY_HOURS = 24
STONE_BAND = (0.90, 1.20)
HISTORY_DAYS = 7
MIN_TRADES = 5
# Venda fora de [metade, dobro] da mediana não entra no preço (despejo ou isca).
TRADE_BAND = (0.5, 2.0)
# Pedido aberto mais de 2% abaixo do preço de agora sobe.
REQUEST_GAP_SHARE = 0.02
# Taxa da vitrine (10%, arredondada para cima por anúncio, `ceil(total * 0,10)`: lido no formulário
# em 04/12). Só o anúncio em 💎 confere o líquido no formulário (`ui.sell_item`).
MARKET_FEE_PERCENT = 10
# Anúncio de Pedra mais de 10% abaixo da mediana dos 5 mais baratos não dá o preço (30/11).
STONE_REFERENCE_ROWS = 5
STONE_OUTLIER_SHARE = 0.10
# Pedido de chave abaixo do preço sobe no máximo 1 vez por hora por pedido.
REQUEST_MIN_AGE_S = 60 * 60.0
# Por olhada de materiais (um par cancelar + postar conta 2). Eram 3 até 24/12.
MAX_ACTIONS = 6
# Pedido (ou anúncio de Pedra) menor que isso não vale o clique.
MIN_REQUEST = 5
MIN_LISTING = 5
HOUR_S = 3600.0


class Kind(StrEnum):
    SELL = "anunciar"
    DELIST = "retirar anúncio"
    REQUEST = "pedir"
    UNREQUEST = "cancelar pedido"
    BUY = "comprar"


@dataclass(frozen=True, slots=True)
class Offer:
    """Anúncio de Pedra de outro jogador na vitrine (em ouro, não "só oferta")."""

    unit: int
    quantity: int
    seller: str


@dataclass(frozen=True, slots=True)
class KeyOffer:
    """Chave de Pedra anunciada na vitrine por outro jogador (em ouro)."""

    ref: int
    unit: int
    quantity: int
    seller: str


@dataclass(frozen=True, slots=True)
class Trade:
    """Uma venda em ouro do histórico do jogo (`at` em segundos)."""

    unit: int
    quantity: int
    at: float


@dataclass(frozen=True, slots=True)
class History:
    stone: tuple[Trade, ...] = ()
    keys: tuple[Trade, ...] = ()  # as 4 chaves de Pedra juntas


@dataclass(frozen=True, slots=True)
class Mine:
    """Anúncio de Pedra (`ref` = id do anúncio) ou pedido de chave (`ref` = id do pedido) que o
    robô criou. `quantity` é o que falta: pedras à venda ou chaves por chegar."""

    ref: int
    def_id: str
    name: str
    unit: int
    quantity: int
    created_ms: int
    # Moeda do anúncio (o pedido de chave é sempre em ouro).
    currency: str = GOLD


@dataclass(frozen=True, slots=True)
class Snapshot:
    now: float
    # Ouro das chaves nesta olhada (carteira fora as recompras que esperam, no teto do cérebro).
    gold_budget: int
    # Na bolsa; None = o jogo ainda não mandou a mochila.
    stones: int | None
    # def_id da chave -> quantas na bolsa; None = mochila desconhecida.
    keys: Mapping[str, int] | None
    # def_id -> nome, só das chaves com o id confirmado pelo protocolo.
    key_names: Mapping[str, str]
    # None = a busca da vitrine não voltou nesta olhada.
    offers: tuple[Offer, ...] | None
    # def_id -> melhor pedido alheio aberto com `MIN_REQUEST` chaves ou mais, em ouro (só para o
    # painel e o log: o nosso preço não o segue).
    key_bids: Mapping[str, int] = field(default_factory=dict)
    listings: tuple[Mine, ...] = ()
    requests: tuple[Mine, ...] = ()
    listing_headroom: int = 0
    order_headroom: int = 0
    # def_id -> anúncios de outros jogadores na vitrine (lidos com a busca em "Menor preço").
    key_offers: Mapping[str, tuple[KeyOffer, ...]] = field(default_factory=dict)
    history: History = field(default_factory=History)
    # Cérebro (F5): fração da Pedra para o teto (nunca acima do empate) e de `KEY_BID` para o
    # pedido (nunca acima de 1).
    ceiling_share: float = KEY_CEILING_SHARE
    bid_share: float = KEY_BID_SHARE
    # Chaves de Pedra na bolsa cujo id o protocolo ainda não confirmou: contam para as 400.
    keys_unconfirmed: int = 0
    # "Meus pedidos" foi lido nesta olhada. Sem a leitura, o que falta de cada pedido é o do livro
    # (pode já ter chegado): nenhum encolhe, sobe nem dá lugar à vitrine.
    requests_fresh: bool = True
    # Pedidos que a tela recusou cancelar há pouco (outro igual, do dono): a vaga e o ouro deles não
    # entram na conta, e quem sai no lugar é outro.
    stuck: frozenset[int] = frozenset()
    # O cérebro limitou o ouro das chaves (`ouro_fracao` abaixo de 1).
    gold_capped: bool = False
    # def_id das chaves cuja vitrine em "Menor preço" voltou nesta olhada: só elas recebem pedido
    # (dono, 20/12: "olhe o 'menor preço' antes de comprar chave"). None = todas.
    key_seen: frozenset[str] | None = None
    # A guarda das pedras desta olhada (`StoneGuard`, 21/12). None = sem guarda: fica 30% de
    # (bolsa + anunciadas).
    stone_guard: int | None = None


@dataclass(frozen=True, slots=True)
class Prices:
    """As referências da olhada (None = sem dado para ela)."""

    stone_ref: int | None = None  # mediana das vendas de Pedra, 72 h
    stone_day: int | None = None  # a do dia, 24 h
    stone_floor: int | None = None  # a faixa da venda da Pedra
    stone_cap: int | None = None
    stone_low: int | None = None  # menor anúncio válido de Pedra de outro jogador
    stone_sell: int | None = None  # preço do anúncio do robô (None = não vende agora)
    key_ref: int | None = None  # mediana das vendas das chaves
    key_ceiling: int | None = None
    key_request: int | None = None  # preço do pedido


def keys_owned(s: Snapshot) -> int | None:
    """Chaves de Pedra na bolsa, as de id confirmado e as outras; None sem a mochila."""
    if s.keys is None:
        return None
    return sum(s.keys.get(d, 0) for d in s.key_names) + s.keys_unconfirmed


def keys_total(s: Snapshot) -> int | None:
    """O que conta para as 400: bolsa + o que falta chegar dos pedidos do robô."""
    owned = keys_owned(s)
    return None if owned is None else owned + sum(m.quantity for m in s.requests)


def key_looked(s: Snapshot, def_id: str) -> bool:
    """A vitrine desta chave foi lida nesta olhada (o menor preço dela é conhecido)."""
    return s.key_seen is None or def_id in s.key_seen


def stones_kept(s: Snapshot) -> int:
    """Pedras da bolsa que ficam: a guarda (nunca mais que a bolsa)."""
    if not s.stones:
        return 0
    if s.stone_guard is not None:
        return min(s.stones, max(0, s.stone_guard))
    listed = sum(m.quantity for m in s.listings)
    return min(s.stones, math.ceil((s.stones + listed) * STONE_KEEP_SHARE))


def stones_sellable(s: Snapshot) -> int:
    """Pedras da bolsa que podem ir à venda: o que passa da guarda."""
    return max(0, (s.stones or 0) - stones_kept(s))


@dataclass(frozen=True, slots=True)
class StoneGuard:
    """A guarda das pedras gravada (21/12)."""

    # 30% de cada entrada, com a fração (sem ela, entradas de 1 pedra ficariam inteiras).
    kept: float
    # Bolsa + anunciadas pelo robô na olhada que gravou; e a hora dela (as vendas dos anúncios do
    # robô depois dela contam na próxima).
    seen: int
    at: float

    @property
    def stones(self) -> int:
        return math.ceil(self.kept - 1e-9)


def guard_start(bag: int, listed: int, at: float) -> StoneGuard:
    """A 1ª guarda sem histórico: 30% de (bolsa + anunciadas), como a regra antiga."""
    total = bag + listed
    return StoneGuard(float(min(bag, math.ceil(total * STONE_KEEP_SHARE))), total, at)


def guard_step(
    prev: StoneGuard, bag: int, listed: int, sold: int, at: float, cap: int | None = None
) -> StoneGuard:
    """A guarda depois de uma olhada que conta: 30% do que entrou desde `prev` (bolsa + anunciadas
    - o de antes + `sold`, o que os anúncios do robô venderam nesse meio). O que saiu não mexe
    nela; ela só não passa de `cap` (as pedras da bolsa)."""
    total = bag + listed
    came = total - prev.seen + sold
    kept = prev.kept + STONE_KEEP_SHARE * max(0, came)
    return StoneGuard(min(kept, float(bag if cap is None else cap)), total, at)


def guard_peek(prev: StoneGuard | None, bag: int, listed: int, sold: int) -> int:
    """A guarda de uma olhada que não grava (pedra talvez a caminho pelo correio): a entrada conta,
    a saída não."""
    if prev is None:
        return guard_start(bag, listed, 0.0).stones
    return guard_step(prev, bag, listed, sold, prev.at).stones


def guard_replay(
    points: Sequence[tuple[float, int, int]], sold: Sequence[tuple[float, int]]
) -> StoneGuard | None:
    """A guarda refeita pelo livro: `points` (hora, bolsa, anunciadas pelo robô) de cada olhada
    desde `STONE_GUARD_FROM`, `sold` (hora, pedras) das vendas dos anúncios do robô. Até 21/12 a
    regra antiga anunciava pedra da guarda: o teto aqui é bolsa + anunciadas, para a guarda não
    cair com a pedra que ela mesma pôs à venda."""
    guard: StoneGuard | None = None
    i = 0
    for at, bag, listed in points:
        if guard is None:
            guard = guard_start(bag, listed, at)
            while i < len(sold) and sold[i][0] <= at:
                i += 1
            continue
        between = 0
        while i < len(sold) and sold[i][0] <= at:
            between += sold[i][1]
            i += 1
        guard = guard_step(guard, bag, listed, between, at, cap=bag + listed)
    return guard


@dataclass(frozen=True, slots=True)
class Action:
    kind: Kind
    def_id: str
    name: str
    quantity: int
    unit: int
    reason: str
    ref: int | None = None
    # Pedido ou compra que só vale se todos estes cancelamentos (`ref`) acontecerem.
    after: tuple[int, ...] = ()
    seller: str = ""
    # Moeda do anúncio de Pedra (ouro; em 💎 só de 04 a 06/12); o resto é em ouro.
    currency: str = GOLD

    @property
    def gold(self) -> int:
        return self.unit * self.quantity if self.currency == GOLD else 0


def diamond_net(total: int) -> int:
    """O que um anúncio em 💎 de `total` rende depois da taxa (`ceil`, como no formulário)."""
    return total - (total * MARKET_FEE_PERCENT + 99) // 100


@dataclass(frozen=True, slots=True)
class Plan:
    actions: tuple[Action, ...]
    notes: tuple[str, ...]
    prices: Prices = field(default_factory=Prices)
    # Ouro que as chaves ainda vão usar até as 400 (o câmbio não abre compra nova com ele).
    hold_gold: int = 0
    # def_id -> preço do pedido de agora.
    key_bids: Mapping[str, int] = field(default_factory=dict)

    @property
    def stone_price(self) -> int | None:
        return self.prices.stone_sell

    @property
    def key_ceiling(self) -> int | None:
        return self.prices.key_ceiling


# --- preços ----------------------------------------------------------------------------------


def weighted_quantile(trades: Sequence[Trade], q: float) -> int | None:
    """O preço em que a quantidade vendida acumulada (do mais barato) passa de `q` do total."""
    rows = sorted((t.unit, t.quantity) for t in trades if t.unit > 0 and t.quantity > 0)
    total = sum(n for _, n in rows)
    if not total:
        return None
    seen = 0
    for unit, n in rows:
        seen += n
        if seen >= q * total:
            return unit
    return rows[-1][0]


def clean(trades: Iterable[Trade]) -> tuple[Trade, ...]:
    """Sem as vendas fora de [metade, dobro] da mediana (despejo, isca, erro de preço). O centro é
    a mediana por venda, uma venda um voto: o despejo de 98 chaves a 10.000 num pedido (11/12) é
    uma venda só e não vira o centro, como viraria com o peso da quantidade."""
    rows = tuple(t for t in trades if t.unit > 0 and t.quantity > 0)
    if not rows:
        return ()
    mid = statistics.median(t.unit for t in rows)
    low, high = TRADE_BAND
    return tuple(t for t in rows if mid * low <= t.unit <= mid * high)


def recent(trades: Sequence[Trade], now: float, hours: float) -> tuple[Trade, ...]:
    """As vendas das últimas `hours`; poucas (menos de `MIN_TRADES`), as dos últimos 7 dias."""
    near = tuple(t for t in trades if t.at >= now - hours * HOUR_S)
    if len(near) >= MIN_TRADES:
        return near
    week = tuple(t for t in trades if t.at >= now - HISTORY_DAYS * 24 * HOUR_S)
    return week if len(week) >= MIN_TRADES else ()


def stone_low(offers: Sequence[Offer] | None) -> int | None:
    """O menor anúncio em ouro de outro jogador que não esteja isolado bem abaixo dos outros (mais
    de 10% abaixo da mediana dos 5 mais baratos)."""
    if offers is None:
        return None
    units = sorted(o.unit for o in offers if o.unit > 0 and o.quantity > 0)
    if not units:
        return None
    reference = statistics.median(units[:STONE_REFERENCE_ROWS])
    valid = [u for u in units if u >= reference * (1 - STONE_OUTLIER_SHARE)]
    return min(valid)


def key_ceiling(price: int, share: float = KEY_CEILING_SHARE) -> int:
    """Teto da chave: o empate pela Pedra a `price`, sem passar de `KEY_MAX`. O cérebro só baixa a
    fração."""
    return min(KEY_MAX, math.floor(price * min(share, KEY_CEILING_SHARE)))


def prices(s: Snapshot) -> Prices:
    ref = weighted_quantile(clean(recent(s.history.stone, s.now, STONE_HOURS)), 0.5)
    today = tuple(t for t in s.history.stone if t.at >= s.now - STONE_DAY_HOURS * HOUR_S)
    # Poucas vendas no dia: a de 72 h, não a da semana.
    day = weighted_quantile(clean(today), 0.5) if len(today) >= MIN_TRADES else ref
    low = stone_low(s.offers)
    floor = cap = sell = None
    if day is not None:
        floor = max(STONE_FLOOR_MIN, math.ceil(day * STONE_BAND[0]))
        cap = max(floor, math.floor(day * STONE_BAND[1]))
        if s.offers is not None:
            price = max(day, floor) if low is None else min(low - 1, cap)
            sell = price if price >= floor else None
    key_ref = weighted_quantile(clean(recent(s.history.keys, s.now, HISTORY_DAYS * 24)), 0.5)
    ceiling = request = None
    # Sem a vitrine da Pedra nesta olhada, nada de chave (o menor preço de agora segura o teto).
    if s.offers is not None and ref is not None and day is not None:
        basis = min(ref, day) if low is None else min(ref, day, low)
        # O cérebro não leva o teto abaixo do que as chaves custam; o empate, sim.
        ceiling = max(key_ceiling(basis, s.ceiling_share), min(key_ceiling(basis), KEY_BID))
        request = min(math.floor(ceiling * (1 - KEY_BID_GAP)),
                      math.floor(KEY_BID * min(s.bid_share, KEY_BID_SHARE)))  # fmt: skip
        if key_ref is not None:
            request = min(request, key_ref)
    return Prices(ref, day, floor, cap, low, sell, key_ref, ceiling, request)


def key_bid(s: Snapshot, p: Prices, def_id: str, taken: Iterable[int] = ()) -> int | None:
    """O preço do pedido de `def_id` agora, abaixo do menor anúncio da mesma chave (fora os `taken`,
    comprados inteiros nesta olhada)."""
    if p.key_request is None:
        return None
    gone = set(taken)
    asks = [o.unit for o in s.key_offers.get(def_id, ()) if o.unit > 0 and o.ref not in gone]
    bid = min(p.key_request, min(asks) - 1) if asks else p.key_request
    return bid if bid > 0 else None


# --- o plano ---------------------------------------------------------------------------------


def plan(s: Snapshot) -> Plan:
    actions: list[Action] = []
    notes: list[str] = []
    p = prices(s)
    _price_notes(s, p, notes)
    _stones(s, p, actions, notes)
    bids = {d: b for d in s.key_names
            if key_looked(s, d) and (b := key_bid(s, p, d)) is not None}  # fmt: skip
    hold = _keys(s, p, bids, actions, notes)
    return Plan(tuple(actions), tuple(notes), p, hold, bids)


def _price_notes(s: Snapshot, p: Prices, notes: list[str]) -> None:
    if p.stone_ref is None:
        notes.append("Pedra sem vendas no histórico: sem preço de referência")
    else:
        low = f"; menor anúncio {_br(p.stone_low)}" if p.stone_low is not None else ""
        notes.append(f"Pedra: vendas a {_br(p.stone_ref)} em 72 h e {_br(p.stone_day or 0)} no dia "
                     f"(venda de {_br(p.stone_floor or 0)} a "
                     f"{_br(p.stone_cap or 0)}){low}")  # fmt: skip
    if p.key_ceiling is not None:
        ref = f"vendas a {_br(p.key_ref)}, " if p.key_ref is not None else ""
        notes.append(f"chaves: {ref}pedido a {_br(p.key_request or 0)}, na vitrine até "
                     f"{_br(p.key_ceiling)}")  # fmt: skip


def _stones(s: Snapshot, p: Prices, actions: list[Action], notes: list[str]) -> None:
    """30% das pedras ficam na bolsa; o resto vai à vitrine num anúncio, na faixa do dia."""
    if s.stones is None:
        notes.append("sem a mochila: não sei quantas pedras há")
        return
    listed = sum(m.quantity for m in s.listings)
    sellable = stones_sellable(s)
    kept = s.stones - sellable
    head = f"{s.stones} pedras na bolsa ({listed} à venda), {kept} na guarda"
    if sellable < MIN_LISTING:
        notes.append(f"{s.stones} pedras na bolsa ({listed} à venda), {kept} na guarda: "
                     "nada a anunciar")  # fmt: skip
        return
    if s.offers is None:
        notes.append(f"{head}: a vitrine da Pedra não voltou, a venda espera")
        return
    if p.stone_sell is None:
        why = ("sem histórico de vendas para o piso" if p.stone_floor is None
               else f"menor anúncio abaixo do piso de {_br(p.stone_floor)}")  # fmt: skip
        notes.append(f"{head}: venda espera ({why})")
        return
    if s.listing_headroom < 1:
        notes.append(f"{head}: sem vaga de anúncio na vitrine")
        return
    if p.stone_low is None:
        why = "sem anúncio de outro jogador: preço das vendas do dia"
    elif p.stone_sell < p.stone_low - 1:
        why = f"menor anúncio a {_br(p.stone_low)}, longe das vendas do dia: no alto da faixa"
    else:
        why = "1 abaixo do menor anúncio"
    actions.append(Action(Kind.SELL, STONE, "Pedra de Encantamento", sellable, p.stone_sell,
                          f"{why}; ficam {kept} na guarda"))  # fmt: skip


def _keys(
    s: Snapshot, p: Prices, bids: dict[str, int], actions: list[Action], notes: list[str]
) -> int:
    """As chaves desta olhada; devolve o ouro que ainda falta para as 400 (o que o câmbio deixa).
    `bids` sai com o preço dos pedidos depois das compras da vitrine. Um cancelamento só entra com
    lugar para o que depende dele nas `MAX_ACTIONS`."""
    ceiling = p.key_ceiling
    if ceiling is None:
        notes.append("chaves esperam a cotação da Pedra")
        return 0

    def room(count: int) -> bool:
        return len(actions) + count <= MAX_ACTIONS

    leaving: set[int] = set()
    for mine in s.requests:
        if mine.unit > ceiling and room(1):
            actions.append(_unrequest(mine, f"acima do teto ({_br(ceiling)})"))
            leaving.add(mine.ref)
    if s.keys is None:
        notes.append("sem a mochila: não sei quantas chaves há")
        return 0
    owned = keys_owned(s) or 0
    coming = sum(m.quantity for m in s.requests)
    gone = [m for m in s.requests if m.ref in leaving and m.ref not in s.stuck]
    deficit = KEY_TARGET - owned - coming + sum(m.quantity for m in gone)
    budget = s.gold_budget + sum(m.unit * m.quantity for m in gone)
    notes.append(f"chaves: {owned} na bolsa + {coming} pedidas de {KEY_TARGET}")
    if deficit < 0:
        _shrink(s, p, -deficit, owned, coming, leaving, budget, bids, actions, notes)
        return 0
    # A vitrine primeiro: até o teto, da mais barata para a mais cara; as de poucas chaves por
    # último, para não gastarem as ações da olhada.
    offers = sorted(
        ((o, d) for d in s.key_names for o in s.key_offers.get(d, ())
         if 0 < o.unit <= ceiling and o.quantity > 0),
        key=lambda pair: (pair[0].quantity < MIN_REQUEST, pair[0].unit),
    )  # fmt: skip
    taken: set[int] = set()  # anúncios comprados inteiros: o pedido não fica abaixo deles
    for offer, def_id in offers:
        swap, quantity, space, gold = _swap(s, offer, leaving, deficit, budget,
                                            MAX_ACTIONS - len(actions) - 1)  # fmt: skip
        if quantity < 1 or not room(len(swap) + 1):
            continue
        for mine in swap:
            actions.append(_unrequest(mine, f"anúncio a {_br(offer.unit)} na vitrine"))
            leaving.add(mine.ref)
        if quantity == offer.quantity:
            taken.add(offer.ref)
        actions.append(Action(Kind.BUY, def_id, s.key_names[def_id], quantity, offer.unit,
                              f"menor preço da vitrine, até o teto ({_br(ceiling)})",
                              ref=offer.ref, after=tuple(m.ref for m in swap),
                              seller=offer.seller))  # fmt: skip
        deficit = space - quantity
        budget = gold - quantity * offer.unit
    for def_id in {d for o, d in offers if o.ref in taken}:
        if (bid := key_bid(s, p, def_id, taken)) is not None:
            bids[def_id] = bid
    # Pedido abaixo do preço de agora sobe, e o pequeno cresce (o ouro chega aos poucos): com 1 h
    # no book e com ouro para o novo (sem ouro, o cancelamento sairia e o pedido novo não).
    for mine in s.requests if s.requests_fresh else ():
        bid = bids.get(mine.def_id)
        if mine.ref in leaving or mine.ref in s.stuck or bid is None or not room(2):
            continue
        if s.now - mine.created_ms / 1000 < REQUEST_MIN_AGE_S:
            continue
        freed = budget + mine.unit * mine.quantity
        quantity = min(KEY_LOT, mine.quantity + deficit, freed // bid)
        if mine.unit < bid * (1 - REQUEST_GAP_SHARE):
            if quantity < min(mine.quantity, KEY_LOT):
                continue
            why = f"abaixo do preço de agora ({_br(bid)})"
        elif bid >= mine.unit and quantity - mine.quantity >= KEY_GROW_MIN:
            why = f"cabem {quantity} chaves"
        else:
            continue
        actions.append(_unrequest(mine, why))
        actions.append(Action(Kind.REQUEST, mine.def_id, mine.name, quantity, bid, why,
                              after=(mine.ref,)))  # fmt: skip
        leaving.add(mine.ref)
        deficit += mine.quantity - quantity
        budget = freed - quantity * bid
    # A falta se divide entre as chaves sem pedido (as de vitrine não lida nesta olhada esperam a
    # vez delas), cada pedido com 5 a 50; a sobra que não daria outro pedido vai junto.
    asked = {m.def_id for m in s.requests if m.ref not in leaving}
    asked |= {a.def_id for a in actions if a.kind is Kind.REQUEST}
    # Primeiro a chave que temos menos na bolsa, cada uma no preço dela.
    candidates = sorted((s.keys.get(d, 0), d) for d in s.key_names if d not in asked and d in bids)
    posted = sum(1 for a in actions if a.kind is Kind.REQUEST)
    headroom = s.order_headroom + len(leaving) - posted
    waiting = sum(1 for d in s.key_names if d not in asked)
    share = max(MIN_REQUEST, math.ceil(deficit / waiting)) if waiting else 0
    poor = False
    for _, def_id in candidates:
        if headroom < 1 or deficit < MIN_REQUEST or not room(1):
            break
        bid = bids[def_id]
        quantity = min(share, deficit)
        if deficit - quantity < MIN_REQUEST:
            quantity = deficit
        quantity = min(quantity, KEY_LOT, budget // bid)
        if quantity < MIN_REQUEST:
            poor = True
            continue
        actions.append(Action(Kind.REQUEST, def_id, s.key_names[def_id], quantity, bid,
                              f"faltam {deficit} chaves para {KEY_TARGET}",
                              after=_leaving_for(s.requests, leaving, def_id)))  # fmt: skip
        budget -= quantity * bid
        deficit -= quantity
        headroom -= 1
    if poor:
        notes.append("chaves: sem ouro livre para mais pedidos agora")
    return max(0, deficit) * ceiling


def _unrequest(mine: Mine, why: str) -> Action:
    return Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit, why,
                  ref=mine.ref)  # fmt: skip


def _swap(
    s: Snapshot, offer: KeyOffer, leaving: set[int], deficit: int, budget: int, cancels: int
) -> tuple[list[Mine], int, int, int]:
    """Quanto levar de `offer` e os pedidos nossos que saem para isso (até `cancels`): devolve
    (pedidos, quantidade, vaga nas 400, ouro), os dois últimos com o que os pedidos devolvem. Sai
    primeiro o pedido de menor preço (o que menos enche) e, no mesmo preço, o mais novo."""
    out: list[Mine] = []
    quantity = max(0, min(offer.quantity, deficit, budget // offer.unit))
    if not s.requests_fresh:
        cancels = 0
    staying = sorted((m for m in s.requests if m.ref not in leaving and m.ref not in s.stuck),
                     key=lambda m: (m.unit, -m.created_ms))  # fmt: skip
    for mine in staying:
        if quantity >= offer.quantity or len(out) >= cancels:
            break
        space, gold = deficit + mine.quantity, budget + mine.unit * mine.quantity
        better = max(0, min(offer.quantity, space, gold // offer.unit))
        gain = better - quantity
        worth = gain >= min(KEY_SWAP_MIN, mine.quantity) or (gain > 0 and offer.unit < mine.unit)
        if not worth:
            continue
        out.append(mine)
        quantity, deficit, budget = better, space, gold
    # Um pedido grande pode ter dispensado os pequenos que saíram antes dele.
    for mine in sorted(out, key=lambda m: m.quantity):
        space, gold = deficit - mine.quantity, budget - mine.unit * mine.quantity
        if min(offer.quantity, space, gold // offer.unit) >= quantity:
            out.remove(mine)
            deficit, budget = space, gold
    return out, quantity, deficit, budget


def _shrink(
    s: Snapshot, p: Prices, excess: int, owned: int, coming: int, leaving: set[int],
    budget: int, bids: Mapping[str, int], actions: list[Action], notes: list[str],
) -> None:  # fmt: skip
    """Bolsa + pedidos acima de 400 (chave que chegou por fora do robô): um pedido encolhe por
    olhada. O menor que cobre o excesso volta com o que cabe; se nenhum cobre, o maior sai inteiro
    e o resto fica para a próxima. Com um anúncio barato segurando o preço do pedido, ele só sai: a
    próxima olhada compra o anúncio e pede o resto."""
    staying = [m for m in s.requests if m.ref not in leaving and m.ref not in s.stuck]
    covering = [m for m in staying if m.quantity >= excess]
    victim = (min(covering, key=lambda m: (m.quantity, m.ref)) if covering
              else max(staying, key=lambda m: (m.quantity, -m.ref), default=None))  # fmt: skip
    notes.append(f"chaves: {owned} na bolsa + {coming} pedidas passam de {KEY_TARGET}")
    if not s.requests_fresh:
        notes.append("chaves: sem a leitura dos meus pedidos, nenhum pedido encolhe agora")
        return
    if victim is None or len(actions) + 2 > MAX_ACTIONS:
        return
    why = f"passou de {KEY_TARGET} chaves ({owned} na bolsa + {coming} pedidas)"
    actions.append(_unrequest(victim, why))
    keep = min(victim.quantity - excess, KEY_LOT)
    freed = budget + victim.unit * victim.quantity
    bid = bids.get(victim.def_id)
    fair = bid is not None and bid >= (p.key_request or 0) * (1 - REQUEST_GAP_SHARE)
    if bid is not None and fair and keep >= MIN_REQUEST and keep * bid <= freed:
        actions.append(Action(Kind.REQUEST, victim.def_id, victim.name, keep, bid, why,
                              after=(victim.ref,)))  # fmt: skip


def _leaving_for(requests: Sequence[Mine], leaving: set[int], def_id: str) -> tuple[int, ...]:
    """Os pedidos nossos desta chave que saem nesta olhada (o pedido novo dela depende deles)."""
    return tuple(m.ref for m in requests if m.def_id == def_id and m.ref in leaving)


# --- a trava ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Refusal:
    action: Action
    code: str
    detail: str


def check(proposed: Plan, s: Snapshot) -> tuple[list[Action], list[Refusal]]:
    """Trava dos materiais, de novo e por conta própria (o plano pode vir de outro lugar), com os
    preços da mesma `prices` do plano: G4 chave só até o teto, pedido só até `KEY_BID` e `KEY_LOT`
    e total até 400; Pedra só em ouro, na faixa do dia e sem passar da guarda; G3 dentro do ouro
    das chaves; G6 compra só anúncio de chave de Pedra que está na vitrine com esse preço e
    quantidade; G5 cancela só o que o robô criou; G8 vaga de pedido e de anúncio; até
    `MAX_ACTIONS` por olhada (G7)."""
    allowed: list[Action] = []
    refused: list[Refusal] = []
    p = prices(s)
    robot = {m.ref for m in s.listings} | {m.ref for m in s.requests}
    total = keys_total(s)
    budget = s.gold_budget
    room = MAX_ACTIONS
    orders = s.order_headroom
    slots = s.listing_headroom
    sellable = stones_sellable(s)
    canceled: set[int] = set()
    taken: set[int] = set()  # anúncios de chave comprados inteiros nesta olhada
    for action in proposed.actions:
        state = _State(total, budget, room, orders, slots, sellable)
        problem = _problem(action, s, p, state, robot, canceled, taken)
        if problem is not None:
            refused.append(Refusal(action, *problem))
            continue
        allowed.append(action)
        room -= 1
        if action.kind is Kind.SELL:
            slots -= 1
            sellable -= action.quantity
        elif action.kind in (Kind.REQUEST, Kind.BUY):
            if action.kind is Kind.BUY and action.ref is not None:
                offer = _offer(s, action)
                if offer is not None and action.quantity == offer.quantity:
                    taken.add(action.ref)
            budget -= action.gold
            orders -= int(action.kind is Kind.REQUEST)
            if total is not None:
                total += action.quantity
        elif action.kind is Kind.UNREQUEST and action.ref is not None:
            canceled.add(action.ref)
            orders += 1
            budget += action.gold
            if total is not None:
                total -= action.quantity
    return allowed, refused


@dataclass(frozen=True, slots=True)
class _State:
    total: int | None
    budget: int
    room: int
    orders: int
    slots: int
    sellable: int


def _offer(s: Snapshot, action: Action) -> KeyOffer | None:
    return next((o for o in s.key_offers.get(action.def_id, ()) if o.ref == action.ref), None)


def _problem(
    action: Action, s: Snapshot, p: Prices, st: _State, robot: set[int], canceled: set[int],
    taken: set[int],
) -> tuple[str, str] | None:  # fmt: skip
    if st.room <= 0:
        return "G7", f"mais de {MAX_ACTIONS} ações de materiais por olhada"
    if action.kind in (Kind.DELIST, Kind.UNREQUEST):
        if action.ref not in robot:
            return "G5", "anúncio ou pedido que o robô não criou"
        return None
    if action.quantity <= 0 or action.unit <= 0:
        return "G9", "quantidade ou preço inválido"
    if action.kind is Kind.SELL:
        if action.def_id != STONE:
            return "G6", "o robô só anuncia Pedra de Encantamento"
        if action.currency != GOLD:
            return "G6", "Pedra só em ouro"
        if p.stone_floor is None or action.unit < p.stone_floor:
            return "G4", "Pedra abaixo da faixa do dia"
        if p.stone_cap is None or action.unit > p.stone_cap:
            return "G4", "Pedra acima da faixa do dia"
        if action.quantity > st.sellable:
            return "G4", "passaria da guarda das pedras"
        if st.slots < 1:
            return "G8", "sem vaga de anúncio"
        return None
    # pedido de chave ou compra de anúncio de chave
    if action.def_id not in s.key_names:
        return "G4", "chave fora das 4 de Pedra (ou com o id não confirmado)"
    if p.key_ceiling is None or action.unit > min(p.key_ceiling, KEY_MAX):
        return "G4", "chave acima do teto"
    if action.kind is Kind.REQUEST and (action.unit > KEY_BID or action.quantity > KEY_LOT):
        return "G4", f"pedido acima de {_br(KEY_BID)} ou de {KEY_LOT} chaves"
    if action.kind is Kind.BUY:
        offer = _offer(s, action)
        if offer is None or offer.unit != action.unit or action.quantity > offer.quantity:
            return "G6", "anúncio que não está na vitrine com esse preço e quantidade"
    elif not key_looked(s, action.def_id):
        return "G6", "pedido sem ler o menor preço da chave nesta olhada"
    else:
        asks = [o.unit for o in s.key_offers.get(action.def_id, ())
                if o.unit > 0 and o.ref not in taken]  # fmt: skip
        if asks and action.unit >= min(asks):
            return "G4", "pedido no preço do menor anúncio da chave ou acima"
    if not canceled.issuperset(action.after):
        return "G5", "repostagem sem o cancelamento do pedido"
    if st.total is None or st.total + action.quantity > KEY_TARGET:
        return "G4", f"passaria de {KEY_TARGET} chaves"
    if action.gold > st.budget:
        return "G3", "sem ouro das chaves para o pedido"
    if action.kind is Kind.REQUEST and st.orders < 1:
        return "G8", "sem vaga de pedido de compra"
    return None


def _br(value: int) -> str:
    return f"{value:,}".replace(",", ".")
