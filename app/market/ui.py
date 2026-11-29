"""A interface do Mercado pelo DOM: só navegar e ler (F1). Cada passo é uma função JS autocontida
executada com `page.evaluate` (nada fica injetado na página) e usa `element.click()`: evento
sintético, `isTrusted=false`, que o jogo não conta como presença. Mouse e teclado do Playwright não
são usados.

Seletores lidos no laboratório de 29/11 (e na trade 1): dock `button.slHudDockBtn[data-cat]`,
gaveta `button.slHudDrawerItem`, janela `.slWin.slPanel-market`, abas `.slTab`, fechar
`.slWinClose`. Os dados vêm pelo protocolo (feed); a tela só dispara as consultas.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Protocol

STEP_TIMEOUT_S = 30.0

# Modais que aparecem sozinhos e não pedem nada (vistos pela trade 1): não bloqueiam a leitura.
BENIGN_MODALS = r"CONVITE PARA A DUNGEON|LIVE DO LEVELING IDLE|CHAVE LIBERADA|TESTE DE PROMO|VÍDEO DO LEVELING IDLE"  # noqa: E501
# Janelas que o próprio jogo abre (o Jornal abre no login): podem ser fechadas.
SYSTEM_WINDOWS = ("slPanel-news",)
# Janelas do próprio mercado: não contam como "janela do usuário".
MARKET_WINDOWS = ("slPanel-market", "slPanel-mail")

PREPARE_JS = """async ({benign, system, own}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const afk = [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
    || [...document.querySelectorAll('.slModal')].some(
      (m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText));
  if (afk) return {ok: false, why: 'afk'};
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
  return {ok: true, closed};
}"""

OPEN_MARKET_JS = """async () => {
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
    for (let i = 0; i < 40 && !(w = win()); i += 1) await sl(250);
    if (!w) return {ok: false, why: 'sem_janela'};
  }
  for (let i = 0; i < 40 && /Carregando/.test(w.innerText.slice(0, 300)); i += 1) await sl(250);
  return {ok: true};
}"""

SHOW_TAB_JS = """async (name) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: false, why: 'sem_janela'};
  const tab = [...w.querySelectorAll('.slTab')]
    .find((t) => (t.innerText || '').trim().startsWith(name));
  if (!tab) return {ok: false, why: 'sem_aba'};
  tab.click();
  await sl(400);
  for (let i = 0; i < 40 && /Carregando/.test(w.innerText.slice(0, 600)); i += 1) await sl(250);
  return {ok: true};
}"""

CLOSE_MARKET_JS = """async () => {
  const w = document.querySelector('.slWin.slPanel-market');
  if (!w) return {ok: true};
  const x = w.querySelector('.slWinClose');
  if (x) x.click();
  return {ok: true};
}"""

TAB_EXCHANGE = "Câmbio"
TAB_MINE = "Minhas vendas"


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
    return StepResult(bool(raw.get("ok")), str(raw.get("why") or ""), text[:200])


class MarketUI:
    def __init__(self, page: Page) -> None:
        self._page = page

    async def prepare(self) -> StepResult:
        """AFK, modal desconhecido ou janela aberta: não mexe. Fecha só o Jornal do login."""
        raw = await self._page.evaluate(
            PREPARE_JS,
            {"benign": BENIGN_MODALS, "system": list(SYSTEM_WINDOWS), "own": list(MARKET_WINDOWS)},
        )
        return _result(raw)

    async def open_market(self) -> StepResult:
        return _result(await self._page.evaluate(OPEN_MARKET_JS))

    async def show_tab(self, name: str) -> StepResult:
        return _result(await self._page.evaluate(SHOW_TAB_JS, name))

    async def close_market(self) -> StepResult:
        return _result(await self._page.evaluate(CLOSE_MARKET_JS))
