"""Livro do mercado: lotes (cristal com custo), ordens do robô, fills, decisões e a série de preços.

SQLite em /data/slots/<n>/market.db (arquivo 600, WAL). Métodos síncronos: o runner chama com
`asyncio.to_thread`, um de cada vez (um processo, um runner por slot). Fills só por append, um por
venda: o anúncio de item vende aos pedaços (30/11) e, desde 28/12, a ordem de câmbio também.

Ordem de câmbio em partes: cada parte é um fill com o que ainda restava depois dela (`remaining`).
O que a ordem já trocou é a soma deles, sem coluna própria para ficar de fora do passo. Ela e o lote
seguem presos até ela acabar:
- as partes somam a ordem: fecha como a que saiu de uma vez (`record_sold`);
- cancelada ou vencida: o lote se divide, a parte trocada fecha como vendida (ou comprada) pelos
  números dela e só o resto volta (`record_closed`).

O livro não se recupera de um login novo (é o custo de cada lote): o plano prevê backup (F6).
"""

from __future__ import annotations

import json
import os
import sqlite3
import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from app.market.model import DIAMOND, EXCHANGE, GOLD
from app.market.pauses import Pause

# A tabela de fills sem o UNIQUE (30/11) não sobe a versão: o keeper anterior lê e grava nela do
# mesmo jeito, e o rollback de imagem continua possível (com a versão 3 ele recusaria o arquivo).
SCHEMA_VERSION = 2
ITEM_KIND = "MARKET_KIND_ITEM"
# O mesmo `MarketSold` de item lido duas vezes chega no mesmo instante; duas vendas iguais do mesmo
# anúncio, de compradores diferentes, nunca tão juntas.
DUP_FILL_S = 5.0
# O aviso de uma venda e a linha dela no Histórico são a mesma venda com esta folga entre as horas.
SAME_SALE_S = 60.0
DECISIONS_KEEP = 5000
PRICES_KEEP_S = 45 * 86_400
# Saldo da carteira a cada olhada (30/11, dono: "o robô está lucrando de fato?"): o livro media lote
# contra custo; com a carteira dá para comparar o patrimônio de um dia para o outro. 90 dias.
WALLET_KEEP_S = 90 * 86_400
WALLET_POINTS_MAX = 20_000
PAUSES_KEEP_S = 90 * 86_400
PAUSES_MAX = 1000  # em 26 dias foram 100
KNOWN_MAX = 500  # uma página de "Minhas vendas" cabe com folga

# Lotes herdados da trade 1 (decisão P10 de 29/11): os 4 asks cancelados naquela manhã voltam ao
# giro com o custo que já tinham. Usado só na primeira importação, se houver cristal para eles.
SEED_LOTS: tuple[tuple[int, int], ...] = ((50, 659_999), (20, 673_996), (10, 673_001), (5, 675_701))
# Lucro em cristal (02/12): o cristal que a recompra traz além do lote vendido junta num lote só.
PROFIT_ORIGIN = "lucro em cristal"
# Desde 13/12 o lucro em cristal sai numa compra própria, paga com o crédito dos lotes (o motor,
# `PROFIT_SIZES`); o lote que ela abre tem esta origem e, quando enche, o crédito sai dos lotes.
PROFIT_BUY_ORIGIN = "compra do lucro em cristal"
# Ordem de outro jogador tomada pelo "Trocar" (ordem cruzada, 13/12): fica em `orders` com este
# `kind`, já fechada, e o lote que ela abre (compra) tem a origem abaixo.
TAKE_KIND = "tomada"
TAKE_ORIGIN = "tomada de ordem"

DDL = """
CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS lots (
    id INTEGER PRIMARY KEY,
    diamonds INTEGER NOT NULL CHECK (diamonds > 0),
    state TEXT NOT NULL CHECK (state IN ('estoque', 'vendendo', 'comprando')),
    cost_unit INTEGER,
    sale_unit INTEGER,
    listing_id INTEGER,
    origin TEXT NOT NULL,
    flag_since REAL,
    opened_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    credit_gold INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS orders (
    listing_id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    side TEXT,
    diamonds INTEGER,
    gold INTEGER,
    def_id TEXT,
    quantity INTEGER,
    unit_price INTEGER,
    lot_id INTEGER REFERENCES lots(id),
    status TEXT NOT NULL,
    created_ms INTEGER,
    expires_ms INTEGER,
    closed_at REAL
);
CREATE TABLE IF NOT EXISTS fills (
    id INTEGER PRIMARY KEY,
    listing_id INTEGER NOT NULL,
    kind TEXT NOT NULL,
    def_id TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    currency TEXT NOT NULL,
    total INTEGER NOT NULL,
    fee INTEGER NOT NULL,
    net INTEGER NOT NULL,
    robot INTEGER NOT NULL,
    at REAL NOT NULL,
    remaining INTEGER
);
CREATE TABLE IF NOT EXISTS cycles (
    id INTEGER PRIMARY KEY,
    lot_id INTEGER NOT NULL,
    diamonds INTEGER NOT NULL,
    buy_unit INTEGER NOT NULL,
    sell_unit INTEGER NOT NULL,
    profit_gold INTEGER NOT NULL,
    pivot INTEGER NOT NULL DEFAULT 0,
    closed_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS decisions (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    mode TEXT NOT NULL,
    source TEXT NOT NULL,
    plan TEXT NOT NULL,
    refused TEXT NOT NULL,
    notes TEXT NOT NULL
);
-- Intervalos de mais de 20 min entre duas olhadas e de quem foi a espera (25/12, `pauses.py`).
CREATE TABLE IF NOT EXISTS pauses (
    started_at REAL PRIMARY KEY,
    ended_at REAL NOT NULL,
    causes TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS prices (
    at REAL PRIMARY KEY,
    best_ask INTEGER,
    best_bid INTEGER
);
CREATE TABLE IF NOT EXISTS wallet (
    at REAL PRIMARY KEY,
    gold INTEGER NOT NULL,
    diamonds INTEGER NOT NULL,
    bid_gold INTEGER NOT NULL,
    ask_diamonds INTEGER NOT NULL,
    request_gold INTEGER NOT NULL,
    stones INTEGER,
    keys INTEGER,
    listed_stones INTEGER
);
CREATE TABLE IF NOT EXISTS goods (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL CHECK (kind IN ('anuncio', 'pedido')),
    game_id INTEGER NOT NULL,
    def_id TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    unit_price INTEGER NOT NULL,
    status TEXT NOT NULL,
    created_ms INTEGER NOT NULL,
    expires_ms INTEGER NOT NULL,
    closed_at REAL,
    UNIQUE (kind, game_id)
);
CREATE TABLE IF NOT EXISTS dungeon_runs (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    dungeon TEXT NOT NULL,
    outcome TEXT NOT NULL,
    seconds REAL NOT NULL,
    keys_before INTEGER,
    keys_after INTEGER,
    stones INTEGER NOT NULL DEFAULT 0,
    loot TEXT NOT NULL DEFAULT ''
);
CREATE TABLE IF NOT EXISTS llm_calls (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    category TEXT NOT NULL,
    triggers TEXT NOT NULL,
    model TEXT NOT NULL,
    effort TEXT NOT NULL,
    input_tokens INTEGER NOT NULL DEFAULT 0,
    output_tokens INTEGER NOT NULL DEFAULT 0,
    cache_read INTEGER NOT NULL DEFAULT 0,
    cache_write INTEGER NOT NULL DEFAULT 0,
    latency_ms INTEGER NOT NULL DEFAULT 0,
    cost_usd REAL NOT NULL DEFAULT 0,
    request_id TEXT,
    stop_reason TEXT,
    error TEXT,
    advice TEXT,
    status TEXT NOT NULL,
    decided_at REAL
);
CREATE INDEX IF NOT EXISTS llm_calls_at ON llm_calls (at);
CREATE TABLE IF NOT EXISTS brain_knobs (
    id INTEGER PRIMARY KEY,
    call_id INTEGER,
    kind TEXT NOT NULL,
    target TEXT NOT NULL DEFAULT '',
    value REAL,
    at REAL NOT NULL,
    until REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS modal_rules (
    id INTEGER PRIMARY KEY,
    cls TEXT NOT NULL,
    label TEXT NOT NULL,
    name TEXT NOT NULL,
    title TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL,
    call_id INTEGER,
    place TEXT NOT NULL DEFAULT 'acoes'
);
CREATE TABLE IF NOT EXISTS brain_questions (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    question TEXT NOT NULL,
    call_id INTEGER,
    answered_at REAL
);
CREATE TABLE IF NOT EXISTS brain_marks (key TEXT PRIMARY KEY, at REAL NOT NULL);
CREATE TABLE IF NOT EXISTS writeoffs (
    id INTEGER PRIMARY KEY,
    at REAL NOT NULL,
    lot_id INTEGER NOT NULL,
    diamonds INTEGER NOT NULL,
    cost_unit INTEGER,
    origin TEXT NOT NULL
);
"""

# As ordens com o que já trocaram em partes (`_order`). Só a parte tem `remaining` acima de 0: a
# venda que acabou com a ordem tem 0, e a do keeper de antes de 28/12, NULL.
ORDERS = (
    "SELECT o.*, "
    "(SELECT SUM(f.quantity) FROM fills f WHERE f.listing_id = o.listing_id AND f.remaining > 0) "
    "AS sold, "
    "(SELECT SUM(f.total) FROM fills f WHERE f.listing_id = o.listing_id AND f.remaining > 0) "
    "AS got FROM orders o"
)
# O que o jogo trocou das ordens do robô desde uma hora: cada parte na hora dela e, da que encheu, o
# resto quando ela acabou (contar a ordem inteira no fim punha a mesma parte em dois dias).
TRADED = (
    "WITH part AS ("
    "SELECT o.listing_id AS id, o.side AS side, "
    "CASE o.side WHEN 'venda' THEN f.quantity ELSE f.total END AS diamonds, "
    "CASE o.side WHEN 'venda' THEN f.total ELSE f.quantity END AS gold, f.at AS at "
    "FROM fills f JOIN orders o ON o.listing_id = f.listing_id "
    "WHERE f.remaining > 0 AND o.side IN ('compra', 'venda')), "
    "done AS (SELECT id, SUM(diamonds) AS diamonds, SUM(gold) AS gold FROM part GROUP BY id), "
    "traded AS ("
    "SELECT o.side AS side, o.diamonds - COALESCE(d.diamonds, 0) AS diamonds, "
    "o.gold - COALESCE(d.gold, 0) AS gold, o.closed_at AS at "
    "FROM orders o LEFT JOIN done d ON d.id = o.listing_id "
    "WHERE o.status = 'vendida' AND o.side IN ('compra', 'venda') "
    "UNION ALL SELECT side, diamonds, gold, at FROM part) "
    "SELECT MIN(at) AS first, "
    "COALESCE(SUM(CASE side WHEN 'compra' THEN diamonds ELSE -diamonds END), 0) AS diamonds, "
    "COALESCE(SUM(CASE side WHEN 'compra' THEN -gold ELSE gold END), 0) AS gold "
    "FROM traded WHERE at >= ?"
)

# Baixa de estoque (03/12): o cristal que o dono gasta jogando continuava nos lotes. Em 03/12 o
# livro tinha 184💎 (139 em estoque + 45 à venda) e a carteira 66; em 01/12 os 168💎 do arco saíram
# à mão. Passo da baixa parcial: o lote que sobra continua em múltiplo do menor tamanho de ordem.
WRITE_OFF_STEP = 5


class OrderStatus(StrEnum):
    OPEN = "aberta"
    SOLD = "vendida"  # a contraparte levou a ordem
    CLOSED = "fechada"  # cancelada ou vencida: o que estava preso voltou


class Trade(StrEnum):
    """O que uma venda avisada ou lida no jogo fez com a ordem de câmbio no livro."""

    WHOLE = "inteira"  # a ordem acabou: quem chamou fecha com `record_sold`
    PART = "parte"  # gravada; a ordem segue aberta com o resto
    SEEN = "repetida"  # já estava na conta
    UNCLEAR = "incerta"  # os números não fecham com a ordem: nada gravado


@dataclass(frozen=True, slots=True)
class Order:
    """Ordem de câmbio que o robô criou (id do `MarketCreated`). `diamonds` e `gold` são o que
    ainda está nela: na aberta, o que a tela mostra; na vendida, a ordem toda; na fechada, o que
    voltou. `traded_*` é o que saiu em partes antes disso."""

    listing_id: int
    side: str  # "venda" | "compra" (model.Side)
    diamonds: int
    gold: int
    lot_id: int | None
    status: OrderStatus
    created_ms: int
    expires_ms: int
    pivot: bool
    traded_diamonds: int = 0
    traded_gold: int = 0

    @property
    def offered(self) -> int:
        """O que ela oferecia quando foi criada, na moeda dela (💎 na venda, ouro na compra): é o
        "de N" da linha "Vendido: x de N" em "Minhas vendas"."""
        if self.side == "venda":
            return self.diamonds + self.traded_diamonds
        return self.gold + self.traded_gold


class LotState(StrEnum):
    STOCK = "estoque"  # cristal comprado (ou importado) sem ordem
    SELLING = "vendendo"  # com ordem de venda aberta
    BUYING = "comprando"  # vendido: o ouro espera a recompra (teto = sale_unit)


@dataclass(frozen=True, slots=True)
class Lot:
    id: int
    diamonds: int
    state: LotState
    cost_unit: int | None
    sale_unit: int | None
    listing_id: int | None
    origin: str
    flag_since: float | None
    opened_at: float
    updated_at: float
    # Lucro em cristal (02/12): ouro do lote que a última recompra não gastou (menos de 1💎); entra
    # no ouro da recompra seguinte.
    credit_gold: int = 0
    # O que a ordem aberta do lote já trocou em partes (28/12), ainda dentro de `diamonds`.
    traded: int = 0
    traded_gold: int = 0

    @property
    def open_diamonds(self) -> int:
        """O que a ordem do lote ainda tem no jogo (ou o lote todo, sem ordem ou sem partes)."""
        return self.diamonds - self.traded


STONE_GUARD_KEY = "stone_guard"
# Teto das leituras de histórico da guarda das pedras (uma olhada a cada 2 a 30 min: meses).
HISTORY_LIMIT = 50_000
GOOD_LISTING = "anuncio"  # anúncio de Pedra na vitrine (id do anúncio)
GOOD_REQUEST = "pedido"  # pedido de compra de chave (id do pedido; outro espaço de ids)


@dataclass(frozen=True, slots=True)
class Good:
    """Anúncio de vitrine ou pedido de compra que o robô criou (materiais, 30/11). Só o que está
    aqui o robô pode cancelar (G5); o resto de "Minhas vendas" e "Meus pedidos" é do dono."""

    kind: str
    game_id: int
    def_id: str
    quantity: int
    unit: int
    status: OrderStatus
    created_ms: int
    expires_ms: int


@dataclass(frozen=True, slots=True)
class Activity:
    """Ações do robô no câmbio numa janela: postagens + fechamentos, fechamentos sem fill e
    reposições por (lado, tamanho)."""

    actions: int
    cancels: int
    moves: dict[tuple[str, int], int]


@dataclass(frozen=True, slots=True)
class SalePart:
    """Uma venda (ou um pedaço) de anúncio de item."""

    quantity: int
    currency: str
    total: int
    fee: int
    at: float


@dataclass(frozen=True, slots=True)
class ExchangeResult:
    """O resultado do câmbio do robô nas duas moedas e o que dele ainda está a caminho."""

    since: float | None  # a primeira ordem que encheu
    price: int | None  # o meio entre a melhor venda e a melhor compra da última olhada
    periods: tuple[tuple[int | None, int, int], ...]  # (dias ou None = tudo, 💎, ouro)
    waiting_diamonds: int  # vendidos que esperam a recompra
    waiting_gold: int  # o ouro dessas vendas
    selling_diamonds: int  # nas ordens de venda abertas
    buying_diamonds: int  # nas compras novas abertas (nem recompra, nem do lucro)
    buying_gold: int
    credit_gold: int  # lucro das voltas ainda em ouro, preso aos lotes

    def to_dict(self) -> dict[str, Any]:
        return {
            "since": self.since,
            "price": self.price,
            "periods": [
                {"days": days, "diamonds": diamonds, "gold": gold,
                 "worth": round(diamonds + gold / self.price) if self.price else None}
                for days, diamonds, gold in self.periods
            ],
            "waiting": {"diamonds": self.waiting_diamonds, "gold": self.waiting_gold},
            "selling": self.selling_diamonds,
            "buying": {"diamonds": self.buying_diamonds, "gold": self.buying_gold},
            "credit": self.credit_gold,
        }  # fmt: skip


@dataclass(frozen=True, slots=True)
class WalletPoint:
    """A carteira numa olhada: saldo livre e o que está preso nas ordens do robô."""

    at: float
    gold: int
    diamonds: int
    bid_gold: int  # ouro nas compras de câmbio do robô
    ask_diamonds: int  # cristal nas vendas de câmbio do robô
    request_gold: int  # ouro ainda retido nos pedidos de chave do robô (o que falta chegar)
    stones: int | None  # Pedras na bolsa (None = mochila ainda não lida)
    # 30/11 (revisão): sem as chaves da bolsa e as Pedras que o robô tem à venda, o patrimônio
    # caía a cada chave entregue e a cada anúncio de Pedra, e subia quando vendia.
    keys: int | None = None  # chaves na bolsa (todas as "chave-*"; None = mochila não lida)
    listed_stones: int = 0  # Pedras nos anúncios do robô que ainda não venderam


@dataclass(frozen=True, slots=True)
class KnobRow:
    """Um ajuste do cérebro (F5) em vigor até `until`: `kind` é o botão, `target` o lado ou o
    lote quando o botão é por lado/lote, e `value` o valor (None = negado, no pivô)."""

    kind: str
    target: str
    value: float | None
    at: float
    until: float
    call_id: int | None = None


@dataclass(frozen=True, slots=True)
class LlmCall:
    """Uma chamada ao Claude: o que custou e o que respondeu (plano, seção 7: registro)."""

    at: float
    category: str  # mercado | revisao | janela | pergunta
    triggers: Sequence[dict[str, str]]
    model: str
    effort: str
    input_tokens: int
    output_tokens: int
    cache_read: int
    cache_write: int
    latency_ms: int
    cost_usd: float
    request_id: str | None
    stop_reason: str | None
    error: str | None
    advice: dict[str, Any] | None
    status: str  # conselho | aplicado | recusado | vencido | nota | erro


@dataclass(frozen=True, slots=True)
class PricePoint:
    at: float
    best_ask: int | None
    best_bid: int | None


class Ledger:
    def __init__(self, conn: sqlite3.Connection) -> None:
        self._conn = conn
        # Uma conexão, chamada de threads do `asyncio.to_thread` (runner e painel): um de cada vez.
        self._lock = threading.RLock()

    @classmethod
    def open(cls, path: Path) -> Ledger:
        path.parent.mkdir(parents=True, exist_ok=True)
        if not path.exists():
            # Arquivo 600 antes do SQLite abrir: WAL e SHM herdam a permissão.
            os.close(os.open(path, os.O_WRONLY | os.O_CREAT, 0o600))
        conn = sqlite3.connect(path, timeout=10.0, isolation_level=None, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA foreign_keys=ON")
        ledger = cls(conn)
        ledger._migrate()
        return ledger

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

    def _query(self, sql: str, params: tuple[object, ...] = ()) -> list[sqlite3.Row]:
        with self._lock:
            return self._conn.execute(sql, params).fetchall()

    def _migrate(self) -> None:
        # DDL idempotente (IF NOT EXISTS), fora da transação: o executescript faz COMMIT antes.
        self._conn.executescript(DDL)
        with self._tx() as c:
            row = c.execute("SELECT value FROM meta WHERE key = 'schema_version'").fetchone()
            version = 0 if row is None else int(row["value"])
            if version > SCHEMA_VERSION:
                raise RuntimeError("market.db de uma versão mais nova do keeper")
            columns = {r["name"] for r in c.execute("PRAGMA table_info(orders)").fetchall()}
            if "pivot" not in columns:  # v1 -> v2: ordens do robô marcam se foram pivô
                c.execute("ALTER TABLE orders ADD COLUMN pivot INTEGER NOT NULL DEFAULT 0")
            # Carteira de 30/11 15:37 sem chaves e sem as Pedras à venda: colunas novas, anuláveis
            # (só expande; o keeper anterior grava nas 7 colunas dele e segue abrindo o arquivo).
            columns = {r["name"] for r in c.execute("PRAGMA table_info(wallet)").fetchall()}
            for name in ("keys", "listed_stones"):
                if name not in columns:
                    c.execute(f"ALTER TABLE wallet ADD COLUMN {name} INTEGER")
            # Regra de janela pelo ✕ do próprio modal (01/12): onde o botão fica. Só expande; o
            # keeper anterior lê as 4 colunas dele (e uma regra "fechar" vira "acoes" e não casa).
            columns = {r["name"] for r in c.execute("PRAGMA table_info(modal_rules)").fetchall()}
            if "place" not in columns:
                c.execute("ALTER TABLE modal_rules ADD COLUMN place TEXT NOT NULL DEFAULT 'acoes'")
            # Lucro em cristal (02/12): o troco da recompra que não pagou 1💎 fica no lote. Só
            # expande; o keeper anterior não lê a coluna (e no rollback o troco volta a ser ouro).
            columns = {r["name"] for r in c.execute("PRAGMA table_info(lots)").fetchall()}
            if "credit_gold" not in columns:
                c.execute("ALTER TABLE lots ADD COLUMN credit_gold INTEGER NOT NULL DEFAULT 0")
            _fills_in_parts(c)
            # Ordem de câmbio em partes (28/12): o que restava depois de cada venda. Só expande; a
            # linha do keeper anterior vem sem ele e vale como a ordem inteira, que é como ele a lê.
            columns = {r["name"] for r in c.execute("PRAGMA table_info(fills)").fetchall()}
            if "remaining" not in columns:
                c.execute("ALTER TABLE fills ADD COLUMN remaining INTEGER")
            c.execute("CREATE INDEX IF NOT EXISTS fills_listing ON fills (listing_id)")
            c.execute(
                "INSERT OR REPLACE INTO meta (key, value) VALUES ('schema_version', ?)",
                (str(SCHEMA_VERSION),),
            )

    # --- meta ------------------------------------------------------------------------------------

    def meta(self, key: str) -> str | None:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (key,))
        return str(rows[0]["value"]) if rows else None

    def set_meta(self, key: str, value: str) -> None:
        with self._tx() as c:
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)", (key, value))

    @property
    def imported(self) -> bool:
        return self.meta("imported_at") is not None

    # --- importação ------------------------------------------------------------------------------

    def import_initial(
        self,
        at: float,
        working_diamonds: int,
        mid_unit: int,
        seed: Sequence[tuple[int, int]] = SEED_LOTS,
    ) -> list[Lot]:
        """Primeira vez: o cristal de giro vira lotes em estoque. Os lotes herdados entram com o
        custo que têm; o resto, com o meio do book de agora. Idempotente (só roda uma vez)."""
        with self._tx() as c:
            if c.execute("SELECT 1 FROM meta WHERE key = 'imported_at'").fetchone():
                return self.lots()
            left = max(0, working_diamonds)
            for diamonds, cost in seed:
                if left < diamonds:
                    continue
                self._insert_lot(c, diamonds, LotState.STOCK, cost, "herdado", at)
                left -= diamonds
            if left > 0:
                self._insert_lot(c, left, LotState.STOCK, mid_unit, "importado", at)
            info = {"working_diamonds": working_diamonds, "mid_unit": mid_unit}
            c.execute("INSERT INTO meta (key, value) VALUES ('imported_at', ?)", (str(at),))
            c.execute("INSERT INTO meta (key, value) VALUES ('import', ?)", (json.dumps(info),))
        return self.lots()

    @staticmethod
    def _insert_lot(
        c: sqlite3.Connection, diamonds: int, state: LotState, cost: int | None, origin: str,
        at: float,
    ) -> int:  # fmt: skip
        cur = c.execute(
            "INSERT INTO lots (diamonds, state, cost_unit, origin, opened_at, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            (diamonds, state.value, cost, origin, at, at),
        )
        return int(cur.lastrowid or 0)

    # --- lotes -----------------------------------------------------------------------------------

    def lots(self) -> list[Lot]:
        with self._lock:
            rows = self._query("SELECT * FROM lots ORDER BY id")
            parted = {o.listing_id: o for o in self.open_orders() if o.traded_diamonds}
        return [_lot(r, parted.get(r["listing_id"])) for r in rows]

    def write_off_stock(self, diamonds: int, at: float) -> list[tuple[int, int, int | None]]:
        """Tira até `diamonds` do estoque do livro: cristal que não está mais na carteira (o dono
        gastou jogando). Devolve (lote, 💎, custo) de cada baixa e grava em `writeoffs`.

        Saem primeiro os lotes mais baratos: o que sobra no livro é o mais caro, então o piso
        "nunca vender abaixo do custo" nunca fica abaixo do que o cristal restante custou. O lote
        que não sai inteiro encolhe em múltiplos de 5 (o resto dele segue vendável); o que faltar
        abaixo disso só sai de um lote pequeno o bastante, senão fica no livro (o chamador vê pelo
        que voltou). Só lote em estoque: o cristal dos lotes à venda está dentro das ordens."""
        out: list[tuple[int, int, int | None]] = []
        left = diamonds
        with self._tx() as c:
            rows = c.execute(
                "SELECT * FROM lots WHERE state = ? ORDER BY COALESCE(cost_unit, 0), id",
                (LotState.STOCK.value,),
            ).fetchall()
            for row in rows:
                if left <= 0:
                    break
                size = int(row["diamonds"])
                take = size if size <= left else left - left % WRITE_OFF_STEP
                if take <= 0:
                    continue
                if take == size:
                    # A ordem fechada fica no histórico sem o lote, como na compra nova fechada.
                    c.execute("UPDATE orders SET lot_id = NULL WHERE lot_id = ?", (row["id"],))
                    c.execute("DELETE FROM lots WHERE id = ?", (row["id"],))
                else:
                    c.execute(
                        "UPDATE lots SET diamonds = diamonds - ?, updated_at = ? WHERE id = ?",
                        (take, at, row["id"]),
                    )
                c.execute(
                    "INSERT INTO writeoffs (at, lot_id, diamonds, cost_unit, origin) "
                    "VALUES (?, ?, ?, ?, ?)",
                    (at, row["id"], take, row["cost_unit"], row["origin"]),
                )
                out.append((int(row["id"]), take, row["cost_unit"]))
                left -= take
        return out

    def writeoffs(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._query("SELECT * FROM writeoffs ORDER BY id DESC LIMIT ?", (limit,))
        return [dict(r) for r in rows]

    def orders_changed_since(self, since: float) -> bool:
        """Alguma ordem de câmbio do robô vendeu, comprou ou fechou desde `since`? (O cristal de
        uma compra que encheu ou de uma venda cancelada pode ainda estar no correio.)"""
        rows = self._query(
            "SELECT 1 FROM orders WHERE kind IN ('cambio', ?) AND closed_at >= ? LIMIT 1",
            (TAKE_KIND, since),
        )
        return bool(rows)

    def takes_since(self, since: float) -> int:
        """Ordens de outros jogadores que o robô tomou desde `since` (o teto da ordem cruzada)."""
        rows = self._query("SELECT COUNT(*) AS n FROM orders WHERE kind = ? AND closed_at >= ?",
                           (TAKE_KIND, since))  # fmt: skip
        return int(rows[0]["n"]) if rows else 0

    def set_flag_since(self, lot_id: int, since: float | None, at: float) -> None:
        """Desde quando o lote está sem venda com lucro (ou acima do teto de recompra)."""
        with self._tx() as c:
            c.execute(
                "UPDATE lots SET flag_since = ?, updated_at = ? WHERE id = ?", (since, at, lot_id)
            )

    # --- fills -----------------------------------------------------------------------------------

    def record_fill(
        self,
        listing_id: int,
        kind: str,
        def_id: str,
        quantity: int,
        currency: str,
        total: int,
        fee: int,
        net: int,
        at: float,
        remaining: int = 0,
    ) -> bool:
        """Grava uma venda de anúncio da conta. False se já estava no livro. A de uma ordem de
        câmbio do robô entra por `record_trade`, que confere os números com a ordem.

        Câmbio: cada parte deixa menos na ordem, então o aviso com `remaining` igual ou maior que o
        de uma venda já gravada é repetido. Item da vitrine: o anúncio vende aos pedaços e cada
        `MarketSold` é uma parte (30/11: a 2ª venda de um anúncio de Pedra se perdia); o mesmo push
        lido duas vezes no mesmo instante não conta. É do robô a ordem de câmbio dele e o anúncio de
        Pedra dele (`goods`); o anúncio do robô vendido até o fim fecha ali."""
        with self._tx() as c:
            robot = c.execute(
                "SELECT 1 FROM orders WHERE listing_id = ? "
                "UNION ALL SELECT 1 FROM goods WHERE kind = ? AND game_id = ? LIMIT 1",
                (listing_id, GOOD_LISTING, listing_id),
            ).fetchone()
            if kind == EXCHANGE:
                seen = c.execute(
                    "SELECT 1 FROM fills WHERE listing_id = ? "
                    "AND (remaining IS NULL OR remaining <= ?)",
                    (listing_id, remaining),
                )
            else:
                seen = c.execute(
                    "SELECT 1 FROM fills WHERE listing_id = ? AND quantity = ? AND total = ? "
                    "AND ABS(at - ?) < ?",
                    (listing_id, quantity, total, at, DUP_FILL_S),
                )
            if seen.fetchone():
                return False
            c.execute(
                "INSERT INTO fills (listing_id, kind, def_id, quantity, currency, total, fee, net, "
                "robot, at, remaining) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (listing_id, kind, def_id, quantity, currency, total, fee, net, int(bool(robot)),
                 at, remaining if kind == EXCHANGE else None),
            )  # fmt: skip
            good = c.execute(
                "SELECT quantity FROM goods WHERE kind = ? AND game_id = ? AND status = ?",
                (GOOD_LISTING, listing_id, OrderStatus.OPEN.value),
            ).fetchone()
            if good is not None:
                sold = c.execute(
                    "SELECT COALESCE(SUM(quantity), 0) AS n FROM fills WHERE listing_id = ?",
                    (listing_id,),
                ).fetchone()
                if int(sold["n"]) >= int(good["quantity"]):
                    c.execute(
                        "UPDATE goods SET status = ?, closed_at = ? WHERE kind = ? AND game_id = ? "
                        "AND status = ?",
                        (OrderStatus.SOLD.value, at, GOOD_LISTING, listing_id,
                         OrderStatus.OPEN.value),
                    )  # fmt: skip
            return True

    def record_trade(
        self,
        listing_id: int,
        def_id: str,
        quantity: int,
        currency: str,
        total: int,
        fee: int,
        net: int,
        remaining: int,
        at: float,
    ) -> Trade:
        """Um aviso de venda (`MarketSold`) de ordem de câmbio, na unidade do jogo: na venda,
        `quantity` são os 💎 e `total` o ouro; na compra, o contrário. `remaining` é o que ainda
        está na ordem, na unidade de `quantity`.

        `remaining` só diminui, então é ele que separa o aviso repetido de outra parte do mesmo
        tamanho. O aviso só entra se fecha com o que o livro já tem: um "acabou" cujas partes não
        somam a ordem (uma se perdeu) espera "Minhas vendas" dizer quanto saiu."""
        with self._lock:
            c = self._conn
            row = c.execute("SELECT * FROM orders WHERE listing_id = ?", (listing_id,)).fetchone()
            if row is not None:
                if row["status"] == OrderStatus.SOLD.value:
                    return Trade.SEEN
                offered, asked = _sides(row)
                done, paid, lowest = _parts(c, listing_id)
                if lowest is not None and remaining >= lowest:
                    return Trade.SEEN
                fits = (
                    done + quantity == offered
                    if remaining == 0
                    else done + quantity + remaining <= offered and paid + total < asked
                )
                if row["status"] != OrderStatus.OPEN.value or min(quantity, total) <= 0 or not fits:
                    return Trade.UNCLEAR
            if not self.record_fill(listing_id, EXCHANGE, def_id, quantity, currency, total, fee,
                                    net, at, remaining):  # fmt: skip
                return Trade.SEEN
            if row is not None and remaining == 0:
                self.settle_total(listing_id, offered, paid + total)
        return Trade.PART if remaining else Trade.WHOLE

    def settle_total(self, listing_id: int, offered: int, total: int) -> None:
        """O que a ordem aberta que acabou trocou de verdade, na unidade do jogo. Só muda se o dono
        baixou o preço dela à mão ("Baixar preço", 28/12) e ela vendeu antes da olhada seguinte: com
        o preço velho, a recompra poderia pagar mais do que a venda rendeu."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM orders WHERE listing_id = ? AND status = ?",
                            (listing_id, OrderStatus.OPEN.value)).fetchone()  # fmt: skip
            if row is None or total <= 0 or _sides(row)[0] != offered:
                return
            column = "gold" if row["side"] == "venda" else "diamonds"
            c.execute(f"UPDATE orders SET {column} = ? WHERE listing_id = ?",  # noqa: S608
                      (total, listing_id))  # fmt: skip

    def record_progress(
        self, listing_id: int, sold: int, got: int, at: float, rest: tuple[int, int] = (0, 0)
    ) -> Trade:
        """Quanto a ordem aberta do robô já trocou ao todo, pelo que o jogo mostra ("Minhas vendas":
        `sold_quantity` e `sold_total`, na unidade dele, e `rest`, a quantidade e o total do que
        ainda está nela).
        O que passa dos avisos gravados é parte cujo aviso se perdeu, e entra agora. Lista mais
        velha que os avisos não desfaz nada.

        `rest` acerta o total do que falta quando só ele mudou no jogo (o "Baixar preço" de 28/12, à
        mão): é por ele que o cancelamento acha a linha e que a recompra sabe quanto a venda
        rendeu."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM orders WHERE listing_id = ? AND status = ?",
                            (listing_id, OrderStatus.OPEN.value)).fetchone()  # fmt: skip
            if row is None:
                return Trade.SEEN
            offered, asked = _sides(row)
            done, paid, _ = _parts(c, listing_id)
            if sold < done:
                return Trade.SEEN
            if sold >= offered:
                return Trade.WHOLE
            extra = sold - done
            if extra:
                total = got - paid if got > paid else max(1, extra * asked // offered)
                currency = GOLD if row["side"] == "venda" else DIAMOND
                c.execute(
                    "INSERT INTO fills (listing_id, kind, def_id, quantity, currency, total, fee, "
                    "net, robot, at, remaining) VALUES (?, ?, '', ?, ?, ?, 0, ?, 1, ?, ?)",
                    (listing_id, EXCHANGE, extra, currency, total, total, at, offered - sold),
                )  # fmt: skip
                paid += total
            left, total_left = rest
            if total_left > 0 and sold + left == offered and paid + total_left != asked:
                column = "gold" if row["side"] == "venda" else "diamonds"
                c.execute(f"UPDATE orders SET {column} = ? WHERE listing_id = ?",  # noqa: S608
                          (paid + total_left, listing_id))  # fmt: skip
            return Trade.PART if extra else Trade.SEEN

    def unbooked_parts(
        self, listing_id: int, parts: Sequence[SalePart]
    ) -> tuple[int, list[SalePart]]:
        """(quantas deste anúncio o livro já tem vendidas, as `parts` do Histórico que ele não tem).
        A mesma venda tem a mesma quantidade e a hora do aviso perto da do Histórico (0,2 a 2,4 s
        nas 20 medidas em 25/12). Comparar só os totais deixava uma parte esconder a falta da
        outra."""
        rows = self._query("SELECT quantity, at FROM fills WHERE listing_id = ? LIMIT ?",
                           (listing_id, HISTORY_LIMIT))  # fmt: skip
        fills = [(int(r["quantity"]), float(r["at"])) for r in rows]
        booked, missing = sum(n for n, _ in fills), []
        for part in parts:
            same = [f for f in fills
                    if f[0] == part.quantity and abs(f[1] - part.at) < SAME_SALE_S]  # fmt: skip
            if same:
                fills.remove(min(same, key=lambda f: abs(f[1] - part.at)))
            else:
                missing.append(part)
        return booked, missing

    def record_parts(self, good: Good, parts: Sequence[SalePart]) -> None:
        """Grava vendas de um anúncio de Pedra do robô que chegaram sem o aviso do jogo."""
        with self._tx() as c:
            c.executemany(
                "INSERT INTO fills (listing_id, kind, def_id, quantity, currency, total, fee, net, "
                "robot, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, 1, ?)",
                [(good.game_id, ITEM_KIND, good.def_id, p.quantity, p.currency, p.total, p.fee,
                  p.total - p.fee, p.at) for p in parts],
            )  # fmt: skip

    def fills(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM fills ORDER BY at DESC LIMIT ?", (max(1, min(limit, 500)),)
        )
        return [dict(r) for r in rows]

    def robot_order_ids(self) -> set[int]:
        return {o.listing_id for o in self.open_orders()}

    def known_listings(self, ids: Sequence[int]) -> set[int]:
        """Quais destes anúncios (de "Minhas vendas", uma página) o robô já tem no livro."""
        wanted = [int(i) for i in ids][:KNOWN_MAX]
        if not wanted:
            return set()
        marks = ",".join("?" * len(wanted))
        rows = self._query(
            f"SELECT listing_id FROM orders WHERE listing_id IN ({marks})",  # noqa: S608
            tuple(wanted),
        )
        return {int(r["listing_id"]) for r in rows}

    def settled_listings(self, ids: Sequence[int], before: float) -> set[int]:
        """Quais destes anúncios são ordens de câmbio do robô que o livro fechou antes de `before`
        (a hora da lista que ainda os mostra: a que vendeu depois dela é a lista velha)."""
        wanted = [int(i) for i in ids][:KNOWN_MAX]
        if not wanted:
            return set()
        marks = ",".join("?" * len(wanted))
        rows = self._query(
            f"SELECT listing_id FROM orders WHERE listing_id IN ({marks}) "  # noqa: S608
            "AND side IN ('compra', 'venda') AND status != ? AND closed_at < ?",
            (*wanted, OrderStatus.OPEN.value, before),
        )
        return {int(r["listing_id"]) for r in rows}

    # --- ordens do robô e o ciclo dos lotes -----------------------------------------------------

    def open_orders(self) -> list[Order]:
        rows = self._query(f"{ORDERS} WHERE o.status = ? ORDER BY o.listing_id",
                           (OrderStatus.OPEN.value,))  # fmt: skip
        return [_order(r) for r in rows]

    def order(self, listing_id: int) -> Order | None:
        rows = self._query(f"{ORDERS} WHERE o.listing_id = ?", (listing_id,))
        return _order(rows[0]) if rows else None

    def record_post(
        self,
        listing_id: int,
        side: str,
        diamonds: int,
        gold: int,
        lot_id: int | None,
        created_ms: int,
        expires_ms: int,
        pivot: bool,
        at: float,
        parts: Sequence[tuple[int, int]] = (),
        origin: str | None = None,
    ) -> int:
        """Ordem postada e confirmada pelo jogo. Devolve o lote dela (criado na compra com ouro
        novo, com `origin` ou "compra"; separado do lote de estoque quando a venda é só uma parte
        dele; junção dos lotes de `parts` quando a venda junta vários, 13/12)."""
        with self._tx() as c:
            if side == "venda" and parts:
                target = self._join_lots(c, parts, diamonds, at)
                c.execute("UPDATE lots SET state = ?, listing_id = ? WHERE id = ?",
                          (LotState.SELLING.value, listing_id, target))  # fmt: skip
            elif side == "venda":
                lot = self._lot_row(c, lot_id)
                if lot is None or lot["state"] != LotState.STOCK.value:
                    raise ValueError("venda sem lote em estoque")
                if int(lot["diamonds"]) < diamonds:
                    raise ValueError("lote menor que a venda")
                if int(lot["diamonds"]) == diamonds:
                    c.execute(
                        "UPDATE lots SET state = ?, listing_id = ?, updated_at = ? WHERE id = ?",
                        (LotState.SELLING.value, listing_id, at, lot["id"]),
                    )
                    target = int(lot["id"])
                else:
                    c.execute(
                        "UPDATE lots SET diamonds = diamonds - ?, updated_at = ? WHERE id = ?",
                        (diamonds, at, lot["id"]),
                    )
                    target = self._insert_lot(c, diamonds, LotState.SELLING, lot["cost_unit"],
                                              f"parte do lote {lot['id']}", at)  # fmt: skip
                    c.execute("UPDATE lots SET listing_id = ?, sale_unit = ? WHERE id = ?",
                              (listing_id, lot["sale_unit"], target))  # fmt: skip
            elif lot_id is not None and (lot := self._lot_row(c, lot_id)) is not None:
                # Recompra (ou reposição de uma compra): o lote espera cristal.
                if lot["state"] != LotState.BUYING.value or lot["listing_id"] is not None:
                    raise ValueError("recompra sem lote comprando livre")
                c.execute("UPDATE lots SET listing_id = ?, updated_at = ? WHERE id = ?",
                          (listing_id, at, lot_id))  # fmt: skip
                target = lot_id
            else:
                # Ouro novo (ou a reposição de uma compra de ouro novo, cujo lote saiu no cancelar).
                target = self._insert_lot(c, diamonds, LotState.BUYING, None, origin or "compra",
                                          at)  # fmt: skip
                c.execute("UPDATE lots SET listing_id = ? WHERE id = ?", (listing_id, target))
            c.execute(
                "INSERT INTO orders (listing_id, kind, side, diamonds, gold, lot_id, status, "
                "created_ms, expires_ms, pivot) VALUES (?, 'cambio', ?, ?, ?, ?, ?, ?, ?, ?)",
                (listing_id, side, diamonds, gold, target, OrderStatus.OPEN.value, created_ms,
                 expires_ms, int(pivot)),
            )  # fmt: skip
            return target

    def record_sold(self, listing_id: int, at: float, crystal_profit: bool = False) -> str | None:
        """A contraparte levou a ordem. Venda: fecha o ciclo (lucro medido em ouro contra o custo) e
        o lote espera a recompra. Compra: o lote volta ao estoque com o custo novo e o tamanho que
        tinha; o cristal a mais da recompra com o ouro da venda vai para o lote "lucro em cristal"
        e, com `crystal_profit`, o ouro que ela não gastou fica de crédito no lote (sem ele, vira
        ouro de giro). None se não é ordem aberta."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM orders WHERE listing_id = ? AND status = ?",
                            (listing_id, OrderStatus.OPEN.value)).fetchone()  # fmt: skip
            if row is None:
                return None
            side = str(row["side"])
            c.execute("UPDATE orders SET status = ?, closed_at = ? WHERE listing_id = ?",
                      (OrderStatus.SOLD.value, at, listing_id))  # fmt: skip
            lot = self._lot_row(c, row["lot_id"])
            if lot is not None:
                self._settle(c, lot, side, int(row["diamonds"]), int(row["gold"]),
                             bool(row["pivot"]), at, crystal_profit)  # fmt: skip
            return side

    def _settle(
        self, c: sqlite3.Connection, lot: sqlite3.Row, side: str, diamonds: int, gold: int,
        pivot: bool, at: float, crystal_profit: bool,
    ) -> None:  # fmt: skip
        """O lote depois que `diamonds`💎 dele foram trocados por `gold`: a venda fecha o ciclo e
        espera a recompra; a compra volta ao estoque."""
        unit = gold // diamonds
        if side == "venda":
            cost = int(lot["cost_unit"] or unit)
            c.execute(
                "INSERT INTO cycles (lot_id, diamonds, buy_unit, sell_unit, profit_gold, "
                "pivot, closed_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (lot["id"], diamonds, cost, unit, (unit - cost) * diamonds, int(pivot), at),
            )
            c.execute(
                "UPDATE lots SET state = ?, sale_unit = ?, listing_id = NULL, "
                "flag_since = NULL, updated_at = ? WHERE id = ?",
                (LotState.BUYING.value, unit, at, lot["id"]),
            )
            return
        kept = min(diamonds, int(lot["diamonds"]))
        credit = 0
        if crystal_profit and lot["sale_unit"] is not None:
            budget = int(lot["sale_unit"]) * int(lot["diamonds"]) + int(lot["credit_gold"])
            credit = max(0, budget - gold)
        elif crystal_profit and lot["origin"] == PROFIT_BUY_ORIGIN and lot["sale_unit"] is None:
            # A compra do lucro em cristal encheu: o ouro dela sai do crédito dos lotes.
            self._spend_credit(c, gold, int(lot["id"]), at)
        c.execute(
            "UPDATE lots SET state = ?, diamonds = ?, cost_unit = ?, credit_gold = ?, "
            "listing_id = NULL, flag_since = NULL, updated_at = ? WHERE id = ?",
            (LotState.STOCK.value, kept, unit, credit, at, lot["id"]),
        )
        if diamonds > kept:
            self._add_profit_crystal(c, diamonds - kept, unit, at)

    def _settle_part(
        self, c: sqlite3.Connection, order: sqlite3.Row, lot: sqlite3.Row, at: float,
        crystal_profit: bool,
    ) -> sqlite3.Row | None:  # fmt: skip
        """A ordem acabou com uma parte trocada: a parte sai do lote para um lote novo, que fecha
        como vendido ou comprado pelos números dela. Devolve o lote com o resto, que fica com o id
        (a repostagem aponta para ele) e com o crédito, como em `_join_lots`; None se não sobrou
        nada nele."""
        done, paid, _ = _parts(c, int(order["listing_id"]))
        if not done:
            return lot
        side = str(order["side"])
        diamonds, gold = (done, paid) if side == "venda" else (paid, done)
        pivot = bool(order["pivot"])
        if diamonds >= int(lot["diamonds"]):
            self._settle(c, lot, side, diamonds, gold, pivot, at, crystal_profit)
            return None
        # A compra com ouro novo mantém a origem: é ela que diz se foi a do lucro em cristal.
        fresh = lot["sale_unit"] is None and lot["cost_unit"] is None
        origin = lot["origin"] if fresh else f"parte do lote {lot['id']}"
        cur = c.execute(
            "INSERT INTO lots (diamonds, state, cost_unit, sale_unit, origin, opened_at, "
            "updated_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
            (diamonds, lot["state"], lot["cost_unit"], lot["sale_unit"], origin, at, at),
        )
        part = self._lot_row(c, cur.lastrowid)
        assert part is not None
        self._settle(c, part, side, diamonds, gold, pivot, at, crystal_profit)
        if fresh:  # o lote da ordem vai sumir (nunca teve cristal): ela fica com o que comprou
            c.execute("UPDATE orders SET lot_id = ? WHERE listing_id = ?",
                      (part["id"], order["listing_id"]))  # fmt: skip
        # A parte recomprada acima do que a venda rendeu gasta crédito do lote, como a inteira.
        over = 0
        if crystal_profit and side == "compra" and lot["sale_unit"] is not None:
            over = max(0, gold - int(lot["sale_unit"]) * diamonds)
        c.execute("UPDATE lots SET diamonds = diamonds - ?, credit_gold = MAX(0, credit_gold - ?), "
                  "updated_at = ? WHERE id = ?", (diamonds, over, at, lot["id"]))  # fmt: skip
        return self._lot_row(c, lot["id"])

    @staticmethod
    def _spend_credit(c: sqlite3.Connection, gold: int, skip: int, at: float) -> int:
        """Tira `gold` do crédito dos lotes, dos maiores créditos para os menores. Devolve o que
        tirou (menos que `gold` se o crédito já não cobre: o resto saiu do ouro de giro)."""
        left = gold
        rows = c.execute("SELECT id, credit_gold FROM lots WHERE credit_gold > 0 AND id != ? "
                         "ORDER BY credit_gold DESC, id", (skip,)).fetchall()  # fmt: skip
        for row in rows:
            if left <= 0:
                break
            take = min(left, int(row["credit_gold"]))
            c.execute("UPDATE lots SET credit_gold = credit_gold - ?, updated_at = ? WHERE id = ?",
                      (take, at, row["id"]))  # fmt: skip
            left -= take
        return gold - left

    def _join_lots(
        self, c: sqlite3.Connection, parts: Sequence[tuple[int, int]], diamonds: int, at: float
    ) -> int:
        """Junta `parts` ((lote, 💎) do estoque) num lote novo de `diamonds`💎, com o custo médio
        arredondado para cima e o crédito dos lotes que saem inteiros. O lote que sai inteiro some
        (as ordens antigas dele passam para o novo); o que sai em parte encolhe e fica com o
        crédito. ValueError (a transação volta inteira) se alguma parte não existe mais."""
        if sum(n for _, n in parts) != diamonds or any(n <= 0 for _, n in parts):
            raise ValueError("partes não somam a venda")
        if len({lot_id for lot_id, _ in parts}) != len(parts):
            raise ValueError("lote repetido na junção")
        rows = []
        for lot_id, n in parts:
            row = self._lot_row(c, lot_id)
            if row is None or row["state"] != LotState.STOCK.value or row["cost_unit"] is None:
                raise ValueError(f"lote {lot_id} não está em estoque")
            if int(row["diamonds"]) < n:
                raise ValueError(f"lote {lot_id} menor que a parte")
            rows.append((row, n))
        cost = -(-sum(int(row["cost_unit"]) * n for row, n in rows) // diamonds)
        names = ", ".join(str(row["id"]) for row, _ in rows)
        target = self._insert_lot(c, diamonds, LotState.STOCK, cost, f"junção dos lotes {names}",
                                  at)  # fmt: skip
        credit = 0
        for row, n in rows:
            if int(row["diamonds"]) == n:
                credit += int(row["credit_gold"])
                c.execute("UPDATE orders SET lot_id = ? WHERE lot_id = ?", (target, row["id"]))
                c.execute("DELETE FROM lots WHERE id = ?", (row["id"],))
            else:
                c.execute("UPDATE lots SET diamonds = diamonds - ?, updated_at = ? WHERE id = ?",
                          (n, at, row["id"]))  # fmt: skip
        c.execute("UPDATE lots SET credit_gold = ? WHERE id = ?", (credit, target))
        return target

    def record_take(
        self,
        listing_id: int,
        side: str,
        diamonds: int,
        gold: int,
        parts: Sequence[tuple[int, int]],
        at: float,
    ) -> int:
        """O robô tomou a ordem de outro jogador (ordem cruzada, 13/12). `side` é o lado do robô.
        Compra (levou a venda dele): abre um lote em estoque com o custo dela (arredondado para
        cima). Venda (vendeu no lance dele): junta `parts` do estoque, fecha o ciclo como uma venda
        e o lote espera a recompra. A ordem dele fica em `orders` (`TAKE_KIND`), já fechada.
        Devolve o lote."""
        if diamonds <= 0 or gold <= 0:
            raise ValueError("tomada sem quantidade")
        with self._tx() as c:
            if side == "compra":
                target = self._insert_lot(c, diamonds, LotState.STOCK, -(-gold // diamonds),
                                          TAKE_ORIGIN, at)  # fmt: skip
            elif side == "venda":
                target = self._join_lots(c, parts, diamonds, at)
                lot = self._lot_row(c, target)
                assert lot is not None
                unit = gold // diamonds
                cost = int(lot["cost_unit"])
                c.execute(
                    "INSERT INTO cycles (lot_id, diamonds, buy_unit, sell_unit, profit_gold, "
                    "pivot, closed_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                    (target, diamonds, cost, unit, gold - cost * diamonds, at),
                )
                c.execute("UPDATE lots SET state = ?, sale_unit = ?, listing_id = NULL, "
                          "updated_at = ? WHERE id = ?",
                          (LotState.BUYING.value, unit, at, target))  # fmt: skip
            else:
                raise ValueError(f"lado desconhecido: {side}")
            c.execute(
                "INSERT INTO orders (listing_id, kind, side, diamonds, gold, lot_id, status, "
                "created_ms, expires_ms, closed_at, pivot) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, 0, ?, 0)",
                (listing_id, TAKE_KIND, side, diamonds, gold, target, OrderStatus.SOLD.value,
                 int(at * 1000), at),
            )  # fmt: skip
            return target

    def _add_profit_crystal(self, c: sqlite3.Connection, diamonds: int, unit: int,
                            at: float) -> None:  # fmt: skip
        """Junta o cristal de lucro no lote "lucro em cristal" em estoque (custo médio, arredondado
        para cima: o piso da venda nunca fica abaixo do que custou); sem ele, abre um."""
        row = c.execute(
            "SELECT id, diamonds, cost_unit FROM lots WHERE origin = ? AND state = ? "
            "ORDER BY id LIMIT 1",
            (PROFIT_ORIGIN, LotState.STOCK.value),
        ).fetchone()
        if row is None:
            self._insert_lot(c, diamonds, LotState.STOCK, unit, PROFIT_ORIGIN, at)
            return
        have = int(row["diamonds"])
        cost = int(row["cost_unit"] or unit)
        total = have + diamonds
        mean = -(-(have * cost + diamonds * unit) // total)
        c.execute("UPDATE lots SET diamonds = ?, cost_unit = ?, updated_at = ? WHERE id = ?",
                  (total, mean, at, row["id"]))  # fmt: skip

    def rebuy_gain(self, listing_id: int) -> int:
        """💎 de lucro em cristal que a compra (já fechada) trouxe: a compra do lucro em cristal
        inteira (13/12) ou, nas recompras de antes, o que ela trouxe além do lote."""
        rows = self._query(
            "SELECT o.diamonds - l.diamonds AS gain, o.diamonds AS n, l.origin, l.sale_unit "
            "FROM orders o JOIN lots l ON l.id = o.lot_id "
            "WHERE o.listing_id = ? AND o.side = 'compra' AND o.status = ?",
            (listing_id, OrderStatus.SOLD.value),
        )
        if not rows:
            return 0
        row = rows[0]
        if row["sale_unit"] is None:
            return int(row["n"]) if row["origin"] == PROFIT_BUY_ORIGIN else 0
        return max(0, int(row["gain"]))

    def record_closed(self, listing_id: int, at: float, crystal_profit: bool = False) -> bool:
        """Cancelada ou vencida: o lote volta (venda -> estoque; recompra -> esperando; compra
        com ouro novo -> some, porque nunca teve cristal). A que já tinha trocado uma parte fecha a
        parte antes (`_settle_part`), com o `crystal_profit` de `record_sold`, e só o resto
        volta."""
        with self._tx() as c:
            row = c.execute("SELECT * FROM orders WHERE listing_id = ? AND status = ?",
                            (listing_id, OrderStatus.OPEN.value)).fetchone()  # fmt: skip
            if row is None:
                return False
            c.execute("UPDATE orders SET status = ?, closed_at = ? WHERE listing_id = ?",
                      (OrderStatus.CLOSED.value, at, listing_id))  # fmt: skip
            lot = self._lot_row(c, row["lot_id"])
            if lot is not None:
                lot = self._settle_part(c, row, lot, at, crystal_profit)
            if lot is None:
                return True
            if row["side"] == "venda":
                c.execute("UPDATE lots SET state = ?, listing_id = NULL, updated_at = ? "
                          "WHERE id = ?", (LotState.STOCK.value, at, lot["id"]))  # fmt: skip
            elif lot["sale_unit"] is None and lot["cost_unit"] is None:
                # A ordem fechada fica no histórico sem o lote (que nunca teve cristal).
                c.execute("UPDATE orders SET lot_id = NULL WHERE lot_id = ?", (lot["id"],))
                c.execute("DELETE FROM lots WHERE id = ?", (lot["id"],))
            else:
                c.execute("UPDATE lots SET listing_id = NULL, updated_at = ? WHERE id = ?",
                          (at, lot["id"]))  # fmt: skip
            return True

    # --- materiais (anúncios de Pedra e pedidos de chave do robô) --------------------------------

    def record_good(
        self, kind: str, game_id: int, def_id: str, quantity: int, unit: int, created_ms: int,
        expires_ms: int,
    ) -> bool:  # fmt: skip
        """Anúncio ou pedido criado e confirmado pelo jogo. False se já estava no livro."""
        with self._tx() as c:
            cur = c.execute(
                "INSERT OR IGNORE INTO goods (kind, game_id, def_id, quantity, unit_price, status, "
                "created_ms, expires_ms) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (kind, game_id, def_id, quantity, unit, OrderStatus.OPEN.value, created_ms,
                 expires_ms),
            )  # fmt: skip
            return cur.rowcount == 1

    def close_good(self, kind: str, game_id: int, status: OrderStatus, at: float) -> bool:
        """Vendido/atendido ou fechado (cancelado, vencido). False se não estava aberto."""
        with self._tx() as c:
            cur = c.execute(
                "UPDATE goods SET status = ?, closed_at = ? WHERE kind = ? AND game_id = ? "
                "AND status = ?",
                (status.value, at, kind, game_id, OrderStatus.OPEN.value),
            )
            return cur.rowcount == 1

    def open_goods(self, kind: str) -> list[Good]:
        rows = self._query(
            "SELECT * FROM goods WHERE kind = ? AND status = ? ORDER BY game_id",
            (kind, OrderStatus.OPEN.value),
        )
        return [
            Good(str(r["kind"]), int(r["game_id"]), str(r["def_id"]), int(r["quantity"]),
                 int(r["unit_price"]), OrderStatus(r["status"]), int(r["created_ms"]),
                 int(r["expires_ms"]))
            for r in rows
        ]  # fmt: skip

    def closed_goods_quantity(self, kind: str, def_id: str, since: float) -> int:
        """Quanto havia nos anúncios ou pedidos do robô de `def_id` fechados (cancelados, vencidos)
        desde `since`. O que sobrou neles volta pelo correio (21/12: a guarda das pedras não conta
        como entrada a pedra que volta)."""
        rows = self._query(
            "SELECT COALESCE(SUM(quantity), 0) AS n FROM goods WHERE kind = ? AND def_id = ? "
            "AND status = ? AND closed_at >= ?",
            (kind, def_id, OrderStatus.CLOSED.value, since),
        )
        return int(rows[0]["n"])

    # --- guarda das pedras (21/12) ---------------------------------------------------------------

    def stone_guard(self) -> tuple[float, int, float, frozenset[int]] | None:
        """(guarda, bolsa + anunciadas, hora, anúncios do robô contados) da última olhada que
        gravou; None = nunca gravou."""
        raw = self.meta(STONE_GUARD_KEY)
        if raw is None:
            return None
        data = json.loads(raw)
        ids = frozenset(int(x) for x in data.get("ids", []))
        return float(data["kept"]), int(data["seen"]), float(data["at"]), ids

    def set_stone_guard(self, kept: float, seen: int, at: float, ids: Sequence[int]) -> None:
        value = json.dumps({"kept": kept, "seen": seen, "at": at, "ids": sorted(ids)})
        with self._tx() as c:
            c.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                      (STONE_GUARD_KEY, value))  # fmt: skip

    def robot_sold(self, kind: str, def_id: str, since: float) -> list[tuple[float, int]]:
        """(hora, quantidade) das vendas dos anúncios do robô de `def_id` depois de `since`."""
        rows = self._query(
            "SELECT at, quantity FROM fills WHERE robot = 1 AND kind = ? AND def_id = ? "
            "AND at > ? ORDER BY at LIMIT ?",
            (kind, def_id, since, HISTORY_LIMIT),
        )
        return [(float(r["at"]), int(r["quantity"])) for r in rows]

    def stone_points(self, since: float) -> list[tuple[float, int, int]]:
        """(hora, pedras na bolsa, anunciadas pelo robô) de cada olhada desde `since`."""
        rows = self._query(
            "SELECT at, stones, listed_stones FROM wallet WHERE at >= ? AND stones IS NOT NULL "
            "AND listed_stones IS NOT NULL ORDER BY at LIMIT ?",
            (since, HISTORY_LIMIT),
        )
        return [(float(r["at"]), int(r["stones"]), int(r["listed_stones"])) for r in rows]

    def recent_activity(self, since: float) -> Activity:
        """O que o robô fez no câmbio desde `since` (teto por hora da trava e guerra de +1 do
        motor). Lido do livro, não da memória: sobrevive a deploy e reinício (30/11). Ordem
        fechada sem fill conta como cancelamento (a vencida também; é rara e o erro é para o lado
        seguro). Reposição = fechada + postada de novo no mesmo lado e tamanho."""
        posts = {
            (str(r["side"]), int(r["diamonds"])): int(r["n"])
            for r in self._query(
                "SELECT side, diamonds, COUNT(*) AS n FROM orders WHERE kind = 'cambio' "
                "AND created_ms >= ? GROUP BY side, diamonds",
                (int(since * 1000),),
            )
        }
        closes = {
            (str(r["side"]), int(r["diamonds"])): int(r["n"])
            for r in self._query(
                "SELECT side, diamonds, COUNT(*) AS n FROM orders WHERE kind = 'cambio' "
                "AND status = ? AND closed_at >= ? GROUP BY side, diamonds",
                (OrderStatus.CLOSED.value, since),
            )
        }
        moves = {key: min(n, closes[key]) for key, n in posts.items() if key in closes}
        return Activity(
            actions=sum(posts.values()) + sum(closes.values()),
            cancels=sum(closes.values()),
            moves=moves,
        )

    def pivots_since(self, since: float) -> dict[str, int]:
        rows = self._query(
            "SELECT side, COUNT(*) AS n FROM orders WHERE pivot = 1 AND created_ms >= ? "
            "GROUP BY side",
            (int(since * 1000),),
        )
        return {str(r["side"]): int(r["n"]) for r in rows}

    @staticmethod
    def _lot_row(c: sqlite3.Connection, lot_id: int | None) -> sqlite3.Row | None:
        if lot_id is None:
            return None
        row: sqlite3.Row | None = c.execute("SELECT * FROM lots WHERE id = ?", (lot_id,)).fetchone()
        return row

    # --- masmorras -------------------------------------------------------------------------------

    def record_run(
        self,
        at: float,
        dungeon: str,
        outcome: str,
        seconds: float,
        keys_before: int | None,
        keys_after: int | None,
        stones: int,
        loot: str,
    ) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO dungeon_runs (at, dungeon, outcome, seconds, keys_before, "
                "keys_after, stones, loot) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (at, dungeon, outcome, seconds, keys_before, keys_after, stones, loot[:300]),
            )

    def runs(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM dungeon_runs ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)
        )
        return [dict(r) for r in rows]

    def runs_summary(self, since: float) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT dungeon, COUNT(*) AS runs, SUM(stones) AS stones, "
            "SUM(CASE WHEN outcome = 'portal' THEN 1 ELSE 0 END) AS portals "
            "FROM dungeon_runs WHERE at >= ? GROUP BY dungeon ORDER BY runs DESC",
            (since,),
        )
        return [dict(r) for r in rows]

    # --- preços ----------------------------------------------------------------------------------

    def record_prices(self, at: float, best_ask: int | None, best_bid: int | None) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO prices (at, best_ask, best_bid) VALUES (?, ?, ?)",
                (at, best_ask, best_bid),
            )
            c.execute("DELETE FROM prices WHERE at < ?", (at - PRICES_KEEP_S,))

    def record_wallet(self, point: WalletPoint) -> None:
        """Saldo da conta numa olhada e o que está preso nas ordens do robô (compras de câmbio,
        vendas de câmbio e pedidos de chave): o patrimônio é a soma, a preço do momento."""
        with self._tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO wallet (at, gold, diamonds, bid_gold, ask_diamonds, "
                "request_gold, stones, keys, listed_stones) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (point.at, point.gold, point.diamonds, point.bid_gold, point.ask_diamonds,
                 point.request_gold, point.stones, point.keys, point.listed_stones),
            )  # fmt: skip
            c.execute("DELETE FROM wallet WHERE at < ?", (point.at - WALLET_KEEP_S,))

    def wallet_points(self, since: float) -> list[WalletPoint]:
        rows = self._query(
            "SELECT * FROM wallet WHERE at >= ? ORDER BY at LIMIT ?", (since, WALLET_POINTS_MAX)
        )
        return [
            WalletPoint(float(r["at"]), int(r["gold"]), int(r["diamonds"]), int(r["bid_gold"]),
                        int(r["ask_diamonds"]), int(r["request_gold"]),
                        None if r["stones"] is None else int(r["stones"]),
                        None if r["keys"] is None else int(r["keys"]),
                        int(r["listed_stones"] or 0))
            for r in rows
        ]  # fmt: skip

    def prices(self, since: float) -> list[PricePoint]:
        rows = self._query(
            "SELECT at, best_ask, best_bid FROM prices WHERE at >= ? ORDER BY at", (since,)
        )
        return [PricePoint(float(r["at"]), r["best_ask"], r["best_bid"]) for r in rows]

    def sell_units(self, since: float) -> list[int]:
        """Preço por 💎 das vendas de cristal do robô desde `since` (teto do ouro novo)."""
        rows = self._query(
            "SELECT sell_unit FROM cycles WHERE closed_at >= ? ORDER BY closed_at", (since,)
        )
        return [int(r["sell_unit"]) for r in rows]

    # --- decisões --------------------------------------------------------------------------------

    def record_decision(
        self,
        at: float,
        mode: str,
        source: str,
        plan: Sequence[dict[str, Any]],
        refused: Sequence[dict[str, Any]],
        notes: Sequence[str],
    ) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO decisions (at, mode, source, plan, refused, notes) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                (at, mode, source, _dumps(plan), _dumps(refused), _dumps(notes)),
            )
            c.execute(
                "DELETE FROM decisions WHERE id <= ?",
                (int(cur.lastrowid or 0) - DECISIONS_KEEP,),
            )
            return int(cur.lastrowid or 0)

    def decisions(self, limit: int = 20) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM decisions ORDER BY id DESC LIMIT ?", (max(1, min(limit, 200)),)
        )
        out = []
        for r in rows:
            item = dict(r)
            for key in ("plan", "refused", "notes"):
                item[key] = json.loads(item[key])
            out.append(item)
        return out

    def record_pause(self, pause: Pause) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO pauses (started_at, ended_at, causes) VALUES (?, ?, ?)",
                (pause.start, pause.end, json.dumps(pause.causes, ensure_ascii=False)),
            )
            c.execute("DELETE FROM pauses WHERE ended_at < ?", (pause.end - PAUSES_KEEP_S,))

    def pauses(self, since: float) -> list[Pause]:
        """As pausas que terminaram desde `since`, da mais nova para a mais antiga."""
        rows = self._query("SELECT * FROM pauses WHERE ended_at >= ? ORDER BY started_at DESC "
                           "LIMIT ?", (since, PAUSES_MAX))  # fmt: skip
        return [Pause(float(r["started_at"]), float(r["ended_at"]), json.loads(r["causes"]))
                for r in rows]  # fmt: skip

    def exchange_result(self, now: float, days: Sequence[int] = (1, 7)) -> ExchangeResult:
        """O que o câmbio do robô deixou na conta, nas duas moedas (25/12). Só o que o jogo encheu
        das ordens dele, com as partes das que seguem abertas ou fecharam sem encher: 💎 comprado
        menos vendido, ouro recebido menos pago. O que o dono gasta ou põe por fora não entra.
        Difere de `profit`, que conta o ouro da volta já na venda, antes de recomprar, e não vê o
        que virou 💎."""

        def net(since: float) -> tuple[int, int]:
            row = self._query(TRADED, (since,))[0]
            return int(row["diamonds"]), int(row["gold"])

        first = self._query(TRADED, (0.0,))[0]["first"]
        price = self._query("SELECT at, best_ask, best_bid FROM prices WHERE best_ask IS NOT NULL "
                            "AND best_bid IS NOT NULL ORDER BY at DESC LIMIT 1")  # fmt: skip
        lots, orders = self.lots(), self.open_orders()
        # Vendido que espera a recompra: o que falta das recompras e a parte vendida das ordens de
        # venda ainda abertas (só é recomprada quando a ordem acabar).
        waiting = [(lot.open_diamonds, lot.open_diamonds * lot.sale_unit) for lot in lots
                   if lot.state is LotState.BUYING and lot.sale_unit is not None]  # fmt: skip
        waiting += [(lot.traded, lot.traded_gold) for lot in lots if lot.state is LotState.SELLING]
        fresh = {lot.id for lot in lots
                 if lot.sale_unit is None and lot.origin != PROFIT_BUY_ORIGIN}  # fmt: skip
        buying = [o for o in orders if o.side == "compra" and o.lot_id in fresh]
        return ExchangeResult(
            since=None if first is None else float(first),
            price=(int(price[0]["best_ask"]) + int(price[0]["best_bid"])) // 2 if price else None,
            periods=(*((d, *net(now - d * 86_400)) for d in days), (None, *net(0.0))),
            waiting_diamonds=sum(n for n, _ in waiting),
            waiting_gold=sum(gold for _, gold in waiting),
            selling_diamonds=sum(o.diamonds for o in orders if o.side == "venda"),
            buying_diamonds=sum(o.diamonds for o in buying),
            buying_gold=sum(o.gold for o in buying),
            credit_gold=sum(lot.credit_gold for lot in lots),
        )

    def profit(self) -> dict[str, int]:
        """Lucro em ouro dos ciclos fechados (o relatório separa ouro e cristal). Conta o ouro na
        venda: o que o dono vê como lucro é `exchange_result`."""
        row = self._query(
            "SELECT COUNT(*) AS n, COALESCE(SUM(profit_gold), 0) AS gold FROM cycles"
        )[0]
        return {"cycles": int(row["n"]), "gold": int(row["gold"])}

    def cycles_since(self, since: float, limit: int = 500) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT lot_id, diamonds, buy_unit, sell_unit, profit_gold, pivot, closed_at "
            "FROM cycles WHERE closed_at >= ? ORDER BY closed_at DESC LIMIT ?",
            (since, max(1, min(limit, 2000))),
        )
        return [dict(r) for r in rows]

    def robot_fill_times(self, since: float) -> list[float]:
        """Hora da última venda de cada ordem de câmbio do robô desde `since` (gatilho de varredura
        do cérebro). Uma por ordem: as partes de uma só não são várias ordens enchendo."""
        rows = self._query(
            "SELECT MAX(at) AS at FROM fills WHERE robot = 1 AND kind = ? AND at >= ? "
            "GROUP BY listing_id ORDER BY at LIMIT 200",
            (EXCHANGE, since),
        )
        return [float(r["at"]) for r in rows]

    # --- cérebro (F5) ------------------------------------------------------------------------

    def record_llm_call(self, call: LlmCall) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO llm_calls (at, category, triggers, model, effort, input_tokens, "
                "output_tokens, cache_read, cache_write, latency_ms, cost_usd, request_id, "
                "stop_reason, error, advice, status) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (call.at, call.category, _dumps(list(call.triggers)), call.model, call.effort,
                 call.input_tokens, call.output_tokens, call.cache_read, call.cache_write,
                 call.latency_ms, call.cost_usd, call.request_id, call.stop_reason, call.error,
                 None if call.advice is None else _dumps(call.advice), call.status),
            )  # fmt: skip
            return int(cur.lastrowid or 0)

    def llm_cost_since(self, since: float) -> float:
        row = self._query(
            "SELECT COALESCE(SUM(cost_usd), 0) AS usd FROM llm_calls WHERE at >= ?", (since,)
        )[0]
        return float(row["usd"])

    def llm_count_since(self, since: float, categories: Sequence[str] = ()) -> int:
        if categories:
            marks = ",".join("?" for _ in categories)
            sql = f"SELECT COUNT(*) AS n FROM llm_calls WHERE at >= ? AND category IN ({marks})"  # noqa: S608 - só placeholders
            row = self._query(sql, (since, *categories))[0]
        else:
            row = self._query("SELECT COUNT(*) AS n FROM llm_calls WHERE at >= ?", (since,))[0]
        return int(row["n"])

    def last_llm_at(self, categories: Sequence[str]) -> float | None:
        marks = ",".join("?" for _ in categories)
        sql = f"SELECT MAX(at) AS at FROM llm_calls WHERE category IN ({marks})"  # noqa: S608 - só placeholders
        row = self._query(sql, tuple(categories))[0]
        return None if row["at"] is None else float(row["at"])

    def llm_calls(self, limit: int = 10) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM llm_calls ORDER BY id DESC LIMIT ?", (max(1, min(limit, 100)),)
        )
        return [_llm_row(r) for r in rows]

    def llm_call(self, call_id: int) -> dict[str, Any] | None:
        rows = self._query("SELECT * FROM llm_calls WHERE id = ?", (call_id,))
        return _llm_row(rows[0]) if rows else None

    def set_llm_status(self, call_id: int, status: str, at: float, only_from: str = "") -> bool:
        """Muda o estado da chamada; com `only_from`, só se ela ainda estiver nele."""
        with self._tx() as c:
            if only_from:
                cur = c.execute(
                    "UPDATE llm_calls SET status = ?, decided_at = ? WHERE id = ? AND status = ?",
                    (status, at, call_id, only_from),
                )
            else:
                cur = c.execute(
                    "UPDATE llm_calls SET status = ?, decided_at = ? WHERE id = ?",
                    (status, at, call_id),
                )
            return cur.rowcount > 0

    def expire_advice(self, before: float, at: float) -> int:
        """Conselho sem resposta do dono desde `before` vence (o mercado já mudou)."""
        with self._tx() as c:
            cur = c.execute(
                "UPDATE llm_calls SET status = 'vencido', decided_at = ? "
                "WHERE status = 'conselho' AND at < ?",
                (at, before),
            )
            return cur.rowcount

    def add_knobs(self, rows: Sequence[KnobRow]) -> None:
        with self._tx() as c:
            c.executemany(
                "INSERT INTO brain_knobs (call_id, kind, target, value, at, until) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                [(r.call_id, r.kind, r.target, r.value, r.at, r.until) for r in rows],
            )

    def knobs_since(self, since: float) -> list[KnobRow]:
        """Ajustes que ainda valiam em `since` ou começaram depois (os em vigor e a medição)."""
        rows = self._query(
            "SELECT * FROM brain_knobs WHERE until > ? ORDER BY at, id LIMIT 2000", (since,)
        )
        return [
            KnobRow(str(r["kind"]), str(r["target"]),
                    None if r["value"] is None else float(r["value"]), float(r["at"]),
                    float(r["until"]), None if r["call_id"] is None else int(r["call_id"]))
            for r in rows
        ]  # fmt: skip

    def end_knobs(self, at: float) -> int:
        """Desfaz os ajustes em vigor (o dono, pelo painel)."""
        with self._tx() as c:
            cur = c.execute("UPDATE brain_knobs SET until = ? WHERE until > ?", (at, at))
            return cur.rowcount

    def modal_rules(self) -> list[tuple[str, str, str, str, str]]:
        rows = self._query(
            "SELECT cls, label, name, title, place FROM modal_rules ORDER BY id LIMIT 200"
        )
        return [
            (str(r["cls"]), str(r["label"]), str(r["name"]), str(r["title"]), str(r["place"]))
            for r in rows
        ]

    def add_modal_rule(
        self,
        cls: str,
        label: str,
        name: str,
        title: str,
        at: float,
        call_id: int | None,
        place: str = "acoes",
    ) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT INTO modal_rules (cls, label, name, title, at, call_id, place) "
                "VALUES (?, ?, ?, ?, ?, ?, ?)",
                (cls, label, name, title, at, call_id, place),
            )

    def add_question(self, at: float, question: str) -> int:
        with self._tx() as c:
            cur = c.execute(
                "INSERT INTO brain_questions (at, question) VALUES (?, ?)", (at, question)
            )
            return int(cur.lastrowid or 0)

    def pending_question(self) -> tuple[int, str] | None:
        rows = self._query(
            "SELECT id, question FROM brain_questions WHERE answered_at IS NULL ORDER BY id LIMIT 1"
        )
        return (int(rows[0]["id"]), str(rows[0]["question"])) if rows else None

    def answer_question(self, question_id: int, call_id: int | None, at: float) -> None:
        with self._tx() as c:
            c.execute(
                "UPDATE brain_questions SET call_id = ?, answered_at = ? WHERE id = ?",
                (call_id, at, question_id),
            )

    def brain_marks(self) -> dict[str, float]:
        rows = self._query("SELECT key, at FROM brain_marks LIMIT 500")
        return {str(r["key"]): float(r["at"]) for r in rows}

    def set_brain_marks(self, keys: Sequence[str], at: float) -> None:
        with self._tx() as c:
            c.executemany(
                "INSERT OR REPLACE INTO brain_marks (key, at) VALUES (?, ?)",
                [(key, at) for key in keys],
            )


def _llm_row(r: sqlite3.Row) -> dict[str, Any]:
    item = dict(r)
    item["triggers"] = json.loads(item["triggers"] or "[]")
    item["advice"] = None if item["advice"] is None else json.loads(item["advice"])
    return item


def _lot(r: sqlite3.Row, order: Order | None = None) -> Lot:
    return Lot(
        id=int(r["id"]),
        diamonds=int(r["diamonds"]),
        state=LotState(r["state"]),
        cost_unit=None if r["cost_unit"] is None else int(r["cost_unit"]),
        sale_unit=None if r["sale_unit"] is None else int(r["sale_unit"]),
        listing_id=None if r["listing_id"] is None else int(r["listing_id"]),
        origin=str(r["origin"]),
        flag_since=None if r["flag_since"] is None else float(r["flag_since"]),
        opened_at=float(r["opened_at"]),
        updated_at=float(r["updated_at"]),
        credit_gold=int(r["credit_gold"] or 0),
        traded=0 if order is None else order.traded_diamonds,
        traded_gold=0 if order is None else order.traded_gold,
    )


def _sides(row: sqlite3.Row) -> tuple[int, int]:
    """(quantidade, total) da ordem inteira na unidade do anúncio do jogo."""
    diamonds, gold = int(row["diamonds"]), int(row["gold"])
    return (diamonds, gold) if row["side"] == "venda" else (gold, diamonds)


def _parts(c: sqlite3.Connection, listing_id: int) -> tuple[int, int, int | None]:
    """(quantidade, total, o que restava depois da última) das partes já gravadas da ordem."""
    row = c.execute(
        "SELECT COALESCE(SUM(quantity), 0) AS sold, COALESCE(SUM(total), 0) AS got, "
        "MIN(remaining) AS lowest FROM fills WHERE listing_id = ? AND remaining > 0",
        (listing_id,),
    ).fetchone()
    lowest = row["lowest"]
    return int(row["sold"]), int(row["got"]), None if lowest is None else int(lowest)


def _order(r: sqlite3.Row) -> Order:
    """Uma linha de `ORDERS`."""
    status, side = OrderStatus(r["status"]), str(r["side"])
    parts = (int(r["sold"] or 0), int(r["got"] or 0))
    diamonds, gold = parts if side == "venda" else parts[::-1]
    if status is OrderStatus.SOLD:
        diamonds = gold = 0
    return Order(
        listing_id=int(r["listing_id"]),
        side=side,
        # Uma ordem que o livro tem aberta nunca vale 0 (o preço divide por isto), venha o que vier
        # nos avisos.
        diamonds=max(1, int(r["diamonds"]) - diamonds),
        gold=max(1, int(r["gold"]) - gold),
        traded_diamonds=diamonds,
        traded_gold=gold,
        lot_id=None if r["lot_id"] is None else int(r["lot_id"]),
        status=status,
        created_ms=int(r["created_ms"] or 0),
        expires_ms=int(r["expires_ms"] or 0),
        pivot=bool(r["pivot"]),
    )


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _fills_in_parts(c: sqlite3.Connection) -> None:
    """30/11: `fills.listing_id` deixa de ser UNIQUE (o anúncio de item vende aos pedaços). O
    SQLite não tira restrição de coluna: com ela ainda lá, refaz a tabela na mesma transação e copia
    as linhas. Corrige junto a venda de anúncio de Pedra do robô gravada como da conta. Idempotente:
    roda a cada abertura e só mexe no que falta."""
    unique = any(
        r["unique"] and r["origin"] == "u" for r in c.execute("PRAGMA index_list(fills)").fetchall()
    )
    if unique:
        c.execute(
            "CREATE TABLE fills_v3 (id INTEGER PRIMARY KEY, listing_id INTEGER NOT NULL, "
            "kind TEXT NOT NULL, def_id TEXT NOT NULL, quantity INTEGER NOT NULL, "
            "currency TEXT NOT NULL, total INTEGER NOT NULL, fee INTEGER NOT NULL, "
            "net INTEGER NOT NULL, robot INTEGER NOT NULL, at REAL NOT NULL)"
        )
        c.execute(
            "INSERT INTO fills_v3 (id, listing_id, kind, def_id, quantity, currency, total, fee, "
            "net, robot, at) SELECT id, listing_id, kind, def_id, quantity, currency, total, fee, "
            "net, robot, at FROM fills"
        )
        c.execute("DROP TABLE fills")
        c.execute("ALTER TABLE fills_v3 RENAME TO fills")
    c.execute(
        "UPDATE fills SET robot = 1 WHERE robot = 0 AND listing_id IN "
        "(SELECT game_id FROM goods WHERE kind = ?)",
        (GOOD_LISTING,),
    )
