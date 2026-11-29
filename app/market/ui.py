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
  // Fecha as janelas que o robô não usa: parte do título e sobe até achar o fechar DELA (para antes
  // do fundo da tela inteira, para nunca clicar no fechar de outra coisa). Nunca dentro de
  // .slScreen (bloqueio e login, que o supervisor lê) nem em pagar/comprar/abrir/aceitar/confirmar.
  const popupRe = new RegExp(popups, 'i');
  const label = (b) => ((b.innerText || '').trim() || b.getAttribute('aria-label') || b.title || '').replace(/\\s+/g, ' ').trim();
  const isClose = (b) => /^(✕|\\u00d7|x|fechar|decidir depois)$/i.test(label(b)) || /^(fechar|close)/i.test(b.getAttribute('aria-label') || '');
  const danger = /pagar|comprar|confirmar|aceitar|abrir|assumir/i;
  const screen = window.innerWidth * window.innerHeight;
  const closedPopups = [];
  for (let round = 0; round < 5 && popupRe.test(document.body.textContent || ''); round += 1) {
    const titles = [...document.querySelectorAll('h1,h2,h3,h4,div,span,p,strong,b')].filter((el) =>
      vis(el) && !el.closest('.slScreen') && popupRe.test(el.textContent || '')
      && ![...el.children].some((c) => popupRe.test(c.textContent || '')));
    let hit = null;
    for (const t of titles) {
      for (let p = t, k = 0; p && p !== document.body && k < 8; p = p.parentElement, k += 1) {
        const r = p.getBoundingClientRect();
        if (screen > 0 && r.width * r.height >= screen * 0.95) break;
        const btn = [...p.querySelectorAll('button,[role=button]')]
          .find((b) => vis(b) && isClose(b) && !danger.test(label(b)));
        if (btn) { hit = {t, btn}; break; }
      }
      if (hit) break;
    }
    if (!hit) break;
    closedPopups.push((hit.t.textContent || '').replace(/\\s+/g, ' ').trim().slice(0, 40));
    hit.btn.click();
    await sl(500);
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
CANCEL_EXCHANGE_JS = """async ({prefix, total, until}) => {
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
  if (rows.length !== 1) return {ok: false, why: rows.length ? 'ambigua' : 'nao_achei'};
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

    async def cancel_exchange(self, selling: bool, diamonds: int, gold: int) -> StepResult:
        """Cancela a ordem de câmbio que tem estes números (linha única em Minhas vendas)."""
        if selling:
            arg = {"prefix": f"{diamonds} Diamante", "total": br_number(gold)}
        else:
            arg = {"prefix": f"{br_number(gold)} Ouro", "total": f"/ {diamonds} /"}
        return await self._run(CANCEL_EXCHANGE_JS, arg, ACT_BUDGET_S)

    async def claim_mail(self) -> StepResult:
        return await self._run(CLAIM_MAIL_JS, {}, ACT_BUDGET_S)
