"""A interface do Mercado pelo DOM: navegar, ler e agir (câmbio, Pedra e pedidos de chave). Cada passo é uma função JS autocontida
executada com `page.evaluate` (nada fica injetado na página) e usa `element.click()`: evento
sintético, `isTrusted=false`, que o jogo não conta como presença. Mouse e teclado do Playwright não
são usados.

Seletores lidos no laboratório de 29/11 (e na trade 1): dock `button.slHudDockBtn[data-cat]`,
gaveta `button.slHudDrawerItem`, janela `.slWin.slPanel-market`, abas `.slTab`, fechar
`.slWinClose`. Os dados vêm pelo protocolo (feed); a tela só dispara as consultas.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Protocol

from app.market.materials import diamond_net
from app.market.modals import ModalInfo, builtin_arg
from app.market.model import DIAMOND, GOLD

STEP_TIMEOUT_S = 30.0
# Prazo de cada passo na página. Com o container no teto de CPU (WebGL em software), um passo leva
# dezenas de segundos: em 29/11 o teto antigo de 30 s estourou 3 vezes na primeira meia hora ao
# vivo. O JS recebe o prazo (`until`, epoch em ms) e não faz clique irreversível depois dele. O
# Python só desiste depois do prazo mais a folga, então um clique atrasado nunca cai no meio do
# ciclo seguinte.
READ_BUDGET_S = 60.0
ACT_BUDGET_S = 75.0
GRACE_S = 20.0

# Modais que aparecem sozinhos e não pedem nada (vistos pela trade 1): não bloqueiam a leitura.
BENIGN_MODALS = r"CONVITE PARA A DUNGEON|LIVE DO LEVELING IDLE|CHAVE LIBERADA|TESTE DE PROMO|VÍDEO DO LEVELING IDLE"
# Janelas do jogo que o robô não usa e fecha (dono, 29/11: "pode fechar as janelas que aparecem e
# que não vai usar"): o progresso offline que abre a cada reconexão, popups de evento e os avisos
# acima. Fecha pelo ✕/"Fechar"/"Decidir depois" da própria janela; fechar o progresso offline não
# descarta o bônus (o jogo diz isso na janela).
POPUP_TITLES = r"ESTAVA FORA|EVENTO DE GUILDA|" + BENIGN_MODALS
# Janelas que o próprio jogo abre (o Jornal abre no login): podem ser fechadas. O painel Sombras
# ("Exército das Sombras") abre sozinho com as dicas do tutorial (`openPanel('shadows')` com a ficha
# junto, tutorial-*.js: hint_collection/potential/sealed/affinity/training, uma vez por personagem):
# em 01/12 17:37 BRT a ficha fechou pela regra e o painel parou o mercado até 19:16. Se o dono abrir
# o painel pela tela remota, ele fecha na olhada seguinte (dono, 01/12: "Sim, base 0").
SYSTEM_WINDOWS = ("slPanel-news", "slPanel-shadows")
# Janelas do próprio mercado: não contam como "janela do usuário".
MARKET_WINDOWS = ("slPanel-market", "slPanel-mail")
# Modais que o robô sabe fechar: as regras (app/market/modals.py) chegam como `known`, uma lista de
# [classe, rótulo, nome, título, lugar]. Casa pela classe própria do `.slModal` ou, sem ela, pelo
# título. Lugar "acoes": botão de `.slModalActions`; "fechar" (01/12): o ✕ do próprio modal, o
# `button.slFechar` (classe de fechar do jogo: ✕ das janelas, dos avisos de guilda e da ficha de
# sombra, que só chama o `close()` do modal) filho direto da caixa ou do cabeçalho dela, nunca
# dentro do corpo nem das ações. Trecho comum ao PREPARE_JS e ao CLOSE_MODALS_JS: precisa de `vis`,
# `sl` e `known` no escopo e deixa em `closedModals` um "fechou <nome>" por modal fechado
# (empilhados fecham um por rodada).
_CLOSE_KNOWN_MODALS = """
  const modalTitle = (m) => ((m.querySelector(':scope > .slModalTitle') || {}).textContent || '')
    .replace(/\\s+/g, ' ').trim();
  const inner = ['slModalBody', 'slModalActions', 'slModalScroll'];
  const ownClose = (m, b) => b.classList.contains('slFechar') && (b.parentElement === m
    || (!!b.parentElement && b.parentElement.parentElement === m
      && !inner.some((c) => b.parentElement.classList.contains(c))));
  // Regra pela classe vale só para o mesmo título quando ela guardou um (01/12: classe de modal
  // pode ser comum a vários avisos, e um "ok" aprendido num não pode confirmar outro).
  const ruleOf = (m) => known.find((k) => (k[0]
    ? m.classList.contains(k[0]) && (!k[3] || modalTitle(m) === k[3])
    : !!k[3] && modalTitle(m) === k[3]));
  const closedModals = [];
  for (let round = 0; round < 5; round += 1) {
    let hit = null;
    for (const m of [...document.querySelectorAll('.slModal')].filter(vis)) {
      const rule = ruleOf(m);
      if (!rule) continue;
      const candidates = rule[4] === 'fechar'
        ? [...m.querySelectorAll('button')].filter((b) => ownClose(m, b))
        : [...m.querySelectorAll(':scope > .slModalActions > button')];
      const btn = candidates.find((b) => vis(b) && !b.disabled
        && (b.innerText || '').replace(/\\s+/g, ' ').trim().toLowerCase() === rule[1]);
      if (btn) { hit = {btn, name: rule[2]}; break; }
    }
    if (!hit) break;
    hit.btn.click();
    closedModals.push('fechou ' + hit.name);
    await sl(400);
  }
"""

# Fecha pelo Esc do jogo (dono, 02/12: "pra fechar uma janela que o robô não quer usar, é só clicar
# nela e apertar esc. ter janela nova não deveria ser um problema"). Trecho comum; precisa de `vis` e
# `sl`. Testado ao vivo em 02/12 (Chrome do dono, eventos sintéticos como os do robô):
# - o pointerdown no título da janela dá o foco (`.slWinFocused`); mousedown e click não dão;
# - o keydown Escape no document fecha a janela em foco (no window também: o jogo ouve no window);
# - com modal aberto (ficha "Estatísticas", formulário "Novo pedido de compra"), o Esc fecha o modal
#   de cima e deixa a janela de baixo;
# - sem nada em foco, o Esc abre o "MENU DO CAÇADOR" (`.slGm`, "Esc fecha"): o segundo Esc fecha.
# O aviso de AFK nunca passa por aqui (quem chama sai antes).
_ESC_CLOSE = """
  const escKey = () => document.dispatchEvent(new KeyboardEvent('keydown',
    {key: 'Escape', code: 'Escape', keyCode: 27, which: 27, bubbles: true, cancelable: true}));
  const menuOpen = () => [...document.querySelectorAll('.slGm')].some((g) => !g.hidden && vis(g));
  const escClose = async (el) => {
    const open = () => el.isConnected !== false && vis(el);
    if (!open()) return true;
    if (/ainda está aí|ESTOU AQUI/i.test(el.innerText || '')) return false;
    const menuBefore = menuOpen();
    // Modal: na própria caixa (como no teste ao vivo); janela: no título (fora dos botões).
    const spot = el.classList.contains('slModal')
      ? el : (el.querySelector('.slWinTitle') || el.querySelector('.slWinBar') || el);
    spot.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true, cancelable: true, button: 0}));
    await sl(200);
    escKey();
    for (let i = 0; i < 20 && open(); i += 1) await sl(150);
    if (!menuBefore && menuOpen()) {
      escKey();
      await sl(400);
    }
    return !open();
  };
"""

CLOSE_MODALS_JS = (
    """async ({known, esc, benign, skip}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));"""
    + _CLOSE_KNOWN_MODALS
    + _ESC_CLOSE
    + """  // O que não tem regra fecha pelo Esc (02/12), de cima para baixo; o aviso de AFK, os modais
  // que não atrapalham (`benign`) e os do próprio fluxo (`skip`, "Sair da caçada") ficam.
  if (esc) {
    const benignRe = new RegExp(benign || '^$');
    const skipRe = new RegExp(skip || '^$');
    for (let round = 0; round < 5; round += 1) {
      const top = [...document.querySelectorAll('.slModal')].filter((m) => vis(m)
        && !benignRe.test(m.innerText) && !skipRe.test(m.innerText)).pop();
      if (!top || /ainda está aí|ESTOU AQUI/i.test(top.innerText || '')) break;
      const name = modalTitle(top) || (top.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 40);
      if (!(await escClose(top))) break;
      closedModals.push('fechou ' + name + ' (Esc)');
    }
  }
  return {ok: true, detail: closedModals};
}"""
)

PREPARE_JS = (
    """async ({benign, system, own, popups, known, esc}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const afk = [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
    || [...document.querySelectorAll('.slModal')].some(
      (m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText));
  if (afk) return {ok: false, why: 'afk'};"""
    + _CLOSE_KNOWN_MODALS
    + _ESC_CLOSE
    + """  // Fecha as janelas que o robô não usa: parte do título e sobe até achar o fechar DELA. Nunca
  // dentro das telas de bloqueio e login (.slScreen.slBlock/.slAuth, que o supervisor lê; a tela do
  // jogo também é .slScreen e tem os popups de evento dentro, 29/11) nem em pagar/comprar/abrir/
  // aceitar/confirmar.
  const guarded = '.slScreen.slBlock, .slScreen.slAuth';
  const popupRe = new RegExp(popups, 'i');
  // O selo "EVENTO DE GUILDA" usa espaço não separável (29/11): compara com os espaços normalizados.
  const hasPopup = (s) => popupRe.test((s || '').replace(/\\s+/g, ' '));
  const label = (b) => ((b.innerText || '').trim() || b.getAttribute('aria-label') || b.title || '').replace(/\\s+/g, ' ').trim();
  const isClose = (b) => /^(✕|\\u00d7|x|fechar|decidir depois)$/i.test(label(b)) || /^(fechar|close)/i.test(b.getAttribute('aria-label') || '');
  const danger = /pagar|comprar|confirmar|aceitar|abrir|assumir/i;
  const screen = window.innerWidth * window.innerHeight;
  // O fechar pode não ser <button> (o popup de evento de 29/11 usa outro elemento): vale também
  // um elemento folha com o texto de fechar (✕, X, Fechar).
  const closers = (els) => els.filter((b) => vis(b) && (b.matches('button,[role=button],a') || b.children.length === 0)
    && isClose(b) && !danger.test(label(b)));
  const titleOf = (t) => (t.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 40);
  // Qualquer tag: o selo do evento de guilda não é h*/div/span/p (29/11, "fora da busca").
  const titlesNow = () => [...document.body.querySelectorAll('*')].filter((el) =>
    !/^(SCRIPT|STYLE|SVG|PATH)$/i.test(el.tagName) && vis(el) && !el.closest(guarded) && hasPopup(el.textContent)
    && ![...el.children].some((c) => hasPopup(c.textContent)));
  const closedPopups = [];
  for (let round = 0; round < 5 && hasPopup(document.body.textContent); round += 1) {
    let hit = null;
    for (const t of titlesNow()) {
      for (let p = t, k = 0; p && p !== document.body && k < 8; p = p.parentElement, k += 1) {
        const r = p.getBoundingClientRect();
        const full = screen > 0 && r.width * r.height >= screen * 0.95;
        // No fundo de tela inteira só vale o fechar que é filho direto dele (o ✕ do próprio
        // popup); mais fundo que isso seria o fechar de outra coisa.
        const btn = full ? closers([...p.children])[0]
          : closers([...p.querySelectorAll('button,[role=button],a,span,div,i')])[0];
        if (btn) { hit = {t, btn}; break; }
        if (full) break;
      }
      if (hit) break;
    }
    if (!hit) break;
    closedPopups.push('fechou ' + titleOf(hit.t));
    hit.btn.click();
    await sl(500);
  }
  // O que ficou: conta no evento com o pedaço do HTML (para acertar o fechar da próxima vez).
  for (const t of titlesNow().slice(0, 2)) {
    const box = t.closest('[role=dialog],.slModal') || t.parentElement || t;
    closedPopups.push('não fechou ' + titleOf(t) + ': ' + (box.outerHTML || '').replace(/\\s+/g, ' ').slice(0, 260));
  }
  if (!titlesNow().length) {
    // Título de popup visível que a busca não pegou (numa tela protegida, por exemplo): conta onde.
    const lost = [...document.querySelectorAll('*')].filter((el) => vis(el) && hasPopup(el.textContent)
      && ![...el.children].some((c) => hasPopup(c.textContent))).slice(0, 1);
    for (const el of lost) {
      const where = el.closest('.slScreen');
      closedPopups.push('não fechou ' + titleOf(el) + ' (fora da busca; tela: ' + String((where && where.className) || 'nenhuma').slice(0, 60) + ')');
    }
  }
  const benignRe = new RegExp(benign);
  // 02/12: modal sem regra fecha pelo Esc, de cima para baixo (`esc` falso com o dono na tela
  // remota: aí pode ser dele). O que o Esc não fechar segue para o cérebro, como antes.
  const escClosed = [];
  if (esc) {
    for (let round = 0; round < 5; round += 1) {
      const top = [...document.querySelectorAll('.slModal')]
        .filter((m) => vis(m) && !benignRe.test(m.innerText)).pop();
      if (!top) break;
      const name = modalTitle(top) || (top.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 40);
      if (!(await escClose(top))) break;
      escClosed.push('fechou ' + name + ' (Esc)');
    }
  }
  const open = [...document.querySelectorAll('.slModal')]
    .filter((m) => vis(m) && !benignRe.test(m.innerText));
  const modals = open.map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' '));
  // O que o cérebro (F5) precisa para decidir: classes, título, texto e os botões, cada um dizendo
  // se é das ações do modal, o ✕ do próprio modal ("fechar") ou do corpo. Regra só clica nos dois
  // primeiros.
  const describe = (m) => ({
    classes: [...m.classList].filter((c) => c !== 'slModal'),
    title: modalTitle(m).slice(0, 80),
    text: (m.innerText || '').replace(/\\s+/g, ' ').trim().slice(0, 600),
    buttons: [...m.querySelectorAll('button')].filter(vis).slice(0, 10).map((b) => ({
      label: ((b.innerText || '').trim() || b.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').slice(0, 40),
      place: b.parentElement && b.parentElement.classList.contains('slModalActions')
        && b.parentElement.parentElement === m ? 'acoes' : ownClose(m, b) ? 'fechar' : 'corpo',
      primary: b.classList.contains('slBtn-primary'),
    })),
  });
  if (modals.length) {
    return {ok: false, why: 'modal', detail: [...modals, ...escClosed],
            unknown: open.filter((m) => !ruleOf(m)).slice(0, 3).map(describe)};
  }
  let closed = 0;
  for (const w of [...document.querySelectorAll('.slWin')].filter(vis)) {
    if (system.some((c) => w.classList.contains(c))) {
      const x = w.querySelector('.slWinClose');
      if (x) { x.click(); closed += 1; await sl(300); }
    }
  }
  // 02/12: janela que o robô não usa fecha pelo clique nela (foco) e Esc.
  if (esc) {
    for (const w of [...document.querySelectorAll('.slWin')]
      .filter((x) => vis(x) && !own.some((c) => x.classList.contains(c)))) {
      const name = ((w.querySelector('.slWinTitle') || w).textContent || '')
        .replace(/\\s+/g, ' ').trim().slice(0, 30);
      if (await escClose(w)) {
        closed += 1;
        escClosed.push('fechou ' + name + ' (Esc)');
      }
    }
  }
  const windows = [...document.querySelectorAll('.slWin')]
    .filter((w) => vis(w) && !own.some((c) => w.classList.contains(c)))
    .map((w) => (w.innerText || '').slice(0, 30).replace(/\\n/g, ' '));
  if (windows.length) return {ok: false, why: 'janela', detail: [...windows, ...escClosed]};
  return {ok: true, closed, detail: [...closedModals, ...closedPopups, ...escClosed]};
}"""
)

# Fecha a janela `w` do jogo (trecho comum; precisa de `vis` e `sl`). Pelo ✕ (`.slWinClose`); se
# ela continua aberta (dono, 01/12: "quando eu entro em pvp o menu some, então precisa apertar esc
# pra fechar as janelas"), manda o Esc do jogo (evento sintético, como os cliques). Se o Esc abriu o
# menu geral (`.slGm`) em vez de fechar, o clique no fundo fecha o menu. Devolve x | esc | aberta.
# Espera até 3 s por passo: com a CPU do keeper no teto (01/12, 3 slots jogando), 1,5 s mandava o
# Esc com a janela ainda fechando pelo ✕, e o Esc abria o menu geral à toa.
_CLOSE_WIN = (
    _ESC_CLOSE
    + """
  const closeWin = async (w) => {
    const open = () => !!w && w.isConnected !== false && vis(w);
    const gone = async (tries) => {
      for (let i = 0; i < tries && open(); i += 1) await sl(150);
      return !open();
    };
    if (!open()) return 'x';
    const x = w.querySelector('.slWinClose');
    if (x) x.click();
    if (await gone(20)) return 'x';
    // 02/12: o Esc vai para a janela em foco; o pointerdown no título põe o foco nesta antes.
    return (await escClose(w)) ? 'esc' : 'aberta';
  };
"""
)

# Abre o painel `id` do jogo (`.slWin.slPanel-<id>`), trecho comum: precisa de `vis`, `sl` e `until`.
# Normal: dock (`button.slHudDockBtn[data-cat]`) e gaveta (`button.slHudDrawerItem`, pelo rótulo).
# Na luta do Coliseu (`html.twBattle`, o CSS do jogo põe `.slHudMenu{display:none}`) o dock some e o
# jogo abre o menu geral pelo Esc (dono, 01/12, aprendido na trade 1). O robô clica no botão "Menu"
# do HUD (`button.slHudQbMenu`, que chama a mesma função do Esc, mesmo escondido) e no item do
# painel no menu geral (`.slGm` > `button.slGmItem[data-id]`); sem o botão, manda o Esc (evento
# sintético, como os cliques). Lido no bundle público (main-*.js e app-core-*.js) em 01/12.
_OPEN_PANEL = """
  const openPanel = async (id, cat, label) => {
    const win = () => document.querySelector('.slWin.slPanel-' + id);
    const until2 = (ok, tries) => (async () => {
      for (let i = 0; i < tries && !ok(); i += 1) await sl(250);
      return !!ok();
    })();
    if (win()) return {ok: true, how: 'aberta'};
    const dock = [...document.querySelectorAll('button.slHudDockBtn')].find((b) => b.dataset.cat === cat);
    if (dock && vis(dock)) {
      dock.click();
      await sl(500);
      const item = [...document.querySelectorAll('button.slHudDrawerItem')]
        .find((b) => label.test((b.innerText || '').trim()));
      if (!item) return {ok: false, why: 'sem_item'};
      item.click();
      while (!win() && Date.now() < until) await sl(250);
      return win() ? {ok: true, how: 'dock'} : {ok: false, why: 'sem_janela'};
    }
    const menu = () => [...document.querySelectorAll('.slGm')].find((g) => !g.hidden && vis(g)) || null;
    if (!menu()) {
      const button = document.querySelector('button.slHudQbMenu');
      if (button) button.click();
      if (!(await until2(menu, 12))) {
        window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}));
        await until2(menu, 12);
      }
    }
    const gm = menu();
    if (!gm) return {ok: false, why: dock ? 'sem_menu' : 'sem_dock'};
    const entry = gm.querySelector('button.slGmItem[data-id="' + id + '"]');
    if (!entry || entry.hidden) {
      gm.click();  // o fundo do menu fecha ele (o próprio jogo: clique no fundo = fechar)
      return {ok: false, why: 'sem_item_menu'};
    }
    entry.click();
    while (!win() && Date.now() < until) await sl(250);
    const still = menu();
    if (still) still.click();
    return win() ? {ok: true, how: 'menu'} : {ok: false, why: 'sem_janela'};
  };
"""

OPEN_MARKET_JS = (
    """async ({until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _OPEN_PANEL
    + """  const opened = await openPanel('market', 'economy', /^Mercado/i);
  if (!opened.ok) return {ok: false, why: opened.why === 'sem_item' ? 'sem_mercado' : opened.why};
  const w = document.querySelector('.slWin.slPanel-market');
  while (/Carregando/.test(w.innerText.slice(0, 300)) && Date.now() < until) await sl(250);
  return {ok: true, detail: [opened.how]};
}"""
)

SHOW_TAB_JS = """async ({name, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')]
    .find((t) => (t.innerText || '').trim().startsWith(name));
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  await sl(400);
  while (/Carregando/.test(w.innerText.slice(0, 600)) && Date.now() < until) await sl(250);
  return {ok: true};
}"""

CLOSE_MARKET_JS = (
    """async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _CLOSE_WIN
    + """  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: true};
  const how = await closeWin(w);
  return how === 'aberta' ? {ok: false, why: 'janela_aberta'} : {ok: true, detail: [how]};
}"""
)

# --- ações (portadas do rt.js da trade 1, que rodou de 21 a 29/11) -------------------------------

# Anunciar no câmbio. side "Diamante" = venda de 💎 (a = 💎, b = ouro total); "Ouro" = compra
# (a = ouro total, b = 💎). Confere "SUA COTAÇÃO" (preço por 💎 formatado) antes de anunciar.
POST_EXCHANGE_JS = """async ({side, a, b, quote, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')]
    .find((t) => (t.innerText || '').trim().startsWith('Câmbio'));
  if (tab) { tab.click(); await sl(700); }
  const f = w.querySelector('.cbForm');
  if (!f) return {ok: false, why: 'sem_formulario'};
  const seg = [...f.querySelectorAll('button.mkSegBt')].find((x) => x.innerText.trim() === side);
  if (!seg) return {ok: false, why: 'sem_lado'};
  seg.click();
  await sl(400);
  const ins = f.querySelectorAll('input.slInput');
  if (ins.length < 2) return {ok: false, why: 'sem_campos'};
  setV(ins[0], a);
  await sl(250);
  setV(ins[1], b);
  await sl(700);
  const t = f.innerText;
  const i = t.indexOf('SUA COTAÇÃO');
  const seen = i < 0 ? '' : t.slice(i, i + 40).replace(/\\n/g, ' ');
  if (i < 0 || !seen.includes(quote)) return {ok: false, why: 'cotacao', detail: [seen]};
  const btn = f.querySelector('button.cbAnunciar');
  if (!btn || btn.disabled) return {ok: false, why: 'sem_anunciar'};
  // Passou do prazo: o Python já pode ter desistido; não anuncia mais.
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  btn.click();
  await sl(900);
  // Depois de "Anunciar", termina a confirmação mesmo além do prazo (a folga do Python cobre).
  const md = [...document.querySelectorAll('.slModal')].filter(vis).pop();
  if (md) {
    const cb = [...md.querySelectorAll('button')].find((x) => /CONFIRMAR|ANUNCIAR/i.test(x.innerText));
    if (cb) { cb.click(); await sl(900); }
  }
  return {ok: true};
}"""

# Cancelar uma ordem de câmbio pela linha de "Minhas vendas". Só cancela se houver exatamente uma
# linha ativa igual (o robô só cancela o que criou; uma linha igual do dono faria ambiguidade).
CANCEL_EXCHANGE_JS = """async ({prefix, total, until, maxRows}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')]
    .find((t) => (t.innerText || '').trim().startsWith('Minhas vendas'));
  if (tab) { tab.click(); await sl(800); }
  const rows = [...w.querySelectorAll('.mkLinha.st-ativo')].filter((r) => {
    const t = r.innerText.replace(/\\n/g, ' / ');
    return t.startsWith(prefix) && t.includes(total);
  });
  // Mais de uma linha igual só se todas forem do robô (maxRows = quantas ordens iguais ele tem);
  // uma igual do dono a mais deixa ambíguo e não cancela.
  if (!rows.length) return {ok: false, why: 'nao_achei'};
  if (rows.length > Math.max(1, maxRows || 1)) return {ok: false, why: 'ambigua'};
  const btn = rows[0].querySelector('button.mkCancelar');
  if (!btn) return {ok: false, why: 'sem_cancelar'};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  btn.click();
  let confirm = null;
  for (let k = 0; k < 40 && !confirm; k += 1) {
    await sl(300);
    const md = [...document.querySelectorAll('.slModal')].find((m) => /CANCELAR ANÚNCIO/i.test(m.innerText));
    confirm = md && [...md.querySelectorAll('button')].find((x) => x.innerText.trim() === 'Cancelar anúncio');
  }
  if (!confirm) return {ok: false, why: 'sem_confirmacao'};
  confirm.click();
  await sl(1200);
  return {ok: true};
}"""

# Tomar a ordem de outro jogador pelo "Trocar" do câmbio (ordem cruzada, 13/12). Conferido no bundle
# público de 13/12 (panel-*.js, a lista "Ofertas de jogadores") e nos textos /locales/pt-BR:
# - os dois lados são botões `.cbLadoBt`: "Comprar diamantes" (as vendas dos outros: você paga em
#   ouro) e "Vender diamantes" (os lances: você recebe ouro);
# - cada linha `.cbLinha` (a nossa tem `.cbMinha` e "Cancelar") junta as ofertas iguais do mesmo
#   jogador: `.cbVendedor` é o nome, o 1º `.cbLado` é "Você recebe" e o 2º "Você paga", com o valor
#   por extenso em `.mkPreco` (Intl pt-BR, "8.500.000"); o botão é `.cbComprar` com "Trocar"
#   ("market.exchange.buy"), desabilitado sem saldo ou sem VIP, e leva a oferta mais antiga da linha;
# - o "Trocar" abre o confirm do jogo (`.slModal`, role alertdialog): "Você recebe {get} e paga
#   {pay}. Confirmar a troca?" ("market.exchange.confirm_trade"), botões "Cancelar" e "Trocar";
#   clicar fora fecha sem trocar;
# - o resultado vem pelo protocolo (`MarketBought`, o id é o da oferta levada).
# Só confirma se o confirm cita os dois valores exatos; qualquer outra coisa fecha sem trocar.
TAKE_EXCHANGE_JS = """async ({side, seller, get, pay, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')].find((t) => txt(t).startsWith('Câmbio'));
  if (tab) { tab.click(); await sl(700); }
  const lado = [...w.querySelectorAll('button.cbLadoBt')].find((b) => txt(b).includes(side));
  if (!lado) return {ok: false, why: 'sem_lado'};
  if (lado.getAttribute('aria-pressed') !== 'true') { lado.click(); await sl(700); }
  const amount = (r, i) => {
    const l = r.querySelectorAll('.cbLado')[i];
    return txt(l && l.querySelector('.mkPreco'));
  };
  let row = null;
  for (let k = 0; k < 12 && !row && Date.now() < until; k += 1) {
    row = [...w.querySelectorAll('.cbLinha')].filter(vis).find((r) => !r.classList.contains('cbMinha')
      && txt(r.querySelector('.cbVendedor')) === seller && amount(r, 0) === get && amount(r, 1) === pay);
    if (!row) await sl(300);
  }
  if (!row) return {ok: false, why: 'nao_achei'};
  const btn = row.querySelector('button.cbComprar');
  if (!btn || btn.disabled) return {ok: false, why: 'sem_trocar', detail: [btn ? (btn.title || 'desabilitado') : 'sem botao']};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  const before = new Set([...document.querySelectorAll('.slModal')].filter(vis));
  btn.click();
  let md = null;
  for (let k = 0; k < 20 && !md; k += 1) {
    await sl(250);
    md = [...document.querySelectorAll('.slModal')].filter(vis).filter((m) => !before.has(m)).pop() || null;
  }
  if (!md) return {ok: false, why: 'sem_confirmacao'};
  const byLabel = (re) => [...md.querySelectorAll('button')].filter(vis).find((x) => re.test(txt(x)) && !x.disabled);
  const shut = async () => {
    const no = byLabel(/^cancelar$/i);
    if (no) { no.click(); await sl(400); }
    if (vis(md) && md.isConnected) {
      const back = md.closest('.slModalFundo');
      if (back) { back.click(); await sl(400); }
    }
    return !(vis(md) && md.isConnected);
  };
  const said = txt(md);
  // O número inteiro: 'recebe 10' não casa com 'recebe 100', nem 'paga 6.400' com 'paga 6.400.000'.
  const whole = (word, n) =>
    new RegExp(word + ' ' + n.replace(/[.]/g, '[.]') + '(?![0-9]|[.][0-9])').test(said);
  const cites = /confirmar a troca/i.test(said) && whole('recebe', get) && whole('paga', pay);
  const yes = byLabel(/^trocar$/i);
  if (!cites || !yes) {
    const closed = await shut();
    return {ok: false, why: cites ? 'sem_confirmar' : 'confirmacao_diferente',
            detail: [said.slice(0, 160), closed ? 'fechou' : 'ficou_aberta']};
  }
  if (Date.now() > until) { await shut(); return {ok: false, why: 'prazo'}; }
  yes.click();
  for (let k = 0; k < 15 && vis(md) && md.isConnected; k += 1) await sl(300);
  return {ok: true};
}"""

# Correio, o começo de todo ciclo (regra do dono, 29/11): carta nova = algo vendeu, comprou,
# venceu ou voltou. Reivindica tudo de uma vez ("REIVINDICAR TUDO"); um a um só se o botão não
# existir. Devolve `why`: nada | tudo | um_a_um | preso (há carta e nada para clicar), e em
# `detail` "mudou" ou "igual" (as pendentes depois do clique: o runner vê se a reivindicação andou).
CLAIM_MAIL_JS = (
    """async ({until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _OPEN_PANEL
    + _CLOSE_WIN
    + """  const opened = await openPanel('mail', 'social', /^Correio/i);
  if (!opened.ok) return {ok: false, why: opened.why === 'sem_item' ? 'sem_correio' : opened.why};
  const w = document.querySelector('.slWin.slPanel-mail');
  await sl(600);
  // Com a CPU no teto o correio leva segundos para listar ("Abrindo o Correio…"), e o
  // "REIVINDICAR TUDO" fica desabilitado até lá (29/11): espera a lista, dentro do prazo.
  while (/Abrindo o Correio|Carregando/i.test(w.innerText.slice(0, 600)) && Date.now() < until) await sl(300);
  if (/Abrindo o Correio|Carregando/i.test(w.innerText.slice(0, 600))) {
    await closeWin(w);
    return {ok: false, why: 'correio_lento'};
  }
  // O jogo põe texto em maiúsculas por CSS e o innerText já vem assim: comparar sem caixa.
  const pendingText = () => w.innerText.split(/JÁ REIVINDICADAS/i)[0].replace(/\\s+/g, ' ').trim();
  const buttons = () => [...w.querySelectorAll('button, [role=button]')]
    .filter((b) => !b.disabled && b.getBoundingClientRect().width > 0);
  const label = (b) => (b.innerText || '').replace(/\\s+/g, ' ').trim();
  // A lista recarrega com as cartas ainda na tela e o botão desabilitado (29/12): espera ele voltar,
  // antes e depois do clique ("Reivindicando…").
  const allBt = () => [...w.querySelectorAll('button')].find((b) => b.classList.contains('slMailClaimAll')
    || /^(REIVINDICAR TUDO|REIVINDICANDO)/i.test(label(b)));
  const settle = async () => {
    for (let k = 0; k < 40 && Date.now() < until; k += 1) {
      const b = allBt();
      if (!b || !b.disabled || /Nada para reivindicar/i.test(w.innerText)) return;
      await sl(250);
    }
  };
  await settle();
  const before = pendingText();
  let mode = 'nada';
  if (!/Nada para reivindicar/i.test(before)) {
    const all = allBt();
    if (all && !all.disabled && Date.now() < until) {
      all.click(); mode = 'tudo';
      await sl(1500);
      await settle();
    } else {
      mode = 'preso';
      for (let pass = 0; pass < 30 && Date.now() < until; pass += 1) {
        const b = buttons().find((x) => /^REIVINDICAR$/i.test(label(x)));
        if (!b) break;
        b.click(); mode = 'um_a_um';
        await sl(800);
      }
    }
  }
  const after = pendingText();
  const seen = mode === 'preso'
    ? ['botões: ' + [...new Set(buttons().map(label))].slice(0, 12).join(' | '), 'pendentes: ' + before.slice(0, 160)]
    : [];
  const shut = await closeWin(w);
  return {ok: true, why: mode,
          detail: [before === after ? 'igual' : 'mudou', ...seen,
                   ...(shut === 'x' ? [] : ['fechou: ' + shut])]};
}"""
)

# Sonda dos formulários que a F3/F4 vai usar (dono, 29/11: "pode fazer a sonda"). A 1ª (29/11
# 15:49) leu os dois modais vazios: "Novo pedido de compra" começa pela busca do item e "Anunciar
# no mercado" pela mochila. Esta 2ª digita o item, SELECIONA (escolher não envia) e lê o formulário
# completo; fecha por Cancelar/✕. Nunca clica em PUBLICAR PEDIDO, CONFIRMAR ANÚNCIO, comprar,
# vender ou anunciar.
PROBE_FORMS_JS = """async ({until, orderItem, sellItems}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const cls = (e) => String((e && e.className && e.className.baseVal !== undefined) ? e.className.baseVal : ((e && e.className) || '')).slice(0, 80);
  const describe = (root) => ({
    cls: cls(root),
    text: txt(root).slice(0, 1500),
    inputs: [...root.querySelectorAll('input,select,textarea')].filter(vis).slice(0, 25).map((i) => ({
      tag: i.tagName.toLowerCase(), type: i.type || '', name: i.name || '', ph: i.placeholder || '',
      cls: cls(i), value: String(i.value || '').slice(0, 30), min: i.min || '', max: i.max || '',
      label: txt(i.closest('label') || i.parentElement).slice(0, 80),
      options: i.tagName === 'SELECT' ? [...i.options].slice(0, 20).map((o) => o.text) : null})),
    buttons: [...root.querySelectorAll('button,[role=button],[role=option],li')].filter(vis).slice(0, 60).map((b) => ({
      tag: b.tagName.toLowerCase(), text: txt(b).slice(0, 50), cls: cls(b), disabled: !!b.disabled})),
  });
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
    inp.dispatchEvent(new Event('change', {bubbles: true}));
  };
  const never = /publicar|confirmar|comprar|vender|anunciar/i;
  const shut = /^(✕|\\u00d7|x|fechar|cancelar|voltar)$/i;
  const containers = () => [...document.querySelectorAll('.slModal,[role=dialog],.slWin')].filter(vis);
  const closeIt = async (root) => {
    const x = root.classList.contains('slWin') ? root.querySelector('.slWinClose') : null;
    const b = x || [...root.querySelectorAll('button,[role=button]')].filter(vis)
      .find((e) => shut.test(txt(e)) || /^(fechar|close)/i.test(e.getAttribute('aria-label') || ''));
    if (!b) return null;
    b.click(); await sl(700);
    return txt(b) || 'x';
  };
  // O menor elemento visível cujo texto começa pelo nome (preferindo os clicáveis), dentro do form.
  const pickByName = (root, name) => {
    const want = name.toLowerCase();
    const cands = [...root.querySelectorAll('button,[role=option],[role=button],li,.mkTile,div,span')]
      .filter((e) => vis(e) && !e.querySelector('input,select') && txt(e).toLowerCase().startsWith(want)
        && !never.test(txt(e).slice(name.length)));
    const area = (e) => { const r = e.getBoundingClientRect(); return r.width * r.height; };
    cands.sort((x, y) => area(x) - area(y));
    const clickable = (e) => e.matches('button,[role=option],[role=button],li,.mkTile');
    return cands.find((e) => clickable(e) && txt(e).toLowerCase() === want)
      || cands.find(clickable) || cands[0] || null;
  };
  const openAndFill = async (button, fill) => {
    const before = new Set(containers());
    button.click(); await sl(1500);
    while (/Carregando/i.test(document.body.innerText.slice(0, 2000)) && Date.now() < until) await sl(250);
    const fresh = containers().filter((c) => !before.has(c));
    const form = fresh.length ? fresh[fresh.length - 1] : null;
    const read = {where: form ? (form.classList.contains('slWin') ? 'janela nova' : 'modal') : 'nada abriu'};
    if (form) {
      try { read.steps = await fill(form); } catch (e) { read.fillError = String(e).slice(0, 200); }
      read.closedWith = await closeIt(form);
    }
    return read;
  };
  const fillOrder = async (form) => {
    const steps = {};
    const busca = form.querySelector('input.mkBuscaInput, input[type=search]');
    if (!busca) return {why: 'sem_busca'};
    setV(busca, orderItem); await sl(1800);
    steps.sugestoes = describe(form);
    const pick = pickByName(form, orderItem);
    steps.escolhido = pick ? {tag: pick.tagName.toLowerCase(), cls: cls(pick), text: txt(pick).slice(0, 60)} : null;
    if (pick && Date.now() < until) { pick.click(); await sl(1500); steps.formulario = describe(form); }
    return steps;
  };
  const fillSale = async (form) => {
    const steps = {};
    const busca = form.querySelector('input.mkBuscaInput, input[type=search]');
    for (const item of sellItems) {
      if (Date.now() > until) break;
      if (busca) { setV(busca, item); await sl(1500); }
      const tile = [...form.querySelectorAll('.mkTile')].filter(vis)
        .find((t) => txt(t).toLowerCase().includes(item.toLowerCase()));
      if (!tile) continue;
      steps.item = item;
      steps.tile = {cls: cls(tile), text: txt(tile).slice(0, 80)};
      tile.click(); await sl(1500);
      steps.formulario = describe(form);
      break;
    }
    if (!steps.item) steps.semItem = txt(form).slice(0, 400);
    return steps;
  };
  let w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = async (name) => {
    w = document.querySelector('.slWin.slPanel-market');
    const t = w && [...w.querySelectorAll('.slTab')].find((b) => txt(b).startsWith(name));
    if (!t) return false;
    t.click(); await sl(700);
    while (/Carregando/i.test(w.innerText.slice(0, 600)) && Date.now() < until) await sl(250);
    return true;
  };
  const out = {ok: true, version: 2};
  if (await tab('Pedidos de compra')) {
    const nb = [...w.querySelectorAll('button')].filter(vis).find((b) => /NOVO PEDIDO/i.test(txt(b)));
    if (nb && Date.now() < until) out.pedido = await openAndFill(nb, fillOrder);
  }
  if (Date.now() < until && await tab('Vitrine')) {
    const ab = [...w.querySelectorAll('button')].filter(vis)
      .find((b) => /^\\+?\\s*ANUNCIAR$/i.test(txt(b)) && !b.classList.contains('cbAnunciar'));
    if (ab && Date.now() < until) out.anuncio = await openAndFill(ab, fillSale);
  }
  out.leftOpen = containers().filter((c) => !c.classList.contains('slPanel-market')).map((c) => cls(c) + ': ' + txt(c).slice(0, 50));
  return out;
}"""

# --- materiais (F3/F4, 30/11): portados do rt.js da trade 1, que anunciou Pedra e pediu chave ao
# vivo de 21 a 27/11 (mkCriarBt, .mkModalCard, .mkBuscaInput, .mkPrecoInput, "Máx", "2 DIAS",
# "CONFIRMAR ANÚNCIO"; "NOVO PEDIDO", .mkOpcao, "PUBLICAR PEDIDO"; "Meus pedidos" com "Retido").
# A tela só dispara a busca: o que ela devolve (MarketPage, MarketOrderPage, MarketMyOrders) vem
# pelo protocolo. Nas ações, o RESUMO tem de mostrar o preço antes do clique final; senão, cancela.

# Vitrine (lida ao vivo em 30/11): limpa os filtros que o dono tenha deixado (em 30/11 havia "LEVEL
# mín 4", que esconde chave e Pedra; a trava da trade 1 em 22/11 foi o filtro de categoria), põe a
# moeda em Ouro (`button.mkSegMoeda` com a imagem "Ouro"; "Limpar filtros" volta para "Todas") e
# ORDENAR em "Menor preço", e busca (`input.mkBuscaInput` + `button.mkBuscaBt`). `why` = "ordenado"
# quando conseguiu ordenar: a 1ª página traz os mais baratos. Os cartões são `button.mkCard`
# (.mkCardNome, .mkCardPreco, .mkCardPe com o vendedor).
SEARCH_VITRINE_JS = """async ({name, coin, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')].find((t) => txt(t).startsWith('Vitrine'));
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  await sl(700);
  while (/Carregando/.test(w.innerText.slice(0, 600)) && Date.now() < until) await sl(250);
  const bs = () => [...w.querySelectorAll('button')].filter(vis);
  for (const label of ['Limpar filtros', 'Remover todos os filtros']) {
    const b = bs().find((x) => txt(x) === label);
    if (b) { b.click(); await sl(400); }
  }
  const todos = bs().find((x) => x.classList.contains('mkCat') && txt(x) === 'Todos');
  if (todos && !todos.classList.contains('on')) { todos.click(); await sl(400); }
  // MOEDA: "Ouro" pelo ícone; "Todas" (o estudo das insígnias e núcleos, vendidos em 💎 e em ouro)
  // é o botão de texto do mesmo grupo, não o "Todas" das classes (`mkClasse`).
  // Sempre procurado de novo: o clique redesenha o grupo.
  const seg = () => (coin === 'Todas'
    ? [...w.querySelectorAll('button.mkSegBt')].filter(vis).find((b) => txt(b) === 'Todas')
    : [...w.querySelectorAll('button.mkSegMoeda')].find((b) => b.querySelector(`img[alt="${coin}"]`)));
  if (seg() && !seg().classList.contains('on')) { seg().click(); await sl(400); }
  let sorted = false;
  for (const sel of [...w.querySelectorAll('select')].filter(vis)) {
    const opt = [...sel.options].find((o) => /^Menor pre[çc]o$/i.test(o.text.trim()));
    if (!opt) continue;
    if (sel.value !== opt.value) {
      sel.value = opt.value;
      sel.dispatchEvent(new Event('input', {bubbles: true}));
      sel.dispatchEvent(new Event('change', {bubbles: true}));
      await sl(400);
    }
    sorted = sel.value === opt.value;
  }
  const inp = w.querySelector('input.mkBuscaInput') || [...w.querySelectorAll('input[type="search"]')].find(vis);
  if (!inp) return {ok: false, why: 'sem_busca'};
  setV(inp, name);
  await sl(300);
  const go = w.querySelector('button.mkBuscaBt') || bs().find((x) => txt(x) === 'Buscar');
  if (go) go.click();
  await sl(800);
  return {ok: true, why: sorted ? 'ordenado' : 'sem_ordem', detail: [seg() && seg().classList.contains('on') ? coin : 'moeda?']};
}"""

# Comprar um anúncio da vitrine (só chave de Pedra abaixo do teto; G6). O cartão tem de ter o nome,
# o preço e o vendedor esperados; no detalhe (.slModal.mkModalCard, lido ao vivo em 30/11:
# "vendido por <vendedor>", `input.mkQtdCompra`, "TOTAL <total> <preço> x <qtd>", "Fechar" e
# `button.mkComprar`) confere quantidade e total antes de COMPRAR. Sem bater, fecha sem comprar.
BUY_LISTING_JS = """async ({name, seller, quote, quantity, total, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
    inp.dispatchEvent(new Event('change', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  // Nome exato (a quantidade, "\u00d74", pode vir junto), preço e vendedor exatos.
  const nameOk = (t) => t === name || t.startsWith(name + ' \u00d7');
  const card = [...w.querySelectorAll('button.mkCard')].filter(vis).find((c) =>
    nameOk(txt(c.querySelector('.mkCardNome'))) && txt(c.querySelector('.mkCardPreco')).split(' ')[0] === quote
    && txt(c.querySelector('.mkCardPe')).split(' ')[0] === seller);
  if (!card) return {ok: false, why: 'nao_achei'};
  const before = new Set([...document.querySelectorAll('.slModal')].filter(vis));
  card.click();
  let md = null;
  for (let i = 0; i < 30 && !md && Date.now() < until; i += 1) {
    await sl(300);
    md = [...document.querySelectorAll('.slModal.mkModalCard')].filter(vis).filter((m) => !before.has(m))
      .find((m) => txt(m).toLowerCase().startsWith(name.toLowerCase()));
  }
  if (!md) return {ok: false, why: 'sem_detalhe'};
  const close = async () => {
    const f = [...md.querySelectorAll('button')].find((x) => txt(x) === 'Fechar');
    if (f) { f.click(); await sl(400); }
  };
  if (!txt(md).includes('vendido por ' + seller)) { await close(); return {ok: false, why: 'outro_vendedor'}; }
  const qty = md.querySelector('input.mkQtdCompra');
  if (!qty) { await close(); return {ok: false, why: 'sem_quantidade'}; }
  if (Number(qty.max || quantity) < quantity) { await close(); return {ok: false, why: 'menos_disponivel', detail: [String(qty.max)]}; }
  setV(qty, quantity);
  await sl(400);
  const t = txt(md);
  const i = t.indexOf('TOTAL');
  const seen = i < 0 ? '' : t.slice(i, i + 60);
  if (String(qty.value) !== String(quantity) || !seen.includes(total) || !seen.includes(quote)) {
    await close();
    return {ok: false, why: 'total', detail: [seen, String(qty.value)]};
  }
  const buy = md.querySelector('button.mkComprar') || [...md.querySelectorAll('button')].find((x) => txt(x) === 'COMPRAR');
  if (!buy || buy.disabled) { await close(); return {ok: false, why: 'sem_comprar'}; }
  if (Date.now() > until) { await close(); return {ok: false, why: 'prazo'}; }
  buy.click();
  // Passo de confirmação (visto em 01/12 10:40: o jogo troca o conteúdo do MESMO modal para a
  // confirmação, com "Voltar"; o script antigo procurava outro modal, não achou, e a janela ficou
  // aberta parando o mercado). Confirma só se o passo cita o item e a conta (total, ou quantidade
  // e preço). Qualquer outra coisa: Voltar e Fechar, nunca deixa a janela aberta.
  // Conferido no bundle público de 01/12 (panel-*.js) e nos textos /locales/pt-BR: o COMPRAR
  // ("market.actions.buy") só redesenha o mesmo modal com "Voltar" ("common.back") e "Confirmar
  // compra" ("market.detail.confirm_purchase", também `.mkComprar`, elemento novo); a dica do jogo
  // é "Você revisa o valor antes de confirmar". O total sai por extenso (Intl pt-BR, "3.200.000").
  const labels = (root) => [...root.querySelectorAll('button')].filter(vis).map(txt);
  const byLabel = (root, re) => [...root.querySelectorAll('button')].filter(vis)
    .find((x) => re.test(txt(x)) && !x.disabled);
  const shut = async () => {
    const back = vis(md) && byLabel(md, /^voltar$/i);
    if (back) { back.click(); await sl(500); }
    for (let k = 0; k < 2 && vis(md) && md.isConnected; k += 1) {
      const f = byLabel(md, /^(fechar|✕|\u00d7)$/i) || md.querySelector('.slModalClose');
      if (!f) break;
      f.click();
      await sl(500);
    }
    if (vis(md) && md.isConnected) {
      window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}));
      await sl(500);
    }
    return !(vis(md) && md.isConnected);
  };
  let step = null;
  for (let k = 0; k < 20 && Date.now() < until; k += 1) {
    await sl(300);
    if (!vis(md) || !md.isConnected) return {ok: true, detail: ['sem_confirmacao']};
    const extra = [...document.querySelectorAll('.slModal')].filter(vis)
      .filter((m) => m !== md && !before.has(m)).pop();
    const root = extra || md;
    const back = byLabel(root, /^voltar$/i);
    const again = buy.isConnected && vis(buy) && root === md;
    if (back || extra || !again) { step = root; break; }
  }
  if (!step) { await shut(); return {ok: false, why: 'sem_resposta'}; }
  const said = txt(step);
  // O total por extenso ("3.200.000") ou abreviado ("3,2M"); o cabeçalho do anúncio continua no
  // modal e traz a quantidade do anúncio, então quantidade e preço sozinhos não bastam.
  const sum = Number(quote.replace(/\\./g, '')) * quantity;
  const short = [];
  for (const [div, suf] of [[1e6, 'M'], [1e3, 'K']]) {
    if (sum < div) continue;
    for (const d of [0, 1, 2]) {
      const v = (sum / div).toFixed(d);
      if (Math.round(Number(v) * div) === sum) short.push(v.replace('.', ',') + suf, v + suf);
    }
    break;
  }
  const flat = said.toUpperCase().replace(/\\s+/g, '');
  const cites = said.toLowerCase().includes(name.toLowerCase())
    && (said.includes(total) || short.some((x) => flat.includes(x)));
  const confirm = byLabel(step, /^(confirmar|comprar)/i);
  // O mesmo botão do COMPRAR só vale se o passo mudou (apareceu o Voltar).
  const same = confirm === buy && !byLabel(step, /^voltar$/i);
  if (!cites || !confirm || same) {
    const seenLabels = labels(step).slice(0, 6).join(' | ');
    const closed = await shut();
    return {ok: false, why: cites ? 'sem_confirmar' : 'confirmacao_diferente',
            detail: [seenLabels, said.slice(0, 160), closed ? 'fechou' : 'ficou_aberta']};
  }
  if (Date.now() > until) { await shut(); return {ok: false, why: 'prazo'}; }
  confirm.click();
  for (let k = 0; k < 15 && vis(step) && step.isConnected && txt(step) === said; k += 1) await sl(300);
  // O resultado vem pelo protocolo (MarketBought); a janela não pode ficar aberta.
  if (vis(md) && md.isConnected) await shut();
  return {ok: true, detail: ['confirmou']};
}"""

# Pedidos de compra abertos de todo mundo, buscando pelo nome do item.
SEARCH_ORDERS_JS = """async ({name, both, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')].find((t) => txt(t).startsWith('Pedidos de compra'));
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  await sl(700);
  const seg = (label) => [...w.querySelectorAll('button')].filter(vis).find((b) => txt(b) === label);
  const open = seg('Pedidos abertos');
  if (open) { open.click(); await sl(700); }
  // Só o estudo das insígnias (22/12): o pedido pode ser em ouro ou em 💎, e a lista tem de trazer
  // os dois (o padrão do jogo). A busca das chaves não mexe no filtro: chave é só em ouro.
  const coins = both && seg('Ouro e diamante');
  if (coins && !coins.classList.contains('on')) { coins.click(); await sl(400); }
  while (/Carregando/.test(w.innerText.slice(0, 600)) && Date.now() < until) await sl(250);
  const inp = [...w.querySelectorAll('input[type="search"]')].find(vis);
  if (!inp) return {ok: false, why: 'sem_busca'};
  setV(inp, name);
  await sl(1200);
  return {ok: true};
}"""

# "Meus pedidos" (o protocolo manda a lista com o que falta de cada um).
MY_ORDERS_JS = """async ({until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')].find((t) => txt(t).startsWith('Pedidos de compra'));
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  await sl(700);
  const mine = [...w.querySelectorAll('button')].filter(vis).find((b) => txt(b) === 'Meus pedidos');
  if (!mine) return {ok: false, why: 'sem_meus_pedidos'};
  mine.click();
  await sl(800);
  while (/Carregando/.test(w.innerText.slice(0, 600)) && Date.now() < until) await sl(250);
  return {ok: true};
}"""

# Anunciar um item da mochila por 2 dias, em `currency` ("Ouro" ou "Diamante", o botão
# `button.mkSegBt` do formulário). `quantity` nulo = tudo ("Máx"); com número, vai no campo de
# quantidade (o `input.slInput` que não é o de preço). O RESUMO (lido em 04/12, Pedra em 💎) tem de
# trazer o preço (`quote`), "x<quantidade>" (o sinal de vezes) e, com `receive`, "Você receberá |
# <líquido>": "Pedra de Encantamento | x10 | Preço unitário | 1 | Total | 10 | Taxa do mercado
# (10%) | i | - | 1 | Garantia do anúncio | i | 1 | devolvida | Você receberá | 9". O preço em 💎
# não traz o nome da moeda, e 10 pedras a 1 de ouro dariam o mesmo "Você receberá | 9": a moeda se
# confere duas vezes, pelo botão dela ligado e, com `deposit`, pela linha "Garantia do anúncio" (a
# garantia só vem em anúncio com preço em 💎: captura de 29/11, ver `_held_outside` no runner). Os
# números valem inteiros, não como começo de outro (revisão de 04/12).
SELL_ITEM_JS = """async ({name, price, quote, currency, quantity, receive, deposit, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const first = (e) => ((e && e.innerText) || '').split('\\n')[0].trim();
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const open = w.querySelector('button.mkCriarBt');
  if (!open) return {ok: false, why: 'sem_anunciar'};
  open.click();
  let md = null;
  for (let i = 0; i < 40 && !md && Date.now() < until; i += 1) {
    await sl(300);
    md = [...document.querySelectorAll('.slModal.mkModalCard')].filter(vis)
      .filter((m) => /ANUNCIAR NO MERCADO/i.test(m.innerText) && m.querySelector('input.mkBuscaInput')).pop();
  }
  if (!md) return {ok: false, why: 'sem_modal'};
  const cancel = async () => {
    const c = [...md.querySelectorAll('button')].find((x) => txt(x) === 'Cancelar');
    if (c) { c.click(); await sl(400); }
  };
  // A Pedra está na aba "Mochila" do formulário (a outra é "Sombras"; o jogo pode lembrar a última).
  const bag = [...md.querySelectorAll('button')].filter(vis).find((x) => txt(x) === 'Mochila');
  if (bag && !bag.classList.contains('on')) { bag.click(); await sl(600); }
  setV(md.querySelector('input.mkBuscaInput'), name);
  // O ladrilho vem com a quantidade na frente: "\u00d726 Pedra de Encantamento" (sonda de 29/11).
  // Tira o "\u00d7N" antes de comparar e espera a lista aparecer (com a CPU no teto, 1 s não bastou:
  // 30/11 10:00 e 10:09, "sem_item"; a sonda esperava 1,5 s).
  const bare = (b) => txt(b).replace(/^\u00d7\\s*[\\d.]+\\s*/, '');
  let hits = [];
  for (let i = 0; i < 25 && !hits.length && Date.now() < until; i += 1) {
    await sl(300);
    const tiles = [...md.querySelectorAll('.mkTile, button')].filter(vis);
    hits = tiles.filter((b) => first(b) === name || bare(b) === name);
    if (!hits.length) hits = tiles.filter((b) => bare(b).startsWith(name));
  }
  if (hits.length !== 1) {
    // O que havia na tela vai para o evento (para achar a diferença na próxima vez).
    const seen = [...md.querySelectorAll('.mkTile')].filter(vis).slice(0, 6).map((t) => txt(t).slice(0, 60));
    await cancel();
    return {ok: false, why: hits.length ? 'item_ambiguo' : 'sem_item', detail: seen.length ? seen : ['nenhum ladrilho']};
  }
  hits[0].click();
  await sl(1200);
  // O clique na moeda redesenha os botões (04/12): o "ligado" se lê de novo, não no botão clicado.
  const coins = () => [...md.querySelectorAll('button.mkSegBt')].filter((x) => txt(x) === currency);
  const coinOn = () => coins().some((x) => x.classList.contains('on'));
  if (!coins().length) { await cancel(); return {ok: false, why: 'sem_moeda', detail: [currency]}; }
  if (!coinOn()) { coins()[0].click(); await sl(300); }
  const priceIn = md.querySelector('input.mkPrecoInput');
  if (!priceIn) { await cancel(); return {ok: false, why: 'sem_preco'}; }
  setV(priceIn, price);
  await sl(300);
  if (quantity) {
    const qty = [...md.querySelectorAll('input.slInput')]
      .filter((x) => vis(x) && !x.classList.contains('mkPrecoInput'))[0];
    if (!qty) { await cancel(); return {ok: false, why: 'sem_quantidade'}; }
    setV(qty, quantity);
  } else {
    const max = [...md.querySelectorAll('button')].find((x) => txt(x) === 'Máx');
    if (max) max.click();
  }
  await sl(300);
  const two = [...md.querySelectorAll('button')].find((x) => txt(x) === '2 DIAS');
  if (two) { two.click(); await sl(400); }
  const t = md.innerText;
  const i = t.indexOf('RESUMO');
  const res = i < 0 ? '' : t.slice(i, i + 420).replace(/\\n/g, ' | ');
  // Número inteiro, não o começo de outro: "x10" não vale por "x100", nem "| 9" por "| 90".
  const edge = (c) => !/[\\d.]/.test(c);
  const has = (w) => {
    for (let k = res.indexOf(w); k >= 0; k = res.indexOf(w, k + 1)) {
      if (edge(res.charAt(k - 1)) && edge(res.charAt(k + w.length))) return true;
    }
    return false;
  };
  const want = [quote];
  if (quantity && quantity > 1) want.push('\\u00d7' + quantity);
  if (receive !== null && receive !== undefined) want.push('Você receberá | ' + receive);
  if (deposit) want.push('Garantia do anúncio');
  const on = coinOn();
  if (!on || want.some((w) => !has(w))) {
    await cancel();
    return {ok: false, why: 'resumo', detail: [on ? res : 'moeda ' + currency + ' desligada']};
  }
  const go = [...md.querySelectorAll('button')].find((x) => txt(x) === 'CONFIRMAR ANÚNCIO');
  if (!go || go.disabled) { await cancel(); return {ok: false, why: 'sem_confirmar'}; }
  if (Date.now() > until) { await cancel(); return {ok: false, why: 'prazo'}; }
  go.click();
  await sl(1500);
  return {ok: true, detail: [res]};
}"""

# Tirar um anúncio de item da vitrine (Minhas vendas): só com exatamente uma linha ativa com o
# nome e o preço (o resto é do dono). Com `quantity` (anúncio de Pedra em 💎, 06/12: o preço é
# "1", que aparece em quase toda linha) o preço e a quantidade valem como números inteiros, como no
# RESUMO do anúncio, e até `maxRows` linhas iguais podem ser todas do robô (cancela a primeira).
CANCEL_LISTING_JS = """async ({name, quote, quantity, maxRows, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const edge = (c) => !/[\\d.]/.test(c);
  const has = (t, w) => {
    for (let k = t.indexOf(w); k >= 0; k = t.indexOf(w, k + 1)) {
      if (edge(t.charAt(k - 1)) && edge(t.charAt(k + w.length))) return true;
    }
    return false;
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')].find((t) => txt(t).startsWith('Minhas vendas'));
  if (tab) { tab.click(); await sl(800); }
  const named = [...w.querySelectorAll('.mkLinha.st-ativo')].filter((r) => txt(r).startsWith(name));
  const rows = named.filter((r) => (quantity
    ? has(txt(r), quote) && has(txt(r), String(quantity))
    : txt(r).includes(quote)));
  if (!rows.length) {
    return {ok: false, why: 'nao_achei', detail: named.slice(0, 4).map((r) => txt(r).slice(0, 100))};
  }
  if (rows.length > Math.max(1, maxRows || 1)) return {ok: false, why: 'ambigua'};
  const btn = rows[0].querySelector('button.mkCancelar')
    || [...rows[0].querySelectorAll('button')].find((x) => txt(x) === 'Cancelar');
  if (!btn) return {ok: false, why: 'sem_cancelar'};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  btn.click();
  let confirm = null;
  for (let k = 0; k < 40 && !confirm; k += 1) {
    await sl(300);
    const md = [...document.querySelectorAll('.slModal')].find((m) => /CANCELAR ANÚNCIO/i.test(m.innerText));
    confirm = md && [...md.querySelectorAll('button')].find((x) => /^Cancelar an/i.test(txt(x)));
  }
  if (!confirm) return {ok: false, why: 'sem_confirmacao'};
  confirm.click();
  await sl(1200);
  return {ok: true};
}"""

# Novo pedido de compra: busca o item, escolhe a sugestão com o nome exato, preço em ouro,
# quantidade e 2 dias. Confere o RESUMO e a quantidade antes de publicar.
NEW_REQUEST_JS = """async ({name, price, quantity, quote, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
    inp.dispatchEvent(new Event('change', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')].find((t) => txt(t).startsWith('Pedidos de compra'));
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  await sl(700);
  const modal = () => [...document.querySelectorAll('.slModal')].filter(vis)
    .filter((m) => /NOVO PEDIDO/i.test(m.innerText)).pop();
  let md = modal();
  if (!md) {
    const nb = [...w.querySelectorAll('button')].filter(vis).find((b) => /NOVO PEDIDO/i.test(txt(b)));
    if (!nb) return {ok: false, why: 'sem_novo_pedido'};
    nb.click();
    for (let i = 0; i < 40 && !(md = modal()) && Date.now() < until; i += 1) await sl(300);
  }
  if (!md) return {ok: false, why: 'sem_modal'};
  const cancel = async () => {
    const c = [...md.querySelectorAll('button')].find((x) => txt(x) === 'Cancelar');
    if (c) { c.click(); await sl(400); }
  };
  // O passo de preço só aparece depois de escolher o item (pode já existir escondido no DOM).
  if (!vis(md.querySelector('input.mkPrecoInput'))) {
    const busca = md.querySelector('input.mkBuscaInput');
    if (!busca) { await cancel(); return {ok: false, why: 'sem_busca'}; }
    setV(busca, name);
    await sl(1300);
    const pick = [...md.querySelectorAll('button.mkOpcao, .mkSug, [role=option], li')].filter(vis)
      .find((x) => txt(x) === name);
    if (!pick) { await cancel(); return {ok: false, why: 'sem_item'}; }
    pick.click();
    await sl(1000);
  }
  const gold = [...md.querySelectorAll('button')].find((x) => txt(x) === 'Ouro');
  if (gold && !gold.classList.contains('on')) { gold.click(); await sl(300); }
  const priceIn = md.querySelector('input.mkPrecoInput');
  const qtyIn = [...md.querySelectorAll('input.slInput')].find((i) => !i.classList.contains('mkPrecoInput'));
  if (!priceIn || !qtyIn) { await cancel(); return {ok: false, why: 'sem_campos'}; }
  setV(priceIn, price);
  await sl(300);
  setV(qtyIn, quantity);
  await sl(300);
  const two = [...md.querySelectorAll('button')].find((x) => txt(x) === '2 DIAS');
  if (two) { two.click(); await sl(400); }
  if (String(qtyIn.value) !== String(quantity)) { await cancel(); return {ok: false, why: 'quantidade', detail: [String(qtyIn.value)]}; }
  const t = md.innerText;
  const i = t.indexOf('RESUMO');
  const res = i < 0 ? '' : t.slice(i, i + 300).replace(/\\n/g, ' | ');
  if (!res.includes(quote)) { await cancel(); return {ok: false, why: 'resumo', detail: [res]}; }
  const pub = [...md.querySelectorAll('button')].find((x) => txt(x) === 'PUBLICAR PEDIDO');
  if (!pub || pub.disabled) { await cancel(); return {ok: false, why: 'sem_publicar'}; }
  if (Date.now() > until) { await cancel(); return {ok: false, why: 'prazo'}; }
  pub.click();
  await sl(1200);
  const md2 = [...document.querySelectorAll('.slModal')].filter(vis).pop();
  if (md2 && /Você está pedindo|Confirm/i.test(md2.innerText)) {
    const p2 = [...md2.querySelectorAll('button')].find((x) => /PUBLICAR|CONFIRMAR/i.test(txt(x)));
    if (p2) { p2.click(); await sl(1200); }
  }
  return {ok: true, detail: [res]};
}"""

# Cancelar um pedido de compra (Meus pedidos): o cartão com o nome, o preço e "Retido", com um
# único "Cancelar"; o modal tem de citar o item.
CANCEL_REQUEST_JS = """async ({name, quote, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')].find((t) => txt(t).startsWith('Pedidos de compra'));
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  await sl(700);
  const mine = [...w.querySelectorAll('button')].filter(vis).find((b) => txt(b) === 'Meus pedidos');
  if (mine) { mine.click(); await sl(900); }
  const cards = [...w.querySelectorAll('*')].filter((n) => txt(n).startsWith(name) && /Retido/i.test(txt(n))
    && txt(n).includes(quote) && [...n.querySelectorAll('button')].filter((x) => txt(x) === 'Cancelar').length === 1);
  // Cada cartão casa também pelos ancestrais com um só "Cancelar": conta os botões distintos. Mais de
  // um = há outro pedido com o mesmo nome e preço (pode ser do dono): não cancela nenhum (G5).
  const btns = new Set(cards.map((n) => [...n.querySelectorAll('button')].find((x) => txt(x) === 'Cancelar')));
  if (btns.size > 1) return {ok: false, why: 'ambiguo'};
  const card = cards.sort((a, b) => txt(a).length - txt(b).length)[0];
  if (!card) return {ok: false, why: 'nao_achei'};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  [...card.querySelectorAll('button')].find((x) => txt(x) === 'Cancelar').click();
  let md = null;
  for (let k = 0; k < 40 && !md; k += 1) {
    await sl(300);
    md = [...document.querySelectorAll('.slModal')].filter(vis).filter((m) => /CANCELAR PEDIDO/i.test(m.innerText)).pop();
  }
  if (!md) return {ok: false, why: 'sem_confirmacao'};
  if (!md.innerText.includes(name)) return {ok: false, why: 'outro_pedido'};
  const go = [...md.querySelectorAll('button')].find((x) => txt(x) === 'Cancelar pedido');
  if (!go) return {ok: false, why: 'sem_confirmacao'};
  go.click();
  await sl(1300);
  return {ok: true};
}"""

TAB_EXCHANGE = "Câmbio"
TAB_MINE = "Minhas vendas"
# Últimas 100 vendas do mercado inteiro, com vendedor e comprador (laboratório de 29/11: 3 s).
TAB_HISTORY = "Histórico"


def br_number(value: int) -> str:
    """Como o jogo escreve números: 704999 -> "704.999"."""
    return f"{value:,}".replace(",", ".")


class Page(Protocol):
    """O que a interface precisa do navegador (o `GameDriver` cumpre)."""

    async def evaluate(
        self, script: str, arg: Any = None, wait_s: float = STEP_TIMEOUT_S
    ) -> Any: ...


@dataclass(frozen=True, slots=True)
class StepResult:
    ok: bool
    why: str = ""
    detail: str = ""
    # Modais desconhecidos que pararam o passo (só o `prepare` descreve), para o cérebro.
    modals: tuple[ModalInfo, ...] = ()


def _result(raw: Any) -> StepResult:
    if not isinstance(raw, dict):
        return StepResult(False, "resposta_invalida")
    detail = raw.get("detail")
    text = "; ".join(str(d) for d in detail) if isinstance(detail, list) else str(detail or "")
    unknown = raw.get("unknown")
    modals = tuple(
        info
        for info in (ModalInfo.from_raw(m) for m in (unknown if isinstance(unknown, list) else ()))
        if info is not None
    )
    return StepResult(bool(raw.get("ok")), str(raw.get("why") or ""), text[:600], modals)


class MarketUI:
    def __init__(self, page: Page, rules: Callable[[], list[list[str]]] = builtin_arg) -> None:
        self._page = page
        # Regras de modal em uso (as do código + as do cérebro), lidas a cada `prepare`.
        self._rules = rules

    async def _run(self, script: str, arg: dict[str, Any], budget_s: float) -> StepResult:
        """Um passo com prazo: o JS recebe `until` e o Python espera o prazo mais a folga."""
        until = int((time.time() + budget_s) * 1000)
        raw = await self._page.evaluate(script, {**arg, "until": until}, wait_s=budget_s + GRACE_S)
        return _result(raw)

    async def prepare(self, esc: bool = True) -> StepResult:
        """AFK: não mexe. Fecha o Jornal do login, os popups de POPUP_TITLES, os modais com regra
        (app/market/modals.py) e, com `esc`, o resto pelo clique e Esc (02/12): modal sem regra e
        janela que o robô não usa. O que sobrar (ou tudo, sem `esc`) para a olhada."""
        arg = {"benign": BENIGN_MODALS, "system": list(SYSTEM_WINDOWS), "own": list(MARKET_WINDOWS),
               "popups": POPUP_TITLES, "known": self._rules(), "esc": esc}  # fmt: skip
        return await self._run(PREPARE_JS, arg, READ_BUDGET_S)

    async def open_market(self) -> StepResult:
        return await self._run(OPEN_MARKET_JS, {}, READ_BUDGET_S)

    async def show_tab(self, name: str) -> StepResult:
        return await self._run(SHOW_TAB_JS, {"name": name}, READ_BUDGET_S)

    async def close_market(self) -> StepResult:
        return await self._run(CLOSE_MARKET_JS, {}, READ_BUDGET_S)

    async def post_exchange(self, selling: bool, diamonds: int, gold: int) -> StepResult:
        """Anuncia no câmbio (a janela do Mercado precisa estar aberta)."""
        unit = gold // diamonds
        arg = (
            {"side": "Diamante", "a": diamonds, "b": gold, "quote": br_number(unit)}
            if selling
            else {"side": "Ouro", "a": gold, "b": diamonds, "quote": br_number(unit)}
        )
        return await self._run(POST_EXCHANGE_JS, arg, ACT_BUDGET_S)

    async def cancel_exchange(
        self, selling: bool, diamonds: int, gold: int, max_rows: int = 1
    ) -> StepResult:
        """Cancela a ordem de câmbio que tem estes números em Minhas vendas. Com `max_rows` > 1
        (o robô tem tantas ordens iguais), cancela a primeira de até tantas linhas iguais."""
        if selling:
            arg: dict[str, Any] = {"prefix": f"{diamonds} Diamante", "total": br_number(gold)}
        else:
            arg = {"prefix": f"{br_number(gold)} Ouro", "total": f"/ {diamonds} /"}
        arg["maxRows"] = max_rows
        return await self._run(CANCEL_EXCHANGE_JS, arg, ACT_BUDGET_S)

    async def take_exchange(
        self, buying: bool, seller: str, diamonds: int, gold: int
    ) -> StepResult:
        """Toma a ordem de câmbio de `seller` pelo "Trocar" (a janela do Mercado precisa estar
        aberta). `buying`: leva a venda dele (recebe 💎, paga ouro); senão vende no lance dele
        (recebe ouro, paga 💎)."""
        dia, coin = br_number(diamonds), br_number(gold)
        arg = (
            {"side": "Comprar diamantes", "seller": seller, "get": dia, "pay": coin}
            if buying
            else {"side": "Vender diamantes", "seller": seller, "get": coin, "pay": dia}
        )
        return await self._run(TAKE_EXCHANGE_JS, arg, ACT_BUDGET_S)

    async def claim_mail(self) -> StepResult:
        return await self._run(CLAIM_MAIL_JS, {}, ACT_BUDGET_S)

    async def search_vitrine(self, name: str, coin: str = "Ouro") -> StepResult:
        """Busca `name` em "Menor preço"; `coin`: "Ouro" (só anúncios em ouro) ou "Todas"."""
        return await self._run(SEARCH_VITRINE_JS, {"name": name, "coin": coin}, READ_BUDGET_S)

    async def buy_listing(self, name: str, seller: str, unit: int, quantity: int) -> StepResult:
        """Compra `quantity` do anúncio de `seller` a `unit` cada (a busca da vitrine pelo nome
        já tem de estar na tela)."""
        arg = {"name": name, "seller": seller, "quote": br_number(unit), "quantity": quantity,
               "total": br_number(unit * quantity)}  # fmt: skip
        return await self._run(BUY_LISTING_JS, arg, ACT_BUDGET_S)

    async def search_orders(self, name: str, both: bool = False) -> StepResult:
        """Busca `name` nos pedidos abertos de todo mundo; `both` garante ouro e 💎 na lista (as
        insígnias e os núcleos). As chaves não usam: só se compram em ouro."""
        return await self._run(SEARCH_ORDERS_JS, {"name": name, "both": both}, READ_BUDGET_S)

    async def my_orders(self) -> StepResult:
        return await self._run(MY_ORDERS_JS, {}, READ_BUDGET_S)

    async def sell_item(
        self, name: str, unit: int, currency: str = GOLD, quantity: int | None = None
    ) -> StepResult:
        """Anuncia o item da mochila por 2 dias: `quantity` (ou tudo, sem ela) a `unit` cada, na
        moeda `currency`. Em 💎 confere no RESUMO o líquido depois da taxa arredondada."""
        coin = "Diamante" if currency == DIAMOND else "Ouro"
        receive = None
        if currency == DIAMOND and quantity:
            receive = br_number(diamond_net(unit * quantity))
        arg = {"name": name, "price": unit, "quote": br_number(unit), "currency": coin,
               "quantity": quantity, "receive": receive,
               "deposit": currency == DIAMOND}  # fmt: skip
        return await self._run(SELL_ITEM_JS, arg, ACT_BUDGET_S)

    async def cancel_listing(
        self, name: str, unit: int, quantity: int | None = None, max_rows: int = 1
    ) -> StepResult:
        """Tira o anúncio da vitrine. Com `quantity`, preço e quantidade conferidos como números
        inteiros na linha, e até `max_rows` linhas iguais (todas do robô)."""
        arg = {"name": name, "quote": br_number(unit), "quantity": quantity, "maxRows": max_rows}
        return await self._run(CANCEL_LISTING_JS, arg, ACT_BUDGET_S)

    async def new_request(self, name: str, unit: int, quantity: int) -> StepResult:
        arg = {"name": name, "price": unit, "quantity": quantity, "quote": br_number(unit)}
        return await self._run(NEW_REQUEST_JS, arg, ACT_BUDGET_S)

    async def cancel_request(self, name: str, unit: int) -> StepResult:
        return await self._run(CANCEL_REQUEST_JS, {"name": name, "quote": br_number(unit)},
                               ACT_BUDGET_S)  # fmt: skip

    async def probe_forms(self, order_item: str, sell_items: list[str]) -> dict[str, Any]:
        """A sonda devolve a descrição crua (vai para um arquivo do slot, não para o painel)."""
        until = int((time.time() + ACT_BUDGET_S) * 1000)
        arg = {"until": until, "orderItem": order_item, "sellItems": sell_items}
        raw = await self._page.evaluate(PROBE_FORMS_JS, arg, wait_s=ACT_BUDGET_S + GRACE_S)
        return raw if isinstance(raw, dict) else {"ok": False, "why": "resposta_invalida"}
