"""Os scripts da mina rodando no node com uma página de mentira: o painel da Mineração (como
visto em 08/12) e o mapa da mina (veios, câmera e o herói)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import pytest

from app.routines import dungeon_ui, mine_ui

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
const st = {gate: 'pve', room: 2, ticket: 'blue', red: 3, blue: 2, gold: 2, dia: 12, price: 10,
  panelOpen: false, entered: false, modal: null};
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
const count = (kind) => (kind === 'red' ? st.red : kind === 'blue' ? st.blue : st.gold);
const tk = (kind) => tagged('button', 'pgTkC ' + kind, kind, {attrs: {'aria-pressed': 'false'},
  kids: [tagged('span', 'x', '\\u00d7' + count(kind))],
  onclick: () => { log.push('bilhete:' + kind); st.ticket = kind; }});
const tickets = {blue: tk('blue'), gold: tk('gold'), red: tk('red')};
// 17/12, ao vivo: o botão pede "Comprar o bilhete de hoje por 10 diamantes?" [Cancelar]
// [COMPRAR]; comprado, a seção é redesenhada (a velha fica com a contagem de antes).
const buy = tagged('button', 'pgTkBuy', 'Comprar dourado 10', {onclick: () => {
  log.push('comprar?');
  st.modal = 'compra';
}});
const go = tagged('button', 'goGate', 'Entrar', {onclick: () => {
  log.push('entrar:' + st.gate + ':' + st.room + ':' + st.ticket);
  if (st.room < 2 && st.gate === 'pvp') st.modal = 'invadir';
  else if (st.ticket === 'gold' && st.keep !== st.gate) st.modal = 'dourado';
  else st.entered = true;
}});
// 19/12 (painel do jogo): bilhete em uso num portal (`st.keep`, o gate dele). No próprio portal, no
// lugar dos bilhetes, `.pgKeep` e o Entrar; no outro, `.pgAside` com o bilhete guardado.
const keepEl = tagged('div', 'pgKeep b', 'Bilhete em uso: 1:10:00\\nSua conexão caiu: volte em '
  + 'até 4:59 ou ele se perde.');
const asideEl = tagged('div', 'pgAside', '');
Object.defineProperty(asideEl, 'text', {get: () => (st.keep === 'pve' ? 'Bilhete azul' :
  'Bilhete vermelho') + ' guardado: 1:10:00\\nEle fica guardado e continua quando você voltar.'});
Object.defineProperty(asideEl, 'cls', {get: () => new Set(['pgAside',
  st.keep === 'pve' ? 'b' : 'r'])});
const dia = tagged('span', 'slMoney slMoneyDia', '');
Object.defineProperty(dia, 'text', {get: () => String(st.dia)});
const sync = () => {
  portalBlue.attrs['aria-checked'] = String(st.gate === 'pve');
  portalRed.attrs['aria-checked'] = String(st.gate === 'pvp');
  rooms.forEach((r, i) => { r.attrs['aria-pressed'] = String(st.room === i); });
  for (const [k, b] of Object.entries(tickets)) {
    b.attrs['aria-pressed'] = String(st.ticket === k);
    b.disabled = (st.gate === 'pve' && k === 'red') || (st.gate === 'pvp' && k === 'blue')
      || count(k) < 1;
    b.kids[0].text = '\\u00d7' + count(k);
  }
  go.text = st.goText ? st.goText : st.ticket === 'gold' ? 'Entrar | 1h de mina'
    : st.gate === 'pvp' ? (st.room < 2 ? 'Entrar | invadir · 10 min' : 'Entrar | 400+ · 1h')
      : 'Entrar | 2h de mina';
};
const makeSection = () => {
  const sec = tagged('section', 'pg pg3', '', {kids: []});
  let frozen = null;
  sec.freeze = () => {
    frozen = Object.values(tickets).map((b) => tagged('button', [...b.cls].join(' '), b.text,
      {attrs: {...b.attrs}, kids: [tagged('span', 'x', b.kids[0].text)]}));
  };
  Object.defineProperty(sec, 'dataset', {get: () => ({gate: st.gate})});
  Object.defineProperty(sec, 'kids', {get: () => {
    if (frozen) return frozen;
    sync();
    const rs = st.gate === 'pvp' ? rooms : [];
    if (st.keep === st.gate) return [...rs, keepEl, go];
    const held = st.keep ? [asideEl] : [];
    return [...rs, ...Object.values(tickets), ...held, buy, go];
  }});
  return sec;
};
let section = makeSection();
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
const invade = tagged('div', 'slModal', 'Invadir a sala de baixo?', {kids: [back]});
// 17/12, ao vivo: "USAR O BILHETE DOURADO? ... Usar agora no Portal azul (1h)?" [Cancelar]
// [USAR DOURADO].
const cancel = tagged('button', 'slBtn slBtn-secondary', 'Cancelar',
  {onclick: () => { log.push('cancelar'); st.modal = null; }});
const use = tagged('button', 'slBtn slBtn-primary', 'USAR DOURADO',
  {onclick: () => { log.push('usar-dourado'); st.modal = null; st.gold -= 1; st.entered = true; }});
const goldAsk = tagged('div', 'slModal slModalScroll',
  'USAR O BILHETE DOURADO? Ele vale em qualquer portal. Usar agora no Portal azul (1h)?',
  {kids: [cancel, use]});
const confirmBuy = tagged('button', 'slBtn slBtn-primary', 'COMPRAR', {onclick: () => {
  log.push('COMPROU');
  st.modal = null;
  if (st.dia >= st.price) {
    st.dia -= st.price;
    st.gold += 1;
    sync();
    section.freeze();
    section = makeSection();
  }
}});
const buyAsk = tagged('div', 'slModal slModalScroll', '', {kids: [cancel, confirmBuy]});
Object.defineProperty(buyAsk, 'text', {get: () => 'COMPRAR 1 Comprar o bilhete de hoje por '
  + st.price + ' diamantes? Ele é vinculado.'});
globalThis.document = {
  querySelector: (sel) => {
    if (sel === '.slWin.slPanel-mining') return st.panelOpen ? panel : null;
    if (sel === '.slMoneyDia') return dia;
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelectorAll: (sel) => {
    if (sel === 'button.slHudDockBtn') return [dock];
    if (sel === 'button.slHudDrawerItem') return [item];
    if (sel === '.slModal') {
      const modals = {dourado: goldAsk, compra: buyAsk, invadir: invade};
      return [...(st.left || []), ...(st.modal ? [modals[st.modal]] : [])];
    }
    throw new Error('seletor inesperado: ' + sel);
  },
};
globalThis.setTimeout = (f) => { f(); return 0; };
"""
)


def _enter(
    tmp_path: Path,
    setup: str,
    portal: str = "red",
    gold: bool = False,
    commons: tuple[str, ...] = ("red", "blue"),
    resume: bool = False,
    aside: bool = True,
) -> dict[str, Any]:
    arg = json.dumps({"benign": "CHAVE LIBERADA", "portal": portal, "gold": gold, "buy": gold,
                      "maxPrice": mine_ui.GOLD_PRICE_MAX, "commons": list(commons),
                      "resume": resume, "aside": aside})  # fmt: skip
    return _run(tmp_path, _PANEL + setup + f"\n({mine_ui.ENTER_JS})({arg})"
                ".then((r) => console.log(JSON.stringify({r, log, st})));\n")  # fmt: skip


def test_red_portal_is_entered_in_the_own_room_with_the_red_ticket(tmp_path: Path) -> None:
    out = _enter(tmp_path, "")
    assert out["log"] == ["dock", "menu", "aba:entrar", "portal:vermelho", "bilhete:red",
                          "entrar:pvp:2:red"]  # fmt: skip
    assert out["r"] == {"ok": True, "why": "Entrar | 400+ · 1h",
                        "detail": ["Entrar | 400+ · 1h", "3", "0"]}  # fmt: skip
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


def test_blue_portal_is_entered_with_the_blue_ticket(tmp_path: Path) -> None:
    # O painel lembrou o vermelho (a viagem acabou de jogar os vermelhos): volta para o azul.
    out = _enter(tmp_path, "st.panelOpen = true; st.gate = 'pvp'; st.ticket = 'red';", "blue")
    assert out["log"] == ["aba:entrar", "portal:azul", "bilhete:blue", "entrar:pve:2:blue"]
    assert out["r"] == {"ok": True, "why": "Entrar | 2h de mina",
                        "detail": ["Entrar | 2h de mina", "2", "0"]}  # fmt: skip
    # Sem bilhete azul: não entra (e não compra o Dourado).
    out = _enter(tmp_path, "st.blue = 0;", "blue")
    assert out["r"]["ok"] is False and out["r"]["why"] == "sem_bilhete_azul"
    assert not any(x.startswith("entrar") for x in out["log"]) and "COMPROU" not in out["log"]


# Os dourados só valem sem bilhete do dia na conta (dono, 17/12).
_NO_DAILY = "st.red = 0; st.blue = 0; "


def test_gold_is_neither_used_nor_bought_with_a_daily_ticket_left(tmp_path: Path) -> None:
    # Dono, 17/12: "enquanto houver tickets comuns, o keeper nao consome nem compra dourado".
    # O vermelho aparece na seção do azul (desligado, com a quantidade): conta também.
    out = _enter(tmp_path, "st.panelOpen = true; st.gold = 0; st.red = 2; st.blue = 0;", "blue",
                 gold=True)  # fmt: skip
    assert out["r"] == {"ok": False, "why": "tem_bilhete_comum", "detail": ["2", "0", "0"]}
    assert "comprar?" not in out["log"] and "COMPROU" not in out["log"]
    assert not any(x.startswith(("entrar", "bilhete")) for x in out["log"])
    assert out["st"]["dia"] == 12
    # A conta da seção errou, mas o jogo avisa na confirmação: cancela sem usar o dourado.
    out = _enter(tmp_path, _NO_DAILY + "goldAsk.text += ' Você ainda tem 2 bilhete(s) do dia "
                 "deste portal.';", "blue", gold=True)  # fmt: skip
    assert out["r"] == {"ok": False, "why": "tem_bilhete_comum", "detail": ["0", "2", "0"]}
    assert out["log"][-1] == "cancelar" and "usar-dourado" not in out["log"]
    assert out["st"]["gold"] == 2


def test_a_switched_off_portal_does_not_hold_the_gold(tmp_path: Path) -> None:
    # Dono, 17/12: "se a toogle de mina azul estiver desligada, o keeper não pode me impedir de
    # fazer dourado vermelho. as toogles devem ser isoladas".
    out = _enter(tmp_path, "st.gold = 0; st.red = 0; st.blue = 2;", "red", gold=True,
                 commons=("red",))  # fmt: skip
    assert out["r"]["ok"] is True and out["r"]["detail"][2] == "10"
    assert out["log"][-3:] == ["bilhete:gold", "entrar:pvp:2:gold", "usar-dourado"]
    assert out["st"]["blue"] == 2
    # Só o dourado ligado, no vermelho com vermelhos na conta: o aviso do jogo não segura.
    out = _enter(tmp_path, "st.red = 2; st.blue = 2; goldAsk.text += ' Você ainda tem 2 "
                 "bilhete(s) do dia deste portal.';", "red", gold=True, commons=())  # fmt: skip
    assert out["r"]["ok"] is True and out["log"][-1] == "usar-dourado"
    assert out["st"]["red"] == 2 and out["st"]["gold"] == 1


def test_gold_ticket_is_used_only_when_asked(tmp_path: Path) -> None:
    # 17/12: com `gold`, o Dourado da bolsa e o "USAR DOURADO" da confirmação.
    out = _enter(tmp_path, "st.panelOpen = true; st.red = 0; st.blue = 0;", "blue", gold=True)
    assert out["log"] == ["aba:entrar", "bilhete:gold", "entrar:pve:2:gold", "usar-dourado"]
    assert out["r"] == {"ok": True, "why": "Entrar | 1h de mina",
                        "detail": ["Entrar | 1h de mina", "2", "0"]}  # fmt: skip
    assert out["st"]["gold"] == 1 and out["st"]["dia"] == 12 and "COMPROU" not in out["log"]
    # No vermelho, na sala da faixa.
    out = _enter(tmp_path, "st.red = 0; st.blue = 0;", "red", gold=True)
    assert out["log"][-3:] == ["bilhete:gold", "entrar:pvp:2:gold", "usar-dourado"]


# 20/12: desde 19/12 o Entrar do jogo anima e só pede a entrada 1,7 s depois do clique, e só com o
# painel aberto (o `onClose` do painel desliga o pedido); o keeper fecha o painel quando o script
# volta. Relógio de mentira: os `sl` do script e o tempo do jogo andam juntos.
_CLOCK = """
let now = 0;
let seq = 0;
const timers = [];
globalThis.setTimeout = (f, ms) => { timers.push({at: now + (ms || 0), seq: seq++, f}); return 0; };
const pump = () => new Promise((done) => {
  const step = () => {
    if (!timers.length) { done(); return; }
    timers.sort((a, b) => a.at - b.at || a.seq - b.seq);
    const t = timers.shift();
    now = t.at;
    t.f();
    setImmediate(step);
  };
  setImmediate(step);
});
use.onclick = () => {
  log.push('usar-dourado');
  st.modal = null;
  setTimeout(() => {
    if (!st.panelOpen) { log.push('jogo:painel-fechado'); return; }
    st.gold -= 1;
    st.entered = true;
    st.panelOpen = false;
    log.push('jogo:entrou');
  }, 1700);
};
"""


def test_gold_waits_for_the_game_to_send_the_entry(tmp_path: Path) -> None:
    # 20/12, vaga 2: o dourado comprado e 4 Entrar sem entrar. O keeper fechava o painel 1,5 s
    # depois do "USAR DOURADO", antes de o jogo pedir a entrada.
    arg = json.dumps({"benign": "CHAVE LIBERADA", "portal": "red", "gold": True, "buy": True,
                      "maxPrice": mine_ui.GOLD_PRICE_MAX, "commons": ["red"],
                      "resume": False, "aside": True})  # fmt: skip
    driver = (
        f"let r = null;\n({mine_ui.ENTER_JS})({arg})"
        ".then((x) => { r = x; log.push('keeper:fecha'); st.panelOpen = false; });\n"
        "pump().then(() => console.log(JSON.stringify({r, log, st})));\n"
    )
    out = _run(tmp_path, _PANEL + _NO_DAILY + _CLOCK + driver)
    assert out["r"]["ok"] is True
    assert out["log"][-3:] == ["usar-dourado", "jogo:entrou", "keeper:fecha"]
    assert out["st"]["entered"] is True and out["st"]["gold"] == 1


def test_gold_is_bought_with_diamonds_only_when_missing(tmp_path: Path) -> None:
    out = _enter(tmp_path, _NO_DAILY + "st.panelOpen = true; st.gold = 0;", "blue", gold=True)
    assert out["log"] == ["aba:entrar", "comprar?", "COMPROU", "bilhete:gold",
                          "entrar:pve:2:gold", "usar-dourado"]  # fmt: skip
    assert out["r"]["ok"] is True and out["r"]["detail"] == ["Entrar | 1h de mina", "1", "10"]
    assert out["st"]["dia"] == 2 and out["st"]["gold"] == 0
    # Sem diamante bastante: nem clica em comprar.
    out = _enter(tmp_path, _NO_DAILY + "st.gold = 0; st.dia = 9;", "blue", gold=True)
    assert out["r"] == {"ok": False, "why": "sem_diamante", "detail": ["9", "10", "0"]}
    assert "comprar?" not in out["log"] and not any(x.startswith("entrar") for x in out["log"])
    # Mais caro que os 10 combinados com o dono: não compra (nem pelo botão, nem pela pergunta).
    out = _enter(tmp_path, _NO_DAILY + "st.gold = 0; st.dia = 500; st.price = 50;"
                 " buy.text = 'Comprar dourado 50';", "blue", gold=True)  # fmt: skip
    assert out["r"]["why"] == "preco_mudou" and "comprar?" not in out["log"]
    out = _enter(tmp_path, _NO_DAILY + "st.gold = 0; st.dia = 500; st.price = 50;", "blue",
                 gold=True)  # fmt: skip
    assert out["r"]["why"] == "preco_mudou" and out["log"][-1] == "cancelar"
    assert "COMPROU" not in out["log"] and out["st"]["dia"] == 500


def test_a_ticket_in_use_is_entered_again_without_spending_another(tmp_path: Path) -> None:
    # 19/12: com a conexão caída no meio do bilhete, o portal mostra "Bilhete em uso" no lugar dos
    # bilhetes (às 14:05 o keeper leu "sem bilhete azul" com 1 azul na conta). O Entrar continua o
    # mesmo, sem escolher bilhete nem comprar dourado.
    out = _enter(tmp_path, "st.keep = 'pve'; st.blue = 1; st.ticket = '';", "blue")
    assert out["log"] == ["dock", "menu", "aba:entrar", "entrar:pve:2:"]
    assert out["r"]["ok"] is True and out["r"]["why"] == mine_ui.RESUMED
    assert out["r"]["detail"][1].startswith("Bilhete em uso: 1:10:00 Sua conexão caiu")
    assert out["st"]["entered"] is True and out["st"]["blue"] == 1
    out = _enter(tmp_path, _NO_DAILY + "st.keep = 'pve'; st.gold = 0; st.ticket = '';", "blue",
                 gold=True)  # fmt: skip
    assert out["r"]["why"] == mine_ui.RESUMED
    assert "comprar?" not in out["log"] and out["st"]["dia"] == 12
    # Só voltar: sem bilhete em uso, não entra com um novo.
    out = _enter(tmp_path, "", "blue", resume=True)
    assert out["r"]["why"] == mine_ui.NO_HELD
    assert not any(x.startswith(("entrar", "bilhete")) for x in out["log"])
    # A Praça com espera para voltar ("Praça de novo em 0:45"): não clica.
    out = _enter(tmp_path, "st.keep = 'pvp'; go.disabled = true; st.goText = 'Praça de novo em "
                 "0:45';")  # fmt: skip
    assert out["r"]["why"] == "entrar_desligado"
    assert out["r"]["detail"][:2] == ["Praça de novo em 0:45",
                                      "Bilhete em uso: 1:10:00 Sua conexão caiu: volte em até "
                                      "4:59 ou ele se perde."]  # fmt: skip
    assert not any(x.startswith("entrar") for x in out["log"])


def test_a_ticket_in_use_in_the_other_portal_is_reported(tmp_path: Path) -> None:
    out = _enter(tmp_path, "st.keep = 'pve';", "red")
    assert out["r"]["ok"] is False and out["r"]["why"] == mine_ui.HELD_ELSEWHERE
    assert out["r"]["detail"][1] == "blue"
    assert out["r"]["detail"][0].startswith("Bilhete azul guardado: 1:10:00")
    assert not any(x.startswith(("entrar", "bilhete")) for x in out["log"])
    # Sem `aside` (a chave daquele portal desligada): bilhete novo aqui.
    out = _enter(tmp_path, "st.keep = 'pve';", "red", aside=False)
    assert out["r"]["ok"] is True and out["log"][-1] == "entrar:pvp:2:red"


def test_an_unexpected_confirmation_is_cancelled(tmp_path: Path) -> None:
    # O clique no bilhete vermelho não pegou (o Dourado continua): nem chega a entrar.
    out = _enter(tmp_path, "tickets.red.onclick = () => log.push('bilhete:red:ignorado');")
    assert out["r"]["why"] == "bilhete_errado"
    assert not any(x.startswith("entrar") for x in out["log"])


# Uma janela que sobrou aberta: `cls` da janela e o botão dela (que a fecha).
_LEFT = """
const left = (cls, text, label) => {
  const m = tagged('div', 'slModal ' + cls, text);
  const tiles = cls === 'mnSum' ? [tagged('div', 'mnSumTile', '8.096\\nPedrinha da Mina')] : [];
  m.kids = [...tiles, tagged('button', '', label, {onclick: () => {
    log.push('fechou:' + (cls || 'outra')); st.left = st.left.filter((x) => x !== m); }})];
  return m;
};
st.left = [];
"""


@pytest.mark.parametrize(("cls", "label"), [("mnSum", "FECHAR"), ("lcBackModal", "Continuar")])
def test_a_window_left_open_is_closed_and_is_not_a_refusal(
    tmp_path: Path, cls: str, label: str
) -> None:
    # Vaga 3, 31/12 e 01/01: o "FIM DA MINERAÇÃO" do bilhete anterior e o "DE VOLTA DO COLISEU".
    out = _enter(tmp_path, _LEFT + f"st.left = [left('{cls}', 'JANELA VELHA', '{label}')];")
    assert out["r"]["ok"] is True and out["st"]["entered"] is True
    assert out["log"][0] == f"fechou:{cls}" and out["log"][-1] == "entrar:pvp:2:red"


def test_an_old_window_it_cannot_close_does_not_count_but_a_new_question_does(
    tmp_path: Path,
) -> None:
    old = _LEFT + "st.left = [left('', 'Aviso qualquer', 'COMPRAR')];"
    out = _enter(tmp_path, old)
    assert out["r"]["ok"] is True and "fechou:outra" not in out["log"]  # não clica no que não sabe
    # A pergunta que aparece depois do Entrar segue sendo recusada.
    ask = "go.onclick = () => { log.push('entrar'); st.modal = 'invadir'; };"
    out = _enter(tmp_path, old + ask)
    assert out["r"]["why"] == "confirmacao_inesperada" and out["log"][-2:] == ["entrar", "voltar"]


# As duas janelas que o jogo abre sozinho, na hora dele (classe, texto de 02/01 e o botão).
_NOTICES = [
    ("mnSum", "FIM DA MINERAÇÃO PORTAL VERMELHO, PVP 1:00:05 de mineração", "FECHAR"),
    ("lcBackModal", "DE VOLTA DO COLISEU Sua caçada não parou", "Continuar"),
]


@pytest.mark.parametrize(("cls", "text", "label"), _NOTICES)
def test_a_window_that_opens_after_the_entry_click_is_not_a_refusal(
    tmp_path: Path, cls: str, text: str, label: str
) -> None:
    # Vaga 3, 02/01 04:00:39 e 05:01:28: a janela abriu depois da limpeza do começo. O jogo tinha
    # aceitado o Entrar, o keeper leu a janela como pergunta e largou o bilhete.
    late = (
        "const enter = go.onclick; go.onclick = () => { enter();"
        f" st.left.push(left('{cls}', '{text}', '{label}')); }};"
    )
    out = _enter(tmp_path, _LEFT + late)
    assert out["r"]["ok"] is True and out["st"]["entered"] is True
    assert out["log"][-2:] == ["entrar:pvp:2:red", f"fechou:{cls}"] and out["st"]["left"] == []
    # O resumo fechado no meio da entrada volta para a rotina (é o do bilhete anterior).
    want = ["8.096 | Pedrinha da Mina"] if cls == "mnSum" else None
    assert out["r"].get("summary") == want
    # O mesmo na volta ao bilhete em uso.
    out = _enter(tmp_path, _LEFT + "st.keep = 'pvp';" + late, resume=True)
    assert out["r"]["why"] == "retomado" and out["log"][-1] == f"fechou:{cls}"


@pytest.mark.parametrize(("cls", "text", "label"), _NOTICES)
def test_a_real_question_under_or_over_the_window_is_still_refused(
    tmp_path: Path, cls: str, text: str, label: str
) -> None:
    both = (
        "go.onclick = () => { log.push('entrar'); st.modal = 'invadir';"
        f" st.left.push(left('{cls}', '{text}', '{label}')); }};"
    )
    out = _enter(tmp_path, _LEFT + both)
    assert out["r"]["ok"] is False and out["r"]["why"] == "confirmacao_inesperada"
    assert "Invadir" in out["r"]["detail"][0]
    assert out["log"][-3:] == ["entrar", f"fechou:{cls}", "voltar"]


def test_a_known_window_without_its_button_is_neither_clicked_nor_a_refusal(
    tmp_path: Path,
) -> None:
    late = (
        "const enter = go.onclick; go.onclick = () => { enter();"
        " st.left.push(left('lcBackModal', 'DE VOLTA DO COLISEU', 'VER LOJA')); };"
    )
    out = _enter(tmp_path, _LEFT + late)
    assert out["r"]["ok"] is True and out["log"][-1] == "entrar:pvp:2:red"


@pytest.mark.parametrize(("cls", "text", "label"), _NOTICES)
def test_the_gold_question_is_answered_with_the_window_on_top(
    tmp_path: Path, cls: str, text: str, label: str
) -> None:
    # A janela por cima da pergunta do dourado, e outra depois do USAR DOURADO. Na lista do jogo a
    # de cima é a última.
    top = (
        f"const late = () => left('{cls}', '{text}', '{label}');"
        "const all = document.querySelectorAll;"
        "document.querySelectorAll = (sel) => (sel === '.slModal' ? all(sel).reverse() : all(sel));"
        "const enter = go.onclick; go.onclick = () => { enter(); st.left.push(late()); };"
        "const gold = use.onclick; use.onclick = () => { gold(); st.left.push(late()); };"
    )
    out = _enter(tmp_path, _LEFT + "st.red = 0; st.blue = 0;" + top, gold=True)
    assert out["r"]["ok"] is True and out["st"]["entered"] is True
    assert out["log"].count("usar-dourado") == 1 and out["log"].count(f"fechou:{cls}") == 2
    assert "voltar" not in out["log"] and "cancelar" not in out["log"]


# A gaveta de AVENTURA como no jogo: o botão alterna (com ela aberta, outro clique a fecha) e os
# itens não aparecem com a janela do jogo na tela.
_DRAWER = """
st.drawer = false;
Object.defineProperty(item, 'hidden', {get: () => !st.drawer || st.left.length > 0});
Object.defineProperty(dock.attrs, 'aria-expanded', {get: () => String(st.drawer)});
dock.onclick = () => { st.drawer = !st.drawer; log.push(st.drawer ? 'abriu' : 'RECOLHEU'); };
"""


@pytest.mark.parametrize("folds", [False, True])
def test_a_window_over_the_drawer_does_not_stop_the_entry(tmp_path: Path, folds: bool) -> None:
    once = (
        "const toggle = dock.onclick; dock.onclick = () => { toggle(); if (st.once) return;"
        " st.once = true; st.left.push(left('mnSum', 'FIM DA MINERAÇÃO', 'FECHAR'));"
        f" if ({json.dumps(folds)}) st.drawer = false; }};"
    )
    out = _enter(tmp_path, _LEFT + _DRAWER + once)
    assert out["r"]["ok"] is True and out["r"]["summary"] == ["8.096 | Pedrinha da Mina"]
    opened = ["abriu", "fechou:mnSum", "abriu"] if folds else ["abriu", "fechou:mnSum"]
    assert out["log"][: len(opened) + 1] == [*opened, "menu"] and "RECOLHEU" not in out["log"]


def test_without_the_mining_item_the_entry_gives_up(tmp_path: Path) -> None:
    out = _enter(tmp_path, _LEFT + _DRAWER + "item.text = 'Outra coisa';")
    assert out["r"] == {"ok": False, "why": "sem_mineracao"} and out["log"] == ["abriu"]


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


def test_while_the_rubra_returns_the_nearest_rare_goes_first(tmp_path: Path) -> None:
    # A sala azul de 08/12: rubra no centro voltando, o lunar a ~900 e os âmbar a ~2.200. Cada
    # posição na prioridade vale 20 s de caminhada: o lunar (7 s + 20) antes do âmbar (18 s + 40).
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
  // Minerando o lunar: a carga vai até o fim, sem AUTO (18/12).
  cardText = 'lunar\\\\n0:40\\\\nrestantes\\\\n20 / 50\\\\n1\\\\n20%';
  const mining = await step(ARG);
  console.log(JSON.stringify({first, mining, clicks, log}));
""",
    )
    assert out["first"]["phase"] == "lunar pronta"
    assert out["clicks"] == [[3155, 3064]]
    assert out["mining"]["phase"] == "minerando lunar"
    assert out["log"] == []  # o AUTO fica desligado


def test_only_the_asked_colors_are_mined(tmp_path: Path) -> None:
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
    assert out["r"]["phase"] == "ambar pronta"
    assert out["clicks"] == [[2122, 3989]]


def test_a_colored_load_is_never_left_halfway(tmp_path: Path) -> None:
    # Dono, 18/12: o AUTO do jogo "acaba abandonando o veio na metade ... mas a pedra rara só dropa
    # no fim do veio". Com a rubra pronta no meio da carga do lunar, a carga vai até o fim; e o AUTO
    # ligado (pelo dono, ou de antes) é desligado.
    out = _map(
        tmp_path,
        """
  auto.click(); log.length = 0;
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931),
    vein(1, 'lunar', 3600, 3000, {done: 1})]);
  cardText = 'lunar\\\\n0:40\\\\nrestantes\\\\n20 / 50\\\\n1\\\\n20%';
  const r = await step(ARG);
  console.log(JSON.stringify({r, log, clicks}));
""",
    )
    assert out["r"]["phase"] == "minerando lunar"
    assert out["log"] == ["auto:false"] and out["clicks"] == []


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
    assert out["r"]["phase"] == "esperando rubra ocupada: sem cristal livre"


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
  // Sem cristal nenhum: espera, sem AUTO.
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 30000})]);
  window.__lvlMine.step.lastTap = 0;
  const r2 = await step(ARG);
  console.log(JSON.stringify({r1, c1, r2, log}));
""",
    )
    assert out["r1"]["phase"] == "esperando rubra ocupada"
    assert out["c1"] == [[4200, 3070]]
    assert out["r2"]["phase"] == "esperando rubra em 30s: sem cristal livre"
    assert out["log"] == []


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


def test_a_rubra_a_few_steps_away_beats_the_lunar_next_to_the_hero(tmp_path: Path) -> None:
    # Dono, 18/12: "estava do lado de uma pedra lunar, ela ta com prioridade 2, e o boneco não
    # pega". O lunar do lado (0 s + 20) vem antes da rubra do outro lado do mapa (~30 s); a rubra
    # a poucos passos (~5 s), antes do lunar.
    out = _map(
        tmp_path,
        """
  own = {x: 3000, y: 3000, moving: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 6750, 3000),
    vein(1, 'lunar', 3000, 3030),
  ]);
  const far = await step(ARG);
  window.__lvlMine.step.lastTap = 0;
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 3600, 3000),
    vein(1, 'lunar', 3000, 3030),
  ]);
  const near = await step(ARG);
  console.log(JSON.stringify({far, near, clicks}));
""",
    )
    assert out["far"]["phase"] == "lunar pronta"
    assert out["near"]["phase"] == "rubra pronta"
    assert out["clicks"] == [[3000, 3000], [3600, 2970]]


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
    # A rubra do lado do chefe fica de fora: o âmbar pronto.
    assert out["r"]["phase"] == "ambar pronta"
    assert out["r2"]["phase"] == "rubra pronta"
    assert out["clicks"] == [[3500, 3470], [4026, 2901]]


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


def test_waiting_without_crystal_stands_still(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  auto.click(); log.length = 0;
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 30000}),
    vein(5, 'cristal', 4200, 3100)]);
  const r = await step({...ARG, fill: [], crystal: false});
  console.log(JSON.stringify({r, clicks, log}));
""",
    )
    assert out["r"]["phase"] == "esperando rubra em 30s: parado"
    assert out["clicks"] == [] and out["log"] == ["auto:false"]


def test_only_crystal_mines_the_nearest_crystal(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931), vein(5, 'cristal', 4200, 3100),
    vein(6, 'cristal', 7000, 7000)]);
  const r = await step({...ARG, focus: '', fill: [], crystal: true});
  console.log(JSON.stringify({r, clicks, log}));
""",
    )
    assert out["r"]["phase"] == "cristal"
    assert out["clicks"] == [[4200, 3070]] and out["log"] == []


def test_an_ambar_target_cycles_over_the_nearest_ambar(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  own = {x: 1300, y: 1500, moving: false};
  window.__lvlMine.veins = new Map([
    vein(2, 'ambar', 1197, 1408, {done: 2, respawnMs: 200000}),
    vein(3, 'ambar', 1904, 1571),
    vein(4, 'ambar', 707, 2931),
  ]);
  const r = await step({...ARG, focus: 'ambar', fill: []});
  console.log(JSON.stringify({r, clicks}));
""",
    )
    assert out["r"]["phase"] == "ambar pronta"
    assert out["clicks"] == [[1904, 1541]]


def test_the_panel_priority_picks_which_rare_goes_first(tmp_path: Path) -> None:
    # A sala azul de 08/12 com o âmbar acima da lunar no painel (13/12): o âmbar a ~18 s (+20)
    # vem antes da lunar a ~7 s (+40).
    out = _map(
        tmp_path,
        """
  own = {x: 4026, y: 2931, moving: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 299000}),
    vein(1, 'lunar', 3155, 3094),
    vein(7, 'ambar', 2122, 4019),
  ]);
  const r = await step({...ARG, fill: ['ambar', 'lunar']});
  console.log(JSON.stringify({r, clicks}));
""",
    )
    assert out["r"]["phase"] == "ambar pronta"
    assert out["clicks"] == [[2122, 3989]]


def test_a_rare_below_the_crystal_is_taken_only_when_close(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  own = {x: 4026, y: 2931, moving: false};
  // Só um âmbar longe (a ~2.200): fica de fora; um cristal perto da rubra enche a espera.
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 299000}),
    vein(7, 'ambar', 2122, 4019),
    vein(5, 'cristal', 4200, 3100),
  ]);
  const far = await step({...ARG, fill: [], near: ['ambar']});
  const c1 = clicks.splice(0);
  // Um âmbar a ~350 do herói: entra no intervalo.
  window.__lvlMine.veins.set(8, vein(8, 'ambar', 3800, 3200)[1]);
  window.__lvlMine.step.lastTap = 0;
  const close = await step({...ARG, fill: [], near: ['ambar']});
  console.log(JSON.stringify({far, c1, close, clicks}));
""",
    )
    assert out["far"]["phase"] == "esperando rubra em 299s"
    assert out["c1"] == [[4200, 3070]]
    assert out["close"]["phase"] == "ambar pronta"
    assert out["clicks"] == [[3800, 3170]]


# A bag da Praça (17/12, ao vivo): a placa "Bag 27/28", a `aside.mnBag` com uma `.mnCell.tap` por
# pilha ("Clique para jogar fora: Pedrinha da Mina") e as casas `.next` ("Ampliar a bag da
# praça"); o clique numa pilha abre "JOGAR FORA" com `input.slNumInput` (padrão: tudo) e
# `.slBtn-danger` "Jogar fora".
_BAG = (
    _EL
    + """
globalThis.setTimeout = (f) => { f(); return 0; };
class HTMLInputElement extends El {
  dispatchEvent(e) { log.push('evento:' + e.type); }
}
Object.defineProperty(HTMLInputElement.prototype, 'value', {
  get() { return this._v; },
  set(v) { this._v = String(v); log.push('valor:' + v); },
});
globalThis.HTMLInputElement = HTMLInputElement;
globalThis.Event = class { constructor(t) { this.type = t; } };
const st = {pve: false, used: 27, total: 28, open: false, modal: false, thrown: 0,
  piles: [['pedrinha-da-mina', 'Pedrinha da Mina', 300], ['pedra-rubra', 'Pedra Rubra', 3],
    ['pedrinha-da-mina', 'Pedrinha da Mina', 300], ['pedrinha-da-mina', 'Pedrinha da Mina', 300],
    ['pedrinha-da-mina', 'Pedrinha da Mina', 120]], asked: null};
globalThis.document = {documentElement: {classList: {contains: (c) =>
  c === 'slInMine' || (c === 'slMinePve' && st.pve)}}};
const plate = tagged('button', 'mnP mnBagB', '',
  {onclick: () => { log.push('abrir'); st.open = true; }});
Object.defineProperty(plate, 'text', {get: () => 'Bag ' + st.used + '/' + st.total + ' I'});
const x = tagged('button', '', '✕', {onclick: () => { log.push('fechar'); st.open = false; }});
const header = tagged('header', '', '', {kids: [x]});
const cells = () => st.piles.map(([id, name, n], i) => {
  const img = tagged('img', '', '');
  img.src = 'https://x/assets/items/mmorpg-v1/mineracao/' + id + '.png';
  return tagged('div', 'mnCell tap', '', {attrs: {}, kids: [img, tagged('b', '', String(n))],
    onclick: () => { log.push('celula:' + id); st.asked = st.piles[i]; st.modal = true; }});
});
const grid = tagged('div', 'mnGrid', '');
Object.defineProperty(grid, 'kids', {get: () => {
  const cs = cells();
  cs.forEach((c, i) => { c.title = 'Clique para jogar fora: ' + st.piles[i][1]; });
  return [...cs, tagged('div', 'mnCell next', '')];
}});
const bag = tagged('aside', 'mnBag', '', {kids: [header, grid]});
bag.getBoundingClientRect = () => ({width: st.open ? 100 : 0});
const input = new HTMLInputElement('slNumInput', '');
input.tag = 'input';
const cancel = tagged('button', 'slBtn slBtn-secondary', 'Cancelar',
  {onclick: () => { log.push('cancelar'); st.modal = false; }});
const go = tagged('button', 'slBtn slBtn-danger', 'Jogar fora', {onclick: () => {
  log.push('jogar-fora:' + input.value);
  st.modal = false;
  st.thrown = Number(input.value);
  st.used -= 2;
}});
const nameB = tagged('b', '', '');
Object.defineProperty(nameB, 'text', {get: () => (st.asked ? st.asked[1] : '')});
const it = tagged('div', 'it', '', {kids: [nameB]});
const disc = tagged('div', 'mnDiscard', '', {kids: [it, input]});
const ask = tagged('div', 'slModal slModalScroll', 'JOGAR FORA', {kids: [disc, cancel, go]});
ask.querySelector = (sel) => {
  if (sel === 'input.slNumInput') return input;
  if (sel === '.mnDiscard .it b') return nameB;
  throw new Error('seletor inesperado: ' + sel);
};
El.prototype.querySelector = function (sel) {
  if (sel === 'img') return this.kids.find((k) => k.tag === 'img') || null;
  if (sel === 'b') return this.kids.find((k) => k.tag === 'b') || null;
  if (sel === 'header button') return x;
  return this.querySelectorAll(sel)[0] || null;
};
document.querySelector = (sel) => {
  if (sel === 'button.mnBagB') return plate;
  if (sel === 'aside.mnBag') return bag;
  throw new Error('seletor inesperado: ' + sel);
};
document.querySelectorAll = (sel) => {
  if (sel === '.slModal') {
    if (!st.modal) return [];
    const total = st.piles.filter((p) => p[0] === st.asked[0]).reduce((a, p) => a + p[2], 0);
    input.max = String(total);
    input._v = String(total);
    return [ask];
  }
  throw new Error('seletor inesperado: ' + sel);
};
bag.querySelectorAll = (sel) => {
  if (sel === '.mnGrid .mnCell.tap') return grid.kids.filter((c) => c.cls.has('tap'));
  throw new Error('seletor inesperado: ' + sel);
};
"""
)


def _discard(tmp_path: Path, setup: str) -> dict[str, Any]:
    arg = json.dumps({"below": 2, "keep": 4, "margin": 30})
    return _run(tmp_path, _BAG + setup + f"\n({mine_ui.DISCARD_JS})({arg})"
                ".then((r) => console.log(JSON.stringify({r, log, st})));\n")  # fmt: skip


def test_red_bag_throws_the_smallest_pedrinha_piles(tmp_path: Path) -> None:
    # 27/28: faltam 3 casas para ficar com 4 livres: as 3 menores pilhas de pedrinha (120 + 300 +
    # 300) e mais 30, as que chegam durante a pergunta. A rubra nem é olhada.
    out = _discard(tmp_path, "")
    assert out["log"] == ["abrir", "celula:pedrinha-da-mina", "valor:750", "evento:input",
                          "evento:change", "jogar-fora:750", "fechar"]  # fmt: skip
    assert out["r"] == {"ok": True, "why": "jogou", "detail": ["750", "27/28", "25/28"]}


def test_red_bag_with_room_is_left_alone(tmp_path: Path) -> None:
    out = _discard(tmp_path, "st.used = 25;")
    assert out["r"] == {"ok": True, "why": "folga", "detail": ["0", "25/28"]}
    assert out["log"] == []
    # Com a bag já aberta (pelo dono), joga fora e deixa aberta.
    out = _discard(tmp_path, "st.used = 26; st.open = true;")
    assert out["r"]["why"] == "jogou" and out["r"]["detail"][0] == "450"
    assert "abrir" not in out["log"] and "fechar" not in out["log"]


def test_blue_bag_is_never_touched_by_the_script(tmp_path: Path) -> None:
    out = _discard(tmp_path, "st.pve = true;")
    assert out["r"] == {"ok": False, "why": "fora_da_praca"} and out["log"] == []


def test_only_pedrinha_is_ever_thrown(tmp_path: Path) -> None:
    # Sem pedrinha (bag de raras): nada a fazer.
    out = _discard(tmp_path, "st.piles = st.piles.filter((p) => p[0] !== 'pedrinha-da-mina');")
    assert out["r"]["why"] == "sem_pedrinha"
    assert not any(x.startswith(("celula", "jogar-fora")) for x in out["log"])
    # A pergunta de outra pedra (o clique pegou outra casa): cancela.
    out = _discard(tmp_path, "nameB.text; Object.defineProperty(nameB, 'text', "
                   "{get: () => 'Pedra Rubra'});")  # fmt: skip
    assert out["r"]["why"] == "pergunta_estranha"
    assert "cancelar" in out["log"] and not any(x.startswith("jogar-fora") for x in out["log"])


def test_waiting_mines_the_crystal_next_to_the_rubra_and_leaves_it_for_her(
    tmp_path: Path,
) -> None:
    # 18/12, ao vivo: a carga de cristal larga na hora (com 12 de 64 golpes, o clique num âmbar
    # tirou o herói em 0,2 s). Esperando a rubra, o cristal mais perto dela; pronta, o clique nela.
    out = _map(
        tmp_path,
        """
  own = {x: 4026 + 3750, y: 2931, moving: false};
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 20000}),
    vein(5, 'cristal', 4200, 3100), vein(6, 'cristal', 7700, 2931)]);
  const wait = await step({...ARG, fill: []});
  // Minerando o cristal: não troca de cristal.
  cardText = 'cristal 0:20 restantes 12 / 64';
  window.__lvlMine.step.lastTap = 0;
  const mining = await step({...ARG, fill: []});
  // A rubra voltou: o clique nela, mesmo no meio do cristal.
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931), vein(5, 'cristal', 4200, 3100)]);
  const ready = await step({...ARG, fill: []});
  console.log(JSON.stringify({wait, mining, ready, clicks}));
""",
    )
    assert out["wait"]["phase"] == "rubra em 20s: indo"
    assert out["mining"]["phase"] == "rubra em 20s: indo"
    assert out["ready"]["phase"] == "rubra pronta"
    assert out["clicks"] == [[4200, 3070], [4026, 2901]]


def test_the_load_time_is_measured_on_the_card(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 120000}),
    vein(8, 'lunar', 2700, 2931)]);
  // 18/12: o cartão no começo da carga (o texto às vezes vem sem quebras): ~45 s.
  cardText = 'lunar0:44restantes1 / 76120%26% em dobro';
  await step(ARG);
  cardText = '';
  window.__lvlMine.step.lastColored = 0;
  const r = await step(ARG);
  console.log(JSON.stringify({r, loadS: window.__lvlMine.step.loadS}));
""",
    )
    assert out["loadS"] == 45
    assert out["r"]["phase"] == "lunar pronta"


# Os mini-jogos (18/12), pelo laço que o HOOK_JS deixa na página: a bolinha (`mine.crack`) e a
# sequência numerada (`mine.rachar`), tocadas no `strikeCrack` do jogo.
_HOOKED = (
    _EL
    + """
let now = 1000;
globalThis.performance = {now: () => now};
globalThis.window = globalThis;
globalThis.setTimeout = (f) => { f(); return 0; };
let tick = null;
globalThis.setInterval = (f) => { tick = f; return 1; };
const strikes = [];
let pushed = null;
const v7 = {id: 7, kind: 'rubra', x: 1000, y: 2000};
const mine = {
  crack: null, rachar: null,
  crackAt: (t) => (mine.crack && t <= mine.crack.until + 250
    ? {x: v7.x + mine.crack.dx * 1.85, y: v7.y + mine.crack.dy * 1.85} : null),
  strikeCrack: (x, y) => {
    strikes.push([Math.round(x * 10) / 10, Math.round(y * 10) / 10]);
    if (mine.rachar) {
      const p = mine.rachar.pts.find((q) => !q.sent && now >= q.at);
      if (p) p.sent = true;
    }
    return true;
  },
};
const net = {onPush: (name, cb) => { pushed = cb; return () => {}; }};
let hero = {hp: 100, maxHp: 100, dead: false};
const entries = new Map([[9, {get actor() { return hero; }}]]);
const world = {mine, mineFocus: {d: {net}}, entities: {own: 9, entries}};
const veins = new Map([[7, {vein: v7, at: 0}], [8, {vein: {id: 8}, at: 0}],
  [9, {vein: {id: 9}, at: 0}]]);
window.__lvlMine = {game: {scene: {getScene: () => world}}, veins, rares: {}, loads: 0, downs: 0,
  pushes: 0, bags: new Map(), stepAt: Date.now()};
globalThis.document = {documentElement: {classList: {contains: (c) => c === 'slInMine'}}};
const hook = (arg) => (__HOOK__)(arg);
"""
)


def test_the_page_loop_plays_both_mini_games(tmp_path: Path) -> None:
    source = (
        _HOOKED.replace("__HOOK__", mine_ui.HOOK_JS)
        + """
(async () => {
  await hook({reset: 'trip'});
  const M = window.__lvlMine;
  // A bolinha: 920 ms; tocada a 60% do tempo dela, uma vez só.
  mine.crack = {id: 1, vein: 7, dx: 10, dy: -50, until: 1920, ms: 920};
  now = 1100; tick();
  const early = strikes.length;
  now = 1560; tick(); now = 1600; tick();
  const crack = strikes.slice();
  // A sequência: cada bola a 45% do tempo dela, na ordem.
  mine.crack = null;
  mine.rachar = {id: 2, vein: 7, pts: [{dx: 1, dy: 2, at: 3000, ms: 700, done: false, sent: false},
    {dx: 3, dy: 4, at: 3300, ms: 700, done: false, sent: false}]};
  now = 3100; tick();
  const before = strikes.length;
  now = 3320; tick(); now = 3330; tick();
  const one = strikes.length;
  now = 3620; tick();
  // O que o jogo devolveu.
  pushed({event: {case: 'strike', value: {perfect: true, combo: 8, burst: true}}});
  pushed({event: {case: 'rachar', value: {over: true, broke: true, ore: 3}}});
  console.log(JSON.stringify({early, crack, before, one, strikes, games: M.games, ia: M.ia}));
})();
"""
    )
    out = _run(tmp_path, source)
    assert out["early"] == 0 and out["crack"] == [[1018.5, 1907.5]]
    assert out["before"] == 1 and out["one"] == 2
    assert out["strikes"][1:] == [[1001.9, 2003.7], [1005.6, 2007.4]]
    assert out["games"] == {"crack": 1, "rachar": 2, "perfect": 1, "bursts": 1, "broke": 1,
                            "ore": 3}  # fmt: skip
    assert abs(out["ia"] - 1.85) < 1e-6


def test_the_page_loop_mends_the_broken_sequence_numbers(tmp_path: Path) -> None:
    # 18/12: `racharNums` com buraco quebra o `endRachar` do jogo e toda sequência seguinte.
    source = (
        _HOOKED.replace("__HOOK__", mine_ui.HOOK_JS)
        + """
(async () => {
  await hook({reset: 'trip'});
  const a = {destroy() {}}, b = {destroy() {}};
  const holed = [a];
  holed[3] = b;
  mine.racharNums = holed;
  // Com uma sequência no meio, não mexe (os índices são as bolas).
  mine.rachar = {id: 3, vein: 7, pts: []};
  tick();
  const during = mine.racharNums === holed;
  mine.rachar = null;
  tick();
  const after = mine.racharNums;
  console.log(JSON.stringify({during, n: after.length, same: after[0] === a && after[1] === b,
    fixed: window.__lvlMine.games.fixed}));
})();
"""
    )
    out = _run(tmp_path, source)
    assert out == {"during": True, "n": 2, "same": True, "fixed": 1}


def test_a_started_vein_is_finished_before_anything_else(tmp_path: Path) -> None:
    # 18/12, ao vivo: na troca de carga a vaga do próprio herói fazia o veio parecer ocupado e o
    # passo ia para outro, deixando o âmbar pela metade (sem a pedra, que cai no fim do veio).
    out = _map(
        tmp_path,
        """
  own = {x: 2122, y: 4019, moving: false};
  const mine = {entity: 45, total: 50, coming: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931),
    vein(7, 'ambar', 2122, 4019, {left: mine}),
  ]);
  cardText = 'âmbar 0:40 restantes 9 / 76';
  const mining = await step(ARG);
  const at = window.__lvlMine.step.vein;
  // A 1ª carga acabou (o veio com 1 de 2) e a rubra está pronta: o herói fica no âmbar.
  cardText = '';
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931),
    vein(7, 'ambar', 2122, 4019, {done: 1, left: mine}),
  ]);
  window.__lvlMine.step.lastColored = Date.now() - 2000;
  const stays = await step(ARG);
  // Parado ali por mais de 6 s (o jogo não seguiu sozinho): o clique no próprio âmbar.
  window.__lvlMine.step.lastColored = Date.now() - 7000;
  const again = await step(ARG);
  // O veio acabou: agora a rubra.
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931),
    vein(7, 'ambar', 2122, 4019, {done: 2, respawnMs: 300000}),
  ]);
  window.__lvlMine.step.lastTap = 0;
  const done = await step(ARG);
  const after = window.__lvlMine.step.vein;
  console.log(JSON.stringify({mining, stays, again, done, clicks, vein: at, after}));
""",
    )
    assert out["mining"]["phase"] == "minerando ambar" and out["vein"] == 7
    assert out["stays"]["phase"] == "terminando o veio de ambar"
    assert out["again"]["phase"] == "terminando o veio de ambar"
    assert out["done"]["phase"] == "rubra pronta"
    assert out["clicks"] == [[2122, 3989], [4026, 2901]]
    assert out["after"] is None  # foi para a rubra: o âmbar não chama mais


def test_a_rival_seat_still_counts_and_the_own_does_not(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  own = {x: 4000, y: 2931, moving: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {loads: 1, left: {entity: 45, total: 10, coming: false}}),
  ]);
  const mine = await step(ARG);
  window.__lvlMine.step.lastTap = 0;
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {loads: 1, left: {entity: 99, total: 10, coming: false}}),
  ]);
  const rival = await step(ARG);
  console.log(JSON.stringify({mine, rival}));
""",
    )
    assert out["mine"]["phase"] == "rubra pronta"
    assert out["rival"]["phase"].startswith("esperando rubra ocupada")


def test_a_vein_shared_with_a_rival_still_has_our_load(tmp_path: Path) -> None:
    # 18/12, no vermelho: dois mineram o mesmo veio (uma vaga cada); a pedra é por carga.
    out = _map(
        tmp_path,
        """
  own = {x: 4026, y: 2931, moving: false};
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 4026, 2931, {done: 2, respawnMs: 80000}),
    vein(1, 'lunar', 3800, 2931, {left: {entity: 36, total: 50, coming: false}}),
  ]);
  const r = await step(ARG);
  console.log(JSON.stringify({r, clicks}));
""",
    )
    assert out["r"]["phase"] == "lunar pronta"
    assert out["clicks"] == [[3800, 2901]]


def test_on_the_way_the_target_changes_only_for_a_much_better_one(tmp_path: Path) -> None:
    # Andando, os custos mudam a cada passo: troca de alvo só por um 10 s melhor.
    out = _map(
        tmp_path,
        """
  own = {x: 3000, y: 3000, moving: true};
  window.__lvlMine.veins = new Map([
    vein(1, 'lunar', 4500, 3000),
    vein(2, 'lunar', 2600, 3000),
  ]);
  window.__lvlMine.step = {tgt: 1, lastTap: 0, lastColored: 0, log: []};
  const keep = await step(ARG);
  window.__lvlMine.step.lastTap = 0;
  window.__lvlMine.veins.set(3, vein(3, 'lunar', 3000, 3020)[1]);
  const swap = await step(ARG);
  console.log(JSON.stringify({keep, swap, clicks}));
""",
    )
    assert out["keep"]["phase"] == "lunar pronta"
    assert out["clicks"] == [[4500, 2970], [3000, 2990]]


def test_the_walk_counts_the_tunnels_of_the_map(tmp_path: Path) -> None:
    # 18/12, no vermelho: o herói atravessou a Praça por um túnel (portais em par).
    out = _map(
        tmp_path,
        """
  own = {x: 3700, y: 3200, moving: false};
  window.__lvlMine.tunnels = [{x: 3740, y: 3196, index: 1, pair: 0},
    {x: 1496, y: 1142, index: 0, pair: 1}];
  window.__lvlMine.veins = new Map([
    vein(0, 'rubra', 1600, 1200),
    vein(1, 'lunar', 3700, 4600),
  ]);
  const r = await step(ARG);
  console.log(JSON.stringify({r, clicks}));
""",
    )
    # A rubra a ~3.000 em linha reta fica a ~400 pelo túnel: antes do lunar a 1.400.
    assert out["r"]["phase"] == "rubra pronta"
    assert out["clicks"] == [[1600, 1170]]


def test_the_page_loop_plays_only_while_the_routine_steps(tmp_path: Path) -> None:
    # O laço fica na página depois da viagem: sem o passo da rotina há 5 s, não toca nada (o dono
    # minerando na mão joga os dele).
    source = (
        _HOOKED.replace("__HOOK__", mine_ui.HOOK_JS)
        + """
(async () => {
  await hook({reset: 'trip'});
  window.__lvlMine.stepAt = Date.now() - 6000;
  mine.crack = {id: 1, vein: 7, dx: 10, dy: -50, until: 1920, ms: 920};
  now = 1600; tick();
  const idle = strikes.length;
  window.__lvlMine.stepAt = Date.now();
  tick();
  console.log(JSON.stringify({idle, played: strikes.length}));
})();
"""
    )
    assert _run(tmp_path, source) == {"idle": 0, "played": 1}


def test_a_newer_keeper_replaces_the_page_loop_and_listener(tmp_path: Path) -> None:
    source = (
        _HOOKED.replace("__HOOK__", mine_ui.HOOK_JS)
        + """
(async () => {
  const M = window.__lvlMine;
  let off = 0;
  M.net = net; M.off = () => { off += 1; }; M.strikeIv = 77;
  const cleared = [];
  globalThis.clearInterval = (id) => cleared.push(id);
  await hook({reset: 'trip'});
  const first = {off, cleared: cleared.slice(), pushed: typeof pushed};
  await hook({});
  console.log(JSON.stringify({first, again: {off, cleared}}));
})();
"""
    )
    out = _run(tmp_path, source)
    assert out["first"] == {"off": 1, "cleared": [77], "pushed": "function"}
    assert out["again"] == {"off": 1, "cleared": [77]}


def test_the_page_loop_drinks_a_life_potion_in_the_red_portal(tmp_path: Path) -> None:
    # Dono, 18/12: "no portal vermelho, tu precisa usar pot de vida quando estivermos com vida
    # baixa. baixou 70% da vida, pode potar". A de mana e a de sombra nunca; no azul, nada.
    source = (
        _HOOKED.replace("__HOOK__", mine_ui.HOOK_JS)
        + """
(async () => {
  const used = [];
  const btn = (name, extra) => ({getAttribute: (k) => (k === 'aria-label' ? name : null),
    classList: {contains: (c) => (extra || []).includes(c)}, click: () => used.push(name)});
  const bar = [btn('Poção de Mana Pequena'), btn('Poção de Sombra', ['slHudQuickBlocked']),
    btn('Poção Grande')];
  globalThis.document.querySelectorAll = (sel) => (sel === '.slHudQuickBtn' ? bar : []);
  await hook({reset: 'trip', potBelow: 0.7});
  hero = {hp: 71, maxHp: 100, dead: false};
  tick();
  const high = used.length;
  hero = {hp: 70, maxHp: 100, dead: false};
  tick(); tick();
  const once = used.slice();
  window.__lvlMine.lastPot = 0;
  const cls = globalThis.document.documentElement.classList;
  const blue = new Set(['slInMine', 'slMinePve']);
  globalThis.document.documentElement.classList = {contains: (c) => blue.has(c)};
  tick();
  globalThis.document.documentElement.classList = cls;
  console.log(JSON.stringify({high, once, blue: used.length, pots: window.__lvlMine.games.pots}));
})();
"""
    )
    out = _run(tmp_path, source)
    assert out == {"high": 0, "once": ["Poção Grande"], "blue": 1, "pots": 1}


# A Fornalha Viva (19/12), pelo laço que o BOSS_JS deixa na página: o estado da sala que o jogo
# entrega ao `world.mine.stamps` a cada quadro, o banner, as setas e o Rolamento (Espaço).
_BOSS = """
let now = 1000;
globalThis.performance = {now: () => now};
globalThis.window = globalThis;
const timers = [];
globalThis.setTimeout = (f) => { timers.push(f); return 0; };
let tick = null;
globalThis.setInterval = (f) => { tick = f; return 1; };
globalThis.clearInterval = () => {};
const keys = [];
globalThis.KeyboardEvent = class { constructor(type, o) { this.type = type; this.key = o.key; } };
window.dispatchEvent = (ev) => { keys.push(ev.type + ':' + ev.key); };
const held = () => {
  const down = new Set();
  for (const k of keys) {
    const [t, key] = [k.slice(0, k.indexOf(':')), k.slice(k.indexOf(':') + 1)];
    if (t === 'keydown') down.add(key); else down.delete(key);
  }
  return [...down].filter((k) => k !== ' ').sort();
};
class Mine { stamps(n) { this.drawn = n; } }
const mine = new Mine();
let hero = {x: 1000, y: 1000, hp: 100, maxHp: 100, dead: false};
let fornalha = {x: 1330, y: 1000};
const entries = new Map([[9, {get actor() { return hero; }}],
  [19, {get actor() { return fornalha; }}]]);
const world = {mine, entities: {own: 9, entries}};
window.__lvlMine = {game: {scene: {getScene: () => world}}, stepAt: Date.now(), bossOn: true};
const html = new Set(['slMine', 'slInMine']);
let banner = true, rollOff = false;
const clicks = [];
const bannerBtn = {getBoundingClientRect: () => ({width: banner ? 100 : 0}),
  click: () => clicks.push('banner')};
const rollBtn = {classList: {contains: (c) => c === 'slHudSkillOff' && rollOff}};
globalThis.document = {
  documentElement: {classList: {contains: (c) => html.has(c)}},
  dispatchEvent: () => {},
  querySelectorAll: (sel) => {
    if (sel === 'button.mnBoss') return [bannerBtn];
    throw new Error('seletor inesperado: ' + sel);
  },
  querySelector: (sel) => {
    if (sel === '.slHudRoll') return rollBtn;
    throw new Error('seletor inesperado: ' + sel);
  },
};
const room = {boss: 19, bossAwake: true, bossHp: 0.9, stamps: [], bags: new Map()};
// Um quadro do jogo (a sala chega ao `stamps` da mina) e um passo do laço.
const frame = () => { mine.stamps(room, null, now); tick(); };
const boss = () => (__BOSS__)();
"""


def _boss(tmp_path: Path, body: str) -> dict[str, Any]:
    source = _BOSS.replace("__BOSS__", mine_ui.BOSS_JS) + "\n(async () => {\n" + body + "\n})();\n"
    return _run(tmp_path, source)


def test_the_boss_loop_follows_the_banner_when_she_wakes(tmp_path: Path) -> None:
    out = _boss(
        tmp_path,
        """
  const r = await boss();
  tick();  // sem quadro ainda: nada
  const before = clicks.length;
  frame(); now += 40; frame();
  const F = window.__lvlMine.fight;
  console.log(JSON.stringify({r, before, clicks, held: held(), fight: F.fight,
    stats: F.stats, drawn: !!mine.drawn}));
""",
    )
    assert out["r"] == {"ok": True, "why": "posto"}
    assert out["before"] == 0 and out["clicks"] == ["banner"]
    # A ~330 dela, sem marca no chão: parado, atacando.
    assert out["held"] == [] and out["fight"] is True and out["stats"]["fights"] == 1
    # O jogo segue desenhando a sala.
    assert out["drawn"] is True


def test_the_boss_loop_keeps_the_game_drawing_with_stamps_on_the_instance(tmp_path: Path) -> None:
    # Um cliente com o `stamps` na própria instância (sem ele no protótipo): o desvio chama o da
    # instância; chamar o do protótipo quebraria o desenho de cada quadro do jogo.
    out = _boss(
        tmp_path,
        """
  delete Mine.prototype.stamps;
  mine.stamps = function (n) { this.drawn = n; };
  const r = await boss();
  frame(); now += 40; frame();
  const F = window.__lvlMine.fight;
  console.log(JSON.stringify({r, drawn: mine.drawn === room, fight: F.fight, clicks}));
""",
    )
    assert out == {"r": {"ok": True, "why": "posto"}, "drawn": True, "fight": True,
                   "clicks": ["banner"]}  # fmt: skip


def test_the_boss_loop_walks_out_of_the_fire_and_rolls_only_when_walking_is_too_slow(
    tmp_path: Path,
) -> None:
    out = _boss(
        tmp_path,
        """
  await boss();
  frame();
  // A bola de fogo (raio 150, ~1,05 s de aviso) em cima do herói: andando dá tempo.
  room.stamps = [{x: 1000, y: 1000, r: 150, at: now + 1050, warn: 1050, boss: 2}];
  now += 40; frame();
  const fire = held();
  const rolledFire = keys.includes('keydown: ');
  // Saiu da marca (e do fogo no chão): solta as setas e volta ao banner.
  hero = {...hero, x: 820, y: 1000};
  now += 40; frame();
  for (const f of timers.splice(0)) f();
  const after = held();
  const banners = clicks.length;
  // O golpe rápido (raio 110, ~0,65 s): andando não sai, o Rolamento já.
  room.stamps = [{x: 820, y: 1000, r: 110, at: now + 650, warn: 650, boss: 3}];
  now += 40; frame(); now += 50; frame();
  const F = window.__lvlMine.fight;
  console.log(JSON.stringify({fire, rolledFire, after, banners, quick: held(),
    rolled: keys.filter((k) => k === 'keydown: ').length, stats: F.stats}));
""",
    )
    # Para longe da marca e sem chegar mais perto dela (que está à direita).
    assert out["fire"] and "ArrowRight" not in out["fire"]
    assert out["rolledFire"] is False
    assert out["after"] == [] and out["banners"] == 2
    assert out["quick"] and out["rolled"] == 1
    assert out["stats"]["dodges"] == 1 and out["stats"]["rolls"] == 1


def test_the_boss_loop_backs_off_when_she_comes_close(tmp_path: Path) -> None:
    # A menos de ~170 ela bate na mão (sem marca): com ela a menos de 260, afasta até 340.
    out = _boss(
        tmp_path,
        """
  await boss();
  frame();
  fornalha = {x: 1200, y: 1000};
  now += 40; frame();
  const away = held();
  hero = {...hero, x: 900};  // a 300: ainda afastando
  now += 40; frame();
  const still = held();
  hero = {...hero, x: 850};  // a 350: chegou
  now += 40; frame();
  const F = window.__lvlMine.fight;
  console.log(JSON.stringify({away, still, done: held(), kites: F.stats.kites}));
""",
    )
    assert out["away"] and "ArrowRight" not in out["away"]
    assert out["still"] == out["away"]
    assert out["done"] == [] and out["kites"] == 1


def test_the_boss_loop_leaves_the_hero_alone_without_the_switch_or_the_routine(
    tmp_path: Path,
) -> None:
    out = _boss(
        tmp_path,
        """
  await boss();
  window.__lvlMine.bossOn = false;
  room.stamps = [{x: 1000, y: 1000, r: 110, at: now + 650, warn: 650, boss: 3}];
  frame(); now += 40; frame();
  const off = {clicks: clicks.length, keys: keys.length};
  // Com a chave, mas o passo parado há mais de 5 s (o dono jogando na mão): nada também.
  window.__lvlMine.bossOn = true;
  window.__lvlMine.stepAt = Date.now() - 6000;
  now += 40; frame();
  // No portal azul: nada.
  window.__lvlMine.stepAt = Date.now();
  html.add('slMinePve');
  now += 40; frame();
  console.log(JSON.stringify({off, clicks: clicks.length, keys: keys.length,
    fight: !!window.__lvlMine.fight.fight}));
""",
    )
    assert out["off"] == {"clicks": 0, "keys": 0}
    assert out["clicks"] == 0 and out["keys"] == 0 and out["fight"] is False


def test_when_she_falls_the_loop_walks_to_the_bags_with_rares_first(tmp_path: Path) -> None:
    out = _boss(
        tmp_path,
        """
  await boss();
  frame();
  // Ela caiu: `boss` vira 0 e os sacos aparecem no chão.
  room.boss = 0; room.bossAwake = false; room.bossHp = 0;
  room.bags = new Map([[1, {id: 1, x: 1040, y: 1000, qty: 739, rares: 0}],
    [2, {id: 2, x: 1000, y: 700, qty: 1690, rares: 3, rareId: 'pedra-rubra'}]]);
  now += 40; frame();
  const F = window.__lvlMine.fight;
  const first = held();
  const state = {kills: F.stats.kills, collecting: F.collecting, fight: F.fight};
  // Em cima do saco de rubra, ele some: conta; o outro a seguir.
  hero = {...hero, x: 1000, y: 720};
  now += 40; frame();
  room.bags.delete(2);
  now += 40; frame();
  const next = held();
  room.bags.clear();
  now += 40; frame();
  console.log(JSON.stringify({first, state, next, bags: F.stats.bags, collecting: F.collecting,
    done: held()}));
""",
    )
    assert out["state"] == {"kills": 1, "collecting": True, "fight": False}
    # O de rubra (acima) antes do de pedrinha (do lado).
    assert out["first"] == ["ArrowUp"]
    assert out["bags"] == 1 and "ArrowDown" in out["next"]
    assert out["collecting"] is False and out["done"] == []


def test_the_step_leaves_the_fight_to_the_page_loop(tmp_path: Path) -> None:
    out = _map(
        tmp_path,
        """
  window.__lvlMine.veins = new Map([vein(0, 'rubra', 4100, 3000)]);
  window.__lvlMine.fight = {fight: true, collecting: false, awake: true, hp: 0.4,
    stats: {fights: 1, kills: 0, dodges: 3}};
  const r = await step({...ARG, boss: true});
  const on = window.__lvlMine.bossOn;
  // Sem a chave, o passo segue com os veios (e o laço da página não age).
  window.__lvlMine.step.lastTap = 0;
  const r2 = await step(ARG);
  console.log(JSON.stringify({r, r2, on, off: window.__lvlMine.bossOn, clicks}));
""",
    )
    assert out["r"]["phase"] == "Fornalha: lutando"
    assert out["r"]["fight"]["fight"] is True and out["r"]["fight"]["stats"]["dodges"] == 3
    assert out["on"] is True and out["off"] is False
    assert out["r2"]["phase"] == "rubra pronta" and out["clicks"] == [[4100, 2970]]


# O "Sair" do HUD na mina (19/12, no jogo): o mesmo botão da caçada; a pergunta é "SAIR DA MINA ·
# Sair agora perde o resto do bilhete. ..." [Cancelar] [Sair da mina].
_HUD = (
    _EL
    + """
const st = {inMine: true, modal: false};
const leave = tagged('button', 'slHudQbLeave', 'Sair',
  {onclick: () => { log.push('sair'); st.modal = true; }});
const cancel = tagged('button', '', 'Cancelar',
  {onclick: () => { log.push('cancelar'); st.modal = false; }});
const ok = tagged('button', '', 'SAIR DA MINA',
  {onclick: () => { log.push('sair-da-mina'); st.modal = false; st.inMine = false; }});
const ask = tagged('div', 'slModal', 'SAIR DA MINA\\nSair agora perde o resto do bilhete. A bag '
  + 'vai para a mochila.', {kids: [cancel, ok]});
globalThis.document = {
  documentElement: {classList: {contains: (c) => c === 'slInMine' && st.inMine}},
  querySelectorAll: (sel) => {
    if (sel === '.slHudQbLeave') return [leave];
    if (sel === '.slModal') return st.modal ? [ask] : [];
    throw new Error('seletor inesperado: ' + sel);
  },
};
globalThis.setTimeout = (f) => { f(); return 0; };
"""
)


def _hud(tmp_path: Path, setup: str, script: str) -> dict[str, Any]:
    return _run(tmp_path, _HUD + setup + f"\n({script})()"
                ".then((r) => console.log(JSON.stringify({r, log, st})));\n")  # fmt: skip


def test_the_hunt_leave_never_leaves_the_mine(tmp_path: Path) -> None:
    # Dono, 19/12: "O keeper nunca sai de uma mineração".
    out = _hud(tmp_path, "", dungeon_ui.LEAVE_JS)
    assert out["r"] == {"ok": False, "why": "na_mina"} and out["log"] == []
    # A classe da mina sumida por um instante (a reconexão): a pergunta do jogo ainda diz.
    out = _hud(tmp_path, "st.inMine = false;", dungeon_ui.LEAVE_JS)
    assert out["r"] == {"ok": False, "why": "na_mina"}
    assert out["log"] == ["sair", "cancelar"] and out["st"]["modal"] is False


def test_the_mine_is_left_only_by_its_own_script(tmp_path: Path) -> None:
    out = _hud(tmp_path, "", mine_ui.LEAVE_MINE_JS)
    assert out["r"] == {"ok": True, "why": "saiu"}
    assert out["log"] == ["sair", "sair-da-mina"] and out["st"]["inMine"] is False
    out = _hud(tmp_path, "st.inMine = false;", mine_ui.LEAVE_MINE_JS)
    assert out["r"]["why"] == "fora_da_mina" and out["log"] == []


def test_time_left_reads_the_plate_and_the_portal() -> None:
    assert mine_ui.time_left("Tempo 22:28 | Bag 14/23 | AUTO Ligado") == 22 * 60 + 28
    assert mine_ui.time_left("Tempo 1:58:10 | Bag 3/42") == 3600 + 58 * 60 + 10
    assert mine_ui.time_left("Bilhete em uso: 1:10:00 Sua conexão caiu: volte em até 4:59") == 4200
    assert mine_ui.time_left("Bag 14/23 | 0:21") is None
    assert mine_ui.time_left("") is None
