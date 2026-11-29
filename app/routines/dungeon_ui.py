"""A tela das masmorras pelo DOM: funções JS de uma execução (nada fica injetado), cliques
sintéticos (`isTrusted=false`). Portado do `dg.js` da trade 1 (24 a 29/11: 85/85 Matriarca
Tumular e 20/20 Matriarca Naga sem perder chave).

Seletores: painel `.slWin.slPanel-hunts` (dock AVENTURA → Caçadas), aba `MASMORRAS`, nós
`button.slDgNode` ("chaves | Nv X | Nome"), lado `.slAtlasSide` com `.slNumMax` (lutas seguidas),
`.slNumInput` e `.slAtlasEnter`; HUD `.slHudCounts` ("Chefe automático · luta 1 de 20", "Voltando",
"Portal Vermelho", "Auto-masmorra · corrida 4"); sair `.slHudQbLeave` + modal "Sair da caçada";
recompensas `.slHudPopup` com FECHAR.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from app.market.ui import BENIGN_MODALS, Page

STATE_JS = """({benign}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const benignRe = new RegExp(benign);
  const hudEl = document.querySelector('.slHudCounts');
  return {
    afk: [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
      || [...document.querySelectorAll('.slModal')]
        .some((m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText)),
    modals: [...document.querySelectorAll('.slModal')]
      .filter((m) => vis(m) && !benignRe.test(m.innerText) && !/Sair da caçada/i.test(m.innerText))
      .map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' ')),
    hud: hudEl ? hudEl.innerText.replace(/\\n/g, ' | ') : '',
    inDg: [...document.querySelectorAll('.slHudQbLeave')].some(vis),
  };
}"""

OPEN_DUNGEONS_JS = """async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const panel = () => document.querySelector('.slWin.slPanel-hunts');
  let w = panel();
  if (!w) {
    const dock = [...document.querySelectorAll('button.slHudDockBtn')]
      .find((b) => b.dataset.cat === 'adventure');
    if (!dock) return {ok: false, why: 'sem_dock'};
    dock.click();
    await sl(600);
    const item = [...document.querySelectorAll('button.slHudDrawerItem')]
      .filter(vis).find((b) => /^Caçadas/i.test((b.innerText || '').trim()));
    if (!item) return {ok: false, why: 'sem_cacadas'};
    item.click();
    for (let i = 0; i < 30 && !(w = panel()); i += 1) await sl(250);
    if (!w) return {ok: false, why: 'sem_painel'};
    await sl(600);
  }
  const tab = [...w.querySelectorAll('.slTab,button,[role=tab]')]
    .find((b) => (b.innerText || '').trim() === 'MASMORRAS');
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  let nodes = [];
  for (let i = 0; i < 20 && !nodes.length; i += 1) {
    await sl(300);
    nodes = [...w.querySelectorAll('button.slDgNode')];
  }
  const out = nodes.map((b) => {
    const p = (b.innerText || '').split('\\n').map((s) => s.trim()).filter(Boolean);
    return {keys: parseInt((p[0] || '0').replace(/\\./g, ''), 10) || 0, level: p[1] || '', name: p[2] || ''};
  });
  return {ok: true, nodes: out};
}"""

ENTER_JS = """async ({name, benign}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const w = document.querySelector('.slWin.slPanel-hunts');
  if (!w) return {ok: false, why: 'sem_painel'};
  const node = [...w.querySelectorAll('button.slDgNode')]
    .find((b) => (b.innerText || '').split('\\n').map((s) => s.trim()).includes(name));
  if (!node) return {ok: false, why: 'sem_no'};
  node.click();
  await sl(900);
  const side = w.querySelector('.slAtlasSide');
  if (!side) return {ok: false, why: 'sem_lado'};
  const text = side.innerText || '';
  const group = /MASMORRA EM GRUPO/i.test(text);
  const max = side.querySelector('.slNumMax');
  if (max) { max.click(); await sl(400); }
  const input = side.querySelector('.slNumInput');
  const n = input ? input.value : '';
  const enter = side.querySelector('.slAtlasEnter');
  if (!enter) return {ok: false, why: 'sem_entrar'};
  if (enter.disabled) return {ok: false, why: 'entrar_desligado', detail: [enter.innerText.trim()]};
  const label = enter.innerText.trim();
  enter.click();
  await sl(1200);
  const benignRe = new RegExp(benign);
  const modals = [...document.querySelectorAll('.slModal')]
    .filter((m) => vis(m) && !benignRe.test(m.innerText))
    .map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' '));
  return {ok: true, why: group ? 'grupo' : 'chefe', detail: [label, n, ...modals]};
}"""

CLOSE_PANEL_JS = """async () => {
  const w = document.querySelector('.slWin.slPanel-hunts');
  if (w) { const x = w.querySelector('.slWinClose'); if (x) x.click(); }
  return {ok: true};
}"""

LEAVE_JS = """async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const btn = [...document.querySelectorAll('.slHudQbLeave')].find(vis);
  if (!btn) return {ok: false, why: 'sem_sair'};
  btn.click();
  let confirm = null;
  for (let k = 0; k < 12 && !confirm; k += 1) {
    await sl(300);
    const md = [...document.querySelectorAll('.slModal')].filter((m) => vis(m) && /Sair da caçada/i.test(m.innerText));
    confirm = md.length && [...md[md.length - 1].querySelectorAll('button')]
      .find((x) => /Sair da caçada/i.test(x.innerText.trim()));
  }
  if (!confirm) return {ok: false, why: 'sem_confirmacao'};
  confirm.click();
  await sl(1500);
  return {ok: true};
}"""

POPUPS_JS = """async (waitMs) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const t0 = Date.now();
  const texts = [];
  while (Date.now() - t0 < waitMs) {
    const pops = [...document.querySelectorAll('.slHudPopup,.slHudPopupWin')].filter(vis);
    for (const p of pops) {
      texts.push((p.innerText || '').replace(/\\n/g, ' | ').slice(0, 300));
      const b = [...p.querySelectorAll('button')].find((x) => /FECHAR/i.test(x.innerText));
      if (b) { b.click(); await sl(400); }
    }
    if (pops.length) break;
    await sl(300);
  }
  return {ok: true, detail: texts};
}"""


@dataclass(frozen=True, slots=True)
class Node:
    name: str
    keys: int
    level: str


@dataclass(frozen=True, slots=True)
class HudState:
    afk: bool = False
    modals: tuple[str, ...] = ()
    hud: str = ""
    in_dungeon: bool = False


@dataclass(frozen=True, slots=True)
class Result:
    ok: bool
    why: str = ""
    detail: tuple[str, ...] = field(default_factory=tuple)


def _result(raw: Any) -> Result:
    if not isinstance(raw, dict):
        return Result(False, "resposta_invalida")
    detail = raw.get("detail")
    items = tuple(str(d) for d in detail) if isinstance(detail, list) else ()
    return Result(bool(raw.get("ok")), str(raw.get("why") or ""), items)


class DungeonUI:
    def __init__(self, page: Page) -> None:
        self._page = page

    async def state(self) -> HudState:
        raw = await self._page.evaluate(STATE_JS, {"benign": BENIGN_MODALS})
        if not isinstance(raw, dict):
            return HudState()
        return HudState(
            afk=bool(raw.get("afk")),
            modals=tuple(str(m) for m in raw.get("modals") or ()),
            hud=str(raw.get("hud") or ""),
            in_dungeon=bool(raw.get("inDg")),
        )

    async def open_dungeons(self) -> tuple[Result, list[Node]]:
        raw = await self._page.evaluate(OPEN_DUNGEONS_JS)
        result = _result(raw)
        nodes: list[Node] = []
        if result.ok and isinstance(raw, dict):
            for item in raw.get("nodes") or []:
                if isinstance(item, dict) and item.get("name"):
                    keys = item.get("keys")
                    nodes.append(
                        Node(str(item["name"]), keys if isinstance(keys, int) else 0,
                             str(item.get("level") or ""))
                    )  # fmt: skip
        return result, nodes

    async def enter(self, name: str) -> Result:
        return _result(await self._page.evaluate(ENTER_JS, {"name": name, "benign": BENIGN_MODALS}))

    async def close_panel(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_PANEL_JS))

    async def leave(self) -> Result:
        return _result(await self._page.evaluate(LEAVE_JS))

    async def close_popups(self, wait_ms: int = 2500) -> Result:
        return _result(await self._page.evaluate(POPUPS_JS, wait_ms))
