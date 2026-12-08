"""A tela das masmorras pelo DOM: funções JS de uma execução (nada fica injetado), cliques
sintéticos (`isTrusted=false`). Portado do `dg.js` da trade 1 (24 a 29/11: 85/85 Matriarca
Tumular e 20/20 Matriarca Naga sem perder chave).

Seletores: painel `.slWin.slPanel-hunts` (dock AVENTURA → Caçadas), aba `MASMORRAS`, nós
`button.slDgNode` ("chaves | Nv X | Nome"), lado `.slAtlasSide` com `.slNumMax` (lutas seguidas),
`.slNumInput` e `.slAtlasEnter`; HUD `.slHudCounts` ("Chefe automático · luta 1 de 20", "Voltando",
"Portal Vermelho", "Auto-masmorra · corrida 4"); sair `.slHudQbLeave` + modal "Sair da caçada";
recompensas `.slHudPopup` com FECHAR.

Abas do painel (`button.slTab[data-tab]`, vistas na tela em 03/12): `hunts`, `dungeons`, `rift` e
`dimensional`; a aberta tem `.slTabOn` e o painel lembra a última. As Masmorras Dimensionais
(Nv 351+) usam os mesmos nós, o mesmo lado e o mesmo HUD das masmorras em grupo.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.market.modals import builtin_arg
from app.market.ui import BENIGN_MODALS, CLOSE_MODALS_JS, Page

STATE_JS = """({benign}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const shown = (sel) => [...document.querySelectorAll(sel)].some(vis);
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
    // Na mina (08/12) o "Sair" é o mesmo botão da caçada: lá ele sai da mina e perde o bilhete.
    inHunt: shown('.slHudQbLeave') && !document.documentElement.classList.contains('slInMine'),
    inMine: document.documentElement.classList.contains('slInMine'),
    inDg: shown('.slHudCountAuto'),
    // Luta do Coliseu (liga automática): o jogo marca o <html> com twBattle e esconde o HUD.
    arena: document.documentElement.classList.contains('twBattle'),
  };
}"""

# Painel das caçadas (o mesmo das masmorras) aberto na aba "Caçadas", a 1ª: o ícone dela é o portal
# comum (a de masmorras é o chefe; a da fenda, o portal vermelho). No atlas, cada caçada é um
# `button.slAtlasNode` com `data-op` (id) e `data-state` (live = onde o personagem está,
# available, locked); só aparecem as da dificuldade escolhida no trilho (`button.slAtlasRank`,
# `data-dif`). A faixa `.slAtlasLive` diz a dificuldade da caçada atual. Lido do bundle público
# (rift-*.js e app-core-*.js) em 29/11.
_OPEN_HUNTS = """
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
  let label = null;
  for (let i = 0; i < 20 && !label; i += 1) {
    label = [...w.querySelectorAll('.slHuntTabLabel')]
      .find((l) => ((l.querySelector('img') || {}).src || '').endsWith('/portal.png'));
    if (!label) await sl(300);
  }
  if (!label) return {ok: false, why: 'sem_aba_cacadas'};
  (label.closest('button,[role=tab],.slTab') || label).click();
  let rail = null;
  for (let i = 0; i < 20 && !rail; i += 1) {
    await sl(300);
    rail = w.querySelector('.slAtlasRail');
  }
  if (!rail) return {ok: false, why: 'sem_trilho'};
  const pickDif = async (dif) => {
    const b = [...w.querySelectorAll('button.slAtlasRank')].find((x) => x.dataset.dif === dif);
    if (!b) return false;
    if (b.getAttribute('aria-selected') !== 'true') { b.click(); await sl(700); }
    return true;
  };
  const node = (pred) => [...w.querySelectorAll('button.slAtlasNode')].find(pred);
"""

HUNT_SPOT_JS = (
    "async () => {"
    + _OPEN_HUNTS
    + """
  const live = [...w.querySelectorAll('.slAtlasLive')].find(vis);
  if (!live || !live.dataset.dif) return {ok: false, why: 'sem_cacada_atual'};
  const dif = live.dataset.dif;
  if (!(await pickDif(dif))) return {ok: false, why: 'sem_dificuldade'};
  const here = node((b) => b.dataset.state === 'live');
  if (!here || !here.dataset.op) return {ok: false, why: 'sem_no_atual'};
  return {ok: true, op: here.dataset.op, dif, name: here.getAttribute('aria-label') || ''};
}"""
)

RETURN_HUNT_JS = (
    "async ({op, dif}) => {"
    + _OPEN_HUNTS
    + """
  if (!(await pickDif(dif))) return {ok: false, why: 'sem_dificuldade'};
  const target = node((b) => b.dataset.op === op);
  if (!target) return {ok: false, why: 'sem_no'};
  if (target.dataset.state === 'live') return {ok: true, why: 'ja_esta'};
  if (target.dataset.state !== 'available') return {ok: false, why: 'estado_' + target.dataset.state};
  target.click();
  let enter = null;
  for (let i = 0; i < 12 && !enter; i += 1) {
    await sl(300);
    enter = [...w.querySelectorAll('.slAtlasEnter')].find((b) => vis(b) && b.dataset.op === op);
  }
  if (!enter) return {ok: false, why: 'sem_entrar'};
  if (enter.disabled) return {ok: false, why: 'entrar_desligado'};
  enter.click();
  await sl(1500);
  return {ok: true, why: 'entrou'};
}"""
)

TAB_DUNGEONS = "dungeons"
TAB_DIMENSIONAL = "dimensional"

# Abas e nós das masmorras, trecho comum: precisa de `sl` e do painel em `w`.
# - A aba vai pelo `data-tab`; a "MASMORRAS" antiga também pelo texto (antes de 03/12 era só ele).
# - O painel lembra a última aba: depois do clique espera a `.slTabOn` ser a pedida, senão os nós
#   lidos ainda são os da aba anterior.
# - Nó: "71 | Nv 351 | Cripta Sem Eco", e "AQUI | 68 | Nv 351 | Cripta Sem Eco" com o herói dentro
#   dela (03/12: lido por posição, o nome virava "Nv 351" e as chaves 0). O nome vem do
#   `aria-label`; as chaves são a parte só de dígitos; `data-state` é available, locked ou live.
_DG_TABS = """
  const tabOf = (id) => [...w.querySelectorAll('.slTab,button,[role=tab]')]
    .find((b) => (b.dataset && b.dataset.tab === id)
      || (id === 'dungeons' && /^masmorras$/i.test((b.innerText || '').trim())));
  const onTab = () => {
    const on = w.querySelector('.slTab.slTabOn');
    return on && on.dataset && on.dataset.tab ? on.dataset.tab : null;
  };
  const showTab = async (id, tries) => {
    let tab = null;
    for (let i = 0; i < tries && !tab; i += 1) {
      tab = tabOf(id);
      if (!tab && i + 1 < tries) await sl(300);
    }
    if (!tab) return false;
    if (onTab() !== id) tab.click();
    for (let i = 0; i < 20; i += 1) {
      await sl(300);
      const now = onTab();
      if (now === id || now === null) break;
    }
    return true;
  };
  const partsOf = (b) => (b.innerText || '').split('\\n').map((s) => s.trim()).filter(Boolean);
  const nameOf = (b) => {
    const p = partsOf(b);
    return (b.getAttribute('aria-label') || '').trim() || p[p.length - 1] || '';
  };
  const readNodes = (id) => [...w.querySelectorAll('button.slDgNode')].map((b) => {
    const p = partsOf(b);
    const count = p.find((x) => /^[\\d.]+$/.test(x)) || '0';
    return {
      keys: parseInt(count.replace(/\\./g, ''), 10) || 0,
      level: p.find((x) => /^Nv\\s/i.test(x)) || '',
      name: nameOf(b),
      tab: id,
      state: (b.dataset && b.dataset.state) || '',
    };
  });
"""

OPEN_DUNGEONS_JS = (
    """async () => {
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
"""
    + _DG_TABS
    + """
  // A janela nasce antes das abas: com a CPU no teto (30/11 06:49) os 600 ms não bastaram.
  if (!(await showTab('dungeons', 20))) return {ok: false, why: 'sem_aba'};
  for (let i = 0; i < 20 && !w.querySelector('button.slDgNode'); i += 1) await sl(300);
  const out = readNodes('dungeons');
  // Masmorras Dimensionais: aba própria, só para quem já a tem (Nv 351+). Sem a aba, ou se ela
  // não trocou (os nós lidos seriam os mesmos da aba anterior), ficam só as de cima.
  if (tabOf('dimensional') && (await showTab('dimensional', 1))) {
    for (let i = 0; i < 10 && !w.querySelector('button.slDgNode'); i += 1) await sl(300);
    const seen = new Set(out.map((n) => n.name));
    if (onTab() === 'dimensional') {
      out.push(...readNodes('dimensional').filter((n) => n.name && !seen.has(n.name)));
    }
  }
  return {ok: true, nodes: out};
}"""
)

ENTER_JS = (
    """async ({name, tab, benign}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const w = document.querySelector('.slWin.slPanel-hunts');
  if (!w) return {ok: false, why: 'sem_painel'};
"""
    + _DG_TABS
    + """
  if (tab && !(await showTab(tab, 10))) return {ok: false, why: 'sem_aba'};
  let node = null;
  for (let i = 0; i < 10 && !node; i += 1) {
    node = [...w.querySelectorAll('button.slDgNode')]
      .find((b) => nameOf(b) === name || partsOf(b).includes(name));
    if (!node) await sl(300);
  }
  if (!node) return {ok: false, why: 'sem_no'};
  node.click();
  await sl(900);
  const side = w.querySelector('.slAtlasSide');
  if (!side) return {ok: false, why: 'sem_lado'};
  const text = side.innerText || '';
  const group = /MASMORRA EM GRUPO/i.test(text);
  // Em grupo, o encadeamento é a chave "Auto-masmorra" da entrada (guardada no navegador). No
  // perfil do keeper ela vinha desligada: 29/11, uma corrida da Colmeia e volta à cidade com 36
  // chaves.
  let auto = null;
  if (group) {
    const sw = side.querySelector('.slDgSwitch input[type=checkbox]');
    if (sw && !sw.checked) { sw.click(); await sl(300); }
    auto = sw ? sw.checked : null;
  }
  const max = side.querySelector('.slNumMax');
  if (max) { max.click(); await sl(400); }
  const input = side.querySelector('.slNumInput');
  const n = input ? input.value : '';
  // Sempre sozinho (dono, 29/11: "é sempre sozinho, nunca em grupo"). Com o dono líder do grupo,
  // a masmorra em grupo mostra "Entrar com o grupo" em `.slAtlasEnter` e "Entrar sozinho" em
  // `.slDgSoloBtn`; sem liderar, `.slAtlasEnter` já é o sozinho (bundle público, panel-*.js).
  const enter = group
    ? (side.querySelector('.slDgSoloBtn') || side.querySelector('.slAtlasEnter'))
    : side.querySelector('.slAtlasEnter');
  if (!enter) return {ok: false, why: 'sem_entrar'};
  if (enter.disabled) return {ok: false, why: 'entrar_desligado', detail: [enter.innerText.trim()]};
  const label = enter.innerText.trim();
  enter.click();
  await sl(1200);
  const benignRe = new RegExp(benign);
  const modals = [...document.querySelectorAll('.slModal')]
    .filter((m) => vis(m) && !benignRe.test(m.innerText))
    .map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' '));
  return {ok: true, why: group ? 'grupo' : 'chefe', detail: [label, n, ...modals], auto};
}"""
)

# Botão do painel do grupo no HUD ("Ir para a caçada do grupo"), visto na tela em 29/11.
GROUP_HUNT_JS = """async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const b = [...document.querySelectorAll('button')].filter(vis)
    .find((x) => /^Ir para a caçada do grupo$/i.test((x.innerText || '').trim()));
  if (!b) return {ok: false, why: 'sem_botao_do_grupo'};
  b.click();
  await sl(1500);
  return {ok: true};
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
  // Caçada comum: "Sair da caçada". A Fenda e outras fora do atlas podem ter outro texto (ou
  // nenhuma confirmação): quem confere a saída é o HUD, depois.
  const okBtn = /^(Sair da caçada|Sair da fenda|Sair|Abandonar)$/i;
  let confirm = null;
  for (let k = 0; k < 12 && !confirm; k += 1) {
    await sl(300);
    const md = [...document.querySelectorAll('.slModal')].filter((m) => vis(m) && /Sair|Abandonar/i.test(m.innerText));
    confirm = md.length && [...md[md.length - 1].querySelectorAll('button')]
      .find((x) => okBtn.test(x.innerText.trim()));
  }
  if (!confirm) {
    const still = [...document.querySelectorAll('.slHudQbLeave')].find(vis);
    return still ? {ok: false, why: 'sem_confirmacao'} : {ok: true, why: 'sem_confirmacao'};
  }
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
    # Aba do painel de onde o nó veio e o `data-state` dele (available, locked, live).
    tab: str = TAB_DUNGEONS
    state: str = ""


@dataclass(frozen=True, slots=True)
class HudState:
    afk: bool = False
    modals: tuple[str, ...] = ()
    hud: str = ""
    # Numa caçada qualquer (botão "Sair da caçada" no HUD). Masmorra é só com o contador do chefe
    # automático ou do auto-masmorra: o botão aparece também na caçada comum, e em 29/11 a rotina
    # tratou a caçada do dono em grupo como masmorra e tirou o personagem dela.
    in_hunt: bool = False
    in_dungeon: bool = False
    # Numa luta do Coliseu (`html.twBattle`): o HUD some, e a caçada segue rendendo por trás.
    in_arena: bool = False
    # Dentro da mina (`html.slInMine`, 08/12): não é caçada; a rotina de masmorras não mexe.
    in_mine: bool = False


@dataclass(frozen=True, slots=True)
class HuntSpot:
    """A caçada de onde o personagem saiu para as masmorras. `op` vazio: fora do atlas das caçadas
    (Fenda e afins); a volta é só pelo botão do grupo."""

    op: str
    dif: str
    name: str

    @property
    def where(self) -> str:
        return f"caçada {self.name}" if self.op else "caçada do grupo"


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
    def __init__(self, page: Page, rules: Callable[[], list[list[str]]] = builtin_arg) -> None:
        self._page = page
        self._rules = rules

    async def state(self) -> HudState:
        raw = await self._page.evaluate(STATE_JS, {"benign": BENIGN_MODALS})
        if not isinstance(raw, dict):
            return HudState()
        return HudState(
            afk=bool(raw.get("afk")),
            modals=tuple(str(m) for m in raw.get("modals") or ()),
            hud=str(raw.get("hud") or ""),
            in_hunt=bool(raw.get("inHunt")),
            in_dungeon=bool(raw.get("inDg")),
            in_arena=bool(raw.get("arena")),
            in_mine=bool(raw.get("inMine")),
        )

    async def close_modals(self, esc: bool = True) -> Result:
        """Fecha os modais com regra (os do código, como o "De volta do Coliseu", e os do cérebro)
        e, com `esc`, os sem regra pelo clique e Esc (02/12), menos o "Sair da caçada" do fluxo."""
        arg = {"known": self._rules(), "esc": esc, "benign": BENIGN_MODALS,
               "skip": "Sair da caçada"}  # fmt: skip
        return _result(await self._page.evaluate(CLOSE_MODALS_JS, arg))

    async def hunt_spot(self) -> tuple[Result, HuntSpot | None]:
        raw = await self._page.evaluate(HUNT_SPOT_JS)
        result = _result(raw)
        if not result.ok or not isinstance(raw, dict):
            return result, None
        op, dif = raw.get("op"), raw.get("dif")
        if not isinstance(op, str) or not op or not isinstance(dif, str) or not dif:
            return Result(False, "resposta_invalida"), None
        return result, HuntSpot(op, dif, str(raw.get("name") or op))

    async def group_hunt(self) -> Result:
        return _result(await self._page.evaluate(GROUP_HUNT_JS))

    async def return_to_hunt(self, spot: HuntSpot) -> Result:
        return _result(await self._page.evaluate(RETURN_HUNT_JS, {"op": spot.op, "dif": spot.dif}))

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
                             str(item.get("level") or ""),
                             str(item.get("tab") or TAB_DUNGEONS), str(item.get("state") or ""))
                    )  # fmt: skip
        return result, nodes

    async def enter(self, name: str, tab: str = TAB_DUNGEONS) -> Result:
        arg = {"name": name, "tab": tab, "benign": BENIGN_MODALS}
        return _result(await self._page.evaluate(ENTER_JS, arg))

    async def close_panel(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_PANEL_JS))

    async def leave(self) -> Result:
        return _result(await self._page.evaluate(LEAVE_JS))

    async def close_popups(self, wait_ms: int = 2500) -> Result:
        return _result(await self._page.evaluate(POPUPS_JS, wait_ms))
