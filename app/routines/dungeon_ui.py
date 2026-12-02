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
    inHunt: shown('.slHudQbLeave'),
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
  // A janela nasce antes das abas: com a CPU no teto (30/11 06:49) os 600 ms não bastaram.
  let tab = null;
  for (let i = 0; i < 20 && !tab; i += 1) {
    tab = [...w.querySelectorAll('.slTab,button,[role=tab]')]
      .find((b) => /^masmorras$/i.test((b.innerText || '').trim()));
    if (!tab) await sl(300);
  }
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
