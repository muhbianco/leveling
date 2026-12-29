"""Estudo do mercado (dono, 08/12: "cria uma estrutura pra gente conseguir estudar o mercado ...
começar a encher ordem de player sempre que valer a pena, ao invés de só criar ordem").

Só coleta: nada aqui age no jogo. A ideia a testar com os dados de uma semana é a de tomar a ordem
do outro (o botão "Trocar") quando ela foge do mercado: o lance solto bem acima do resto (o
paradox69 a 800.000 com o resto a 710.201 em 08/12) a gente enche vendendo cristal, em vez de
cobrir; a venda solta bem abaixo, a gente compra. Para decidir isso é preciso saber quanto essas
ordens aparecem, quanto duram, de quem são, se somem enchidas ou trocadas, e quanto daria.

Arquivo próprio, `slots/<n>/study.db`, fora do `market.db`: o livro do trading não muda, o
rollback de imagem continua livre e o arquivo pode ser apagado sem perda nenhuma. Tabelas:
- `book_reads`: um resumo do câmbio a cada olhada (topos, níveis de verdade, volume, ordens novas e
  sumidas). A cobertura por hora sai daqui (olhada a cada 2 a 15 min com o mercado ligado; nada
  com ele desligado ou pausado pelas masmorras);
- `book_orders`: cada ordem vista no câmbio, da 1ª à última vez, o nível de verdade do lado dela
  quando apareceu e quando sumiu antes de vencer;
- `tape`: as vendas do mercado inteiro (aba Histórico). O jogo manda vendedor e comprador vazios
  (08/12, ao vivo), mas o `listing_id` é o id da ordem: ordem sumida com venda aqui foi enchida;
  sem venda, foi cancelada ou trocada. O volume do câmbio inteiro também sai daqui;
- `tape_reads`: cada leitura do histórico, para saber se 100 vendas bastam entre uma e outra;
- `our_fills`: as nossas ordens de câmbio vendidas até o fim, com quem levou (o anúncio vendido de
  "Minhas vendas" traz o comprador; a que vendeu só em parte aparece na `tape`). É daqui que sai a
  isca: quem soltou uma ordem e depois encheu a nossa;
- `item_reads` e `item_orders` (dono, 22/12: "nossa missao é pescar insignias baratas no mercado pra
  gerar nucleos e vender nucleos"; "avalie tanto a vitrine como tbm os pedidos de compras"): a cada
  30 min, os anúncios da vitrine e os pedidos de compra abertos da cadeia das insígnias
  (`model.CORE_ITEMS`), em ouro e em 💎, da 1ª à última vez vistos. Com a `tape` (o `listing_id` do
  anúncio e o `buy_order_id` do pedido) dá para dizer o que vendeu, em quanto tempo e a que preço.
  O relatório é o `core_report.py`.

Métodos síncronos (o runner chama com `asyncio.to_thread`), uma conexão com lock, como o livro.
"""

from __future__ import annotations

import os
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

from app.market import engine
from app.market.ledger import SalePart
from app.market.model import (
    EXCHANGE,
    GOLD,
    ITEM,
    SOLD,
    ExchangeOrder,
    Listing,
    Sale,
    Side,
    exchange_order,
)

KEEP_S = 60 * 86_400
# Vendas de item lidas de uma vez para o preço de referência (7 dias de Pedra e chaves: ~700).
TRADES_LIMIT = 5000
# A aba Histórico traz as últimas 100 vendas. Leitura cheia cuja venda mais velha é mais nova que a
# última já guardada = pode ter vendas perdidas no meio (`tape_reads.gap`).
TAPE_PAGE = 100

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS book_reads (
    at REAL PRIMARY KEY,
    truncated INTEGER NOT NULL,
    bids INTEGER NOT NULL,
    asks INTEGER NOT NULL,
    bid_diamonds INTEGER NOT NULL,
    ask_diamonds INTEGER NOT NULL,
    best_bid INTEGER,
    best_ask INTEGER,
    real_bid INTEGER,
    real_ask INTEGER,
    new_orders INTEGER NOT NULL,
    gone_orders INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS book_orders (
    id INTEGER PRIMARY KEY,
    side TEXT NOT NULL CHECK (side IN ('compra', 'venda')),
    seller TEXT NOT NULL,
    diamonds INTEGER NOT NULL,
    gold INTEGER NOT NULL,
    mine INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    expires_ms INTEGER NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    gone_at REAL,
    first_level INTEGER,
    first_other INTEGER
);
CREATE INDEX IF NOT EXISTS book_orders_last_seen ON book_orders (last_seen);
CREATE INDEX IF NOT EXISTS book_orders_gone ON book_orders (gone_at);
CREATE TABLE IF NOT EXISTS tape (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    def_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price INTEGER NOT NULL,
    total INTEGER NOT NULL,
    fee INTEGER NOT NULL,
    net INTEGER NOT NULL,
    sold_at_ms INTEGER NOT NULL,
    seller TEXT NOT NULL,
    buyer TEXT NOT NULL,
    buy_order_id INTEGER NOT NULL,
    seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tape_sold ON tape (sold_at_ms);
CREATE INDEX IF NOT EXISTS tape_listing ON tape (listing_id);
CREATE TABLE IF NOT EXISTS tape_reads (
    at REAL PRIMARY KEY,
    sales INTEGER NOT NULL,
    new INTEGER NOT NULL,
    oldest_ms INTEGER,
    newest_ms INTEGER,
    gap INTEGER NOT NULL
);
CREATE TABLE IF NOT EXISTS our_fills (
    listing_id INTEGER PRIMARY KEY,
    side TEXT NOT NULL CHECK (side IN ('compra', 'venda')),
    diamonds INTEGER NOT NULL,
    gold INTEGER NOT NULL,
    buyer TEXT NOT NULL,
    closed_ms INTEGER NOT NULL,
    seen_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS our_fills_closed ON our_fills (closed_ms);
CREATE TABLE IF NOT EXISTS item_reads (
    at REAL NOT NULL,
    place TEXT NOT NULL CHECK (place IN ('vitrine', 'pedido')),
    def_id TEXT NOT NULL,
    orders INTEGER NOT NULL,
    units INTEGER NOT NULL,
    truncated INTEGER NOT NULL,
    PRIMARY KEY (at, place, def_id)
);
CREATE TABLE IF NOT EXISTS item_orders (
    place TEXT NOT NULL CHECK (place IN ('vitrine', 'pedido')),
    id INTEGER NOT NULL,
    def_id TEXT NOT NULL,
    currency TEXT NOT NULL,
    unit_price INTEGER NOT NULL,
    first_quantity INTEGER NOT NULL,
    quantity INTEGER NOT NULL,
    player TEXT NOT NULL,
    mine INTEGER NOT NULL,
    created_ms INTEGER NOT NULL,
    expires_ms INTEGER NOT NULL,
    first_seen REAL NOT NULL,
    last_seen REAL NOT NULL,
    gone_at REAL,
    PRIMARY KEY (place, id)
);
CREATE INDEX IF NOT EXISTS item_orders_item ON item_orders (def_id, last_seen);
"""

VITRINE = "vitrine"
REQUEST = "pedido"


def real_level(
    orders: Sequence[ExchangeOrder],
    side: Side,
    jump: float = engine.BID_JUMP,
    depth: int = engine.BID_TIER_THIN,
) -> float | None:
    """O preço do primeiro nível com companhia de `side` entre os rivais (o salto de 08/12, dos
    dois lados): na compra, o lance mais alto com mais de `depth`💎 entre ele e `jump` abaixo; na
    venda, o espelho (a venda mais baixa com mais de `depth`💎 até `jump` acima). None: nenhum
    (book ralo). Na compra é o mesmo nível que o motor usa, sem a linha da isca."""
    own = [o for o in orders if o.side is side and o.active and not o.mine]
    for price in sorted({o.price for o in own}, reverse=side is Side.BID):
        low, high = (price * (1 - jump), price) if side is Side.BID else (price, price * (1 + jump))
        if sum(o.diamonds for o in own if low <= o.price <= high) > depth:
            return price
    return None


def _top(orders: Sequence[ExchangeOrder], side: Side) -> float | None:
    prices = [o.price for o in orders if o.side is side and o.active and not o.mine]
    if not prices:
        return None
    return max(prices) if side is Side.BID else min(prices)


def _int(value: float | None) -> int | None:
    return None if value is None else round(value)


@dataclass(frozen=True, slots=True)
class ItemOrder:
    """Um anúncio da vitrine ou um pedido de compra aberto, para o estudo das insígnias."""

    id: int
    currency: str
    unit_price: int
    quantity: int  # o que resta à venda, ou o que falta chegar do pedido
    player: str
    mine: bool
    created_ms: int
    expires_ms: int


@dataclass(frozen=True, slots=True)
class BookRead:
    at: float
    new_orders: int
    gone_orders: int


@dataclass(frozen=True, slots=True)
class TapeRead:
    at: float
    sales: int
    new: int
    gap: bool


class MarketStudy:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        self._lock = threading.RLock()

    @classmethod
    def open(cls, path: Path) -> MarketStudy:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            # Arquivo 600 antes do SQLite abrir, como o market.db (WAL e SHM herdam).
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        conn = sqlite3.connect(path, timeout=10.0, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.executescript(DDL)
        return cls(conn)

    def close(self) -> None:
        self._conn.close()

    @contextmanager
    def _tx(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            self._conn.execute("BEGIN IMMEDIATE")
            try:
                yield self._conn
            except BaseException:
                self._conn.execute("ROLLBACK")
                raise
            self._conn.execute("COMMIT")

    def record_book(
        self,
        at: float,
        book: Sequence[ExchangeOrder],
        truncated: bool,
        hunter: str | None = None,
    ) -> BookRead:
        """Uma leitura do câmbio. Ordem vista de novo só avança `last_seen` (e volta a aberta, se
        tinha sumido numa leitura truncada). Com o book inteiro (`truncated` falso), a ordem aberta
        que não veio sumiu agora: enchida, cancelada ou vencida (o relatório separa)."""
        active = [o for o in book if o.active]
        levels = {side: real_level(active, side) for side in Side}
        tops = {side: _top(active, side) for side in Side}
        other = {Side.BID: tops[Side.ASK], Side.ASK: tops[Side.BID]}
        ids = [o.id for o in active]
        with self._tx() as c:
            open_before = {r["id"] for r in c.execute(
                "SELECT id FROM book_orders WHERE gone_at IS NULL"
            )}  # fmt: skip
            c.executemany(
                "INSERT INTO book_orders (id, side, seller, diamonds, gold, mine, created_ms, "
                "expires_ms, first_seen, last_seen, first_level, first_other) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET last_seen = excluded.last_seen, gone_at = NULL, "
                "diamonds = excluded.diamonds, gold = excluded.gold",
                [(o.id, o.side.value, o.seller, o.diamonds, o.gold, int(o.mine), o.created_ms,
                  o.expires_ms, at, at, _int(levels[o.side]), _int(other[o.side]))
                 for o in active],
            )  # fmt: skip
            gone = sorted(open_before - set(ids)) if not truncated else []
            c.executemany("UPDATE book_orders SET gone_at = ? WHERE id = ?",
                          [(at, i) for i in gone])  # fmt: skip
            # Nova = não estava aberta (a que sumiu e voltou conta de novo: raro, só com o jogo
            # deixando a ordem fora de um book inteiro).
            new = len(set(ids) - open_before)
            bids = [o for o in active if o.side is Side.BID and not o.mine]
            asks = [o for o in active if o.side is Side.ASK and not o.mine]
            c.execute(
                "INSERT OR REPLACE INTO book_reads (at, truncated, bids, asks, bid_diamonds, "
                "ask_diamonds, best_bid, best_ask, real_bid, real_ask, new_orders, gone_orders) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (at, int(truncated), len(bids), len(asks), sum(o.diamonds for o in bids),
                 sum(o.diamonds for o in asks), _int(tops[Side.BID]), _int(tops[Side.ASK]),
                 _int(levels[Side.BID]), _int(levels[Side.ASK]), new, len(gone)),
            )  # fmt: skip
            if hunter:
                c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('hunter', ?)",
                          (hunter,))  # fmt: skip
            c.execute("DELETE FROM book_reads WHERE at < ?", (at - KEEP_S,))
            c.execute("DELETE FROM book_orders WHERE last_seen < ?", (at - KEEP_S,))
        return BookRead(at, new, len(gone))

    def record_tape(self, at: float, sales: Sequence[Sale]) -> TapeRead:
        """Uma leitura da aba Histórico. Venda já guardada não entra de novo (id da venda)."""
        stamps = [s.sold_at_ms for s in sales]
        with self._tx() as c:
            row = c.execute("SELECT MAX(sold_at_ms) AS m FROM tape").fetchone()
            newest_known = None if row is None or row["m"] is None else int(row["m"])
            before = c.total_changes
            c.executemany(
                "INSERT OR IGNORE INTO tape (id, listing_id, kind, def_id, currency, quantity, "
                "unit_price, total, fee, net, sold_at_ms, seller, buyer, buy_order_id, seen_at) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [(s.id, s.listing_id, s.kind, s.def_id, s.currency, s.quantity, s.unit_price,
                  s.total, s.fee, s.net, s.sold_at_ms, s.seller, s.buyer, s.buy_order_id, at)
                 for s in sales if s.id],
            )  # fmt: skip
            new = c.total_changes - before
            gap = (
                newest_known is not None and len(sales) >= TAPE_PAGE and min(stamps) > newest_known
            )
            c.execute(
                "INSERT OR REPLACE INTO tape_reads (at, sales, new, oldest_ms, newest_ms, gap) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (at, len(sales), new, min(stamps, default=None), max(stamps, default=None),
                 int(gap)),
            )  # fmt: skip
            c.execute("DELETE FROM tape WHERE seen_at < ?", (at - KEEP_S,))
            c.execute("DELETE FROM tape_reads WHERE at < ?", (at - KEEP_S,))
        return TapeRead(at, len(sales), new, gap)

    def item_trades(
        self, def_ids: Sequence[str], since_ms: int, limit: int = TRADES_LIMIT
    ) -> list[tuple[str, int, int, int]]:
        """Vendas de item em ouro dos `def_ids` desde `since_ms`, as mais novas primeiro:
        (def_id, preço, quantidade, hora em ms). Limitado a `limit` linhas."""
        if not def_ids:
            return []
        marks = ",".join("?" for _ in def_ids)
        with self._lock:
            # Só placeholders na string montada; os valores vão como parâmetros.
            where = f"sold_at_ms >= ? AND kind = ? AND currency = ? AND def_id IN ({marks})"
            sql = f"SELECT def_id, unit_price, quantity, sold_at_ms FROM tape WHERE {where} ORDER BY sold_at_ms DESC LIMIT ?"  # noqa: S608, E501
            rows = self._conn.execute(sql, (since_ms, ITEM, GOLD, *def_ids, limit)).fetchall()
        return [(str(d), int(u), int(q), int(ms)) for d, u, q, ms in rows]

    def record_items(
        self, at: float, place: str, def_id: str, orders: Sequence[ItemOrder], truncated: bool
    ) -> int:
        """Uma leitura dos anúncios (`VITRINE`) ou dos pedidos (`REQUEST`) de um item. Como no book:
        a ordem vista de novo avança `last_seen` e o que resta dela; com a lista inteira, a que não
        veio sumiu agora (vendida, cancelada ou vencida: a `tape` diz). Devolve quantas sumiram."""
        ids = {o.id for o in orders}
        with self._tx() as c:
            open_before = {int(r["id"]) for r in c.execute(
                "SELECT id FROM item_orders WHERE place = ? AND def_id = ? AND gone_at IS NULL",
                (place, def_id),
            )}  # fmt: skip
            c.executemany(
                "INSERT INTO item_orders (place, id, def_id, currency, unit_price, "
                "first_quantity, quantity, player, mine, created_ms, expires_ms, first_seen, "
                "last_seen) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(place, id) DO UPDATE SET last_seen = excluded.last_seen, "
                "gone_at = NULL, quantity = excluded.quantity, unit_price = excluded.unit_price, "
                "expires_ms = excluded.expires_ms",
                [(place, o.id, def_id, o.currency, o.unit_price, o.quantity, o.quantity, o.player,
                  int(o.mine), o.created_ms, o.expires_ms, at, at) for o in orders],
            )  # fmt: skip
            gone = [] if truncated else sorted(open_before - ids)
            c.executemany("UPDATE item_orders SET gone_at = ? WHERE place = ? AND id = ?",
                          [(at, place, i) for i in gone])  # fmt: skip
            c.execute(
                "INSERT OR REPLACE INTO item_reads (at, place, def_id, orders, units, truncated) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (at, place, def_id, len(orders), sum(o.quantity for o in orders), int(truncated)),
            )
            c.execute("DELETE FROM item_reads WHERE at < ?", (at - KEEP_S,))
            c.execute("DELETE FROM item_orders WHERE last_seen < ?", (at - KEEP_S,))
        return len(gone)

    def item_parts(self, listing_id: int) -> list[SalePart]:
        """As vendas deste anúncio de item no Histórico público: ele vende aos pedaços, uma linha
        por parte. O Histórico tem buracos: pode ter vendido mais."""
        with self._lock:
            rows = self._conn.execute(
                "SELECT quantity, currency, total, fee, sold_at_ms FROM tape "
                "WHERE listing_id = ? AND kind = ? ORDER BY sold_at_ms LIMIT ?",
                (listing_id, ITEM, TRADES_LIMIT),
            ).fetchall()
        return [SalePart(int(n), str(coin), int(total), int(fee), int(ms) / 1000)
                for n, coin, total, fee, ms in rows]  # fmt: skip

    def traded(self, listing_id: int) -> tuple[int, int]:
        """(quantidade, total) que o Histórico público mostra desta ordem de câmbio, na unidade do
        anúncio: ela pode sair em partes (28/12), uma linha por parte. O Histórico tem buracos: pode
        ter trocado mais."""
        with self._lock:
            row = self._conn.execute(
                "SELECT COALESCE(SUM(quantity), 0), COALESCE(SUM(total), 0) FROM tape "
                "WHERE listing_id = ? AND kind = ?",
                (listing_id, EXCHANGE),
            ).fetchone()
        return int(row[0]), int(row[1])

    def was_sold(self, listing_id: int, offered: int = 1) -> bool:
        """Esta ordem de câmbio nossa, de `offered` (na unidade do anúncio), aparece vendida até o
        fim em "Minhas vendas" (`our_fills`) ou nas partes do Histórico? Falso não prova que não
        vendeu."""
        with self._lock:
            row = self._conn.execute(
                "SELECT 1 FROM our_fills WHERE listing_id = ?", (listing_id,)
            ).fetchone()
        return row is not None or self.traded(listing_id)[0] >= offered

    def record_fills(self, at: float, mine: Sequence[Listing]) -> int:
        """As nossas ordens de câmbio vendidas que "Minhas vendas" mostra, com quem levou. A mesma
        venda vista de novo não entra outra vez. Devolve quantas entraram agora."""
        rows = []
        for x in mine:
            if x.status != SOLD:
                continue
            quantity, total = x.whole
            got = exchange_order({"kind": x.kind, "currency": x.currency,
                                  "quantity": quantity, "total": total})  # fmt: skip
            if got is None:
                continue
            closed = x.closed_ms or int(at * 1000)
            rows.append((x.id, got.side.value, got.diamonds, got.gold, x.buyer, closed, at))
        with self._tx() as c:
            before = c.total_changes
            c.executemany(
                "INSERT OR IGNORE INTO our_fills (listing_id, side, diamonds, gold, buyer, "
                "closed_ms, seen_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                rows,
            )
            new = c.total_changes - before
            c.execute("DELETE FROM our_fills WHERE seen_at < ?", (at - KEEP_S,))
        return new
