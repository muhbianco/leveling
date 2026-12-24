"""O que o Claude responde (esquema da saída estruturada) e como vira ajuste do motor.

O esquema não leva mínimo nem máximo (a API não aceita restrição numérica: o SDK tiraria e a
validação local recusaria a resposta inteira). Tudo é cortado aqui nas faixas do plano (seção 7,
"O que o Claude decide"), e a trava (`guard.py`) confere de novo cada ordem.
"""

from __future__ import annotations

import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.market import engine, materials
from app.market.ledger import KnobRow, Lot, LotState
from app.market.model import Side

HOUR_S = 3600.0
# Faixas (plano, seção 7). Botão -> (mínimo, máximo).
RANGES: Mapping[str, tuple[float, float]] = {
    "metade_na_alta": (0.30, 0.80),
    "degrau_escada": (0.01, 0.05),
    "linha_isca": (0.005, 0.03),
    "volta_topo": (0.005, 0.03),
}
KNOB_HOURS = (1, 24)
PAUSE_HOURS = (1, 12)
# Pausa somada de um lado nas últimas 24 h (revisão de 01/12): renovar a cada chamada segurava as
# recompras (ou as vendas) por tempo indefinido, contra o giro.
PAUSE_DAY_MAX_H = 12
DAY_S = 24 * HOUR_S
CEILING_HOURS = (1, 12)
PIVOT_HOURS = 12
# Teto da chave, fração da Pedra (24/12): do preço de 1 Pedra ao empate. O planejador ainda segura
# o teto em 90.000 (`materials.prices`): sob o que as chaves custam, o robô não compra nenhuma, como
# em 21-24/12.
KEY_CEILING_RANGE = (1.0, materials.KEY_CEILING_SHARE)
# Pedido de chave: fração de `materials.KEY_BID` (24/12; até ali, do preço das chaves).
KEY_BID_RANGE = (0.90, materials.KEY_BID_SHARE)
# Fração do ouro total que as chaves podem segurar (20/12; 1,0 = chaves primeiro até as 400).
KEY_GOLD_RANGE = (0.05, 1.0)
KEY_GOLD_SHARE = 1.0
# Teto de compra nova dentro da faixa da trava em volta do meio do book.
CEILING_BAND = engine.LADDER_BAND
NOTE_MAX = 1500


class Ajuste(BaseModel):
    model_config = ConfigDict(extra="forbid")
    botao: Literal["metade_na_alta", "degrau_escada", "linha_isca", "volta_topo"]
    valor: float
    horas: int


class Pausa(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lado: Literal["compra", "venda"]
    horas: int


class TetoCompra(BaseModel):
    model_config = ConfigDict(extra="forbid")
    preco: int
    horas: int


class Pivo(BaseModel):
    model_config = ConfigDict(extra="forbid")
    lote: int
    aceita: bool
    perda_max: float


# Teto (fração da Pedra), preço do pedido (`pesca_fracao`, fração de 90.000) e a fatia do ouro total
# que as chaves podem segurar. `ouro_fracao` vai obrigatório no esquema da API (`client.SCHEMA`); o
# padrão é só para os conselhos gravados antes de 20/12.
class Chaves(BaseModel):
    model_config = ConfigDict(extra="forbid")
    teto_fracao: float
    pesca_fracao: float
    ouro_fracao: float = KEY_GOLD_SHARE
    horas: int


class Janela(BaseModel):
    model_config = ConfigDict(extra="forbid")
    botao: int | None
    nome: str
    motivo: str


class Advice(BaseModel):
    """A resposta inteira. Campo sem mudança vem vazio ([] ou null)."""

    model_config = ConfigDict(extra="forbid")
    nota: str
    ajustes: list[Ajuste]
    pausa: Pausa | None
    teto_compra: TetoCompra | None
    pivos: list[Pivo]
    chaves: Chaves | None
    janela: Janela | None


@dataclass(frozen=True, slots=True)
class BrainKnobs:
    """Os ajustes em vigor, prontos para o motor e para os materiais."""

    exchange: engine.Knobs = field(default_factory=engine.Knobs)
    fresh_ceiling: int | None = None
    key_ceiling_share: float = materials.KEY_CEILING_SHARE
    key_bid_share: float = materials.KEY_BID_SHARE
    key_gold_share: float = KEY_GOLD_SHARE

    @property
    def any(self) -> bool:
        return self != BrainKnobs()


def _clamp(value: float, bounds: tuple[float, float]) -> float:
    return min(max(value, bounds[0]), bounds[1])


def _hours(value: int, bounds: tuple[int, int]) -> int:
    return int(_clamp(value, (bounds[0], bounds[1])))


def paused_hours(recent: Sequence[KnobRow], side: str, now: float) -> float:
    """Horas em que `side` esteve pausado nas últimas 24 h (pausas sobrepostas contam uma vez)."""
    spans = sorted(
        (max(r.at, now - DAY_S), min(r.until, now))
        for r in recent
        if r.kind == "pausa" and r.target == side
    )
    total = 0.0
    end = now - DAY_S
    for start, stop in spans:
        start = max(start, end)
        if stop > start:
            total += stop - start
            end = stop
    return total / HOUR_S


def to_rows(
    advice: Advice,
    now: float,
    mid: float | None,
    lots: Mapping[int, Lot],
    call_id: int | None = None,
    recent: Sequence[KnobRow] = (),
) -> tuple[list[KnobRow], list[str]]:
    """Os ajustes da resposta, já cortados nas faixas, e o que foi cortado ou descartado.
    `recent`: os ajustes das últimas 24 h (para o teto da pausa)."""
    rows: list[KnobRow] = []
    cut: list[str] = []

    def add(kind: str, target: str, value: float | None, hours: float) -> None:
        rows.append(KnobRow(kind, target, value, now, now + hours * HOUR_S, call_id))

    for a in advice.ajustes:
        if not math.isfinite(a.valor):
            cut.append(f"{a.botao}: valor inválido")
            continue
        value = _clamp(a.valor, RANGES[a.botao])
        if value != a.valor:
            cut.append(f"{a.botao} {a.valor} cortado para {value}")
        add(a.botao, "", value, _hours(a.horas, KNOB_HOURS))
    if advice.pausa is not None:
        side = advice.pausa.lado
        used = paused_hours(recent, side, now)
        left = math.floor(PAUSE_DAY_MAX_H - used + 1e-9)
        hours = _hours(advice.pausa.horas, PAUSE_HOURS)
        if left < PAUSE_HOURS[0]:
            cut.append(f"pausa de {side} descartada: {used:.0f} h pausada nas últimas 24 h "
                       f"(teto {PAUSE_DAY_MAX_H} h)")  # fmt: skip
        else:
            if hours > left:
                cut.append(f"pausa de {side} cortada para {left} h ({used:.0f} h nas últimas 24 h)")
                hours = left
            add("pausa", side, None, hours)
    if advice.teto_compra is not None:
        if mid is None:
            cut.append("teto de compra sem meio do book: descartado")
        else:
            low = math.ceil(mid * (1 - CEILING_BAND))
            high = math.floor(mid * (1 + CEILING_BAND))
            price = int(_clamp(advice.teto_compra.preco, (low, high)))
            if price != advice.teto_compra.preco:
                cut.append(f"teto de compra {advice.teto_compra.preco} cortado para {price}")
            add("teto_compra", "", price, _hours(advice.teto_compra.horas, CEILING_HOURS))
    for p in advice.pivos:
        lot = lots.get(p.lote)
        if lot is None:
            cut.append(f"pivô do lote {p.lote}: lote não existe")
            continue
        if lot.flag_since is None:
            cut.append(f"pivô do lote {p.lote}: lote não está travado")
            continue
        if not p.aceita:
            add("pivo", str(p.lote), None, PIVOT_HOURS)
            continue
        need = (engine.BRAIN_PIVOT_BUY_AFTER_S if lot.state is LotState.BUYING
                else engine.BRAIN_PIVOT_SELL_AFTER_S)  # fmt: skip
        # O motor só pivota com o lote travado há `need`; o ajuste vale 12 h, então serve para o
        # lote que chega lá dentro da validade. Antes disso, é cedo demais para decidir.
        if now - lot.flag_since + PIVOT_HOURS * HOUR_S < need:
            cut.append(f"pivô do lote {p.lote}: travado há {(now - lot.flag_since) / HOUR_S:.0f} h "
                       f"(o motor pivota com {need / HOUR_S:.0f} h)")  # fmt: skip
            continue
        cap = engine.PIVOT_BUY_LOSS if lot.state is LotState.BUYING else engine.PIVOT_SELL_LOSS
        loss = _clamp(p.perda_max if math.isfinite(p.perda_max) else 0.0, (0.0, cap))
        if loss != p.perda_max:
            cut.append(f"perda do pivô do lote {p.lote} cortada para {loss:.1%}")
        add("pivo", str(p.lote), loss, PIVOT_HOURS)
    c = advice.chaves
    if c is not None and not all(
        math.isfinite(v) for v in (c.teto_fracao, c.pesca_fracao, c.ouro_fracao)
    ):
        cut.append("chaves: valor inválido")
    elif c is not None:
        hours = _hours(c.horas, KNOB_HOURS)
        ceiling = _clamp(c.teto_fracao, KEY_CEILING_RANGE)
        if ceiling != c.teto_fracao:
            cut.append(f"chaves cortadas para teto {ceiling:.3f}")
        # Nomes novos em 24/12: os ajustes gravados antes eram frações de outra conta ("chave_teto"
        # até 0,818 da Pedra, "chave_pesca" do preço das chaves) e não podem valer nesta.
        add("chave_empate", "", ceiling, hours)
        bid = _clamp(c.pesca_fracao, KEY_BID_RANGE)
        if bid != c.pesca_fracao:
            cut.append(f"preço do pedido de chave cortado para {bid:.0%}")
        add("chave_pedido", "", bid, hours)
        gold = _clamp(c.ouro_fracao, KEY_GOLD_RANGE)
        if gold != c.ouro_fracao:
            cut.append(f"ouro das chaves cortado para {gold:.0%}")
        add("chave_ouro", "", gold, hours)
    return rows, cut


def knobs_at(rows: Sequence[KnobRow], now: float) -> BrainKnobs:
    """Os ajustes em vigor em `now`; o mais novo de cada botão (e lado/lote) vale."""
    latest: dict[tuple[str, str], KnobRow] = {}
    for row in sorted(rows, key=lambda r: r.at):
        if row.at <= now < row.until:
            latest[(row.kind, row.target)] = row
    values: dict[str, float] = {}
    paused: set[Side] = set()
    pivots: dict[int, float | None] = {}
    for (kind, target), row in latest.items():
        if kind == "pausa":
            paused.add(Side(target))
        elif kind == "pivo":
            pivots[int(target)] = row.value
        elif row.value is not None:
            values[kind] = row.value
    exchange = engine.Knobs(
        hold_share=values.get("metade_na_alta", engine.HOLD_SHARE),
        ladder_step=values.get("degrau_escada", engine.LADDER_STEP),
        bait_spread=values.get("linha_isca", engine.BAIT_SPREAD),
        step_back=values.get("volta_topo", engine.STEP_BACK_SHARE),
        paused=frozenset(paused),
        pivots=pivots,
    )
    ceiling = values.get("teto_compra")
    return BrainKnobs(
        exchange=exchange,
        fresh_ceiling=None if ceiling is None else int(ceiling),
        key_ceiling_share=values.get("chave_empate", materials.KEY_CEILING_SHARE),
        key_bid_share=values.get("chave_pedido", materials.KEY_BID_SHARE),
        key_gold_share=values.get("chave_ouro", KEY_GOLD_SHARE),
    )


_KNOB_NAMES = {
    "metade_na_alta": "metade segurada na alta",
    "degrau_escada": "degrau da escada",
    "linha_isca": "linha da isca",
    "volta_topo": "volta para perto do topo",
}


def describe(advice: Advice) -> list[str]:
    """O pedido em frases curtas, para o painel e os eventos."""
    out: list[str] = []
    for a in advice.ajustes:
        out.append(f"{_KNOB_NAMES[a.botao]} {a.valor:.1%} por {a.horas} h")
    if advice.pausa is not None:
        out.append(f"pausar {advice.pausa.lado} por {advice.pausa.horas} h")
    if advice.teto_compra is not None:
        price = f"{advice.teto_compra.preco:,}".replace(",", ".")
        out.append(f"teto de compra nova {price} por {advice.teto_compra.horas} h")
    for p in advice.pivos:
        out.append(
            f"pivô do lote {p.lote}: " + (f"aceita até {p.perda_max:.1%}" if p.aceita else "não")
        )
    if advice.chaves is not None:
        c = advice.chaves
        out.append(f"chaves: teto {c.teto_fracao:.3f} da Pedra, pedido a "
                   f"{c.pesca_fracao:.0%} do preço padrão, até {c.ouro_fracao:.0%} do ouro, "
                   f"por {c.horas} h")  # fmt: skip
    return out


def describe_rows(rows: Sequence[KnobRow]) -> list[str]:
    out: list[str] = []
    for r in rows:
        if r.kind == "pausa":
            out.append(f"{r.target} pausada")
        elif r.kind == "pivo":
            out.append(
                f"pivô do lote {r.target}: "
                + ("negado" if r.value is None else f"até {r.value:.1%}")
            )
        elif r.kind == "teto_compra" and r.value is not None:
            out.append(f"teto de compra nova {int(r.value):,}".replace(",", "."))
        elif r.kind in ("chave_teto", "chave_pesca"):
            continue  # de antes de 24/12: sem efeito
        elif r.kind == "chave_empate" and r.value is not None:
            out.append(f"teto da chave {r.value:.3f} da Pedra")
        elif r.kind == "chave_pedido" and r.value is not None:
            out.append(f"pedido de chave a {r.value:.0%} do preço padrão")
        elif r.kind == "chave_ouro" and r.value is not None:
            out.append(f"chaves com até {r.value:.0%} do ouro")
        elif r.value is not None:
            out.append(f"{_KNOB_NAMES.get(r.kind, r.kind)} {r.value:.1%}")
    return out
