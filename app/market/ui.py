"""A interface do Mercado pelo DOM: só navegar e ler (F1). Cada passo é uma função JS autocontida
executada com `page.evaluate` (nada fica injetado na página) e usa `element.click()`: evento
sintético, `isTrusted=false`, que o jogo não conta como presença. Mouse e teclado do Playwright não
são usados.

Seletores lidos no laboratório de 29/11 (e na trade 1): dock `button.slHudDockBtn[data-cat]`,
gaveta `button.slHudDrawerItem`, janela `.slWin.slPanel-market`, abas `.slTab`, fechar
`.slWinClose`. Os dados vêm pelo protocolo (feed); a tela só dispara as consultas.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Any, Protocol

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
# Janelas que o próprio jogo abre (o Jornal abre no login): podem ser fechadas.
SYSTEM_WINDOWS = ("slPanel-news",)
# Janelas do próprio mercado: não contam como "janela do usuário".
MARKET_WINDOWS = ("slPanel-market", "slPanel-mail")

PREPARE_JS = """async ({benign, system, own, popups}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const afk = [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
    || [...document.querySelectorAll('.slModal')].some(
      (m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText));
  if (afk) return {ok: false, why: 'afk'};
  // Fecha as janelas que o robô não usa: parte do título e sobe até achar o fechar DELA. Nunca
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
  const modals = [...document.querySelectorAll('.slModal')]
    .filter((m) => vis(m) && !benignRe.test(m.innerText))
    .map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' '));
  if (modals.length) return {ok: false, why: 'modal', detail: modals};
  let closed = 0;
  for (const w of [...document.querySelectorAll('.slWin')].filter(vis)) {
    if (system.some((c) => w.classList.contains(c))) {
      const x = w.querySelector('.slWinClose');
      if (x) { x.click(); closed += 1; await sl(300); }
    }
  }
  const windows = [...document.querySelectorAll('.slWin')]
    .filter((w) => vis(w) && !own.some((c) => w.classList.contains(c)))
    .map((w) => (w.innerText || '').slice(0, 30).replace(/\\n/g, ' '));
  if (windows.length) return {ok: false, why: 'janela', detail: windows};
  return {ok: true, closed, detail: closedPopups};
}"""

OPEN_MARKET_JS = """async ({until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const win = () => document.querySelector('.slWin.slPanel-market');
  let w = win();
  if (!w) {
    const dock = [...document.querySelectorAll('button.slHudDockBtn')]
      .find((b) => b.dataset.cat === 'economy');
    if (!dock) return {ok: false, why: 'sem_dock'};
    dock.click();
    await sl(500);
    const item = [...document.querySelectorAll('button.slHudDrawerItem')]
      .find((b) => /^Mercado/i.test((b.innerText || '').trim()));
    if (!item) return {ok: false, why: 'sem_mercado'};
    item.click();
    while (!(w = win()) && Date.now() < until) await sl(250);
    if (!w) return {ok: false, why: 'sem_janela'};
  }
  while (/Carregando/.test(w.innerText.slice(0, 300)) && Date.now() < until) await sl(250);
  return {ok: true};
}"""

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

CLOSE_MARKET_JS = """async () => {
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: true};
  const x = w.querySelector('.slWinClose');
  if (x) x.click();
  return {ok: true};
}"""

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

# Correio, o começo de todo ciclo (regra do dono, 29/11): carta nova = algo vendeu, comprou,
# venceu ou voltou. Reivindica tudo de uma vez ("REIVINDICAR TUDO"); um a um só se o botão não
# existir. Devolve `why`: nada | tudo | um_a_um | preso (há carta e nada para clicar), e em
# `detail` "mudou" ou "igual" (as pendentes depois do clique: o runner vê se a reivindicação andou).
CLAIM_MAIL_JS = """async ({until}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  let w = document.querySelector('.slWin.slPanel-mail');
  if (!w) {
    const s = [...document.querySelectorAll('button.slHudDockBtn')].find((b) => b.dataset.cat === 'social');
    if (!s) return {ok: false, why: 'sem_dock'};
    s.click();
    await sl(600);
    const c = [...document.querySelectorAll('button.slHudDrawerItem')]
      .find((b) => /^Correio/i.test((b.innerText || '').trim()));
    if (!c) return {ok: false, why: 'sem_correio'};
    c.click();
    while (!(w = document.querySelector('.slWin.slPanel-mail')) && Date.now() < until) await sl(300);
  }
  if (!w) return {ok: false, why: 'sem_janela'};
  await sl(600);
  // Com a CPU no teto o correio leva segundos para listar ("Abrindo o Correio…"), e o
  // "REIVINDICAR TUDO" fica desabilitado até lá (29/11): espera a lista, dentro do prazo.
  while (/Abrindo o Correio|Carregando/i.test(w.innerText.slice(0, 600)) && Date.now() < until) await sl(300);
  if (/Abrindo o Correio|Carregando/i.test(w.innerText.slice(0, 600))) {
    const x0 = w.querySelector('.slWinClose');
    if (x0) x0.click();
    return {ok: false, why: 'correio_lento'};
  }
  // O jogo põe texto em maiúsculas por CSS e o innerText já vem assim: comparar sem caixa.
  const pendingText = () => w.innerText.split(/JÁ REIVINDICADAS/i)[0].replace(/\\s+/g, ' ').trim();
  const buttons = () => [...w.querySelectorAll('button, [role=button]')]
    .filter((b) => !b.disabled && b.getBoundingClientRect().width > 0);
  const label = (b) => (b.innerText || '').replace(/\\s+/g, ' ').trim();
  const before = pendingText();
  let mode = 'nada';
  if (!/Nada para reivindicar/i.test(before)) {
    const all = buttons().find((b) => /^REIVINDICAR TUDO/i.test(label(b)));
    if (all && Date.now() < until) {
      all.click(); mode = 'tudo';
      await sl(1500);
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
  const x = w.querySelector('.slWinClose');
  if (x) x.click();
  await sl(300);
  return {ok: true, why: mode, detail: [before === after ? 'igual' : 'mudou', ...seen]};
}"""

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

TAB_EXCHANGE = "Câmbio"
TAB_MINE = "Minhas vendas"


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


def _result(raw: Any) -> StepResult:
    if not isinstance(raw, dict):
        return StepResult(False, "resposta_invalida")
    detail = raw.get("detail")
    text = "; ".join(str(d) for d in detail) if isinstance(detail, list) else str(detail or "")
    return StepResult(bool(raw.get("ok")), str(raw.get("why") or ""), text[:600])


class MarketUI:
    def __init__(self, page: Page) -> None:
        self._page = page

    async def _run(self, script: str, arg: dict[str, Any], budget_s: float) -> StepResult:
        """Um passo com prazo: o JS recebe `until` e o Python espera o prazo mais a folga."""
        until = int((time.time() + budget_s) * 1000)
        raw = await self._page.evaluate(script, {**arg, "until": until}, wait_s=budget_s + GRACE_S)
        return _result(raw)

    async def prepare(self) -> StepResult:
        """AFK, modal desconhecido ou janela aberta: não mexe. Fecha só o Jornal do login."""
        arg = {"benign": BENIGN_MODALS, "system": list(SYSTEM_WINDOWS), "own": list(MARKET_WINDOWS),
               "popups": POPUP_TITLES}  # fmt: skip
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

    async def claim_mail(self) -> StepResult:
        return await self._run(CLAIM_MAIL_JS, {}, ACT_BUDGET_S)

    async def probe_forms(self, order_item: str, sell_items: list[str]) -> dict[str, Any]:
        """A sonda devolve a descrição crua (vai para um arquivo do slot, não para o painel)."""
        until = int((time.time() + ACT_BUDGET_S) * 1000)
        arg = {"until": until, "orderItem": order_item, "sellItems": sell_items}
        raw = await self._page.evaluate(PROBE_FORMS_JS, arg, wait_s=ACT_BUDGET_S + GRACE_S)
        return raw if isinstance(raw, dict) else {"ok": False, "why": "resposta_invalida"}
