"""Os scripts do Trono no node: a tela do Trono, os slots de talentos e a bolsa numa página de
mentira, e o cérebro da luta com um motor de mentira (as medidas são as da tela, 01/01)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.routines import throne_ui as tui
from tests.mini_dom import on_screen

NODE = shutil.which("node")
pytestmark = pytest.mark.skipif(NODE is None, reason="node não instalado")

_THRONE = """
Object.assign(document, {documentElement: el('html')});
let started = false;
let deaf = 0;  // cliques no Começar que o jogo ignora
const start = btn('.slBtn.tnStart', 'Criar grupo', () => {
  log.push(start.textContent);
  if (start.textContent === 'Criar grupo') {
    start.replace('Começar a luta');
    count.replace('1/5');
  } else if (deaf > 0) { deaf -= 1; } else { started = true; start.replace('Cancelar'); }
});
const count = el('span.tnCount', '');
const card = (cls, ...t) => el('button.tnCard' + cls, ...t);
const panel = el('div.slWin.slPanel-trono-tormenta',
  el('button.slWinClose', '✕'), el('button.slTab.slTabOn', 'Lutar'),
  card('.on' + CARD, '1 Abyron Normal, Desafio 2 ' + DONE),
  card('.is-dark', '2 ??? Chega em 3 dias'),
  el('div.tnStep', el('button.tnArrow', '<'), el('b', 'Normal, Desafio 2')),
  el('button.tnDot.is-won', '1'), el('button.tnDot.on.is-next', '2'), count, start);
body.append(panel);
"""


def throne(tmp_path: Path, script: str, arg: dict[str, object], done: bool = False,
           more: str = "") -> dict[str, Any]:  # fmt: skip
    dom = f"const CARD = {json.dumps('.is-done' if done else '')};\n"
    dom += f"const DONE = {json.dumps('Vencido hoje' if done else '')};\n" + _THRONE + more
    return on_screen(tmp_path, dom, script, arg, "started")


def test_the_panel_says_who_was_beaten_today(tmp_path: Path) -> None:
    out = throne(tmp_path, tui.READ_PANEL_JS, {})["r"]
    assert out["ok"] and out["stage"].lower() == "normal, desafio 2"
    assert [(c["done"], c["dark"]) for c in out["cards"]] == [(False, False), (False, True)]
    out = throne(tmp_path, tui.READ_PANEL_JS, {}, done=True)["r"]
    assert out["cards"][0]["done"] is True


def test_the_panel_says_how_far_each_boss_is(tmp_path: Path) -> None:
    # Os cartões como o jogo os monta (01/01): nome, Desafio da vez e, na barrinha, quantos dos 50.
    more = """
      panel.querySelectorAll('.tnCard').forEach((c) => c.remove());
      const bar = el('span.tnBar');
      bar.attrs.title = '1 de 50 Desafios';
      panel.append(
        el('button.tnCard.on.is-done', el('span.tnCardNo', '1'), el('span.tnCardText',
          el('b', 'Abyron'), el('small', 'Normal, Desafio 2'), el('em', 'Vencido hoje'), bar)),
        el('button.tnCard.is-dark', el('span.tnCardNo', '2'), el('span.tnCardText',
          el('b', '???'), el('small', 'Chega em 3 dias'))));
    """
    cards = throne(tmp_path, tui.READ_PANEL_JS, {}, more=more)["r"]["cards"]
    assert [(c["name"].lower(), c["stage"].lower(), c["road"]) for c in cards] == [
        ("abyron", "normal, desafio 2", [1, 50]), ("???", "chega em 3 dias", [])]  # fmt: skip


def test_start_creates_the_group_and_fights_alone(tmp_path: Path) -> None:
    out = throne(tmp_path, tui.START_JS.replace("includes(boss)", "includes(boss.toUpperCase())"),
                 {"boss": "Abyron"})  # fmt: skip
    assert out["r"]["ok"] and out["log"] == ["Criar grupo", "Começar a luta"] and out["more"]


@pytest.mark.parametrize(("deaf", "why"), [(1, ""), (9, "sem_contagem")])
def test_start_clicks_again_until_the_countdown(tmp_path: Path, deaf: int, why: str) -> None:
    script = tui.START_JS.replace("includes(boss)", "includes(boss.toUpperCase())")
    out = throne(tmp_path, script, {"boss": "Abyron"}, more=f"deaf = {deaf};\n")
    assert out["r"].get("why", "") == why and out["more"] is (not why)


def test_a_stranger_in_our_group_is_left_behind(tmp_path: Path) -> None:
    # O grupo nasce aberto: alguém entrou no que o keeper criou. Sai dele e começa outro.
    more = """
      start.replace('Começar a luta'); count.replace('2/5');
      const out = btn('.slBtn', 'Sair do grupo', () => {
        log.push('saiu'); start.replace('Criar grupo'); count.replace('');
      });
      panel.append(el('div.tnGroup', out));
    """
    script = tui.START_JS.replace("includes(boss)", "includes(boss.toUpperCase())")
    out = throne(tmp_path, script, {"boss": "Abyron", "ours": True}, more=more)
    assert out["log"] == ["saiu", "Criar grupo", "Começar a luta"] and out["more"]
    assert out["r"]["note"] == "nosso"
    out = throne(tmp_path, tui.LEAVE_GROUP_JS, {}, more=more)
    assert out["r"]["ok"] and out["log"] == ["saiu"]


def test_the_countdown_that_stopped_is_seen(tmp_path: Path) -> None:
    assert throne(tmp_path, tui.STALLED_JS, {}, more="start.replace('Cancelar');\n")["r"] is False
    assert throne(tmp_path, tui.STALLED_JS, {}, more="start.replace('Começar a luta');\n")["r"]


def test_start_refuses_a_group_with_other_players(tmp_path: Path) -> None:
    more = "start.replace('Começar a luta'); count.replace('3/5');\n"
    script = tui.START_JS.replace("includes(boss)", "includes(boss.toUpperCase())")
    out = throne(tmp_path, script, {"boss": "Abyron"}, more=more)
    assert out["r"]["why"] == "grupo_com_outros" and out["log"] == [] and not out["more"]


_TREES = """
const tree = (n, label, more = '') => {
  const b = btn('.slTalSlot' + more, label, () => {
    log.push(label);
    if (REFUSE) return;
    for (const x of trees) x.attrs['aria-pressed'] = String(x === b);
  });
  b.attrs['aria-pressed'] = String(n === 1);
  return b;
};
const trees = [tree(1, 'Árvore 1 Ativa'), tree(2, 'Árvore 2 ' + POINTS),
  tree(3, 'Dungeon Grátis · 571 pontos')];
body.append(el('div.slWin.slPanel-talents', el('button.slWinClose', '✕'), ...trees));
"""


@pytest.mark.parametrize(
    ("want", "points", "refuse", "why", "clicked"),
    [
        (1, "815 pontos", False, "ja_estava", []),
        (2, "815 pontos", False, "trocou", ["Árvore 2 815 pontos"]),
        (2, "0 pontos", False, "slot_vazio", []),
        (2, "Bloqueado", False, "slot_vazio", []),
        (2, "815 pontos", True, "slot_nao_trocou", ["Árvore 2 815 pontos"]),
    ],
)
def test_the_talent_tree_by_its_number(
    tmp_path: Path, want: int, points: str, refuse: bool, why: str, clicked: list[str]
) -> None:
    dom = f"const POINTS = {json.dumps(points)}, REFUSE = {json.dumps(refuse)};\n" + _TREES
    out = on_screen(tmp_path, dom, tui.SLOT_JS, {"kind": "talents", "want": want})
    assert out["r"]["why"] == why and out["log"] == clicked
    assert out["r"]["ok"] is (why in ("ja_estava", "trocou"))


def test_the_active_tree_is_read_without_touching_it(tmp_path: Path) -> None:
    dom = "const POINTS = '815 pontos', REFUSE = false;\n" + _TREES
    out = on_screen(tmp_path, dom, tui.SLOT_JS, {"kind": "talents", "want": 0})
    assert out["r"]["ok"] and out["r"]["note"] == "1" and out["log"] == []


def test_the_windows_on_top_close_and_afk_is_left_alone(tmp_path: Path) -> None:
    dom = """
      const layer = el('div.slLayer.slLayer-modal');
      const veil = el('div.evbVeil', el('h2', 'A Estátua de Deus'),
        btn('.evbGo', 'Abrir o evento', () => log.push('ABRIU')),
        btn('.x', '✕', () => { log.push('fechou'); veil.remove(); }));
      const afk = btn('.y', 'Fechar', () => log.push('AFK'));
      layer.append(el('div.twAfk', 'Você ainda está aí?', afk), veil);
      body.append(layer);
    """
    out = on_screen(tmp_path, dom, tui.CLEAR_JS, {})
    assert out["log"] == ["fechou"] and len(out["r"]["detail"]) == 1


# A bolsa: os lugares do corpo, as células e o detalhe da peça clicada, com os botões dela. O
# relógio virtual anda sozinho.
_BAG = """
globalThis.asWritten = true;
Object.defineProperty(globalThis, 'performance', {value: {now: () => clock}});
const mk = (name, rank, power) => ({name, rank, power});
const body0 = {CAPACETE: mk('Coroa da Ruína +11', 'MONARCA', '5.306'),
  ANEL: mk('Anel da Pedra Rubra', 'INCOMUM', '')};
const bag = BAG.map((x) => mk(...x));
let sel = null;
const detail = el('div.slInvDetail', 'Nenhum item selecionado');
const draw = () => {
  doll.replace(...Object.keys({...body0, ...empty}).map((slot) => {
    const it = body0[slot];
    return el('div.slInvEq', Object.assign(el('div.slSlot' + (it ? '.slSlotFull' : '.slSlotEmpty')),
      {onclick: () => show(it, slot)}), el('small.slInvEqName', slot));
  }));
  const q = (search.value || '').toLowerCase();
  // Como no cliente: a célula clicada é refeita, e a de antes sai da página.
  const cell = (it) => Object.assign(el('button.slSlot.slInvCell.slSlotFull'), {onclick: () => {
    show(it, null);
    grid.replace(...shown.map(cell));
  }});
  const shown = bag.filter((x) => x.name.toLowerCase().includes(q));
  grid.replace(...shown.map(cell));
};
const empty = {};
const show = (it, slot) => {
  sel = it;
  if (!it) { detail.replace('Nenhum item selecionado'); return; }
  const lines = [it.name, it.rank];
  if (slot) lines.push('Equipada pelo caçador');
  if (it.power) lines.push('PODER ' + it.power);
  const full = Object.keys(body0).length > 1 || !slot;
  const acts = slot ? [btn('.a', 'Desequipar', () => {
    if (globalThis.FULL) { log.push('recusada'); return; }
    log.push('tira ' + it.name); bag.push(it); delete body0[slot]; empty[slot] = 1; draw();
  })] : [btn('.a', 'Equipar e transferir', () => log.push('DESTRUIU ' + it.name)),
    btn('.a', full ? 'Equipar normalmente' : 'Equipar', () => {
      log.push('veste ' + it.name + ' ' + it.power);
      bag.splice(bag.indexOf(it), 1);
      const at = it.rank === 'INCOMUM' ? 'ANEL' : 'CAPACETE';
      if (body0[at]) bag.push(body0[at]);
      body0[at] = it; draw();
    })];
  detail.replace(lines.join('\\n') + '\\n', ...acts);
};
const doll = el('div.slInvDoll'), grid = el('div.slInvGrid');
const search = el('input.slInput.slInvSearch');
// Como no cliente: 0,3 s depois da última letra ele pede a página, e a grade fica com a de antes
// (`slInvGridBusy`) até o servidor responder.
globalThis.LAG = 30;
let asked = 0;
search.oninput = () => {
  const turn = (asked += 1);
  setTimeout(() => {
    if (turn !== asked) return;
    grid.set.add('slInvGridBusy');
    setTimeout(() => { draw(); grid.set.delete('slInvGridBusy'); }, LAG);
  }, 300);
};
draw();
body.append(el('div.slWin.slPanel-inventory', el('button.slWinClose', '✕'), doll, search, grid,
  detail));
"""


def bag(tmp_path: Path, script: str, arg: dict[str, object], items: list[list[str]],
        more: str = "") -> dict[str, Any]:  # fmt: skip
    dom = f"const BAG = {json.dumps(items)};\n" + _BAG + more
    return on_screen(tmp_path, dom, script, arg, "Object.keys(body0)")


def test_the_gear_is_read_slot_by_slot(tmp_path: Path) -> None:
    out = bag(tmp_path, tui.GEAR_READ_JS, {}, [])["r"]
    assert out["pieces"] == [
        {"slot": "CAPACETE", "name": "Coroa da Ruína +11", "rank": "MONARCA", "power": "5.306"},
        {"slot": "ANEL", "name": "Anel da Pedra Rubra", "rank": "INCOMUM", "power": ""},
    ]


def test_the_gear_comes_off(tmp_path: Path) -> None:
    out = bag(tmp_path, tui.GEAR_OFF_JS, {}, [])
    assert out["r"]["ok"] and out["more"] == []
    assert out["log"] == ["tira Coroa da Ruína +11", "tira Anel da Pedra Rubra"]


CROWN = {"slot": "CAPACETE", "name": "Coroa da Ruína +11", "rank": "MONARCA", "power": "5.306"}


def test_the_right_piece_goes_back(tmp_path: Path) -> None:
    # A bolsa tem uma coroa +6, uma +11 pior e a dele; o corpo veste outra no lugar.
    items = [["Coroa da Ruína +6", "MONARCA", "4.000"], ["Coroa da Ruína +11", "MONARCA", "4.900"],
             ["Coroa da Ruína +11", "MONARCA", "5.306"]]  # fmt: skip
    wrong = "body0.CAPACETE = mk('Elmo Comum', 'RARO', '900'); draw();\n"
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": CROWN}, items, more=wrong)
    assert out["r"]["ok"] and out["log"] == ["veste Coroa da Ruína +11 5.306"]


@pytest.mark.parametrize("lag", [200, 800, 3000])
def test_the_bag_is_read_only_after_the_server_answers(tmp_path: Path, lag: int) -> None:
    # Da hel1 a resposta leva 0,2 s ou mais: lida antes, a grade é a de antes, e a peça "sumia".
    items = [["Elmo Comum", "RARO", str(n)] for n in range(5)] + [["Coroa da Ruína +11", "MONARCA",
             "5.306"]]  # fmt: skip
    gone = f"delete body0.CAPACETE; empty.CAPACETE = 1; LAG = {lag}; draw();\n"
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": CROWN}, items, more=gone)
    assert out["r"]["ok"] and out["log"] == ["veste Coroa da Ruína +11 5.306"]


def test_a_starred_or_renamed_piece_is_found(tmp_path: Path) -> None:
    gone = "delete body0.CAPACETE; empty.CAPACETE = 1; draw();\n"
    star = {**CROWN, "name": "Coroa da Ruína +11 ★2"}
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": star},
              [["Coroa da Ruína +11 ★2", "MONARCA", "5.306"]], more=gone)  # fmt: skip
    assert out["r"]["ok"] and len(out["log"]) == 1
    # Com nome dado pelo jogador a busca do jogo (pelo nome do catálogo) não traz nada.
    mine = {**CROWN, "name": "Minha Coroa +11"}
    blind = gone + "const real = draw; search.oninput = () => { real(); if (search.value) "
    blind += "grid.replace(); };\n"
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": mine},
              [["Elmo Comum", "RARO", "1"], ["Minha Coroa +11", "MONARCA", "5.306"]],
              more=blind)  # fmt: skip
    assert out["r"]["ok"] and out["log"] == ["veste Minha Coroa +11 5.306"]


def test_the_twin_with_another_power_is_swapped(tmp_path: Path) -> None:
    twin = "body0.CAPACETE = mk('Coroa da Ruína +11', 'MONARCA', '4.900'); draw();\n"
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": CROWN},
              [["Coroa da Ruína +11", "MONARCA", "5.306"]], more=twin)  # fmt: skip
    assert out["r"]["ok"] and out["log"] == ["veste Coroa da Ruína +11 5.306"]
    # A única da bolsa serve, com o Poder mudado (o jogo refez a conta).
    gone = "delete body0.CAPACETE; empty.CAPACETE = 1; draw();\n"
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": CROWN},
              [["Elmo Comum", "RARO", "1"], ["Coroa da Ruína +11", "MONARCA", "5.400"]],
              more=gone)  # fmt: skip
    assert out["r"]["ok"] and out["log"] == ["veste Coroa da Ruína +11 5.400"]
    # Sem a outra na bolsa, a do corpo serve (o Poder pode ter mudado).
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": CROWN}, [], more=twin)
    assert out["r"]["ok"] and out["log"] == []


def test_a_late_undress_never_touches_the_pieces_again(tmp_path: Path) -> None:
    # O pedido de tirar que estourou o prazo do keeper segue na página, com a volta já começada.
    both = f"""async (arg) => {{
      const late = ({tui.GEAR_OFF_JS})().then(() => '', (e) => e.message);
      await new Promise((r) => setTimeout(r, 100));
      const r = await ({tui.GEAR_READ_JS})();
      const said = await late;
      await new Promise((r) => setTimeout(r, 20000));
      return {{ok: r.ok, pieces: r.pieces.length, said}};
    }}"""
    out = bag(tmp_path, both, {}, [])
    # Só a primeira saiu, antes de a volta começar; o anel segue no corpo para sempre.
    assert out["r"] == {"ok": True, "pieces": 1, "said": "outro pedido tomou a bolsa"}
    assert out["log"] == ["tira Coroa da Ruína +11"] and out["more"] == ["ANEL"]


def test_a_full_bag_stops_at_the_first_refusal(tmp_path: Path) -> None:
    out = bag(tmp_path, tui.GEAR_OFF_JS, {}, [], more="globalThis.FULL = true;\n")
    assert out["r"]["why"] == "sobrou_peca" and len(out["r"]["detail"]) == 2
    assert out["log"] == ["recusada", "recusada"]  # duas vezes a primeira, nenhuma a outra


def test_the_piece_already_on_is_left_alone(tmp_path: Path) -> None:
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": CROWN}, [])
    assert out["r"]["why"] == "ja_estava" and out["log"] == []


def test_a_missing_piece_is_reported_and_nothing_else_is_worn(tmp_path: Path) -> None:
    gone = "delete body0.CAPACETE; empty.CAPACETE = 1; draw();\n"
    items = [["Coroa da Ruína +6", "MONARCA", "4.000"]]
    out = bag(tmp_path, tui.GEAR_PIECE_JS, {"piece": CROWN}, items, more=gone)
    assert out["r"] == {"ok": False, "why": "peca_sumiu", "detail": ["Coroa da Ruína +11"]}
    assert out["log"] == []


# A luta: o mundo e o motor de mentira, o relógio à mão (`go(ms)` roda o laço da página).
_ARENA = r"""
let now = 0;
globalThis.performance = {now: () => now, getEntriesByType: () => []};
Date.now = () => now;
const timers = [];
globalThis.setTimeout = (f, ms = 0) => { timers.push([now + ms, f]); return timers.length; };
let loop = null;
globalThis.setInterval = (f) => { loop = f; return 1; };
globalThis.clearInterval = () => {};
const flush = () => {
  for (const t of timers.splice(0).sort((a, b) => a[0] - b[0])) {
    if (t[0] <= now) t[1](); else timers.push(t);
  }
};
const micro = () => new Promise((r) => setImmediate(r));
const keys = [], held = new Set(), taps = [];
globalThis.KeyboardEvent = class { constructor(type, o) { this.type = type; this.key = o.key; } };
globalThis.MouseEvent = class {
  constructor(type, o) { Object.assign(this, {type, x: o.clientX, y: o.clientY}); }
};
globalThis.PointerEvent = globalThis.MouseEvent;
const canvas = {tagName: 'CANVAS', width: 2000, height: 1600,
  getBoundingClientRect: () => ({x: 0, y: 0, width: 1000, height: 800}),
  dispatchEvent: (e) => { if (e.type === 'pointerdown') taps.push([e.x * 2, e.y * 2]);
    if (e.type === 'pointermove' && drag) drag(e); }};
let drag = null;
const cls = new Set(['slTrono']);
const html = {classList: {contains: (c) => cls.has(c)}};
let modeNow = 'auto';
const fs = {classList: {contains: (c) => c === 'is-' + modeNow},
  getBoundingClientRect: () => ({width: 50})};
const skillNames = ['Tiro Preciso', 'Disparo Duplo', 'Chuva de Flechas', 'Foco do Caçador',
  'Sentença do Julgamento'];
const off = new Set();
const skills = skillNames.map((n) => ({getAttribute: () => n,
  classList: {contains: (c) => c === 'slHudSkillOff' && off.has(n)}}));
globalThis.document = {documentElement: html, elementFromPoint: () => canvas,
  querySelector: (s) => {
    if (s === '.slFs') return fs;
    const m = s.match(/^\.slFsItem\.is-(\w+)$/);
    if (m) return {click: () => { modeNow = m[1]; }};
    return pages(s);
  },
  querySelectorAll: (s) => (s === 'button.slHudSkill' ? skills : pagesAll(s))};
let pages = () => null, pagesAll = () => [];
globalThis.window = globalThis;
globalThis.dispatchEvent = (e) => {
  if (e.type === 'keydown') { keys.push(e.key); held.add(e.key); } else held.delete(e.key);
};
const hero = {x: 912, y: 1100, hp: 100, maxHp: 100};
const boss = {x: 912, y: 850, hp: 1000, maxHp: 1000};
let mec = null, phase = '', tj = 0;
const ME = {ativo: () => !!mec, m: () => mec, tj: () => tj, J: {
  perolas: {X: [[-194, 176], [0, 226], [194, 176]]},
  valvulas: {ALVO: 10, meio: (v) => ({x: v.x, y: v.y - 104})},
  tentaculos: {p: (v) => ({x: 500 + v.q * 100, y: 900})}}};
const motor = {k: 2, rel: 0, FX: {avisos: []}, GO: {M: {estado: () => live}}, B: {mapa: {grid:
  Array.from({length: 48}, (_, r) => Array.from({length: 57},
    (_, c) => (r > 16 && r < 40 && c > 6 && c < 50 ? '0' : '1')).join(''))}}};
let live = {};
const world = {cameras: {main: {worldView: {x: 0, y: 0}, zoom: 1, width: 2000, height: 1600}},
  entities: {own: 1, entries: new Map([[1, {actor: hero}], [2, {actor: boss}]])},
  torreFx: {boss: 2, art: {motor, mec: {motor: {ME, pos: () => ({x: 912, y: 850})},
    body: null}}}};
window.__lvlThrone = {game: {canvas, scene: {getScene: () => world}}};
const T = window.__lvlThrone;
const go = async (ms, each) => {
  for (let t = 0; t < ms; t += 30) {
    now += 30; motor.rel += 30; T.beat = now;
    if (each) each();
    flush(); await micro(); loop();
    // O herói anda a 165 por segundo para onde as teclas mandam.
    const ux = (held.has('d') ? 1 : 0) - (held.has('a') ? 1 : 0);
    const uy = (held.has('s') ? 1 : 0) - (held.has('w') ? 1 : 0);
    const n = Math.hypot(ux, uy) || 1;
    if (!mec) { hero.x += ux / n * 4.95; hero.y += uy / n * 4.95; }
  }
};
"""


def fight(tmp_path: Path, plan: str, body: str) -> dict[str, Any]:
    assert NODE is not None
    path = tmp_path / "fight.js"
    arg = json.dumps({"plan": plan, "skills": tui.SKILLS})
    path.write_text(
        _ARENA + f"(async () => {{ const brain = ({tui.BRAIN_JS}); await brain({arg});\n{body}\n"
        "if (T.err) throw new Error(T.err); })().catch((e) => { console.error(e); "
        "process.exit(1); });\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(path)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-1500:]
    out: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return out


@pytest.mark.parametrize(
    ("shape", "centre"),
    [
        ({"tipo": "circulo", "raio": 136}, (912, 1100)),
        ({"tipo": "cone", "raio": 172, "ang": 1.57, "arco": 1.78}, (912, 850)),
        ({"tipo": "linha", "raio": 350, "ang": 1.57, "largura": 86}, (912, 850)),
    ],
)
def test_it_walks_out_of_every_kind_of_strike(
    tmp_path: Path, shape: dict[str, Any], centre: tuple[int, int]
) -> None:
    strike = {"f": shape, "centros": [{"x": centre[0], "y": centre[1]}]}
    out = fight(tmp_path, "normal", f"""
      modeNow = 'semi';
      const a = {{...{json.dumps(strike)}, tImp: 2400}};
      motor.FX.avisos = [a];
      const before = T.inside(a, hero.x, hero.y, 0, 2);
      await go(2100);
      console.log(JSON.stringify({{before, after: T.inside(a, hero.x, hero.y, 0, 2)}}));
    """)  # fmt: skip
    # As medidas do golpe valem o dobro do número dele (visto nos golpes levados em 01/01).
    assert out == {"before": True, "after": False}


def test_it_rolls_when_walking_is_too_late(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      modeNow = 'semi';
      motor.FX.avisos = [{f: {tipo: 'circulo', raio: 190}, centros: [{x: 912, y: 1100}],
        tImp: 950}];
      await go(900);
      console.log(JSON.stringify({rolls: T.stats.rolls, space: keys.includes(' ')}));
    """)  # fmt: skip
    assert out["rolls"] >= 1 and out["space"]


def test_it_stays_inside_the_arena_and_off_the_boss(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      modeNow = 'semi'; hero.x = 940; hero.y = 900;
      await go(6000);
      const cell = motor.B.mapa.grid[Math.floor(hero.y / 32)][Math.floor(hero.x / 32)];
      console.log(JSON.stringify({cell, far: Math.hypot(hero.x - 912, hero.y - 850)}));
    """)  # fmt: skip
    assert out["cell"] == "0" and out["far"] > 280


# A arena como ela é no jogo (01/01): oval, com colunas nas bordas e a escada do portão embaixo.
_REAL_MAP = """
      const wall = '1'.repeat(57);
      const rows = {17: '111111111111111111111100000000000000111111111111111111111',
        18: '111111111111111110011100100000001000110011111111111111111',
        19: '111111111111111000000000000000000000000000011111111111111',
        20: '111111111111000000000000000000000000000000000111111111111',
        31: '111111111111001000000000000000000000000000100110111111111',
        34: '111111111111110000000010000000000010000000011111111111111',
        35: '111111111111111110000111000000000111000011111111111111111',
        36: '111111111111111111110111100000001111111111111111111111111',
        37: '111111111111111111111111100000001111111111111111111111111',
        38: '111111111111111111111111100000001111111111111111111111111'};
      const oval = '111111111100000000000000000000000000000000000001111111111';
      motor.B.mapa.grid = Array.from({length: 48}, (_, r) => rows[r]
        || (r > 20 && r < 34 ? oval : wall));
"""


@pytest.mark.parametrize("start", [(912, 1070), (800, 1075), (1000, 1060)])
def test_it_never_hides_on_the_gate_stairs(tmp_path: Path, start: tuple[int, int]) -> None:
    # Dono, 01/01: "se vc desvia pra la. nao da pra andar pro lado, pq fica preso na escada".
    out = fight(tmp_path, "normal", _REAL_MAP + f"""
      modeNow = 'semi'; hero.x = {start[0]}; hero.y = {start[1]}; boss.y = 900;
      let low = 0;
      const strike = () => {{
        low = Math.max(low, hero.y);
        if (!motor.FX.avisos.some((a) => a.tImp > motor.rel)) {{
          motor.FX.avisos = [{{f: {{tipo: 'circulo', raio: 190}},
            centros: [{{x: boss.x, y: boss.y}}], tImp: motor.rel + 1500}}];
        }}
      }};
      await go(6000, strike);
      console.log(JSON.stringify({{low, y: hero.y}}));
    """)  # fmt: skip
    assert out["low"] < 1125 and out["y"] < 1100  # a escada começa em 1120


def test_from_the_stairs_it_walks_out(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; hero.x = 912; hero.y = 1210; boss.y = 760;
      await go(1500);
      console.log(JSON.stringify({y: hero.y}));
    """)  # fmt: skip
    assert out["y"] < 1120


def test_it_dodges_in_circles(tmp_path: Path) -> None:
    # "a arena é curcular, a tendencia é desviar em circulos": golpe atrás de golpe em cima do
    # herói, e ele roda a arena, sem encostar na parede nem ficar indo e voltando.
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; hero.x = 1250; hero.y = 850;
      let worst = 0, turns = 0, side = 0;
      const strike = () => {
        worst = Math.max(worst, Math.hypot((hero.x - 912) / 688, (hero.y - 832) / 288));
        if (T.spin && side && T.spin !== side) turns += 1;
        side = T.spin || side;
        if (!motor.FX.avisos.some((a) => a.tImp > motor.rel)) {
          motor.FX.avisos = [{f: {tipo: 'circulo', raio: 60}, centros: [{x: hero.x, y: hero.y}],
            tImp: motor.rel + 1300}];
        }
      };
      await go(15000, strike);
      console.log(JSON.stringify({worst, turns}));
    """)  # fmt: skip
    # Longe da parede vale mais que a volta sempre para o mesmo lado (encurralado, ele caía).
    assert out["worst"] < 0.9 and out["turns"] <= 7


def test_the_fight_is_computed_without_drawing(tmp_path: Path) -> None:
    # Na hel1 o desenho é por software (2,7 quadros por segundo): desenha 2 vezes por segundo, e
    # calcula todos os quadros.
    out = fight(tmp_path, "normal", """
      modeNow = 'semi';
      let drawn = 0, bare = 0;
      const draw = () => { drawn += 1; };
      const game = T.game;
      game.loop = {callback: draw};
      game.headlessStep = () => { bare += 1; };
      await go(3000, () => game.loop.callback(now, 30));
      const during = [drawn, bare];
      cls.delete('slTrono');
      await go(60);
      const back = game.loop.callback === draw;
      // Um erro no passo sem desenho não pode parar o laço do jogo.
      cls.add('slTrono');
      game.headlessStep = () => { throw new Error('sem renderer'); };
      drawn = 0;
      await go(600, () => game.loop.callback(now, 30));
      const err = T.err;
      T.err = '';
      console.log(JSON.stringify({during, back, drawn, err}));
    """)  # fmt: skip
    assert 5 <= out["during"][0] <= 8 and out["during"][1] >= 90
    assert out["back"] is True and out["drawn"] >= 18 and "sem renderer" in out["err"]


@pytest.mark.parametrize("cost", [370, 600])
def test_an_expensive_image_leaves_most_of_the_time_to_the_fight(tmp_path: Path, cost: int) -> None:
    # 0,37 s por imagem é o da hel1: o jogo anda 0,1 s por quadro, desenhado ou não.
    out = fight(tmp_path, "normal", f"""
      modeNow = 'semi';
      let game = 0, prev = 0;
      const step = () => {{ game += Math.min(100, now - prev); prev = now; }};
      T.game.loop = {{callback: () => {{ step(); now += {cost}; }}}};
      T.game.headlessStep = step;
      await go(60);
      const t0 = now; prev = now;
      while (now - t0 < 20000) {{ now += 17; T.beat = now; T.game.loop.callback(now, 17); }}
      console.log(JSON.stringify({{speed: game / (now - t0)}}));
    """)  # fmt: skip
    assert out["speed"] > 0.8


def test_keys_the_game_dropped_are_pressed_again(tmp_path: Path) -> None:
    # No automático (a troca só vale quando o servidor responde) o jogo joga a tecla fora.
    out = fight(tmp_path, "normal", """
      modeNow = 'semi'; hero.y = 900;
      const real = new Set();
      world.input2 = {held: real, vector: {x: 0, y: 0}};
      await go(90);
      const before = keys.length;
      await go(90);
      const again = keys.length - before;
      for (const k of held) real.add({w: 'KeyW', a: 'KeyA', s: 'KeyS', d: 'KeyD'}[k]);
      const quiet = keys.length;
      await go(30);
      modeNow = 'auto';
      document.querySelector = ((was) => (s) => (/slFsItem|slFsChip/.test(s) ? null : was(s)))(
        document.querySelector);
      await go(60);
      console.log(JSON.stringify({again, extra: keys.length - quiet, auto: held.size}));
    """)  # fmt: skip
    assert out["again"] >= 2 and out["extra"] <= 1 and out["auto"] == 0


def test_a_slow_screen_does_not_hide_the_time_of_the_strike(tmp_path: Path) -> None:
    # O relógio do motor anda no máximo 0,1 s por quadro: a 3 quadros por segundo, um terço do real.
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; hero.x = 700; hero.y = 850; boss.x = 1060; boss.y = 850;
      const a = {f: {tipo: 'circulo', raio: 60}, centros: [{x: 700, y: 850}], tImp: 1400};
      motor.FX.avisos = [a];
      // `go` anda o motor junto com o relógio: devolve dois terços de cada passo.
      await go(1380, () => { motor.rel -= 20; });
      console.log(JSON.stringify({out: !T.inside(a, hero.x, hero.y, 0, 2),
        shown: 1400 - motor.rel}));
    """)  # fmt: skip
    assert out["shown"] > 800 and out["out"] is True


def test_the_answer_of_the_server_settles_the_mechanic(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      mec = {c: 'mare', f: 'fim', r: 2, j: {foi: [], o: [], p: []}, certos: 3, erros: 0};
      await go(60);
      const first = {...T.mecs[0]};
      mec.g = {ok: false};
      await go(60);
      console.log(JSON.stringify({first, then: T.mecs[0], n: T.mecs.length}));
    """)  # fmt: skip
    assert out["first"]["ok"] and out["first"]["perf"]
    assert out["n"] == 1 and out["then"]["ok"] is False and out["then"]["perf"] is False


def test_each_arena_is_measured_on_its_map(tmp_path: Path) -> None:
    # A do Tauron fica mais acima: com a oval do Abyron, a metade de cima dela contava como borda.
    out = fight(tmp_path, "normal", """
      modeNow = 'semi'; hero.x = 560; hero.y = 560; boss.x = 860; boss.y = 560;
      motor.B.mapa.grid = Array.from({length: 48}, (_, r) => Array.from({length: 57},
        (_, c) => (r >= 9 && r < 27 && c >= 6 && c < 48 ? '0' : '1')).join(''));
      await go(4000);
      console.log(JSON.stringify({x: hero.x, y: hero.y}));
    """)  # fmt: skip
    assert 9 * 32 < out["y"] < 27 * 32 and abs(out["y"] - 576) < 200


def test_the_servers_distance_is_discounted(tmp_path: Path) -> None:
    # Da hel1 são ~220 ms até o jogo (7 no PC do dono), e a tela fica mais atrás do servidor lá (o
    # jogo estica o atraso do desenho): o Rolamento sai esse tanto antes.
    def rolled_at(ping: int, behind: int) -> float:
        out = fight(tmp_path, "normal", _REAL_MAP + f"""
          modeNow = 'semi'; hero.x = 912; hero.y = 850; boss.x = 912; boss.y = 850;
          pages = (s) => (s === '.slHudPingText' ? {{textContent: '{ping}ms'}} : null);
          world.entities.delay = {{streamNow: () => now}};
          Object.defineProperty(world.entities, 'renderTime', {{get: () => now - {behind}}});
          const a = {{f: {{tipo: 'circulo', raio: 300}}, centros: [{{x: 912, y: 850}}],
            tImp: 1500}};
          motor.FX.avisos = [a];
          let out = 0;
          await go(1490, () => {{ if (!out && T.stats.rolls) out = motor.rel; }});
          console.log(JSON.stringify({{out}}));
        """)  # fmt: skip
        assert out["out"] > 0
        return float(out["out"])

    home = rolled_at(7, 130)
    # Protege por 0,5 s desde que chega: o golpe tem de cair dentro disso.
    assert 1500 - 130 - 7 - 480 < home < 1500 - 130 - 7
    assert 180 <= home - rolled_at(222, 130) <= 250
    assert 90 <= home - rolled_at(7, 250) <= 150


def test_a_silent_server_does_not_bring_the_strike_forward(tmp_path: Path) -> None:
    # Sem nada mudando na tela o servidor cala, e o jogo segura o relógio do desenho (`holdBack`); o
    # do motor dos golpes segue. Contada como atraso, a espera vencia a marca antes da hora.
    def rolled_at(silence: int) -> float:
        out = fight(tmp_path, "normal", _REAL_MAP + f"""
          modeNow = 'semi'; hero.x = 912; hero.y = 850; boss.x = 912; boss.y = 850;
          const held = () => Math.max(0, Math.min(now - 200, {silence}));
          world.entities.delay = {{streamNow: () => now, holdBack: held}};
          Object.defineProperty(world.entities, 'renderTime', {{get: () => now - 130 - held()}});
          motor.FX.avisos = [{{f: {{tipo: 'circulo', raio: 300}}, centros: [{{x: 912, y: 850}}],
            tImp: 1500}}];
          let out = 0;
          await go(1490, () => {{ if (!out && T.stats.rolls) out = motor.rel; }});
          console.log(JSON.stringify({{out}}));
        """)  # fmt: skip
        return float(out["out"])

    assert rolled_at(0) == rolled_at(600) > 0


def test_in_the_whirlpool_the_hero_is_where_the_server_has_it(tmp_path: Path) -> None:
    # 02/01: o puxão só existe no servidor. A tela mostrava o herói fora do círculo do meio, o
    # script não rolava, e ele caía com o Rolamento pronto.
    def rolls(server_x: int) -> int:
        out = fight(tmp_path, "normal", _REAL_MAP + f"""
          modeNow = 'semi'; boss.x = 1300; boss.y = 850; hero.x = 740; hero.y = 850;
          pages = (s) => (s === '.slHudPingText' ? {{textContent: '200ms'}} : null);
          world.entities.delay = {{streamNow: () => now}};
          Object.defineProperty(world.entities, 'renderTime', {{get: () => now - 200}});
          world.entities.entries.get(1).buf = {{get latest() {{
            return {{t: now - 100, x: {server_x}, y: 850}}; }}}};
          const c = {{x: 912, y: 850}};
          const middle = {{f: {{tipo: 'circulo', raio: 62}}, centros: [c], tImp: 1900}};
          live = {{giro: {{...c, ate: 1900}}}};
          motor.b = {{x: 1300, y: 850, sk: {{c: 'redemoinho', a: {{}}}}}};
          motor.FX.avisos = [middle];
          await go(1500, () => {{ hero.x = 740; hero.y = 850; }});
          console.log(JSON.stringify({{rolls: T.stats.rolls}}));
        """)  # fmt: skip
        return int(out["rolls"])

    assert rolls(server_x=850) >= 1
    assert rolls(server_x=600) == 0


def test_the_roll_waits_for_the_side_the_tail_reaches(tmp_path: Path) -> None:
    # A volta dura 0,7 s: quem está no começo dela leva logo depois da marca; do outro lado, no fim.
    def rolled_at(x: int, y: int) -> float:
        out = fight(tmp_path, "normal", _REAL_MAP + f"""
          modeNow = 'semi'; boss.x = 912; boss.y = 850; hero.x = {x}; hero.y = {y};
          const ring = {{f: {{tipo: 'circulo', raio: 190}}, centros: [{{x: 912, y: 850}}],
            tImp: 900}};
          motor.b = {{x: 912, y: 850, sk: {{c: 'cauda', a: ring, dd: 'e',
            S: {{ms: Array(20).fill(50), a: 10, b: 20}}}}}};
          motor.FX.avisos = [ring];
          let out = 0;
          await go(1500, () => {{
            hero.x = {x}; hero.y = {y};
            if (motor.rel > 900) motor.FX.avisos = [];
            if (!out && T.stats.rolls) out = motor.rel;
          }});
          console.log(JSON.stringify({{out}}));
        """)  # fmt: skip
        return float(out["out"])

    first, last = rolled_at(940, 760), rolled_at(820, 830)
    assert first > 0 and 350 < last - first < 600


def test_it_runs_while_the_boss_is_under_the_water(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; boss.x = 912; boss.y = 850; hero.x = 1290; hero.y = 850;
      await go(300);
      const from = hero.x;
      motor.b = {x: 912, y: 850, sk: {c: 'mergulho', a: null}};
      await go(900);
      console.log(JSON.stringify({ran: Math.hypot(hero.x - from, hero.y - 850),
        rolls: T.stats.rolls, seen: T.list.map((a) => a.name)}));
    """)  # fmt: skip
    assert out["ran"] > 100 and out["rolls"] == 0 and out["seen"] == ["mergulho"]


@pytest.mark.parametrize(
    ("dies", "said", "by"),
    [
        (1450, "caiu: chuva dentro", "chuva"),
        (4000, "caiu: sem golpe por perto", ""),
    ],
)
def test_each_fall_says_what_did_it(tmp_path: Path, dies: int, said: str, by: str) -> None:
    out = fight(tmp_path, "normal", _REAL_MAP + f"""
      modeNow = 'semi'; boss.x = 1300; boss.y = 850; hero.x = 700; hero.y = 850;
      pages = (s) => (s === '.slHudPingText' ? {{textContent: '200ms'}}
        : s === 'button.slHudRoll' ? {{classList: {{contains: () => true}}}} : null);
      const far = {{f: {{tipo: 'circulo', raio: 50}}, centros: [{{x: 1500, y: 850}}], tImp: 700}};
      const on = {{f: {{tipo: 'circulo', raio: 300}}, centros: [{{x: 700, y: 850}}], tImp: 1400}};
      motor.b = {{x: 1300, y: 850, sk: {{c: 'chuva', a: null}}}};
      motor.FX.avisos = [far, on];
      await go({dies}, () => {{ if (motor.rel > 1500) motor.FX.avisos = []; }});
      hero.hp = 0;
      await go(60);
      console.log(JSON.stringify({{log: T.log, by: T.stats.by, downs: T.stats.downs}}));
    """)  # fmt: skip
    assert out["downs"] == 1 and out["by"] == [by]
    falls = [line for line in out["log"] if "caiu" in line]
    assert len(falls) == 1 and said in falls[0]
    assert "sem rolar" in falls[0] and "rede 200" in falls[0]


def test_a_fall_in_the_jet_tells_where_the_hero_was_when_it_hit(tmp_path: Path) -> None:
    # O jato cobra enquanto passa, e a queda só aparece na tela 0,35 s depois: contava a posição de
    # então, já fora dele.
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; boss.x = 500; boss.y = 850; hero.x = 900; hero.y = 850;
      pages = (s) => (s === '.slHudPingText' ? {textContent: '200ms'}
        : s === 'button.slHudRoll' ? {classList: {contains: () => true}} : null);
      motor.b = {x: 500, y: 850, sk: {c: 'jato', a: {}}};
      live = {jorro: {R: 350, ang: 0, ate: 1600}};
      await go(600, () => { hero.x = 900; hero.y = 850; });
      await go(330, () => { hero.x = 900; hero.y = 1050; });
      hero.hp = 0;
      await go(60);
      console.log(JSON.stringify({log: T.log}));
    """)  # fmt: skip
    assert any("caiu: jato dentro" in line for line in out["log"])


@pytest.mark.parametrize(
    ("bare", "during", "told"),
    [
        ("true", "", True),
        ("false", "", False),  # vestido, o golpe pega e o herói segue de pé
        ("true", "hero.hp = motor.rel > 1750 && motor.rel < 4750 ? 0 : 100;", False),
        ("true", "mec = motor.rel > 1000 && motor.rel < 3000 ? {c: 'zzz', f: 'joga'} : null;",
         False),
    ],
)  # fmt: skip
def test_unhurt_inside_a_blow_is_told_only_when_it_means_something(
    tmp_path: Path, bare: str, during: str, told: bool
) -> None:
    out = fight(tmp_path, "normal", _REAL_MAP + f"""
      modeNow = 'semi'; T.bare = {bare}; T.dressAt = 1e9;
      boss.x = 1300; boss.y = 850; hero.x = 700; hero.y = 850;
      pages = (s) => (s === '.slHudPingText' ? {{textContent: '200ms'}}
        : s === 'button.slHudRoll' ? {{classList: {{contains: () => true}}}} : null);
      const at = (i) => ({{f: {{tipo: 'circulo', raio: 300}}, centros: [{{x: 700, y: 850}}],
        tImp: 1400 + 200 * i}});
      motor.b = {{x: 1300, y: 850, sk: {{c: 'chuva', a: null}}}};
      motor.FX.avisos = [at(0), at(1)];
      await go(6000, () => {{ if (motor.rel > 1700) motor.FX.avisos = []; {during} }});
      console.log(JSON.stringify({{dry: T.log.filter((x) => x.includes('ileso')).length}}));
    """)  # fmt: skip
    assert out["dry"] == (2 if told else 0)


def test_the_keys_are_released_when_the_keeper_goes_away(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      modeNow = 'semi'; hero.y = 900;
      await go(300);
      const during = held.size;
      now += 9000; loop();
      const slow = held.size;  // um pedido de 30 s que estourou não solta
      now += 40000; loop();
      console.log(JSON.stringify({during, slow, after: held.size}));
    """)  # fmt: skip
    assert out["during"] > 0 and out["slow"] > 0 and out["after"] == 0


def test_the_mechanics_touch_the_right_piece(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      const out = {};
      const play = async (c, j, at, ms = 60) => {
        mec = {c, f: 'joga', j, certos: 0, erros: 0}; tj = at; taps.length = 0;
        await go(ms);
        out[c] = taps.map(([x, y]) => [Math.round(x), Math.round(y)]);
        mec = null;
      };
      await play('mare', {foi: [1], o: [0, 2, 1], p: [{x: 684, y: 948, s: 0},
        {x: 792, y: 1112, s: 2}]}, 4000);
      // `o[lugar]` é a concha; a da pérola (1) está no lugar 0.
      await play('perolas', {f: 'escolhe', q: -1, n: 0, o: [1, 2, 0], p: 1}, 9000);
      await play('folego', {b: {x: 679, y: 760}}, 100);
      // O 3 segura um aliado, o 1 já foi, o 4 ainda não subiu.
      await play('tentaculos', {v: [{q: 3, t: 0, ms: 900, al: 2, s: 1},
        {q: 1, t: 0, ms: 900, al: 0, s: 1, r: 1}, {q: 2, t: 100, ms: 900, al: 0, s: 1},
        {q: 4, t: 900, ms: 900, al: 0}]}, 500);
      await play('selo', {n: [{x: 1, y: 1}, {x: 1097, y: 992}, {x: 912, y: 1184}], o: [1, 2, 0],
        f: [1], t1: 3300}, 3400);
      await play('selo', {n: [{x: 1, y: 1}], o: [0], f: [], t1: 3300}, 2000);
      console.log(JSON.stringify({...out, cedo: out.selo}));
    """)  # fmt: skip
    assert out["mare"] == [[792, 1112]]
    assert out["perolas"] == [[718, 956]]
    assert out["folego"] == [[679, 760]]
    assert out["tentaculos"] == [[700, 840]]
    assert out["cedo"] == []  # o Selo só depois de a luz passar


def test_the_shot_waits_until_the_hero_is_on_the_pad(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      mec = {c: 'disparo', f: 'joga', certos: 0, erros: 0,
        j: {p: [{x: 676, y: 1052}, {x: 912, y: 1112}], a: 0}};
      await go(300);
      const early = keys.includes(' ');
      const pad = taps[0];
      hero.x = 676; hero.y = 1052;
      await go(60);
      console.log(JSON.stringify({early, pad, shot: keys.includes(' ')}));
    """)  # fmt: skip
    assert out == {"early": False, "pad": [676, 1052], "shot": True}


def test_the_valves_turn_to_their_side(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      const v = [{x: 680, y: 970, s: 1, a: 0}, {x: 912, y: 1112, s: -1, a: 0}];
      mec = {c: 'valvulas', f: 'joga', j: {v}, certos: 0, erros: 0};
      let last = null;
      drag = (e) => {
        const now = v.find((x) => Math.abs(x.a) < 10);
        if (!now) return;
        const g = Math.atan2(e.y * 2 - (now.y - 104), e.x * 2 - now.x);
        if (last !== null) {
          let d = g - last;
          if (d > Math.PI) d -= 2 * Math.PI;
          if (d < -Math.PI) d += 2 * Math.PI;
          if (Math.abs(d) < 1) now.a += d;
        }
        last = g;
      };
      await go(3000);
      console.log(JSON.stringify(v.map((x) => Math.round(x.a))));
    """)  # fmt: skip
    assert out[0] >= 10 and out[1] <= -10


def test_an_unknown_mechanic_is_left_alone(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      mec = {c: 'inventada', f: 'joga', j: {}, certos: 0, erros: 0};
      await go(300);
      console.log(JSON.stringify({taps: taps.length, log: T.log}));
    """)  # fmt: skip
    assert out["taps"] == 0 and "desconhecida" in out["log"][0]


def test_the_mechanics_of_the_coming_bosses_use_the_games_own_input(tmp_path: Path) -> None:
    # Tambor do Trovão (Tauron): a tecla do tambor na hora em que o anel fecha.
    out = fight(tmp_path, "normal", """
      const sent = [];
      const at = {x: 0, y: 0, z: 1};
      Object.assign(world.torreFx.art.mec, {live: true, view: () => at, press: () => true,
        lift: () => {}, walk: () => {}, key: (k) => { sent.push([k, tj]); return true; }});
      Object.assign(world.torreFx.art.mec.motor, {eu: hero, b: boss, B: {casa: [912, 850]}});
      mec = {c: 'tambor', f: 'joga', certos: 0, erros: 0, j: {n: [{t: 600, q: 2}]}};
      await go(900, () => { tj += 30; });
      console.log(JSON.stringify({sent, log: T.log}));
    """)  # fmt: skip
    assert len(out["sent"]) == 1 and out["sent"][0][0] == "3"
    assert abs(out["sent"][0][1] - 600) <= 60 and "desconhecida" not in out["log"][0]


def test_a_button_over_the_piece_does_not_lose_the_mechanic(tmp_path: Path) -> None:
    # Na tela menor da hel1 os botões cobrem mais da arena: o toque não chega ao desenho.
    out = fight(tmp_path, "normal", """
      const sent = [];
      Object.assign(world.torreFx.art.mec, {live: true, view: () => ({x: 100, y: 50, z: 2}),
        press: () => false, lift: () => {}, walk: (x, y) => sent.push([x, y])});
      document.elementFromPoint = () => ({tagName: 'BUTTON'});
      mec = {c: 'folego', f: 'joga', j: {b: {x: 679, y: 760}}, certos: 0, erros: 0};
      await go(60);
      console.log(JSON.stringify({sent, taps: taps.length}));
    """)  # fmt: skip
    assert out == {"sent": [[1158, 1420]], "taps": 0}


def test_a_touch_that_does_not_move_the_hero_goes_the_other_way(tmp_path: Path) -> None:
    # 01/01: 16 s parado no Disparo de Interrupção, e a mecânica perdida.
    out = fight(tmp_path, "normal", """
      const sent = [];
      Object.assign(world.torreFx.art.mec, {live: true, view: () => ({x: 0, y: 0, z: 1}),
        press: () => false, lift: () => {}, walk: (x, y) => sent.push([x, y])});
      mec = {c: 'disparo', f: 'joga', certos: 0, erros: 0, j: {p: [{x: 676, y: 1052}], a: 0}};
      await go(1500);
      console.log(JSON.stringify({sent: sent[0], taps: taps.length, log: T.log}));
    """)  # fmt: skip
    assert out["sent"] == [676, 1052] and out["taps"] == 2
    assert any("toque sem efeito" in line for line in out["log"])


_POOL = """
      // O redemoinho: o 1º círculo avisa, depois ele puxa por 1,9 s e bate só no meio.
      const first = {f: {tipo: 'circulo', raio: 136}, centros: [{x: hero.x, y: hero.y}],
        tImp: 1000};
      motor.b = {x: boss.x, y: boss.y, sk: {c: 'redemoinho', a: first}};
      motor.FX.avisos = [first];
      const pool = {x: hero.x, y: hero.y, ate: 2900};
      const pull = () => {
        if (motor.rel < 1000 || motor.rel > 2900) return;
        if (!live.giro) {
          live = {giro: pool};
          motor.FX.avisos = [{f: {tipo: 'circulo', raio: 62}, centros: [{x: pool.x, y: pool.y}],
            tImp: 2900}];
        }
        const dx = pool.x - hero.x, dy = pool.y - hero.y, d = Math.hypot(dx, dy) || 1;
        if (d < 332) {
          const f = Math.min(d, 135 * (1 - 0.35 * d / 332) * 0.03);
          hero.x += dx / d * f - dy / d * f * 0.55; hero.y += dy / d * f + dx / d * f * 0.45;
        }
      };
"""


def test_it_walks_out_of_the_whirlpool_and_keeps_the_roll(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; hero.x = 700; hero.y = 900; boss.x = 1050;
    """ + _POOL + """
      await go(2850, pull);
      console.log(JSON.stringify({rolls: T.stats.rolls,
        far: Math.hypot(hero.x - pool.x, hero.y - pool.y)}));
    """)  # fmt: skip
    assert out["rolls"] == 0 and out["far"] > 124


def test_the_tail_is_dodged_by_when_it_comes_round(tmp_path: Path) -> None:
    # 380 em volta do chefe, 0,95 s de aviso: a cauda pega depois da marca, e dá para sair andando.
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; boss.x = 1000; boss.y = 850; hero.x = 730; hero.y = 850;
      const ring = {f: {tipo: 'circulo', raio: 190}, centros: [{x: 1000, y: 850}], tImp: 950};
      motor.b = {x: 1000, y: 850, sk: {c: 'cauda', a: ring}};
      motor.FX.avisos = [ring];
      await go(930);
      const rolled = T.stats.rolls;
      motor.FX.avisos = [];
      await go(200);
      console.log(JSON.stringify({rolled, far: Math.hypot(hero.x - 1000, hero.y - 850)}));
    """)  # fmt: skip
    assert out["rolled"] == 0 and out["far"] > 380


def test_the_tail_is_still_a_threat_after_its_mark(tmp_path: Path) -> None:
    # Da hel1 (222 ms) e em tela lenta a marca segue na tela depois de vencida, e a cauda só vem aí.
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; boss.x = 912; boss.y = 850; hero.x = 912; hero.y = 700;
      pages = (s) => (s === '.slHudPingText' ? {textContent: '222ms'} : null);
      const ring = {f: {tipo: 'circulo', raio: 190}, centros: [{x: 912, y: 850}], tImp: 300};
      motor.b = {x: 912, y: 850, sk: {c: 'cauda', a: ring}};
      motor.FX.avisos = [ring];
      await go(600, () => { motor.rel -= 15; });
      console.log(JSON.stringify({danger: T.danger, rolls: T.stats.rolls}));
    """)  # fmt: skip
    assert out["danger"] is True and out["rolls"] >= 1


def test_it_never_walks_into_a_strike_as_it_lands(tmp_path: Path) -> None:
    # Só a hora de cobrar era olhada: o herói entrava no círculo bem na hora da marca.
    out = fight(tmp_path, "normal", _REAL_MAP + """
      modeNow = 'semi'; hero.x = 1300; hero.y = 850; boss.x = 912; boss.y = 850;
      let hits = 0;
      const rain = () => {
        for (const a of motor.FX.avisos) {
          if (!a.paid && motor.rel >= a.tImp) {
            a.paid = true;
            if (T.inside(a, hero.x, hero.y, 0, 2)) hits += 1;
          }
        }
        if (motor.FX.avisos.every((a) => a.paid)) {
          motor.FX.avisos = [0, 1, 2, 3, 4, 5, 6].map((i) => ({f: {tipo: 'circulo', raio: 50},
            centros: [{x: hero.x + (i * 97 % 400) - 200, y: hero.y + (i * 61 % 300) - 150}],
            tImp: motor.rel + 980 + i * 170}));
        }
      };
      await go(20000, rain);
      console.log(JSON.stringify({hits, rolls: T.stats.rolls}));
    """)  # fmt: skip
    assert out["hits"] == 0


def test_back_to_the_same_fight_the_script_goes_on(tmp_path: Path) -> None:
    out = fight(tmp_path, "truque", """
      boss.hp = 900;
      await go(300);
      const before = T.phase;
      const again = await brain({plan: 'vestir', skills: T.skills, keep: true});
      const same = T.phase;
      const fresh = await brain({plan: 'vestir', skills: T.skills});
      console.log(JSON.stringify({before, why: again.why, same, then: T.phase, r: fresh.why}));
    """)  # fmt: skip
    assert out == {"before": "espera", "why": "segue", "same": "espera", "then": "vestir",
                   "r": "ja"}  # fmt: skip


def test_the_chat_left_selected_does_not_swallow_the_keys(tmp_path: Path) -> None:
    out = fight(tmp_path, "normal", """
      modeNow = 'semi'; hero.y = 900;
      const chat = {tagName: 'INPUT', blur: () => { document.activeElement = null; }};
      document.activeElement = chat;
      await go(60);
      console.log(JSON.stringify({free: document.activeElement === null, held: held.size}));
    """)  # fmt: skip
    assert out["free"] is True and out["held"] > 0


_TRICK = """
      const seen = [];
      const note = () => {
        const s = T.phase + ':' + modeNow;
        if (seen[seen.length - 1] !== s) seen.push(s);
      };
      const play = async (ok) => {
        mec = {c: 'mare', f: 'joga', j: {foi: [1, 1, 1], o: [], p: []}, certos: 3, erros: 0};
        await go(60, note);
        mec = {...mec, f: 'fim', g: {ok}};
        await go(60, note);
        mec = null;
      };
      hero.maxHp = 10; hero.hp = 10;
      await go(300, note);
      boss.maxHp = 107e6; boss.hp = 106.5e6;
      await go(600, note);
      const quiet = keys.filter((k) => /[1-5]/.test(k)).length;
      // A bolsa abre pela tecla, e o botão da pergunta nasce desligado.
      let asked = false, open = false, born = 0;
      const yes = {innerText: 'EQUIPAR MELHORES', get disabled() { return now - born < 60; },
        getBoundingClientRect: () => ({width: 9}), click() {
          if (this.disabled) { seen.push('CLIQUE PERDIDO'); return; }
          hero.maxHp = 100; hero.hp = 100; asked = false; }};
      const panel = {querySelector: () => ({click: () => { asked = true; born = now; }}),
        querySelectorAll: () => (hero.maxHp > 50 ? [1, 2, 3, 4, 5, 6] : [])};
      pages = (s) => (!keys.includes('i') ? null
        : s === '.slPanel-inventory' ? (open === 'fechou' ? null : panel)
          : s === '.slPanel-inventory .slWinClose' ? {click: () => { open = 'fechou'; }} : null);
      pagesAll = (s) => (s === '.slModal button' && asked ? [yes] : []);
"""


@pytest.mark.parametrize(
    "after",
    # O jogo refaz a vida (3x), ou só tira a imunidade antes disso (visto em 01/01).
    ["boss.maxHp *= 3; boss.hp *= 3;", "boss.hp *= 0.9;"],
)
def test_the_trick_from_naked_to_the_big_hit(tmp_path: Path, after: str) -> None:
    # O roteiro de 01/01: automático até o primeiro dano, manual sem bater até a vida do chefe caber
    # no estouro, mecânica certa, Foco, "Equipar melhores", golpes pequenos até os 50% e a Sentença
    # só quando ele volta a sentir.
    out = fight(tmp_path, "truque", _TRICK + f"""
      await play(true);
      await go(600, note);
      const full = [T.phase, modeNow];  // a vida dele ainda cheia: espera a próxima
      boss.maxHp = 36e6; boss.hp = 35.9e6;
      await play(false);
      await go(600, note);
      const missed = [T.phase, modeNow];  // errada, sem o bônus: já cabe, então bate e espera
      await play(true);
      await go(600, note);
      const before = keys.filter((k) => /[1-5]/.test(k)).join('');
      boss.hp = 18e6;
      await go(600, note);
      const gate = [T.phase, keys.includes('5')];
      keys.length = 0;
      {after}
      await go(600, note);
      console.log(JSON.stringify({{seen, quiet, full, missed, before, gate, after: keys.join(''),
        bare: T.bare}}));
    """)  # fmt: skip
    assert "CLIQUE PERDIDO" not in out["seen"]
    assert out["quiet"] == 0  # sem as peças, nenhum golpe do keeper depois do primeiro dano
    assert out["full"] == ["espera", "manual"] and out["missed"] == ["espera", "semi"]
    # Para de bater antes de vestir: os golpes ficam prontos para o estouro.
    assert "vestir:manual" in out["seen"] and "vestir:semi" not in out["seen"]
    assert out["before"].startswith("4") and "5" not in out["before"]
    assert out["gate"] == ["estouro", False]
    assert out["after"].startswith("5") and out["after"].count("5") <= 2
    assert out["bare"] is False and out["seen"][-1] == "final:semi"
    assert out["seen"][0].startswith("nu")


def test_cooked_below_half_there_is_no_gate_to_wait_for(tmp_path: Path) -> None:
    out = fight(tmp_path, "truque", _TRICK + """
      boss.maxHp = 100e6; boss.hp = 40e6;
      await play(true);
      await go(900, note);
      console.log(JSON.stringify({seen, keys: keys.filter((k) => /[1-5]/.test(k)).join('')}));
    """)  # fmt: skip
    assert out["seen"][-1].startswith("final") and out["keys"].startswith("45")


def test_it_waits_for_the_big_hit_to_recharge(tmp_path: Path) -> None:
    out = fight(tmp_path, "truque", _TRICK + """
      boss.maxHp = 36e6; boss.hp = 35.9e6;
      off.add('Sentença do Julgamento');
      await play(true);
      await go(2000, note);
      const waiting = T.phase;
      off.clear();
      await go(600, note);
      console.log(JSON.stringify({waiting, now: T.phase}));
    """)  # fmt: skip
    assert out == {"waiting": "pronto", "now": "estouro"}


def test_the_third_fall_dresses_the_hero(tmp_path: Path) -> None:
    out = fight(tmp_path, "truque", _TRICK + """
      T.stats.downs = 3;
      await go(900, note);
      console.log(JSON.stringify({phase: T.phase, bare: T.bare}));
    """)  # fmt: skip
    assert out["bare"] is False


def test_the_naked_plan_never_dresses(tmp_path: Path) -> None:
    # O plano B, como o dono fez à mão: espera a vida encolher e bate sem as peças até o fim.
    out = fight(tmp_path, "pelado", _TRICK + """
      await play(true);
      await go(600, note);
      const full = [T.phase, modeNow];
      boss.maxHp = 17e6; boss.hp = 16.9e6;
      await go(600, note);
      const low = [T.phase, modeNow];
      boss.maxHp = 51e6; boss.hp = 20e6;
      await play(true);
      await go(3000, note);
      console.log(JSON.stringify({full, low, now: T.phase, bag: keys.includes('i')}));
    """)  # fmt: skip
    assert out["full"] == ["espera", "manual"] and out["low"] == ["cozinha", "semi"]
    assert out["now"] == "cozinha" and out["bag"] is False


def test_the_burst_waits_out_a_mechanic_in_the_middle(tmp_path: Path) -> None:
    # 01/01: a vida encolheu quando a mecânica seguinte já ia começar. Não é hora de vestir; e uma
    # mecânica no meio do estouro não o encerra.
    out = fight(tmp_path, "truque", _TRICK + """
      await play(true);
      await go(5000, note);
      boss.maxHp = 36e6; boss.hp = 35.9e6;
      await go(600, note);
      const late = T.phase;
      await play(true);
      await go(400, note);
      const dressed = T.phase;
      await play(true);
      mec = {c: 'mare', f: 'joga', j: {foi: [1, 1, 1], o: [], p: []}, certos: 3, erros: 0};
      await go(12000, note);
      mec = null;
      await go(300, note);
      console.log(JSON.stringify({late, dressed, now: T.phase, why: T.why}));
    """)  # fmt: skip
    assert out == {"late": "espera", "dressed": "estouro", "now": "estouro", "why": ""}


def test_back_in_the_fight_already_dressed(tmp_path: Path) -> None:
    # O keeper reiniciou depois de as peças voltarem: uma olhada na bolsa e a luta comum.
    out = fight(tmp_path, "vestir", """
      modeNow = 'semi';
      let clicks = 0;
      const panel = {querySelector: () => ({click: () => { clicks += 1; }}),
        querySelectorAll: () => [1, 2, 3, 4, 5, 6, 7, 8]};
      pages = (s) => (s === '.slPanel-inventory' && keys.includes('i') ? panel : null);
      await go(1500);
      console.log(JSON.stringify({phase: T.phase, bare: T.bare, clicks, why: T.why}));
    """)  # fmt: skip
    assert out == {"phase": "normal", "bare": False, "clicks": 0, "why": ""}
