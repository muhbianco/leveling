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
    // Janela com moldura própria (`slWinOwn`, o livro das cartas, 28/12) usa o Esc para voltar uma
    // tela: a folha de filtros e as telas de dentro o engolem. O ✕ dela fecha de qualquer tela.
    if (open() && el.classList.contains('slWinOwn')) {
      const x = el.querySelector('.slWinClose');
      if (x) x.click();
      for (let i = 0; i < 20 && open(); i += 1) await sl(150);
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

# Vai para uma tela do Mercado pelo `data-tab`, trecho comum: precisa de `sl` e `until` no escopo.
#
# Desde 28/12 (panel-DmN2fkT_.js, `pi`): em cima ficam 4 abas `button.slTab[data-tab]` (a aberta tem
# `.slTabOn`): buy "Comprar", exchange "Câmbio", orders "Pedidos" e deals "Meus negócios". Dentro de
# "buy" e de "deals" cada tela é um `button.mkTelaBt[data-tab]` (a aberta tem `.on`), que só existe
# com a aba dele aberta; o conteúdo fica em `.mkTela`. O cliente antigo tinha uma `.slTab` por tela,
# achada pelo nome: continua valendo se o jogo voltar atrás.
#
# O jogo só consulta o servidor quando a tela é ABERTA: clicar na que já está aberta não faz nada
# (`s === o` nas abas, `i.get(t) === e` nas telas). Por isso `again`: se ela já está aberta, passa
# antes numa vizinha e volta, e o pedido sai de novo.
#
# `showScreen(w, id, {again, settle})` devolve {ok} ou {ok: false, why: 'sem_aba'}:
# - w: a janela `.slWin.slPanel-market`; id: showcase | skins | picks | history | exchange |
#   orders | mine | offers;
# - again: pede os dados de novo mesmo com a tela já aberta;
# - settle: espera até tantos ms a tela ser redesenhada depois do pedido (é a resposta chegando: ela
#   troca os nós da lista). Sem isso, a lista que aparece primeiro é a da última visita.
_SHOW_SCREEN = """
  const SCREENS = {
    showcase: ['buy', 'Vitrine'], skins: ['buy', 'Skins'], picks: ['buy', 'Picaretas'],
    history: ['buy', 'Histórico'], exchange: ['exchange', 'Câmbio'],
    orders: ['orders', 'Pedidos de compra'], mine: ['deals', 'Minhas vendas'],
    offers: ['deals', 'Minhas propostas'],
  };
  const showScreen = async (w, id, {again = false, settle = 0} = {}) => {
    const [group, label] = SCREENS[id] || ['', ''];
    if (!group) return {ok: false, why: 'sem_aba'};
    const tabs = () => [...w.querySelectorAll('.slTab')];
    const isNew = () => tabs().some((t) => t.dataset.tab === 'deals');
    const find = () => tabs().find((t) => (isNew() ? t.dataset.tab === group
      : (t.textContent || '').replace(/\\s+/g, ' ').trim().startsWith(label)));
    // O miolo da janela vem num arquivo à parte: com a CPU no teto as abas demoram.
    for (let k = 0; k < 40 && !find() && Date.now() < until; k += 1) await sl(250);
    const tab = find();
    if (!tab) return {ok: false, why: 'sem_aba'};
    const inner = isNew() && (group === 'buy' || group === 'deals');
    const sub = () => (inner ? w.querySelector('.mkTelaBt[data-tab="' + id + '"]') : null);
    const here = () => tab.classList.contains('slTabOn')
      && (!inner || (!!sub() && sub().classList.contains('on')));
    if (again && here()) {
      const near = inner ? [...w.querySelectorAll('.mkTelaBt')] : tabs();
      const other = near.filter((b) => b !== (sub() || tab) && !b.hidden);
      const away = other.find((b) => b.dataset.tab === 'orders') || other[0];
      if (away) away.click();
    }
    const asked = !here();
    if (!tab.classList.contains('slTabOn')) tab.click();
    if (inner && sub() && !sub().classList.contains('on')) sub().click();
    if (isNew() && !here()) return {ok: false, why: 'sem_aba'};
    const body = () => w.querySelector('.mkTela') || w;
    if (asked && settle) {
      let drawn = false;
      const eye = new MutationObserver(() => { drawn = true; });
      eye.observe(body(), {childList: true, subtree: true});
      const end = Math.min(until, Date.now() + settle);
      while (!drawn && Date.now() < end) await sl(100);
      eye.disconnect();
    }
    while (/carregando/i.test(body().textContent || '') && Date.now() < until) await sl(250);
    return {ok: true};
  };
"""

# O que o jogo escreve quando recusa uma ação do mercado (errors.market.*, errors.ratelimit.market_*,
# errors.inventory.* e errors.vip.* de 28/12; alguns vêm sem acento, por isso compara sem). Só as
# frases que garantem que nada foi feito: `refused(texto)`. O resto ("O servidor não respondeu a
# tempo.", "Conexão perdida.", "Erro interno", texto novo) não garante, e quem decide é a mensagem do
# protocolo. "Requisição inválida." também não: é o que o cliente escreve quando a resposta veio num
# formato que ele não conhece, com a ação feita. "Calma" só com a ação do mercado.
# `refused` só vale para o texto do nosso formulário, modal ou lista. Notificação solta da tela pode
# ser de outra área ("Saldo insuficiente no fundo da guilda."), então cada ação só lê nela o que o jogo
# manda para ela: `keepsIt`, o que um cancelamento recebe (vermelha); `taken`, quem perdeu a corrida
# pelo anúncio (amarela); `traded`, a compra que saiu (verde; a venda de uma ordem nossa também é). O
# jogo mostra uma notificação por vez: a nossa pode esperar 1,2 s atrás de outra.
# `watchNotices(cor)` devolve uma função com os avisos dessa cor que apareceram desde então; o repetido
# não abre outro, soma um "x2" no mesmo, por isso compara o texto de cada um.
_REFUSED = """
  const bare = (t) => (t || '').normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
  const refused = (t) => new RegExp([
    'calma . muit[ao]s (anuncios|cancelamentos|compras|acoes de pedido)', 'saldo insuficiente',
    'nada foi (comprado|trocado)', 'ja tem \\\\S+ (anuncios|pedidos)', 'alguem comprou (este|parte)',
    '(anuncio|pedido de compra) (ja (foi encerrado|fechou)|expirou|nao encontrado|invalido)',
    'so restam \\\\S+ unidades', 'so pode ser comprado inteiro', 'recurso vip', 'vip (pago|recebido)',
    'proprio (anuncio|pedido)', 'somente oferta', 'de garantia para anunciar', 'cambio invalido',
    'preco tem que', 'quantidade tem que', 'passa do limite', 'duracao invalida',
    'acao nao esta disponivel', 'nao pode ser pedido', 'escolha o nivel', 'pedidos de compra sao',
    'item (travado|vinculado)', 'nao esta na sua mochila', 'voce tem \\\\S+ unidades?, nao',
  ].join('|')).test(bare(t));
  const keepsIt = (t) => new RegExp([
    'calma . muit[ao]s (cancelamentos|acoes de pedido)', 'nao foi possivel encerrar', 'recurso vip',
    '(anuncio|pedido de compra) (ja (foi encerrado|fechou)|expirou|nao encontrado|invalido)',
  ].join('|')).test(bare(t));
  const taken = (t) => bare(t).includes('anuncio nao esta mais disponivel');
  const traded = (t) => /cambio concluido|compra feita/.test(bare(t));
  const watchNotices = (kind) => {
    const all = () => [...document.querySelectorAll('.slToast-' + kind)];
    const words = (e) => (e.textContent || '').replace(/\\s+/g, ' ').trim();
    const old = new Map(all().map((e) => [e, words(e)]));
    return () => all().filter((e) => old.get(e) !== words(e)).map(words);
  };
"""

# Ler e escrever na tela do câmbio, trecho comum do anunciar, do cancelar e do tomar.
# - `money`: um valor do jogo é sempre `.slMoney` (app-core, `ey`), com o número inteiro por extenso
#   ("7.170.000", nunca abreviado) e a moeda na classe (`slMoneyDia` | `slMoneyGold`).
# - `perGold`: o preço por 💎 que a tela mostra é arredondado (`Math.round(ouro / 💎)`, `gve`).
# Vai no começo do corpo da função: deixa a janela do Mercado em `w` e já recusa se ela não existe.
_TOOLS = (
    _REFUSED
    + """
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.textContent) || '').replace(/\\s+/g, ' ').trim();
  const said = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const br = (n) => String(n).replace(/\\B(?=(\\d{3})+$)/g, '.');
  const int = (t) => (/^\\d{1,3}([.]\\d{3})*$|^\\d+$/.test(t) ? Number(t.replace(/[.]/g, '')) : NaN);
  const money = (e) => {
    const m = e && (e.matches('.slMoney') ? e : e.querySelector('.slMoney'));
    return m ? {n: int(txt(m)), dia: m.classList.contains('slMoneyDia')} : {n: NaN, dia: false};
  };
  const isMoney = (e, n, dia) => { const m = money(e); return m.n === n && m.dia === dia; };
  const perGold = (gold, diamonds) => Math.round(gold / diamonds);
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
"""
)

# Os dois lados do câmbio são botões `.cbLadoBt` (`aria-pressed`): "Comprar diamantes" (as vendas
# dos outros, e o formulário "Comprar pelo meu preço") e "Vender diamantes" (os lances, e "Vender
# pelo meu preço"). O clique troca a lista e o formulário na hora. Precisa de `_TOOLS`.
_PICK_SIDE = """
  const pickSide = async (label) => {
    const find = () => [...w.querySelectorAll('button.cbLadoBt')].find((b) => txt(b).startsWith(label));
    for (let k = 0; k < 20 && !find() && Date.now() < until; k += 1) await sl(250);
    const on = () => !!find() && find().getAttribute('aria-pressed') === 'true';
    if (find() && !on()) { find().click(); await sl(300); }
    return on();
  };
"""

# O modal que o nosso clique abre. `openModal(click, ours)` clica e espera um modal novo que passe
# em `ours` (os que já estavam na tela não contam). `shut(m)` fecha sem confirmar: "Cancelar" ou
# "Manter" nas ações e, se ele não sair (com o pedido em andamento o "Cancelar" fica desligado), o
# clique no fundo `.slModalFundo`, que no jogo é sempre fechar sem fazer (app-core, `Qs` e `$z`).
# `strangers()` fecha pelo fundo o que apareceu no lugar do nosso, sem tocar em botão nenhum dele,
# e devolve os textos. Precisa de `_TOOLS`.
_OUR_MODAL = """
  const shut = async (m, buttons = true) => {
    const no = buttons && [...m.querySelectorAll('.slModalActions button')]
      .find((b) => /^(cancelar|manter)$/i.test(txt(b)) && !b.disabled);
    if (no) { no.click(); await sl(300); }
    const back = m.isConnected && m.closest('.slModalFundo');
    if (back) { back.click(); await sl(300); }
    return !m.isConnected;
  };
  const openModal = async (click, ours) => {
    const before = new Set(document.querySelectorAll('.slModal'));
    const fresh = () => [...document.querySelectorAll('.slModal')].filter((m) => !before.has(m));
    click();
    let md = null;
    // Pelo relógio, não por voltas: com a CPU no teto cada volta demora, e isto pode começar no
    // fim do prazo. O modal não depende do servidor, e tudo aqui cabe na folga do Python (GRACE_S).
    for (const end = Date.now() + 8000; !md && Date.now() < end;) {
      await sl(200);
      md = fresh().filter(vis).find(ours) || null;
    }
    const strangers = async () => {
      const seen = [];
      for (const m of fresh().reverse()) {
        const text = (said(m) || txt(m)).slice(0, 160);
        seen.push(text, (await shut(m, false)) ? 'fechou' : 'ficou_aberta');
      }
      return seen;
    };
    return {md, strangers};
  };
  const titled = (m, title) => txt(m.querySelector('.slModalTitle')) === title;
"""

# A janela aparece na hora com "Carregando…" (o CSS mostra "CARREGANDO…") e o miolo vem depois, num
# arquivo à parte: aberta de verdade é com as abas na tela. Se elas não vierem no prazo, fecha a
# janela: quem chama não fecha o que não abriu.
OPEN_MARKET_JS = (
    """async ({until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _OPEN_PANEL
    + _CLOSE_WIN
    + """  const opened = await openPanel('market', 'economy', /^Mercado/i);
  if (!opened.ok) return {ok: false, why: opened.why === 'sem_item' ? 'sem_mercado' : opened.why};
  const w = () => document.querySelector('.slWin.slPanel-market');
  const tabs = () => !!w() && !!w().querySelector('.slTab');
  while (w() && !tabs() && Date.now() < until) await sl(250);
  if (!tabs()) {
    const how = w() ? await closeWin(w()) : 'sumiu';
    return {ok: false, why: how === 'sumiu' ? 'sem_janela' : 'prazo', detail: ['sem abas', how]};
  }
  return {ok: true, detail: [opened.how]};
}"""
)

# Mostra uma tela do Mercado e faz o jogo pedir os dados dela de novo (o runner espera a mensagem:
# o book, "Minhas vendas" ou as últimas vendas), mesmo que ela já esteja aberta.
SHOW_TAB_JS = (
    """async ({name, until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};"""
    + _SHOW_SCREEN
    + """  return await showScreen(w, name, {again: true});
}"""
)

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

# Anunciar no câmbio pelo formulário `.cbForm` ("Vender pelo meu preço" | "Comprar pelo meu preço",
# conforme o lado). Desde 28/12 ele pede quantos 💎 (`.cbEntradaDima input`) e o preço de CADA 💎
# (`.cbEntradaOuro input`, que já vem com o melhor preço da hora); o jogo multiplica os dois e manda
# o total (`Qe`: na venda oferece os 💎 e pede o total; na compra oferece o total e pede os 💎), por
# 24 h. Então o total tem de ser múltiplo dos 💎: senão recusa antes de tocar na tela
# ('preco_quebrado'), em vez de anunciar um total arredondado.
# Antes do clique confere o título do lado, os dois campos e a frase "Você entrega X e recebe Y"
# (`.cbPreviaTroca`), cada valor como número inteiro e na moeda certa. É a mesma conta que o jogo
# manda. "Anunciar" (`.cbAnunciar`) envia direto, sem pergunta; desligado, o motivo está em
# `.cbMotivo`. O outro formulário da tela, "Comprar na hora" (`.cbPacote`), leva as ofertas mais
# baratas: não se toca nele.
POST_EXCHANGE_JS = (
    """async ({selling, diamonds, gold, until}) => {"""
    + _TOOLS
    + _SHOW_SCREEN
    + _PICK_SIDE
    + """  const unit = gold / diamonds;
  if (!Number.isSafeInteger(unit) || unit < 1 || !Number.isSafeInteger(diamonds) || diamonds < 1) {
    return {ok: false, why: 'preco_quebrado', detail: [br(gold) + ' / ' + diamonds]};
  }
  const shown = await showScreen(w, 'exchange');
  if (!shown.ok) return shown;
  if (!(await pickSide(selling ? 'Vender diamantes' : 'Comprar diamantes'))) return {ok: false, why: 'sem_lado'};
  const f = w.querySelector('.cbForm');
  if (!f) return {ok: false, why: 'sem_formulario'};
  const many = f.querySelector('.cbEntradaDima input.slInput');
  const each = f.querySelector('.cbEntradaOuro input.slInput');
  if (!many || !each) return {ok: false, why: 'sem_campos'};
  // Os campos ficam desligados enquanto o anúncio anterior não é respondido.
  for (let k = 0; k < 20 && many.disabled && Date.now() < until; k += 1) await sl(250);
  if (many.disabled) return {ok: false, why: 'sem_campos', detail: ['campos desligados']};
  setV(many, diamonds);
  await sl(200);
  setV(each, unit);
  await sl(500);
  const [give, get] = selling ? [diamonds, gold] : [gold, diamonds];
  const right = () => {
    const both = [...f.querySelectorAll('.cbPreviaTroca .slMoney')];
    return txt(f.querySelector('.cbTit')).startsWith(selling ? 'Vender pelo meu preço' : 'Comprar pelo meu preço')
      && int(many.value) === diamonds && int(each.value) === unit
      && both.length === 2 && isMoney(both[0], give, selling) && isMoney(both[1], get, !selling);
  };
  if (!right()) {
    return {ok: false, why: 'cotacao', detail: [said(f.querySelector('.cbPreviaTroca')) || 'sem a conta',
                                               many.value + ' x ' + each.value]};
  }
  const btn = f.querySelector('button.cbAnunciar');
  if (!btn || btn.disabled) {
    return {ok: false, why: 'sem_anunciar', detail: [said(f.querySelector('.cbMotivo')) || said(f.querySelector('.cbVip'))]};
  }
  // Passou do prazo: o Python já pode ter desistido; não anuncia mais.
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  btn.click();
  // O resultado vem pelo protocolo (`MarketCreated`). Aqui só espera o formulário voltar, para o
  // próximo anúncio, e lê o que o jogo escreveu se ele recusou (o clique apaga o erro anterior).
  for (const end = Date.now() + 6000; Date.now() < end;) {
    await sl(300);
    if (!many.disabled) break;
  }
  const no = said(f.querySelector('.mkErroTxt'));
  if (refused(no)) return {ok: false, why: 'recusado', detail: [no.slice(0, 160)]};
  return {ok: true, detail: no ? ['o jogo respondeu: ' + no.slice(0, 160)] : many.disabled ? ['sem resposta ainda'] : []};
}"""
)

# Cancelar uma ordem de câmbio pela linha de "Minhas vendas" (`.mkLinha.st-ativo`), que é a única
# tela com os totais exatos ("Seus anúncios", no câmbio, só mostra o preço arredondado por 💎).
# Desde 28/12 a ordem pode sair aos pedaços, e a linha mostra o que RESTA:
# - venda: nome "6 Diamantes" (`.mkLinhaNome`) e preço "4.314.000" em ouro (`.mkLinhaPreco`);
# - compra: nome "5.528.000 Ouro" e preço "8" em 💎;
# - se já trocou uma parte, `.mkVendidoParte`: "Vendido: 4 de 10 · recebido 2.876.000", e o "de 10"
#   é o tamanho com que ela foi criada (na moeda que ela oferece).
# A linha é da ordem pedida se foi criada com `offered` (o tamanho com que o robô a criou), está ao
# mesmo preço e não resta mais do que o pedido (pode ter trocado uma parte que o livro ainda não
# sabe).
# Só cancela com no máximo `maxRows` linhas assim (quantas o robô tem): uma igual do dono a mais
# deixa ambíguo. Entre as do robô, prefere a que resta exatamente o pedido.
# O "Cancelar" (`.mkCancelar`) abre "Cancelar anúncio?" — "<b>6 Diamantes</b> sai do mercado e volta
# para você.", botões "Manter" e "Cancelar anúncio" —, e só confirma se ele cita o nome da linha.
# Quem confirma é o protocolo; a recusa por escrito vem num aviso (`keepsIt`).
CANCEL_EXCHANGE_JS = (
    """async ({selling, diamonds, gold, offered, until, maxRows}) => {"""
    + _TOOLS
    + _SHOW_SCREEN
    + _OUR_MODAL
    + """  const shown = await showScreen(w, 'mine', {again: true, settle: 8000});
  if (!shown.ok) return shown;
  const asked = selling ? diamonds : gold;
  const read = (r) => {
    const name = txt(r.querySelector('.mkLinhaNome'));
    const m = name.match(selling ? /^([0-9.]+) Diamantes?$/ : /^([0-9.]+) Ouro$/);
    const price = money(r.querySelector('.mkLinhaPreco'));
    if (!m || price.dia === selling) return null;
    const left = int(m[1]);
    const part = r.querySelector('.mkVendidoParte');
    const of = part ? int((txt(part).match(/ de ([0-9.]+)(?![0-9.])/) || ['', ''])[1]) : left;
    const [dia, coin] = selling ? [left, price.n] : [price.n, left];
    if (!(dia > 0 && coin > 0 && of >= left)) return null;
    return {r, name, left, of, exact: dia === diamonds && coin === gold,
            samePrice: Math.abs(coin / dia - gold / diamonds) < 1};
  };
  const ours = (x) => x.of === offered && x.samePrice && x.left <= asked;
  const matching = () => [...w.querySelectorAll('.mkLinha.st-ativo')].map(read).filter((x) => x && ours(x));
  let rows = [];
  for (let k = 0; k < 12 && !rows.length; k += 1) {
    if (k) await sl(300);
    rows = matching();
    if (Date.now() > until) break;
  }
  // Sem prazo a lista pode nem ter chegado: não dá para dizer que a ordem não está nela.
  if (!rows.length) return {ok: false, why: Date.now() > until ? 'prazo' : 'nao_achei'};
  if (rows.length > Math.max(1, maxRows || 1)) return {ok: false, why: 'ambigua'};
  const row = rows.find((x) => x.exact) || rows[0];
  const btn = row.r.querySelector('button.mkCancelar');
  if (!btn || btn.disabled) return {ok: false, why: 'sem_cancelar'};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  const {md, strangers} = await openModal(() => btn.click(), (m) => titled(m, 'Cancelar anúncio?'));
  if (!md) {
    const seen = await strangers();
    return seen.length ? {ok: false, why: 'confirmacao_diferente', detail: seen} : {ok: false, why: 'sem_confirmacao'};
  }
  const cites = [...md.querySelectorAll('.slModalBody b')].some((b) => txt(b) === row.name);
  const yes = [...md.querySelectorAll('.slModalActions button')]
    .find((b) => txt(b) === 'Cancelar anúncio' && !b.disabled);
  if (!cites || !yes) {
    const text = said(md).slice(0, 160);
    return {ok: false, why: cites ? 'sem_confirmar' : 'confirmacao_diferente',
            detail: [text, (await shut(md)) ? 'fechou' : 'ficou_aberta']};
  }
  if (Date.now() > until) { await shut(md); return {ok: false, why: 'prazo'}; }
  const news = watchNotices('error');
  yes.click();
  // A recusa primeiro: a lista relida pode chegar junto com ela, já sem a linha.
  for (const end = Date.now() + 5000; Date.now() < end;) {
    await sl(200);
    const no = news().find(keepsIt);
    if (no) return {ok: false, why: 'recusado', detail: [no.slice(0, 160)]};
    if (matching().length < rows.length) break;
  }
  return {ok: true, detail: row.of > row.left ? ['restavam ' + br(row.left) + ' de ' + br(row.of)] : []};
}"""
)

# Tomar a ordem de outro jogador na lista do câmbio (ordem cruzada, 13/12; tela de 28/12).
# - Cada linha `.cbLista .cbLinha` (a nossa tem `.cbMinha`) junta as ofertas iguais do mesmo jogador
#   (quantas, em `.cbVezes`) e mostra o preço por 💎 ARREDONDADO (`.cbCelPreco`), os 💎 ("até 9" |
#   "só 1", `.cbCelQtd`), o nome (`.cbVendedor`) e o botão `.cbComprar` ("Comprar" | "Vender"), que
#   leva a mais antiga da linha; desligado sem saldo ou sem VIP (o motivo está no `title`). São 10
#   linhas por página (`.slPagBtn`); clicar em "Melhor preço" (o 1º de `.cbOrdem`) volta à 1ª.
# - Mais de 1💎: abre `.slModal.cbParte` com o vendedor, o campo de quantos 💎 (já no máximo que o
#   saldo cobre) e o resumo "Você recebe" | "Você paga" com os totais EXATOS; confirma no
#   `.mkComprar` "Comprar 9 diamantes". Escreve a quantidade pedida e só confirma se o resumo e o
#   botão dizem exatamente ela.
# - 1💎: abre a pergunta "Você recebe 1 e paga 725.000. Confirmar a troca?" (`.cbConfirma`), botão
#   "Comprar 1 diamante".
# - `offered`: quantos 💎 a oferta tem na lista, quando se quer só uma parte (sem ele, ela inteira).
# O resultado vem pelo protocolo (`MarketBought`: o id é o da oferta levada, com a quantidade e o
# total de verdade). Se o jogo recusar, ele escreve o motivo no próprio modal: fecha e conta.
TAKE_EXCHANGE_JS = (
    """async ({buying, seller, diamonds, gold, offered, until}) => {"""
    + _TOOLS
    + _SHOW_SCREEN
    + _PICK_SIDE
    + _OUR_MODAL
    + """  const shown = await showScreen(w, 'exchange', {again: true, settle: 4000});
  if (!shown.ok) return shown;
  const verb = buying ? 'Comprar' : 'Vender';
  if (!(await pickSide(verb + ' diamantes'))) return {ok: false, why: 'sem_lado'};
  const who = seller.replace(/\\s+/g, ' ').trim();
  const wanted = (r) => !r.classList.contains('cbMinha') && txt(r.querySelector('.cbVendedor')) === who
    && isMoney(r.querySelector('.cbCelQtd'), offered || diamonds, true)
    && isMoney(r.querySelector('.cbCelPreco'), perGold(gold, diamonds), false);
  const search = async () => {
    const first = w.querySelector('.cbOrdem button');
    if (first) first.click();
    for (let page = 0; page < 60; page += 1) {
      const hit = [...w.querySelectorAll('.cbLista .cbLinha')].find(wanted);
      if (hit) return hit;
      const next = [...w.querySelectorAll('.cbOfertas .slPagBtn')].pop();
      if (!next || next.disabled) return null;
      next.click();
      await sl(30);
    }
    return null;
  };
  let row = await search();
  for (let k = 0; k < 12 && !row && Date.now() < until; k += 1) { await sl(300); row = await search(); }
  if (!row) return {ok: false, why: Date.now() > until ? 'prazo' : 'nao_achei'};
  const btn = row.querySelector('button.cbComprar');
  if (!btn || btn.disabled) return {ok: false, why: 'sem_trocar', detail: [btn ? (btn.title || 'desabilitado') : 'sem botao']};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  const {md, strangers} = await openModal(() => btn.click(), (m) => titled(m, verb + ' diamantes')
    && (m.classList.contains('cbParte') || !!m.querySelector('.cbConfirma')));
  if (!md) {
    const seen = await strangers();
    return seen.length ? {ok: false, why: 'confirmacao_diferente', detail: seen} : {ok: false, why: 'sem_confirmacao'};
  }
  const part = md.classList.contains('cbParte');
  const field = md.querySelector('input.mkPrecoInput');
  if (part && field) { setV(field, diamonds); await sl(200); }
  const label = verb + ' ' + br(diamonds) + ' diamante' + (diamonds === 1 ? '' : 's');
  const yes = () => [...md.querySelectorAll('.slModalActions button')].find((b) => txt(b) === label && !b.disabled);
  const [get, pay] = buying ? [diamonds, gold] : [gold, diamonds];
  const cites = () => {
    const sums = part ? [...md.querySelectorAll('.mkResumo > span')].slice(0, 2)
      : [...md.querySelectorAll('.cbConfirma .slMoney')];
    if (sums.length !== 2 || !isMoney(sums[0], get, buying) || !isMoney(sums[1], pay, !buying)) return false;
    if (!part) return /^Você recebe .* e paga .*Confirmar a troca\\?$/.test(txt(md.querySelector('.cbConfirma')));
    return !!field && int(field.value) === diamonds
      && txt(sums[0]).startsWith('Você recebe') && txt(sums[1]).startsWith('Você paga')
      && [...md.querySelectorAll('.cbParteCab .mkChip')].some((c) => txt(c) === who);
  };
  if (!cites() || !yes()) {
    // O saldo cobre só uma parte da oferta: o jogo diz quanto e não deixa pedir mais.
    const short = md.querySelector('.cbParteSaldo:not([hidden])');
    const why = short ? 'quantidade' : cites() ? 'sem_confirmar' : 'confirmacao_diferente';
    const text = said(short || md).slice(0, 160);
    return {ok: false, why, detail: [text, (await shut(md)) ? 'fechou' : 'ficou_aberta']};
  }
  if (Date.now() > until) { await shut(md); return {ok: false, why: 'prazo'}; }
  const news = watchNotices('warning');
  const won = watchNotices('success');
  yes().click();
  const no = () => said(md.querySelector('.mkErroTxt'));
  for (const end = Date.now() + 6000; md.isConnected && !no() && Date.now() < end;) await sl(300);
  if (!md.isConnected) {
    // Outro jogador levou antes: o jogo fecha o modal e só avisa num amarelo. A pergunta de 1💎 fecha
    // no próprio clique, e a recusa aparece depois, no aviso ou em cima da lista de ofertas (o jogo
    // apaga dali o erro da troca anterior logo depois do clique: espera antes de ler).
    const listed = () => said(w.querySelector('.cbLista .mkErroTxt'));
    const told = () => news().find(taken) || (!part && refused(listed()) ? listed() : '');
    const done = () => won().some(traded);
    await sl(200);
    for (const end = Date.now() + (part ? 1500 : 4000); !told() && !done() && Date.now() < end;) await sl(200);
    return told() ? {ok: false, why: 'recusado', detail: [told().slice(0, 160)]} : {ok: true};
  }
  if (refused(no())) {
    const text = no().slice(0, 160);
    return {ok: false, why: 'recusado', detail: [text, ...((await shut(md)) ? [] : ['ficou_aberta'])]};
  }
  const told = no() ? 'o jogo respondeu: ' + no().slice(0, 160) : 'sem resposta ainda';
  return {ok: true, detail: [told, (await shut(md)) ? 'fechou' : 'ficou_aberta']};
}"""
)

# Correio, o começo de todo ciclo (regra do dono, 29/11): carta nova = algo vendeu, comprou,
# venceu ou voltou. Reivindica tudo de uma vez ("Reivindicar tudo"); uma a uma só se o botão não
# existir. Devolve `why`: nada | tudo | um_a_um | preso (há carta e nada para clicar), e em
# `detail` "mudou" ou "igual" (as pendentes depois do clique: o runner vê se a reivindicação andou),
# seguido das cartas que ficaram e por quê.
#
# Tela de 28/12 (panel-DQ57gv_W.js, `createMailPanel`): `.slWin.slPanel-mail` > `.slMail`, com
# `.slMailSummary` ("2 correspondências para reivindicar" ou "Nada para reivindicar" e o botão
# `button.slMailClaimAll`) e as cartas em `.slMailRow.slMailRowPending` / `.slMailRowClaimed`.
# - O jogo guarda o painel fechado e, ao reabrir, mostra a lista ANTIGA enquanto relê, com
#   `.slMailBusy` no `.slMail` e todo botão de carta desligado. O "preso" de 29/12 com só "✕" e
#   "Como funciona o Correio?" era isso: a lista ainda não tinha chegado. Pelo mesmo motivo, um
#   "Nada para reivindicar" antes de a lista chegar é o da visita anterior, e não vale.
# - Na primeira visita não há lista antiga: vêm os `.slMailSkeleton` ("Abrindo o Correio…"). Se a
#   leitura falha, a mesma frase fica no topo, com "Falha ao carregar." e "Tentar de novo".
# - Se a releitura falha, a lista antiga volta a parecer pronta e só um aviso diz
#   (`.slToast-error`, "O servidor não respondeu a tempo." ou "Conexão perdida."): aí a tela não vale.
# - Carta que chega com a janela aberta faz uma releitura sem sinal nenhum na tela, e o clique dado
#   nessa hora é ignorado. O clique que valeu liga o `.slMailBusy` na hora ("Reivindicando…").
# - Não há o que selecionar nem abrir. Ficam no correio, com o "Reivindicar tudo" ligado: a Bless
#   igual à que está ativa, a carta "Em análise" (`.slMailHeld`) e o que não coube na mochila
#   (`.slMailResultWarn`). O texto da janela muda nesses casos (a faixa "Nada foi reivindicado."),
#   por isso "mudou" compara as cartas, e não o texto.
CLAIM_MAIL_JS = (
    """async ({until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const raw = (e) => ((e && e.textContent) || '').replace(/\\s+/g, ' ').trim();"""
    + _OPEN_PANEL
    + _CLOSE_WIN
    + """  if (Date.now() > until) return {ok: false, why: 'prazo'};
  // Os avisos de erro do jogo que apareceram desde o começo. O repetido não abre outro: soma um
  // "x2" no mesmo, por isso guarda o texto de cada um.
  const errors = () => [...document.querySelectorAll('.slToast-error')];
  const old = new Map();
  const note = () => errors().forEach((t) => old.set(t, raw(t)));
  note();
  const fresh = () => errors().filter((t) => old.get(t) !== raw(t)).map(raw);
  const opened = await openPanel('mail', 'social', /^Correio/i);
  if (!opened.ok) return {ok: false, why: opened.why === 'sem_item' ? 'sem_correio' : opened.why};
  const w = document.querySelector('.slWin.slPanel-mail');
  const shutWin = async () => {
    const how = await closeWin(w);
    return how === 'x' ? [] : ['fechou: ' + how];
  };
  // Ainda sem lista, relendo ou recolhendo.
  const busy = () => {
    const box = w.querySelector('.slMail');
    return !box || box.classList.contains('slMailBusy') || !!box.querySelector('.slMailSkeletons');
  };
  const idle = async (limit) => {
    while (busy() && Date.now() < limit) await sl(200);
    return !busy();
  };
  const loadError = () => w.querySelector('.slMailState:not(.slMailEmpty)');
  await sl(600);
  let ready = await idle(until);
  for (let k = 0; k < 2 && ready && loadError() && Date.now() < until; k += 1) {
    const again = loadError().querySelector('button');
    if (!again) break;
    note();  // sem lista antiga na tela, o aviso desta tentativa já foi visto
    again.click();
    await sl(300);
    ready = await idle(until);
  }
  // Aviso de erro junto com a lista: pode ser a antiga, e não dá para saber. Fica para a próxima.
  if (!ready || loadError() || fresh().length) {
    const seen = ready ? 'o jogo não leu o correio' : 'a lista não chegou';
    return {ok: false, why: 'correio_lento', detail: [seen, ...fresh().slice(0, 2), ...(await shutWin())]};
  }
  const allBt = () => w.querySelector('button.slMailClaimAll');
  const rows = () => [...w.querySelectorAll('.slMailRowPending')];
  // Quantas faltam, contando as das outras páginas (a lista mostra 20 por página).
  const waiting = () => {
    const head = raw(w.querySelector('.slMailSummaryText strong'));
    const n = /^[\\d.]+/.exec(head);
    return n ? Number(n[0].replace(/[.]/g, '')) : /^Nada para reivindicar/i.test(head) ? 0 : rows().length;
  };
  const subject = (r) => raw(r.querySelector('.slMailSubject'));
  // A carta sem os textos que mudam sozinhos ("há 2 min", "Expira em 3 dias").
  const sign = (r) => [subject(r), (r.querySelector('.slMailWhen') || {}).title || '',
    raw(r.querySelector('.slMailContents')),
    [...r.querySelectorAll('.slMailContents [title]')].map((e) => e.title).join(',')].join('|');
  const picture = () => [waiting(), ...rows().map(sign)].join(' / ');
  // Clica e confere que o jogo aceitou o clique; sem isso, tenta de novo dentro do prazo.
  const press = async (find) => {
    for (let k = 0; k < 40 && Date.now() < until; k += 1) {
      const b = find();
      if (b && !b.disabled) {
        b.click();
        if (busy()) return true;
      }
      await sl(300);
    }
    return false;
  };
  // Depois do clique a resposta vem mesmo além do prazo (a folga do Python cobre).
  const answerBy = until + 8000;
  const before = picture();
  let mode = 'nada';
  let answered = true;
  if (waiting() > 0) {
    if (Date.now() > until) {
      await shutWin();
      return {ok: false, why: 'prazo'};
    }
    if (allBt()) {
      if (!(await press(allBt))) {
        return {ok: false, why: 'correio_lento', detail: ['o Reivindicar tudo não respondeu', ...(await shutWin())]};
      }
      mode = 'tudo';
      answered = await idle(answerBy);
    } else {
      mode = 'preso';
      const tried = new Set();  // a que não sai não recebe o segundo clique
      for (let pass = 0; pass < 30 && answered && Date.now() < until; pass += 1) {
        const row = rows().find((r) => {
          const b = r.querySelector('button.slMailClaimBtn');
          return b && !b.disabled && !tried.has(sign(r));
        });
        if (!row) break;
        const mark = sign(row);
        const same = () => rows().filter((r) => sign(r) === mark);
        const count = same().length;
        if (!(await press(() => same().length && same()[0].querySelector('button.slMailClaimBtn')))) break;
        mode = 'um_a_um';
        answered = await idle(answerBy);
        if (same().length >= count) tried.add(mark);
      }
    }
  }
  const moved = picture() !== before;
  const notes = [];
  if (!answered) notes.push('o jogo não respondeu');
  notes.push(...fresh().slice(0, 2));
  if (mode !== 'nada') {
    const why = (r) => {
      const pills = [...r.querySelectorAll('.slMailContents > *')];
      if (r.querySelector('.slMailHeld')) return raw(r.querySelector('.slMailHeld'));
      if (r.classList.contains('slMailRowDeath')) return 'aviso de morte na Praça';
      if (pills.length && pills.every((p) => p.classList.contains('slMailGrant'))) return pills.map(raw).join(', ');
      return pills.length ? 'com itens ou moeda' : 'sem anexo';
    };
    if (w.querySelector('.slMailResultWarn')) notes.push('mochila cheia');
    const left = rows();
    if (left.length) {
      notes.push('ficou: ' + left.slice(0, 4).map((r) => subject(r) + ' (' + why(r) + ')').join(', ')
        + (waiting() > 4 ? ' e mais ' + (waiting() - 4) : ''));
    }
    if (mode === 'preso') {
      const labels = [...w.querySelectorAll('button')].filter((b) => vis(b) && !b.disabled).map(raw);
      notes.push('botões: ' + [...new Set(labels)].slice(0, 12).join(' | '));
    }
  }
  return {ok: true, why: mode, detail: [moved ? 'mudou' : 'igual', ...notes, ...(await shutWin())]};
}"""
)

# --- materiais (F3/F4, 30/11): portados do rt.js da trade 1, que anunciou Pedra e pediu chave ao
# vivo de 21 a 27/11 (mkCriarBt, .mkModalCard, .mkBuscaInput, .mkPrecoInput, "Máx", "2 DIAS",
# "CONFIRMAR ANÚNCIO"; "NOVO PEDIDO", .mkOpcao, "PUBLICAR PEDIDO"; "Meus pedidos" com "Retido").
# A tela só dispara a busca: o que ela devolve (MarketPage, MarketOrderPage, MarketMyOrders) vem
# pelo protocolo. Nas ações, o RESUMO tem de mostrar o preço antes do clique final; senão, cancela.

# Vitrine (cliente de 28/12, lido em panel-DmN2fkT_.js e na tela em 29/12): agora fica em Comprar
# (`button.slTab[data-tab="buy"]`) → Vitrine (`button.mkTelaBt[data-tab="showcase"]`). O que mudou:
# - não há botão de buscar: o jogo busca 350 ms depois da última letra, e só se o texto mudou.
#   Clicar na aba já aberta também não busca mais. Por isso o mesmo nome duas vezes seguidas passa
#   pelo texto vazio, senão não traria página nova;
# - a moeda foi para dentro de "Filtros" (`button.mkFiltroBt`): `.mkSegMoedas` com o texto "Todas" e
#   os botões com a imagem "Ouro" e "Diamante";
# - cada filtro ligado vira uma etiqueta na barra (`.mkAtivos button.mkAtivo`; a da moeda tem a
#   imagem dela), e "Remover todos os filtros" (`.mkResInfo button.mkLink`) limpa filtros, moeda e
#   texto, mas não a categoria nem a ordem. Em Sombras e Cartas o filtro de classe fica guardado sem
#   aparecer no "Remover todos": a categoria volta para "Todos" antes;
# - ORDENAR (`.mkOrdem select`) só ganha "Menor preço" quando a configuração do mercado chega.
# As etiquetas dizem o que está ligado de verdade: se sobrar uma que o robô não pediu (em 30/11 era
# "LEVEL mín 4", que esconde chave e Pedra), a leitura não vale (`filtro_preso`).
# `why` = "ordenado" quando a 1ª página traz os mais baratos em ouro; sem a ordem ou sem a moeda,
# "sem_ordem" (com as duas moedas juntas, os preços em 💎 tomariam a 1ª página); "vazio" quando a tela
# não mostrou nenhum anúncio.
# Cada passo espera a resposta do anterior (`.mkGrade[aria-busy]`) e só volta quando a busca pedida
# terminou na tela: o feed lê toda página que chega, e a atrasada (o mercado inteiro, o nome anterior)
# passaria por cima da certa. Os cartões do BUY_LISTING_JS também já estão prontos.
# Só mexe no filtro, na moeda e na ordem que não estiverem certos: cada um traz o mercado inteiro de
# novo, e com a CPU da hel1 no teto a busca que refazia tudo levava de 15 a 30 s (29/12).
SEARCH_VITRINE_JS = """async ({name, until}) => {
  const coin = 'Ouro';
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.textContent) || '').replace(/\\s+/g, ' ').trim();
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const waitFor = async (get, ms) => {
    const end = Math.min(until, Date.now() + ms);
    while (!get() && Date.now() < end) await sl(150);
    return get();
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  // A janela abre com "Carregando…" e as abas vêm depois.
  const tab = await waitFor(() => w.querySelector('button.slTab[data-tab="buy"]'), 10000);
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  const screen = await waitFor(() => w.querySelector('button.mkTelaBt[data-tab="showcase"]'), 5000);
  if (!screen) return {ok: false, why: 'sem_aba'};
  screen.click();
  const inp = await waitFor(() => [...w.querySelectorAll('.mkCorpo .mkBusca input.mkBuscaInput')].find(vis), 5000);
  const grid = w.querySelector('.mkCorpo .mkGrade');
  if (!inp || !grid) return {ok: false, why: 'sem_busca'};
  const cheapest = () => {
    for (const sel of [...w.querySelectorAll('.mkOrdem select')].filter(vis)) {
      const opt = [...sel.options].find((o) => /^Menor pre[çc]o$/i.test(o.text.trim()));
      if (opt) return {sel, opt};
    }
    return null;
  };
  await waitFor(cheapest, 8000);
  const busy = () => grid.getAttribute('aria-busy') === 'true';
  // Passou do prazo: não clica em mais nada (cada passo daqui manda uma busca ao jogo).
  const late = () => Date.now() > until;
  const calm = async () => {
    for (const t = Date.now(); !busy() && Date.now() - t < 500;) await sl(50);
    while (busy() && !late()) await sl(100);
  };
  const tooLate = {ok: false, why: 'prazo'};
  await calm();
  if (late()) return tooLate;
  // Sempre procurados de novo: cada clique redesenha a barra.
  const category = () => [...w.querySelectorAll('button.mkCat')].filter(vis);
  const all = category().find((b) => txt(b) === 'Todos');
  if (all && !all.classList.contains('on')) { all.click(); await calm(); }
  if (late()) return tooLate;
  const chips = () => [...w.querySelectorAll('.mkAtivos button.mkAtivo')].filter(vis);
  const coinOf = (e) => { const i = e.querySelector('img[alt]'); return i ? i.alt : ''; };
  const extra = () => chips().filter((c) => !coinOf(c) || coinOf(c) !== coin);
  const clear = extra().length ? [...w.querySelectorAll('.mkResInfo button.mkLink')].find(vis) : null;
  if (clear) { clear.click(); await calm(); }
  for (let k = 0; k < 6 && extra().length && !late(); k += 1) { extra()[0].click(); await calm(); }
  if (late()) return tooLate;
  const coinOn = () => chips().some((c) => coinOf(c) === coin);
  if (!coinOn()) {
    const filters = [...w.querySelectorAll('button.mkFiltroBt')].find(vis);
    const opened = !!filters && filters.getAttribute('aria-expanded') !== 'true';
    if (opened) { filters.click(); await sl(300); }
    const seg = [...w.querySelectorAll('.mkSegMoedas button.mkSegMoeda')].find((b) => coinOf(b) === coin);
    if (seg) { seg.click(); await calm(); }
    if (opened) { filters.click(); await sl(200); }
  }
  if (late()) return tooLate;
  const on = category().find((b) => b.classList.contains('on'));
  const left = [...extra().map((c) => txt(c.querySelector('span') || c)), ...(on && txt(on) !== 'Todos' ? [txt(on)] : [])];
  if (left.length) return {ok: false, why: 'filtro_preso', detail: left};
  const order = cheapest();
  if (order && order.sel.value !== order.opt.value) {
    order.sel.value = order.opt.value;
    order.sel.dispatchEvent(new Event('change', {bubbles: true}));
    await calm();
  }
  const sorted = !!order && order.sel.value === order.opt.value;
  // O jogo só manda a busca 350 ms depois de digitar, e só se o texto mudou.
  if (inp.value.trim() === name) {
    if (Date.now() + 500 > until) return tooLate;
    setV(inp, '');
    await calm();
  }
  // A busca começou: a grade fica ocupada de novo depois do texto. O observador vê a passagem mesmo
  // quando ela dura menos que uma espera daqui (e não a confunde com a busca anterior ainda aberta).
  let started = false;
  const watch = new MutationObserver(() => { if (busy()) started = true; });
  watch.observe(grid, {attributes: true, attributeFilter: ['aria-busy']});
  if (Date.now() + 500 > until) return tooLate;
  setV(inp, name);
  while (!(started && !busy()) && Date.now() < until) await sl(100);
  // Vazia pode ser a busca anterior repetida nesses 350 ms (o dono na tela remota): espera a nossa
  // sair e responder antes de acreditar. Com anúncio na grade, o runner confere o nome da página.
  if (started && !grid.querySelector('button.mkCard')) {
    await sl(400);
    while (busy() && Date.now() < until) await sl(100);
  }
  watch.disconnect();
  if (!started || busy()) return {ok: false, why: 'prazo'};
  const failed = [...w.querySelectorAll('.mkCorpo .mkErro')].find(vis);
  if (failed) return {ok: false, why: 'sem_resposta', detail: [txt(failed.querySelector('.mkErroTxt') || failed)]};
  const cards = grid.querySelectorAll('button.mkCard').length;
  return {ok: true, why: !cards ? 'vazio' : sorted && coinOn() ? 'ordenado' : 'sem_ordem',
          detail: [coinOn() ? coin : 'moeda?', String(cards)]};
}"""

# Comprar um anúncio da vitrine (só chave de Pedra abaixo do teto; G6), na tela de 28/12 (lida em
# panel-DmN2fkT_.js e na tela em 29/12). Tudo se confere pelo elemento certo e pelo valor inteiro,
# nunca por trecho do texto do modal (o rodapé traz também "Seu saldo", que pode conter o total):
# - cartão `.mkGrade button.mkCard` (o nosso tem `.mkCardMeu`): `.mkCardNome` "<nome>" ou "<nome>
#   (sinal de vezes)<quantidade>", `.mkCardPreco` com o preço de um e `.mkCardPe i span` com o
#   vendedor. Do mesmo vendedor no mesmo preço vale o 1º, como o `_buyable` do runner espera;
# - todo valor em ouro vem em `.slMoneyGold` (em 💎, `.slMoneyDia`), sempre por extenso
#   ("3.200.000");
# - o detalhe (`.slModal.mkModalCard`) abre na hora com "Carregando…" e o nome entra no título
#   (`.mkDetNome`) quando o jogo responde; se o anúncio acabou, o jogo fecha o modal sozinho;
# - vendedor em `.mkDetMeta b`; quantidade em `input.mkQtdCompra` (com `max`), que não existe no
#   anúncio de uma unidade só;
# - a palavra TOTAL saiu: o rodapé `.mkPeTotal` tem `.mkTotal` "665.000" e "7 (vezes) 95.000 cada";
# - `.mkComprar` diz "Comprar 7" (ou "Comprar", com uma unidade; "Saldo insuficiente" sem ouro). No
#   anúncio "Somente oferta" o mesmo botão faz uma proposta: o rótulo tem de ser o de comprar;
# - o clique redesenha o MESMO modal: `.mkConfirma` "Deseja comprar <nome> (vezes)7 por 665.000?" no
#   lugar do rodapé, "Voltar" e outro `.mkComprar`, "Confirmar compra". Só confirma se a pergunta
#   traz o nome, a quantidade e o total exatos em ouro. Um modal novo no meio também não confirma.
# Fechar: "Fechar" (na confirmação, "Voltar" antes). O ✕ do modal não existe mais; o que sobra fecha
# pelo clique no fundo dele (`.slModalFundo`, que fecha só aquele modal) e, por último, pelo Esc.
BUY_LISTING_JS = (
    """async ({name, seller, quote, quantity, total, until}) => {"""
    + _REFUSED
    + """
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.textContent) || '').replace(/\\s+/g, ' ').trim();
  const seen = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const gold = (e) => txt(e && e.querySelector('.slMoneyGold'));
  const br = (n) => String(n).replace(/\\B(?=(\\d{3})+$)/g, '.');
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  // Nome exato (a quantidade do anúncio, "\\u00d740", pode vir junto), preço em ouro e vendedor.
  const nameOk = (t) => t === name || (t.startsWith(name + ' \\u00d7') && /^[\\d.]+$/.test(t.slice(name.length + 2)));
  const find = () => [...w.querySelectorAll('.mkGrade button.mkCard')].filter(vis).find((c) =>
    !c.classList.contains('mkCardMeu') && nameOk(txt(c.querySelector('.mkCardNome')))
    && gold(c.querySelector('.mkCardPreco')) === quote && txt(c.querySelector('.mkCardPe i span')) === seller);
  // A busca acabou de voltar: com a CPU cheia, a grade pode ainda estar se desenhando.
  let card = find();
  for (let i = 0; i < 10 && !card && Date.now() < until; i += 1) { await sl(300); card = find(); }
  if (!card) return {ok: false, why: 'nao_achei'};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  const modals = () => [...document.querySelectorAll('.slModal')].filter(vis);
  const before = new Set(modals());
  card.click();
  let md = null;
  for (let i = 0; i < 10 && !md; i += 1) {
    md = modals().find((m) => m.classList.contains('mkModalCard') && !before.has(m)) || null;
    if (!md) await sl(200);
  }
  if (!md) return {ok: false, why: 'sem_detalhe'};
  const open = () => md.isConnected && vis(md);
  const button = (re) => [...md.querySelectorAll('button')].filter(vis).find((b) => re.test(txt(b)) && !b.disabled);
  const gone = async () => { for (let k = 0; k < 6 && open(); k += 1) await sl(100); return !open(); };
  const shut = async () => {
    const back = open() && !button(/^fechar$/i) && button(/^voltar$/i);
    if (back) { back.click(); await sl(300); }
    const close = open() && button(/^fechar$/i);
    if (close) { close.click(); await gone(); }
    const fundo = open() && md.closest('.slModalFundo');
    if (fundo) { fundo.click(); await gone(); }
    if (open()) {
      window.dispatchEvent(new KeyboardEvent('keydown', {key: 'Escape', bubbles: true, cancelable: true}));
      await gone();
    }
    return !open();
  };
  const refuse = async (why, detail) => {
    const closed = await shut();
    return {ok: false, why, detail: [...(detail || []), ...(closed ? [] : ['ficou_aberta'])]};
  };
  // O nome no título diz que o detalhe chegou (o jogo desiste sozinho em 15 s e mostra `.mkErro`).
  const title = () => md.querySelector('.slModalTitle .mkDetNome');
  while (open() && !title() && !md.querySelector('.mkErro') && Date.now() < until) await sl(200);
  if (!open() || txt(title()) !== name) return refuse('sem_detalhe', [seen(md).slice(0, 80)]);
  if (txt(md.querySelector('.mkDetMeta b')) !== seller) return refuse('outro_vendedor');
  const foot = () => md.querySelector('.slModalActions .mkPeTotal');
  const qty = md.querySelector('input.mkQtdCompra');
  if (!qty && quantity !== 1) return foot() ? refuse('menos_disponivel', ['1']) : refuse('sem_quantidade');
  if (qty) {
    if (!(Number(qty.max) >= quantity)) return refuse('menos_disponivel', [String(qty.max)]);
    setV(qty, quantity);
    await sl(400);
  }
  // "665.000" e "7 (vezes) 95.000 cada"; com uma unidade só, a segunda linha não existe.
  const sum = foot() && gold(foot().querySelector('.mkTotal'));
  const each = [...((foot() && foot().querySelectorAll('small')) || [])]
    .map((e) => ({count: (/^([\\d.]+) \\u00d7 /.exec(txt(e)) || [])[1], unit: gold(e)})).find((x) => x.count);
  const count = each ? Number(each.count.replace(/\\./g, '')) : 0;
  const mathOk = sum === total && (qty ? String(qty.value) === String(quantity) && count === quantity && each.unit === quote
    : !each && total === quote);
  if (!mathOk) return refuse('total', [seen(foot()).slice(0, 80), qty ? String(qty.value) : '1']);
  const buy = md.querySelector('.slModalActions button.mkComprar');
  const label = txt(buy).replace(/\\./g, '').toLowerCase();
  if (!buy || buy.disabled || label !== (qty ? 'comprar ' + quantity : 'comprar')) {
    return refuse('sem_comprar', [txt(buy), ...(buy && buy.title ? [buy.title.slice(0, 120)] : [])]);
  }
  if (Date.now() > until) return refuse('prazo');
  buy.click();
  const newModal = () => modals().filter((m) => m !== md && !before.has(m)).pop();
  const ask = () => md.querySelector('.slModalActions .mkConfirma');
  for (let k = 0; k < 20 && Date.now() < until; k += 1) {
    await sl(300);
    if (!open() || ask() || newModal()) break;
  }
  // Fechou sem perguntar: pode ter comprado; quem diz é o protocolo (MarketBought).
  if (!open()) return {ok: true, detail: ['sem_confirmacao']};
  if (!ask() && !newModal()) return refuse('sem_resposta');
  const step = newModal() || md;
  const question = ask() && ask().querySelector('p');
  const cites = step === md && !!question && /^deseja comprar /i.test(txt(question))
    && txt(question.querySelector('b')) === name + (qty ? ' \\u00d7' + br(quantity) : '') && gold(question) === total;
  const confirm = button(/^confirmar compra$/i);
  const ready = !!confirm && confirm !== buy && confirm.classList.contains('mkComprar') && !!button(/^voltar$/i);
  if (!cites || !ready) {
    const labels = [...step.querySelectorAll('button')].filter(vis).map(txt).slice(0, 6).join(' | ');
    const said = seen(step === md ? ask() : step).slice(0, 160);
    const closed = await shut();
    return {ok: false, why: cites ? 'sem_confirmar' : 'confirmacao_diferente',
            detail: [labels, said, closed ? 'fechou' : 'ficou_aberta']};
  }
  if (Date.now() > until) return refuse('prazo');
  const news = watchNotices('warning');
  const won = watchNotices('success');
  confirm.click();
  // O modal fecha sozinho quando o jogo responde; se recusar, fica com o motivo em `.mkErro`. O
  // resultado vem pelo protocolo (MarketBought), e a janela não pode ficar aberta. Espera até 12 s
  // (cabe na folga do Python, mesmo com o clique no fim do prazo).
  const end = Date.now() + 12000;
  while (open() && !md.querySelector('.mkErro') && Date.now() < end) await sl(300);
  // Outro jogador comprou antes: o jogo fecha o modal e só avisa num amarelo.
  const lost = () => (open() ? '' : news().find(taken) || '');
  const done = () => won().some(traded);
  for (const lim = Date.now() + 1500; !open() && !lost() && !done() && Date.now() < lim;) await sl(100);
  if (lost()) return {ok: false, why: 'recusado', detail: [lost().slice(0, 160)]};
  const error = open() ? txt(md.querySelector('.mkErro .mkErroTxt')) : '';
  if (refused(error)) return refuse('recusado', [error.slice(0, 160)]);
  const closed = await shut();
  return {ok: true, detail: ['confirmou', ...(error ? ['o jogo respondeu: ' + error] : []), ...(closed ? [] : ['ficou_aberta'])]};
}"""
)

# A tela nova, lida no bundle público (create-DTCvkPoj.js, funções `pt` = aba e `gt` = formulário;
# as abas em panel-DmN2fkT_.js) e conferida na conta do dono em 29/12:
# - a aba é `button.slTab[data-tab="orders"]` ("Pedidos", era "Pedidos de compra") e desenha um
#   `.mkPedidos` que o jogo guarda entre uma abertura e outra, com a lista escolhida e o texto da
#   última busca;
# - em cima (`.mkPedidosTopo`), "Pedidos abertos" e "Meus pedidos" são `button.mkSegBt` (`.on` na
#   lista escolhida) e "+ Novo pedido" é `button.mkNovoPedido` (desabilitado sem VIP);
# - a lista é `.mkMinhas`. O jogo põe nela a classe `mkCarregando` no mesmo instante em que pede ao
#   servidor e tira quando a resposta chega, já descartando a de um pedido anterior. Resposta com
#   erro (15 s sem resposta é "O servidor não respondeu a tempo.") deixa a lista VELHA na tela com um
#   `.mkErro` em cima;
# - cada pedido é `.mkLinha.mkPedidoLinha` (`.fechado` nos encerrados): nome em `.mkLinhaNome` (com
#   "· nível" quando o item tem), preço em `.mkLinhaPreco .slMoney` (`.slMoneyGold` ou `.slMoneyDia`),
#   "Retido: N" em `.mkRetido` e `button.mkCancelar` nos nossos abertos.
#
# A lista vazia que não era vazia (27/12, com 5 pedidos abertos; refeito na bancada em 29/12): abrir a
# aba refaz a busca ANTERIOR, e só depois sai a do nome digitado. O script antigo esperava 1,2 s e
# voltava; com o jogo lento (mais de 0,8 s), a única resposta que tinha chegado era a da busca
# anterior, e se ela não tinha pedidos o keeper aceitava a página vazia dela. Agora uma busca só sai
# depois da resposta da outra, e o script só volta com a resposta da busca certa na tela, dizendo se
# ela veio com pedidos ("lista") ou sem ("vazio").
#
# Trecho comum aos quatro scripts; precisa de `until`. `vis` e `sl` ficam aqui para o _ESC_CLOSE.
_ORDERS_SCREEN = """
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const txt = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  // O CSS do jogo põe alguns rótulos em maiúsculas (e o `innerText` acompanha): compara sem caixa.
  const same = (e, label) => txt(e).toLowerCase() === label.toLowerCase();
  const on = (b) => !!b && b.classList.contains('on');
  const fail = (why, detail) => ({ok: false, why, detail: detail || []});
  const market = document.querySelector('.slWin.slPanel-market');
  const panel = () => (market ? [...market.querySelectorAll('.mkPedidos')].find(vis) : null) || null;
  const seg = (box, label) => (panel() ? [...panel().querySelectorAll(box + ' button.mkSegBt')] : [])
    .find((b) => vis(b) && same(b, label)) || null;
  const list = () => (panel() ? panel().querySelector('.mkMinhas') : null);
  const loading = () => !!list() && list().classList.contains('mkCarregando');
  const error = () => txt(list() && list().querySelector('.mkErroTxt'));
  // Espera a resposta do jogo; verdadeiro só com a lista dela na tela (sem erro e sem prazo vencido).
  const settled = async () => {
    while (loading() && Date.now() < until) await sl(150);
    return !!list() && !loading() && !list().querySelector('.mkErro, .mkVazioCarregando');
  };
  // Abre a aba Pedidos na lista `label` (sem ela, na que estiver). Trocar de aba ou de lista já pede a
  // lista ao jogo; se ela já estava escolhida nada sairia, então com `fresh` vai à outra e volta.
  const openOrders = async (label, fresh) => {
    if (!vis(market)) return fail('sem_janela');
    const tab = () => market.querySelector('button.slTab[data-tab="orders"]')
      || [...market.querySelectorAll('button.slTab')].find((t) => /^pedidos/i.test(txt(t)));
    // A janela pode ainda estar em "Carregando…" (as abas chegam com o pedaço do painel).
    const limit = Math.min(until, Date.now() + 15000);
    while (!tab() && Date.now() < limit) await sl(250);
    if (!tab()) return fail('sem_aba');
    if (!tab().classList.contains('slTabOn') || !panel()) tab().click();
    while (!panel() && Date.now() < limit) await sl(150);
    if (!panel()) return fail('sem_aba');
    if (!label) return null;
    const view = () => seg('.mkPedidosTopo', label);
    if (!view()) return label === 'Meus pedidos' ? fail('sem_meus_pedidos') : fail('sem_aba');
    if (fresh && on(view()) && !loading()) {
      const other = [...panel().querySelectorAll('.mkPedidosTopo button.mkSegBt')].find((b) => !on(b));
      if (other) other.click();
    }
    if (!on(view())) view().click();
    return on(view()) ? null : fail('sem_aba');
  };
"""

# Só dos dois scripts que agem (publicar e cancelar): digitar, ler a recusa do jogo e fechar o modal.
_ORDERS_ACT = (
    _ESC_CLOSE
    + _REFUSED
    + """
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
    inp.dispatchEvent(new Event('change', {bubbles: true}));
  };
  const ownTitle = (m) => ((m.querySelector(':scope > .slModalTitle') || {}).textContent || '')
    .replace(/\\s+/g, ' ').trim();
  const shown = () => [...document.querySelectorAll('.slModal')].filter(vis);
  // O clique abriu outra coisa no lugar do modal esperado: fecha pelo Esc o que não estava lá antes.
  const closeNew = async (before) => {
    for (const m of shown().filter((x) => !before.has(x)).reverse()) await escClose(m);
  };
  // Fecha o modal que o script abriu pelo botão de desistir dele; se ficar, pelo Esc do jogo.
  const giveUp = async (md, label) => {
    const b = [...md.querySelectorAll('.slModalActions button')].find((x) => same(x, label) && !x.disabled);
    if (b) b.click();
    for (let i = 0; i < 10 && vis(md); i += 1) await sl(150);
    if (vis(md)) await escClose(md);
  };
"""
)

# Pedidos abertos de todo mundo, buscando pelo nome do item, só os em ouro (o robô não compra com 💎).
# A busca é `.mkPedidosBarra input.mkBuscaInput`: o jogo busca 0,4 s depois da última tecla ou na hora
# com o Enter, que é o usado aqui, porque pede sempre, mesmo com o texto igual ao da busca anterior. O
# Enter vai só para o campo (sem subir: na janela do jogo ele abre o chat). A moeda é `.mkSegMoedas`
# ("Ouro e diamante", "Ouro", "Diamante") e o jogo lembra a escolhida: em "Diamante" a lista viria
# vazia com pedidos em ouro abertos. `why` = "lista" ou "vazio" (a tela mostrou a resposta desta
# busca), e o detalhe é o número de linhas (a página traz até 24, os mais caros primeiro).
SEARCH_ORDERS_JS = (
    """async ({name, until}) => {"""
    + _ORDERS_SCREEN
    + """
  const bad = await openOrders('Pedidos abertos', false);
  if (bad) return bad;
  // A resposta da busca que a aba refez sai antes: o feed lê toda página que chega, até a dela.
  await settled();
  const gold = () => seg('.mkSegMoedas', 'Ouro');
  if (gold() && !on(gold())) {
    gold().click();
    if (!on(gold())) return fail('sem_moeda');
    await settled();
  }
  const box = () => (panel() ? [...panel().querySelectorAll('.mkPedidosBarra input.mkBuscaInput')].find(vis) : null);
  if (!box()) return fail('sem_busca');
  let done = false;
  for (let turn = 0; turn < 2 && !done; turn += 1) {
    if (turn) {
      if (!/^calma/i.test(error()) || Date.now() + 5000 > until) break;
      await sl(3000);  // o limite de buscas seguidas passa com uma pausa; o resto fica para a próxima olhada
    }
    const inp = box();
    if (!inp) return fail('sem_busca');
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(inp, name);
    inp.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', code: 'Enter', cancelable: true}));
    if (!loading()) return fail('sem_busca', ['o Enter não buscou']);
    done = await settled();
  }
  if (!done) return fail('pedidos_sem_resposta', [error()]);
  // A lista na tela é mesmo a desta busca? O nome vale por trecho e sem acento, como no jogo.
  const plain = (s) => s.normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase().trim();
  const rows = [...list().querySelectorAll('.mkPedidoLinha')];
  const ours = !!box() && box().value === name && on(seg('.mkPedidosTopo', 'Pedidos abertos'))
    && (!gold() || on(gold()))
    && rows.every((r) => plain(txt(r.querySelector('.mkLinhaNome'))).includes(plain(name)));
  if (!ours || (!rows.length && !list().querySelector('.mkVazio'))) {
    return fail('pedidos_sem_resposta', ['a lista na tela era de outra busca']);
  }
  return {ok: true, why: rows.length ? 'lista' : 'vazio', detail: [String(rows.length)]};
}"""
)

# "Meus pedidos" (o protocolo manda a lista com o que falta de cada um). Pede a lista de novo mesmo com
# ela já na tela e só volta com a resposta: "vazio" é a conta sem pedido aberto, não a lista que ainda
# não chegou (`.mkCapacidade` só existe depois da primeira resposta).
MY_ORDERS_JS = (
    """async ({until}) => {"""
    + _ORDERS_SCREEN
    + """
  const bad = await openOrders('Meus pedidos', true);
  if (bad) return bad;
  if (!(await settled()) || !on(seg('.mkPedidosTopo', 'Meus pedidos')) || !list().querySelector('.mkCapacidade')) {
    return fail('pedidos_sem_resposta', [error()]);
  }
  const open = list().querySelectorAll('.mkPedidoLinha:not(.fechado)').length;
  return {ok: true, why: open ? 'lista' : 'vazio', detail: [String(open)]};
}"""
)

# Anunciar um item da mochila por 2 dias, em `currency` ("Ouro" ou "Diamante"). `quantity` nulo =
# tudo ("Máx"); com número, vai no campo de quantidade.
#
# Tela de 28/12 (create-DTCvkPoj.js, `openCreateListing`): o "+ VENDER" (`button.mkCriarBt`, no topo
# da janela em qualquer aba) abre `.slModal.mkModalCard` "Anunciar no mercado":
# - passo 1: "Mochila"/"Sombras" (`button.mkSegFonte`), a busca (`input.mkBuscaInput`, sem botão:
#   filtra 250 ms depois de digitar) e os itens em `.mkEscolha`, em grade (`button.mkTile` com
#   `.mkTileNome`) ou em lista (`button.mkOpcao` com `.mkOpcaoNome`), como o jogador deixou. Com a
#   lista a caminho, `.mkEscolha` fica com `mkCarregando` e os itens de antes na tela. O travado vem
#   desligado, com o motivo no `title`;
# - passo 2 (`.mkForm`): moeda e duração em `button.mkSegBt` (o ligado tem `on`), preço em
#   `input.mkPrecoInput`, "Somente oferta" (tem de ficar desligado), quantidade em `.mkQtdLinha`.
#   Trocar a moeda apaga o preço, e trocar a duração redesenha o formulário. A duração começa em
#   "1 dia": "2 dias" é conferido ligado, porque o RESUMO não fala dela;
# - o RESUMO (`.mkResumo`): `.mkResumoItem` "Você está anunciando: <b>nome</b> x10" (sem o x quando
#   é 1) e uma `.mkResumoLinha` por valor: "Preço unitário" (só com mais de 1), "Total", "Taxa do
#   mercado (10%)", "Garantia do anúncio" (só com preço em 💎) e "Você receberá". Cada valor é um
#   `.slMoney` com a moeda na classe (`slMoneyGold` ou `slMoneyDia`): o ouro e o 💎 se conferem no
#   próprio RESUMO. Sem poder anunciar, o RESUMO traz só o motivo;
# - publica em `.slModalActions button.mkComprar` "Anunciar" (era "CONFIRMAR ANÚNCIO"), num clique
#   só. Aceito, o jogo fecha o modal; recusado, o motivo aparece em `.mkErro` e o modal fica.
# `recusado` = o jogo disse não, com o texto dele (`refused`). Falha de conexão não é recusa (o anúncio
# pode ter saído): devolve ok, e quem confirma é o protocolo, como sempre.
SELL_ITEM_JS = (
    """async ({name, price, quote, currency, quantity, receive, deposit, keep, minimum, skip, until}) => {"""
    + _REFUSED
    + """
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const raw = (e) => ((e && e.textContent) || '').replace(/\\s+/g, ' ').trim();
  const br = (n) => String(n).replace(/\\B(?=(\\d{3})+(?!\\d))/g, '.');
  const plain = (s) => s.normalize('NFD').replace(/[\\u0300-\\u036f]/g, '').toLowerCase();
  const setV = (inp, v) => {
    const s = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
    s.call(inp, String(v));
    inp.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  const open = w.querySelector('button.mkCriarBt');
  if (!open || open.disabled) return {ok: false, why: 'sem_anunciar'};
  const before = new Set(document.querySelectorAll('.slModal'));
  open.click();
  let md = null;
  for (let i = 0; i < 40 && !md; i += 1) {
    await sl(300);
    md = [...document.querySelectorAll('.slModal.mkModalCard')].filter((m) => vis(m) && !before.has(m)
      && /^anunciar no mercado$/i.test(raw(m.querySelector('.slModalTitle')))
      && m.querySelector('input.mkBuscaInput')).pop() || null;
    if (Date.now() > until) break;
  }
  if (!md) {
    // Abriu outra coisa no lugar: fecha pelo fundo (no jogo é sempre sair sem fazer).
    const seen = [];
    for (const m of [...document.querySelectorAll('.slModal')].filter((x) => vis(x) && !before.has(x)).reverse()) {
      const back = m.closest('.slModalFundo');
      seen.push(raw(m.querySelector('.slModalTitle')) || raw(m).slice(0, 80));
      if (back) { back.click(); await sl(400); }
    }
    return {ok: false, why: 'sem_modal', detail: seen};
  }
  // Fecha pelo "Cancelar"; se não fechou, pelo fundo do modal (o próprio jogo: só fecha).
  const shut = async () => {
    const no = [...md.querySelectorAll('.slModalActions button')].find((b) => raw(b) === 'Cancelar');
    if (no) { no.click(); await sl(400); }
    if (md.isConnected) {
      const back = md.closest('.slModalFundo');
      if (back) { back.click(); await sl(400); }
    }
    return !md.isConnected;
  };
  const fail = async (why, detail) => {
    const closed = await shut();
    return {ok: false, why, detail: [...(detail || []), ...(closed ? [] : ['ficou_aberta'])]};
  };
  // A Pedra está em "Mochila" (a outra fonte é "Sombras").
  const bag = () => [...md.querySelectorAll('button.mkSegFonte')].find((b) => raw(b) === 'Mochila');
  if (bag() && !bag().classList.contains('on')) { bag().click(); await sl(300); }
  setV(md.querySelector('input.mkBuscaInput'), name);
  const tiles = () => [...md.querySelectorAll('.mkEscolha .mkTile, .mkEscolha .mkOpcao')].filter(vis);
  const label = (b) => raw(b.querySelector('.mkTileNome, .mkOpcaoNome'));
  const told = (b) => (label(b) + ' ' + raw(b.querySelector('.mkTileQtd, .mkOpcao > em'))).trim();
  // Só vale a lista já filtrada: com item de outro nome na tela, a busca ainda não chegou.
  let hits = [];
  let empty = 0;
  await sl(400);
  for (let i = 0; i < 40 && !hits.length && empty < 4 && Date.now() < until; i += 1) {
    await sl(250);
    const box = md.querySelector('.mkEscolha');
    if (!box || box.classList.contains('mkCarregando')) continue;
    const all = tiles();
    if (all.some((b) => !plain(label(b)).includes(plain(name)))) continue;
    hits = all.filter((b) => label(b) === name);
    if (!hits.length) empty += 1;
  }
  if (!hits.length && Date.now() > until) return fail('prazo');
  // O mesmo item em mais de uma pilha (30/12: 226 pedras em duas, e a venda parou sem escolher): a
  // tela lista pilha por pilha, e o anúncio sai de uma só. Vai a maior das que podem ser anunciadas;
  // `skip` pula as que o jogo já recusou (a vinculada aparece liberada na tela).
  const size = (b) => {
    const m = /\\u00d7\\s*([\\d.]+)/.exec(told(b).slice(label(b).length));
    return m ? Number(m[1].replace(/\\./g, '')) : 1;
  };
  const seenPiles = hits.slice(0, 6).map(told);
  const have = hits.reduce((n, b) => n + size(b), 0);
  const pile = hits.filter((b) => !b.disabled).sort((a, b) => size(b) - size(a))[skip || 0];
  if (!pile) {
    // O que havia na tela vai para o evento (para achar a diferença na próxima vez).
    const seen = hits.length ? [hits[0].title] : tiles().slice(0, 6).map(told);
    return fail('sem_item', seen.length ? seen : ['nenhum item na lista']);
  }
  pile.click();
  for (let i = 0; i < 10 && raw(md.querySelector('.mkEscolhido b')) !== name; i += 1) await sl(200);
  if (raw(md.querySelector('.mkEscolhido b')) !== name) return fail('sem_item', ['o item não ficou escolhido']);
  // Cada clique redesenha os botões: o "ligado" se lê de novo, não no botão clicado (04/12).
  const seg = (text) => [...md.querySelectorAll('.mkForm button.mkSegBt')]
    .find((b) => raw(b).toLowerCase() === text.toLowerCase());
  const isOn = (text) => !!seg(text) && seg(text).classList.contains('on');
  const days = '2 dias';
  if (!seg(currency)) return fail('sem_moeda', [currency]);
  if (!isOn(currency)) { seg(currency).click(); await sl(300); }
  if (seg(days) && !isOn(days)) { seg(days).click(); await sl(300); }
  const priceIn = md.querySelector('.mkForm input.mkPrecoInput');
  if (!priceIn) return fail('sem_preco');
  setV(priceIn, price);
  await sl(300);
  const qtyIn = () => md.querySelector('.mkForm .mkQtdLinha input.slInput');
  if (!qtyIn()) return fail('sem_quantidade');
  // Nunca mais que a pilha escolhida, nem as `keep` que ficam na bolsa contadas nas pilhas da tela (a
  // conta do robô pode estar velha). O resto fica para a próxima olhada. Em 💎 não diminui: o líquido
  // conferido no RESUMO é o da quantidade pedida.
  if (quantity) {
    const fits = Math.min(quantity, Number(qtyIn().max) || 1, have - (keep || 0));
    if (fits < quantity && (fits < (minimum || 1) || (receive !== null && receive !== undefined))) {
      return fail('pilha_menor', seenPiles);
    }
    quantity = fits;
  }
  if (quantity) {
    setV(qtyIn(), quantity);
  } else {
    const max = md.querySelector('.mkForm button.mkMaxBt');  // com 1 só na mochila não há "Máx"
    if (max) max.click();
  }
  await sl(400);
  const units = Number(quantity || qtyIn().max);
  const res = () => ((md.querySelector('.mkResumo') || {}).innerText || '').replace(/\\s*\\n\\s*/g, ' | ').trim();
  const coin = currency === 'Diamante' ? 'slMoneyDia' : 'slMoneyGold';
  const line = (text) => [...md.querySelectorAll('.mkResumo .mkResumoLinha')].find((l) => {
    const head = l.querySelector('.mkResumoRot');
    return !!head && !!head.firstChild && raw(head.firstChild) === text;
  });
  // O que está diferente do pedido; vazio = o RESUMO e o formulário batem em tudo.
  const wrong = () => {
    const out = [];
    const value = (text, want) => {
      const m = line(text) && line(text).querySelector('.mkResumoVal .slMoney');
      if (!m || raw(m) !== want || !m.classList.contains(coin)) {
        out.push(text + ' ' + (m ? raw(m) : 'ausente') + ', esperado ' + want + ' em ' + currency);
      }
    };
    const item = md.querySelector('.mkResumo .mkResumoItem');
    const said = item && raw(item.querySelector('b'));
    const count = item && /\\u00d7([\\d.]+)$/.exec(raw(item).slice(raw(item).indexOf(said) + said.length));
    if (!item) return ['o jogo não deixa anunciar'];
    if (said !== name) out.push('item ' + said);
    if ((count ? count[1] : '1') !== br(units)) out.push('quantidade ' + (count ? count[1] : '1') + ', esperada ' + br(units));
    if (units > 1) value('Preço unitário', quote);
    value('Total', br(price * units));
    if (receive !== null && receive !== undefined) value('Você receberá', receive);
    if (!!line('Garantia do anúncio') !== !!deposit) out.push(deposit ? 'sem a garantia' : 'com garantia em 💎');
    if (!isOn(currency)) out.push('moeda ' + currency + ' desligada');
    if (!isOn(days)) out.push('prazo de ' + days + ' desligado');
    const offers = md.querySelector('.mkSoOfertaToggle input');
    if (offers && offers.checked) out.push('Somente oferta ligado');
    return out;
  };
  const bad = wrong();
  if (bad.length) return fail('resumo', [...bad.slice(0, 3), res()]);
  const summary = res();
  const go = md.querySelector('.slModalActions button.mkComprar');
  if (!go || go.disabled || !/^anunciar$/i.test(raw(go))) return fail('sem_confirmar', [go ? raw(go) + ' ' + go.title : 'sem botão']);
  // Passou do prazo: o Python já pode ter desistido; não anuncia mais.
  if (Date.now() > until) return fail('prazo');
  go.click();
  const error = () => raw(md.querySelector('.mkErro .mkErroTxt'));
  const limit = Date.now() + 8000;
  while (md.isConnected && !error() && Date.now() < limit) await sl(250);
  if (!md.isConnected) return {ok: true, detail: [summary]};
  const said = error();
  if (refused(said)) return fail('recusado', [said]);
  const closed = await shut();
  return {ok: true, detail: [summary, said || 'o jogo não respondeu', ...(closed ? [] : ['ficou_aberta'])]};
}"""
)

# Tirar um anúncio de item da vitrine: só com exatamente uma linha ativa com o nome e o preço (o
# resto é do dono). Com `quantity` (anúncio de Pedra em 💎, 06/12: o preço é "1", igual em várias
# linhas) a quantidade também tem de bater, e até `maxRows` linhas iguais podem ser todas do robô
# (cancela a primeira).
#
# Tela de 28/12 (panel-DmN2fkT_.js): "Minhas vendas" fica dentro de "Meus negócios"
# (`.slTab[data-tab="deals"]` > `button.mkTelaBt[data-tab="mine"]`). Ao abrir, o jogo mostra a lista
# da visita anterior enquanto relê e troca os nós de `.mkMinhas` quando a resposta chega: o robô
# espera essa troca. Linha `.mkLinha.st-ativo`: `.mkLinhaNome` com o nome e `em.mkQtd` "x14" (o que
# AINDA está à venda; sem o x quando é 1), preço de cada um em `.mkLinhaPreco .slMoney`, e em
# `.mkLinhaAcoes` "Renovar", "Baixar preço" (os dois `.mkRenovarBt`, nunca tocados) e "Cancelar"
# (`.mkCancelar`). Nome, preço e quantidade se leem cada um no seu lugar: "Vendido: 50 de 64" e o
# prazo não se confundem com eles, e o preço só vale na moeda pedida (`slMoneyGold` ou `slMoneyDia`).
# O jogo pergunta num `.slModal[role=alertdialog]` "Cancelar
# anúncio?": "<b>Pedra de Encantamento x14</b> sai do mercado e volta para você.", com "Manter" e
# "Cancelar anúncio". Só confirma se o <b> é igual ao nome da linha clicada.
CANCEL_LISTING_JS = (
    """async ({name, quote, coin, quantity, maxRows, until}) => {"""
    + _REFUSED
    + """
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const raw = (e) => ((e && e.textContent) || '').replace(/\\s+/g, ' ').trim();
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  if (Date.now() > until) return {ok: false, why: 'prazo'};
  const top = () => (w.querySelector('.mkMinhas') || {}).firstElementChild || null;
  let old = null;  // a lista de antes da releitura
  const tab = w.querySelector('.slTab[data-tab="deals"]');
  if (!tab) return {ok: false, why: 'sem_aba'};
  if (!tab.classList.contains('slTabOn')) { tab.click(); old = top(); }
  const screen = w.querySelector('.mkTelaBt[data-tab="mine"]');
  if (!screen) return {ok: false, why: 'sem_aba'};
  if (!screen.classList.contains('on')) { screen.click(); old = top(); }
  for (let k = 0; k < 60 && old && top() === old && Date.now() < until; k += 1) await sl(250);
  await sl(300);
  const read = (r) => {
    const cell = r.querySelector('.mkLinhaNome');
    const count = cell && cell.querySelector('.mkQtd');
    const full = raw(cell);
    return {row: r, full, units: count ? raw(count).replace(/[^\\d]/g, '') : '1',
      item: count ? full.slice(0, full.length - raw(count).length).trim() : full,
      price: raw(r.querySelector('.mkLinhaPreco .slMoney.' + coin))};
  };
  const named = () => [...w.querySelectorAll('.mkMinhas .mkLinha.st-ativo')].map(read).filter((x) => x.item === name);
  const matching = () => named().filter((x) => x.price === quote && (!quantity || x.units === String(quantity)));
  const hits = matching();
  if (!hits.length) {
    if (Date.now() > until) return {ok: false, why: 'prazo'};
    return {ok: false, why: 'nao_achei', detail: named().slice(0, 4).map((x) => x.full + ' a ' + (x.price || 'outra moeda'))};
  }
  if (hits.length > Math.max(1, maxRows || 1)) return {ok: false, why: 'ambigua'};
  const btn = hits[0].row.querySelector('button.mkCancelar');
  if (!btn || btn.disabled) return {ok: false, why: 'sem_cancelar'};
  const before = new Set(document.querySelectorAll('.slModal'));
  btn.click();
  let md = null;
  for (let k = 0; k < 40 && !md; k += 1) {
    await sl(250);
    md = [...document.querySelectorAll('.slModal')].find((m) => vis(m) && !before.has(m)
      && /^cancelar anúncio\\?$/i.test(raw(m.querySelector('.slModalTitle')))) || null;
  }
  if (!md) {
    // Uma pergunta que não é a esperada: fecha pelo fundo (= manter) e não cancela.
    const other = [...document.querySelectorAll('.slModal')].filter((m) => vis(m) && !before.has(m));
    const seen = other.map((m) => raw(m).slice(0, 160));
    for (const m of other.reverse()) {
      const back = m.closest('.slModalFundo');
      if (back) { back.click(); await sl(400); }
    }
    return {ok: false, why: seen.length ? 'confirmacao_inesperada' : 'sem_confirmacao', detail: seen};
  }
  const button = (text) => [...md.querySelectorAll('.slModalActions button')]
    .find((b) => raw(b) === text && !b.disabled);
  const fail = async (why, detail) => {
    const keep = button('Manter');
    if (keep) { keep.click(); await sl(400); }
    if (md.isConnected) {
      const back = md.closest('.slModalFundo');  // o próprio jogo: clique no fundo = manter
      if (back) { back.click(); await sl(400); }
    }
    return {ok: false, why, detail: [...(detail || []), ...(md.isConnected ? ['ficou_aberta'] : [])]};
  };
  const said = raw(md.querySelector('.slModalBody b'));
  const yes = button('Cancelar anúncio');
  if (said !== hits[0].full || !yes) return fail('confirmacao_inesperada', [raw(md.querySelector('.slModalBody')).slice(0, 160)]);
  if (Date.now() > until) return fail('prazo');
  const news = watchNotices('error');
  yes.click();
  // Quem confirma é o protocolo; a recusa por escrito vem num aviso, às vezes junto com a lista
  // relida.
  for (const end = Date.now() + 5000; Date.now() < end;) {
    await sl(200);
    const no = news().find(keepsIt);
    if (no) return {ok: false, why: 'recusado', detail: [no.slice(0, 160)]};
    if (matching().length < hits.length) break;
  }
  return {ok: true};
}"""
)

# Novo pedido de compra, em ouro e por 2 dias. O formulário é `.slModal.mkModalCard`, título "Novo
# pedido de compra": digitar em `input.mkBuscaInput` lista `button.mkOpcao` (nome em `.mkOpcaoNome`; o
# `.mkSug` acabou) e escolher desenha o resto em `.mkForm`: o escolhido (`.mkEscolhidoInfo b`), a moeda
# e a duração ("6 horas", "12 horas", "1 dia", "2 dias"; o padrão do jogo é 1 dia) em `button.mkSegBt`,
# o preço em `input.mkPrecoInput` (o jogo põe os pontos) e a quantidade em `input[type=number]`. Moeda e
# duração vêm antes dos números porque o clique nelas redesenha os campos. O RESUMO é `.mkResumo`:
# "Você está pedindo: <item>" com a quantidade, "Preço unitário" e "Total retido agora"; quando o pedido
# não pode sair ele vira `.mkResumoVazio` com o motivo ("Saldo insuficiente: faltam N"). O botão final é
# `button.mkComprar` "Publicar pedido" e publica direto, sem segunda pergunta: o formulário fecha com a
# confirmação ou fica aberto com o erro em `.mkErroTxt`.
NEW_REQUEST_JS = (
    """async ({name, price, quantity, quote, until}) => {"""
    + _ORDERS_SCREEN
    + _ORDERS_ACT
    + """
  if (Date.now() > until) return fail('prazo');
  const bad = await openOrders('', false);
  if (bad) return bad;
  const forms = () => shown().filter((m) => /^novo pedido de compra$/i.test(ownTitle(m)));
  // Um formulário esquecido aberto pode ter outro item escolhido: começa sempre de um novo.
  for (const m of forms()) await giveUp(m, 'Cancelar');
  if (forms().length) return fail('sem_modal', ['um formulário antigo não fechou']);
  const start = panel().querySelector('button.mkNovoPedido');
  if (!vis(start) || start.disabled) return fail('sem_novo_pedido', [start ? start.title : '']);
  const before = new Set(shown());
  start.click();
  // Sem a configuração do mercado, o jogo a pede antes de abrir (até 15 s).
  for (let i = 0; i < 80 && !forms().length && Date.now() < until; i += 1) await sl(200);
  const md = forms().pop();
  if (!md) {
    await closeNew(before);
    return Date.now() > until ? fail('prazo') : fail('sem_modal');
  }
  const leave = async (why, detail) => {
    await giveUp(md, 'Cancelar');
    return Date.now() > until ? fail('prazo', detail) : fail(why, detail);
  };
  const find = md.querySelector('input.mkBuscaInput');
  if (!find) return leave('sem_busca');
  setV(find, name);
  let options = [];
  for (let i = 0; i < 40 && !options.length && Date.now() < until; i += 1) {
    await sl(200);
    options = [...md.querySelectorAll('.mkPedidoEscolha button.mkOpcao')].filter(vis);
    if (md.querySelector('.mkPedidoEscolha .mkVazio')) break;
  }
  const named = options.filter((x) => txt(x.querySelector('.mkOpcaoNome')) === name);
  if (!named.length) return leave('sem_item', options.slice(0, 4).map(txt));
  if (named.length > 1) return leave('ambiguo');
  named[0].click();
  const field = (sel) => [...md.querySelectorAll('.mkForm ' + sel)].find(vis) || null;
  for (let i = 0; i < 20 && !field('input.mkPrecoInput') && Date.now() < until; i += 1) await sl(150);
  if (txt(field('.mkEscolhidoInfo b')) !== name) return leave('sem_item');
  // Gema e chave por dificuldade pedem o nível, e item sem raridade própria pede a raridade; o jogo já
  // vem com o primeiro escolhido. O robô só pede item sem nenhum dos dois: não adivinha.
  if ([...md.querySelectorAll('.mkForm .mkCampo > .mkRotulo')].some((l) => /^(nível|raridade)/i.test(txt(l)))) {
    return leave('nivel');
  }
  // Clica na opção e procura de novo: o formulário é redesenhado.
  const choose = async (label) => {
    const opt = () => [...md.querySelectorAll('.mkForm .mkSeg button.mkSegBt')].find((b) => vis(b) && same(b, label));
    if (opt() && !on(opt())) { opt().click(); await sl(200); }
    return on(opt());
  };
  if (!(await choose('Ouro'))) return leave('sem_moeda');
  if (!(await choose('2 dias'))) return leave('duracao');
  const priceIn = field('input.mkPrecoInput');
  const qtyIn = field('input.slInput[type="number"]');
  if (!priceIn || !qtyIn) return leave('sem_campos');
  setV(priceIn, price);
  await sl(250);
  setV(qtyIn, quantity);
  await sl(250);
  if (String(qtyIn.value) !== String(quantity)) return leave('quantidade', [String(qtyIn.value)]);
  // O RESUMO tem de trazer o item, a quantidade, o preço e o total, inteiros e em ouro.
  const digits = (s) => s.replace(/\\./g, '');
  const summary = md.querySelector('.mkResumo');
  const said = txt(summary);
  const line = (label) => [...(summary ? summary.querySelectorAll('.mkResumoLinha') : [])]
    .find((l) => same(l.querySelector('.mkResumoRot'), label));
  const gold = (label) => txt(line(label) && line(label).querySelector('.mkResumoVal .slMoneyGold'));
  const item = summary && summary.querySelector('.mkResumoItem');
  const right = !!item && !summary.classList.contains('mkResumoVazio')
    && txt(item.querySelector('b')) === name
    && digits(txt(item)).endsWith(digits(name) + ' \u00d7' + quantity)
    && gold('Preço unitário') === quote && digits(quote) === String(price)
    && digits(gold('Total retido agora')) === String(price * quantity);
  if (!right) return leave('resumo', [said]);
  if (!(await choose('Ouro'))) return leave('sem_moeda');
  if (!(await choose('2 dias'))) return leave('duracao');
  const publish = md.querySelector('.slModalActions button.mkComprar');
  if (!publish || publish.disabled || !same(publish, 'Publicar pedido')) return leave('sem_publicar');
  if (Date.now() > until) return leave('prazo');
  publish.click();
  // O formulário fecha com a resposta do jogo (até 15 s) ou mostra o erro.
  const end = Math.max(Date.now() + 8000, Math.min(until, Date.now() + 18000));
  while (Date.now() < end) {
    await sl(200);
    if (!vis(md)) return {ok: true, detail: [said]};
    const problem = txt(md.querySelector('.mkErroTxt'));
    if (!problem) continue;
    await giveUp(md, 'Cancelar');
    return refused(problem) ? fail('recusado', [problem]) : {ok: true, detail: ['sem confirmação: ' + problem, said]};
  }
  await giveUp(md, 'Cancelar');
  return {ok: true, detail: ['sem confirmação', said]};
}"""
)

# Cancelar um pedido de compra ("Meus pedidos"): a linha aberta com o nome e o preço exatos, em ouro, e
# uma só (outra igual pode ser do dono: não cancela nenhuma, G5). A pergunta do jogo é um
# `.slModal[role=alertdialog]` "Cancelar pedido de compra?": "O pedido de <item> fecha e o que falta
# comprar (<unidades>) deixa de ser comprado. Volta para a sua carteira: <valor>.", com "Manter" e
# "Cancelar pedido". Só confirma se ela cita o item, o ouro que a linha mostrava retido e as unidades
# que dão essa conta no preço; senão, "Manter".
CANCEL_REQUEST_JS = (
    """async ({name, quote, until}) => {"""
    + _ORDERS_SCREEN
    + _ORDERS_ACT
    + """
  if (Date.now() > until) return fail('prazo');
  const bad = await openOrders('Meus pedidos', true);
  if (bad) return bad;
  if (!(await settled()) || !on(seg('.mkPedidosTopo', 'Meus pedidos'))) {
    return Date.now() > until ? fail('prazo') : fail('pedidos_sem_resposta', [error()]);
  }
  const named = () => [...list().querySelectorAll('.mkPedidoLinha:not(.fechado)')]
    .filter((r) => vis(r) && txt(r.querySelector('.mkLinhaNome')) === name);
  const rows = () => named().filter((r) => txt(r.querySelector('.mkLinhaPreco .slMoneyGold')) === quote);
  if (!rows().length) return fail('nao_achei', named().slice(0, 4).map((r) => txt(r).slice(0, 100)));
  if (rows().length > 1) return fail('ambiguo');
  const row = rows()[0];
  const held = ((/([\\d.]+)$/.exec(txt(row.querySelector('.mkRetido')))) || [])[1] || '';
  const btn = row.querySelector('button.mkCancelar');
  if (!btn || btn.disabled) return fail('sem_cancelar');
  if (Date.now() > until) return fail('prazo');
  const before = new Set(shown());
  btn.click();
  let md = null;
  for (let i = 0; i < 40 && !md; i += 1) {
    await sl(150);
    md = shown().find((m) => !before.has(m) && /^cancelar pedido/i.test(ownTitle(m))) || null;
  }
  if (!md) {
    await closeNew(before);
    return fail('sem_confirmacao');
  }
  const leave = async (why, detail) => {
    await giveUp(md, 'Manter');
    return fail(why, detail);
  };
  const digits = (s) => s.replace(/\\./g, '');
  const cited = [...md.querySelectorAll('.slModalBody b')].map(txt);
  const back = txt(md.querySelector('.slModalBody .slMoneyGold'));
  if (cited[0] !== name || !held || back !== held
    || Number(digits(cited[1] || '')) * Number(digits(quote)) !== Number(digits(held))) {
    return leave('outro_pedido', [txt(md).slice(0, 200)]);
  }
  const go = [...md.querySelectorAll('.slModalActions button')].find((x) => same(x, 'Cancelar pedido'));
  if (!go || go.disabled) return leave('sem_confirmar');
  if (Date.now() > until) return leave('prazo');
  const news = watchNotices('error');
  go.click();
  // O jogo recarrega a lista depois da resposta. Quem confirma é o protocolo (MarketOrderCanceled);
  // aqui só a recusa por escrito vira recusa.
  const end = Math.max(Date.now() + 8000, Math.min(until, Date.now() + 18000));
  while (Date.now() < end) {
    await sl(200);
    const no = news().find(keepsIt);
    if (no) return fail('recusado', [no]);
    if (!vis(md) && list() && !loading() && !rows().length) return {ok: true, detail: [cited[1] + ' a ' + quote]};
    const problem = news()[0] || '';
    if (problem && !loading()) return {ok: true, detail: ['sem confirmação: ' + problem]};
  }
  if (vis(md)) await giveUp(md, 'Manter');
  return {ok: true, detail: ['sem confirmação']};
}"""
)

# As telas pelo `data-tab` do jogo (28/12; antes eram os nomes "Câmbio", "Minhas vendas" e
# "Histórico", que mudaram).
TAB_EXCHANGE = "exchange"
TAB_MINE = "mine"
# Últimas 100 vendas do mercado inteiro ("Últimas vendas", dentro de "Comprar"), com vendedor e
# comprador (laboratório de 29/11: 3 s).
TAB_HISTORY = "history"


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
        """Anuncia no câmbio (a janela do Mercado precisa estar aberta). `gold` é o total e tem de
        ser múltiplo de `diamonds`: o jogo pede o preço de cada 💎."""
        arg = {"selling": selling, "diamonds": diamonds, "gold": gold}
        return await self._run(POST_EXCHANGE_JS, arg, ACT_BUDGET_S)

    async def cancel_exchange(
        self, selling: bool, diamonds: int, gold: int, offered: int, max_rows: int = 1
    ) -> StepResult:
        """Cancela em Minhas vendas a ordem de câmbio em que restam `diamonds` por `gold`. `offered`:
        o que ela oferecia quando foi criada (💎 na venda, ouro na compra), que acha a linha mesmo
        se uma parte já foi trocada. Com `max_rows` > 1 (o robô tem tantas ordens iguais), cancela
        uma de até tantas linhas iguais."""
        arg = {"selling": selling, "diamonds": diamonds, "gold": gold, "offered": offered,
               "maxRows": max_rows}  # fmt: skip
        return await self._run(CANCEL_EXCHANGE_JS, arg, ACT_BUDGET_S)

    async def take_exchange(
        self, buying: bool, seller: str, diamonds: int, gold: int, offered: int | None = None
    ) -> StepResult:
        """Toma a ordem de câmbio de `seller` (a janela do Mercado precisa estar aberta). `buying`:
        leva a venda dele (recebe 💎, paga ouro); senão vende no lance dele (recebe ouro, paga 💎).
        `offered`: os 💎 da oferta na lista, se é para levar só uma parte dela. Só confirma se o
        jogo cobrar exatamente `diamonds` por `gold`."""
        arg = {"buying": buying, "seller": seller, "diamonds": diamonds, "gold": gold,
               "offered": offered}  # fmt: skip
        return await self._run(TAKE_EXCHANGE_JS, arg, ACT_BUDGET_S)

    async def claim_mail(self) -> StepResult:
        return await self._run(CLAIM_MAIL_JS, {}, ACT_BUDGET_S)

    async def search_vitrine(self, name: str) -> StepResult:
        """Busca `name` em "Menor preço", só anúncios em ouro."""
        return await self._run(SEARCH_VITRINE_JS, {"name": name}, READ_BUDGET_S)

    async def buy_listing(self, name: str, seller: str, unit: int, quantity: int) -> StepResult:
        """Compra `quantity` do anúncio de `seller` a `unit` cada (a busca da vitrine pelo nome
        já tem de estar na tela)."""
        arg = {"name": name, "seller": seller, "quote": br_number(unit), "quantity": quantity,
               "total": br_number(unit * quantity)}  # fmt: skip
        return await self._run(BUY_LISTING_JS, arg, ACT_BUDGET_S)

    async def search_orders(self, name: str) -> StepResult:
        """Busca `name` nos pedidos abertos de todo mundo, só os em ouro."""
        return await self._run(SEARCH_ORDERS_JS, {"name": name}, READ_BUDGET_S)

    async def my_orders(self) -> StepResult:
        return await self._run(MY_ORDERS_JS, {}, READ_BUDGET_S)

    async def sell_item(
        self, name: str, unit: int, currency: str = GOLD, quantity: int | None = None,
        keep: int = 0, minimum: int = 1, skip: int = 0,
    ) -> StepResult:  # fmt: skip
        """Anuncia o item da mochila por 2 dias: `quantity` (ou tudo, sem ela) a `unit` cada, na
        moeda `currency`. Em 💎 confere no RESUMO o líquido depois da taxa arredondada. Com o item em
        mais de uma pilha vai a maior (`skip` pula as maiores que o jogo recusou), e a quantidade
        cai para o que couber nela, com `keep` na bolsa e no mínimo `minimum`: quem diz quanto saiu
        é o anúncio criado."""
        coin = "Diamante" if currency == DIAMOND else "Ouro"
        receive = None
        if currency == DIAMOND and quantity:
            receive = br_number(diamond_net(unit * quantity))
        arg = {"name": name, "price": unit, "quote": br_number(unit), "currency": coin,
               "quantity": quantity, "receive": receive,
               "deposit": currency == DIAMOND, "keep": keep, "minimum": minimum,
               "skip": skip}  # fmt: skip
        return await self._run(SELL_ITEM_JS, arg, ACT_BUDGET_S)

    async def cancel_listing(
        self, name: str, unit: int, currency: str = GOLD, quantity: int | None = None,
        max_rows: int = 1,
    ) -> StepResult:  # fmt: skip
        """Tira o anúncio de `unit` cada, na moeda `currency`, da vitrine. Com `quantity`, preço e
        quantidade conferidos como números inteiros na linha, e até `max_rows` linhas iguais (todas
        do robô)."""
        arg = {"name": name, "quote": br_number(unit), "quantity": quantity, "maxRows": max_rows,
               "coin": "slMoneyDia" if currency == DIAMOND else "slMoneyGold"}  # fmt: skip
        return await self._run(CANCEL_LISTING_JS, arg, ACT_BUDGET_S)

    async def new_request(self, name: str, unit: int, quantity: int) -> StepResult:
        arg = {"name": name, "price": unit, "quantity": quantity, "quote": br_number(unit)}
        return await self._run(NEW_REQUEST_JS, arg, ACT_BUDGET_S)

    async def cancel_request(self, name: str, unit: int) -> StepResult:
        return await self._run(CANCEL_REQUEST_JS, {"name": name, "quote": br_number(unit)},
                               ACT_BUDGET_S)  # fmt: skip
