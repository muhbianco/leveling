"""Um DOM de mentira para rodar no node os trechos de JS que o keeper executa na tela do jogo.

`el('div.classe', ...filhos)` monta a árvore, `btn('.classe', 'Rótulo', aoClicar)` um botão, e cada
teste desenha só o pedaço da tela que o script lê, com as classes do cliente do jogo. O relógio é
virtual: `setTimeout` pula direto para a próxima hora marcada, então esperar 10 s não custa nada.
A prova com o cliente de verdade é feita à parte, fora do repositório (docs/mercado/plano.md)."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

NODE = shutil.which("node")
# A hora em que o relógio virtual começa (epoch em ms) e um prazo longe.
START_MS = 1_000_000_000_000
FAR_MS = START_MS + 3_600_000

MINI_DOM = r"""
const timers = [];
let clock = 1000000000000, seq = 0, running = false;
Date.now = () => clock;
const step = () => {
  timers.sort((a, b) => a[0] - b[0] || a[1] - b[1]);
  const next = timers.shift();
  if (!next) { running = false; return; }
  clock = Math.max(clock, next[0]);
  next[2]();
  setImmediate(step);
};
globalThis.setTimeout = (f, ms = 0) => {
  timers.push([clock + ms, seq += 1, f]);
  if (!running) { running = true; setImmediate(step); }
  return seq;
};
class El {
  constructor(tag, cls, kids = [], more = {}) {
    Object.assign(this, {tag, kids: [], parent: null, disabled: false, hidden: false,
      dataset: {}, attrs: {}, title: '', style: {}});
    this.set = new Set(cls.split(' ').filter(Boolean));
    this.classList = {contains: (c) => this.set.has(c)};
    Object.assign(this, more);
    this.append(...kids);
  }
  append(...kids) {
    for (const x of kids) { if (x instanceof El) x.parent = this; this.kids.push(x); }
  }
  replace(...kids) { this.kids = []; this.append(...kids); }
  remove() {
    if (this.parent) this.parent.kids = this.parent.kids.filter((x) => x !== this);
    this.parent = null;
  }
  get className() { return [...this.set].join(' '); }
  get textContent() {
    return this.kids.map((x) => (x instanceof El ? x.textContent : x)).join('');
  }
  // O CSS do jogo põe rótulos em maiúsculas, e o `innerText` já vem assim.
  get innerText() { return globalThis.asWritten ? this.textContent : this.textContent.toUpperCase(); }
  get isConnected() { return this === body || (!!this.parent && this.parent.isConnected); }
  get children() { return this.kids.filter((x) => x instanceof El); }
  get firstElementChild() { return this.children[0] || null; }
  get firstChild() {
    const x = this.kids[0];
    return x === undefined ? null : x instanceof El ? x : {textContent: x};
  }
  get all() { return this.children.flatMap((x) => [x, ...x.all]); }
  getAttribute(n) { return this.attrs[n] ?? null; }
  getBoundingClientRect() { return {width: this.isConnected ? 100 : 0}; }
  click() { if (!this.disabled && this.onclick) this.onclick(); }
  dispatchEvent(e) { const f = this['on' + e.type]; if (f) f.call(this, e); return true; }
  one(sel) {
    const nots = [...sel.matchAll(/:not\(([^)]*)\)/g)].map((m) => m[1]);
    const bare = sel.replace(/:not\([^)]*\)/g, '');
    const attrs = [...bare.matchAll(/\[([\w-]+)(?:(\^?=)"([^"]*)")?\]/g)];
    const [, tag, rest] = bare.replace(/\[[^\]]*\]/g, '').match(/^([a-z0-9]*)(.*)$/);
    const at = (n) => (n === 'hidden' ? (this.hidden ? '' : null)
      : n.startsWith('data-') ? this.dataset[n.slice(5)] ?? null : this.getAttribute(n));
    return (!tag || this.tag === tag) && !nots.some((x) => this.one(x))
      && attrs.every(([, n, op, v]) => {
        const x = at(n);
        return x !== null && (!op || (op === '=' ? x === v : x.startsWith(v)));
      })
      && [...rest.matchAll(/[.]([\w-]+)/g)].every((m) => this.set.has(m[1]));
  }
  matches(sel) {
    if (sel.includes(',')) return sel.split(',').some((x) => this.matches(x.trim()));
    const parts = sel.match(/(?:\[[^\]]*\]|[^\s[])+/g);
    if (!this.one(parts.pop())) return false;
    const direct = parts[parts.length - 1] === '>';
    if (direct) parts.pop();
    if (!parts.length) return true;
    for (let p = this.parent; p; p = direct ? null : p.parent) {
      if (p.matches(parts.join(' '))) return true;
    }
    return false;
  }
  closest(sel) { let e = this; while (e && !e.matches(sel)) e = e.parent; return e; }
  querySelectorAll(sel) { return this.all.filter((e) => e.matches(sel)); }
  querySelector(sel) { return this.querySelectorAll(sel)[0] || null; }
}
globalThis.HTMLInputElement = class extends El {
  get value() { return this.text || ''; }
  set value(v) { this.text = v; }
};
globalThis.Event = class { constructor(type) { this.type = type; } };
globalThis.PointerEvent = globalThis.Event;
globalThis.KeyboardEvent = class {
  constructor(type, init) { this.type = type; this.key = init.key; }
};
globalThis.MutationObserver = class {
  constructor(f) { this.f = f; }
  observe() { setTimeout(this.f, 5); }
  disconnect() {}
};
const el = (sel, ...kids) => {
  const [tag, ...cls] = sel.split('.');
  return new (tag === 'input' ? HTMLInputElement : El)(tag, cls.join(' '), kids);
};
const btn = (sel, label, then) => Object.assign(el('button' + sel, label), {onclick: then});
const br = (n) => String(n).replace(/\B(?=(\d{3})+$)/g, '.');
const dia = (n) => el('span.mkPreco', el('span.slMoney.slMoneyDia', br(n)));
const gold = (n) => el('span.mkPreco', el('span.slMoney.slMoneyGold', br(n)));
const log = [];
globalThis.body = el('body');
globalThis.document = body;
"""


def on_screen(
    tmp_path: Path, dom: str, script: str, arg: dict[str, object], more: str = "null"
) -> dict[str, Any]:
    """Roda `script` com `arg` sobre a tela `dom`. Devolve o que ele respondeu (`r`), o que foi
    clicado (`log`), quantos modais ficaram abertos (`open`) e o valor de `more` (`more`)."""
    assert NODE is not None
    source = tmp_path / "screen.js"
    source.write_text(
        MINI_DOM + dom + f"\n({script})({json.dumps({'until': FAR_MS, **arg})}).then((r) => "
        "console.log(JSON.stringify({r, log, open: body.querySelectorAll('.slModal').length, "
        f"more: {more}}})));\n",
        encoding="utf-8",
    )
    result = subprocess.run(  # noqa: S603 - node local, arquivo do próprio teste
        [str(NODE), str(source)], capture_output=True, text=True, timeout=60, encoding="utf-8"
    )
    assert result.returncode == 0, result.stderr[-1200:]
    out: dict[str, Any] = json.loads(result.stdout.strip().splitlines()[-1])
    return out
