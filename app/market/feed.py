"""Estado do mercado montado a partir dos quadros do WebSocket do jogo (passivo: nada é enviado).

O `GameDriver` entrega cada quadro binário recebido (`on_frame`) e o texto do bundle do esquema
(`load_bundle`). Tudo roda no laço do asyncio, na thread do Playwright: sem lock.

Custo: o jogo manda milhares de quadros por minuto (mundo, entidades). O envelope é aberto e só as
mensagens dos campos de `WANTED` são decodificadas; o resto passa direto.
"""

from __future__ import annotations

import logging
import time
from collections import deque
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field, replace
from typing import Any

from google.protobuf.message import DecodeError

from app.market import currencies, model
from app.market.model import (
    BuyOrder,
    ExchangeOrder,
    Listing,
    MarketConfig,
    MarketEvent,
    Wallet,
)
from app.market.proto import Schema, SchemaError
from app.market.wire import WireError, envelope_field, unwrap

logger = logging.getLogger(__name__)

# Campos do ServerMessage que interessam (lab/envelope-campos.txt).
CHARACTER_STATE = 8
CHARACTER_PATCH = 9
INVENTORY_DELTA = 60
MAIL_RESPONSE = 200
MAIL_PUSH = 201
MARKET_RESPONSE = 210
MARKET_PUSH = 211
WANTED = frozenset(
    {CHARACTER_STATE, CHARACTER_PATCH, INVENTORY_DELTA, MAIL_RESPONSE, MAIL_PUSH, MARKET_RESPONSE,
     MARKET_PUSH}
)  # fmt: skip
MAX_EVENTS = 500
MAX_HISTORY = 100
# Mensagens de interesse que chegam antes do esquema (o estado do personagem vem logo no login e
# pode chegar antes de o bundle terminar de ser lido): guardadas e reprocessadas quando ele chega.
MAX_PENDING = 200


@dataclass
class FeedStats:
    frames: int = 0
    messages: int = 0
    decoded: int = 0
    wire_errors: int = 0
    decode_errors: int = 0
    last_error: str = ""


@dataclass
class MarketView:
    """O último retrato de cada coisa, com a hora (epoch, s) em que chegou."""

    hunter: str | None = None  # nome do caçador, do próprio jogo (identity.name)
    wallet: Wallet | None = None
    wallet_at: float = 0.0
    materials: dict[str, int] = field(default_factory=dict)
    materials_at: float = 0.0
    # Itens que mudaram na mochila depois do último resumo do jogo: o total deles ainda vem.
    unsure: set[str] = field(default_factory=set)
    book: tuple[ExchangeOrder, ...] = ()
    book_at: float = 0.0
    book_truncated: bool = False
    mine: tuple[Listing, ...] = ()
    mine_at: float = 0.0
    listing_active: int = 0
    listing_limit: int = 0
    my_orders: tuple[BuyOrder, ...] = ()
    my_orders_at: float = 0.0
    config: MarketConfig | None = None
    config_at: float = 0.0
    mail_unclaimed: int | None = None
    # O correio pelo que o jogo manda (29/12): quando chegou a última lista, quantas cartas ainda
    # por recolher trazem ouro, 💎, item ou sombra (None = a lista mudou e a nova não chegou) e
    # quantas vezes o "Reivindicar" trouxe alguma dessas coisas.
    mail_at: float = 0.0
    mail_left: int | None = None
    mail_gains: int = 0
    history: tuple[Mapping[str, Any], ...] = ()
    history_at: float = 0.0
    # Última busca da vitrine (MarketPage) e dos pedidos abertos (MarketOrderPage): a tela só
    # dispara a busca; o que vem é lido aqui (materiais, 30/11).
    page: tuple[Listing, ...] = ()
    page_at: float = 0.0
    page_total: int = 0  # anúncios que a busca achou (a página traz até `page_size`)
    order_page: tuple[BuyOrder, ...] = ()
    order_page_at: float = 0.0
    order_page_total: int = 0  # pedidos que a busca achou (a página traz até 24)


class MarketFeed:
    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self._clock = clock
        self.schema: Schema | None = None
        self.schema_error = ""
        self.view = MarketView()
        self.stats = FeedStats()
        self._events: deque[tuple[float, MarketEvent]] = deque(maxlen=MAX_EVENTS)
        self._piles: dict[int, tuple[str, int]] = {}  # uid -> (item, quantas) dito pelas entregas
        self._summary: dict[str, int] = {}  # o total de cada item no último resumo do jogo
        self._pending: deque[bytes] = deque(maxlen=MAX_PENDING)

    # --- entrada ---------------------------------------------------------------------------------

    def load_bundle(self, js: str) -> bool:
        """Esquema a partir do bundle `proto-gen-*.js` que a página baixou."""
        try:
            schema = Schema.from_bundle(js)
        except (SchemaError, TypeError, ValueError) as exc:
            self.schema_error = f"{type(exc).__name__}: {str(exc)[:200]}"
            logger.warning("market schema unreadable: %s", self.schema_error)
            return False
        if self.schema is None or self.schema.version != schema.version:
            logger.info("market schema %s (%s files)", schema.version, schema.files)
        self.schema = schema
        self.schema_error = ""
        pending, self._pending = list(self._pending), deque(maxlen=MAX_PENDING)
        for message in pending:
            self._decode(schema, message)
        return True

    def on_frame(self, payload: bytes) -> None:
        """Quadro binário recebido do servidor. Nunca sobe exceção: roda no evento do Playwright."""
        self.stats.frames += 1
        try:
            messages = unwrap(payload)
        except WireError as exc:
            self._error("wire", exc)
            return
        for message in messages:
            self.stats.messages += 1
            if envelope_field(message) not in WANTED:
                continue
            schema = self.schema
            if schema is None:
                self._pending.append(message)
                continue
            self._decode(schema, message)

    def _decode(self, schema: Schema, message: bytes) -> None:
        try:
            decoded = schema.decode_server(message)
        except DecodeError as exc:
            self._error("decode", exc)
            return
        self.stats.decoded += 1
        try:
            self.apply(decoded)
        except (KeyError, TypeError, ValueError) as exc:
            self._error("decode", exc)

    def drain_events(self) -> list[tuple[float, MarketEvent]]:
        events = list(self._events)
        self._events.clear()
        return events

    # --- mensagens -------------------------------------------------------------------------------

    def apply(self, msg: Mapping[str, Any]) -> None:
        now = self._clock()
        for key in ("character_state", "character_patch"):
            if key in msg:
                part = msg[key]
                self._identity(part.get("identity"))
                self._wallet(part.get("wallet"), now)
                self._materials(part.get("inventory"), now)
        if "inventory_delta" in msg:
            self._inventory_delta(msg["inventory_delta"], now)
        if "market_response" in msg:
            self._market_response(msg["market_response"], now)
        if "market_push" in msg:
            self._market_push(msg["market_push"], now)
        if "mail_push" in msg:
            self._mail_push(msg["mail_push"], now)
        if "mail_response" in msg:
            self._mail_response(msg["mail_response"], now)

    def _identity(self, raw: Any) -> None:
        if isinstance(raw, Mapping) and raw.get("name"):
            self.view.hunter = model.as_str(raw["name"])

    def _wallet(self, raw: Any, now: float) -> None:
        if not isinstance(raw, Mapping):
            return
        self.view.wallet = Wallet(
            gold=model.as_int(raw.get("gold")), diamonds=model.as_int(raw.get("diamonds"))
        )
        self.view.wallet_at = now

    def _materials(self, raw: Any, now: float) -> None:
        if not isinstance(raw, Mapping) or "materials" not in raw:
            return
        fresh: dict[str, int] = {}
        for m in raw["materials"]:
            if isinstance(m, Mapping):  # o cliente do jogo também soma as linhas do mesmo item
                def_id = model.as_str(m.get("def_id"))
                fresh[def_id] = fresh.get(def_id, 0) + model.as_int(m.get("qty"))
        before, self._summary = self._summary, dict(fresh)
        self.view.unsure.clear()
        # Itens só do painel de moedas (08/12) que o resumo não traz: as pedras da mina vão para a
        # mochila e podem só chegar pela entrega. O último valor fica até o jogo mandar outro; o que
        # o resumo anterior trazia e este não traz acabou.
        for def_id in currencies.PANEL_ONLY:
            if def_id not in fresh and def_id in self.view.materials:
                fresh[def_id] = 0 if def_id in before else self.view.materials[def_id]
        self.view.materials = fresh
        self.view.materials_at = now

    def _inventory_delta(self, raw: Mapping[str, Any], now: float) -> None:
        changed = False
        moved: set[str] = set()
        for item in [*raw.get("added", []), *raw.get("updated", [])]:
            def_id = model.as_str(item.get("def_id"))
            # Toda chave (o id da chave do Colosso e do Minotauro na bolsa ainda não foi visto) e
            # os itens do painel de moedas.
            if (
                def_id in model.TRACKED_MATERIALS
                or def_id in currencies.PANEL_ONLY
                or def_id.startswith("chave-")
            ):
                self._piles[model.as_int(item.get("uid"))] = (def_id, model.as_int(item.get("qty")))
                moved.add(def_id)
        for uid in raw.get("removed", []):
            gone = self._piles.pop(model.as_int(uid), None)
            if gone is not None:
                moved.add(gone[0])
        for def_id in moved:
            # A entrega fala de uma pilha, e o item pode estar em mais de uma (30/12: 226 pedras em
            # duas). O total de um item que o resumo cita é o do resumo, que o jogo manda a cada
            # mudança (é dele que saem os contadores da tela); até ele chegar, a conta é incerta.
            known = sum(qty for item, qty in self._piles.values() if item == def_id)
            if def_id not in self._summary:
                self.view.materials[def_id] = known
                changed = True
            elif known == self._summary[def_id]:
                self.view.unsure.discard(def_id)
            else:
                self.view.unsure.add(def_id)
        if changed:
            self.view.materials_at = now

    def _market_response(self, raw: Mapping[str, Any], now: float) -> None:
        v = self.view
        if "exchange_book" in raw:
            book = raw["exchange_book"]
            v.book = tuple(_orders(book.get("listings", [])))
            v.book_truncated = bool(book.get("truncated"))
            v.book_at = now
        if "mine" in raw:
            mine = raw["mine"]
            v.mine = tuple(model.listing(x) for x in mine.get("listings", []))
            v.listing_active = model.as_int(mine.get("active"))
            v.listing_limit = model.as_int(mine.get("limit"))
            v.mine_at = now
        if "my_orders" in raw:
            v.my_orders = tuple(model.buy_order(x) for x in raw["my_orders"].get("orders", []))
            v.my_orders_at = now
        if "config" in raw:
            v.config = model.market_config(raw["config"])
            v.config_at = now
        if "history" in raw:
            v.history = tuple(raw["history"].get("sales", [])[:MAX_HISTORY])
            v.history_at = now
        if "page" in raw:
            v.page = tuple(model.listing(x) for x in raw["page"].get("listings", []))
            v.page_total = model.as_int(raw["page"].get("total")) or len(v.page)
            v.page_at = now
        if "bought" in raw:
            b = raw["bought"]
            self._push(
                now,
                model.Bought(
                    listing_id=model.as_int(b.get("id")),
                    quantity=model.as_int(b.get("quantity")),
                    total=model.as_int(b.get("total")),
                    remaining=model.as_int(b.get("remaining")),
                    to_mail=bool(b.get("to_mail")),
                ),
            )
        if "order_page" in raw:
            v.order_page = tuple(model.buy_order(x) for x in raw["order_page"].get("orders", []))
            v.order_page_total = model.as_int(raw["order_page"].get("total")) or len(v.order_page)
            v.order_page_at = now
        if "created" in raw and "listing" in raw["created"]:
            self._push(now, model.ListingCreated(model.listing(raw["created"]["listing"])))
        if "canceled" in raw:
            canceled = raw["canceled"]
            self._push(
                now,
                model.ListingCanceled(
                    model.as_int(canceled.get("id")), bool(canceled.get("to_mail"))
                ),
            )
        if "order_created" in raw and "order" in raw["order_created"]:
            created = model.buy_order(raw["order_created"]["order"])
            # O pedido novo entra em "Meus pedidos" já na tela (a leitura é a cada 30 min), para a
            # entrega seguinte achar onde atualizar o que falta.
            if all(x.id != created.id for x in v.my_orders):
                v.my_orders = (*v.my_orders, created)
            self._push(now, model.BuyOrderCreated(created))
        if "order_canceled" in raw and "order" in raw["order_canceled"]:
            oc = raw["order_canceled"]
            self._push(
                now,
                model.BuyOrderCanceled(
                    model.buy_order(oc["order"]), model.as_int(oc.get("refunded"))
                ),
            )

    def _market_push(self, raw: Mapping[str, Any], now: float) -> None:
        if "sold" in raw:
            s = raw["sold"]
            self._push(
                now,
                model.Sold(
                    listing_id=model.as_int(s.get("listing_id")),
                    kind=model.as_str(s.get("kind")),
                    def_id=model.as_str(s.get("def_id")),
                    name=model.as_str(s.get("name")),
                    quantity=model.as_int(s.get("quantity")),
                    currency=model.as_str(s.get("currency")),
                    total=model.as_int(s.get("total")),
                    fee=model.as_int(s.get("fee")),
                    net=model.as_int(s.get("net")),
                    deposit=model.as_int(s.get("deposit")),
                    remaining=model.as_int(s.get("remaining")),
                ),
            )
        if "order" in raw and "order" in raw["order"]:
            o = raw["order"]
            order = model.buy_order(o["order"])
            # "Meus pedidos" só é lido a cada 30 min: a entrega atualiza o que falta do pedido já
            # na tela (revisão de 30/11: a carteira contava o ouro do pedido inteiro até fechar).
            # Só o "falta": o push pode vir sem nome e sem status.
            v = self.view
            if any(x.id == order.id for x in v.my_orders):
                v.my_orders = tuple(
                    replace(x, remaining=order.remaining) if x.id == order.id else x
                    for x in v.my_orders
                )
            self._push(
                now,
                model.BuyOrderFilled(
                    order=order,
                    quantity=model.as_int(o.get("quantity")),
                    total=model.as_int(o.get("total")),
                    refunded=model.as_int(o.get("refunded")),
                ),
            )

    def _mail_response(self, raw: Mapping[str, Any], now: float) -> None:
        v = self.view
        if isinstance(page := raw.get("page"), Mapping):
            waiting = [
                e for e in page.get("entries", []) if not model.as_int(e.get("claimed_at_ms"))
            ]
            total = max(model.as_int(page.get("unclaimed")), len(waiting))
            v.mail_unclaimed = total
            # A carta fora desta página conta como tendo algo: não dá para saber.
            v.mail_left = sum(_has_goods(e) for e in waiting) + total - len(waiting)
            v.mail_at = now
        if isinstance(got := raw.get("claimed"), Mapping):
            v.mail_unclaimed = model.as_int(got.get("unclaimed"))
            v.mail_left = None if v.mail_unclaimed else 0
            v.mail_gains += _has_goods(got)

    def _mail_push(self, raw: Mapping[str, Any], now: float) -> None:
        if "count" in raw:
            self.view.mail_unclaimed = model.as_int(raw["count"].get("unclaimed"))
        if "arrived" in raw:
            a = raw["arrived"]
            unclaimed = model.as_int(a.get("unclaimed"))
            self.view.mail_unclaimed = unclaimed
            self._push(
                now,
                model.MailArrived(
                    kind=model.as_str(a.get("kind")),
                    subject_key=model.as_str(a.get("subject_key")),
                    gold=model.as_int(a.get("gold")),
                    diamonds=model.as_int(a.get("diamonds")),
                    unclaimed=unclaimed,
                ),
            )

    def _push(self, now: float, event: MarketEvent) -> None:
        self._events.append((now, event))

    def _error(self, kind: str, exc: Exception) -> None:
        if kind == "wire":
            self.stats.wire_errors += 1
        else:
            self.stats.decode_errors += 1
        self.stats.last_error = f"{kind}: {type(exc).__name__}"


def _orders(raw: Iterable[Mapping[str, Any]]) -> Iterable[ExchangeOrder]:
    for item in raw:
        order = model.exchange_order(item)
        if order is not None:
            yield order


def _has_goods(raw: Mapping[str, Any]) -> bool:
    """A carta (ou o resultado de recolher) traz ouro, 💎, item ou sombra? A que só traz Bless, VIP
    ou booster não é do mercado, e o jogo segura a Bless igual à que já está ativa."""
    for key in ("gold", "diamonds", "items", "shadows"):
        value = raw.get(key)
        if bool(value) if isinstance(value, list) else model.as_int(value) > 0:
            return True
    return False
