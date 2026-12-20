"""O painel das cartas pelo DOM: funções JS de uma execução (nada fica injetado), cliques sintéticos
(`isTrusted=false`), como as masmorras. Aprendido na tela em 20/12, fundindo à mão as cartas da
vaga 1 (54 verdes, 15 azuis, 3 roxas e a tentativa da Formiga-Soldado de Épico para Lendário).

Painel `.slWin.slPanel-cartas` (dock CAÇADOR → "Cartas"; o id do painel é `cartas`), abas
`button.ctAbaBtn` (ÁLBUM, MINHAS CARTAS, FUSÃO, SOMBRAS; a aberta com `.on`).
- SOMBRAS: um `.ctSombra` por sombra (o 1º texto é a espécie); com carta, `.ctSombraCom` e `ctB<n>`
  (n = a raridade, 0 Comum … 6 Absoluto), o texto "Épico: +9% ATK nesta sombra." e os botões
  Trocar/Remover; sem carta, "Equipar carta", que abre a folha `.slModal.ctFolha` com as cartas
  livres da espécie (`.ctEscolhaGrade button.ctCard`). Remover não pergunta nada e devolve a carta
  como livre; equipar não consome a carta.
- FUSÃO: à esquerda o seletor (`.ctFusaoEsq`, com a fusão em massa `.ctMassa` em cima) com as
  cartas livres, `button.ctCard.ctEst-livre`, `ctR<n>` (a raridade), título "Épico · +9% ATK" e a
  pilha (a quantidade). Sem principal, clicar numa carta a põe de principal e o jogo preenche os materiais;
  com principal, clicar acrescenta material. Clicar num material do altar (`.ctAltarM0`,
  `.ctAltarM1`) o tira; clicar na principal limpa tudo. O painel (`.ctFusaoPainel`) diz a chance, a
  passagem ("ÉPICO → LENDÁRIO"), as falhas seguidas e "Tentativa N de 10"; `button.ctBtnFundir`
  funde. A animação (`.ctCine`) pula com um pointerdown nela quando ganha `ctCineDicaOn` (o
  resultado já veio do servidor); `ctCineOk`/`ctCineFalha` e o CONTINUAR (`button.ctCineBtn`).
- ÁLBUM: a busca ("Buscar espécie…") e os itens `.ctBolsa` ("Nv 270 | Formiga-Soldado"): o nível
  da área de cada espécie, que decide os materiais (área até 50 níveis abaixo da principal).
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.market.modals import builtin_arg
from app.market.ui import _CLOSE_WIN, _OPEN_PANEL, BENIGN_MODALS, CLOSE_MODALS_JS, Page

# Trecho comum: o painel, as abas e a leitura de uma carta.
_COMMON = r"""
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const win = () => document.querySelector('.slWin.slPanel-cartas');
  const lines = (e) => (e.innerText || '').split('\n').map((x) => x.trim()).filter(Boolean);
  const flat = (e) => (e.innerText || '').replace(/\s+/g, ' ').trim();
  const num = (re, cls) => { const m = (cls || '').match(re); return m ? Number(m[1]) : -1; };
  const cardRank = (c) => num(/\bctR(\d)\b/, c.className);
  // O nome e o atributo vêm da própria carta (`.ctCardNome`; `.ctCardStat` termina no rótulo ATK,
  // DEF ou VIDA): o jogo desenha a mesma carta no seletor, no altar e na folha de equipar, mas o
  // `title` muda (no altar é o "tirar"; na folha não há). 20/12: lido pelo title, a principal no
  // altar nunca batia ("o altar não ficou com a carta principal pedida").
  const cardTxt = (e) => ((e && (e.textContent || e.innerText)) || '').trim();
  const cardPart = (c, sel) => (c.querySelector ? c.querySelector(sel) : null);
  const card = (c) => {
    const nome = cardPart(c, '.ctCardNome');
    const stat = cardPart(c, '.ctCardStat');
    return {
      species: nome ? cardTxt(nome) : (lines(c)[1] || ''),
      rank: cardRank(c),
      attr: stat ? cardTxt(stat.lastElementChild)
        : ((c.title || '').trim().split(/\s+/).pop() || ''),
      qty: Math.max(1, num(/\u00d7\s*(\d+)/, c.innerText || '')),
    };
  };
  const same = (c, want) => {
    if (!c || !want) return false;
    const k = card(c);
    return k.species === want.species && k.rank === want.rank && k.attr === want.attr;
  };
  const tab = async (w, re) => {
    const first = (x) => re.test(lines(x)[0] || '');
    const b = [...w.querySelectorAll('button.ctAbaBtn')].find(first)
      || [...w.querySelectorAll('button')].find(first);
    if (!b) return false;
    if (!b.classList.contains('on')) { b.click(); await sl(700); }
    return true;
  };
  const shadowOf = (w, species) => [...w.querySelectorAll('.ctSombra')]
    .find((s) => (lines(s)[0] || '') === species) || null;
  const picker = () => [...w.querySelectorAll('.ctFusaoEsq button.ctCard.ctEst-livre')]
    .filter((c) => !c.closest('.ctMassa'));
"""

# O que impede a sessão: o anti-AFK (nunca respondido), modal do jogo e janela aberta (a do
# jogador: as cartas nunca fecham janela que não abriram), e o herói numa luta (20/12): na mina
# (`slInMine` no <html>), numa masmorra (o contador do auto-masmorra no HUD, como em
# `dungeon_ui`) ou no Coliseu (`twBattle`, a liga automática).
STATE_JS = r"""({benign}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const benignRe = new RegExp(benign);
  const cls = document.documentElement.classList;
  const dungeon = [...document.querySelectorAll('.slHudCountAuto')].some(vis);
  return {
    fight: cls.contains('slInMine') ? 'mina' : dungeon ? 'masmorra'
      : cls.contains('twBattle') ? 'coliseu' : '',
    afk: [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
      || [...document.querySelectorAll('.slModal')]
        .some((m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText)),
    modals: [...document.querySelectorAll('.slModal')]
      .filter((m) => vis(m) && !benignRe.test(m.innerText))
      .map((m) => (m.innerText || '').slice(0, 60).replace(/\n/g, ' ')),
    windows: [...document.querySelectorAll('.slWin')].filter(vis)
      .map((w) => (w.innerText || '').slice(0, 40).replace(/\n/g, ' ')),
  };
}"""

# Abre o painel (se preciso) e lê as sombras e as cartas livres. Deixa o painel aberto na FUSÃO,
# com o altar limpo.
READ_JS = (
    r"""async () => {
  const until = Date.now() + 10000;"""
    + _COMMON
    + _OPEN_PANEL
    + r"""
  const opened = await openPanel('cartas', 'hunter', /^Cartas/i);
  if (!opened.ok) return {ok: false, why: opened.why === 'sem_item' ? 'sem_cartas' : opened.why};
  let w = win();
  for (let i = 0; i < 20 && !w.querySelector('.ctAbaBtn, .ctSombra, .ctCard'); i += 1) await sl(250);
  if (!(await tab(w, /^SOMBRAS/))) return {ok: false, why: 'sem_aba_sombras'};
  for (let i = 0; i < 12 && !w.querySelector('.ctSombra'); i += 1) await sl(250);
  const shadows = [...w.querySelectorAll('.ctSombra')].map((s) => {
    const t = flat(s);
    const has = s.classList.contains('ctSombraCom');
    const attr = (t.match(/:\s*\+[\d,]+%\s*(ATK|DEF|VIDA)\s+nesta sombra/) || [])[1] || '';
    const atk = (t.match(/ATRIBUTOS PRÓPRIOS\s+ATK\s+([\d.]+)/) || [])[1] || '0';
    return {
      species: lines(s)[0] || '',
      rank: has ? num(/\bctB(\d)\b/, s.className) : -1,
      attr: has ? attr : '',
      atk: Number(atk.replace(/\./g, '')),
      level: num(/Nv\s*(\d+)/, t),
    };
  });
  if (!(await tab(w, /^FUSÃO/))) return {ok: false, why: 'sem_aba_fusao'};
  for (let i = 0; i < 12 && !w.querySelector('.ctFusaoEsq'); i += 1) await sl(250);
  const clear = [...w.querySelectorAll('button')].find((b) => /^Limpar$/.test((b.innerText || '').trim()));
  if (clear && !clear.disabled) { clear.click(); await sl(400); }
  const free = picker().map(card);
  // A garantia de cada passagem com carta livre (20/12: as falhas seguidas são da passagem, não da
  // carta; a Guardião de Mármore, nunca fundida, mostrou as 4 falhas da Formiga): a carta vira
  // principal só para o painel mostrar, e o Limpar desfaz.
  const passes = {};
  const ranks = [...new Set(free.map((c) => c.rank))].filter((r) => r >= 0);
  for (const r of ranks) {
    const c = picker().find((x) => cardRank(x) === r);
    if (!c) continue;
    c.click();
    await sl(500);
    const painel = w.querySelector('.ctFusaoPainel');
    const t = painel ? flat(painel) : '';
    const attempt = num(/Tentativa\s*(\d+)\s*de\s*\d+/, t);
    const of = num(/Tentativa\s*\d+\s*de\s*(\d+)/, t);
    if (attempt > 0 && of > 0) passes[r] = {fails: attempt - 1, of};
    const b = [...w.querySelectorAll('button')].find((x) => /^Limpar$/.test((x.innerText || '').trim()));
    if (b && !b.disabled) { b.click(); await sl(300); }
  }
  return {ok: true, shadows, free, passes};
}"""
)

# O nível da área de cada espécie pela busca do Álbum; o filtro, a ordem e o capítulo do jogador
# voltam como estavam.
AREAS_JS = (
    r"""async ({names}) => {"""
    + _COMMON
    + r"""
  const w = win();
  if (!w) return {ok: false, why: 'sem_janela'};
  if (!(await tab(w, /^ÁLBUM/))) return {ok: false, why: 'sem_aba_album'};
  const input = [...w.querySelectorAll('input')].find((i) => /Buscar/i.test(i.placeholder || ''));
  if (!input) return {ok: false, why: 'sem_busca'};
  const setV = (el, v, ev) => {
    const proto = el.tagName === 'SELECT' ? HTMLSelectElement.prototype : HTMLInputElement.prototype;
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, v);
    el.dispatchEvent(new Event(ev, {bubbles: true}));
  };
  const sels = [...w.querySelectorAll('select')];
  const before = sels.map((s) => s.value);
  for (const s of sels) if (s.value !== '0') setV(s, '0', 'change');
  const caps = [...w.querySelectorAll('button.ctCap')];
  const capOn = caps.find((c) => c.classList.contains('on'));
  const all = caps.find((c) => /^TODOS/.test(lines(c)[0] || ''));
  if (all && all !== capOn) { all.click(); await sl(400); }
  const areas = {};
  for (const name of names) {
    setV(input, name, 'input');
    let nv = -1;
    for (let i = 0; i < 8 && nv < 0; i += 1) {
      await sl(250);
      const hit = [...w.querySelectorAll('.ctBolsa')].find((b) => {
        const l = lines(b);
        return l.length && l[l.length - 1] === name;
      });
      if (hit) nv = num(/Nv\s*(\d+)/, flat(hit));
    }
    if (nv > 0) areas[name] = nv;
  }
  setV(input, '', 'input');
  sels.forEach((s, i) => { if (s.value !== before[i]) setV(s, before[i], 'change'); });
  if (capOn && all && capOn !== all) { capOn.click(); await sl(300); }
  return {ok: true, areas};
}"""
)

# Uma fusão no altar: a principal e os dois materiais pedidos (nunca os que o jogo preencheria),
# conferidos no altar antes do FUNDIR; a animação pula assim que o jogo deixa.
FUSE_JS = (
    r"""async ({principal, materials}) => {"""
    + _COMMON
    + r"""
  const w = win();
  if (!w) return {ok: false, why: 'sem_janela'};
  if (!(await tab(w, /^FUSÃO/))) return {ok: false, why: 'sem_aba_fusao'};
  const btn = (re) => [...w.querySelectorAll('button')].filter(vis)
    .find((b) => re.test((b.innerText || '').trim()));
  const clear = async () => {
    const b = btn(/^Limpar$/);
    if (b && !b.disabled) { b.click(); await sl(400); }
  };
  const slotCard = (sel) => {
    const s = w.querySelector(sel);
    return s ? s.querySelector('.ctCard') : null;
  };
  const mats = () => ['.ctAltarM0', '.ctAltarM1'].map(slotCard).filter(Boolean);
  await clear();
  const head = picker().find((c) => same(c, principal));
  if (!head) return {ok: false, why: 'sem_principal'};
  head.click();
  await sl(700);
  const p = slotCard('.ctAltar-principal');
  if (!p || !same(p, principal)) { await clear(); return {ok: false, why: 'principal'}; }
  for (const sel of ['.ctAltarM0', '.ctAltarM1']) {
    const c = slotCard(sel);
    if (c) { (c.closest('button') || c).click(); await sl(400); }
  }
  if (mats().length) { await clear(); return {ok: false, why: 'material_preso'}; }
  for (const want of materials) {
    const had = mats().length;
    const c = picker().find((x) => same(x, want));
    if (!c) { await clear(); return {ok: false, why: 'sem_material', detail: [want.species]}; }
    c.click();
    for (let i = 0; i < 8 && mats().length === had; i += 1) await sl(150);
    if (mats().length !== had + 1) {
      await clear();
      return {ok: false, why: 'material_recusado', detail: [want.species]};
    }
  }
  const put = mats();
  const okAltar = same(slotCard('.ctAltar-principal'), principal) && put.length === 2
    && materials.every((m) => put.filter((c) => same(c, m)).length
      >= materials.filter((x) => x.species === m.species && x.rank === m.rank && x.attr === m.attr).length);
  if (!okAltar) { await clear(); return {ok: false, why: 'altar_diferente'}; }
  const painel = w.querySelector('.ctFusaoPainel');
  const t = painel ? flat(painel) : '';
  const info = {
    chance: num(/CHANCE AGORA\s*(\d+)%/, t),
    passage: ((t.match(/([A-ZÁÉÍÓÚÂÊÔÃÕÇ]+)\s*→\s*([A-ZÁÉÍÓÚÂÊÔÃÕÇ]+)/) || [''])[0]),
    fails: Math.max(0, num(/(\d+)\s*falha/, t)),
    attempt: num(/Tentativa\s*(\d+)\s*de\s*\d+/, t),
    of: num(/Tentativa\s*\d+\s*de\s*(\d+)/, t),
  };
  const go = w.querySelector('button.ctBtnFundir');
  if (!go || go.disabled) { await clear(); return {ok: false, why: 'sem_fundir', info}; }
  go.click();
  let result = '';
  let text = '';
  for (let i = 0; i < 150; i += 1) {
    await sl(100);
    const cine = [...document.querySelectorAll('.ctCine')].find(vis);
    if (!cine) continue;
    if (cine.classList.contains('ctCineDicaOn')) {
      cine.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}));
    }
    if (cine.classList.contains('ctCineOk')) result = 'ok';
    else if (cine.classList.contains('ctCineFalha')) result = 'falha';
    const cont = [...document.querySelectorAll('button.ctCineBtn')].find(vis);
    if (cont && result) {
      text = flat(cine).slice(0, 300);
      cont.click();
      await sl(600);
      break;
    }
  }
  if (!result) return {ok: false, why: 'sem_resultado', info};
  return {ok: true, why: result, info, detail: [text]};
}"""
)

# Tira a carta da sombra (ela volta livre).
UNEQUIP_JS = (
    r"""async ({species}) => {"""
    + _COMMON
    + r"""
  const w = win();
  if (!w) return {ok: false, why: 'sem_janela'};
  if (!(await tab(w, /^SOMBRAS/))) return {ok: false, why: 'sem_aba_sombras'};
  let s = shadowOf(w, species);
  if (!s) return {ok: false, why: 'sem_sombra'};
  if (!s.classList.contains('ctSombraCom')) return {ok: true, why: 'vazia'};
  const b = [...s.querySelectorAll('button')].find((x) => (x.innerText || '').trim() === 'Remover');
  if (!b || b.disabled) return {ok: false, why: 'sem_remover'};
  b.click();
  for (let i = 0; i < 16; i += 1) {
    await sl(250);
    s = shadowOf(w, species);
    if (s && !s.classList.contains('ctSombraCom')) return {ok: true};
  }
  return {ok: false, why: 'nao_saiu'};
}"""
)

# Põe na sombra vazia a carta livre da espécie com a raridade e o atributo pedidos.
EQUIP_JS = (
    r"""async ({species, rank, attr}) => {"""
    + _COMMON
    + r"""
  const w = win();
  if (!w) return {ok: false, why: 'sem_janela'};
  if (!(await tab(w, /^SOMBRAS/))) return {ok: false, why: 'sem_aba_sombras'};
  let s = shadowOf(w, species);
  if (!s) return {ok: false, why: 'sem_sombra'};
  if (s.classList.contains('ctSombraCom')) return {ok: false, why: 'ocupada'};
  const b = [...s.querySelectorAll('button')]
    .find((x) => /^Equipar carta$/i.test((x.innerText || '').trim()));
  if (!b || b.disabled) return {ok: false, why: 'sem_carta'};
  b.click();
  let sheet = null;
  for (let i = 0; i < 16 && !sheet; i += 1) {
    await sl(250);
    sheet = [...document.querySelectorAll('.slModal')]
      .find((m) => vis(m) && m.querySelector('.ctEscolhaGrade')) || null;
  }
  if (!sheet) return {ok: false, why: 'sem_folha'};
  const want = {species, rank, attr};
  const pick = [...sheet.querySelectorAll('button.ctCard')].find((c) => same(c, want));
  if (!pick) {
    const seen = [...sheet.querySelectorAll('button.ctCard')].map(flat);
    const x = [...sheet.querySelectorAll('button')]
      .find((y) => y.classList.contains('slFechar') || /^(✕|Fechar|Cancelar)$/.test((y.innerText || '').trim()));
    if (x) x.click();
    return {ok: false, why: 'sem_essa_carta', detail: seen};
  }
  pick.click();
  for (let i = 0; i < 16; i += 1) {
    await sl(250);
    s = shadowOf(w, species);
    if (s && s.classList.contains('ctSombraCom')) {
      return {ok: true, rank: num(/\bctB(\d)\b/, s.className)};
    }
  }
  return {ok: false, why: 'nao_entrou'};
}"""
)

# Sem ninguém na tela remota (a sessão só roda assim), as janelas que sobraram abertas fecham pelo ✕
# ou Esc, como as masmorras fazem com os modais (dono, 29/11: "pode fechar as janelas que aparecem
# e que não vai usar").
CLOSE_WINDOWS_JS = (
    r"""async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _CLOSE_WIN
    + r"""
  const closed = [];
  for (const w of [...document.querySelectorAll('.slWin')].filter(vis)) {
    const name = ((w.querySelector('.slWinTitle') || w).textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
    const how = await closeWin(w);
    if (how !== 'aberta') closed.push('fechou ' + name);
  }
  return {ok: true, detail: closed};
}"""
)

CLOSE_JS = (
    r"""async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _CLOSE_WIN
    + r"""
  const w = document.querySelector('.slWin.slPanel-cartas');
  if (!w) return {ok: true};
  const how = await closeWin(w);
  return how === 'aberta' ? {ok: false, why: 'janela_aberta'} : {ok: true, detail: [how]};
}"""
)


@dataclass(frozen=True, slots=True)
class Shadow:
    species: str
    rank: int  # -1 = sem carta
    attr: str = ""
    atk: int = 0
    level: int = 0

    @property
    def card(self) -> bool:
        return self.rank >= 0


@dataclass(frozen=True, slots=True)
class Card:
    species: str
    rank: int
    attr: str
    qty: int = 1

    def arg(self) -> dict[str, Any]:
        return {"species": self.species, "rank": self.rank, "attr": self.attr}


@dataclass(frozen=True, slots=True)
class Fused:
    ok: bool
    why: str = ""  # ok | falha, ou o motivo de não ter fundido
    chance: int = -1
    passage: str = ""
    fails: int = 0  # falhas seguidas da passagem antes desta
    attempt: int = -1
    of: int = -1
    detail: tuple[str, ...] = field(default_factory=tuple)

    @property
    def up(self) -> bool:
        return self.ok and self.why == "ok"


@dataclass(frozen=True, slots=True)
class Result:
    ok: bool
    why: str = ""
    detail: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class Read:
    """Uma leitura do painel: as sombras, as cartas livres e a garantia de cada passagem que o
    painel mostrou ({raridade: (falhas seguidas, a garantida)})."""

    result: Result
    shadows: list[Shadow] = field(default_factory=list)
    free: list[Card] = field(default_factory=list)
    passes: dict[int, tuple[int, int]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Screen:
    afk: bool = False
    modals: tuple[str, ...] = ()
    windows: tuple[str, ...] = ()
    fight: str = ""  # "mina", "masmorra", "coliseu" ou vazio


def _int(value: object, default: int = -1) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _result(raw: Any) -> Result:
    if not isinstance(raw, dict):
        return Result(False, "resposta_invalida")
    detail = raw.get("detail")
    items = tuple(str(d) for d in detail) if isinstance(detail, list) else ()
    return Result(bool(raw.get("ok")), str(raw.get("why") or ""), items)


def _card(raw: object) -> Card | None:
    if not isinstance(raw, dict) or not raw.get("species"):
        return None
    rank = _int(raw.get("rank"))
    if rank < 0:
        return None
    qty = max(1, _int(raw.get("qty"), 1))
    return Card(str(raw["species"]), rank, str(raw.get("attr") or ""), qty)


def _shadow(raw: object) -> Shadow | None:
    if not isinstance(raw, dict) or not raw.get("species"):
        return None
    return Shadow(str(raw["species"]), _int(raw.get("rank")), str(raw.get("attr") or ""),
                  max(0, _int(raw.get("atk"), 0)), max(0, _int(raw.get("level"), 0)))  # fmt: skip


class CardsUI:
    def __init__(self, page: Page, rules: Callable[[], list[list[str]]] = builtin_arg) -> None:
        self._page = page
        self._rules = rules

    async def screen(self) -> Screen:
        raw = await self._page.evaluate(STATE_JS, {"benign": BENIGN_MODALS})
        if not isinstance(raw, dict):
            return Screen()
        return Screen(bool(raw.get("afk")), tuple(str(m) for m in raw.get("modals") or ()),
                      tuple(str(w) for w in raw.get("windows") or ()),
                      str(raw.get("fight") or ""))  # fmt: skip

    async def clear(self) -> Result:
        """Fecha os modais (as regras e o Esc) e as janelas que sobraram (✕ ou Esc)."""
        arg = {"known": self._rules(), "esc": True, "benign": BENIGN_MODALS, "skip": ""}
        modals = _result(await self._page.evaluate(CLOSE_MODALS_JS, arg))
        windows = _result(await self._page.evaluate(CLOSE_WINDOWS_JS))
        return Result(modals.ok and windows.ok, modals.why or windows.why,
                      modals.detail + windows.detail)  # fmt: skip

    async def read(self) -> Read:
        raw = await self._page.evaluate(READ_JS)
        result = _result(raw)
        if not result.ok or not isinstance(raw, dict):
            return Read(result)
        shadows = [s for s in map(_shadow, raw.get("shadows") or []) if s is not None]
        free = [c for c in map(_card, raw.get("free") or []) if c is not None]
        passes: dict[int, tuple[int, int]] = {}
        seen = raw.get("passes")
        for rank, p in seen.items() if isinstance(seen, dict) else ():
            if isinstance(p, dict) and str(rank).isdigit():
                fails, of = _int(p.get("fails")), _int(p.get("of"))
                if fails >= 0 and of > 0:
                    passes[int(rank)] = (fails, of)
        return Read(result, shadows, free, passes)

    async def areas(self, names: list[str]) -> tuple[Result, dict[str, int]]:
        raw = await self._page.evaluate(AREAS_JS, {"names": names})
        result = _result(raw)
        found: dict[str, int] = {}
        if result.ok and isinstance(raw, dict) and isinstance(raw.get("areas"), dict):
            for name, level in raw["areas"].items():
                if _int(level) > 0:
                    found[str(name)] = level
        return result, found

    async def fuse(self, principal: Card, materials: tuple[Card, Card]) -> Fused:
        arg = {"principal": principal.arg(), "materials": [m.arg() for m in materials]}
        raw = await self._page.evaluate(FUSE_JS, arg)
        result = _result(raw)
        info = raw.get("info") if isinstance(raw, dict) else None
        info = info if isinstance(info, dict) else {}
        return Fused(result.ok, result.why, _int(info.get("chance")),
                     str(info.get("passage") or ""), max(0, _int(info.get("fails"), 0)),
                     _int(info.get("attempt")), _int(info.get("of")), result.detail)  # fmt: skip

    async def unequip(self, species: str) -> Result:
        return _result(await self._page.evaluate(UNEQUIP_JS, {"species": species}))

    async def equip(self, species: str, rank: int, attr: str) -> Result:
        arg = {"species": species, "rank": rank, "attr": attr}
        return _result(await self._page.evaluate(EQUIP_JS, arg))

    async def close(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_JS))
