"""O que o mercado lê do protocolo, já tipado. Conversões dos dicts do `json_format` (inteiros de 64
bits chegam como texto; campo zerado não vem).

Câmbio (laboratório de 29/11): a ordem é um anúncio `MARKET_KIND_EXCHANGE`.
- venda de 💎 (ask): `currency=GOLD`, `offer_currency=DIAMOND`; `quantity` = 💎 oferecidos,
  `total` = ouro pedido;
- compra de 💎 (bid): `currency=DIAMOND`, `offer_currency=GOLD`; `quantity` = ouro oferecido,
  `total` = 💎 pedidos.
Preço por 💎 = ouro ÷ 💎.

Desde 28/12 a contraparte pode levar só uma parte da ordem (o cliente `panel-DmN2fkT_.js` e o
`proto-gen-CVmShU0l.js` daquele dia): ela paga pela parte na hora, pelo correio, e o resto segue
anunciado pelo mesmo preço. `quantity` e `total` passam a ser o que RESTA; o que já saiu vem em
`sold_quantity` e `sold_total`, e o aviso (`MarketSold`) diz a parte e quanto ainda resta.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Any

EXCHANGE = "MARKET_KIND_EXCHANGE"
GOLD = "MARKET_CURRENCY_GOLD"
DIAMOND = "MARKET_CURRENCY_DIAMOND"
ACTIVE = "MARKET_STATUS_ACTIVE"
SOLD = "MARKET_STATUS_SOLD"
ORDER_OPEN = "MARKET_ORDER_STATUS_OPEN"

STONE = "pedra-encantamento"
STONE_NAME = "Pedra de Encantamento"
ITEM = "MARKET_KIND_ITEM"
# As 4 chaves que dão Pedra de Encantamento (tela de masmorras, 29/11). O id do Colosso ainda não
# apareceu em anúncio: casa pelo nome até aparecer.
STONE_KEYS: Mapping[str, str] = {
    "chave-ogro-tirano": "Chave do Ogro Tirano",
    "chave-matriarca-tumular": "Chave da Matriarca Tumular",
    "chave-minotauro-do-labirinto": "Chave do Minotauro do Labirinto",
    "chave-colosso-glacial": "Chave do Colosso Glacial",
}
TRACKED_MATERIALS = frozenset({STONE, *STONE_KEYS})
# A cadeia das insígnias (dono, 22/12: "a insignia do marechal é um material que tu junta 10, funde,
# e gera um nucleo do monarca"). Lida na Forja → Fundir → "Trocar insígnias" em 22/12, sem chance de
# falha nem custo em ouro: 10 Comandante = 1 Marechal, 10 Marechal = 1 Núcleo do Monarca, 2 Núcleos
# do Monarca = 1 Núcleo Absoluto. Só no Inventário do painel: a rotina que seguia os preços saiu em
# 29/12 (não havia margem que pagasse uma rotina; ver docs/mercado/plano.md).
CORE_ITEMS: Mapping[str, str] = {
    "insignia-comandante": "Insígnia de Comandante",
    "insignia-marechal": "Insígnia de Marechal",
    "nucleo-monarca": "Núcleo do Monarca",
    "nucleo-absoluto": "Núcleo Absoluto",
}


def as_int(value: Any) -> int:
    """Inteiro de um campo do json_format (texto para 64 bits, ausente = 0)."""
    if value is None or value == "":
        return 0
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    return int(str(value))


def as_str(value: Any) -> str:
    return "" if value is None else str(value)


class Side(StrEnum):
    """Lado da ordem de câmbio, do ponto de vista de quem anuncia."""

    ASK = "venda"  # vende 💎, quer ouro
    BID = "compra"  # oferece ouro, quer 💎


@dataclass(frozen=True, slots=True)
class Wallet:
    gold: int
    diamonds: int


@dataclass(frozen=True, slots=True)
class ExchangeOrder:
    id: int
    side: Side
    diamonds: int
    gold: int
    seller: str
    mine: bool
    status: str
    created_ms: int
    expires_ms: int
    closed_ms: int = 0

    @property
    def price(self) -> float:
        """Ouro por 💎 (exato; pode não ser inteiro)."""
        return self.gold / self.diamonds

    @property
    def active(self) -> bool:
        return self.status == ACTIVE


def exchange_order(raw: Mapping[str, Any]) -> ExchangeOrder | None:
    if raw.get("kind") != EXCHANGE:
        return None
    quantity, total = as_int(raw.get("quantity")), as_int(raw.get("total"))
    if raw.get("currency") == GOLD:
        side, diamonds, gold = Side.ASK, quantity, total
    elif raw.get("currency") == DIAMOND:
        side, diamonds, gold = Side.BID, total, quantity
    else:
        return None
    if diamonds <= 0 or gold <= 0:
        return None
    return ExchangeOrder(
        id=as_int(raw.get("id")),
        side=side,
        diamonds=diamonds,
        gold=gold,
        seller=as_str(raw.get("seller_name")),
        mine=bool(raw.get("mine")),
        status=as_str(raw.get("status")),
        created_ms=as_int(raw.get("created_at_ms")),
        expires_ms=as_int(raw.get("expires_at_ms")),
        closed_ms=as_int(raw.get("closed_at_ms")),
    )


@dataclass(frozen=True, slots=True)
class Listing:
    """Anúncio da conta (item ou câmbio), como vem em "Minhas vendas"."""

    id: int
    kind: str
    status: str
    name: str
    def_id: str
    currency: str
    unit_price: int
    quantity: int
    total: int
    created_ms: int
    expires_ms: int
    closed_ms: int
    deposit: int
    seller: str = ""
    # Só no anúncio vendido da própria conta ("Minhas vendas"); o Histórico público vem sem nomes.
    buyer: str = ""
    offer_only: bool = False
    mine: bool = False
    # O que já saiu, na unidade de `quantity` e na de `total` (28/12).
    sold_quantity: int = 0
    sold_total: int = 0

    @property
    def active(self) -> bool:
        return self.status == ACTIVE

    @property
    def whole(self) -> tuple[int, int]:
        """(quantidade, total) do anúncio inteiro. No vendido até o fim, o próprio cliente do jogo
        mostra só o que saiu: `quantity` ali não é o tamanho dele."""
        if self.status == SOLD and self.sold_quantity:
            return self.sold_quantity, self.sold_total
        return self.quantity + self.sold_quantity, self.total + self.sold_total


def listing(raw: Mapping[str, Any]) -> Listing:
    return Listing(
        id=as_int(raw.get("id")),
        kind=as_str(raw.get("kind")),
        status=as_str(raw.get("status")),
        name=as_str(raw.get("name")),
        def_id=as_str(raw.get("def_id")),
        currency=as_str(raw.get("currency")),
        unit_price=as_int(raw.get("unit_price")),
        quantity=as_int(raw.get("quantity")),
        total=as_int(raw.get("total")),
        created_ms=as_int(raw.get("created_at_ms")),
        expires_ms=as_int(raw.get("expires_at_ms")),
        closed_ms=as_int(raw.get("closed_at_ms")),
        deposit=as_int(raw.get("deposit")),
        seller=as_str(raw.get("seller_name")),
        buyer=as_str(raw.get("buyer_name")),
        offer_only=bool(raw.get("offer_only")),
        mine=bool(raw.get("mine")),
        sold_quantity=as_int(raw.get("sold_quantity")),
        sold_total=as_int(raw.get("sold_total")),
    )


@dataclass(frozen=True, slots=True)
class BuyOrder:
    """Pedido de compra (de item, pago em ouro)."""

    id: int
    status: str
    def_id: str
    name: str
    currency: str
    unit_price: int
    quantity: int
    remaining: int
    buyer: str
    mine: bool
    created_ms: int
    expires_ms: int
    closed_ms: int

    @property
    def open(self) -> bool:
        return self.status == ORDER_OPEN


def buy_order(raw: Mapping[str, Any]) -> BuyOrder:
    return BuyOrder(
        id=as_int(raw.get("id")),
        status=as_str(raw.get("status")),
        def_id=as_str(raw.get("def_id")),
        name=as_str(raw.get("name")),
        currency=as_str(raw.get("currency")),
        unit_price=as_int(raw.get("unit_price")),
        quantity=as_int(raw.get("quantity")),
        remaining=as_int(raw.get("remaining")),
        buyer=as_str(raw.get("buyer_name")),
        mine=bool(raw.get("mine")),
        created_ms=as_int(raw.get("created_at_ms")),
        expires_ms=as_int(raw.get("expires_at_ms")),
        closed_ms=as_int(raw.get("closed_at_ms")),
    )


@dataclass(frozen=True, slots=True)
class Sale:
    """Uma venda do mercado inteiro (`MarketSale`, aba Histórico: as últimas 100). `seller` é quem
    anunciou e `buyer` quem levou, mas o jogo manda os dois vazios no Histórico público (visto ao
    vivo em 08/12, 100 de 100); quem levou a nossa vem no anúncio de "Minhas vendas". No câmbio os
    campos seguem o anúncio (como o fill do livro: na compra de 💎, `quantity` é o ouro e `total`
    os 💎); o estudo guarda crus e deriva depois."""

    id: int
    listing_id: int
    kind: str
    def_id: str
    currency: str
    quantity: int
    unit_price: int
    total: int
    fee: int
    net: int
    sold_at_ms: int
    seller: str
    buyer: str
    buy_order_id: int


def sale(raw: Mapping[str, Any]) -> Sale:
    return Sale(
        id=as_int(raw.get("id")),
        listing_id=as_int(raw.get("listing_id")),
        kind=as_str(raw.get("kind")),
        def_id=as_str(raw.get("def_id")),
        currency=as_str(raw.get("currency")),
        quantity=as_int(raw.get("quantity")),
        unit_price=as_int(raw.get("unit_price")),
        total=as_int(raw.get("total")),
        fee=as_int(raw.get("fee")),
        net=as_int(raw.get("net")),
        sold_at_ms=as_int(raw.get("sold_at_ms")),
        seller=as_str(raw.get("seller_name")),
        buyer=as_str(raw.get("buyer_name")),
        buy_order_id=as_int(raw.get("buy_order_id")),
    )


@dataclass(frozen=True, slots=True)
class MarketConfig:
    order_limit: int
    listing_limit: int
    vip_listing_limit: int
    diamond_deposit: int
    sale_fee: float
    exchange_gold_min: int
    exchange_gold_max: int
    exchange_diamond_min: int
    exchange_diamond_max: int


def market_config(raw: Mapping[str, Any]) -> MarketConfig:
    return MarketConfig(
        order_limit=as_int(raw.get("order_limit")),
        listing_limit=as_int(raw.get("listing_limit")),
        vip_listing_limit=as_int(raw.get("vip_listing_limit")),
        diamond_deposit=as_int(raw.get("diamond_deposit")),
        sale_fee=float(raw.get("sale_fee") or 0.0),
        exchange_gold_min=as_int(raw.get("exchange_gold_min")),
        exchange_gold_max=as_int(raw.get("exchange_gold_max")),
        exchange_diamond_min=as_int(raw.get("exchange_diamond_min")),
        exchange_diamond_max=as_int(raw.get("exchange_diamond_max")),
    )


# --- eventos (o que o servidor empurra ou confirma) --------------------------------------------


@dataclass(frozen=True, slots=True)
class Sold:
    """Um anúncio da conta foi comprado, inteiro ou em parte (`MarketSold`). `remaining` é o que
    ainda está à venda, na unidade de `quantity`; 0 = acabou."""

    listing_id: int
    kind: str
    def_id: str
    name: str
    quantity: int
    currency: str
    total: int
    fee: int
    net: int
    deposit: int
    remaining: int = 0


@dataclass(frozen=True, slots=True)
class Bought:
    """A conta comprou um anúncio da vitrine (`MarketBought`): `listing_id` é o anúncio do vendedor,
    `remaining` o que ficou nele."""

    listing_id: int
    quantity: int
    total: int
    remaining: int
    to_mail: bool


@dataclass(frozen=True, slots=True)
class BuyOrderFilled:
    """Um pedido de compra da conta recebeu itens (`MarketOrderUpdate`)."""

    order: BuyOrder
    quantity: int
    total: int
    refunded: int


@dataclass(frozen=True, slots=True)
class ListingCreated:
    order: Listing


@dataclass(frozen=True, slots=True)
class ListingCanceled:
    listing_id: int
    to_mail: bool


@dataclass(frozen=True, slots=True)
class BuyOrderCreated:
    order: BuyOrder


@dataclass(frozen=True, slots=True)
class BuyOrderCanceled:
    order: BuyOrder
    refunded: int


@dataclass(frozen=True, slots=True)
class MailArrived:
    kind: str
    subject_key: str
    gold: int
    diamonds: int
    unclaimed: int


MarketEvent = (
    Sold
    | Bought
    | BuyOrderFilled
    | ListingCreated
    | ListingCanceled
    | BuyOrderCreated
    | BuyOrderCanceled
    | MailArrived
)
