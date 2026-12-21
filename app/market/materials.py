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
- Pedra: mediana das vendas das últimas 72 h (7 dias se forem poucas). O piso da venda é o 1º
  quartil dessas vendas, nunca abaixo de `STONE_FLOOR_MIN`: o preço segue o mercado quando ele cai
  por dias, mas não um anúncio isolado.
- Chaves (as 4 juntas): mediana das vendas dos últimos 7 dias.

**Pedra à venda:** fica a guarda na bolsa (abaixo); o resto vai à
vitrine em ouro, num anúncio, a 1 abaixo do menor anúncio de outro jogador (lido em "Menor preço")
que não esteja isolado bem abaixo dos outros (mais de 10% abaixo da mediana dos 5 mais baratos: a
isca de 1 pedra). Abaixo do piso, nada vai à venda e a pedra espera. Sem anúncio de outro jogador, o
anúncio sai na mediana do histórico. Anúncio do robô não é reposicionado: vence em 1 dia, as
pedras voltam pelo correio e saem de novo no preço do dia.

**Chaves:** alvo de 400 no total, as 4 somadas (bolsa + o que falta chegar dos pedidos do robô).
- Teto (o máximo que o robô paga): 0,818 x Pedra (1 Pedra garantida por chave, menos a taxa de 10%
  e 10% de margem), com a Pedra pelo histórico, sem passar de 10% acima do menor anúncio de agora,
  e nunca mais que 10% acima do preço das chaves. O cérebro só baixa a fração.
- Piso do pedido: 90% do preço das chaves (o cérebro mexe, `pesca_fracao`). O pedido sai no piso,
  ou 1 acima do maior pedido de outro jogador (com 5 chaves ou mais: o pedido de 1 chave lá em
  cima é isca) até o teto, e sempre abaixo do menor anúncio da mesma chave.
- Chave anunciada na vitrine até o teto: comprada antes de pedir, da mais barata para a mais cara.
  Anúncio mais barato que o nosso pedido da mesma chave tira o pedido. Só pede a chave cuja
  vitrine voltou nesta olhada, e nada de chave sem a vitrine da Pedra.
- Pedido aberto acima do teto sai; abaixo do preço de agora mais de 2%, com 1 h no book, sobe
  (um por olhada).
- **Chaves primeiro** (dono, 20/12): o ouro da carteira, fora o das recompras que esperam, é das
  chaves até as 400; o câmbio não abre compra nova com o ouro que ainda falta para elas
  (`Plan.hold_gold`). O cérebro pode limitar o ouro das chaves a uma fração do ouro total.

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
KEY_CEILING_SHARE = 0.818
# Piso do pedido de chave: fração do preço das chaves pelo histórico (cérebro: `pesca_fracao`).
KEY_FISH_SHARE = 0.90
# O teto não passa de 10% acima do preço das chaves.
KEY_HISTORY_MARGIN = 1.10
# A Pedra pelo histórico não passa de 10% acima do menor anúncio de agora.
VITRINE_STRETCH = 1.10
STONE_KEEP_SHARE = 0.30
# Começo da regra dos 30% (deploy #86, 20/12 20:40 UTC): a 1ª guarda gravada refaz a conta desde
# aqui pelo livro (`guard_replay`).
STONE_GUARD_FROM = 1_797_799_200.0
STONE_FLOOR_MIN = 50_000
STONE_HOURS = 72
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
# Pedido de chave fora do preço sobe no máximo 1 vez por hora por pedido.
REQUEST_MIN_AGE_S = 60 * 60.0
# Por olhada de materiais (um par cancelar + postar conta 2).
MAX_ACTIONS = 3
# Pedido (ou anúncio de Pedra) menor que isso não vale o clique; pedido de outro jogador menor que
# isso não é seguido.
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
    # def_id -> melhor pedido de compra alheio aberto com `MIN_REQUEST` chaves ou mais (em ouro).
    key_bids: Mapping[str, int] = field(default_factory=dict)
    listings: tuple[Mine, ...] = ()
    requests: tuple[Mine, ...] = ()
    listing_headroom: int = 0
    order_headroom: int = 0
    # def_id -> anúncios de outros jogadores na vitrine (lidos com a busca em "Menor preço").
    key_offers: Mapping[str, tuple[KeyOffer, ...]] = field(default_factory=dict)
    history: History = field(default_factory=History)
    # Cérebro (F5): fração da Pedra para o teto (nunca acima de 0,818) e do preço das chaves para o
    # piso do pedido.
    ceiling_share: float = KEY_CEILING_SHARE
    fish_share: float = KEY_FISH_SHARE
    # Chaves de Pedra na bolsa cujo id o protocolo ainda não confirmou: contam para as 400.
    keys_unconfirmed: int = 0
    # "Meus pedidos" foi lido nesta olhada (sem a leitura, nenhum pedido encolhe).
    requests_fresh: bool = True
    # def_id das chaves cuja vitrine em "Menor preço" voltou nesta olhada: só elas recebem pedido
    # (dono, 20/12: "olhe o 'menor preço' antes de comprar chave"). None = todas.
    key_seen: frozenset[str] | None = None
    # A guarda das pedras desta olhada (`StoneGuard`, 21/12). None = sem guarda: fica 30% de
    # (bolsa + anunciadas).
    stone_guard: int | None = None


@dataclass(frozen=True, slots=True)
class Prices:
    """As referências da olhada (None = sem dado para ela)."""

    stone_ref: int | None = None  # mediana das vendas de Pedra
    stone_floor: int | None = None  # piso da venda da Pedra
    stone_low: int | None = None  # menor anúncio válido de Pedra de outro jogador
    stone_sell: int | None = None  # preço do anúncio do robô (None = não vende agora)
    key_ref: int | None = None  # mediana das vendas das chaves
    key_ceiling: int | None = None
    key_floor: int | None = None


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
    # Postagem que só vale se o cancelamento deste `ref` acontecer.
    after: int | None = None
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
    """Teto da chave pela Pedra (1 Pedra por chave), com a taxa e 10% de margem. O cérebro só
    baixa a fração (o teto da trava continua 0,818)."""
    return math.floor(price * min(share, KEY_CEILING_SHARE))


def prices(s: Snapshot) -> Prices:
    stone = clean(recent(s.history.stone, s.now, STONE_HOURS))
    ref = weighted_quantile(stone, 0.5)
    q1 = weighted_quantile(stone, 0.25)
    floor = None if q1 is None else max(STONE_FLOOR_MIN, q1)
    low = stone_low(s.offers)
    sell: int | None = None
    if floor is not None and s.offers is not None:
        if low is not None:
            sell = low - 1 if low - 1 >= floor else None
        elif ref is not None:
            sell = max(ref, floor)
    keys = clean(recent(s.history.keys, s.now, HISTORY_DAYS * 24))
    key_ref = weighted_quantile(keys, 0.5)
    # Sem a vitrine da Pedra nesta olhada, nada de chave (o menor preço de agora segura o teto).
    basis = ref if s.offers is not None else None
    if basis is not None and low is not None:
        basis = min(basis, math.floor(low * VITRINE_STRETCH))
    ceiling = floor_bid = None
    if basis is not None:
        ceiling = key_ceiling(basis, s.ceiling_share)
        if key_ref is not None:
            ceiling = min(ceiling, math.floor(key_ref * KEY_HISTORY_MARGIN))
        fish = key_ref if key_ref is not None else ceiling
        floor_bid = min(ceiling, math.floor(fish * s.fish_share))
    return Prices(ref, floor, low, sell, key_ref, ceiling, floor_bid)


def key_bid(s: Snapshot, p: Prices, def_id: str, taken: Iterable[int] = ()) -> int | None:
    """O preço do pedido de `def_id` agora: o piso, ou 1 acima do maior pedido de outro jogador,
    até o teto e abaixo do menor anúncio da mesma chave (fora os `taken`, comprados inteiros nesta
    olhada)."""
    if p.key_ceiling is None or p.key_floor is None:
        return None
    bid = p.key_floor
    rival = s.key_bids.get(def_id)
    if rival is not None and rival + 1 > bid:
        bid = rival + 1
    bid = min(bid, p.key_ceiling)
    gone = set(taken)
    asks = [o.unit for o in s.key_offers.get(def_id, ()) if o.unit > 0 and o.ref not in gone]
    if asks:
        bid = min(bid, min(asks) - 1)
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
        notes.append(f"Pedra: vendas a {_br(p.stone_ref)} (piso {_br(p.stone_floor or 0)}){low}")
    if p.key_ceiling is not None:
        ref = f"vendas a {_br(p.key_ref)}, " if p.key_ref is not None else ""
        notes.append(f"chaves: {ref}pedido a partir de {_br(p.key_floor or 0)}, teto "
                     f"{_br(p.key_ceiling)}")  # fmt: skip


def _stones(s: Snapshot, p: Prices, actions: list[Action], notes: list[str]) -> None:
    """30% das pedras ficam na bolsa; o resto vai à vitrine num anúncio, no piso ou acima."""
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
    from_low = p.stone_low is not None
    why = ("1 abaixo do menor anúncio" if from_low
           else "sem anúncio de outro jogador: preço das vendas")  # fmt: skip
    actions.append(Action(Kind.SELL, STONE, "Pedra de Encantamento", sellable, p.stone_sell,
                          f"{why}; ficam {kept} na guarda"))  # fmt: skip


def _keys(
    s: Snapshot, p: Prices, bids: dict[str, int], actions: list[Action], notes: list[str]
) -> int:
    """As chaves desta olhada; devolve o ouro que ainda falta para as 400 (o que o câmbio deixa).
    `bids` sai com o preço dos pedidos depois das compras da vitrine."""
    ceiling = p.key_ceiling
    if ceiling is None:
        notes.append("chaves esperam a cotação da Pedra")
        return 0
    leaving: set[int] = set()
    for mine in s.requests:
        if mine.unit > ceiling:
            actions.append(Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit,
                                  f"acima do teto ({_br(ceiling)})", ref=mine.ref))  # fmt: skip
            leaving.add(mine.ref)
    # Pedido abaixo do preço de agora sobe: um por olhada, com 1 h de pedido no book, passando de
    # 2% e com ouro para a diferença (sem ouro, o cancelamento sairia e o pedido novo não).
    raised = 0
    raising: int | None = None
    for mine in s.requests:
        bid = bids.get(mine.def_id)
        if raised or mine.ref in leaving or bid is None:
            continue
        if mine.unit >= bid * (1 - REQUEST_GAP_SHARE):
            continue
        if s.now - mine.created_ms / 1000 < REQUEST_MIN_AGE_S:
            continue
        extra = (bid - mine.unit) * mine.quantity
        if extra > s.gold_budget:
            continue
        reason = f"abaixo do preço de agora ({_br(bid)})"
        actions.append(Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit,
                              reason, ref=mine.ref))  # fmt: skip
        actions.append(Action(Kind.REQUEST, mine.def_id, mine.name, mine.quantity, bid,
                              reason, after=mine.ref))  # fmt: skip
        raised, raising = extra, mine.ref
    if s.keys is None:
        notes.append("sem a mochila: não sei quantas chaves há")
        return 0
    owned = keys_owned(s) or 0
    coming = sum(m.quantity for m in s.requests)
    deficit = KEY_TARGET - owned - coming
    budget = s.gold_budget + sum(m.unit * m.quantity for m in s.requests if m.ref in leaving)
    budget -= raised
    deficit += sum(m.quantity for m in s.requests if m.ref in leaving)
    notes.append(f"chaves: {owned} na bolsa + {coming} pedidas de {KEY_TARGET}")
    if deficit < 0:
        _shrink(s, -deficit, owned, coming, leaving, raising, budget, bids, actions, notes)
        return 0
    # Chave anunciada na vitrine até o teto, da mais barata para a mais cara.
    offers = sorted(
        ((o, d) for d in s.key_names for o in s.key_offers.get(d, ()) if o.unit <= ceiling),
        key=lambda pair: pair[0].unit,
    )
    taken: set[int] = set()  # anúncios comprados inteiros: o pedido não fica abaixo deles
    for offer, def_id in offers:
        if deficit < 1:
            # Anúncio mais barato que o nosso pedido da mesma chave: o pedido sai e a falta volta.
            dearer = [
                m for m in s.requests
                if m.def_id == def_id and m.ref not in leaving and m.unit > offer.unit
            ]  # fmt: skip
            if not dearer:
                continue
            mine = max(dearer, key=lambda m: m.unit)
            why = f"anúncio a {_br(offer.unit)} na vitrine"
            actions.append(Action(Kind.UNREQUEST, def_id, mine.name, mine.quantity, mine.unit,
                                  why, ref=mine.ref))  # fmt: skip
            leaving.add(mine.ref)
            deficit += mine.quantity
            budget += mine.unit * mine.quantity
        quantity = min(offer.quantity, deficit, budget // offer.unit)
        if quantity < 1:
            continue
        if quantity == offer.quantity:
            taken.add(offer.ref)
        # Se a falta veio de um pedido nosso saindo, a compra só vale com ele cancelado.
        after = _leaving_for(s.requests, leaving, def_id)
        actions.append(Action(Kind.BUY, def_id, s.key_names[def_id], quantity, offer.unit,
                              f"menor preço da vitrine, abaixo do teto ({_br(ceiling)})",
                              ref=offer.ref, after=after, seller=offer.seller))  # fmt: skip
        deficit -= quantity
        budget -= quantity * offer.unit
    for def_id in {d for o, d in offers if o.ref in taken}:
        if (bid := key_bid(s, p, def_id, taken)) is not None:
            bids[def_id] = bid
    cheapest = min(bids.values(), default=p.key_floor or 0)
    if deficit < MIN_REQUEST:
        return max(0, deficit) * cheapest
    asked = {m.def_id for m in s.requests if m.ref not in leaving}
    # A falta vai primeiro para a chave que temos menos na bolsa, cada uma no preço dela.
    candidates = sorted((s.keys.get(d, 0), d) for d in s.key_names if d not in asked and d in bids)
    headroom = s.order_headroom + sum(1 for m in s.requests if m.ref in leaving)
    # A falta se divide entre as chaves sem pedido (as de vitrine não lida nesta olhada esperam a
    # vez delas), cada pedido com 5 ou mais; a sobra que não daria outro pedido vai junto.
    waiting = sum(1 for d in s.key_names if d not in asked)
    share = max(MIN_REQUEST, math.ceil(deficit / waiting)) if waiting else 0
    poor = False
    for _, def_id in candidates:
        if headroom < 1 or deficit < MIN_REQUEST:
            break
        bid = bids[def_id]
        quantity = min(share, deficit)
        if deficit - quantity < MIN_REQUEST:
            quantity = deficit
        quantity = min(quantity, budget // bid)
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
    return max(0, deficit) * cheapest


def _shrink(
    s: Snapshot, excess: int, owned: int, coming: int, leaving: set[int], raising: int | None,
    budget: int, bids: Mapping[str, int], actions: list[Action], notes: list[str],
) -> None:  # fmt: skip
    """Bolsa + pedidos acima de 400 (chave que chegou por fora do robô): um pedido encolhe por
    olhada. O menor que cobre o excesso volta com o que cabe; se nenhum cobre, o maior sai inteiro
    e o resto fica para a próxima."""
    staying = [m for m in s.requests if m.ref not in leaving and m.ref != raising]
    covering = [m for m in staying if m.quantity >= excess]
    victim = (min(covering, key=lambda m: (m.quantity, m.ref)) if covering
              else max(staying, key=lambda m: (m.quantity, -m.ref), default=None))  # fmt: skip
    notes.append(f"chaves: {owned} na bolsa + {coming} pedidas passam de {KEY_TARGET}")
    if not s.requests_fresh:
        notes.append("chaves: sem a leitura dos meus pedidos, nenhum pedido encolhe agora")
        return
    if victim is None:
        return
    why = f"passou de {KEY_TARGET} chaves ({owned} na bolsa + {coming} pedidas)"
    actions.append(Action(Kind.UNREQUEST, victim.def_id, victim.name, victim.quantity,
                          victim.unit, why, ref=victim.ref))  # fmt: skip
    keep = victim.quantity - excess
    freed = budget + victim.unit * victim.quantity
    bid = bids.get(victim.def_id)
    if bid is not None and keep >= MIN_REQUEST and keep * bid <= freed:
        actions.append(Action(Kind.REQUEST, victim.def_id, victim.name, keep, bid, why,
                              after=victim.ref))  # fmt: skip


def _leaving_for(requests: Sequence[Mine], leaving: set[int], def_id: str) -> int | None:
    """O pedido nosso desta chave que sai nesta olhada (a ação nova da chave depende dele)."""
    return next((m.ref for m in requests if m.def_id == def_id and m.ref in leaving), None)


# --- a trava ---------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class Refusal:
    action: Action
    code: str
    detail: str


def check(proposed: Plan, s: Snapshot) -> tuple[list[Action], list[Refusal]]:
    """Trava dos materiais, de novo e por conta própria (o plano pode vir de outro lugar), com os
    preços da mesma `prices` do plano: G4 chave só até o teto e total até 400; Pedra só em ouro, no
    piso ou acima e sem passar dos 70% da bolsa; G3 dentro do ouro das chaves; G6 compra só anúncio
    de chave de Pedra que está na vitrine com esse preço e quantidade; G5 cancela só o que o robô
    criou; G8 vaga de pedido e de anúncio; até 3 ações por olhada (G7)."""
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
            return "G4", "Pedra abaixo do piso do histórico"
        if action.quantity > st.sellable:
            return "G4", "passaria da guarda das pedras"
        if st.slots < 1:
            return "G8", "sem vaga de anúncio"
        return None
    # pedido de chave ou compra de anúncio de chave
    if action.def_id not in s.key_names:
        return "G4", "chave fora das 4 de Pedra (ou com o id não confirmado)"
    if p.key_ceiling is None or action.unit > p.key_ceiling:
        return "G4", "chave acima do teto"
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
    if action.after is not None and action.after not in canceled:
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
