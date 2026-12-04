"""Materiais (dono, 29-30/11): chaves das 4 masmorras de Pedra e venda das Pedras.

- **Chaves:** alvo de 200 no total, as 4 somadas (na bolsa + o que ainda falta chegar dos pedidos do
  robô). Compra por pedido de compra NO TETO pelo lucro da Pedra, o mesmo para as 4 chaves (piso
  garantido, 1 Pedra por chave): 0,9 * Pedra (taxa da vitrine) ÷ 1,1 (10% de margem) = 0,818 *
  Pedra. Dono, 01/12: "nossa busca por chave segue o valor de lucro, não o valor das chaves" (e
  "não tem pq tentar comprar chave a 100k"): sem pesca abaixo do teto nem "1 acima do rival".
  Pedido aberto mais de 2% abaixo do teto sobe para o teto (um por olhada, com 1 h de pedido no
  book e ouro para a diferença). A falta é dividida entre as chaves, da que temos menos para a que
  temos mais. Só com o ouro que sobra: o ciclo só olha materiais quando o câmbio não agiu, e as
  recompras que esperam ficam de fora (`gold_budget`).
- **Chave anunciada na vitrine** (a única compra de anúncio alheio que o robô faz, G6): até o teto,
  do mais barato para o mais caro, dentro da falta para 200 e do ouro que sobra. Anúncio mais
  barato que o nosso pedido da mesma chave tira o pedido (a falta volta para a compra).
- **O câmbio vem primeiro:** com recompra esperando ouro, ou com o câmbio sem ouro para as compras
  dele, o pedido de chave que mais segura ouro sai (um por olhada) e nada de chave é comprado.
- **Pedras: sempre a 1💎 cada** (dono, 04/12: "não vale mais a pena vender pedra de encantamento
  no ouro. vamos sempre vender a 1 diamante cada"). A bolsa vai à vitrine por 2 dias, em 💎, em
  múltiplos de 10: a taxa de 10% em 💎 arredonda para cima por anúncio (lido no formulário em
  04/12: 1 pedra rende 0💎, 7 rendem 6💎, 10 rendem 9💎). O resto fica na bolsa até juntar 10.
  Não há o que reprecificar (1💎 é o menor preço). Anúncio de Pedra do robô em ouro sai da vitrine
  (um por olhada); as pedras voltam pelo correio e vão a 1💎. O anúncio em 💎 prende 1💎 de
  garantia, devolvida no fim: sem 1💎 livre na carteira a Pedra espera (o jogo recusaria, e uma
  janela de erro pararia o mercado).
- **Preço da Pedra em ouro:** continua lido, só para o teto da chave: 1 abaixo do menor anúncio em
  ouro de outro jogador (o isolado mais de 10% abaixo da mediana dos 5 mais baratos não conta),
  com piso de 150k. A chave segue pelo valor em ouro da Pedra, o conservador: em 04/12 havia
  ~2.100 pedras a 1💎 na vitrine e nenhuma das 100 vendas mais recentes do mercado foi de Pedra em
  💎 (5 de Pedra em ouro, 88 pedras, em 48 min).
- **Regra fixa (dono, 01/12):** vitrine lida nesta olhada e sem anúncio de Pedra em ouro de outro
  jogador para dar o preço: chave a 180.000 (no lugar de 0,818 x Pedra; o resto igual: pedido no
  teto, anúncio até o teto). Vale só sem preço de referência: o anúncio de outro jogador voltando,
  volta a regra pela Pedra. Busca que não voltou (não se sabe se há referência) não usa a regra
  fixa: nada de chave.
- Chave cujo id na bolsa ainda não foi confirmado pelo protocolo (nome e id juntos num pedido ou
  anúncio) não é comprada: com o id errado a bolsa leria 0 e o robô compraria sem parar.
- **As 200 são teto de verdade** (dono, 03/12, ao tirar a base: "pedidos de chaves de no máximo
  200 chaves, contando o que já tem em estoque"). Com a carteira inteira no giro, o ouro deixou de
  ser o que segura as chaves; quem segura é a conta:
  - as chaves de Pedra na bolsa sem o id confirmado contam também (`keys_unconfirmed`, lidas pelo
    id conhecido): numa olhada com a busca de uma chave falhando, a bolsa dela valia 0;
  - bolsa + pedidos acima de 200 (chave que chegou por fora do robô): um pedido encolhe por
    olhada, o menor que cobre o excesso (ou o maior, inteiro, se nenhum cobre);
  - o runner confere o total de novo antes de cada pedido ou compra, com os cancelamentos que
    aconteceram de fato (`keys_total`).

Função pura, como `engine.py`; `check` é a trava (G4/G5 do plano) e confere tudo de novo.
"""

from __future__ import annotations

import math
import statistics
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum

from app.market.model import DIAMOND, GOLD, STONE, STONE_NAME

KEY_TARGET = 200
KEY_CEILING_SHARE = 0.818
# Sem efeito desde 01/12 (pedido sempre no teto); fica como padrão da `pesca_fracao` do cérebro,
# que continua no esquema da resposta para os conselhos já gravados no livro.
KEY_FISH_SHARE = 0.70
STONE_FLOOR = 150_000
# Pedido aberto mais de 2% abaixo do teto sobe para o teto (o teto anda com a Pedra a cada olhada).
REQUEST_GAP_SHARE = 0.02
# Regra fixa do dono (01/12), só sem anúncio de Pedra em ouro de outro jogador na vitrine lida.
FIXED_KEY_CEILING = 180_000
# Só a cotação de referência da regra fixa (painel e cérebro): a Pedra não é mais vendida em ouro.
FIXED_STONE_PRICE = 350_000
# Pedra à venda em 💎 (dono, 04/12): 1💎 cada, em lotes de 10 (a taxa de 10% arredonda para cima
# por anúncio, `ceil(total * 0,10)`; com 10, 20, 30... ela é exatamente 10%).
STONE_DIAMOND_PRICE = 1
STONE_DIAMOND_LOT = 10
MARKET_FEE_PERCENT = 10
# Anúncio de Pedra mais de 10% abaixo da mediana dos 5 mais baratos não dá o preço (30/11): um
# anúncio isolado barato (despejo ou isca, mesmo de 1 pedra) puxaria a bolsa inteira para baixo, e
# a retirada depois de 6 h seguiria a queda. É a mesma ideia da isca no câmbio.
STONE_REFERENCE_ROWS = 5
STONE_OUTLIER_SHARE = 0.10
# Pedido de chave fora do topo sobe para 1 acima do rival, no máximo 1 vez por hora por pedido.
REQUEST_MIN_AGE_S = 60 * 60.0
# Por olhada de materiais (um par cancelar + postar conta 2).
MAX_ACTIONS = 3
# Pedido menor que isso não vale o clique.
MIN_REQUEST = 5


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
    gold_budget: int
    # Na bolsa; None = o jogo ainda não mandou a mochila.
    stones: int | None
    # def_id da chave -> quantas na bolsa; None = mochila desconhecida.
    keys: Mapping[str, int] | None
    # def_id -> nome, só das chaves com o id confirmado pelo protocolo.
    key_names: Mapping[str, str]
    # None = a busca da vitrine não voltou nesta olhada.
    offers: tuple[Offer, ...] | None
    # def_id -> melhor pedido de compra alheio aberto (em ouro, por chave).
    key_bids: Mapping[str, int] = field(default_factory=dict)
    listings: tuple[Mine, ...] = ()
    requests: tuple[Mine, ...] = ()
    listing_headroom: int = 0
    order_headroom: int = 0
    # 💎 livre na carteira e a garantia que o anúncio em 💎 prende (devolvida no fim). O padrão é
    # não ter: sem saber da carteira, a Pedra não vai.
    free_diamonds: int = 0
    deposit: int = 1
    # def_id -> anúncios de outros jogadores na vitrine (lidos com a busca em "Menor preço").
    key_offers: Mapping[str, tuple[KeyOffer, ...]] = field(default_factory=dict)
    # O câmbio vem primeiro: ouro que as recompras esperando ainda não têm, e se o câmbio tem vaga
    # de compra sem ouro para ela.
    rebuy_shortfall: int = 0
    exchange_short: bool = False
    # Cérebro (F5): fração do preço da Pedra para o teto da chave (nunca acima de 0,818, o piso
    # garantido). O padrão é o de sempre; a regra fixa (sem Pedra em ouro) não usa a fração.
    ceiling_share: float = KEY_CEILING_SHARE
    # Chaves de Pedra na bolsa cujo id o protocolo ainda não confirmou (lidas pelo id conhecido de
    # `model.STONE_KEYS`): não são compradas, mas contam para as 200.
    keys_unconfirmed: int = 0
    # "Meus pedidos" foi lido nesta olhada: o que falta de cada pedido é o de agora. Sem a leitura
    # (e sem pedido na tela, logo depois de um reinício) o que falta vem do livro e pode contar de
    # novo chave já entregue: serve para não pedir a mais, não para encolher pedido.
    requests_fresh: bool = True

    @property
    def hungry(self) -> bool:
        return self.rebuy_shortfall > 0 or self.exchange_short


def keys_owned(s: Snapshot) -> int | None:
    """Chaves de Pedra na bolsa, as de id confirmado e as outras; None sem a mochila."""
    if s.keys is None:
        return None
    return sum(s.keys.get(d, 0) for d in s.key_names) + s.keys_unconfirmed


def keys_total(s: Snapshot) -> int | None:
    """O que conta para as 200: bolsa + o que falta chegar dos pedidos do robô."""
    owned = keys_owned(s)
    return None if owned is None else owned + sum(m.quantity for m in s.requests)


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
    # Moeda do anúncio de Pedra (04/12: sempre 💎); o resto é em ouro.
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
    stone_price: int | None
    key_ceiling: int | None
    # Preço e teto da regra fixa (sem Pedra em ouro de outro jogador na vitrine).
    fixed: bool = False


def stone_price(offers: Sequence[Offer] | None) -> int | None:
    """1 abaixo do menor anúncio em ouro de outro jogador que não esteja isolado bem abaixo dos
    outros (mais de 10% abaixo da mediana dos 5 mais baratos), nunca abaixo do piso."""
    if offers is None:
        return None
    units = sorted(o.unit for o in offers if o.unit > 0 and o.quantity > 0)
    if not units:
        return None
    reference = statistics.median(units[:STONE_REFERENCE_ROWS])
    valid = [u for u in units if u >= reference * (1 - STONE_OUTLIER_SHARE)]
    return max(STONE_FLOOR, min(valid) - 1)


def key_ceiling(price: int, share: float = KEY_CEILING_SHARE) -> int:
    """Teto da chave pelo piso garantido (1 Pedra por chave), com a taxa e 10% de margem. O
    cérebro só baixa a fração (o teto da trava continua 0,818)."""
    return math.floor(price * min(share, KEY_CEILING_SHARE))


def reference(s: Snapshot) -> tuple[int | None, int | None, bool]:
    """(preço da Pedra, teto da chave, regra fixa?) desta olhada. Pelo anúncio de Pedra em ouro de
    outro jogador; vitrine lida sem nenhum, a regra fixa do dono; busca que não voltou, nada."""
    price = stone_price(s.offers)
    if price is not None:
        return price, key_ceiling(price, s.ceiling_share), False
    if s.offers is not None:
        return FIXED_STONE_PRICE, FIXED_KEY_CEILING, True
    return None, None, False


def plan(s: Snapshot) -> Plan:
    actions: list[Action] = []
    notes: list[str] = []
    price, ceiling, fixed = reference(s)
    if fixed:
        notes.append(f"sem Pedra em ouro na vitrine: regra fixa (chave até "
                     f"{_br(FIXED_KEY_CEILING)})")  # fmt: skip

    # 1. Pedras da bolsa: a 1💎 cada, em lotes de 10 (dono, 04/12).
    if s.stones:
        lot = s.stones - s.stones % STONE_DIAMOND_LOT
        rest = s.stones - lot
        if lot and s.listing_headroom < 1:
            notes.append(f"{s.stones} pedras na bolsa e nenhuma vaga de anúncio")
        elif lot and s.free_diamonds < s.deposit:
            notes.append(f"{lot} pedras esperam {s.deposit}💎 livre na carteira (garantia do "
                         "anúncio)")  # fmt: skip
        elif lot:
            net = diamond_net(lot * STONE_DIAMOND_PRICE)
            actions.append(Action(Kind.SELL, STONE, STONE_NAME, lot, STONE_DIAMOND_PRICE,
                                  f"vender {lot} pedras a {STONE_DIAMOND_PRICE}💎 (rende {net}💎)",
                                  currency=DIAMOND))  # fmt: skip
        if rest:
            notes.append(f"{rest} pedras ficam na bolsa até juntar {STONE_DIAMOND_LOT} (a taxa "
                         f"em 💎 arredonda para cima: {rest} renderiam "
                         f"{diamond_net(rest * STONE_DIAMOND_PRICE)}💎)")  # fmt: skip

    # 2. Anúncio de Pedra do robô em ouro sai da vitrine (um por olhada): as pedras voltam pelo
    # correio e vão a 1💎. O em 💎 fica (1💎 é o menor preço, não há o que reprecificar).
    for mine in sorted(s.listings, key=lambda m: m.created_ms):
        if mine.currency == GOLD:
            actions.append(Action(Kind.DELIST, mine.def_id, mine.name, mine.quantity, mine.unit,
                                  f"a {_br(mine.unit)} em ouro; Pedra agora só a 1💎",
                                  ref=mine.ref))  # fmt: skip
            break

    # 3. Chaves.
    if ceiling is None:
        notes.append("chaves esperam a cotação da Pedra")
        return _done(actions, notes, price, None)
    leaving: set[int] = set()
    for mine in s.requests:
        if mine.unit > ceiling:
            actions.append(Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit,
                                  f"acima do teto ({_br(ceiling)})", ref=mine.ref))  # fmt: skip
            leaving.add(mine.ref)
    if s.hungry:
        # O câmbio vem primeiro: o pedido que mais segura ouro sai e nada de chave entra agora.
        why = ("ouro para a recompra que espera" if s.rebuy_shortfall > 0
               else "ouro para as compras do câmbio")  # fmt: skip
        holding = [m for m in s.requests if m.ref not in leaving]
        if holding:
            big = max(holding, key=lambda m: m.unit * m.quantity)
            actions.append(Action(Kind.UNREQUEST, big.def_id, big.name, big.quantity, big.unit,
                                  why, ref=big.ref))  # fmt: skip
        notes.append(f"chaves esperam: {why}")
        return _done(actions, notes, price, ceiling, fixed)
    # Pedido abaixo do teto sobe para o teto: um por olhada, com 1 h de pedido no book, passando de
    # 2% e com ouro para a diferença (sem ouro, o cancelamento sairia e o pedido novo não).
    raised = 0
    raising: int | None = None
    for mine in s.requests:
        if raised or mine.ref in leaving:
            continue
        if mine.unit >= ceiling * (1 - REQUEST_GAP_SHARE):
            continue
        if s.now - mine.created_ms / 1000 < REQUEST_MIN_AGE_S:
            continue
        extra = (ceiling - mine.unit) * mine.quantity
        if extra > s.gold_budget:
            continue
        reason = f"abaixo do teto ({_br(ceiling)})"
        actions.append(Action(Kind.UNREQUEST, mine.def_id, mine.name, mine.quantity, mine.unit,
                              reason, ref=mine.ref))  # fmt: skip
        actions.append(Action(Kind.REQUEST, mine.def_id, mine.name, mine.quantity, ceiling,
                              reason, after=mine.ref))  # fmt: skip
        raised, raising = extra, mine.ref
    if s.keys is None:
        notes.append("sem a mochila: não sei quantas chaves há")
        return _done(actions, notes, price, ceiling, fixed)
    owned = sum(s.keys.get(d, 0) for d in s.key_names) + s.keys_unconfirmed
    coming = sum(m.quantity for m in s.requests)
    deficit = KEY_TARGET - owned - coming
    budget = s.gold_budget + sum(m.unit * m.quantity for m in s.requests if m.ref in leaving)
    budget -= raised
    deficit += sum(m.quantity for m in s.requests if m.ref in leaving)
    if deficit < 0:
        # Bolsa + pedidos acima de 200: chave que chegou por fora do robô (caiu jogando, compra do
        # dono) com os pedidos abertos. Um pedido encolhe por olhada: o menor que cobre o excesso
        # volta com o que cabe; se nenhum cobre, o maior sai inteiro e o resto fica para a próxima.
        excess = -deficit
        staying = [m for m in s.requests if m.ref not in leaving and m.ref != raising]
        covering = [m for m in staying if m.quantity >= excess]
        victim = (min(covering, key=lambda m: (m.quantity, m.ref)) if covering
                  else max(staying, key=lambda m: (m.quantity, -m.ref), default=None))  # fmt: skip
        notes.append(f"chaves: {owned} na bolsa + {coming} pedidas passam de {KEY_TARGET}")
        if not s.requests_fresh:
            notes.append("chaves: sem a leitura dos meus pedidos, nenhum pedido encolhe agora")
        elif victim is not None:
            why = f"passou de {KEY_TARGET} chaves ({owned} na bolsa + {coming} pedidas)"
            actions.append(Action(Kind.UNREQUEST, victim.def_id, victim.name, victim.quantity,
                                  victim.unit, why, ref=victim.ref))  # fmt: skip
            keep = victim.quantity - excess
            freed = budget + victim.unit * victim.quantity
            if keep >= MIN_REQUEST and keep * ceiling <= freed:
                actions.append(Action(Kind.REQUEST, victim.def_id, victim.name, keep, ceiling,
                                      why, after=victim.ref))  # fmt: skip
        return _done(actions, notes, price, ceiling, fixed)
    # Chave anunciada na vitrine até o teto, da mais barata para a mais cara.
    offers = sorted(
        ((o, d) for d in s.key_names for o in s.key_offers.get(d, ()) if o.unit <= ceiling),
        key=lambda pair: pair[0].unit,
    )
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
        # Se a falta veio de um pedido nosso saindo, a compra só vale com ele cancelado.
        after = _leaving_for(s.requests, leaving, def_id)
        actions.append(Action(Kind.BUY, def_id, s.key_names[def_id], quantity, offer.unit,
                              f"anúncio de {offer.seller} abaixo do teto ({_br(ceiling)})",
                              ref=offer.ref, after=after, seller=offer.seller))  # fmt: skip
        deficit -= quantity
        budget -= quantity * offer.unit
    if deficit < MIN_REQUEST:
        return _done(actions, notes, price, ceiling, fixed)
    asked = {m.def_id for m in s.requests if m.ref not in leaving}
    # Todas no teto: a falta vai primeiro para a chave que temos menos na bolsa.
    candidates = sorted((s.keys.get(d, 0), d) for d in s.key_names if d not in asked)
    if not candidates:
        return _done(actions, notes, price, ceiling, fixed)
    headroom = s.order_headroom + sum(1 for m in s.requests if m.ref in leaving)
    share = math.ceil(deficit / len(candidates))
    poor = False
    for _, def_id in candidates:
        if headroom < 1 or deficit < MIN_REQUEST:
            break
        quantity = min(share, deficit, budget // ceiling if ceiling > 0 else 0)
        if quantity < MIN_REQUEST:
            poor = True
            continue
        actions.append(Action(Kind.REQUEST, def_id, s.key_names[def_id], quantity, ceiling,
                              f"faltam {deficit} chaves para {KEY_TARGET}",
                              after=_leaving_for(s.requests, leaving, def_id)))  # fmt: skip
        budget -= quantity * ceiling
        deficit -= quantity
        headroom -= 1
    if poor:
        notes.append("chaves: sem ouro sobrando para mais pedidos")
    return _done(actions, notes, price, ceiling, fixed)


def _leaving_for(requests: Sequence[Mine], leaving: set[int], def_id: str) -> int | None:
    """O pedido nosso desta chave que sai nesta olhada (a ação nova da chave depende dele)."""
    return next((m.ref for m in requests if m.def_id == def_id and m.ref in leaving), None)


def _done(
    actions: list[Action],
    notes: list[str],
    price: int | None,
    ceiling: int | None,
    fixed: bool = False,
) -> Plan:
    return Plan(tuple(actions), tuple(notes), price, ceiling, fixed)


@dataclass(frozen=True, slots=True)
class Refusal:
    action: Action
    code: str
    detail: str


def check(proposed: Plan, s: Snapshot) -> tuple[list[Action], list[Refusal]]:
    """Trava dos materiais, de novo e por conta própria (o plano pode vir de outro lugar):
    G4 chave só até o teto, total até 200 e dentro do ouro que sobra; G3 nada de chave com o câmbio
    precisando de ouro; G6 compra só anúncio de chave de Pedra que está na vitrine com esse preço e
    quantidade; Pedra só a 1💎, em lote de 10, até o que há na bolsa e com 1💎 livre para a
    garantia; G5 cancela só o que o robô criou; até 3 ações por olhada. O teto vem da mesma
    `reference` do plano (com a regra fixa)."""
    allowed: list[Action] = []
    refused: list[Refusal] = []
    _, ceiling, _ = reference(s)
    robot = {m.ref for m in s.listings} | {m.ref for m in s.requests}
    total = keys_total(s)
    budget = s.gold_budget
    room = MAX_ACTIONS
    listings, orders = s.listing_headroom, s.order_headroom
    canceled: set[int] = set()
    for action in proposed.actions:
        problem = _problem(action, s, ceiling, total, budget, room, robot, canceled,
                           listings, orders)  # fmt: skip
        if problem is not None:
            refused.append(Refusal(action, *problem))
            continue
        allowed.append(action)
        room -= 1
        if action.kind is Kind.SELL:
            listings -= 1
        elif action.kind in (Kind.REQUEST, Kind.BUY):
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


def _problem(
    action: Action, s: Snapshot, ceiling: int | None, total: int | None, budget: int,
    room: int, robot: set[int], canceled: set[int], listings: int, orders: int,
) -> tuple[str, str] | None:  # fmt: skip
    if room <= 0:
        return "G7", f"mais de {MAX_ACTIONS} ações de materiais por olhada"
    if action.kind in (Kind.DELIST, Kind.UNREQUEST):
        if action.ref not in robot:
            return "G5", "anúncio ou pedido que o robô não criou"
        return None
    if action.quantity <= 0 or action.unit <= 0:
        return "G9", "quantidade ou preço inválido"
    if action.kind in (Kind.BUY, Kind.REQUEST) and s.hungry:
        return "G3", "o câmbio vem primeiro (recompra ou compra sem ouro)"
    if action.kind is Kind.SELL:
        if action.def_id != STONE:
            return "G6", "o robô só anuncia Pedra de Encantamento"
        if action.currency != DIAMOND or action.unit != STONE_DIAMOND_PRICE:
            return "G4", f"Pedra só a {STONE_DIAMOND_PRICE}💎 (dono, 04/12)"
        if action.quantity % STONE_DIAMOND_LOT:
            return "G4", f"Pedra em 💎 só em lotes de {STONE_DIAMOND_LOT} (taxa arredondada)"
        if s.stones is None or action.quantity > s.stones:
            return "G4", "mais pedras do que há na bolsa"
        if s.free_diamonds < s.deposit:
            return "G3", "sem cristal livre para a garantia do anúncio"
        if listings < 1:
            return "G8", "sem vaga de anúncio"
        return None
    # pedido de chave ou compra de anúncio de chave
    if action.def_id not in s.key_names:
        return "G4", "chave fora das 4 de Pedra (ou com o id não confirmado)"
    if ceiling is None or action.unit > ceiling:
        return "G4", "chave acima do teto (pela Pedra ou pela regra fixa)"
    if action.kind is Kind.BUY:
        offer = next((o for o in s.key_offers.get(action.def_id, ()) if o.ref == action.ref), None)
        if offer is None or offer.unit != action.unit or action.quantity > offer.quantity:
            return "G6", "anúncio que não está na vitrine com esse preço e quantidade"
    if action.after is not None and action.after not in canceled:
        return "G5", "repostagem sem o cancelamento do pedido"
    if total is None or total + action.quantity > KEY_TARGET:
        return "G4", f"passaria de {KEY_TARGET} chaves"
    if action.gold > budget:
        return "G3", "sem ouro sobrando para o pedido"
    if action.kind is Kind.REQUEST and orders < 1:
        return "G8", "sem vaga de pedido de compra"
    return None


def _br(value: int) -> str:
    return f"{value:,}".replace(",", ".")
