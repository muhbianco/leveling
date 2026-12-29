"""O livro das cartas pelo DOM: funções JS de uma execução (nada fica injetado), cliques sintéticos
(`isTrusted=false`), como as masmorras. As regras da fusão foram aprendidas na tela em 20/12, com o
painel antigo (54 verdes, 15 azuis, 3 roxas e a tentativa da Formiga-Soldado de Épico para
Lendário); a tela é a do cliente de 28/12, que trocou o painel por um livro.

O livro, lido no pacote público de 28/12 (`painel-m7jtugNH.js`, com `alvo-CMX_EA4Z.js`,
`usoContas-hk33kJZr.js`, `folha-BxHHSd-G.js`, `carta-gWyUwOHX.js` e `ajuda-DpPA4oBD.js`) e conferido
na tela do jogo em 29/12.

Janela `.slWin.slPanel-cartas.slWinOwn` (sem barra: o cabeçalho com o ✕ de sempre fica escondido no
DOM, e o clique nele fecha), com `.lvLivro.duplo` dentro (duas páginas, a partir de 980 px de
largura; menor que isso o livro vira `coluna` ou `lado`, com rolagem, e o keeper não lê). Duas
páginas, filhas diretas do livro: `.lvPag.e` (o palco, com o botão grande `.lvBase .lvBt.grande`) e
`.lvPag.d` (a lista). Ao virar a página, o jogo põe CÓPIAS das duas em `.lvAr` por ~0,5 s: por isso
nada aqui procura no livro inteiro. Abas `button.lvAba[data-aba]`: album, cartas ("Minhas cartas"),
fusao e equipadas (era "Sombras"); clicar volta sempre à raiz da aba. Listas em folhas de 6, com
`.lvPager` ("1 de 13").
- A carta é uma `.lvCarta.r<n>` (a raridade) com um `button.lvToque` por cima; o rótulo dele diz
  tudo: "Cavaleiro Morto, Épico, +9% VIDA", a quantidade depois do sinal de vezes, "Numa sombra"
  quando está em uso e ". Falta 1" quando não há trio. `.lvMarca[data-m]` diz onde ela está
  (sombra, cacador, mercado, troca, correio) ou "trava". O nome desenhado quebra a linha com <br>
  e perde o espaço ("CavaleiroDemoníaco"): só o rótulo e o palco têm o nome certo.
- Equipadas: todas as sombras do exército (300 na conta do dono), as do time primeiro; os filtros
  "Todas/Time/Sem carta" são `.lvTituloLado .lvEscolha`. Cada uma é um `button.lvUQuadro` (`tem` =
  com carta); clicar põe a sombra no palco: `.lvUPlaca` com o nome, "Nv 300" e `.lvUNums`
  ("ATK 266.797"). No palco, o ✕ da carta (`button.lvTira`, "Tirar a carta de <sombra>") a devolve,
  e "Equipar carta" abre a folha "Carta para <sombra>" (lista, a escolhida em `figure.nova`), onde o
  botão grande "Equipar" põe. O quadro do Caçador não tem "Nv".
- Fusão (o altar): `.lvAltar .lvLugar.pri` e dois `.lvLugar.mat`. O jogo não preenche mais os
  materiais sozinho: a 1ª carta clicada é a principal, as seguintes são os materiais; clicar numa
  carta do altar a tira (na principal, limpa tudo). Clicar num lugar vazio de material ou em
  "Preencher materiais" deixa o jogo escolher: o keeper nunca clica. Clique menos de 250 ms depois
  de o altar mudar é ignorado. Com as três, a página da direita mostra a chance, a passagem e
  "Tentativa 5 de 10. A 10ª é garantida.", e o botão grande vira "Fundir" (meio segundo depois).
  Sem nenhum trio possível a lista de cartas some ("Faltam cartas para fundir"). A animação é a
  mesma de antes (`.ctCine`, `ctCineOk`/`ctCineFalha`, `button.ctCineBtn`).
- Álbum: a lupa "Buscar no álbum" abre a busca; cada resultado é uma carta com o rótulo
  "Formiga-Soldado. Nv 270. Falta no álbum".
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from app.market.modals import builtin_arg
from app.market.ui import _CLOSE_WIN, _OPEN_PANEL, BENIGN_MODALS, CLOSE_MODALS_JS, Page

# O prazo de cada passo do livro (o JS para antes de clicar no que não tem volta) e a folga do
# Python depois dele. A leitura vira 15 a 20 folhas do livro e a fusão espera a animação: com a CPU
# do container no teto passam dos 30 s do `evaluate`.
CARDS_BUDGET_S = 60.0

CARDS_GRACE_S = 35.0

# A garantia das passagens muda só com as fusões, e cada fusão já a devolve: a leitura monta o altar
# para vê-la uma vez a cada 10 min, não depois de cada fusão.
PASSES_EVERY_S = 600.0

# Trecho comum: o livro, as abas, as folhas e a leitura de uma carta (precisa de `until` no escopo).
_COMMON = r"""
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  // Espera completar `ms` desde `from`. Com a CPU da hel1 no teto cada espera custa um quadro
  // inteiro do jogo (0,7 s ou mais), e o prazo muitas vezes já passou.
  const since = async (from, ms) => { const left = from + ms - Date.now(); if (left > 0) await sl(left); };
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const late = () => !!until && Date.now() > until;
  // O que faltou porque o prazo acabou no meio da procura é "prazo", não falta.
  const miss = (why) => (late() ? 'prazo' : why);
  const squash = (t) => (t || '').replace(/\s+/g, ' ').trim();
  const flat = (e) => squash(e && (e.innerText || e.textContent));
  const num = (re, t) => {
    const m = (t || '').match(re);
    return m ? Number(m[1].replace(/\./g, '')) : -1;
  };
  const waitFor = async (ok, ms) => {
    const end = Date.now() + ms;
    while (!ok()) {
      if (Date.now() > end) return false;
      await sl(100);
    }
    return true;
  };
  const RANKS = ['Comum', 'Incomum', 'Raro', 'Épico', 'Lendário', 'Monarca', 'Absoluto'];
  const win = () => document.querySelector('.slWin.slPanel-cartas');
  // Só os filhos diretos do livro: a virada de página deixa cópias das duas páginas em `.lvAr`.
  const kid = (el, ...cls) => (el ? [...el.children]
    .find((c) => cls.every((k) => c.classList.contains(k))) || null : null);
  const book = () => { const w = win(); return w ? w.querySelector('.lvLivro') : null; };
  const pageL = () => kid(book(), 'lvPag', 'e');
  const pageR = () => kid(book(), 'lvPag', 'd');
  const inL = (sel) => { const p = pageL(); return p ? p.querySelector(sel) : null; };
  const inR = (sel) => { const p = pageR(); return p ? p.querySelector(sel) : null; };
  const allR = (sel) => { const p = pageR(); return p ? [...p.querySelectorAll(sel)] : []; };
  const title = () => flat(inR('.lvTitulo h2'));
  // O nome nos quadros quebra a linha sem o espaço ("Cavaleiro<br>Demoníaco"): compara sem espaço.
  const key = (s) => (s || '').replace(/\s+/g, '').toLowerCase();
  const toasts = () => [...document.querySelectorAll('.slLayer-toast .slToast')].map(flat)
    .filter(Boolean);
  // Os avisos do jogo que apareceram desde `old`, para dizer por que ele recusou.
  const listen = (old) => {
    const got = [];
    return () => {
      for (const t of toasts()) if (!old.includes(t) && !got.includes(t)) got.push(t);
      return got;
    };
  };
  // O livro aberto, com as cartas na tela. Devolve o motivo de não dar para ler, ou ''.
  const bookState = async () => {
    const old = () => !!win() && !!win().querySelector('.ctAbaBtn');
    // A faixa do livro: "Reconectando", "As cartas não chegaram" ou cartas desligadas no servidor.
    const strip = () => { const f = kid(book(), 'lvFaixa'); return !!f && !f.hidden && vis(f); };
    const ready = () => !!pageR() && !!book().querySelector('.lvAba[data-aba]')
      && !inR('.lvEspBolsas');
    await waitFor(() => !win() || old() || !!win().querySelector('.lvCapaFora.falhou')
      || (ready() && !strip()), 12000);
    if (old()) return 'cartas_antigas';
    if (strip()) return 'cartas_fora';
    if (!ready()) return 'sem_janela';
    return book().classList.contains('duplo') ? '' : 'livro_estreito';
  };
  // Folha do próprio livro (filtros, ajuda, confirmação) que ficou aberta: fecha pelo ✕ dela.
  const closeSheets = async () => {
    for (let i = 0; i < 4; i += 1) {
      const x = [...document.querySelectorAll('.lvFundo .lvFolhaTopo button')].filter(vis).pop();
      if (!x) return;
      x.click();
      await sl(500);
    }
  };
  // A animação da fusão (`.ctCine`), até ela sair da tela: pula com um pointerdown nela quando o
  // jogo deixa (`ctCineDicaOn`), guarda o resultado e clica em Continuar. O jogo ignora o Continuar
  // nos primeiros 400 ms do resultado e dois cliques em menos de 350 ms: um a cada meio segundo.
  const cine = () => [...document.querySelectorAll('.ctCine')].find(vis) || null;
  const film = async (ms) => {
    const end = Date.now() + ms;
    const out = {result: '', text: ''};
    let seen = false;
    let tap = 0;
    while (Date.now() < end) {
      const c = cine();
      if (!c && seen) break;  // saiu: com resultado ou sem (o jogo recusou, ou a conexão caiu)
      if (c) {
        seen = true;
        if (c.classList.contains('ctCineOk')) out.result = 'ok';
        else if (c.classList.contains('ctCineFalha')) out.result = 'falha';
        else if (c.classList.contains('ctCineDicaOn')) {
          c.dispatchEvent(new PointerEvent('pointerdown', {bubbles: true}));
        }
        const cont = [...c.querySelectorAll('button.ctCineBtn')].find(vis);
        if (out.result && cont && Date.now() - tap >= 500) {
          out.text = flat(c).slice(0, 300) || out.text;
          tap = Date.now();
          cont.click();
        }
      }
      await sl(100);
    }
    return out;
  };
  // Nada por cima do livro: a animação que ficou de uma fusão interrompida e as folhas abertas.
  const settle = async () => {
    if (cine()) await film(20000);
    await closeSheets();
  };
  // Clica sempre, mesmo com a aba acesa: as telas de dentro (carta, comparar, fusão em massa)
  // acendem a mesma aba, e o clique volta à raiz dela.
  const tab = async (id) => {
    const find = () => {
      const b = book();
      return b ? b.querySelector('.lvTopo .lvAba[data-aba="' + id + '"]') : null;
    };
    const b = find();
    if (!b) return false;
    b.click();
    return waitFor(() => {
      const x = find();
      return !!x && x.classList.contains('on') && !!pageR() && !inR('.lvEspBolsas');
    }, 8000);
  };
  // As folhas da lista ("1 de 13").
  const pager = () => { const n = inR('.lvPager'); return n && !n.hidden && vis(n) ? n : null; };
  const pageNow = () => {
    const m = flat(pager()).match(/(\d+)\s*de\s*(\d+)/);
    return m ? {n: Number(m[1]), of: Number(m[2])} : {n: 1, of: 1};
  };
  const turn = async (step) => {
    const nav = pager();
    const b = nav ? [...nav.querySelectorAll('button.lvIb')]
      .find((x) => x.classList.contains('esq') === (step < 0)) : null;
    if (!b || b.disabled) return false;
    const was = pageNow().n;
    b.click();
    return waitFor(() => pageNow().n !== was, 3000);
  };
  // Passa por todas as folhas a partir da aberta: vai até a ponta mais perto e volta até a outra,
  // sem ler duas vezes a mesma. `fn` que devolve algo para a volta. Com `inOrder`, volta à primeira
  // antes de ler (as sombras: de duas da mesma espécie vale a primeira do jogo). No fim, `full` diz
  // se passou por todas (ou achou o que procurava).
  let full = true;
  const everyPage = async (fn, inOrder = false) => {
    full = false;
    for (let i = 0; inOrder && i < 300 && pageNow().n > 1; i += 1) {
      if (late() || !(await turn(-1))) return null;
    }
    const seen = new Set();
    const first = pageNow();
    let step = first.n - 1 <= first.of - first.n ? -1 : 1;
    for (let i = 0; i < 600 && !late(); i += 1) {
      const p = pageNow();
      if (!seen.has(p.n)) {
        seen.add(p.n);
        const got = await fn();
        if (got) { full = true; return got; }
      }
      if (seen.size >= pageNow().of) { full = true; return null; }
      if (step < 0 ? p.n <= 1 : p.n >= p.of) step = -step;
      if (!(await turn(step))) return null;
    }
    return null;
  };
  // Na ordem da tela, pela posição escrita em cada item: o jogo redesenha o item que muda no fim do
  // DOM, e a ordem dele não vale.
  const spot = (e) => {
    const m = (e.style.transform || '').match(/translate\(([-\d.]+)px,\s*([-\d.]+)px\)/);
    return m ? Number(m[2]) * 10000 + Number(m[1]) : 0;
  };
  const inOrder = (els) => els.map((e) => [spot(e), e]).sort((a, b) => a[0] - b[0])
    .map((x) => x[1]);
  // Uma carta pelo rótulo do botão que a cobre ("Cavaleiro Morto, Épico, +9% VIDA", e a quantidade
  // depois do sinal de vezes, \u00d7). A raridade tem de ser a mesma no rótulo e no desenho.
  const LABEL = new RegExp('^(.+), (' + RANKS.join('|')
    + '), \\+[\\d.,]+% (ATK|DEF|VIDA)(?=$|[,.])(.*)$');
  const card = (c) => {
    if (!c) return null;
    const over = kid(c, 'lvToque') || c;
    const m = squash(over.getAttribute('aria-label')).match(LABEL);
    if (!m) return null;
    const rank = RANKS.indexOf(m[2]);
    if (num(/(?:^|\s)r(\d)(?:\s|$)/, c.className) !== rank) return null;
    const mark = kid(c, 'lvMarca');
    return {
      species: m[1], rank, attr: m[3],
      qty: Math.max(1, num(/, \u00d7(\d+)/, m[4])),
      mark: (mark && mark.dataset.m) || '',
      short: /\. \D*\d/.test(m[4]),  // ". Falta 1": não há trio com ela
    };
  };
  const label = (k) => (k ? k.species + ', ' + RANKS[k.rank] + ', ' + k.attr : '?');
  const BUSY = ['sombra', 'cacador', 'mercado', 'troca', 'correio', 'trava'];
  const isFree = (k) => !!k && !BUSY.includes(k.mark);
  const same = (k, want) => !!k && !!want && k.species === want.species && k.rank === want.rank
    && k.attr === want.attr;
  const cards = () => inOrder(allR('.lvLista .lvCarta'));
  const touch = (c) => { const b = kid(c, 'lvToque'); if (b) b.click(); return !!b; };
  const pick = (test) => everyPage(async () => cards()
    .find((c) => { const k = card(c); return isFree(k) && test(k); }) || null);
  // O botão grande do palco: o texto, e se ele age (sem motivo escrito nem apagado).
  const big = () => inL('.lvBase .lvBt.grande');
  const bigText = () => { const b = big(); return b ? flat(b.querySelector('b')) : ''; };
  const bigOn = () => {
    const b = big();
    return !!b && b.getAttribute('aria-disabled') !== 'true' && !b.classList.contains('off');
  };
  // Filtro do jogador na lista (o funil aceso ou a busca escrita): esconderia cartas. Limpa.
  const noFilter = async () => {
    const box = inR('.lvUBusca input');
    if (box && box.value) {
      const x = inR('.lvUBusca .lvULimpa');
      if (x) x.click();
      await sl(400);
    }
    const lit = () => inR('.lvUFunil.on button');
    if (!lit()) return true;
    lit().click();
    await sl(600);  // a folha recém-aberta ignora cliques por 450 ms
    const sheet = [...document.querySelectorAll('.lvFundo .lvFolha')].filter(vis).pop();
    const wipe = sheet && [...sheet.querySelectorAll('.lvFolhaPe button')]
      .find((b) => /^Limpar$/i.test(flat(b)));
    if (wipe) { wipe.click(); await sl(300); }
    await closeSheets();
    return !lit();
  };
"""

# Trecho das Equipadas: só as sombras do time (as que o painel antigo listava), pela ordem do jogo.
_SHADOWS = r"""
  const choices = () => allR('.lvTituloLado .lvEscolha');
  let before = null;
  // Liga o filtro "Time"; `restore` devolve o que estava ligado.
  const team = async () => {
    if (!(await tab('equipadas'))) return 'sem_aba_sombras';
    await waitFor(() => choices().length > 0 || !!inR('.lvUVazia'), 5000);
    const time = () => choices().find((b) => flat(b) === 'Time');
    const lit = () => !!time() && time().classList.contains('on');
    if (!time()) return inR('.lvUVazia') ? '' : 'sem_filtro_time';
    const on = choices().find((b) => b.classList.contains('on'));
    before = on ? flat(on) : null;
    if (!lit()) {
      time().click();
      if (!(await waitFor(lit, 3000))) return 'sem_filtro_time';
    }
    return '';
  };
  const restore = async () => {
    const b = before && before !== 'Time' ? choices().find((x) => flat(x) === before) : null;
    if (b) { b.click(); await sl(150); }
  };
  // Os quadros das sombras: o do Caçador não tem nível, e o de "escolher a sombra" é `.alvo`.
  const tiles = () => inOrder(allR('button.lvUQuadro:not(.alvo)')
    .filter((t) => /Nv\s*\d/.test(flat(t))));
  const tileKey = (t) => key((t.querySelector('b') || {}).textContent);
  const stageName = () => squash((inL('.lvUPlaca .lvUCab b') || {}).textContent);
  const stageCard = () => card(inL('.lvHeroi .lvCarta:not(.vazia)'));
  // Põe no palco a sombra do quadro e espera a placa dela.
  const focus = async (t) => {
    const k = tileKey(t);
    if (!t.classList.contains('on')) t.click();
    return waitFor(() => key(stageName()) === k, 3000);
  };
  const tileNow = (species) => tiles().find((x) => tileKey(x) === key(species)) || null;
  const findShadow = (species) => everyPage(async () => {
    const t = tileNow(species);
    return t && (await focus(t)) && stageName() === species ? true : null;
  }, true);
"""

# Trecho do altar: os três lugares, limpar e a garantia da passagem.
_ALTAR = r"""
  const slots = () => {
    const a = inL('.lvAltar');
    // Depois de uma falha, os lugares dos materiais mostram as duas cartas perdidas partidas
    // (`.lvFPerdida`): são desenho, não cartas no altar.
    const one = (sel) => (a ? [...a.querySelectorAll(sel + ' .lvCarta:not(.vazia)')] : [])
      .filter((c) => !c.closest('.lvFPerdida'));
    return {head: one('.lvLugar.pri')[0] || null, mats: one('.lvLugar.mat')};
  };
  // Clicar na principal limpa o altar inteiro. O jogo ignora a escolha seguinte por 250 ms.
  const clear = async () => {
    const h = slots().head;
    if (h) { touch(h); await waitFor(() => !slots().head, 2000); await sl(300); }
    return !slots().head && !slots().mats.length;
  };
  // A Fusão na raiz, sem animação nem folha por cima, com o altar limpo e a lista sem filtro.
  const altar = async () => {
    await settle();
    if (!(await tab('fusao'))) return 'sem_aba_fusao';
    // A conexão caiu no meio de uma fusão: o jogo segura as três cartas até conferir. O botão só
    // relê as cartas.
    if (bigText() === 'Conferir as cartas') {
      if (bigOn()) big().click();
      if (!(await waitFor(() => bigText() !== 'Conferir as cartas', 10000))) {
        return 'fusao_pendente';
      }
      await sl(500);
    }
    if (!(await clear())) return 'altar_preso';
    if (!(await noFilter())) return 'filtro_preso';
    return '';
  };
  // Põe a principal (altar vazio) ou o próximo material: clica na carta da lista e espera o lugar.
  const place = async (c) => {
    const count = () => { const s = slots(); return (s.head ? 1 : 0) + s.mats.length; };
    const n = count();
    if (!touch(c)) return false;
    const at = Date.now();  // o jogo muda o altar no próprio clique e ignora o próximo por 250 ms
    const quick = count() === n + 1;
    const ok = quick || await waitFor(() => count() === n + 1, 2000);
    await since(quick ? at : Date.now(), 300);
    return ok && count() === n + 1;
  };
  // Com o altar cheio, a página da direita: a chance, a passagem e a tentativa ("Tentativa 5 de 10.
  // A 10ª é garantida.", ou "9 falhas seguidas: a 10ª é garantida.").
  const reading = () => {
    const pass = inR('.lvFCasos .lvFPassa');
    const to = pass ? flat(pass.querySelector('em')) : '';
    const both = flat(pass);
    const from = to && both.endsWith(to) ? both.slice(0, both.length - to.length).trim() : '';
    const t = flat(inR('.lvFCasos .lvFTentativa'));
    const streak = num(/(\d+) falhas? seguidas?/, t);
    const attempt = streak >= 0 ? streak + 1 : num(/Tentativa (\d+) de \d+/, t);
    const of = streak >= 0 ? num(/a (\d+)ª/, t) : num(/Tentativa \d+ de (\d+)/, t);
    return {
      chance: num(/(\d+)/, flat(inR('.lvFCasos b.num'))),
      passage: from && to ? (from + ' → ' + to).toUpperCase() : '',
      fails: Math.max(0, attempt - 1), attempt, of,
    };
  };
"""

# O que impede a sessão: o anti-AFK (nunca respondido), modal do jogo e janela aberta (a do
# jogador: as cartas nunca fecham janela que não abriram), e o herói numa luta (20/12): na mina
# (`slInMine` no <html>), numa masmorra (o contador do auto-masmorra no HUD, como em
# `dungeon_ui`) ou no Coliseu (`twBattle`, a liga automática).
STATE_JS = r"""({benign}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const benignRe = new RegExp(benign);
  const cls = document.documentElement.classList;
  const dungeon = [...document.querySelectorAll('.slHudCountAuto')].some(vis);
  return {
    fight: cls.contains('slInMine') ? 'mina' : dungeon ? 'masmorra'
      : cls.contains('twBattle') ? 'coliseu' : '',
    afk: [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
      || [...document.querySelectorAll('.slModal')]
        .some((m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText)),
    modals: [...document.querySelectorAll('.slModal')]
      .filter((m) => vis(m) && !benignRe.test(m.innerText))
      .map((m) => (m.innerText || '').slice(0, 60).replace(/\n/g, ' ')),
    windows: [...document.querySelectorAll('.slWin')].filter(vis)
      .map((w) => (w.innerText || '').slice(0, 40).replace(/\n/g, ' ')),
  };
}"""

# Abre o painel (se preciso) e lê as sombras do time e as cartas livres. Deixa o painel aberto na
# Fusão, com o altar limpo. Nunca clica no botão grande que funde.
READ_JS = (
    r"""async ({passes: wantPasses, until}) => {"""
    + _COMMON
    + _OPEN_PANEL
    + _SHADOWS
    + _ALTAR
    + r"""
  const opened = await openPanel('cartas', 'hunter', /^Cartas/i);
  if (!opened.ok) return {ok: false, why: opened.why === 'sem_item' ? 'sem_cartas' : opened.why};
  const bad = await bookState();
  const strip = bad === 'cartas_fora' ? [flat(kid(book(), 'lvFaixa'))] : [];
  if (bad) return {ok: false, why: bad, detail: strip};
  await settle();
  let why = await team();
  if (why) return {ok: false, why};
  const shadows = [];
  const missed = await everyPage(async () => {
    const n = tiles().length;
    for (let i = 0; i < n; i += 1) {
      const t = tiles()[i];
      if (!t || !(await focus(t))) return 'sem_sombra';
      const has = tiles()[i].classList.contains('tem');
      const k = has ? stageCard() : null;
      if (has && !k) return 'sem_sombra';
      const own = inL('.lvUPlaca .lvUNums span[aria-label^="ATK "]');
      shadows.push({
        species: stageName(),
        rank: k ? k.rank : -1,
        attr: k ? k.attr : '',
        atk: Math.max(0, num(/([\d.]+)/, own ? own.getAttribute('aria-label') : '')),
        level: num(/Nv\s*([\d.]+)/, flat(inL('.lvUPlaca .lvURank'))),
      });
    }
    return null;
  }, true);
  if (missed) return {ok: false, why: missed};
  if (!full) return {ok: false, why: miss('lista_incompleta')};
  await restore();
  why = await altar();
  if (why) return {ok: false, why};
  // Sem trio nenhum a Fusão troca a lista de cartas pela conta do que falta (`.lvFFaltas`): aí as
  // livres vêm de "Minhas cartas" (que mostra também as em uso, marcadas).
  await waitFor(() => cards().length > 0 || !!inR('.lvFFaltas'), 3000);
  const trios = cards().length > 0;
  if (!trios) {
    if (!(await tab('cartas'))) return {ok: false, why: 'sem_lista_de_cartas'};
    if (!(await noFilter())) return {ok: false, why: 'filtro_preso'};
    if (!(await waitFor(() => cards().length > 0 || !!inR('.lvUVazia'), 3000))) {
      return {ok: false, why: 'sem_lista_de_cartas'};
    }
  }
  const free = [];
  await everyPage(async () => {
    for (const c of cards()) { const k = card(c); if (isFree(k)) free.push(k); }
    return null;
  });
  if (!full) return {ok: false, why: miss('lista_incompleta')};
  // A garantia de cada passagem com trio: o jogo só a mostra com o altar cheio. Põe uma principal e
  // dois materiais quaisquer (nada é enviado), lê e limpa.
  const passes = {};
  const ranks = wantPasses && trios
    ? [...new Set(free.filter((c) => !c.short).map((c) => c.rank))] : [];
  for (const r of ranks) {
    if (until && Date.now() > until - 15000) break;  // é só para o painel: não gasta o prazo nisso
    const head = await pick((k) => k.rank === r && !k.short);
    if (head && (await place(head))) {
      for (let i = 0; i < 2; i += 1) {
        const m = cards().find((c) => isFree(card(c)));
        if (!m || !(await place(m))) break;
      }
      if (slots().mats.length === 2
          && (await waitFor(() => !!inR('.lvFCasos .lvFTentativa'), 2000))) {
        const t = reading();
        if (t.attempt > 0 && t.of > 0) passes[r] = {fails: t.attempt - 1, of: t.of};
      }
    }
    if (!(await clear())) return {ok: false, why: 'altar_preso'};
  }
  if (!trios) await tab('fusao');
  return {ok: true, shadows, free, passes};
}"""
)

# O nível da área de cada espécie pela busca do Álbum; a escolha do jogador (Todas, No álbum,
# Faltam...) volta como estava. O filtro do funil, não: ele esconderia espécies e é limpo.
AREAS_JS = (
    r"""async ({names, until}) => {"""
    + _COMMON
    + r"""
  if (!win()) return {ok: false, why: 'sem_janela'};
  const bad = await bookState();
  if (bad) return {ok: false, why: bad};
  await settle();
  if (!(await tab('album'))) return {ok: false, why: 'sem_aba_album'};
  const lens = allR('button.lvIb')
    .find((b) => b.getAttribute('aria-label') === 'Buscar no álbum');
  if (lens) lens.click();
  const input = () => inR('.lvABuscaTopo input');
  if (!(await waitFor(() => !!input(), 5000))) return {ok: false, why: 'sem_busca'};
  await sl(300);
  if (!(await noFilter())) return {ok: false, why: 'filtro_preso'};
  const write = (v) => {
    const el = input();
    if (!el) return;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(el, v);
    el.dispatchEvent(new Event('input', {bubbles: true}));
  };
  const kinds = () => allR('.lvABuscaTopo .lvEscolha');
  const onAt = kinds().findIndex((b) => b.classList.contains('on'));
  if (onAt > 0) { kinds()[0].click(); await sl(400); }
  // "Formiga-Soldado. Nv 270. Falta no álbum": o nome inteiro, nunca um pedaço dele.
  const level = (name) => {
    for (const b of allR('.lvLista .lvCarta .lvToque')) {
      const l = squash(b.getAttribute('aria-label'));
      if (l.startsWith(name + '. Nv ')) return num(/^(\d[\d.]*)/, l.slice(name.length + 5));
    }
    return -1;
  };
  const areas = {};
  for (const name of names) {
    if (until && Date.now() > until - 5000) break;  // o que faltar fica para a próxima olhada
    write(name);
    let nv = -1;
    for (let i = 0; i < 10 && nv <= 0 && !late(); i += 1) {
      await sl(200);
      nv = level(name);
      // A lista rola (não tem folhas) e só desenha o que está à vista.
      const roll = inR('.lvABuscaRola');
      if (nv <= 0 && i >= 2 && roll
          && roll.scrollTop + roll.clientHeight < roll.scrollHeight - 2) {
        roll.scrollTop += Math.max(60, roll.clientHeight - 60);
        i -= 1;
      }
    }
    if (nv > 0 || !late()) areas[name] = Math.max(0, nv);  // 0 = procurou e o álbum não mostra
  }
  write('');
  await sl(400);
  if (onAt > 0 && kinds()[onAt]) { kinds()[onAt].click(); await sl(300); }
  await tab('album');
  return {ok: true, areas};
}"""
)

# Uma fusão no altar: a principal e os dois materiais pedidos, conferidos no altar antes do FUNDIR;
# a animação pula assim que o jogo deixa. Carta em uso (a mesma espécie pode estar noutra sombra)
# nunca é principal nem material.
FUSE_JS = (
    r"""async ({principal, materials, until}) => {"""
    + _COMMON
    + _ALTAR
    + r"""
  if (!win()) return {ok: false, why: 'sem_janela'};
  const bad = await bookState();
  if (bad) return {ok: false, why: bad};
  const why = await altar();
  if (why) return {ok: false, why};
  const quit = async (r) => { await clear(); return {ok: false, ...r}; };
  const head = await pick((k) => same(k, principal));
  if (!head) return {ok: false, why: miss('sem_principal'), refused: principal};
  const headIn = () => { const k = card(slots().head); return isFree(k) && same(k, principal); };
  if (!(await place(head)) || !headIn()) return quit({why: 'principal'});
  if (slots().mats.length) return quit({why: 'material_preso'});
  for (const want of materials) {
    const c = await pick((k) => same(k, want));
    if (!c) return quit({why: miss('sem_material'), refused: want, detail: [want.species]});
    if (!(await place(c))) return quit({why: 'material_recusado', detail: [want.species]});
  }
  const asked = () => {
    const put = slots().mats.map(card);
    return headIn() && put.length === 2 && put.every(isFree) && materials.length === 2
      && materials.every((m) => put.filter((k) => same(k, m)).length
        === materials.filter((x) => same(x, m)).length);
  };
  if (!asked()) {
    const seen = [slots().head, ...slots().mats].map((c) => label(card(c)));
    return quit({why: 'altar_diferente', detail: seen});
  }
  await waitFor(() => !!inR('.lvFCasos .lvFPassa'), 3000);
  const info = reading();
  // A página da direita tem de falar da mesma passagem ("Épico → Lendário").
  const passage = (RANKS[principal.rank] + ' → ' + RANKS[principal.rank + 1]).toUpperCase();
  if (info.passage !== passage) {
    return quit({why: 'altar_diferente', info, detail: [info.passage]});
  }
  // O botão grande só acende meio segundo depois da última carta; com motivo escrito ("Bolsa cheia:
  // libere 1 espaço") fica apagado.
  if (!(await waitFor(() => bigText() === 'Fundir' && bigOn(), 4000))) {
    return quit({why: 'sem_fundir', info, detail: [flat(big())]});
  }
  if (late()) return quit({why: 'prazo', info});
  if (!asked() || bigText() !== 'Fundir') return quit({why: 'altar_diferente', info});
  const said = listen(toasts());
  big().click();
  const {result, text} = await film(25000);
  if (!result) {
    await sl(400);
    return {ok: false, why: 'sem_resultado', info, detail: said()};
  }
  return {ok: true, why: result, info, detail: [text]};
}"""
)

# Tira a carta da sombra do time (ela volta livre): o ✕ da carta no palco, com o nome da sombra no
# rótulo ("Tirar a carta de Formiga-Soldado").
UNEQUIP_JS = (
    r"""async ({species, until}) => {"""
    + _COMMON
    + _SHADOWS
    + r"""
  if (!win()) return {ok: false, why: 'sem_janela'};
  const bad = await bookState();
  if (bad) return {ok: false, why: bad};
  await settle();
  const why = await team();
  if (why) return {ok: false, why};
  const done = async (r) => { await restore(); return r; };
  if (!(await findShadow(species))) return done({ok: false, why: miss('sem_sombra')});
  const worn = () => { const t = tileNow(species); return !t || t.classList.contains('tem'); };
  if (!worn()) return done({ok: true, why: 'vazia'});
  const b = inL('.lvHeroi button.lvTira');
  if (!b || b.getAttribute('aria-label') !== 'Tirar a carta de ' + species) {
    return done({ok: false, why: 'sem_remover'});
  }
  if (late()) return done({ok: false, why: 'prazo'});
  const said = listen(toasts());
  b.click();
  // O jogo engole qualquer clique por 350 ms depois deste.
  await sl(500);
  const out = await waitFor(() => { said(); return !worn() && !stageCard(); }, 8000);
  return done(out ? {ok: true} : {ok: false, why: 'nao_saiu', detail: said()});
}"""
)

# Põe na sombra vazia do time a carta livre da espécie com a raridade e o atributo pedidos: "Equipar
# carta" abre a folha "Carta para <sombra>", a carta clicada vai para o palco e "Equipar" a põe.
EQUIP_JS = (
    r"""async ({species, rank, attr, until}) => {"""
    + _COMMON
    + _SHADOWS
    + r"""
  if (!win()) return {ok: false, why: 'sem_janela'};
  const bad = await bookState();
  if (bad) return {ok: false, why: bad};
  await settle();
  const why = await team();
  if (why) return {ok: false, why};
  const above = () => flat(inR('.lvTitulo .acima'));
  const done = async (r) => {
    // Da folha "Carta para" a aba volta à lista das sombras.
    if (above()) await tab('equipadas');
    await restore();
    return r;
  };
  if (!(await findShadow(species))) return done({ok: false, why: miss('sem_sombra')});
  if (tileNow(species).classList.contains('tem') || stageCard()) {
    return done({ok: false, why: 'ocupada'});
  }
  if (bigText() !== 'Equipar carta' || !bigOn()) {
    return done({ok: false, why: 'sem_carta', detail: [bigText()]});
  }
  big().click();
  const opened = await waitFor(() => above() === 'Carta para' && title() === species, 4000);
  if (!opened) return done({ok: false, why: 'sem_folha'});
  await sl(500);  // o botão grande ignora por 450 ms o clique num texto novo
  const want = {species, rank, attr};
  const seen = [];
  const c = await everyPage(async () => {
    for (const x of cards()) {
      const k = card(x);
      if (isFree(k) && same(k, want)) return x;
      seen.push(label(k));
    }
    return null;
  });
  if (!c) return done({ok: false, why: miss('sem_essa_carta'), detail: seen});
  touch(c);
  const chosen = () => same(card(inL('figure.nova .lvCarta')), want)
    && !inL('figure:not(.nova) .lvCarta') && title() === species;
  if (!(await waitFor(chosen, 3000))) {
    return done({ok: false, why: 'sem_essa_carta', detail: seen});
  }
  if (!(await waitFor(() => bigText() === 'Equipar' && bigOn(), 3000))) {
    return done({ok: false, why: 'sem_carta', detail: [flat(big())]});
  }
  if (late()) return done({ok: false, why: 'prazo'});
  if (!chosen()) return done({ok: false, why: 'sem_essa_carta', detail: seen});
  const said = listen(toasts());
  big().click();
  await sl(500);  // o jogo engole qualquer clique por 350 ms depois deste
  // Posta a carta, o livro volta sozinho às Equipadas com a sombra no palco.
  await waitFor(() => { said(); return stageName() === species && !!stageCard(); }, 8000);
  const got = stageName() === species ? stageCard() : null;
  if (same(got, want)) return done({ok: true, rank: got.rank});
  return done({ok: false, why: 'nao_entrou', detail: got ? [label(got)] : said()});
}"""
)

# Sem ninguém na tela remota (a sessão só roda assim), as janelas que sobraram abertas fecham pelo ✕
# ou Esc, como as masmorras fazem com os modais (dono, 29/11: "pode fechar as janelas que aparecem
# e que não vai usar").
CLOSE_WINDOWS_JS = (
    r"""async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _CLOSE_WIN
    + r"""
  const closed = [];
  for (const w of [...document.querySelectorAll('.slWin')].filter(vis)) {
    const name = ((w.querySelector('.slWinTitle') || w).textContent || '').replace(/\s+/g, ' ').trim().slice(0, 30);
    const how = await closeWin(w);
    if (how !== 'aberta') closed.push('fechou ' + name);
  }
  return {ok: true, detail: closed};
}"""
)

CLOSE_JS = (
    r"""async () => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;"""
    + _CLOSE_WIN
    + r"""
  const w = document.querySelector('.slWin.slPanel-cartas');
  if (!w) return {ok: true};
  const how = await closeWin(w);
  return how === 'aberta' ? {ok: false, why: 'janela_aberta'} : {ok: true, detail: [how]};
}"""
)


@dataclass(frozen=True, slots=True)
class Shadow:
    species: str
    rank: int  # -1 = sem carta
    attr: str = ""
    atk: int = 0
    level: int = 0

    @property
    def card(self) -> bool:
        return self.rank >= 0


@dataclass(frozen=True, slots=True)
class Card:
    species: str
    rank: int
    attr: str
    qty: int = 1

    def arg(self) -> dict[str, Any]:
        return {"species": self.species, "rank": self.rank, "attr": self.attr}


@dataclass(frozen=True, slots=True)
class Fused:
    ok: bool
    why: str = ""  # ok | falha, ou o motivo de não ter fundido
    chance: int = -1
    passage: str = ""
    fails: int = 0  # falhas seguidas da passagem antes desta
    attempt: int = -1
    of: int = -1
    detail: tuple[str, ...] = field(default_factory=tuple)
    refused: Card | None = None  # a carta que o altar não ofereceu (nada foi fundido)

    @property
    def up(self) -> bool:
        return self.ok and self.why == "ok"


@dataclass(frozen=True, slots=True)
class Result:
    ok: bool
    why: str = ""
    detail: tuple[str, ...] = field(default_factory=tuple)


@dataclass(frozen=True, slots=True)
class Read:
    """Uma leitura do painel: as sombras, as cartas livres e a garantia de cada passagem que o
    painel mostrou ({raridade: (falhas seguidas, a garantida)})."""

    result: Result
    shadows: list[Shadow] = field(default_factory=list)
    free: list[Card] = field(default_factory=list)
    passes: dict[int, tuple[int, int]] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class Screen:
    afk: bool = False
    modals: tuple[str, ...] = ()
    windows: tuple[str, ...] = ()
    fight: str = ""  # "mina", "masmorra", "coliseu" ou vazio


def _int(value: object, default: int = -1) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) else default


def _result(raw: Any) -> Result:
    if not isinstance(raw, dict):
        return Result(False, "resposta_invalida")
    detail = raw.get("detail")
    items = tuple(str(d) for d in detail) if isinstance(detail, list) else ()
    return Result(bool(raw.get("ok")), str(raw.get("why") or ""), items)


def _card(raw: object) -> Card | None:
    if not isinstance(raw, dict) or not raw.get("species"):
        return None
    rank = _int(raw.get("rank"))
    if rank < 0:
        return None
    qty = max(1, _int(raw.get("qty"), 1))
    return Card(str(raw["species"]), rank, str(raw.get("attr") or ""), qty)


def _shadow(raw: object) -> Shadow | None:
    if not isinstance(raw, dict) or not raw.get("species"):
        return None
    return Shadow(str(raw["species"]), _int(raw.get("rank")), str(raw.get("attr") or ""),
                  max(0, _int(raw.get("atk"), 0)), max(0, _int(raw.get("level"), 0)))  # fmt: skip


class CardsUI:
    def __init__(self, page: Page, rules: Callable[[], list[list[str]]] = builtin_arg) -> None:
        self._page = page
        self._rules = rules
        self._passes_at = -PASSES_EVERY_S  # quando a garantia das passagens foi lida

    async def _run(self, script: str, arg: dict[str, Any] | None = None) -> Any:
        """Um passo do livro com o prazo (`until`, epoch em ms), como no mercado: o JS não faz o
        clique sem volta depois dele, e o Python só desiste depois do prazo mais a folga."""
        until = int((time.time() + CARDS_BUDGET_S) * 1000)
        return await self._page.evaluate(
            script, {**(arg or {}), "until": until}, CARDS_BUDGET_S + CARDS_GRACE_S
        )

    async def screen(self) -> Screen:
        raw = await self._page.evaluate(STATE_JS, {"benign": BENIGN_MODALS})
        if not isinstance(raw, dict):
            return Screen()
        return Screen(bool(raw.get("afk")), tuple(str(m) for m in raw.get("modals") or ()),
                      tuple(str(w) for w in raw.get("windows") or ()),
                      str(raw.get("fight") or ""))  # fmt: skip

    async def clear(self) -> Result:
        """Fecha os modais (as regras e o Esc) e as janelas que sobraram (✕ ou Esc)."""
        arg = {"known": self._rules(), "esc": True, "benign": BENIGN_MODALS, "skip": ""}
        modals = _result(await self._page.evaluate(CLOSE_MODALS_JS, arg))
        windows = _result(await self._page.evaluate(CLOSE_WINDOWS_JS))
        return Result(modals.ok and windows.ok, modals.why or windows.why,
                      modals.detail + windows.detail)  # fmt: skip

    async def read(self) -> Read:
        # `monotonic`: o relógio da máquina pode andar para trás.
        fresh = time.monotonic() - self._passes_at < PASSES_EVERY_S
        raw = await self._run(READ_JS, {"passes": not fresh})
        result = _result(raw)
        if not result.ok or not isinstance(raw, dict):
            return Read(result)
        shadows = [s for s in map(_shadow, raw.get("shadows") or []) if s is not None]
        free = [c for c in map(_card, raw.get("free") or []) if c is not None]
        passes: dict[int, tuple[int, int]] = {}
        seen = raw.get("passes")
        for rank, p in seen.items() if isinstance(seen, dict) else ():
            if isinstance(p, dict) and str(rank).isdigit():
                fails, of = _int(p.get("fails")), _int(p.get("of"))
                if fails >= 0 and of > 0:
                    passes[int(rank)] = (fails, of)
        if passes:
            self._passes_at = time.monotonic()
        return Read(result, shadows, free, passes)

    async def areas(self, names: list[str]) -> tuple[Result, dict[str, int]]:
        """O nível da área das espécies que deu tempo de procurar; 0 = o álbum não mostra."""
        raw = await self._run(AREAS_JS, {"names": names})
        result = _result(raw)
        found: dict[str, int] = {}
        if result.ok and isinstance(raw, dict) and isinstance(raw.get("areas"), dict):
            for name, level in raw["areas"].items():
                if _int(level) >= 0:
                    found[str(name)] = level
        return result, found

    async def fuse(self, principal: Card, materials: tuple[Card, Card]) -> Fused:
        arg = {"principal": principal.arg(), "materials": [m.arg() for m in materials]}
        raw = await self._run(FUSE_JS, arg)
        result = _result(raw)
        info = raw.get("info") if isinstance(raw, dict) else None
        info = info if isinstance(info, dict) else {}
        # Só com a lista inteira vista: cortada pelo prazo, o motivo é "prazo".
        missing = not result.ok and result.why in ("sem_principal", "sem_material")
        refused = _card(raw.get("refused")) if missing and isinstance(raw, dict) else None
        return Fused(result.ok, result.why, _int(info.get("chance")),
                     str(info.get("passage") or ""), max(0, _int(info.get("fails"), 0)),
                     _int(info.get("attempt")), _int(info.get("of")), result.detail,
                     refused)  # fmt: skip

    async def unequip(self, species: str) -> Result:
        return _result(await self._run(UNEQUIP_JS, {"species": species}))

    async def equip(self, species: str, rank: int, attr: str) -> Result:
        return _result(await self._run(EQUIP_JS, {"species": species, "rank": rank, "attr": attr}))

    async def close(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_JS))
