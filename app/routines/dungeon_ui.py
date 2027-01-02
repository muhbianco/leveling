"""A tela das masmorras pelo DOM: funções JS de uma execução (nada fica injetado), cliques
sintéticos (`isTrusted=false`). Portado do `dg.js` da trade 1 (24 a 29/11: 85/85 Matriarca
Tumular e 20/20 Matriarca Naga sem perder chave).

Seletores: painel `.slWin.slPanel-hunts` (dock AVENTURA → Caçadas), aba `MASMORRAS`, nós
`button.slDgNode` ("chaves | Nv X | Nome"), lado `.slAtlasSide` com `.slNumMax` (lutas seguidas),
`.slNumInput` e `.slAtlasEnter`; HUD `.slHudCounts` ("Chefe automático · luta 1 de 20", "Voltando
para a cidade em 4 s", "Portal Vermelho", "Auto-masmorra · corrida 4") com o botão "Parar
automático" (`.slHudCountBtn`); sair `.slHudQbLeave` + modal "Sair da caçada"; recompensas
`.slHudPopup` com FECHAR.

"Pular o Portal Vermelho nas chaves" (30/12, dono: "o jogo tbm colocou uma toogle nativa para pular
os portais"): uma opção só, do personagem (`automation.skipKeyRedPortal`, guardada no servidor), com
dois botões: no Auto-Helper (Configurar → Farm) e no lado da masmorra de chave (`.slDgSwitch`, em
cima de "Entrar na masmorra"). O keeper usa o da masmorra, a tela em que ele já está.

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

# As duas janelas que o jogo abre sozinho, na hora dele: o resumo do bilhete da mina (`.mnSum`) e o
# "De volta do Coliseu" (`.lcBackModal`, o mesmo para os outros eventos). Chegam por aviso do servidor
# e o cliente ainda carrega o módulo da janela: podem abrir bem depois (02/01, vaga 3: o resumo quase
# 1 min depois do fim do bilhete, no meio da entrada do seguinte; o keeper leu como pergunta do portal
# e largou o bilhete e a volta). Nunca são pergunta: fecham pelo botão delas em qualquer momento e o
# script segue. Janela que não é uma das duas não é tocada, nem o aviso do bilhete guardado
# (`.mnSum.mnCut`). As casas do resumo fechado aqui vão para a rotina em `summary`.
# `fromDrawer` abre uma janela pela gaveta de AVENTURA. O botão da doca alterna (com a gaveta aberta,
# outro clique a fecha) e a gaveta se recolhe sozinha quando o HUD é refeito: só clica com ela fechada
# (`aria-expanded`) e tenta de novo por uns segundos.
_NOTICES = """
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const noticeEnd = (m) => {
    const c = m.classList;
    return c.contains('mnCut') ? null : c.contains('mnSum') ? /^fechar$/i
      : c.contains('lcBackModal') ? /^continuar$/i : null;
  };
  const summary = [];
  const handled = new Set();
  const closeNotices = async () => {
    for (let k = 0; k < 6; k += 1) {
      const m = [...document.querySelectorAll('.slModal')]
        .find((x) => vis(x) && noticeEnd(x) && !handled.has(x));
      if (!m) return;
      handled.add(m);
      const b = [...m.querySelectorAll('button')]
        .find((x) => noticeEnd(m).test((x.innerText || '').trim()));
      if (!b) continue;
      if (m.classList.contains('mnSum')) {
        summary.push(...[...m.querySelectorAll('.mnSumTile')]
          .map((t) => (t.innerText || '').replace(/\\n+/g, ' | ')));
      }
      b.click();
      await sl(400);
    }
  };
  const fromDrawer = async (panel, label, missing) => {
    const t0 = Date.now();
    let why = 'sem_dock';
    for (let k = 0; k < 5 && Date.now() - t0 < 6000; k += 1) {
      if (k) await sl(500);
      await closeNotices();
      if (panel()) return '';
      const dock = [...document.querySelectorAll('button.slHudDockBtn')]
        .find((b) => b.dataset.cat === 'adventure');
      if (!dock) continue;
      why = missing;
      if (dock.getAttribute('aria-expanded') !== 'true') dock.click();
      await sl(600);
      await closeNotices();
      const item = [...document.querySelectorAll('button.slHudDrawerItem')]
        .filter(vis).find((b) => label.test((b.innerText || '').trim()));
      if (!item) continue;
      item.click();
      for (let i = 0; i < 30 && !panel(); i += 1) await sl(250);
      if (!panel()) return 'sem_painel';
      await sl(600);
      return '';
    }
    return why;
  };
"""


def with_notices(params: str, body: str) -> str:
    """Um script de página que fecha as janelas do jogo (`_NOTICES`) no começo, no fim e onde o
    `body` chamar `closeNotices`, e devolve em `summary` o resumo da mina que fechou."""
    return (
        f"async ({params}) => {{{_NOTICES}  const run = async () => {{{body}\n  }};\n"
        "  await closeNotices();\n  const r = await run();\n  await closeNotices();\n"
        "  return summary.length ? {...r, summary} : r;\n}"
    )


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

# Painel das caçadas (o mesmo das masmorras) com o atlas de uma aba: `hunts` ("Caçadas", a 1ª) ou
# `rift` (a Fenda). As duas montam o mesmo atlas (`X` do rift-*.js; a Fenda com as dificuldades
# dela). No atlas, cada caçada é um `button.slAtlasNode` com `data-op` (id) e `data-state` (live =
# onde o personagem está, available, locked); só aparecem as da dificuldade escolhida no trilho
# (`button.slAtlasRank`, `data-dif`). A faixa `.slAtlasLive` diz a dificuldade da caçada atual e o
# lado tem o `.slAtlasEnter` (`data-op`) da escolhida. O painel só põe no DOM a aba aberta
# (`button.slTab[data-tab]`, a aberta com `.slTabOn`). Lido do bundle público (rift-*.js,
# panel-*.js e app-core-*.js) em 29/11 e 17/12.
_OPEN_HUNTS = """
  const panel = () => document.querySelector('.slWin.slPanel-hunts');
  if (!panel()) {
    const why = await fromDrawer(panel, /^Caçadas/i, 'sem_cacadas');
    if (why) return {ok: false, why};
  }
  const w = panel();
  const tabOf = (id) => [...w.querySelectorAll('.slTab,button,[role=tab]')]
    .find((b) => b.dataset && b.dataset.tab === id);
  const onTab = () => {
    const on = w.querySelector('.slTab.slTabOn');
    return on && on.dataset && on.dataset.tab ? on.dataset.tab : null;
  };
  // Abre a aba e espera o trilho do atlas dela. A Fenda ainda fechada para o herói (ou o cliente
  // sem a aba) não tem atlas: false.
  const openAtlas = async (id) => {
    let tab = null;
    for (let i = 0; i < 10 && !tab; i += 1) {
      tab = tabOf(id);
      if (!tab) await sl(300);
    }
    if (!tab) return false;
    if (onTab() !== id) tab.click();
    for (let i = 0; i < 20; i += 1) {
      if (onTab() === id && w.querySelector('.slAtlasRail')) return true;
      await sl(300);
    }
    return false;
  };
  const node = (pred) => [...w.querySelectorAll('button.slAtlasNode')].find(pred);
  // Nos Domínios a dificuldade é uma só ("soberano") e o trilho são faixas de nível (`data-band`:
  // 601, 701...): passa por elas, a aberta primeiro, até a que tem o nó `want`.
  const pickDif = async (dif, want) => {
    const same = () => [...w.querySelectorAll('button.slAtlasRank')].filter((x) => x.dataset.dif === dif);
    const isOn = (b) => b.getAttribute('aria-selected') === 'true';
    const bands = same().sort((a, b) => isOn(b) - isOn(a)).map((b) => b.dataset.band);
    for (const band of bands) {
      const b = same().find((x) => x.dataset.band === band);
      if (b && !isOn(b)) { b.click(); await sl(700); }
      if (bands.length === 1 || node(want)) return true;
    }
    return false;
  };
"""

HUNT_SPOT_JS = with_notices(
    "",
    _OPEN_HUNTS
    + """
  // A caçada comum primeiro; senão, a Fenda (17/12: o grupo caça lá, e o keeper só olhava a
  // aba Caçadas, então saía sem destino e, sem o botão do grupo, ficava na cidade); por fim, os
  // Domínios dos Soberanos (nível 601 em diante; 29/12, o mesmo caso).
  const isLive = (b) => b.dataset.state === 'live';
  let why = 'sem_cacada_atual';
  for (const tab of ['hunts', 'rift', 'dominions']) {
    if (!(await openAtlas(tab))) continue;
    // A faixa vazia (sem caçada nesta aba) fica sem `data-dif`.
    const live = [...w.querySelectorAll('.slAtlasLive')].find((e) => vis(e) && e.dataset.dif);
    if (!live) continue;
    const dif = live.dataset.dif;
    if (!(await pickDif(dif, isLive))) { why = 'sem_dificuldade'; continue; }
    const here = node(isLive);
    if (!here || !here.dataset.op) { why = 'sem_no_atual'; continue; }
    return {ok: true, op: here.dataset.op, dif, tab,
            name: here.getAttribute('aria-label') || ''};
  }
  return {ok: false, why};""",
)

# O herói na mina não volta para caçada nenhuma por aqui: entrar numa tiraria ele dela com o bilhete
# correndo (dono, 19/12: "O keeper nunca sai de uma mineração"). Um Entrar da mina que demorou pode
# pôr o herói lá no meio da volta: confere de novo antes de cada clique que o levaria.
_IN_MINE = """
  const inMine = () => document.documentElement.classList.contains('slInMine');
  if (inMine()) return {ok: false, why: 'na_mina'};
"""

RETURN_HUNT_JS = with_notices(
    "{op, dif, tab}",
    _IN_MINE
    + _OPEN_HUNTS
    + """
  if (!(await openAtlas(tab || 'hunts'))) return {ok: false, why: 'sem_atlas'};
  const isIt = (b) => b.dataset.op === op;
  if (!(await pickDif(dif, isIt))) return {ok: false, why: 'sem_dificuldade'};
  const target = node(isIt);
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
  if (inMine()) return {ok: false, why: 'na_mina'};
  enter.click();
  await sl(1500);
  return {ok: true, why: 'entrou'};""",
)

TAB_DUNGEONS = "dungeons"
TAB_DIMENSIONAL = "dimensional"
TAB_HUNTS = "hunts"
TAB_RIFT = "rift"
TAB_DOMINIONS = "dominions"
ATLAS_TABS = (TAB_HUNTS, TAB_RIFT, TAB_DOMINIONS)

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
  // O nível do herói no selo do HUD ("Nível 539", `.slHudSeal` sem o `mnSeal` da mineração; visto
  // na tela em 20/12): a margem das Dimensionais. 0 = não lido.
  const seal = [...document.querySelectorAll('.slHudSeal')]
    .find((s) => !s.classList.contains('mnSeal') && /n[íi]vel/i.test(s.innerText || ''));
  const lv = seal ? parseInt(((seal.querySelector('.slHudSealV') || {}).innerText || '')
    .replace(/\\D/g, ''), 10) : NaN;
  return {ok: true, nodes: out, hero: Number.isFinite(lv) ? lv : 0};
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
  // Chefe de chave: com a opção ligada o portal nunca abre e a série emenda uma chave na outra. O
  // clique já grava no jogo. Sem o botão (cliente antigo), segue: o portal que abrir é pulado.
  let note = '';
  if (!group) {
    const skip = [...side.querySelectorAll('.slDgSwitch')]
      .find((x) => /Portal Vermelho/i.test(x.innerText || ''));
    const box = skip && skip.querySelector('input[type=checkbox]');
    if (box && !box.checked) {
      // Recusada pelo servidor, a opção continua marcada na tela: quem conta é o aviso vermelho.
      const old = new Set(document.querySelectorAll('.slToast-error'));
      box.click();
      await sl(600);
      const refused = [...document.querySelectorAll('.slToast-error')].some((t) => !old.has(t));
      note = box.checked && !refused ? 'pular_portal' : '';
    }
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
  // O jogo recusa por um aviso vermelho e deixa o painel aberto; aceita fechando o painel. 30/12: "Você
  // já tem uma tentativa de chefe em andamento.", repetido por 6 h sem o keeper ler.
  const errors = () => [...document.querySelectorAll('.slToast-error')];
  const before = new Set(errors());
  enter.click();
  // Um aviso vermelho de outra coisa pode cair no meio de uma entrada aceita: só é recusa com o
  // painel ainda aberto 1 s depois dele.
  let said = null, since = 0;
  for (let i = 0; i < 12 && (i < 5 || vis(w)) && !(said && i - since >= 4); i += 1) {
    await sl(250);
    if (!said) {
      said = errors().find((t) => !before.has(t)) || null;
      since = i;
    }
  }
  if (said && vis(w)) {
    const text = (said.innerText || '').replace(/\\s+/g, ' ').trim();
    return {ok: false, why: 'recusado', detail: [text.slice(0, 120)]};
  }
  const benignRe = new RegExp(benign);
  const modals = [...document.querySelectorAll('.slModal')]
    .filter((m) => vis(m) && !benignRe.test(m.innerText))
    .map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' '));
  return {ok: true, why: group ? 'grupo' : 'chefe', detail: [label, n, ...modals], auto, note};
}"""
)

# "Parar automático" do HUD: a luta em andamento segue até o fim e nenhuma outra começa. O mesmo
# botão para a série de chefe e para o auto-masmorra; sem pergunta (`stopBossAuto`, app-core).
STOP_AUTO_JS = """async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const find = () => [...document.querySelectorAll('.slHudCountAuto .slHudCountBtn')].find(vis);
  const b = find();
  if (!b) return {ok: false, why: 'sem_automatico'};
  b.click();
  for (let i = 0; i < 12; i += 1) {
    await sl(250);
    if (!find()) return {ok: true};
  }
  return {ok: false, why: 'automatico_ligado'};
}"""

# Botão do painel do grupo no HUD ("Ir para a caçada do grupo"), visto na tela em 29/11. No bundle
# (17/12) é o `.slPdmGo` do medidor de dano do grupo, e só aparece para quem NÃO é o líder, com o
# líder online caçando noutra instância: o líder nunca tem o botão. O medidor redesenha quando o
# grupo muda (o herói acabou de chegar na cidade): espera até 5 s antes de desistir.
GROUP_HUNT_JS = with_notices(
    "",
    _IN_MINE
    + """
  const find = () => [...document.querySelectorAll('button')].filter(vis)
    .find((x) => /^Ir para a caçada do grupo$/i.test((x.innerText || '').trim()));
  let b = find();
  for (let i = 0; i < 10 && !b; i += 1) {
    await sl(500);
    b = find();
  }
  if (!b) return {ok: false, why: 'sem_botao_do_grupo'};
  if (inMine()) return {ok: false, why: 'na_mina'};
  b.click();
  await sl(1500);
  return {ok: true};""",
)

CLOSE_PANEL_JS = """async () => {
  const w = document.querySelector('.slWin.slPanel-hunts');
  if (w) { const x = w.querySelector('.slWinClose'); if (x) x.click(); }
  return {ok: true};
}"""

LEAVE_JS = """async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  // Na mina o "Sair" do HUD é o mesmo e perde o resto do bilhete: este script nunca sai dela (dono,
  // 19/12: "O keeper nunca sai de uma mineração"). Com a classe da mina sumida por um instante (a
  // reconexão), a pergunta do jogo ainda diz: cancela.
  if (document.documentElement.classList.contains('slInMine')) return {ok: false, why: 'na_mina'};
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
    const last = md.length ? md[md.length - 1] : null;
    if (last && /bilhete|Sair da mina/i.test(last.innerText)) {
      const back = [...last.querySelectorAll('button')]
        .find((x) => /^(Cancelar|Voltar|N[ãa]o|Fechar)$/i.test(x.innerText.trim()));
      if (back) back.click();
      return {ok: false, why: 'na_mina'};
    }
    confirm = last && [...last.querySelectorAll('button')]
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

# As janelas do HUD vêm uma de cada vez, em fila (`w5`, main). A da morte ("Seu caçador morreu") só tem
# "Entendi" e escondia o resultado da série atrás dela (30/12). A que não se fecha por aqui (o
# presente) fica, e o que estiver atrás dela não é lido.
POPUPS_JS = """async (waitMs) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const t0 = Date.now();
  const texts = [];
  while (Date.now() - t0 < waitMs) {
    const pops = [...document.querySelectorAll('.slHudPopup,.slHudPopupWin')].filter(vis);
    if (!pops.length && texts.length) break;
    let closed = false;
    for (const p of pops) {
      const text = (p.innerText || '').replace(/\\n/g, ' | ').slice(0, 300);
      if (!texts.includes(text)) texts.push(text);
      const b = [...p.querySelectorAll('button')].find((x) => /FECHAR|^\\s*ENTENDI\\s*$/i.test(x.innerText));
      if (b) { b.click(); closed = true; await sl(400); }
    }
    if (pops.length && !closed) break;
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
    # O nível do herói na mesma leitura (20/12; 0 = não lido): a margem das Dimensionais.
    hero: int = 0

    @property
    def entry(self) -> int:
        """O nível de entrada ("Nv 505" → 505; 0 sem número)."""
        digits = "".join(ch for ch in self.level if ch.isdigit())
        return int(digits) if digits else 0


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


HUNT_NAMES = {TAB_RIFT: "Fenda", TAB_DOMINIONS: "caçada dos Domínios"}


@dataclass(frozen=True, slots=True)
class HuntSpot:
    """A caçada de onde o personagem saiu (masmorras, mina) e a aba do atlas dela: `hunts`, `rift`
    (a Fenda; os arquivos de antes de 17/12 não têm a aba e eram da `hunts`) ou `dominions` (os
    Domínios dos Soberanos). `op` vazio: fora dos atlas; a volta é só pelo botão do grupo."""

    op: str
    dif: str
    name: str
    tab: str = TAB_HUNTS

    @property
    def where(self) -> str:
        if not self.op:
            return "caçada do grupo"
        return f"{HUNT_NAMES.get(self.tab, 'caçada')} {self.name}"


def spot_tab(raw: object) -> str:
    """A aba de um destino lido (do jogo ou de arquivo): fora delas, a de sempre."""
    return raw if isinstance(raw, str) and raw in ATLAS_TABS else TAB_HUNTS


@dataclass(frozen=True, slots=True)
class Result:
    ok: bool
    why: str = ""
    detail: tuple[str, ...] = field(default_factory=tuple)
    # O que o passo mudou no jogo além do pedido (`pular_portal` = ligou a opção de pular o portal).
    note: str = ""
    # O resumo de um bilhete da mina que estava na tela e este passo fechou (`_NOTICES`), por casa.
    summary: tuple[str, ...] = field(default_factory=tuple)


def _result(raw: Any) -> Result:
    if not isinstance(raw, dict):
        return Result(False, "resposta_invalida")
    detail = raw.get("detail")
    items = tuple(str(d) for d in detail) if isinstance(detail, list) else ()
    summary = raw.get("summary")
    tiles = tuple(str(t) for t in summary) if isinstance(summary, list) else ()
    return Result(bool(raw.get("ok")), str(raw.get("why") or ""), items,
                  str(raw.get("note") or ""), tiles)  # fmt: skip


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
        return result, HuntSpot(op, dif, str(raw.get("name") or op), spot_tab(raw.get("tab")))

    async def group_hunt(self) -> Result:
        return _result(await self._page.evaluate(GROUP_HUNT_JS))

    async def return_to_hunt(self, spot: HuntSpot) -> Result:
        arg = {"op": spot.op, "dif": spot.dif, "tab": spot.tab}
        return _result(await self._page.evaluate(RETURN_HUNT_JS, arg))

    async def open_dungeons(self) -> tuple[Result, list[Node]]:
        raw = await self._page.evaluate(OPEN_DUNGEONS_JS)
        result = _result(raw)
        nodes: list[Node] = []
        if result.ok and isinstance(raw, dict):
            hero = raw.get("hero")
            hero = hero if isinstance(hero, int) and not isinstance(hero, bool) else 0
            for item in raw.get("nodes") or []:
                if isinstance(item, dict) and item.get("name"):
                    keys = item.get("keys")
                    nodes.append(
                        Node(str(item["name"]), keys if isinstance(keys, int) else 0,
                             str(item.get("level") or ""),
                             str(item.get("tab") or TAB_DUNGEONS), str(item.get("state") or ""),
                             hero)
                    )  # fmt: skip
        return result, nodes

    async def enter(self, name: str, tab: str = TAB_DUNGEONS) -> Result:
        arg = {"name": name, "tab": tab, "benign": BENIGN_MODALS}
        return _result(await self._page.evaluate(ENTER_JS, arg))

    async def stop_auto(self) -> Result:
        return _result(await self._page.evaluate(STOP_AUTO_JS))

    async def close_panel(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_PANEL_JS))

    async def leave(self) -> Result:
        return _result(await self._page.evaluate(LEAVE_JS))

    async def close_popups(self, wait_ms: int = 2500) -> Result:
        return _result(await self._page.evaluate(POPUPS_JS, wait_ms))
