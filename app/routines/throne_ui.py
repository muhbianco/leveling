"""O Trono da Tormenta pela página: scripts de uma execução, como os da mina e das masmorras.
Aprendido na tela em 01/01/2027, com o dono (chefe Abyron, Normal, Desafio 2).

O que é de onde:
- DOM: a janela `.slWin.slPanel-trono-tormenta` (dock EVENTOS → "Trono da Tormenta"). Os chefes são
  `button.tnCard` (`is-dark` ainda não chegou, `is-done` "Vencido hoje"); os Desafios, `.tnDot`
  (`is-next` o da vez, `is-won`, `is-locked`); o botão de baixo, `.tnStart`, diz "CRIAR GRUPO" e
  depois "COMEÇAR A LUTA"; `.tnCount` é o tamanho do grupo ("1/5"). Na luta o `<html>` tem `slTrono`
  e, na mecânica, `slCinema`. O fim é um `.slHudPopup` ("VITÓRIA NO TRONO", "NÃO FOI DESSA VEZ!").
- A luta: o motor do chefe, dentro do jogo (`world.torreFx.art`). `motor.FX.avisos` são os golpes
  marcados no chão (círculo, cone ou linha, com a hora do impacto em `tImp`, no relógio
  `motor.rel`), `motor.GO.M.estado()` o que segue ativo depois da marca (o jato, as ondas) e
  `motor.B.mapa.grid` onde dá para pisar. `mec.motor.ME.m()` é a mecânica em andamento: qual é,
  em que fase está e as peças dela. O gancho só lê; nada é mandado ao servidor por fora do jogo: o
  herói anda pelas teclas, toca no desenho do jogo e usa os botões, como o jogador.
- As peças: a bolsa (`.slWin.slPanel-inventory`), com um `.slInvEq` por lugar do corpo.
- Talentos e Status: as árvores são `button.slTalSlot` e os slots de atributos `button.slCharSlot`
  (`aria-pressed`). A troca é grátis, sem pergunta, e só na cidade inicial (Seul).

Regras medidas na luta (01/01):
- A vida do chefe sai do Poder do herói na hora em que ele entra, até o primeiro dano: 5 bi com as
  peças, 107 milhões sem elas (Poder de 18,3 milhões para 0,15). Depois do primeiro dano, ela só é
  refeita em passos de até 3x, para cima ou (no começo de uma mecânica) para baixo, mantendo a
  porcentagem, e em exatos 50% ele fica imune até o passo seguinte. É o truque do dono ("tenta
  remover os itens, entra na luta. depois equipa"): entrar sem as peças, dar um dano, desviar até
  acertar uma mecânica com a vida dele já pequena, vestir tudo e gastar os golpes de uma vez. Cerca
  de 1:30 de luta, contra 5:41 da normal.
- Perder não gasta nada e não tira o Desafio; são 5 corações, e cada queda gasta um.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from app.market.ui import Page
from app.routines.dungeon_ui import Result, _result

# Os chefes cujas mecânicas o keeper sabe. Só o Abyron já foi visto na tela; os outros chegam com o
# tempo (o 2º em 04/01), e as mecânicas deles vêm do cliente do jogo (`throne_js/others.js`).
KNOWN_BOSSES = ("Abyron", "Tauron", "Zefira", "Voltrak")
# Os golpes do Arqueiro que o truque usa: o que aumenta o dano, os pequenos (até os 50%), o que
# passa dos 50% e o maior (logo depois do passo da vida). Sem eles (outra classe), a luta é normal.
SKILLS: dict[str, Any] = {
    "buff": "Foco do Caçador",
    "small": ["Disparo Duplo", "Tiro Preciso"],
    "gate": "Chuva de Flechas",
    "big": "Sentença do Julgamento",
    # A vida que o estouro tira antes de o jogo refazer a dele (~1 s): a Sentença tirou de 72 a 132
    # milhões nas 12 entradas de 01/01.
    "burst": 60_000_000,
    # Sem as peças são ~0,17 milhão por segundo: com a vida nisto, menos de 2 min até o fim.
    "naked": 20_000_000,
}
SLOT_TALENTS = "talents"
SLOT_STATUS = "status"
# Os scripts de muitos cliques (onze peças, a bolsa inteira): com a hel1 cheia passam dos 30 s dos
# outros pedidos, e estourar no meio deles deixaria o herói sem parte das peças.
LONG_S = 120.0

_HELP = r"""
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\s+/g, ' ').trim();
"""

# O que a rotina olha a cada passo, só DOM.
STATE_JS = (
    "() => {"
    + _HELP
    + r"""
  const cls = document.documentElement.classList;
  const end = [...document.querySelectorAll('.slHudPopup')].filter(vis)
    .find((p) => /VITÓRIA NO TRONO|NÃO FOI DESSA VEZ/i.test(text(p)));
  return {
    inThrone: cls.contains('slTrono') && !cls.contains('slTronoMenu'),
    afk: [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
      || [...document.querySelectorAll('.slModal')]
        .some((m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(text(m))),
    ended: !!end,
    won: !!end && /VITÓRIA NO TRONO/i.test(text(end)),
    text: end ? text(end).replace(/✕|FECHAR|TENTAR DE NOVO/gi, '').trim().slice(0, 400) : '',
    skills: [...document.querySelectorAll('button.slHudSkill')]
      .map((b) => (b.getAttribute('aria-label') || '').trim()).filter(Boolean),
  };
}"""
)

# As janelas que o jogo abre por cima ao entrar (o aviso do evento de guilda, a fila de avisos) e
# que não são `.slModal`, das quais as rotinas já cuidam: com uma na frente, a tecla da bolsa não
# abre nada (visto em 01/01, com o herói sem as peças depois de a página recarregar). Só pelo ✕ ou
# por "Fechar"/"Entendi" dela; o aviso de AFK nunca é tocado.
CLEAR_JS = (
    "async () => {"
    + _HELP
    + r"""
  const closed = [];
  for (let round = 0; round < 5; round += 1) {
    const top = [...document.querySelectorAll('.slLayer-modal > *')].filter(vis)
      .filter((e) => !e.matches('.slModalFundo,.slModal,.twAfk,.dbkAfk')
        && !e.querySelector('.slModal,.twAfk,.dbkAfk')
        && !/ainda está aí|ESTOU AQUI/i.test(text(e))).pop();
    if (!top) break;
    const b = [...top.querySelectorAll('button')].filter(vis)
      .find((x) => /^(✕|Fechar|Entendi)$/i.test(text(x))
        || /^Fechar$/i.test(x.getAttribute('aria-label') || ''));
    if (!b) break;
    closed.push((text(top.querySelector('h1,h2,h3,h4')) || text(top)).slice(0, 40));
    b.click();
    await sl(400);
  }
  return {ok: true, detail: closed};
}"""
)

CLOSE_END_JS = (
    "async () => {"
    + _HELP
    + r"""
  const end = [...document.querySelectorAll('.slHudPopup')].filter(vis)
    .find((p) => /VITÓRIA NO TRONO|NÃO FOI DESSA VEZ/i.test(text(p)));
  if (!end) return {ok: true, why: 'sem_fim'};
  const b = [...end.querySelectorAll('button')].find((x) => /^Fechar$/i.test(text(x)));
  if (!b) return {ok: false, why: 'sem_fechar'};
  b.click();
  for (let i = 0; i < 40 && document.documentElement.classList.contains('slTrono'); i += 1) {
    await sl(500);
  }
  return document.documentElement.classList.contains('slTrono')
    ? {ok: false, why: 'ainda_no_trono'} : {ok: true};
}"""
)

_PANEL = (
    _HELP
    + r"""
  const panel = () => document.querySelector('.slWin.slPanel-trono-tormenta');
  const openPanel = async () => {
    if (!panel()) {
      const dock = [...document.querySelectorAll('button.slHudDockBtn')]
        .find((b) => b.dataset.cat === 'events');
      if (!dock) return 'sem_dock';
      const item = () => [...document.querySelectorAll('button.slHudDrawerItem')]
        .filter(vis).find((b) => /^Trono da Tormenta/i.test(text(b)));
      // A gaveta pode demorar, e o clique com ela aberta a fecha: espera, e clica de novo só se ela
      // não veio (01/01: 0,6 s não bastou logo depois de mexer na bolsa).
      for (let k = 0; k < 3 && !item(); k += 1) {
        dock.click();
        for (let i = 0; i < 12 && !item(); i += 1) await sl(150);
      }
      if (!item()) return 'sem_trono';
      item().click();
    }
    for (let i = 0; i < 40 && !(panel() && panel().querySelector('.tnCard')); i += 1) await sl(250);
    if (!panel()) return 'sem_painel';
    if (!panel().querySelector('.tnCard')) return 'sem_chefes';
    const tab = [...panel().querySelectorAll('.slTab')].find((b) => /^Lutar$/i.test(text(b)));
    if (tab && !tab.classList.contains('slTabOn')) { tab.click(); await sl(500); }
    return '';
  };
  const closePanel = () => {
    const x = panel() && panel().querySelector('.slWinClose');
    if (x) x.click();
  };
  // O grupo fica aberto na lista do jogo até alguém sair dele, e não há como fechá-lo.
  const leaveGroup = async () => {
    const b = panel() && [...panel().querySelectorAll('.tnGroup button')]
      .find((x) => /^Sair do grupo$/i.test(text(x)) && !x.disabled);
    if (!b) return false;
    b.click();
    const gone = () => !text(panel() && panel().querySelector('.tnCount'));
    for (let i = 0; i < 20 && !gone(); i += 1) await sl(200);
    return gone();
  };
  const read = () => ({
    cards: [...panel().querySelectorAll('.tnCard')].map((c) => ({
      text: text(c),
      done: c.classList.contains('is-done') || /Vencido hoje/i.test(text(c)),
      // Ainda não chegou (`is-dark`, `is-soon`) ou pede mais Desafios do anterior (`is-shut`).
      dark: ['is-dark', 'is-shut', 'is-soon'].some((k) => c.classList.contains(k)),
      // "Abyron", "Normal, Desafio 2" (o da vez) e "1 de 50 Desafios", na dica da barrinha. No que
      // não chegou, o nome é "???" e o texto diz quando vem.
      name: text(c.querySelector('.tnCardText b')),
      stage: text(c.querySelector('.tnCardText small')),
      road: (((c.querySelector('.tnBar') || {getAttribute: () => ''}).getAttribute('title') || '')
        .match(/\d+/g) || []).slice(0, 2).map(Number),
    })),
    // "Normal, Desafio 2": o Desafio escolhido, entre as duas setas.
    stage: text(panel().querySelector('.tnStep b')),
    count: parseInt(text(panel().querySelector('.tnCount')), 10) || 0,
  });
"""
)

READ_PANEL_JS = (
    "async () => {"
    + _PANEL
    + r"""
  const why = await openPanel();
  if (why) { closePanel(); return {ok: false, why}; }
  const out = read();
  closePanel();
  return {ok: true, ...out};
}"""
)

START_JS = (
    "async ({boss, ours}) => {"
    + _PANEL
    + r"""
  // `note`: de quem é o grupo de agora ('nosso': o keeper criou, e sai dele no fim da viagem). Sem
  // o painel não dá para saber, e quem chama fica com o que já sabia.
  const why = await openPanel();
  if (why) { closePanel(); return {ok: false, why}; }
  let made = !!ours;
  const no = (code, detail) => {
    closePanel();
    return {ok: false, why: code, detail, note: made ? 'nosso' : 'alheio'};
  };
  const card = () => [...panel().querySelectorAll('.tnCard')].find((c) => text(c).includes(boss));
  if (!card()) return no('sem_chefe');
  if (!card().classList.contains('on')) { card().click(); await sl(700); }
  // O Desafio da vez, que o painel já traz escolhido.
  const next = panel().querySelector('.tnDot.is-next');
  if (next && !next.classList.contains('on')) { next.click(); await sl(500); }
  const go = () => panel() && panel().querySelector('.tnStart');
  const create = async () => {
    if (!go() || !/^Criar grupo$/i.test(text(go()))) return;
    made = true;
    go().click();
    for (let i = 0; i < 24 && !(go() && /^Começar a luta$/i.test(text(go()))); i += 1) {
      await sl(250);
    }
  };
  await create();
  // Só sozinho: a vida do chefe acompanha o mais forte do grupo. Um estranho no grupo que o keeper
  // criou (ele nasce aberto na lista): sai dele e cria outro. O que já tinha gente antes é do dono.
  for (let k = 0; k < 3 && made && read().count > 1; k += 1) {
    if (!(await leaveGroup())) return no('nao_saiu_do_grupo');
    await create();
  }
  const {stage, count} = read();
  if (count > 1) return no('grupo_com_outros', [String(count)]);
  if (!go() || !/^Começar a luta$/i.test(text(go()))) return no('sem_comecar', [text(go())]);
  if (go().disabled) return no('comecar_desligado');
  // Aceito, o botão vira "Cancelar" (a contagem de 10 s) e a janela fecha sozinha. 01/01: um
  // clique logo depois de outra luta não pegou, e a janela ficou aberta.
  const old = new Set(document.querySelectorAll('.slToast-error'));
  const counting = () => !go() || /^Cancelar$/i.test(text(go()));
  for (let k = 0; k < 3 && !counting(); k += 1) {
    go().click();
    for (let i = 0; i < 10 && !counting(); i += 1) await sl(200);
  }
  if (counting()) return {ok: true, detail: [stage], note: made ? 'nosso' : 'alheio'};
  const said = [...document.querySelectorAll('.slToast-error')].find((t) => !old.has(t));
  if (said) return no('recusado', [text(said).slice(0, 120)]);
  return no('sem_contagem');
}"""
)

# A contagem parou: alguém entrou no grupo (ou saiu dele) nos 10 s, e o botão voltou a "Começar".
STALLED_JS = (
    "async () => {"
    + _HELP
    + r"""
  const b = document.querySelector('.slWin.slPanel-trono-tormenta .tnStart');
  return !!b && vis(b) && !b.disabled && /^(Começar a luta|Criar grupo)$/i.test(text(b));
}"""
)

LEAVE_GROUP_JS = (
    "async () => {"
    + _PANEL
    + r"""
  const why = await openPanel();
  if (why) { closePanel(); return {ok: false, why}; }
  const out = !text(panel().querySelector('.tnCount')) || await leaveGroup();
  closePanel();
  return out ? {ok: true} : {ok: false, why: 'nao_saiu_do_grupo'};
}"""
)

# O cérebro da luta: posto uma vez por luta, roda na página a cada 30 ms enquanto o keeper olha
# (`WATCH_JS` renova o `beat`; 8 s sem ele, solta as teclas). Parte da página porque o truque e o
# desvio pedem respostas de décimos de segundo.
#
# - Mecânicas: `MEC` tem uma função por mecânica do Abyron, com as peças que o motor dá. O toque é
#   no desenho do jogo, no lugar da peça; com uma janela na frente, não toca.
# - Desvio: entre 16 direções e 6 distâncias, o ponto fora de todos os golpes na hora em que cada um
#   cai, perto, a boa distância do chefe (o Arqueiro alcança) e longe das paredes. Sem tempo de sair
#   andando, o Rolamento na hora do golpe.
# - O truque, por fases: `nu` (automático até o primeiro dano), `espera` (só desvia até a vida do
#   chefe caber no estouro, depois bate; até acertar uma mecânica), `pronto` (para e espera a
#   recarga), `vestir`, `estouro` (golpes pequenos até os 50%), `final` (o golpe grande e o resto).
#   Se sobrar vida, `normal`: a luta comum. No plano `pelado`, depois da `espera` vem a `cozinha`:
#   bate sem as peças até o fim.
# As mecânicas dos outros três chefes (e as comuns que o Abyron não usa), jogadas pela entrada do
# próprio jogo (`world.torreFx.art.mec`). Ainda não vistas na tela: provadas no motor do cliente,
# 400 partidas de cada, de 60 a 4 quadros por segundo.
OTHERS_JS = Path(__file__).with_name("throne_js").joinpath("others.js").read_text(encoding="utf-8")

BRAIN_JS = r"""async ({plan, skills, keep}) => {
  /*OTHERS*/
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const V = 2;
  // Sem o keeper olhando por este tempo, solta as teclas. Maior que o prazo de um pedido à página
  // (30 s): com a hel1 cheia um deles pode estourar no meio da luta, e parar de desviar é cair.
  const BEAT = 45000;
  const T = (window.__lvlThrone = window.__lvlThrone || {});
  // O keeper voltou (pedido que estourou) e a luta é a mesma, com o script vivo: segue.
  const html = document.documentElement;
  if (keep && T.iv && T.v === V && T.fight && html.classList.contains('slTrono')
      && T.fight === T.game.scene.getScene('world').torreFx.boss) {
    T.beat = Date.now();
    return {ok: true, why: 'segue'};
  }
  T.plan = plan;
  T.skills = skills;
  // 'truque': entra sem as peças e veste na hora certa; 'pelado': sem elas até o fim; 'vestir': só
  // veste (o keeper voltou no meio da luta); 'normal': a luta comum, já vestido.
  T.phase = {truque: 'nu', pelado: 'nu', vestir: 'vestir'}[plan] || 'normal';
  T.bare = plan !== 'normal';
  T.bareAtStart = plan === 'truque' || plan === 'pelado';
  T.beat = Date.now();
  T.log = [];
  T.mecs = [];
  T.stats = {dodges: 0, rolls: 0, downs: 0, dry: 0, by: []};
  T.list = [];
  T.hits = new Map();
  T.rollAt = -1e9;
  T.upAt = -1e9;
  T.dressTries = 0;
  T.castAt = {};
  T.dressing = false;
  T.dressAt = 0;
  T.m = null;
  T.why = '';
  T.err = '';
  T.boss = null;
  T.wasMec = false;
  T.mecEnd = 0;
  T.dir = -1;
  T.spin = 0;
  T.gap = 30;
  T.tickAt = 0;
  T.pull = null;
  T.tail = null;
  T.fight = 0;
  T.net = 0;
  T.lagAt = -1e9;
  T.due = new WeakMap();
  T.floorOf = null;
  T.fat = false;
  T.ping = T.ping || 0;
  T.frame = 17;
  T.relWas = undefined;
  T.relAt = 0;
  T.at = performance.now();
  if (!T.game) {
    const known = window.__lvlMine && window.__lvlMine.game;
    if (known) T.game = known;
  }
  if (!T.game) {
    const url = performance.getEntriesByType('resource').map((e) => e.name)
      .find((n) => /\/vendor-phaser-[^/]*\.js/.test(n))
      || [...document.querySelectorAll('link[href],script[src]')].map((e) => e.href || e.src)
        .find((n) => /\/vendor-phaser-[^/]*\.js/.test(n));
    if (!url) return {ok: false, why: 'sem_phaser'};
    let mod = null;
    try { mod = await import(url); } catch (e) { return {ok: false, why: 'import_falhou'}; }
    const ns = Object.values(mod).find((v) => v && typeof v === 'object' && v.SceneManager);
    const proto = ns && ns.SceneManager && ns.SceneManager.prototype;
    if (!proto || typeof proto.processQueue !== 'function') {
      return {ok: false, why: 'sem_scenemanager'};
    }
    const orig = proto.processQueue;
    let got = null;
    proto.processQueue = function (...a) { if (!got) got = this; return orig.apply(this, a); };
    for (let i = 0; i < 30 && !got; i += 1) await sl(100);
    proto.processQueue = orig;
    if (!got || !got.game) return {ok: false, why: 'sem_quadro'};
    T.game = got.game;
  }
  if (T.v === V && T.iv) return {ok: true, why: 'ja'};
  if (T.iv) clearInterval(T.iv);
  T.v = V;

  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const say = (m) => {
    T.log.push(Math.round(performance.now() - T.at) + ' ' + m);
    if (T.log.length > 160) T.log.shift();
  };
  T.say = say;
  // --- o desenho, em conta-gotas
  // Na hel1 o jogo é desenhado por software: 2,7 quadros por segundo numa vaga, com o container no
  // teto da CPU (medido em 01/01). O jogo anda no máximo 0,1 s por quadro, então a luta corria a um
  // quarto da velocidade, e as mecânicas estouravam o tempo. A conta do jogo é leve; o que pesa é a
  // imagem. O próprio motor tem um passo sem desenho (`headlessStep`): durante a luta ele calcula
  // todos os quadros e desenha no máximo 2 vezes por segundo, para a tela remota. Uma imagem cara
  // (o custo dela só aparece no atraso do quadro seguinte) espaça as outras, para ficar com 1/5 do
  // tempo: a conta fixa de 0,5 s, com 0,37 s por imagem, ainda deixava a luta em câmera lenta.
  const DRAW_EVERY = 500, DRAW_MAX = 3000;
  const thrift = () => {
    const loop = T.game.loop;
    if (T.draw || !loop || typeof loop.callback !== 'function'
        || typeof T.game.headlessStep !== 'function') return;
    const draw = (T.draw = loop.callback);
    let next = 0, began = 0;
    T.frames = 0;
    loop.callback = (time, delta) => {
      const now = performance.now();
      T.frames += 1;
      if (began) {
        T.cost = Math.round(now - began);
        next = now + Math.min(DRAW_MAX, Math.max(DRAW_EVERY, 4 * T.cost));
        began = 0;
      }
      if (now < next && !T.fat) {
        // Um erro aqui pararia o laço do jogo: volta a desenhar tudo, como antes.
        try { T.game.headlessStep(time, delta); return; } catch (e) {
          T.fat = true;
          T.err = 'passo sem desenho: ' + String(e && e.message).slice(0, 120);
        }
      }
      began = now;
      draw(time, delta);
    };
  };
  // A imagem volta ao normal no fim da luta, ou sem o keeper olhando.
  T.undraw = () => {
    if (T.draw) { T.game.loop.callback = T.draw; T.draw = null; }
  };

  const million = (n) => (n / 1e6).toFixed(1);
  const world = () => T.game.scene.getScene('world');
  const css = () => document.documentElement.classList;

  // --- teclado e ponteiro
  // Com um campo de texto escolhido (o chat, deixado assim pela tela remota) o jogo não ouve as
  // teclas.
  const freeKeys = () => {
    const on = document.activeElement;
    if (on && /^(INPUT|TEXTAREA)$/.test(on.tagName)) on.blur();
  };
  const KEYS = {w: 'KeyW', a: 'KeyA', s: 'KeyS', d: 'KeyD', i: 'KeyI', ' ': 'Space'};
  const key = (type, k) => window.dispatchEvent(new KeyboardEvent(type,
    {key: k, code: KEYS[k] || 'Digit' + k, bubbles: true, cancelable: true}));
  const tap = (k) => { key('keydown', k); setTimeout(() => key('keyup', k), 40); };
  T.keys = new Set();
  // O jogo joga fora a tecla apertada no automático (a troca de modo só vale quando o servidor
  // responde) ou com uma janela aberta, e solta as que estavam presas: vale o que ele tem na mão,
  // não o que já foi mandado. Sem isso o herói ficava parado no começo da fuga (01/01).
  const controls = () => {
    const pad = world() && world().input2;
    return pad && pad.held && typeof pad.held.has === 'function' ? pad : null;
  };
  const press = (dirs) => {
    const want = new Set(dirs);
    const pad = controls();
    for (const k of [...T.keys]) if (!want.has(k)) { key('keyup', k); T.keys.delete(k); }
    for (const k of want) {
      if (T.keys.has(k) && (!pad || pad.held.has(KEYS[k]))) continue;
      key('keydown', k);
      T.keys.add(k);
    }
  };
  const stop = () => { if (T.keys.size) press([]); };
  T.stop = stop;
  // Do mapa para a tela: a câmera do próprio jogo.
  const client = (x, y) => {
    const cam = world().cameras.main;
    // A conta da câmera é feita no desenho: sem ele, aqui.
    if (T.draw && typeof cam.preRender === 'function') cam.preRender();
    const r = T.game.canvas.getBoundingClientRect();
    return {x: r.x + (x - cam.worldView.x) * cam.zoom * r.width / cam.width,
      y: r.y + (y - cam.worldView.y) * cam.zoom * r.height / cam.height};
  };
  const fire = (el, type, p, down) => {
    const C = type.startsWith('pointer') ? PointerEvent : MouseEvent;
    el.dispatchEvent(new C(type, {bubbles: true, cancelable: true, clientX: p.x, clientY: p.y,
      button: 0, buttons: down ? 1 : 0, pointerId: 1, pointerType: 'mouse', isPrimary: true}));
  };
  // O toque só vai para o desenho do jogo (canvas): com uma janela ou um botão na frente, não toca.
  const canvasAt = (p) => {
    const el = document.elementFromPoint(p.x, p.y);
    return el && el.tagName === 'CANVAS' ? el : null;
  };
  // A entrada do próprio jogo nas mecânicas: o que o toque no desenho chama.
  const input = () => {
    const fx = world().torreFx;
    const en = fx && fx.art && fx.art.mec;
    return en && en.live && typeof en.press === 'function' ? en : null;
  };
  const direct = (x, y) => {
    const en = input();
    if (!en) return false;
    const v = en.view();
    const at = [(x - v.x) * v.z, (y - v.y) * v.z];
    if (!en.press(...at)) en.walk(...at); else en.lift();
    return true;
  };
  const touch = (x, y) => {
    const p = client(x, y);
    const el = canvasAt(p);
    // Um botão da tela bem em cima da peça (na tela menor da hel1, mais comum).
    if (!el) return direct(x, y);
    fire(el, 'pointermove', p, false);
    fire(el, 'pointerdown', p, true);
    fire(el, 'mousedown', p, true);
    fire(el, 'pointerup', p, false);
    fire(el, 'mouseup', p, false);
    fire(el, 'click', p, false);
    return true;
  };
  const aim = (x, y) => {
    const p = client(x, y);
    const el = canvasAt(p);
    if (!el) return;
    fire(el, 'pointermove', p, false);
    fire(el, 'mousemove', p, false);
  };

  // --- o que o jogo mostra
  const actorOf = (id) => {
    const e = world().entities.entries.get(id);
    return e && e.actor;
  };
  const motor = () => {
    const fx = world().torreFx;
    return fx && fx.art && fx.art.motor ? fx.art.motor : null;
  };
  const mecMotor = () => {
    const fx = world().torreFx;
    return fx && fx.art && fx.art.mec && fx.art.mec.motor ? fx.art.mec.motor : null;
  };
  const skill = (name) => [...document.querySelectorAll('button.slHudSkill')]
    .filter((b) => !b.classList.contains('slHudRoll') && !b.classList.contains('slHudAttack'))
    .map((b, i) => ({b, i, name: (b.getAttribute('aria-label') || '').trim()}))
    .find((s) => s.name === name);
  const ready = (s) => !!s && !s.b.classList.contains('slHudSkillOff');
  const cast = (name) => {
    const s = skill(name);
    // A barra só mostra a recarga um instante depois: a mesma tecla de novo atrasaria os outros.
    const now = performance.now();
    if (!ready(s) || now - (T.castAt[name] || -1e9) < 450) return false;
    T.castAt[name] = now;
    tap(String(s.i + 1));
    say(name);
    return true;
  };
  const mode = () => {
    const f = document.querySelector('.slFs');
    if (!f || !vis(f)) return '';
    return ['auto', 'semi', 'manual'].find((m) => f.classList.contains('is-' + m)) || '';
  };
  const setMode = (want) => {
    const now = mode();
    if (!now || now === want) return now === want;
    const item = document.querySelector('.slFsItem.is-' + want);
    if (item) { item.click(); return false; }
    if (performance.now() - (T.chipAt || 0) < 150) return false;
    T.chipAt = performance.now();
    const chip = document.querySelector('button.slFsChip');
    if (chip) chip.click();
    const now2 = document.querySelector('.slFsItem.is-' + want);
    if (now2) now2.click();
    return false;
  };

  // Andar até um lugar na mecânica. O toque que não tirou o herói do lugar (01/01: 16 s parado no
  // Disparo de Interrupção, e a mecânica perdida) vai pela entrada do jogo.
  const go = (me, x, y) => {
    const S = T.m;
    const last = S.going;
    const still = last && Math.hypot(last.mx - me.x, last.my - me.y) < 3
      && Math.hypot(last.x - x, last.y - y) < 30;
    S.going = {x, y, mx: me.x, my: me.y, still: still ? last.still + 1 : 0};
    if (S.going.still === 2) say('toque sem efeito');
    if (S.going.still < 2 || !direct(x, y)) touch(x, y);
  };

  // --- as mecânicas (estado `m`: {c: qual, f: entra/joga/fim, j: peças, certos, erros})
  const every = (name, ms) => {
    const S = T.m.t;
    const now = performance.now();
    if (now - (S[name] || -1e9) < ms) return false;
    S[name] = now;
    return true;
  };
  const MEC = {
    // A ordem das runas: uma pedra por onda, e o herói em cima dela antes de `on[i]`.
    mare(m, tj, me) {
      const i = m.j.foi.length;
      const stone = m.j.p.find((p) => p.s === m.j.o[i]);
      if (!stone) return;
      if (Math.hypot(me.x - stone.x, me.y - stone.y) < 14) return;
      if (every('go' + i, 450)) go(me, stone.x, stone.y);
    },
    // `o[lugar]` = concha; a da pérola é `p`.
    perolas(m, tj, me, J, base) {
      if (m.j.f !== 'escolhe' || m.j.q !== -1) return;
      const at = J.perolas.X[m.j.o.indexOf(m.j.p)];
      if (at && every('abre' + m.j.n, 500)) touch(base.x + at[0], base.y + at[1] - 70);
    },
    // Cada válvula pede um tanto de giro para o lado dela (`s`); `a` é o que já girou.
    valvulas(m, tj, me, J) {
      const v = m.j.v.find((x) => !x.ok && Math.abs(x.a) < J.valvulas.ALVO);
      const S = T.m;
      if (S.drag && S.drag.v !== v) {
        fire(S.drag.el, 'pointerup', S.drag.p, false);
        fire(S.drag.el, 'mouseup', S.drag.p, false);
        S.drag = null;
        S.freeAt = performance.now();
      }
      if (!v || performance.now() - (S.freeAt || 0) < 120) return;
      const c = J.valvulas.meio(v);
      const spot = (g) => client(c.x + 42 * Math.cos(g), c.y + 42 * Math.sin(g));
      if (!S.drag) {
        const p = spot(-Math.PI / 2);
        const el = canvasAt(p);
        if (!el) return;
        S.drag = {v, el, g: -Math.PI / 2, p, at: performance.now()};
        fire(el, 'pointermove', p, false);
        fire(el, 'pointerdown', p, true);
        fire(el, 'mousedown', p, true);
        return;
      }
      // O giro segue o relógio, não o número de passos: em tela lenta ele atrasava, e a mecânica
      // perdia o "perfeita". Em pedaços pequenos, que o jogo soma.
      const now = performance.now();
      const turns = Math.min(30, Math.max(1, Math.round((now - S.drag.at) / 15)));
      S.drag.at = now;
      for (let k = 0; k < turns; k += 1) {
        S.drag.g += v.s * 0.245;
        S.drag.p = spot(S.drag.g);
        fire(S.drag.el, 'pointermove', S.drag.p, true);
        fire(S.drag.el, 'mousemove', S.drag.p, true);
      }
    },
    // Andar até a bolha clara; a roxa (`r`) envenena.
    folego(m, tj, me) {
      const b = m.j.b;
      if (!b) return;
      if (b !== T.m.bubble) { T.m.bubble = b; T.m.t.ar = 0; }
      if (every('ar', 450)) go(me, b.x, b.y);
    },
    // Os que sobem (`s`) sem aliado preso (`al`).
    tentaculos(m, tj, me, J) {
      const v = m.j.v.filter((x) => x.s && !x.r && !x.al && tj - x.t > 120)
        .sort((a, b) => a.t + a.ms - b.t - b.ms)[0];
      if (!v) return;
      const p = J.tentaculos.p(v);
      if (every('bate' + v.t, 260)) touch(p.x, p.y - 60);
    },
    // Ligar os nós na ordem da luz, depois que ela termina (`t1`).
    selo(m, tj) {
      if (tj < m.j.t1 + 60) return;
      const node = m.j.n[m.j.o[m.j.f.length]];
      if (node && every('no' + m.j.f.length, 420)) touch(node.x, node.y);
    },
    // Pisar na laje acesa (`a`) e atirar.
    disparo(m, tj, me) {
      const p = m.j.p[m.j.a];
      if (!p || m.certos) return;
      const d = Math.hypot(me.x - p.x, me.y - p.y);
      if (d > 20) { if (every('vai' + m.j.a, 350)) go(me, p.x, p.y); return; }
      if (every('tiro', 300)) tap(' ');
    },
  };
  const others = createPlayer(input);
  const mechanic = (mm) => {
    const ME = mm.ME;
    const m = ME.m();
    if (!m) return;
    if (!T.m || T.m.ref !== m) {
      const known = !!MEC[m.c] || others.kinds.includes(m.c);
      T.m = {ref: m, t: {}, c: m.c, known};
      say('mecanica ' + m.c + (known ? '' : ' (desconhecida)'));
    }
    if (m.f === 'fim') {
      // `r` é a conta da página (2 = perfeita); a do servidor (`g`) chega depois, e é a que vale.
      const g = m.g || {};
      const ok = g.ok === undefined ? !!m.r : !!g.ok;
      const perf = ok && (!!g.perf || m.r === 2);
      if (!T.m.end) {
        T.m.end = {c: m.c, ok, perf, certos: m.certos, erros: m.erros};
        T.mecs.push(T.m.end);
        say('fim ' + m.c + ' ' + (ok ? 'certa' : 'errada') + (perf ? ' perfeita' : ''));
      } else if (T.m.end.ok !== ok || T.m.end.perf !== perf) {
        Object.assign(T.m.end, {ok, perf});
        say('o jogo disse: ' + m.c + ' ' + (ok ? 'certa' : 'errada') + (perf ? ' perfeita' : ''));
      }
    }
    if (m.f !== 'joga' || !T.m.known) return;
    if (!MEC[m.c]) {
      others.tick();
      if (others.err && !T.err) T.err = m.c + ': ' + others.err;
      return;
    }
    const fx = world().torreFx;
    MEC[m.c](m, ME.tj(), fx.art.mec.body || actorOf(world().entities.own), ME.J, mm.pos());
  };

  // --- desviar dos golpes marcados no chão
  // Medido na luta (01/01): as medidas do golpe valem `FX.K` (2) vezes o número dele, e quem está
  // rolando não leva. Da hel1 são ~220 ms de ida e volta até o jogo, com a tela mais lenta; do PC
  // do dono, 7. O "ping" que o próprio jogo mostra é lido a cada 2 s.
  const LAG_MAX = 600;
  const readLag = (mo) => {
    const now = performance.now();
    if (mo.rel !== T.relWas) {
      if (T.relWas !== undefined && now - T.relAt < 1000) {
        T.frame = T.frame * 0.9 + (now - T.relAt) * 0.1;
      }
      T.relWas = mo.rel; T.relAt = now;
    }
    if (now - T.lagAt < 2000) return;
    T.lagAt = now;
    const shown = document.querySelector('.slHudPingText');
    const ping = parseInt((shown && shown.textContent) || '', 10);
    if (ping >= 0) T.ping = ping;
    T.net = Math.min(LAG_MAX, T.ping);
    T.view = behind();
  };
  const R = 24, SPEED = 165;
  // A velocidade do herói, que o servidor diz a cada passo.
  const pace = () => {
    const v = world().motion && world().motion.speed;
    return v > 60 && v < 600 ? v : SPEED;
  };
  // Quanto a tela está atrás do que já chegou do servidor. O jogo atrasa o desenho de propósito, e
  // estica esse atraso quando as mensagens chegam tremidas: 0,12 s no PC do dono, 0,19 a 0,26 s com
  // os quadros da hel1. `VIEW`: o do PC, para quando o jogo trocar o relógio de lugar.
  const VIEW = 140;
  const behind = () => {
    const en = world().entities;
    const d = en.delay;
    if (!d || typeof d.streamNow !== 'function') return VIEW;
    // Com o servidor calado (nada muda na tela), o jogo segura o relógio do desenho, e o do motor
    // dos golpes segue: essa espera não é atraso, e descontada vencia a marca antes da hora.
    const held = typeof d.holdBack === 'function' ? d.holdBack() : 0;
    const gap = d.streamNow() - en.renderTime - held;
    return gap >= 0 && gap < 1500 ? gap : VIEW;
  };
  // Quanto falta para sair do golpe (0 = fora dele): dentro de um golpe grande, o caminho mais
  // curto para fora vale mais, mesmo quando não dá para sair a tempo.
  const depth = (a, x, y, pad, k) => {
    const f = a.f;
    const ray = (f.raio || 120) * k;
    let worst = 0;
    for (const c of a.centros) {
      const dx = x - c.x, dy = y - c.y, d = Math.hypot(dx, dy);
      let out = 0;
      if (f.tipo === 'cone') {
        if (d < ray + pad) {
          let g = Math.abs(Math.atan2(dy, dx) - f.ang) % (2 * Math.PI);
          if (g > Math.PI) g = 2 * Math.PI - g;
          const over = f.arco / 2 + Math.atan2(pad, d) - g;
          if (d < pad + 8) out = pad + 8;
          else if (over > 0) out = Math.min(ray + pad - d, d * over);
        }
      } else if (f.tipo === 'linha') {
        const u = dx * Math.cos(f.ang) + dy * Math.sin(f.ang);
        const v = Math.abs(-dx * Math.sin(f.ang) + dy * Math.cos(f.ang));
        const half = (f.largura || 80) * k / 2 + pad;
        if (u > -pad && u < ray + pad && v < half) out = Math.min(half - v, ray + pad - u);
      } else if (f.tipo === 'anel') {
        const hole = ray * f.dentro - pad;
        if (d < ray + pad && d > hole) out = Math.min(ray + pad - d, d - hole);
      } else if (d < ray + pad) out = ray + pad - d;
      if (out > worst) worst = out;
    }
    return worst;
  };
  const inside = (a, x, y, pad, k) => depth(a, x, y, pad, k) > 0;
  T.inside = inside;
  // Os golpes de agora: as marcas e o que segue ativo depois delas (o jato, as ondas, a cauda e o
  // redemoinho). `dt` a `end`: quando o golpe cobra; `roll`: quanto falta para ele cobrar daqui.
  // Tudo contado na hora em que o passo de agora chega ao servidor (`until`).
  // Dois golpes do Abyron não cobram na hora da marca (01/01: eram quase todas as quedas da luta):
  // - Giro da Cauda (380 em volta dele, ~0,95 s de aviso): a cauda dá a volta depois da marca e
  //   pega cada lado numa hora, até 0,7 s mais tarde (`sweep`).
  // - Redemoinho do Mar: o 1º círculo só mostra onde o mar vai puxar e não machuca; quem mata é o
  //   do meio, 1,9 s depois, com a água puxando para ele. Rolar no 1º deixava sem Rolamento no 2º.
  const EARLY = 130, LATE = 90, TAIL = 760, POOL = 1900;
  // Quanto depois da marca a cauda chega neste lado: a conta do próprio jogo.
  const sweep = (sk, c, x, y) => {
    const ms = sk.S && sk.S.ms ? sk.S.ms.slice(sk.S.a, sk.S.b).reduce((p, q) => p + q, 0) * 4 / 3
      : TAIL;
    const from = sk.dd === 'e' || sk.dd === 'o' ? -Math.PI / 2 : 0;
    const way = sk.dd === 'o' || sk.dd === 'n' ? -1 : 1;
    const lap = 2 * Math.PI;
    return ((way * (Math.atan2(y - c.y, x - c.x) - from) % lap + lap) % lap) / lap * ms;
  };
  const threats = (mo, me) => {
    const k = mo.FX.K || 2;  // a das marcas; `mo.k` é a do desenho do chefe (1,84 na Zefira)
    const out = [];
    const wall = performance.now();
    const view = behind();
    // Quanto falta para a hora de `at`, contado de quando o passo de agora chega ao servidor. O que
    // a tela mostra já passou lá (`view`), e o passo ainda leva a ida e a volta da rede (`net`). O
    // relógio do motor (`mo.rel`) anda no máximo 0,1 s por quadro: em tela lenta ele fica para
    // trás, e por isso vale a menor conta já vista para a mesma marca.
    const until = (ref, at) => {
      const due = Math.min(T.due.get(ref) ?? Infinity, wall + at - mo.rel - view);
      T.due.set(ref, due);
      return due - wall - T.net;
    };
    const mark = (a, dt, roll, end, name) => out.push({dt: Math.max(0, dt), end: Math.max(0, end),
      roll, name, ref: a.ref || a, deep: (x, y, pad) => depth(a, x, y, pad, k)});
    const now = mo.b && mo.b.sk;
    const live = mo.GO.M && typeof mo.GO.M.estado === 'function' ? mo.GO.M.estado() : {};
    T.pull = null;
    const lash = (a, sk, left) => {
      const hit = left + sweep(sk, a.centros[0], me.x, me.y);
      if (hit > -LATE) mark(a, hit - 130, hit, hit + 130, 'cauda');
    };
    for (const a of mo.FX.avisos || []) {
      const left = until(a, a.tImp);
      const own = now && now.a === a;
      const kind = own ? now.c : '';
      // A marca já vencida no relógio do servidor pode seguir na tela: a cauda e o redemoinho batem
      // depois dela.
      if (left <= -({cauda: TAIL, redemoinho: POOL}[kind] || 150)) continue;
      if (kind === 'redemoinho') {
        const c = a.centros[0];
        T.pull = {x: c.x, y: c.y, from: left, R: 1.22 * (a.f.raio || 136) * k};
        const last = left + POOL;
        mark({f: {tipo: 'circulo', raio: 62}, centros: [c], ref: a}, last - EARLY, last,
          last + LATE, kind);
      } else if (kind === 'cauda') {
        T.tail = {a, sk: now, due: wall + left};
        lash(a, now, left);
      } else mark(a, left - EARLY, left, left + LATE, (now && now.c) || 'marca');
    }
    // A marca some quando a cauda começa a volta, e é aí que ela pega.
    const tail = T.tail;
    if (tail && !(mo.FX.avisos || []).includes(tail.a)) {
      if (wall < tail.due + TAIL && now === tail.sk) lash(tail.a, tail.sk, tail.due - wall);
      else T.tail = null;
    }
    const pool = live.giro;
    if (pool) {
      const last = until(pool, pool.ate);
      if (last > 0) T.pull = {x: pool.x, y: pool.y, from: last - POOL, R: 332};
    }
    const jet = live.jorro;
    const flows = jet ? until(jet, jet.ate) : 0;
    if (flows > 0) {
      const f = {tipo: 'linha', raio: jet.R, ang: jet.ang, largura: 86};
      mark({f, centros: [mo.b], ref: jet}, 0, 0, flows, 'jato');
      out[out.length - 1].on = true;
    }
    // As ondas andam 0,6 por ms, e no servidor já estão mais à frente.
    const ahead = 0.6 * (view + T.net);
    for (const o of live.ondas || []) {
      const left = (o.R || 600) + 80 - Math.hypot(o.x - o.x0, o.y - o.y0);
      const deep = (x, y, pad) => {
        const u = (x - o.x) * o.ux + (y - o.y) * o.uy;
        const v = Math.abs(-(x - o.x) * o.uy + (y - o.y) * o.ux);
        const half = (o.L || 132) / 2 + pad;
        return u > ahead - 50 && u < left && v < half ? half - v : 0;
      };
      const u = (me.x - o.x) * o.ux + (me.y - o.y) * o.uy - ahead;
      const hit = Math.max(0, u / 0.6);
      out.push({dt: Math.max(0, hit - 100), end: hit + 100, roll: hit, deep, name: 'onda', ref: o,
        on: !hit});
    }
    // Mergulho: ele some e sai embaixo do herói, num círculo (244) que não dá para deixar andando a
    // partir do aviso. Já correndo quando ele escolhe o lugar, o herói sai mais longe dele, e o
    // golpe seguinte, que vem logo e sem Rolamento, pega menos.
    if (now && now.c === 'mergulho' && !now.a) {
      const {x: x0, y: y0} = me;
      out.push({dt: 1150, end: 1150, roll: Infinity, name: 'mergulho',
        deep: (x, y, pad) => Math.max(0, 244 + pad - Math.hypot(x - x0, y - y0))});
    }
    return out;
  };
  // Onde o herói estará daqui a `ms`, andando `dist` nesta direção, com o redemoinho puxando
  // (medido: `PULL` por segundo no meio dele, menos na beira).
  const PULL = 140;
  const after = (me, ux, uy, dist, ms, q = T.pull) => {
    const speed = pace();
    if (!q || Math.hypot(me.x - q.x, me.y - q.y) > q.R + 220) {
      const walk = Math.min(dist, speed * ms / 1000);
      return [me.x + ux * walk, me.y + uy * walk];
    }
    let x = me.x, y = me.y, left = dist;
    for (let t = 0; t < ms; t += 100) {
      const dt = Math.min(100, ms - t) / 1000;
      const go = Math.min(left, speed * dt);
      x += ux * go; y += uy * go; left -= go;
      const dx = q.x - x, dy = q.y - y, d = Math.hypot(dx, dy) || 1;
      if (t >= q.from && d < q.R) {
        const f = Math.min(d, PULL * (1 - 0.35 * d / q.R) * dt);
        x += dx / d * f - dy / d * f * 0.55;
        y += dy / d * f + dx / d * f * 0.45;
      }
    }
    return [x, y];
  };
  // Onde o servidor terá o herói quando o passo de agora chegar lá. A tela já mostra isso, menos no
  // redemoinho: o jogo não soma o puxão no próprio herói, e a tela o punha 50 a 60 pontos mais
  // longe do meio. Parecia fora do círculo, não rolava, e caía (02/01: o que mais derrubava).
  const there = (me) => {
    const q = T.pull;
    const en = world().entities;
    const own = en.entries.get(en.own);
    const seen = own && own.buf && own.buf.latest;
    if (!q || !seen || !en.delay || typeof en.delay.streamNow !== 'function') return me;
    const ms = Math.min(900, Math.max(0, en.delay.streamNow() - seen.t + T.net));
    const [ux, uy] = T.dir >= 0 ? DIRS[T.dir] : [0, 0];
    const [x, y] = after(seen, ux, uy, T.dir >= 0 ? 1e3 : 0, ms, {...q, from: q.from + ms});
    return {x, y};
  };
  // A caixa-preta: cada golpe, e como o herói estava na hora em que ele cobrou. A queda só dizia
  // "caiu", e a causa das duas da 1ª luta na hel1 teve de ser achada na bancada. O jato e a onda
  // (`on`) cobram a qualquer momento enquanto passam: uma amostra por passo.
  const note = (me) => {
    const now = performance.now();
    const {x, y} = there(me);
    for (const a of T.list) {
      if (!a.ref || a.roll > 600 || (a.roll < 0 && !a.on)) continue;
      const h = T.hits.get(a.ref) || {name: a.name, at: []};
      const last = h.at[h.at.length - 1];
      if (last && last.due) h.at.pop();
      h.at.push({t: now + a.roll, deep: Math.round(a.deep(x, y, 0)), due: a.roll > 0 || !a.on});
      if (h.at.length > 60) h.at.shift();
      T.hits.delete(a.ref);
      T.hits.set(a.ref, h);
      if (T.hits.size > 12) T.hits.delete(T.hits.keys().next().value);
    }
    // Dentro do golpe, sem rolar, e de pé: a área dele é menor do que a desenhada (ou a conta da
    // hora está errada). Serve para acertar as medidas da próxima vez. Só sem as peças, quando um
    // golpe é uma queda: vestido, ele pega e o herói segue de pé.
    for (const h of T.hits.values()) {
      if (h.told || now < h.at[h.at.length - 1].t + T.net + behind() + 500) continue;
      h.told = true;
      const open = h.at.filter(({t, deep}) => deep > 0 && t > T.upAt + 3000
        && !(t - T.rollAt > -100 && t - T.rollAt < 600));
      if (T.bare && open.length && (T.stats.dry += 1) <= 12) {
        say('ileso dentro: ' + h.name + ' ' + Math.max(...open.map((p) => p.deep)));
      }
    }
  };
  // O golpe da queda: o que cobrou mais perto de agora, descontado o caminho até a tela. Um em que
  // o herói estava fora só leva a culpa sem outro por perto.
  const blame = (me, bo) => {
    const at = performance.now() - T.net - behind();
    const far = ({t, deep}) => Math.abs(t - at) + (deep > 0 ? 0 : 400);
    const all = [...T.hits.values()].flatMap((h) => h.at.map((p) => ({...p, name: h.name})));
    const hit = all.sort((a, b) => far(a) - far(b))[0];
    const near = hit && Math.abs(hit.t - at) < 700 ? hit : null;
    // Os outros caem com o herói no chão: não dizem nada.
    T.hits.clear();
    T.stats.by.push(near ? near.name : '');
    const rolled = ((near ? near.t : at) - T.rollAt) / 1000;
    return ['caiu: ' + (near ? near.name + (near.deep > 0 ? ' dentro ' + near.deep : ' fora')
      : 'sem golpe por perto'),
    rolled < 60 ? 'rolou ' + rolled.toFixed(1) + ' s antes' : 'sem rolar',
    bo ? 'a ' + Math.round(Math.hypot(me.x - bo.x, me.y - bo.y)) + ' dele' : '',
    'rede ' + T.net, 'tela ' + Math.round(behind()), 'quadro ' + Math.round(T.frame)]
      .filter(Boolean).join(', ');
  };
  // Onde dá para pisar: o mapa da arena do próprio jogo (quadrados de 32, '0' = livre), menos as
  // faixas estreitas. Dono, 01/01: "na parte mais baixa do mapa. tem um portao, e se vc desvia pra
  // la. nao da pra andar pro lado, pq fica preso na 'escada' da arena": a escada tem 7 quadrados de
  // largura, e entre as colunas há cantos de 2 a 8.
  const WIDE = 10;
  const floorOf = (g) => {
    if (T.floor && T.floorOf === g) return T.floor;
    T.floorOf = g;
    T.floor = g.map((row) => {
      const ok = [];
      for (const run of row.matchAll(/0+/g)) {
        if (run[0].length < WIDE) continue;
        for (let i = 0; i < run[0].length; i += 1) ok[run.index + i] = true;
      }
      return ok;
    });
    // O tamanho dela sai do mapa: a oval de cada chefe fica num lugar.
    const spots = T.floor.flatMap((ok, y) => Object.keys(ok).map((x) => [Number(x), y]));
    if (spots.length) {
      const edges = [0, 1].map((i) => spots.reduce(([lo, hi], c) => [Math.min(lo, c[i]),
        Math.max(hi, c[i] + 1)], [1e9, -1e9]).map((n) => n * 32));
      const [[x0, x1], [y0, y1]] = edges;
      Object.assign(ARENA, {x: (x0 + x1) / 2, y: (y0 + y1) / 2, rx: (x1 - x0) / 2,
        ry: (y1 - y0) / 2});
    }
    return T.floor;
  };
  const free = (mo, x, y) => {
    const g = mo.B && mo.B.mapa && mo.B.mapa.grid;
    if (!g) return Math.hypot((x - ARENA.x) / 560, (y - ARENA.y) / 250) < 1;
    const row = floorOf(g)[Math.floor(y / 32)];
    return !!row && !!row[Math.floor(x / 32)];
  };
  // Parede mesmo. Com o herói já numa faixa estreita, o caminho para fora passa por ela.
  const wall = (mo, x, y) => {
    const g = mo.B && mo.B.mapa && mo.B.mapa.grid;
    return !!g && (g[Math.floor(y / 32)] || '')[Math.floor(x / 32)] !== '0';
  };
  // A arena é oval, e fugir reto acaba na parede: "a arena é curcular, a tendencia é desviar em
  // circulos" (dono, 01/01). `edge` diz o quanto o ponto está perto da borda (1 = nela), e `turn` o
  // quanto a direção roda em volta do centro (-1 a 1; 0 = reto): o herói segue para o mesmo lado.
  const ARENA = {x: 912, y: 832, rx: 688, ry: 288};
  const edge = (x, y) => Math.hypot((x - ARENA.x) / ARENA.rx, (y - ARENA.y) / ARENA.ry);
  const turn = (x, y, ux, uy) => {
    const px = (x - ARENA.x) / ARENA.rx, py = (y - ARENA.y) / ARENA.ry;
    const vx = ux / ARENA.rx, vy = uy / ARENA.ry;
    return (px * vy - py * vx) / ((Math.hypot(px, py) * Math.hypot(vx, vy)) || 1);
  };
  // Quanto cabe entre o chefe e a parede, passando por este ponto. A arena é baixa: acima e abaixo
  // dele não há como sair da cauda (380), e contra a parede o Rolamento não anda nem protege (três
  // quedas assim em 01/01). Quem está do lado apertado dá a volta antes do golpe.
  const ROOM = 440;
  const room = (x, y, bo) => {
    const px = (bo.x - ARENA.x) / ARENA.rx, py = (bo.y - ARENA.y) / ARENA.ry;
    const vx = (x - bo.x) / ARENA.rx, vy = (y - bo.y) / ARENA.ry;
    const a = vx * vx + vy * vy, b = px * vx + py * vy, c = px * px + py * py - 1;
    const q = b * b - a * c;
    if (!a || q <= 0) return 0;
    return Math.max(0, (Math.sqrt(q) - b) / a) * Math.hypot(x - bo.x, y - bo.y);
  };
  const DIRS = [];
  for (let i = 0; i < 16; i += 1) DIRS.push([Math.cos(i * Math.PI / 8), Math.sin(i * Math.PI / 8)]);
  // A boa distância do chefe, por classe: quem bate de perto fica colado nele. Só desviando, sem
  // bater, mais longe: a cauda (380) nem chega.
  const reach = (away) => {
    const w = world();
    const info = typeof w.entities.info === 'function' ? w.entities.info(w.entities.own) : null;
    const who = String((info && info.classId) || '');
    if (/guerreiro|assassino/.test(who)) return away ? [300, 430] : [70, 150];
    return away ? [400, 500] : [350, 430];
  };
  let NEAR = 350, FAR = 430;
  // O melhor ponto para estar quando cada golpe cair: fora de todos, perto, a boa distância.
  const choose = (me, bo, mo, list) => {
    const stuck = !free(mo, me.x, me.y);
    const blocked = (x, y) => (stuck ? wall(mo, x, y) : !free(mo, x, y));
    const cost = (ux, uy, dist) => {
      let s = 0;
      for (const a of list) {
        // Do começo ao fim da janela em que ele cobra: só no começo, o herói entrava no círculo bem
        // na hora do golpe.
        let deep = 0, near = false;
        for (const t of a.end - a.dt > 400 ? [a.dt, (a.dt + a.end) / 2, a.end] : [a.dt, a.end]) {
          const [x, y] = after(me, ux, uy, dist, t);
          deep = Math.max(deep, a.deep(x, y, R));
          near = near || a.deep(x, y, R + 18) > 0;
        }
        if (deep) s += 1e4 - Math.min(a.dt, 2000) * 0.25 + Math.min(deep, 400) * 4;
        else if (near) s += 50;
      }
      const x = me.x + ux * dist, y = me.y + uy * dist;
      for (let d = 32; d <= dist; d += 32) if (blocked(me.x + ux * d, me.y + uy * d)) s += 1500;
      if (!free(mo, x, y)) s += 1500;
      for (const [ex, ey] of [[70, 0], [-70, 0], [0, 60], [0, -60]]) {
        if (!free(mo, x + ex, y + ey)) s += 22;
      }
      s += Math.max(0, edge(x, y) - 0.75) * 500 + Math.max(0, edge(x, y) - 0.9) * 4000;
      s += Math.max(0, ROOM - room(x, y, bo)) * 0.8;
      if (dist) s += Math.max(0, -T.spin * turn(me.x, me.y, ux, uy)) * 110;
      const d = Math.hypot(x - bo.x, y - bo.y);
      if (d < NEAR) s += (NEAR - d) * 0.9;
      else if (d > FAR) s += (d - FAR) * 0.9;
      return s + dist * 0.2;
    };
    const here = cost(0, 0, 0);
    let best = {s: here, d: 0, i: -1};
    DIRS.forEach(([ux, uy], i) => {
      for (const dist of T.pull ? [60, 130, 220, 340, 460] : [40, 80, 130, 190, 260, 340]) {
        let s = cost(ux, uy, dist);
        if (i === T.dir) s -= 40;
        if (s < best.s) best = {s, d: dist, i};
      }
    });
    return {best, here};
  };
  // O Rolamento anda ~110 em 0,5 s (recarga de 3 s), e quem rola não leva. Para o lado livre.
  const rollReady = () => {
    const b = document.querySelector('button.slHudRoll');
    return !b || !b.classList.contains('slHudSkillOff');
  };
  const keysOf = ([ux, uy]) => {
    const dirs = [];
    if (ux > 0.38) dirs.push('d');
    if (ux < -0.38) dirs.push('a');
    if (uy > 0.38) dirs.push('s');
    if (uy < -0.38) dirs.push('w');
    return dirs;
  };
  // O Rolamento protege por 0,5 s desde que chega ao servidor. Mais cedo dentro disso, a recarga
  // (3 s) também acaba mais cedo, e o golpe seguinte o encontra pronto.
  const ROLL = 400;
  const roll = (me, mo, list) => {
    let best = null;
    DIRS.forEach(([ux, uy], i) => {
      let s = i === T.dir ? -40 : 0;
      for (const d of [30, 60, 90, 120]) {
        const x = me.x + ux * d, y = me.y + uy * d;
        if (wall(mo, x, y) || edge(x, y) > 1) s += 1000;
      }
      for (const a of list) s += a.deep(me.x + ux * 110, me.y + uy * 110, R) * 2;
      if (!best || s < best.s) best = {s, i};
    });
    T.dir = best.i;
    press(keysOf(DIRS[best.i]));
    // (O jogo rola para onde o herói ia no último quadro. Esperar o próximo para acertar o lado
    // atrasava, e quem protege é o Rolamento, não o lado.)
    tap(' ');
  };
  const dodge = (me, bo, mo, away) => {
    if (mode() === 'auto') { stop(); return; }  // o jogo ainda anda sozinho, e não ouve as teclas
    [NEAR, FAR] = reach(away);
    const list = T.list;
    me = there(me);
    // No mergulho ele vai sair embaixo do herói: é de lá que se conta o espaço até a parede.
    const now = mo.b && mo.b.sk;
    if (now && now.c === 'mergulho') bo = now.a ? now.a.centros[0] : me;
    const {best, here} = choose(me, bo, mo, list);
    const danger = list.some((a) => a.deep(me.x, me.y, R));
    const move = best.i >= 0 && (danger || here - best.s > (T.dir >= 0 ? 10 : 55));
    if (danger && !T.danger) T.stats.dodges += 1;
    T.danger = danger;
    if (!move) { T.dir = -1; stop(); } else {
      T.dir = best.i;
      const [ux, uy] = DIRS[best.i];
      const t = turn(me.x, me.y, ux, uy);
      if (Math.abs(t) > 0.4) T.spin = Math.sign(t);
      press(keysOf(DIRS[best.i]));
    }
    // Andando não sai a tempo: o Rolamento, para a hora do golpe cair no meio dele.
    const at = performance.now();
    // (A recarga é de 3 s: gastar um quando dava para sair andando é ficar sem ele no próximo.)
    const pad = T.pull ? 40 : 10;
    const late = list.filter((a) => a.roll < ROLL + T.gap / 2 && a.deep(me.x, me.y, pad));
    if (late.length && best.s > 5000 && at - T.rollAt > 520 && rollReady()) {
      T.rollAt = at;
      T.stats.rolls += 1;
      roll(me, mo, list);
    }
  };

  // --- vestir de volta no meio da luta ("Equipar melhores")
  const dress = async () => {
    T.dressing = true;
    T.dressTries += 1;
    const t0 = performance.now();
    const own = () => actorOf(world().entities.own) || {};
    const before = own().maxHp || 1;
    try {
      cast(T.skills.buff);
      await sl(60);
      const panel = () => document.querySelector('.slPanel-inventory');
      freeKeys();
      if (!panel()) tap('i');
      for (let i = 0; i < 30 && !panel(); i += 1) await sl(25);
      if (!panel()) { say('a bolsa nao abriu'); return false; }
      let best = null;
      for (let i = 0; i < 30 && !best; i += 1) {
        best = panel() && panel().querySelector('.slInvBestBtn');
        if (!best) await sl(25);
      }
      // As de combate já no corpo (o keeper voltou depois de elas voltarem): nada a fazer.
      const worn = () => (panel() ? panel().querySelectorAll('.slInvEq .slSlotFull').length : 0);
      if (worn() >= 5) { say('ja estava vestido'); return true; }
      if (!best) { say('sem Equipar melhores'); return false; }
      best.click();
      let ok = null;
      for (let i = 0; i < 40 && !ok; i += 1) {
        await sl(25);
        // O botão nasce desligado por ~50 ms (a conta das peças): o clique antes disso se perde.
        ok = [...document.querySelectorAll('.slModal button')].filter((b) => vis(b) && !b.disabled)
          .find((b) => /^Equipar melhores$/i.test((b.innerText || '').trim()));
      }
      if (!ok) { say('sem a pergunta do Equipar melhores'); return false; }
      ok.click();
      for (let i = 0; i < 60; i += 1) {
        await sl(25);
        if ((own().maxHp || 0) > before * 3) break;
      }
      const done = (own().maxHp || 0) > before * 3 || worn() >= 5;
      say((done ? 'vestido' : 'nao vestiu') + ' em ' + Math.round(performance.now() - t0) + ' ms');
      return done;
    } finally {
      const w = document.querySelector('.slPanel-inventory .slWinClose');
      if (w) w.click();
      T.dressing = false;
    }
  };

  const tick = () => {
    const at = performance.now();
    if (T.tickAt && at - T.tickAt < 1000) T.gap = T.gap * 0.8 + (at - T.tickAt) * 0.2;
    T.tickAt = at;
    if (Date.now() - T.beat > BEAT || !css().contains('slTrono')) { stop(); T.undraw(); return; }
    thrift();
    freeKeys();
    const w = world();
    const mo = motor();
    const me = w && actorOf(w.entities.own);
    if (!w || !mo || !me) { stop(); return; }
    const bo = actorOf(w.torreFx.boss);
    const mm = mecMotor();
    readLag(mo);
    const playing = !!(mm && mm.ME.ativo && mm.ME.ativo());
    if (me.hp <= 0 && !T.down) {
      T.down = true;
      T.stats.downs += 1;
      try { say(blame(me, bo)); } catch (e) { say('caiu: ' + String(e && e.message).slice(0, 80)); }
    }
    if (me.hp > 0 && T.down) { T.down = false; T.upAt = performance.now(); }
    if (bo) {
      // No truque, a vida do chefe a cada passo fica no registro (o estouro dura ~2 s).
      const was = T.boss;
      const burst = T.phase === 'estouro' || T.phase === 'final';
      if (was && T.bareAtStart && (was.max !== bo.maxHp
          || (burst && was.hp - bo.hp > bo.maxHp * 0.02))) {
        say('vida ' + million(bo.hp) + '/' + million(bo.maxHp));
      }
      T.boss = {hp: bo.hp, max: bo.maxHp};
      T.fight = w.torreFx.boss;
    }
    if (playing) {
      // Uma mecânica no meio do estouro: ele recomeça depois dela, com a vida de agora.
      if (bo) T.ref = bo.maxHp;
      T.burstAt = T.finalAt = performance.now();
      T.wasMec = true;
      T.hits.clear();  // ela limpa as marcas: aqueles golpes não caem
      stop();
      T.dir = -1;
      mechanic(mm);
      return;
    }
    if (T.wasMec) { T.wasMec = false; T.mecEnd = performance.now(); }
    if (T.m && T.m.drag) T.m.drag = null;
    const hud = mode();
    if (!hud || !bo || T.down || css().contains('slCinema')) { stop(); return; }
    const now = performance.now();
    T.list = threats(mo, me);
    // Um erro no registro não pode parar o desvio.
    try { note(me); } catch (e) { T.err = 'registro: ' + String(e && e.message).slice(0, 120); }
    if (T.phase === 'nu') {
      // Sem as peças: o automático até o primeiro dano (é ele que trava a vida do chefe)...
      if (bo.hp < bo.maxHp) {
        T.phase = 'espera';
        say('primeiro dano ' + million(bo.hp) + '/' + million(bo.maxHp));
        setMode('manual');
      } else if (hud !== 'auto') setMode('auto');
      return;
    }
    if (T.phase === 'espera') {
      // ...depois só desviar: no começo de cada mecânica o jogo refaz a vida dele pelo dano médio,
      // e com quase nenhum ela cai a um terço (107, 36, 17 milhões). Bater antes disso atrasa: sem
      // as peças são ~0,2 milhão por segundo. Quando a vida já cabe no estouro, aí sim ele bate
      // (SEMI) até a mecânica certa, que deixa o dano 20 a 35% maior por ~15 s (dono, 01/01: "vamos
      // 'cozinhando' ele").
      if (T.plan === 'pelado') {
        // O plano B do dono, feito por ele à mão (3:41): encolhida a vida, bate sem as peças até o
        // fim.
        if (bo.maxHp <= T.skills.naked || T.mecs.length >= 4) {
          T.phase = 'cozinha';
          say('cozinhando com ' + million(bo.hp) + '/' + million(bo.maxHp));
        } else if (hud !== 'manual') setMode('manual');
        dodge(me, bo, mo, true);
        return;
      }
      const need = bo.hp < bo.maxHp * 0.495 ? bo.hp : bo.maxHp * 1.5;
      const fits = need <= T.skills.burst;
      const last = T.mecs[T.mecs.length - 1];
      // Só logo depois de uma: a vida encolhe no começo da seguinte, e vestir ali seria vestir com
      // ela entrando na tela (visto em 01/01).
      const fresh = T.mecEnd && now - T.mecEnd < 4000 && last;
      // Sem as peças cada golpe é uma queda, e são 5 corações: na 3ª, veste e luta.
      const risky = T.stats.downs >= 3;
      if ((fresh && ((last.ok && fits) || T.mecs.length >= 4)) || risky) {
        T.phase = 'pronto';
        T.readyAt = now;
        say('pronto com ' + million(bo.hp) + '/' + million(bo.maxHp) + (risky ? ' (quedas)' : ''));
      } else if (hud !== (fits ? 'semi' : 'manual')) setMode(fits ? 'semi' : 'manual');
      dodge(me, bo, mo, !fits);
      return;
    }
    if (T.phase === 'cozinha') {
      if (hud !== 'semi') setMode('semi');
      dodge(me, bo, mo);
      return;
    }
    if (T.phase === 'pronto') {
      // Para de bater e espera os golpes voltarem da recarga, com o aumento de dano ainda valendo.
      if (hud !== 'manual') setMode('manual');
      const all = [T.skills.big, T.skills.buff, ...T.skills.small];
      const late = all.filter((n) => !ready(skill(n)));
      if ((!late.length && hud === 'manual') || now - T.readyAt > 7000) {
        T.phase = 'vestir';
        if (late.length) say('ainda em recarga: ' + late.join(', '));
      }
      dodge(me, bo, mo);
      return;
    }
    if (T.phase === 'vestir') {
      stop();
      if (T.dressing) return;
      if (T.dressTries >= 4) { T.phase = 'normal'; T.why = 'nao_vestiu'; return; }
      if (now - T.dressAt < 400) return;
      T.ref = bo.maxHp;
      T.open = bo.hp < bo.maxHp * 0.495;
      dress().then((ok) => {
        T.dressAt = performance.now();
        if (!ok) return;
        T.bare = false;
        T.phase = T.plan === 'truque' && !T.why ? 'estouro' : 'normal';
        T.burstAt = performance.now();
      });
      return;
    }
    if (T.phase === 'estouro') {
      if (T.dressing) return;
      aim(bo.x, bo.y - 60);
      // Nos 50% ele fica imune até o jogo refazer a vida (3x) ou, às vezes, só voltar a sentir: o
      // golpe grande, que leva ~0,8 s para cair, sai no que vier primeiro.
      // Já cozido abaixo dos 50%, não há imunidade: direto.
      if (T.open || bo.maxHp > T.ref * 1.5 || bo.hp < bo.maxHp * 0.495) {
        T.phase = 'final';
        T.finalAt = now;
        say('hora do golpe');
        cast(T.skills.big);
        return;
      }
      if (now - T.burstAt > 9000) { T.phase = 'normal'; T.why = 'sem_estouro'; return; }
      if (every2('golpe', 110)) {
        if (bo.hp / bo.maxHp > 0.52) { if (!cast(T.skills.small[0])) cast(T.skills.small[1]); }
        else cast(T.skills.gate);
      }
      return;
    }
    if (T.phase === 'final') {
      aim(bo.x, bo.y - 60);
      if (hud !== 'semi' && now - T.finalAt > 120) setMode('semi');
      if (now - T.finalAt > 15000) { T.phase = 'normal'; T.why = 'sobrou_vida'; return; }
      if (every2('golpe', 90)) {
        for (const s of [T.skills.big, T.skills.gate, ...T.skills.small]) if (cast(s)) break;
      }
      return;
    }
    // A luta comum: ele bate sozinho (SEMI) e o keeper desvia. Ainda sem as peças, tenta de novo.
    if (T.bare && now - T.dressAt > 8000) { T.dressTries = 0; T.phase = 'vestir'; return; }
    if (hud !== 'semi') setMode('semi');
    dodge(me, bo, mo);
  };
  const last = {};
  const every2 = (name, ms) => {
    const now = performance.now();
    if (now - (last[name] || -1e9) < ms) return false;
    last[name] = now;
    return true;
  };
  T.iv = setInterval(() => {
    try { tick(); } catch (e) { T.err = String(e && e.stack || e).slice(0, 300); }
  }, 30);
  return {ok: true, why: 'posto'};
}""".replace("/*OTHERS*/", OTHERS_JS)

WATCH_JS = r"""() => {
  const T = window.__lvlThrone;
  if (!T) return {ok: false, why: 'sem_gancho'};
  T.beat = Date.now();
  const b = T.boss || {};
  return {ok: true, phase: T.phase, why: T.why || '', err: T.err || '', hp: Number(b.hp || 0),
    max: Number(b.max || 0), bare: !!T.bare, mecs: T.mecs, log: T.log.slice(-60),
    stats: {...T.stats, ping: T.ping || 0, frame: Math.round(T.frame || 0), cost: T.cost || 0,
      view: Math.round(T.view || 0)}};
}"""

STOP_JS = r"""() => {
  const T = window.__lvlThrone;
  if (T) {
    T.beat = 0;
    if (T.stop) T.stop();
    if (T.undraw) T.undraw();
    if (T.iv) clearInterval(T.iv);
    T.iv = 0; T.v = 0;
  }
  return {ok: true};
}"""

# A bolsa. O detalhe da peça clicada diz o nome com o refino ("Coroa da Ruína +11"), a raridade e,
# nas de combate, o Poder; é por eles que a peça é conferida na volta.
_GEAR = r"""
  // Um por vez: o script que estourou o prazo do keeper continua na página, e um "Desequipar"
  // atrasado tiraria a peça que a volta já conferiu. O seguinte derruba o anterior no passo dele.
  const mine = (globalThis.__lvlGear = (globalThis.__lvlGear || 0) + 1);
  const sl = (ms) => new Promise((ok, stop) => setTimeout(() => {
    if (globalThis.__lvlGear === mine) ok(); else stop(new Error('outro pedido tomou a bolsa'));
  }, ms));
  const clock = () => performance.now();
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\s+/g, ' ').trim();
  const panel = () => document.querySelector('.slWin.slPanel-inventory');
  const open = async () => {
    if (!panel()) {
      // Com o chat escolhido (alguém escreveu pela tela remota) o jogo ignora a tecla da bolsa.
      const on = document.activeElement;
      if (on && /^(INPUT|TEXTAREA)$/.test(on.tagName)) on.blur();
      for (const t of ['keydown', 'keyup']) {
        window.dispatchEvent(new KeyboardEvent(t, {key: 'i', code: 'KeyI', bubbles: true}));
      }
    }
    const doll = () => panel() && panel().querySelector('.slInvEq');
    for (const t = clock(); !doll() && clock() - t < 8000;) await sl(100);
    if (!panel()) return false;
    const seg = [...panel().querySelectorAll('.slInvHxSegBtn')]
      .find((b) => /^Equipamento$/i.test(text(b)));
    if (seg && !seg.classList.contains('on')) { seg.click(); await sl(400); }
    return !!panel().querySelector('.slInvEq');
  };
  const close = () => {
    const x = panel() && panel().querySelector('.slWinClose');
    if (x) x.click();
  };
  // "+11 CAPACETE 5.306": o lugar da peça e o Poder dela.
  const slots = () => [...panel().querySelectorAll('.slInvEq')].map((e) => {
    const s = e.querySelector('.slSlot');
    const label = (text(e).match(/[A-ZÀ-Ý]{4,}/) || [''])[0];
    return {s, label, full: !!s && s.classList.contains('slSlotFull')};
  }).filter((x) => x.s && x.label);
  const at = (label) => slots().find((x) => x.label === label);
  const detail = () => panel() && panel().querySelector('.slInvDetail');
  const read = () => {
    const d = detail();
    const raw = ((d && d.innerText) || '').replace(/\u00a0/g, ' ');
    const lines = raw.split('\n').map((x) => x.trim()).filter(Boolean);
    const power = raw.replace(/\s+/g, ' ').match(/PODER ([\d.]+)/i);
    return {name: lines[0] || '', rank: lines[1] || '', power: power ? power[1] : '',
      worn: /Equipada pelo ca[çc]ador/i.test(raw), raw};
  };
  // Clica e espera o detalhe ser o da peça (o anterior fica na tela por um instante).
  const pick = async (get) => {
    const old = detail() && [...detail().querySelectorAll('button')].find((b) => text(b) === '✕');
    if (old) { old.click(); await sl(80); }
    const el = get();
    if (!el) return null;
    el.click();
    for (const t = clock(); clock() - t < 4000;) {
      await sl(60);
      const r = read();
      if (r.name && !/^Nenhum item/i.test(r.name)) return r;
    }
    return null;
  };
  const act = (re) => detail() && [...detail().querySelectorAll('button')].filter(vis)
    .find((b) => re.test(text(b)) && !b.disabled);
  const wait = async (cond, ms) => {
    for (const t = clock(); clock() - t < ms;) { if (cond()) return true; await sl(60); }
    return !!cond();
  };
"""

GEAR_READ_JS = (
    "async () => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  const pieces = [];
  for (const {label, full} of slots()) {
    if (!full) continue;
    const r = await pick(() => (at(label) || {}).s);
    if (!r || !r.worn) { close(); return {ok: false, why: 'peca_nao_lida', detail: [label]}; }
    pieces.push({slot: label, name: r.name, rank: r.rank, power: r.power});
  }
  close();
  return {ok: true, pieces};
}"""
)

GEAR_OFF_JS = (
    "async () => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  const t0 = clock();
  for (const label of slots().filter((x) => x.full).map((x) => x.label)) {
    for (let k = 0; k < 2 && (at(label) || {}).full; k += 1) {
      const r = await pick(() => (at(label) || {}).s);
      const b = r && r.worn && act(/^Desequipar$/i);
      if (!b) continue;
      b.click();
      await wait(() => !(at(label) || {}).full, 4000);
    }
    // Recusada (a bolsa encheu): as outras também seriam.
    if ((at(label) || {}).full || clock() - t0 > 80000) break;
  }
  const left = slots().filter((x) => x.full).map((x) => x.label);
  close();
  return {ok: !left.length, why: left.length ? 'sobrou_peca' : '', detail: left};
}"""
)

# "Equipar melhores" veste as de combate de uma vez (0,1 s); os acessórios da Mineração ficam de
# fora dele. Cada peça é conferida depois, uma a uma (`GEAR_PIECE_JS`).
GEAR_BEST_JS = (
    "async () => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  const best = panel().querySelector('.slInvBestBtn');
  if (!best) { close(); return {ok: false, why: 'sem_equipar_melhores'}; }
  const worn = slots().filter((x) => x.full).length;
  best.click();
  const yes = () => [...document.querySelectorAll('.slModal button')]
    .filter((b) => vis(b) && !b.disabled).find((b) => /^Equipar melhores$/i.test(text(b)));
  const ok = await wait(yes, 2500);
  if (ok) {
    yes().click();
    await wait(() => slots().filter((x) => x.full).length > worn, 4000);
    await sl(300);
  } else {
    const no = [...document.querySelectorAll('.slModal.slInvBest button')].filter(vis)
      .find((b) => /^Cancelar$/i.test(text(b)));
    if (no) no.click();
  }
  close();
  return ok ? {ok: true} : {ok: false, why: 'sem_pergunta_melhores'};
}"""
)

GEAR_PIECE_JS = (
    "async ({piece}) => {"
    + _GEAR
    + r"""
  if (!(await open())) return {ok: false, why: 'sem_bolsa'};
  const p = piece;
  const same = (r) => !!r && r.name === p.name && r.rank === p.rank;
  const now = async () => ((at(p.slot) || {}).full ? pick(() => (at(p.slot) || {}).s) : null);
  const on = await now();
  // A de mesmo nome e outro Poder pode ser a gêmea: procura a certa na bolsa, e sem ela serve.
  if (same(on) && on.power === p.power) { close(); return {ok: true, why: 'ja_estava'}; }
  // O jogo espera 0,3 s depois da última letra, e só então pede a página ao servidor (da hel1, mais
  // 0,2 s): olhar a grade antes disso via as peças de antes, e a certa "sumia" (revisão de 01/01).
  const settled = async () => {
    await sl(400);
    let calm = 0;
    for (const t = clock(); clock() - t < 15000 && calm < 3;) {
      const grid = panel() && panel().querySelector('.slInvGrid');
      calm = grid && !grid.classList.contains('slInvGridBusy') ? calm + 1 : 0;
      await sl(100);
    }
  };
  const search = async (q) => {
    const i = panel() && panel().querySelector('.slInvSearch');
    if (!i) return;
    Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set.call(i, q);
    i.dispatchEvent(new Event('input', {bubbles: true}));
    await settled();
  };
  const cells = () => [...panel().querySelectorAll('.slInvCell.slSlotFull')];
  // Com duas peças iguais na bolsa, a de mesmo Poder. Pelo lugar na grade: o jogo refaz a célula
  // clicada.
  const look = async () => {
    let found = -1;
    for (let i = 0; i < Math.min(cells().length, 60); i += 1) {
      const r = await pick(() => cells()[i]);
      if (!same(r) || r.worn) continue;
      if (r.power === p.power) return i;
      if (found < 0) found = i;
    }
    return found;
  };
  // O nome do catálogo: sem o refino e sem as estrelas ("Coroa da Ruína +11 ★2").
  await search(p.name.replace(/\s*(\+\d+)?(\s*★\s*\d+)?\s*$/, ''));
  let hit = await look();
  if (hit < 0 && !same(on)) {
    // A peça com nome dado pelo jogador não aparece na busca: todas as do lugar dela (o clique no
    // lugar vazio do corpo filtra a bolsa).
    await search('');
    const spot = at(p.slot);
    if (spot && !spot.full) { spot.s.click(); await settled(); }
    hit = await look();
  }
  let why = hit >= 0 ? 'peca_nao_vestiu' : 'peca_sumiu';
  if (hit >= 0) {
    const r = await pick(() => cells()[hit]);
    // Nunca o "Equipar e transferir": ele destrói a peça de onde sai o refino.
    const b = same(r) && (act(/^Equipar normalmente$/i) || act(/^Equipar$/i));
    if (b) {
      b.click();
      // O servidor responde, e só então o lugar do corpo muda.
      for (const t = clock(); why && clock() - t < 8000;) {
        await sl(300);
        const r2 = await now();
        if (same(r2) && (r2.power === p.power || r.power !== p.power)) why = '';
      }
    }
  } else if (same(on)) why = '';
  const clear = panel().querySelector('.slInvClearAll');
  if (clear) { clear.click(); await settled(); } else await search('');
  close();
  return {ok: !why, why, detail: [p.name]};
}"""
)

SLOT_JS = (
    # `want` 0: só diz, em `note`, o número do que está ativo (o de antes da troca, nas outras).
    "async ({kind, want}) => {"
    + _HELP
    + r"""
  const K = kind === 'talents'
    ? {panel: '.slWin.slPanel-talents', slot: 'button.slTalSlot', key: 'k', code: 'KeyK'}
    : {panel: '.slWin.slPanel-character', slot: 'button.slCharSlot', key: 'c', code: 'KeyC'};
  const panel = () => document.querySelector(K.panel);
  const close = () => {
    const x = panel() && panel().querySelector('.slWinClose');
    if (x) x.click();
  };
  if (!panel()) {
    const field = document.activeElement;
    if (field && /^(INPUT|TEXTAREA)$/.test(field.tagName)) field.blur();
    for (const t of ['keydown', 'keyup']) {
      window.dispatchEvent(new KeyboardEvent(t, {key: K.key, code: K.code, bubbles: true}));
    }
  }
  for (let i = 0; i < 40 && !(panel() && panel().querySelector(K.slot)); i += 1) await sl(100);
  if (!panel()) return {ok: false, why: 'sem_painel'};
  // "ÁRVORE 1", "STATUS 2": pelo número escrito no botão; os slots de Dungeon, Coliseu e Mina não.
  const slot = () => [...panel().querySelectorAll(K.slot)]
    .find((b) => new RegExp('(ÁRVORE|STATUS) ' + want + '(?!\\d)', 'i').test(text(b)));
  const on = () => !!slot() && slot().getAttribute('aria-pressed') === 'true';
  const pressed = [...panel().querySelectorAll(K.slot)]
    .find((b) => b.getAttribute('aria-pressed') === 'true');
  const note = (text(pressed).match(/(?:ÁRVORE|STATUS) (\d)/i) || [])[1] || '';
  if (!want) { close(); return {ok: !!note, why: note ? '' : 'sem_slot', note}; }
  if (!slot()) { close(); return {ok: false, why: 'sem_slot'}; }
  if (on()) { close(); return {ok: true, why: 'ja_estava'}; }
  // Um slot vazio deixaria o herói sem talento (ou sem atributo) nenhum.
  const points = text(slot()).match(/([\d.]+) (pontos|investidos)/i);
  if (!points || points[1] === '0') {
    close();
    return {ok: false, why: 'slot_vazio', detail: [text(slot()).slice(0, 60)]};
  }
  const old = new Set(document.querySelectorAll('.slToast-error'));
  slot().click();
  for (let i = 0; i < 30 && !on(); i += 1) await sl(100);
  const said = [...document.querySelectorAll('.slToast-error')].find((t) => !old.has(t));
  const ok = on();
  close();
  return ok ? {ok: true, why: 'trocou', note}
    : {ok: false, why: 'slot_nao_trocou', detail: said ? [text(said).slice(0, 120)] : []};
}"""
)


@dataclass(frozen=True, slots=True)
class Piece:
    """Uma peça do herói: o lugar do corpo, o nome com o refino, a raridade e o Poder ("" nos
    acessórios da Mineração)."""

    slot: str
    name: str
    rank: str = ""
    power: str = ""


@dataclass(frozen=True, slots=True)
class BossCard:
    text: str
    done: bool = False  # "Vencido hoje": o prêmio do dia já foi
    dark: bool = False  # ainda não chegou, ou fechado para o herói
    name: str = ""
    stage: str = ""  # o Desafio da vez ("Normal, Desafio 2"), ou quando ele chega
    won: int = 0  # Desafios vencidos, de `total`
    total: int = 0


@dataclass(frozen=True, slots=True)
class ThroneState:
    in_throne: bool = False
    afk: bool = False
    ended: bool = False
    won: bool = False
    text: str = ""
    skills: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class FightView:
    ok: bool
    phase: str = ""
    why: str = ""
    err: str = ""
    hp: int = 0
    max_hp: int = 0
    bare: bool = False
    mecs: tuple[dict[str, Any], ...] = ()
    stats: dict[str, int] = field(default_factory=dict)
    log: tuple[str, ...] = ()
    # O golpe de cada queda, na ordem ("" = nenhum por perto).
    blows: tuple[str, ...] = ()


def read_piece(raw: object) -> Piece | None:
    if not isinstance(raw, Mapping) or not raw.get("slot") or not raw.get("name"):
        return None
    return Piece(str(raw["slot"]), str(raw["name"]), str(raw.get("rank") or ""),
                 str(raw.get("power") or ""))  # fmt: skip


def can_trick(skills: Sequence[str]) -> bool:
    """O herói tem os golpes do truque (os do Arqueiro)."""
    need = [SKILLS["buff"], *SKILLS["small"], SKILLS["gate"], SKILLS["big"]]
    return all(name in skills for name in need)


class ThroneUI:
    def __init__(self, page: Page) -> None:
        self._page = page

    async def state(self) -> ThroneState:
        raw = await self._page.evaluate(STATE_JS)
        if not isinstance(raw, dict):
            return ThroneState()
        return ThroneState(bool(raw.get("inThrone")), bool(raw.get("afk")), bool(raw.get("ended")),
                           bool(raw.get("won")), str(raw.get("text") or ""),
                           tuple(str(s) for s in raw.get("skills") or ()))  # fmt: skip

    async def read_panel(self) -> tuple[Result, list[BossCard], str, int]:
        """A tela do Trono: os chefes, o Desafio da vez e quantos há no grupo de agora (0 = sem)."""
        raw = await self._page.evaluate(READ_PANEL_JS)
        result = _result(raw)
        cards: list[BossCard] = []
        if result.ok and isinstance(raw, dict):
            for item in raw.get("cards") or []:
                if isinstance(item, dict):
                    road = item.get("road")
                    won, total = road if isinstance(road, list) and len(road) == 2 else (0, 0)
                    cards.append(BossCard(str(item.get("text") or ""), bool(item.get("done")),
                                          bool(item.get("dark")), str(item.get("name") or ""),
                                          str(item.get("stage") or ""), int(won),
                                          int(total)))  # fmt: skip
        stage = str(raw.get("stage") or "") if isinstance(raw, dict) else ""
        count = raw.get("count") if isinstance(raw, dict) else 0
        return result, cards, stage, count if isinstance(count, int) else 0

    async def start(self, boss: str, ours: bool = False) -> Result:
        """Cria o grupo (ou usa o de agora) e começa. `ours`: o de agora é do keeper. Na resposta,
        `note` diz o mesmo do grupo que ficou."""
        arg = {"boss": boss, "ours": ours}
        return _result(await self._page.evaluate(START_JS, arg, wait_s=LONG_S))

    async def stalled(self) -> bool:
        """A contagem dos 10 s parou sem entrar."""
        return await self._page.evaluate(STALLED_JS) is True

    async def leave_group(self) -> Result:
        return _result(await self._page.evaluate(LEAVE_GROUP_JS, wait_s=LONG_S))

    async def brain(self, plan: str, keep: bool = False) -> Result:
        """Põe o script da luta. `keep`: se ele já está nesta mesma luta, só segue."""
        arg = {"plan": plan, "skills": SKILLS, "keep": keep}
        return _result(await self._page.evaluate(BRAIN_JS, arg))

    async def watch(self) -> FightView:
        raw = await self._page.evaluate(WATCH_JS)
        if not isinstance(raw, dict) or not raw.get("ok"):
            return FightView(False)
        mecs = tuple(m for m in raw.get("mecs") or [] if isinstance(m, dict))
        found = raw.get("stats")
        stats: dict[str, Any] = found if isinstance(found, dict) else {}
        return FightView(True, str(raw.get("phase") or ""), str(raw.get("why") or ""),
                         str(raw.get("err") or ""), int(raw.get("hp") or 0),
                         int(raw.get("max") or 0), bool(raw.get("bare")), mecs,
                         {str(k): int(v) for k, v in stats.items() if isinstance(v, int | float)},
                         tuple(str(x) for x in raw.get("log") or ()),
                         tuple(str(x) for x in stats.get("by") or ()))  # fmt: skip

    async def stop(self) -> Result:
        return _result(await self._page.evaluate(STOP_JS))

    async def clear(self) -> Result:
        """Fecha as janelas que o jogo abriu por cima; `detail` diz quais."""
        return _result(await self._page.evaluate(CLEAR_JS))

    async def close_end(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_END_JS))

    async def read_gear(self) -> tuple[Result, list[Piece]]:
        raw = await self._page.evaluate(GEAR_READ_JS, wait_s=LONG_S)
        result = _result(raw)
        items = raw.get("pieces") if isinstance(raw, dict) else None
        pieces = [p for item in items or [] if (p := read_piece(item)) is not None]
        return result, pieces

    async def gear_off(self) -> Result:
        return _result(await self._page.evaluate(GEAR_OFF_JS, wait_s=LONG_S))

    async def gear_best(self) -> Result:
        return _result(await self._page.evaluate(GEAR_BEST_JS))

    async def gear_piece(self, piece: Piece) -> Result:
        arg = {"piece": {"slot": piece.slot, "name": piece.name, "rank": piece.rank,
                         "power": piece.power}}  # fmt: skip
        return _result(await self._page.evaluate(GEAR_PIECE_JS, arg, wait_s=LONG_S))

    async def slot(self, kind: str, want: int) -> Result:
        """Deixa a árvore de talentos (`SLOT_TALENTS`) ou o Status (`SLOT_STATUS`) `want` ativo."""
        return _result(await self._page.evaluate(SLOT_JS, {"kind": kind, "want": want}))

    async def active_slot(self, kind: str) -> int:
        """O número da árvore ou do Status de agora; 0 quando a tela não diz."""
        note = (await self.slot(kind, 0)).note
        return int(note) if note.isdigit() else 0
