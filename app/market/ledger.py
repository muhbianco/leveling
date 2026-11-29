"""Livro do mercado: lotes (cristal com custo), ordens do robô, fills, decisões e a série de preços.

SQLite em /data/slots/<n>/market.db (arquivo 600, WAL). Métodos síncronos: o runner chama com
`asyncio.to_thread`, um de cada vez (um processo, um runner por slot). Fills só por append e únicos
por anúncio: reprocessar o mesmo evento não conta lucro duas vezes.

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

SCHEMA_VERSION = 1
DECISIONS_KEEP = 5000
PRICES_KEEP_S = 45 * 86_400

# Lotes herdados da trade 1 (decisão P10 de 29/11): os 4 asks cancelados naquela manhã voltam ao
# giro com o custo que já tinham. Usado só na primeira importação, se houver cristal para eles.
SEED_LOTS: tuple[tuple[int, int], ...] = ((50, 659_999), (20, 673_996), (10, 673_001), (5, 675_701))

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
    updated_at REAL NOT NULL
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
    listing_id INTEGER NOT NULL UNIQUE,
    kind TEXT NOT NULL,
    def_id TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    currency TEXT NOT NULL,
    total INTEGER NOT NULL,
    fee INTEGER NOT NULL,
    net INTEGER NOT NULL,
    robot INTEGER NOT NULL,
    at REAL NOT NULL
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
CREATE TABLE IF NOT EXISTS prices (
    at REAL PRIMARY KEY,
    best_ask INTEGER,
    best_bid INTEGER
);
"""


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
            if row is None:
                c.execute(
                    "INSERT INTO meta (key, value) VALUES ('schema_version', ?)",
                    (str(SCHEMA_VERSION),),
                )
            elif int(row["value"]) > SCHEMA_VERSION:
                raise RuntimeError("market.db de uma versão mais nova do keeper")

    # --- meta ------------------------------------------------------------------------------------

    def meta(self, key: str) -> str | None:
        rows = self._query("SELECT value FROM meta WHERE key = ?", (key,))
        return str(rows[0]["value"]) if rows else None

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
        rows = self._query("SELECT * FROM lots ORDER BY id")
        return [_lot(r) for r in rows]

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
    ) -> bool:
        """Grava um anúncio da conta que foi comprado. False se já estava no livro."""
        with self._tx() as c:
            robot = c.execute("SELECT 1 FROM orders WHERE listing_id = ?", (listing_id,)).fetchone()
            cur = c.execute(
                "INSERT OR IGNORE INTO fills (listing_id, kind, def_id, quantity, currency, total, "
                "fee, net, robot, at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (listing_id, kind, def_id, quantity, currency, total, fee, net, int(bool(robot)),
                 at),
            )  # fmt: skip
            return cur.rowcount == 1

    def fills(self, limit: int = 50) -> list[dict[str, Any]]:
        rows = self._query(
            "SELECT * FROM fills ORDER BY at DESC LIMIT ?", (max(1, min(limit, 500)),)
        )
        return [dict(r) for r in rows]

    def robot_order_ids(self) -> set[int]:
        rows = self._query("SELECT listing_id FROM orders WHERE status = 'open'")
        return {int(r["listing_id"]) for r in rows}

    # --- preços ----------------------------------------------------------------------------------

    def record_prices(self, at: float, best_ask: int | None, best_bid: int | None) -> None:
        with self._tx() as c:
            c.execute(
                "INSERT OR REPLACE INTO prices (at, best_ask, best_bid) VALUES (?, ?, ?)",
                (at, best_ask, best_bid),
            )
            c.execute("DELETE FROM prices WHERE at < ?", (at - PRICES_KEEP_S,))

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

    def profit(self) -> dict[str, int]:
        """Lucro em ouro dos ciclos fechados (o relatório separa ouro e cristal)."""
        row = self._query(
            "SELECT COUNT(*) AS n, COALESCE(SUM(profit_gold), 0) AS gold FROM cycles"
        )[0]
        return {"cycles": int(row["n"]), "gold": int(row["gold"])}


def _lot(r: sqlite3.Row) -> Lot:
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
    )


def _dumps(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)
