"""Relatório das insígnias e núcleos (dono, 22/12: "nossa missao é pescar insignias baratas no
mercado pra gerar nucleos e vender nucleos que está custando 40dd em media. faça todos
levantamenteo necessario avalie tanto a vitrine como tbm os pedidos de compras").

Só leitura: abre o `study.db` em `mode=ro` e pode rodar com o keeper no ar.

    python -m app.market.core_report --db /data/slots/1/study.db --days 14

Só usa a biblioteca padrão, para rodar também numa imagem sem este arquivo, com as vendas que o
estudo já grava desde 08/12:

    docker exec -i <container> python - --db /data/slots/1/study.db < app/market/core_report.py

A cadeia (Forja → Fundir → "Trocar insígnias", lida em 22/12; sem chance de falha nem custo em
ouro): 10 Insígnias de Comandante = 1 de Marechal; 10 de Marechal = 1 Núcleo do Monarca; 2 Núcleos
do Monarca = 1 Núcleo Absoluto. A insígnia se compra em ouro e o núcleo se vende em 💎: a conta
passa pelo câmbio: o do dia nas tabelas por dia (mediana, pelos 💎, das vendas de câmbio do
Histórico) e, no "agora", a maior compra de 💎 do book.

O que ele responde:
- por dia: o câmbio, o preço das insígnias e do núcleo, quantos saíram e a margem de fundir pelos
  dois caminhos: comprando 10 Marechal ou 100 Comandante (dono, 22/12: "ajusta pra nao ignorar o
  caminho");
- vitrine contra pedido de compra: por onde a insígnia saiu e a que preço (`buy_order_id`);
- pesca: quantas insígnias (Marechal e Comandante) por dia saíram até cada preço;
- saída do núcleo: quantos por dia e a que preço, em 💎 e em ouro;
- o teto das duas insígnias para cada preço de venda do núcleo;
- a vitrine e os pedidos na última olhada e quanto tempo cada anúncio ficou (`item_orders`, desde o
  patch 27; sem essa tabela, a seção diz que falta).

Venda de amigo para amigo (1 de ouro, 111 de ouro) sai da conta: tudo vira ouro pelo câmbio do dia,
cai o que ficou abaixo de 5% do preço alto do item (percentil 90) e, do resto, o que ficou fora de
um terço a três vezes a mediana. O relatório diz quantas caíram.
"""

from __future__ import annotations

import argparse
import math
import sqlite3
import sys
import time
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

GOLD = "MARKET_CURRENCY_GOLD"
DIAMOND = "MARKET_CURRENCY_DIAMOND"
ITEM = "MARKET_KIND_ITEM"
EXCHANGE = "MARKET_KIND_EXCHANGE"

COMMANDER = "insignia-comandante"
MARSHAL = "insignia-marechal"
CORE = "nucleo-monarca"
ABSOLUTE = "nucleo-absoluto"
NAMES: Mapping[str, str] = {
    COMMANDER: "Insígnia de Comandante",
    MARSHAL: "Insígnia de Marechal",
    CORE: "Núcleo do Monarca",
    ABSOLUTE: "Núcleo Absoluto",
}
COMMANDERS_PER_MARSHAL = 10
MARSHALS_PER_CORE = 10
COMMANDERS_PER_CORE = COMMANDERS_PER_MARSHAL * MARSHALS_PER_CORE
CORES_PER_ABSOLUTE = 2
# Taxa da vitrine: 10%, arredondada para cima por anúncio (formulário, 04/12).
FEE_PERCENT = 10

BRT_OFFSET_S = 3 * 3600
DAY_S = 86_400
JUNK_SHARE = 0.05
BAND = (1 / 3, 3.0)
# Janela do "agora" (preços e ritmo) e margens do teto.
RECENT_DAYS = 3.0
BOOK_FRESH_S = 6 * 3600
MARGINS = (0.0, 0.10, 0.20)


@dataclass(frozen=True, slots=True)
class Sale:
    def_id: str
    currency: str
    unit: int
    quantity: int
    at: float
    by_request: bool
    listing_id: int
    gold: float  # preço por unidade em ouro, pelo câmbio do dia


def net(total: int) -> int:
    """O que o vendedor recebe de um anúncio vendido por `total` (💎 ou ouro)."""
    return total - math.ceil(total * FEE_PERCENT / 100)


def marshal_ceiling(core_diamonds: int, rate: float, margin: float = 0.0) -> int:
    """O máximo por Insígnia de Marechal, em ouro, para vender o núcleo a `core_diamonds` 💎 com
    `margin` de lucro sobre o gasto, com o 💎 a `rate` de ouro."""
    return math.floor(net(core_diamonds) * rate / (1 + margin) / MARSHALS_PER_CORE)


def commander_ceiling(core_diamonds: int, rate: float, margin: float = 0.0) -> int:
    """O máximo por Insígnia de Comandante, na mesma conta (100 delas fazem um núcleo)."""
    return math.floor(net(core_diamonds) * rate / (1 + margin) / COMMANDERS_PER_CORE)


def weighted(values: Iterable[tuple[float, float]], share: float = 0.5) -> float | None:
    """O percentil `share` de (valor, peso)."""
    rows = sorted((v, w) for v, w in values if w > 0)
    total = sum(w for _, w in rows)
    seen = 0.0
    for value, weight in rows:
        seen += weight
        if seen >= total * share:
            return value
    return None


def connect(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def day_of(at: float) -> int:
    return int((at - BRT_OFFSET_S) // DAY_S)


def _day(day: int) -> str:
    return time.strftime("%d/%m", time.gmtime(day * DAY_S))


def _when(at: float) -> str:
    return time.strftime("%d/%m %H:%M", time.gmtime(at - BRT_OFFSET_S))


def _br(value: float | None) -> str:
    return "-" if value is None else f"{round(value):,}".replace(",", ".")


def _mi(value: float | None) -> str:
    """Ouro em milhões, com duas casas."""
    return "-" if value is None else f"{value / 1e6:.2f} mi".replace(".", ",")


def _dec(value: float | None) -> str:
    return "-" if value is None else f"{value:.1f}".replace(".", ",")


def _pct(value: float | None) -> str:
    return "-" if value is None else f"{value * 100:+.0f}%"


# --- leituras --------------------------------------------------------------------------------


def exchange_rates(conn: sqlite3.Connection, since: float) -> dict[int, float]:
    """Dia (Brasília) -> ouro por 💎, mediana das vendas de câmbio com peso pelos 💎. A convenção é
    a do anúncio: venda de 💎 (moeda ouro) tem os 💎 em `quantity` e o ouro em `total`; compra, o
    contrário."""
    rows: list[tuple[int, float, float]] = []
    for r in conn.execute(
        "SELECT currency, quantity, total, sold_at_ms FROM tape WHERE kind = ? AND sold_at_ms >= ?",
        (EXCHANGE, since * 1000),
    ):
        selling = r["currency"] == GOLD
        diamonds, gold = (r["quantity"], r["total"]) if selling else (r["total"], r["quantity"])
        if diamonds > 0 and gold > 0:
            rows.append((day_of(r["sold_at_ms"] / 1000), gold / diamonds, diamonds))
    # De amigo para amigo (💎 quase de graça) não é câmbio: em 22/12, 465 💎 assim levavam o câmbio
    # do dia de 1,90 para 1,53 mi.
    floor = (weighted((price, 1) for _, price, _ in rows) or 0.0) * JUNK_SHARE
    by_day: dict[int, list[tuple[float, float]]] = defaultdict(list)
    for day, price, diamonds in rows:
        if price >= floor:
            by_day[day].append((price, diamonds))
    out: dict[int, float] = {}
    for day, prices in by_day.items():
        rate = weighted(prices)
        if rate is not None:
            out[day] = rate
    return out


def book_rate(conn: sqlite3.Connection, now: float) -> float | None:
    """O ouro que 1 💎 rende vendido agora: a maior compra do book do câmbio na última leitura (sem
    as iscas), se ela tem menos de 6 h. É a conta do "agora": a mediana do dia junta horas de
    preços diferentes."""
    row = conn.execute(
        "SELECT COALESCE(real_bid, best_bid) AS bid FROM book_reads WHERE at >= ? AND at <= ? "
        "ORDER BY at DESC LIMIT 1",
        (now - BOOK_FRESH_S, now),
    ).fetchone()
    return None if row is None or not row["bid"] else float(row["bid"])


def rate_on(rates: Mapping[int, float], day: int) -> float | None:
    """O câmbio do dia ou, sem venda nele, o do dia mais perto."""
    if not rates:
        return None
    return rates[min(rates, key=lambda d: (abs(d - day), -d))]


def item_sales(
    conn: sqlite3.Connection, since: float, rates: Mapping[int, float]
) -> tuple[list[Sale], dict[str, int]]:
    """As vendas da cadeia sem as de amigo para amigo, e quantas caíram por item."""
    marks = ",".join("?" for _ in NAMES)
    rows = conn.execute(
        "SELECT def_id, currency, unit_price, quantity, sold_at_ms, listing_id, buy_order_id "  # noqa: S608
        f"FROM tape WHERE kind = ? AND sold_at_ms >= ? AND def_id IN ({marks}) ORDER BY sold_at_ms",
        (ITEM, since * 1000, *NAMES),
    ).fetchall()
    raw: dict[str, list[Sale]] = defaultdict(list)
    for r in rows:
        at = r["sold_at_ms"] / 1000
        rate = rate_on(rates, day_of(at))
        if r["currency"] not in (GOLD, DIAMOND) or r["quantity"] <= 0:
            continue
        if r["currency"] == DIAMOND and rate is None:
            continue
        gold = float(r["unit_price"]) * (1.0 if r["currency"] == GOLD else rate or 0.0)
        raw[r["def_id"]].append(Sale(r["def_id"], r["currency"], int(r["unit_price"]),
                                     int(r["quantity"]), at, bool(r["buy_order_id"]),
                                     int(r["listing_id"]), gold))  # fmt: skip
    kept: list[Sale] = []
    dropped: dict[str, int] = {}
    for def_id, sales in raw.items():
        high = weighted(((s.gold, 1) for s in sales), 0.90) or 0.0
        real = [s for s in sales if s.gold >= high * JUNK_SHARE]
        middle = weighted((s.gold, 1) for s in real) or 0.0
        good = [s for s in real if middle * BAND[0] <= s.gold <= middle * BAND[1]]
        kept += good
        dropped[def_id] = len(sales) - len(good)
    return sorted(kept, key=lambda s: s.at), dropped


def coverage(conn: sqlite3.Connection, since: float, now: float) -> dict[int, float]:
    """Dia -> horas do dia que o Histórico guardado cobre: cada leitura vai da venda mais velha das
    100 até a hora dela. Sem isso, um dia com o keeper parado pareceria um dia sem venda."""
    spans = [
        (max(since, r["oldest_ms"] / 1000), min(now, r["at"]))
        for r in conn.execute(
            "SELECT at, oldest_ms FROM tape_reads WHERE at >= ? AND oldest_ms IS NOT NULL "
            "ORDER BY oldest_ms",
            (since,),
        )
    ]
    merged: list[list[float]] = []
    for start, end in spans:
        if end <= start:
            continue
        if merged and start <= merged[-1][1]:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    hours: dict[int, float] = defaultdict(float)
    for start, end in merged:
        at = start
        while at < end:
            cut = min(end, (day_of(at) + 1) * DAY_S + BRT_OFFSET_S)
            hours[day_of(at)] += (cut - at) / 3600
            at = cut
    return dict(hours)


# --- seções ----------------------------------------------------------------------------------


def _pick(sales: Iterable[Sale], def_id: str, currency: str | None = None) -> list[Sale]:
    return [s for s in sales if s.def_id == def_id and currency in (None, s.currency)]


def _units(sales: Iterable[Sale]) -> int:
    return sum(s.quantity for s in sales)


def _median(sales: Iterable[Sale], key: Callable[[Sale], float] | None = None) -> float | None:
    value = key or (lambda s: float(s.unit))
    return weighted((value(s), s.quantity) for s in sales)


def _fold(
    unit: float | None, each: int, core: float | None, rate: float | None
) -> tuple[float | None, float | None]:
    """Fazer um núcleo com `each` insígnias a `unit` de ouro: o custo em 💎 e a margem de vendê-lo
    a `core` 💎."""
    if not unit or not rate:
        return None, None
    cost = unit * each
    return cost / rate, net(round(core)) * rate / cost - 1 if core else None


def daily(
    sales: Sequence[Sale], rates: Mapping[int, float], hours: Mapping[int, float]
) -> list[str]:
    days = sorted({day_of(s.at) for s in sales} | set(hours))
    out = [
        "## Por dia (medianas pelas unidades)",
        "Margem = vender 1 Núcleo do Monarca na vitrine (menos a taxa), pelo câmbio do dia, contra "
        "comprar 10 Marechal ou 100 Comandante ao preço do dia.",
        "",
        "| dia | horas vistas | 1 💎 em ouro | Marechal (ouro) | un. | Marechal (💎) | un. "
        "| Núcleo (💎) | un. | Núcleo (ouro) | un. | 10 Marechal em 💎 | margem "
        "| Comandante (ouro) | un. | 100 Comandante em 💎 | margem |",
        "|" + "---|" * 17,
    ]
    for day in days:
        mine = [s for s in sales if day_of(s.at) == day]
        rate = rate_on(rates, day)
        mg, md = _pick(mine, MARSHAL, GOLD), _pick(mine, MARSHAL, DIAMOND)
        cd, cg = _pick(mine, CORE, DIAMOND), _pick(mine, CORE, GOLD)
        cc = _pick(mine, COMMANDER, GOLD)
        cost, core = _median(mg), _median(cd)
        in_diamonds, margin = _fold(cost, MARSHALS_PER_CORE, core, rate)
        low = _median(cc)
        low_diamonds, low_margin = _fold(low, COMMANDERS_PER_CORE, core, rate)
        out.append(
            f"| {_day(day)} | {_dec(hours.get(day, 0.0))} | {_mi(rate)} | {_mi(cost)} | "
            f"{_units(mg)} | {_br(_median(md))} | {_units(md)} | {_br(core)} | {_units(cd)} | "
            f"{_mi(_median(cg))} | {_units(cg)} | {_dec(in_diamonds)} | {_pct(margin)} | "
            f"{_mi(low)} | {_units(cc)} | {_dec(low_diamonds)} | {_pct(low_margin)} |"
        )
    return out


def places(sales: Sequence[Sale], covered: float) -> list[str]:
    """Vitrine contra pedido de compra, item a item (em ouro pelo câmbio do dia)."""
    out = [
        "## Vitrine e pedidos de compra",
        "Pedido = a venda saiu clicando VENDER no pedido de outro jogador.",
        "",
        "| item | por onde | vendas | unidades | un./dia | 25% | mediana | 75% |",
        "|---|---|---|---|---|---|---|---|",
    ]
    for def_id, name in NAMES.items():
        for by_request, label in ((False, "vitrine"), (True, "pedido")):
            rows = [s for s in _pick(sales, def_id) if s.by_request is by_request]
            if not rows:
                continue
            cuts = [weighted(((s.gold, s.quantity) for s in rows), q) for q in (0.25, 0.5, 0.75)]
            out.append(
                f"| {name} | {label} | {len(rows)} | {_units(rows)} | "
                f"{_dec(_units(rows) / covered)} | " + " | ".join(_mi(c) for c in cuts) + " |"
            )
    return out


def fishing(
    sales: Sequence[Sale], covered: float, def_id: str = MARSHAL, step: int = 250_000
) -> list[str]:
    """Quantas insígnias por dia saíram até cada preço em ouro. É o teto do que um pedido naquele
    preço pescaria: parte de quem vendeu na vitrine não venderia no pedido."""
    rows = _pick(sales, def_id, GOLD)
    each = MARSHALS_PER_CORE if def_id == MARSHAL else COMMANDERS_PER_CORE
    out = [f"## Pesca da {NAMES[def_id]} (vendas em ouro)"]
    if not rows:
        return [*out, "- nenhuma venda no período"]
    out += ["| até | un./dia (tudo) | un./dia (só nos pedidos) | núcleos/dia (tudo) |",
            "|---|---|---|---|"]  # fmt: skip
    low = math.ceil(min(s.unit for s in rows) / step) * step
    high = math.ceil(max(s.unit for s in rows) / step) * step
    total, last = _units(rows), -1
    for limit in range(low, high + step, step):
        under = [s for s in rows if s.unit <= limit]
        n = _units(under)
        if n == last:
            continue
        last = n
        asked = _units(s for s in under if s.by_request)
        out.append(f"| {_mi(limit)} | {_dec(n / covered)} | {_dec(asked / covered)} | "
                   f"{_dec(n / covered / each)} |")  # fmt: skip
        if n >= total * 0.98:
            break
    return out


def core_demand(sales: Sequence[Sale], covered: float) -> list[str]:
    """A saída do núcleo: o que limita quanto dá para fundir por dia."""
    out = ["## Saída do núcleo"]
    for def_id in (CORE, ABSOLUTE):
        rows = _pick(sales, def_id)
        if not rows:
            out.append(f"- {NAMES[def_id]}: nenhuma venda no período")
            continue
        for currency, coin in ((DIAMOND, "💎"), (GOLD, "ouro")):
            mine = _pick(rows, def_id, currency)
            if not mine:
                continue
            by_price: dict[int, int] = defaultdict(int)
            for s in mine:
                by_price[s.unit if currency == DIAMOND else round(s.unit / 5e6) * 5] += s.quantity
            unit = "" if currency == DIAMOND else " mi"
            top = sorted(by_price.items())
            spread = ", ".join(f"{p}{unit}: {n}" for p, n in top)
            pace = _dec(_units(mine) / covered)
            out.append(f"- {NAMES[def_id]} em {coin}: {_units(mine)} un. em {len(mine)} vendas "
                       f"({pace} por dia). Por preço: {spread}")  # fmt: skip
    return out


def ceilings(rate: float | None, core: float | None) -> list[str]:
    out = ["## Teto das insígnias (ouro por unidade)"]
    if rate is None or core is None:
        return [*out, "- sem câmbio ou sem venda de núcleo em 💎 para a conta"]
    out += [
        f"Com 1 💎 = {_mi(rate)}, o que vender 💎 rende agora. Lucro sobre o gasto nas colunas.",
        "",
        "| núcleo vendido a | você recebe | Marechal: empata em | com 10% | com 20% "
        "| Comandante: empata em | com 10% | com 20% |",
        "|" + "---|" * 8,
    ]
    middle = round(core)
    for price in range(max(5, middle - 12), middle + 5, 2):
        tops = [marshal_ceiling(price, rate, m) for m in MARGINS]
        tops += [commander_ceiling(price, rate, m) for m in MARGINS]
        cells = " | ".join(_mi(t) for t in tops)
        out.append(f"| {price} 💎 | {net(price)} 💎 | {cells} |")
    return out


def buy_cost(offers: Iterable[tuple[int, int]], wanted: int) -> float | None:
    """O ouro para levar `wanted` unidades da vitrine, da mais barata para a mais cara."""
    left, spent = wanted, 0
    for unit, quantity in sorted(offers):
        take = min(left, quantity)
        spent += take * unit
        left -= take
        if left <= 0:
            return float(spent)
    return None


def shelf(conn: sqlite3.Connection, now: float, rate: float | None) -> list[str]:
    """A última olhada da vitrine e dos pedidos, e o tempo que cada anúncio de núcleo ficou."""
    out = ["## Vitrine e pedidos na última olhada"]
    if not conn.execute("SELECT 1 FROM sqlite_master WHERE name = 'item_orders'").fetchone():
        return [*out, "- a coleta da vitrine e dos pedidos começa com o patch 27 e a chave ligada"]
    last = conn.execute("SELECT MAX(at) AS at FROM item_reads").fetchone()["at"]
    if last is None:
        return [*out, "- a coleta ainda não rodou"]
    out.append(f"Lida em {_when(last)} (há {round((now - last) / 60)} min).")
    out += ["", "| item | onde | moeda | preço | unidades | jogador |", "|---|---|---|---|---|---|"]
    offers: dict[tuple[str, str, str], list[sqlite3.Row]] = defaultdict(list)
    for r in conn.execute("SELECT * FROM item_orders WHERE gone_at IS NULL AND last_seen >= ?",
                          (last - 3600,)):  # fmt: skip
        offers[(r["def_id"], r["place"], r["currency"])].append(r)
    for def_id, name in NAMES.items():
        for place in ("vitrine", "pedido"):
            for currency, coin in ((GOLD, "ouro"), (DIAMOND, "💎")):
                rows = sorted(offers[(def_id, place, currency)], key=lambda r: r["unit_price"],
                              reverse=place == "pedido")  # fmt: skip
                for r in rows[:4]:
                    out.append(f"| {name} | {place} | {coin} | {_br(r['unit_price'])} | "
                               f"{r['quantity']} | {r['player']} |")  # fmt: skip
    marshals = [(r["unit_price"], r["quantity"]) for r in offers[(MARSHAL, "vitrine", GOLD)]
                if not r["mine"]]  # fmt: skip
    commanders = [(r["unit_price"], r["quantity"]) for r in offers[(COMMANDER, "vitrine", GOLD)]
                  if not r["mine"]]  # fmt: skip
    cores = [r["unit_price"] for r in offers[(CORE, "vitrine", DIAMOND)] if not r["mine"]]
    out.append("")
    sell = max(1, min(cores) - 1) if cores else None
    for label, rows_, each in (
        ("Marechal", marshals, MARSHALS_PER_CORE),
        ("Comandante", commanders, COMMANDERS_PER_CORE),
    ):
        for n in (1, 3, 5):
            cost = buy_cost(rows_, each * n)
            if cost is None or sell is None or rate is None:
                continue
            got = net(sell * n) * rate
            out.append(f"- {n} núcleo(s) comprando {each * n} {label} na vitrine: "
                       f"{_mi(cost)} ({_dec(cost / rate)} 💎); vendendo a {sell} 💎 cada sobra "
                       f"{_mi(got - cost)} ({_pct(got / cost - 1)})")  # fmt: skip
    return out + _time_on_shelf(conn, now)


def _time_on_shelf(conn: sqlite3.Connection, now: float) -> list[str]:
    """Os anúncios de núcleo que sumiram da vitrine: vendidos (com venda na `tape`) ou não, e
    quantas horas ficaram desde que foram criados."""
    rows = conn.execute(
        "SELECT o.unit_price, o.currency, o.created_ms, o.gone_at, "
        "(SELECT MAX(sold_at_ms) FROM tape t WHERE t.listing_id = o.id AND t.kind = ?) AS sold "
        "FROM item_orders o WHERE o.place = 'vitrine' AND o.def_id = ? AND o.gone_at IS NOT NULL "
        "AND o.gone_at >= ?",
        (ITEM, CORE, now - 7 * DAY_S),
    ).fetchall()
    if not rows:
        return []
    out = ["", "Anúncios de Núcleo do Monarca que saíram da vitrine nos últimos 7 dias:"]
    for currency, coin in ((DIAMOND, "💎"), (GOLD, "ouro")):
        mine = [r for r in rows if r["currency"] == currency]
        sold = [r for r in mine if r["sold"]]
        if not mine:
            continue
        hours = weighted(((r["sold"] - r["created_ms"]) / 3_600_000, 1) for r in sold)
        price = weighted((r["unit_price"], 1) for r in sold)
        out.append(f"- em {coin}: {len(sold)} vendidos de {len(mine)}; mediana de {_dec(hours)} h "
                   f"até vender, a {_br(price)}")  # fmt: skip
    return out


def report(conn: sqlite3.Connection, now: float, days: float = 14.0) -> str:
    since = now - days * DAY_S
    rates = exchange_rates(conn, since)
    sales, dropped = item_sales(conn, since, rates)
    hours = coverage(conn, since, now)
    fresh_from = now - RECENT_DAYS * DAY_S
    fresh = [s for s in sales if s.at >= fresh_from]
    fresh_hours = coverage(conn, fresh_from, now)
    fresh_days = max(sum(fresh_hours.values()) / 24, 1 / 24)
    rate = book_rate(conn, now) or rate_on(rates, day_of(now))
    core = _median(_pick(fresh, CORE, DIAMOND)) or _median(_pick(sales, CORE, DIAMOND))
    lost = ", ".join(f"{NAMES[d]} {n}" for d, n in dropped.items() if n) or "nenhuma"
    parts = [
        f"# Insígnias e núcleos: últimos {days:g} dias (até {_when(now)})",
        "",
        f"- vendas da cadeia: {len(sales)}; fora da conta (de amigo para amigo): {lost}",
        f"- o Histórico guardado cobre {_dec(sum(hours.values()))} h; os ritmos por dia usam só "
        "essas horas",
        "",
        *daily(sales, rates, hours),
        "",
        f"# Últimos {RECENT_DAYS:g} dias ({_dec(sum(fresh_hours.values()))} h vistas)",
        "",
        *places(fresh, fresh_days),
        "",
        *fishing(fresh, fresh_days),
        "",
        *fishing(fresh, fresh_days, COMMANDER, 25_000),
        "",
        *core_demand(fresh, fresh_days),
        "",
        *ceilings(rate, core),
        "",
        *shelf(conn, now, rate),
    ]
    return "\n".join(parts).rstrip() + "\n"


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Insígnias e núcleos no mercado (só leitura)")
    parser.add_argument("--db", type=Path, default=Path("/data/slots/1/study.db"))
    parser.add_argument("--days", type=float, default=14.0)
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
