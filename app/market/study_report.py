"""Relatório do estudo do mercado (`study.db`, ver `study.py`). Só leitura: abre o arquivo em
`mode=ro` e pode rodar com o keeper no ar.

    python -m app.market.study_report --db /data/slots/1/study.db --days 7

O que ele responde, para a decisão de "encher a ordem do outro" (dono, 08/12):
- cobertura: em quantas horas houve leitura do book e se o histórico de 100 vendas bastou;
- perfil por hora do dia (Brasília): níveis, spread, volume no book, ordens novas e negócios;
- ordens soltas: lance mais de 2,5% acima do nível de verdade da compra, ou venda mais de 2,5%
  abaixo do da venda, quando apareceram. Para cada uma: quanto durou, como acabou (enchida por
  quem, trocada por outra do mesmo jogador, cancelada, vencida, aberta) e quanto daria tomá-la
  (lance solto: vender nele e recomprar 1 acima do nível; venda solta: comprar nela e revender
  1 abaixo do nível). Quem encheu a dos outros não aparece: o Histórico público vem sem nomes;
- por jogador: quem solta ordens assim, quantas troca logo, quantas alguém enche;
- a nossa fatia do câmbio (💎 das nossas ordens enchidas contra o volume do Histórico);
- quem enche as nossas ordens (de "Minhas vendas") e se tinha uma ordem solta pouco antes (o
  padrão da isca de 08/12: sobe o lance, o robô vai atrás, ele baixa e vende na nossa).
"""

from __future__ import annotations

import argparse
import itertools
import sqlite3
import statistics
import sys
import time
from collections import Counter, defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from app.market import engine
from app.market.model import DIAMOND, EXCHANGE, GOLD, Side

BRT_OFFSET_S = 3 * 3600
DAY_S = 86_400
# Ordem solta: mais longe do nível de verdade do lado dela que o salto da compra (2,5%).
LOOSE_GAP = engine.BID_JUMP
# Trocada: o mesmo jogador pôs outra do mesmo lado até 10 min depois de a solta sumir.
SWAP_WINDOW_S = 10 * 60
# Isca: quem enche a nossa ordem tinha uma ordem solta do mesmo lado na última hora.
BAIT_WINDOW_S = 60 * 60
TOP_ROWS = 30


@dataclass(frozen=True, slots=True)
class Loose:
    id: int
    side: Side
    seller: str
    diamonds: int
    unit: float
    level: int
    gap: float
    first_seen: float
    last_seen: float
    outcome: str
    taker: str

    @property
    def edge(self) -> float:
        """Ouro que tomar a ordem inteira daria contra o nível (sem taxa no câmbio)."""
        per = (
            self.unit - (self.level + 1) if self.side is Side.BID else (self.level - 1) - self.unit
        )
        return per * self.diamonds

    @property
    def minutes(self) -> float:
        return (self.last_seen - self.first_seen) / 60


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def exchange_trade(currency: str, quantity: int, total: int) -> tuple[Side, int, int] | None:
    """(lado do anúncio, 💎, ouro) de uma venda de câmbio, pela convenção do anúncio (a mesma de
    `model.exchange_order`). None se não fecha."""
    if currency == GOLD:
        side, diamonds, gold = Side.ASK, quantity, total
    elif currency == DIAMOND:
        side, diamonds, gold = Side.BID, total, quantity
    else:
        return None
    return (side, diamonds, gold) if diamonds > 0 and gold > 0 else None


def _hour_brt(at: float) -> int:
    return int(((at - BRT_OFFSET_S) % DAY_S) // 3600)


def _br(value: float | None) -> str:
    return "-" if value is None else f"{round(value):,}".replace(",", ".")


def _pct(value: float) -> str:
    return f"{value * 100:.1f}%".replace(".", ",")


def _dec(value: float) -> str:
    return f"{value:.1f}".replace(".", ",")


def _median(values: Iterable[float | None]) -> float | None:
    got = [v for v in values if v is not None]
    return statistics.median(got) if got else None


def _when(at: float) -> str:
    return time.strftime("%d/%m %H:%M", time.gmtime(at - BRT_OFFSET_S))


# --- leituras --------------------------------------------------------------------------------


def coverage(conn: sqlite3.Connection, since: float, now: float) -> list[str]:
    reads = conn.execute(
        "SELECT at, truncated FROM book_reads WHERE at >= ? ORDER BY at", (since,)
    ).fetchall()
    hours = {int(r["at"] // 3600) for r in reads}
    gaps = [b["at"] - a["at"] for a, b in itertools.pairwise(reads)]
    look = _median(g for g in gaps if g < 3600)
    span = max(1, int(now // 3600) - int(since // 3600))
    truncated = sum(1 for r in reads if r["truncated"])
    tape = conn.execute(
        "SELECT COUNT(*) AS n, SUM(gap) AS gaps, SUM(new) AS new FROM tape_reads WHERE at >= ?",
        (since,),
    ).fetchone()
    sales = conn.execute(
        "SELECT SUM(kind = ?) AS ex, COUNT(*) AS n FROM tape WHERE sold_at_ms >= ?",
        (EXCHANGE, since * 1000),
    ).fetchone()
    first = _when(reads[0]["at"]) if reads else "-"
    return [
        "## Cobertura",
        f"- leituras do book: {len(reads)} (desde {first}); horas com leitura: {len(hours)} de "
        f"{span} ({_pct(len(hours) / span)}); olhada a cada "
        f"{'-' if look is None else _dec(look / 60)} min (mediana); book truncado: {truncated}",
        f"- leituras do histórico: {tape['n'] or 0}, com buraco provável: {tape['gaps'] or 0}; "
        f"vendas guardadas: {sales['n'] or 0} (câmbio: {sales['ex'] or 0})",
    ]


def hourly(conn: sqlite3.Connection, since: float) -> list[str]:
    reads = conn.execute(
        "SELECT at, best_bid, best_ask, real_bid, real_ask, bid_diamonds, ask_diamonds, "
        "new_orders FROM book_reads WHERE at >= ? AND truncated = 0",
        (since,),
    ).fetchall()
    by_hour: dict[int, list[sqlite3.Row]] = defaultdict(list)
    for r in reads:
        by_hour[_hour_brt(r["at"])].append(r)
    trades: dict[int, list[int]] = defaultdict(list)
    days: set[int] = set()
    for t in conn.execute(
        "SELECT sold_at_ms, currency, quantity, total FROM tape WHERE kind = ? AND sold_at_ms >= ?",
        (EXCHANGE, since * 1000),
    ):
        got = exchange_trade(t["currency"], t["quantity"], t["total"])
        if got is not None:
            at = t["sold_at_ms"] / 1000
            trades[_hour_brt(at)].append(got[1])
            days.add(int((at - BRT_OFFSET_S) // DAY_S))
    n_days = max(1, len(days))
    out = [
        "## Por hora do dia (Brasília, medianas)",
        "| hora | leituras | compra real | venda real | spread | 💎 em compra | 💎 em venda "
        "| ordens novas/leitura | negócios/dia | 💎/dia |",
        "|---|---|---|---|---|---|---|---|---|---|",
    ]
    for hour in range(24):
        rows = by_hour.get(hour, [])
        if not rows and hour not in trades:
            continue
        bid = _median(r["real_bid"] or r["best_bid"] for r in rows)
        ask = _median(r["real_ask"] or r["best_ask"] for r in rows)
        spread = (ask - bid) / ((ask + bid) / 2) if bid and ask else None
        out.append(
            f"| {hour:02d}h | {len(rows)} | {_br(bid)} | {_br(ask)} | "
            f"{'-' if spread is None else _pct(spread)} | "
            f"{_br(_median(r['bid_diamonds'] for r in rows))} | "
            f"{_br(_median(r['ask_diamonds'] for r in rows))} | "
            f"{_br(_median(r['new_orders'] for r in rows))} | "
            f"{_dec(len(trades.get(hour, [])) / n_days)} | "
            f"{_br(sum(trades.get(hour, [])) / n_days)} |"
        )
    return out


def loose_orders(conn: sqlite3.Connection, since: float) -> list[Loose]:
    """Ordens de rival que nasceram mais de `LOOSE_GAP` longe do nível de verdade do lado delas."""
    rows = conn.execute(
        "SELECT * FROM book_orders WHERE mine = 0 AND first_level IS NOT NULL AND first_seen >= ? "
        "ORDER BY first_seen",
        (since,),
    ).fetchall()
    fills = {
        int(t["listing_id"]): t
        for t in conn.execute(
            "SELECT listing_id, buyer, sold_at_ms FROM tape WHERE kind = ? AND sold_at_ms >= ?",
            (EXCHANGE, since * 1000),
        )
    }
    by_seller: dict[tuple[str, str], list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute(
        "SELECT seller, side, first_seen, gold, diamonds FROM book_orders WHERE first_seen >= ?",
        (since,),
    ):
        by_seller[(r["seller"], r["side"])].append(r)
    out: list[Loose] = []
    for r in rows:
        side = Side(r["side"])
        unit = r["gold"] / r["diamonds"]
        level = int(r["first_level"])
        gap = unit / level - 1 if side is Side.BID else 1 - unit / level
        if gap <= LOOSE_GAP:
            continue
        outcome, taker = _outcome(r, fills, by_seller)
        out.append(Loose(int(r["id"]), side, r["seller"], int(r["diamonds"]), unit, level,
                         gap, float(r["first_seen"]), float(r["last_seen"]), outcome,
                         taker))  # fmt: skip
    return out


def _outcome(
    r: sqlite3.Row,
    fills: dict[int, sqlite3.Row],
    by_seller: dict[tuple[str, str], list[sqlite3.Row]],
) -> tuple[str, str]:
    sold = fills.get(int(r["id"]))
    if sold is not None:
        return "enchida", str(sold["buyer"])
    gone = r["gone_at"]
    if gone is None:
        return "aberta", ""
    if r["expires_ms"] and r["expires_ms"] / 1000 <= gone:
        return "venceu", ""
    for other in by_seller.get((r["seller"], r["side"]), []):
        if r["last_seen"] < other["first_seen"] <= gone + SWAP_WINDOW_S:
            return f"trocada (nova a {_br(other['gold'] / other['diamonds'])})", ""
    return "cancelada", ""


def loose_section(loose: Sequence[Loose]) -> list[str]:
    """Toda ordem solta daqui foi vista numa olhada: dava para tomá-la ali mesmo (o "Trocar" é
    um clique). A duração diz quanto tempo ela fica (vista uma vez só: 0 min, sumiu antes da
    olhada seguinte)."""
    if not loose:
        return ["## Ordens soltas", "- nenhuma no período"]
    outcomes = Counter(x.outcome.split(" ")[0] for x in loose)
    again = sum(1 for x in loose if x.last_seen > x.first_seen)
    out = [
        "## Ordens soltas (mais de 2,5% fora do nível de verdade do lado delas)",
        f"- {len(loose)} no período: " + ", ".join(f"{k} {v}" for k, v in outcomes.most_common()),
        f"- duração mediana: {_dec(_median(x.minutes for x in loose) or 0)} min; vistas em mais "
        f"de uma olhada: {again}",
        f"- tomar todas na olhada em que apareceram daria {_br(sum(x.edge for x in loose))} de "
        f"ouro contra o nível (lances: {_br(sum(x.edge for x in loose if x.side is Side.BID))}; "
        f"vendas: {_br(sum(x.edge for x in loose if x.side is Side.ASK))})",
        "",
        "| quando | lado | jogador | 💎 | preço | nível | fora | durou | fim | quem encheu "
        "| daria |",
        "|---|---|---|---|---|---|---|---|---|---|---|",
    ]
    for x in sorted(loose, key=lambda x: -x.edge)[:TOP_ROWS]:
        out.append(
            f"| {_when(x.first_seen)} | {x.side.value} | {x.seller} | {x.diamonds} | "
            f"{_br(x.unit)} | {_br(x.level)} | {_pct(x.gap)} | {x.minutes:.0f} min | {x.outcome} "
            f"| {x.taker or '-'} | {_br(x.edge)} |"
        )
    return out


def sellers_section(loose: Sequence[Loose]) -> list[str]:
    if not loose:
        return []
    groups: dict[str, list[Loose]] = defaultdict(list)
    for x in loose:
        groups[x.seller].append(x)
    out = [
        "## Quem solta ordens assim",
        "| jogador | soltas | compra/venda | fora (mediana) | trocadas ou canceladas | "
        "enchidas | daria |",
        "|---|---|---|---|---|---|---|",
    ]
    ranked = sorted(groups.items(), key=lambda kv: -len(kv[1]))
    for seller, items in ranked[:TOP_ROWS]:
        bids = sum(1 for x in items if x.side is Side.BID)
        pulled = sum(1 for x in items if x.outcome.startswith(("trocada", "cancelada")))
        filled = sum(1 for x in items if x.outcome == "enchida")
        out.append(
            f"| {seller} | {len(items)} | {bids}/{len(items) - bids} | "
            f"{_pct(_median(x.gap for x in items) or 0)} | {pulled} | {filled} | "
            f"{_br(sum(x.edge for x in items))} |"
        )
    return out


def ours_section(conn: sqlite3.Connection, since: float, loose: Sequence[Loose]) -> list[str]:
    rows = conn.execute(
        "SELECT listing_id, side, diamonds, gold, buyer, closed_ms FROM our_fills "
        "WHERE closed_ms >= ? ORDER BY closed_ms",
        (since * 1000,),
    ).fetchall()
    out = ["## Quem enche as nossas ordens de câmbio", *_share(conn, since)]
    if not rows:
        return [*out, "- nenhuma ordem nossa vendida no período"]
    by_buyer: Counter[str] = Counter()
    baits: list[str] = []
    for r in rows:
        side, diamonds, buyer = Side(r["side"]), int(r["diamonds"]), str(r["buyer"])
        at = r["closed_ms"] / 1000
        by_buyer[buyer or "?"] += diamonds
        lure = next(
            (x for x in loose
             if buyer and x.seller.casefold() == buyer.casefold() and x.side is side
             and at - BAIT_WINDOW_S <= x.first_seen <= at),
            None,
        )  # fmt: skip
        if lure is not None:
            baits.append(
                f"- {_when(at)}: {buyer} levou {diamonds}💎 da nossa {side.value} a "
                f"{_br(r['gold'] / diamonds)}; {_when(lure.first_seen)} ele tinha uma {side.value} "
                f"solta a {_br(lure.unit)} ({_pct(lure.gap)} fora)"
            )
    out.append("- por 💎: " + ", ".join(f"{b} {n}" for b, n in by_buyer.most_common(10)))
    out += ["", "Isca provável (encheu a nossa depois de soltar uma do mesmo lado):", *baits]
    if not baits:
        out.append("- nenhuma")
    return out


def _share(conn: sqlite3.Connection, since: float) -> list[str]:
    """💎 do câmbio que trocaram de mão no Histórico do período e quanto disso foi ordem nossa."""
    ours = {int(r["listing_id"]) for r in conn.execute(
        "SELECT listing_id FROM our_fills WHERE closed_ms >= ?", (since * 1000,)
    )}  # fmt: skip
    total = mine = 0
    for r in conn.execute(
        "SELECT listing_id, currency, quantity, total FROM tape WHERE kind = ? AND sold_at_ms >= ?",
        (EXCHANGE, since * 1000),
    ):
        got = exchange_trade(r["currency"], r["quantity"], r["total"])
        if got is None:
            continue
        total += got[1]
        if int(r["listing_id"]) in ours:
            mine += got[1]
    if not total:
        return ["- fatia do câmbio: sem vendas de câmbio no Histórico do período"]
    return [
        f"- fatia do câmbio: {mine}💎 de {total}💎 vendidos no Histórico ({_pct(mine / total)})"
    ]


def tape_sample(conn: sqlite3.Connection) -> list[str]:
    """Amostra crua das vendas de câmbio: confere a convenção de `exchange_trade` nos dados."""
    rows = conn.execute(
        "SELECT sold_at_ms, currency, quantity, unit_price, total, seller, buyer FROM tape "
        "WHERE kind = ? ORDER BY sold_at_ms DESC LIMIT 5",
        (EXCHANGE,),
    ).fetchall()
    if not rows:
        return []
    out = ["## Amostra do histórico (câmbio, cru)", "| quando | moeda | quantity | unit_price | "
           "total | vendedor | comprador |", "|---|---|---|---|---|---|---|"]  # fmt: skip
    for r in rows:
        out.append(
            f"| {_when(r['sold_at_ms'] / 1000)} | {r['currency'][16:]} | {_br(r['quantity'])} | "
            f"{_br(r['unit_price'])} | {_br(r['total'])} | {r['seller']} | {r['buyer']} |"
        )
    return out


def report(conn: sqlite3.Connection, now: float, days: float = 7.0) -> str:
    since = now - days * DAY_S
    loose = loose_orders(conn, since)
    parts = [
        f"# Estudo do mercado: últimos {days:g} dias (até {_when(now)})",
        "",
        *coverage(conn, since, now),
        "",
        *hourly(conn, since),
        "",
        *loose_section(loose),
        "",
        *sellers_section(loose),
        "",
        *ours_section(conn, since, loose),
        "",
        *tape_sample(conn),
    ]
    return "\n".join(parts).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Relatório do estudo do mercado (só leitura)")
    parser.add_argument("--db", type=Path, default=Path("/data/slots/1/study.db"))
    parser.add_argument("--days", type=float, default=7.0)
    args = parser.parse_args(argv)
    if not args.db.exists():
        print(f"sem {args.db}", file=sys.stderr)
        return 1
    conn = connect(args.db)
    try:
        sys.stdout.write(report(conn, time.time(), args.days))
    finally:
        conn.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
