"""Os scripts da mina rodando no node com uma página de mentira: o painel da Mineração (como
visto em 08/12) e o mapa da mina (veios, câmera e o herói)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.routines import mine_ui

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node não instalado")


def _run(tmp_path: Path, source: str) -> dict[str, Any]:
    assert NODE is not None
    path = tmp_path / "page.js"
    path.write_text(source, encoding="utf-8")
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(path)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-1200:]
    out: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return out


# Elemento mínimo: classes, atributos, texto, filhos (para os seletores que os scripts usam).
_EL = """
const log = [];
class El {
  constructor(cls, text, opts = {}) {
    this.cls = new Set(cls.split(' ').filter(Boolean));
    this.text = text || '';
    this.attrs = opts.attrs || {};
    this.dataset = opts.dataset || {};
    this.kids = opts.kids || [];
    this.onclick = opts.onclick || null;
    this.disabled = !!opts.disabled;
    this.hidden = false;
  }
  get innerText() { return this.text; }
  get classList() {
    const s = this.cls;
    return {contains: (c) => s.has(c), add: (c) => s.add(c), remove: (c) => s.delete(c)};
  }
  getAttribute(n) { return n in this.attrs ? this.attrs[n] : null; }
  getBoundingClientRect() { return {width: this.hidden ? 0 : 100}; }
  click() { if (this.disabled) return; if (this.onclick) this.onclick(this); }
  matches(sel) {
    return sel.split(',').some((one) => {
      const parts = one.trim().split(' ').pop().split('.');
      const tag = parts.shift();
      if (tag && !['button', 'section', 'div', 'span'].includes(tag)) return false;
      if (tag && this.tag && tag !== this.tag) return false;
      return parts.every((c) => this.cls.has(c));
    });
  }
  all() { return this.kids.flatMap((k) => [k, ...k.all()]); }
  querySelectorAll(sel) { return this.all().filter((e) => e.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
const tagged = (tag, cls, text, opts) => {
  const e = new El(cls, text, opts);
  e.tag = tag;
  return e;
};
"""

_PANEL = (
    _EL
    + """
const st = {gate: 'pve', room: 2, ticket: 'blue', red: 3, panelOpen: false, entered: false,
  modal: null};
const portalBlue = tagged('button', 'pgC b', 'Portal azul', {attrs: {'aria-checked': 'true'},
  onclick: () => { log.push('portal:azul'); st.gate = 'pve'; }});
const portalRed = tagged('button', 'pgC r', 'Portal vermelho', {attrs: {'aria-checked': 'false'},
  onclick: () => { log.push('portal:vermelho'); st.gate = 'pvp'; }});
const rooms = [0, 1, 2].map((i) => {
  const you = i === 2 ? [tagged('span', 'pgYou', 'VOCÊ · Nv 449')] : [];
  return tagged('button', 'pgB pgB3' + (i < 2 ? ' low' : ''), ['50-199', '200-399', '400+'][i],
    {kids: you, attrs: {'aria-pressed': 'false'},
      onclick: () => { log.push('sala:' + i); st.room = i; }});
});
const tk = (kind) => tagged('button', 'pgTkC ' + kind, kind, {attrs: {'aria-pressed': 'false'},
  kids: [tagged('span', 'x', '\\u00d7' + (kind === 'red' ? st.red : 2))],
  onclick: () => { log.push('bilhete:' + kind); st.ticket = kind; }});
const tickets = {blue: tk('blue'), gold: tk('gold'), red: tk('red')};
const buy = tagged('button', 'pgTkBuy', 'Comprar dourado 10', {onclick: () => log.push('COMPROU')});
const go = tagged('button', 'goGate', 'Entrar', {onclick: () => {
  log.push('entrar:' + st.gate + ':' + st.room + ':' + st.ticket);
  if (st.ticket === 'gold' || st.room < 2) st.modal = 'confirmar';
  else st.entered = true;
}});
const sync = () => {
  portalBlue.attrs['aria-checked'] = String(st.gate === 'pve');
  portalRed.attrs['aria-checked'] = String(st.gate === 'pvp');
  rooms.forEach((r, i) => { r.attrs['aria-pressed'] = String(st.room === i); });
  for (const [k, b] of Object.entries(tickets)) {
    b.attrs['aria-pressed'] = String(st.ticket === k);
    b.disabled = (st.gate === 'pve' && k === 'red') || (k === 'red' && st.red < 1);
    b.kids[0].text = '\\u00d7' + (k === 'red' ? st.red : 2);
  }
  go.text = st.gate === 'pvp' ? (st.room < 2 ? 'Entrar | invadir · 10 min' : 'Entrar | 400+ · 1h')
    : 'Entrar | 2h de mina';
};
const section = tagged('section', 'pg pg3', '', {kids: []});
Object.defineProperty(section, 'dataset', {get: () => ({gate: st.gate})});
Object.defineProperty(section, 'kids', {get: () => {
  sync();
  return [...(st.gate === 'pvp' ? rooms : []), ...Object.values(tickets), buy, go];
}});
const tab = tagged('button', '', 'ENTRAR', {onclick: () => log.push('aba:entrar')});
const tabs = tagged('div', 'mnTabs', '', {kids: [tab]});
const panel = tagged('div', 'slWin slPanel-mining', '', {kids: []});
Object.defineProperty(panel, 'kids', {get: () => [tabs, tab, portalBlue, portalRed, section]});
const dock = tagged('button', 'slHudDockBtn', 'Aventura', {dataset: {cat: 'adventure'},
  onclick: () => log.push('dock')});
const item = tagged('button', 'slHudDrawerItem', 'Mineração\\nA mina, as picaretas',
  {onclick: () => { log.push('menu'); st.panelOpen = true; }});
const back = tagged('button', '', 'Voltar',
  {onclick: () => { log.push('voltar'); st.modal = null; }});
const modal = tagged('div', 'slModal', 'Usar o Bilhete Dourado?', {kids: [back]});
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-mining') return st.panelOpen ? panel : null;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === 'button.slHudDockBtn') return [dock];
    if (sel === 'button.slHudDrawerItem') return [item];
    if (sel === '.slModal') return st.modal ? [modal] : [];
    throw new Error('seletor inesperado: ' + sel);
  },
};
globalThis.setTimeout = (f) => { f(); return 0; };
"""
)


def _enter(tmp_path: Path, setup: str) -> dict[str, Any]:
    arg = json.dumps({"benign": "CHAVE LIBERADA"})
    return _run(tmp_path, _PANEL + setup + f"\n({mine_ui.ENTER_RED_JS})({arg})"
                ".then((r) => console.log(JSON.stringify({r, log, st})));\n")  # fmt: skip


def test_red_portal_is_entered_in_the_own_room_with_the_red_ticket(tmp_path: Path) -> None:
    out = _enter(tmp_path, "")
    assert out["log"] == ["dock", "menu", "aba:entrar", "portal:vermelho", "bilhete:red",
                          "entrar:pvp:2:red"]  # fmt: skip
    assert out["r"] == {"ok": True, "why": "Entrar | 400+ · 1h",
                        "detail": ["Entrar | 400+ · 1h", "3"]}  # fmt: skip
    assert out["st"]["entered"] is True and "COMPROU" not in out["log"]


def test_never_enters_as_an_invader_nor_buys_a_ticket(tmp_path: Path) -> None:
    # O painel lembrou uma sala de baixo: volta para a da faixa antes de entrar.
    out = _enter(tmp_path, "st.panelOpen = true; st.gate = 'pvp'; st.room = 0;")
    assert out["log"][-2:] == ["bilhete:red", "entrar:pvp:2:red"]
    assert "sala:2" in out["log"]
    # Sem bilhete vermelho: não entra (e não compra o Dourado).
    out = _enter(tmp_path, "st.red = 0;")
    assert out["r"]["ok"] is False and out["r"]["why"] == "sem_bilhete_vermelho"
    assert not any(x.startswith("entrar") for x in out["log"]) and "COMPROU" not in out["log"]


def test_an_unexpected_confirmation_is_cancelled(tmp_path: Path) -> None:
    # O clique no bilhete vermelho não pegou (o Dourado continua): nem chega a entrar.
    out = _enter(tmp_path, "tickets.red.onclick = () => log.push('bilhete:red:ignorado');")
    assert out["r"]["why"] == "bilhete_errado"
    assert not any(x.startswith("entrar") for x in out["log"])


# O mapa: veios no `__lvlMine` (o que o gancho junta do `miningPush`), o clique de veio do próprio
# jogo (`world.mine.click`) e o herói pelo `__lvlPerf.inspect()`, como na mina em 08/12.
_MAP = (
    _EL
    + """
const now0 = 1000;
globalThis.performance = {now: () => now0};
const clicks = [];
globalThis.window = globalThis;
globalThis.setTimeout = (f) => { f(); return 0; };
let own = {x: 4000, y: 3000, moving: false};
window.__lvlPerf = {inspect: () => ({own})};
const entries = new Map([[45, {actor: {kind: 1, x: own.x, y: own.y}}]]);
const world = {entities: {own: 45, entries},
  mine: {click: (x, y) => { clicks.push([Math.round(x), Math.round(y)]); return true; }}};
const vein = (id, kind, x, y, extra = {}) => [id, {at: now0,
  vein: {id, kind, x, y, done: 0, loads: 2, respawnMs: 0, gone: false, crowd: [], ...extra}}];
window.__lvlMine = {game: {scene: {getScene: () => world}}, rares: {}, loads: 0,
  veins: new Map()};
const html = new Set(['slMine', 'slInMine']);
const auto = tagged('button', 'mnP mnAuto off', 'AUTO\\\\nDesligado', {
  attrs: {'aria-pressed': 'false'},
  onclick: (b) => {
    const on = b.attrs['aria-pressed'] !== 'true';
    b.attrs['aria-pressed'] = String(on);
    b.text = on ? 'AUTO\\\\nLigado' : 'AUTO\\\\nDesligado';
    if (on) b.cls.delete('off'); else b.cls.add('off');
    log.push('auto:' + on);
  }});
let cardText = '';
const card = tagged('div', 'mnCard', '');
Object.defineProperty(card, 'text', {get: () => cardText});
card.getBoundingClientRect = () => ({width: cardText ? 100 : 0});
let bossText = '';
const boss = tagged('div', 'mnBoss', '');
Object.defineProperty(boss, 'text', {get: () => bossText});
boss.getBoundingClientRect = () => ({width: bossText ? 100 : 0});
globalThis.document = {
  documentElement: {classList: {contains: (c) => html.has(c)}},
  querySelector: (sel) => {
    if (sel === 'button.mnAuto') return auto;
    if (sel === '.mnCard') return card;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === '.mnBoss') return [boss];
    throw new Error('seletor inesperado: ' + sel);
  },
};
const step = (arg) => (__STEP__)(arg);
const ARG = {focus: 'rubra', load: 62, speed: 150, slack: 8, fill: ['lunar', 'ambar']};
"""
)


def _map(tmp_path: Path, body: str) -> dict[str, Any]:
    source = _MAP.replace("__STEP__", mine_ui.STEP_JS) + "\n(async () => {\n" + body + "\n})();\n"
    return _run(tmp_path, source)


def test_ready_rubra_is_clicked_even_off_screen(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  // Longe e fora da tela (08/12, navegador a 100%): o jogo leva o herói até ela.
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 9026, 2931), vein(1, 'cristal', 3900, 2800)]);
  // A bag de agora (o último golpe): duas pilhas de rubra somam.
  window.__lvlMine.bag = [{itemId: 'pedra-rubra', qty: 2}, {itemId: 'pedrinha-da-mina', qty: 300},
    {itemId: 'pedra-rubra', qty: 1}];
  const r = await step(ARG);
  console.log(JSON.stringify({r, clicks, log}));
""",
    )
    assert out["clicks"] == [[9026, 2901]]
    assert out["r"]["phase"] == "rubra pronta"
    assert out["r"]["bag"] == {"pedra-rubra": 3, "pedrinha-da-mina": 300}
    assert out["log"] == []  # o AUTO já estava desligado


def test_one_lunar_and_one_ambar_fit_in_the_rubra_gap(tmp_path: Path) -> None:
    # A sala azul de 08/12: rubra no centro, o lunar a ~900 dela e os âmbar a oeste.
    out = _map(
        tmp_path,
        """
  own = {x: 4026, y: 2931, moving: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 299000}),
    vein(1, 'lunar', 3155, 3094),
    vein(7, 'ambar', 2122, 4019),
    vein(6, 'ambar', 1523, 4291),
  ]);
  const first = await step(ARG);
  // Minerando o lunar com tempo de sobra até a rubra: o AUTO encadeia a 2ª carga.
  cardText = 'lunar\\\\n0:40\\\\nrestantes\\\\n20 / 50\\\\n1\\\\n20%';
  const mining = await step(ARG);
  console.log(JSON.stringify({first, mining, clicks, log}));
""",
    )
    # Lunar x2 e depois um âmbar x2 cabem nos ~300 s: começa pelo lunar (o par mais curto).
    assert out["first"]["phase"] == "lunar x2 (4 cargas até a rubra em 299s)"
    assert out["clicks"] == [[3155, 3064]]
    assert out["mining"]["phase"] == "minerando lunar"
    assert out["log"] == ["auto:true"]


def test_only_the_asked_colors_fill_the_gap(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  own = {x: 4026, y: 2931, moving: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 299000}),
    vein(1, 'lunar', 3155, 3094),
    vein(7, 'ambar', 2122, 4019),
  ]);
  const r = await step({...ARG, fill: ['ambar']});
  console.log(JSON.stringify({r, clicks}));
""",
    )
    assert out["r"]["phase"].startswith("ambar x2")
    assert out["clicks"] == [[2122, 3989]]


def test_a_load_that_would_miss_the_rubra_is_not_chained(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  auto.click(); log.length = 0;
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 60000}),
    vein(1, 'lunar', 3600, 3000, {done: 1})]);
  cardText = 'lunar\\\\n0:40\\\\nrestantes\\\\n20 / 50\\\\n1\\\\n20%';
  const r = await step(ARG);
  console.log(JSON.stringify({r, log}));
""",
    )
    assert out["r"]["phase"] == "minerando lunar (só esta carga)"
    assert out["log"] == ["auto:false"]


def test_a_big_vein_with_someone_in_its_seat_is_full_and_a_rival_on_a_vein_is_skipped(
    tmp_path: Path,
) -> None:
    out = _map(
        tmp_path,
        """
  const seat = {entity: 36, total: 90, coming: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra-grande', 4026, 2931, {left: seat}),
    vein(1, 'rubra', 3600, 3000),
  ]);
  // Um rival em pé no veio comum.
  entries.set(36, {actor: {kind: 1, x: 3600, y: 2975}});
  const r = await step(ARG);
  console.log(JSON.stringify({r, clicks}));
""",
    )
    assert out["clicks"] == []
    assert "rival em cima" in out["r"]["phase"]


def test_waiting_for_the_rubra_mines_a_crystal_next_to_it(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  // Rubra grande ocupada por outro, nada colorido livre: um cristal perto dela.
  const seat = {entity: 36, total: 90, coming: false};
  window.__lvlMine.veins = new Map([vein(0, 'rubra-grande', 4026, 2931, {left: seat}),
    vein(5, 'cristal', 4200, 3100), vein(6, 'cristal', 7000, 7000)]);
  const r1 = await step(ARG);
  const c1 = clicks.slice();
  // Sem cristal livre perto: o AUTO minera o mais perto.
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 30000})]);
  window.__lvlMine.step.lastTap = 0;
  const r2 = await step(ARG);
  console.log(JSON.stringify({r1, c1, r2, log}));
""",
    )
    assert out["r1"]["phase"] == "esperando rubra ocupada"
    assert out["c1"] == [[4200, 3070]]
    assert out["r2"]["phase"] == "esperando rubra em 30s: AUTO"
    assert out["log"][-1] == "auto:true"


def test_out_of_the_mine_says_so(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  html.delete('slInMine');
  console.log(JSON.stringify(await step(ARG)));
""",
    )
    assert out == {"ok": True, "inMine": False}


# A queda na Praça (08/12): a caixa `.mnDown` com Renascer, "Trocar de sala em Ns" e Sair da mina.
_DOWN = (
    _EL
    + """
const st = {down: true, swapIn: 2, rare: false};
let ticks = 0;
globalThis.setTimeout = (f) => { ticks += 1; if (st.swapIn > 0) st.swapIn -= 1; f(); return 0; };
const rise = tagged('button', 'slBtn mnDownRise', 'RENASCER',
  {onclick: () => { log.push('renascer'); st.down = false; }});
const swap = tagged('button', 'slBtn mnDownSwap', 'Trocar de sala',
  {onclick: () => { log.push('trocar'); if (!st.rare) st.down = false; }});
Object.defineProperty(swap, 'disabled', {get: () => st.swapIn > 0});
const box = tagged('div', 'slPvpDownBox mnDown', 'VOCÊ CAIU\\\\nDERRUBADO POR\\\\nShikigami',
  {kids: [rise, swap]});
box.getBoundingClientRect = () => ({width: st.down ? 100 : 0});
globalThis.document = {
  querySelectorAll: (sel) => {
    if (sel === '.mnDown') return [box];
    throw new Error('seletor inesperado: ' + sel);
  },
};
"""
)


def _down(tmp_path: Path, setup: str, arg: dict[str, Any]) -> dict[str, Any]:
    return _run(tmp_path, _DOWN + setup + f"\n({mine_ui.RISE_JS})({json.dumps(arg)})"
                ".then((r) => console.log(JSON.stringify({r, log, st})));\n")  # fmt: skip


def test_after_a_fall_it_switches_room_as_soon_as_the_game_lets_it(tmp_path: Path) -> None:
    out = _down(tmp_path, "", {"swap": True, "waitMs": 60_000})
    assert out["log"] == ["trocar"]
    assert out["r"]["ok"] is True and out["r"]["why"] == "trocou_de_sala"
    assert "Shikigami" in out["r"]["detail"][0]


def test_with_a_rare_in_the_bag_the_switch_fails_and_it_rises(tmp_path: Path) -> None:
    out = _down(tmp_path, "st.rare = true;", {"swap": True, "waitMs": 60_000})
    assert out["log"] == ["trocar", "renascer"]
    assert out["r"]["why"] == "renasceu" and out["r"]["ok"] is True
    out = _down(tmp_path, "", {"swap": False, "waitMs": 60_000})
    assert out["log"] == ["renascer"]


def test_a_big_vein_load_counts_as_a_long_one_in_the_plan(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  // Rubra volta em 120 s e o lunar grande fica a ~18 s: com a carga de ~62 s caberia (~98 s), com
  // a do grande (~100 s, 08/12) não cabe: espera perto da rubra.
  own = {x: 4026, y: 2931, moving: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 120000}),
    vein(8, 'lunar-grande', 1800, 2931),
  ]);
  const r = await step(ARG);
  console.log(JSON.stringify({r, clicks}));
""",
    )
    assert out["r"]["phase"] == "esperando rubra em 120s: AUTO"
    assert out["clicks"] == []


def test_veins_next_to_an_awake_boss_are_left_alone(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  // 08/12 20:30: a Fornalha Viva acordou do lado da rubra do centro e derrubava o herói ali.
  bossText = '\\u2726 Fornalha Viva\\n87%\\nCHEFE ACORDADA';
  world.mine.bossMove = {id: 78, x: 4060, y: 2734};
  window.__lvlMine.veins = new Map([
    vein(5, 'rubra', 4026, 2931),
    vein(3, 'rubra-grande', 5658, 1462, {done: 2, respawnMs: 5000}),
    vein(14, 'ambar', 3500, 3500),
  ]);
  const r = await step(ARG);
  // Dormindo, a rubra do centro volta a valer.
  bossText = '\\u2726 Fornalha Viva\\nDORMINDO';
  window.__lvlMine.step.lastTap = 0;
  const r2 = await step(ARG);
  console.log(JSON.stringify({r, r2, clicks}));
""",
    )
    # O alvo vira a rubra grande, que volta em 5 s (sem cristal perto dela: o AUTO).
    assert out["r"]["phase"] == "rubra em 5s: indo: AUTO"
    assert out["r2"]["phase"] == "rubra pronta"
    assert out["clicks"] == [[4026, 2901]]


def test_the_stance_goes_to_hostile(tmp_path: Path) -> None:
    # Dono, 08/12: "vamos jogar sempre no hostil".
    source = (
        _EL
        + """
globalThis.setTimeout = (f) => { f(); return 0; };
const peace = tagged('button', 'mnSt peace', 'Pacífico', {attrs: {'aria-pressed': 'true'}});
const war = tagged('button', 'mnSt war', 'Hostil', {attrs: {'aria-pressed': 'false'},
  onclick: () => { log.push('hostil'); war.attrs['aria-pressed'] = 'true';
    peace.attrs['aria-pressed'] = 'false'; }});
globalThis.document = {querySelector: (sel) => {
  if (sel === 'button.mnSt.war') return war;
  if (sel === 'button.mnSt.peace') return peace;
  throw new Error('seletor inesperado: ' + sel);
}};
"""
        + f"({mine_ui.STANCE_JS})({{war: true}})"
        ".then((r) => console.log(JSON.stringify({r, log})));\n"
    )
    out = _run(tmp_path, source)
    assert out == {"r": {"ok": True, "why": "hostil"}, "log": ["hostil"]}
