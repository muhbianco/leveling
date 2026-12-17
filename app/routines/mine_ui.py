"""A mina pela página: scripts JS de uma execução, como os das masmorras. Aprendido na tela em 08/12
(portal azul, com o dono), para a rotina da mina vermelha (`app.routines.mine`).

O que é DOM e o que não é:
- DOM: `<html>` com `slMine slInMine` dentro da mina (`slMinePve` só no portal azul); a placa
  `.mnPlate` ("Tempo 22:28 | Bag 14/23 | AUTO Ligado") com `button.mnAuto`; o cartão `.mnCard`
  do veio que o herói está minerando ("rubra | 0:21 | restantes | 32 / 50 | 1 | 20%", "a caminho",
  "para voltar", "cheio" = as duas vagas do veio ocupadas).
- O mapa é o Phaser (canvas). Os veios chegam pelo `miningPush` do próprio cliente do jogo
  (`room`: id, kind, x, y, done/loads, respawn_ms, as duas vagas `left`/`right`). O gancho
  (`HOOK_JS`) acha o jogo uma vez e só escuta: nada é enviado ao servidor por fora do jogo.
- O clique num veio é o do próprio jogo (`world.mine.click`, o que o toque no canvas chama): o
  servidor leva o herói até ele, na tela ou não. Clique no chão não anda na mina; as setas (WASD)
  andam, mas presas entre paredes (testado em 08/12, ficou de fora).

Regras do jogo vistas em 08/12 (portal azul):
- Cada veio colorido (rubra, lunar, âmbar) tem 2 cargas de ~60 s (50 pedrinhas + 20% de chance da
  pedra) e volta em ~300 s depois da última. O AUTO ligado encadeia a 2ª carga no mesmo veio e
  depois vai para o veio mais perto (quase sempre cristal). Desligar o AUTO no meio da carga não
  a interrompe: só não encadeia a próxima.
- Vermelho (Praça, PvP): quem cai perde 25% das pedrinhas e metade das raras e fica caído até
  clicar em "Renascer" (o bilhete corre); 60 s protegido depois; quem pega rara fica MARCADO (não
  sai nem troca de sala). A bag da praça só é guardada na saída.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from app.market.ui import BENIGN_MODALS, Page
from app.routines.dungeon_ui import Result, _result

# Dono, 17/12: o dourado "custa 10 diamante". Preço maior no botão do jogo: não compra.
GOLD_PRICE_MAX = 10

# Acha o jogo (o SceneManager do Phaser chama `processQueue` a cada quadro: um desvio de 1 quadro
# guarda o `game` e sai) e assina o `miningPush` do cliente do jogo. Fica em `window.__lvlMine`:
# os veios e as bolsas no chão (deltas do `room`, `full` = retrato inteiro), a última queda
# (`down`), o resumo do fim e as raras de cada carga (`blow`). Idempotente.
HOOK_JS = """async ({reset}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const M = (window.__lvlMine = window.__lvlMine || {veins: new Map(), bags: new Map(), rares: {},
    loads: 0, downs: 0, summary: null, down: null, pushes: 0});
  // A página vive dias: as contas são da viagem ("trip") e a bag, de cada bilhete ("ticket").
  if (reset === 'trip') { M.rares = {}; M.loads = 0; M.downs = 0; }
  if (reset === 'trip' || reset === 'ticket') M.bag = [];
  if (!M.game) {
    const url = performance.getEntriesByType('resource').map((e) => e.name)
      .find((n) => /\\/vendor-phaser-[^/]*\\.js/.test(n));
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
    for (let i = 0; i < 20 && !got; i += 1) await sl(100);
    proto.processQueue = orig;
    if (!got || !got.game) return {ok: false, why: 'sem_quadro'};
    M.game = got.game;
  }
  const world = M.game.scene.getScene('world');
  if (!world) return {ok: false, why: 'sem_cena'};
  const net = (world.mineFocus && world.mineFocus.d && world.mineFocus.d.net) || null;
  if (!net || typeof net.onPush !== 'function') return {ok: false, why: 'sem_net'};
  if (M.net !== net) {
    if (M.off) { try { M.off(); } catch (e) { /* cliente antigo */ } }
    M.net = net;
    M.off = net.onPush('miningPush', (e) => {
      try {
        const t = e.event;
        M.pushes += 1;
        if (t.case === 'room') {
          const v = t.value;
          const now = performance.now();
          if (v.full) { M.veins = new Map(); M.bags = new Map(); }
          for (const x of v.veins) {
            if (x.gone) M.veins.delete(x.id);
            else M.veins.set(x.id, {vein: x, at: now});
          }
          for (const b of v.bags) { if (b.gone) M.bags.delete(b.id); else M.bags.set(b.id, b); }
          M.pvp = !!v.pvp;
          M.roomAt = now;
        } else if (t.case === 'blow') {
          const v = t.value;
          if (v.bag && v.bag.length) M.bag = v.bag.map((x) => ({itemId: x.itemId, qty: x.qty}));
          if (v.done) M.loads += 1;
          if (v.rareId && v.rares) M.rares[v.rareId] = (M.rares[v.rareId] || 0) + Number(v.rares);
        } else if (t.case === 'down') {
          M.downs += 1;
          M.down = {at: Date.now()};
        } else if (t.case === 'summary') {
          M.summary = {at: Date.now()};
        }
      } catch (err) { M.err = String(err); }
    });
  }
  // Gancho posto com o herói já dentro (keeper reiniciado no meio): o `room` só traz o que mudou.
  // O retrato inteiro é o Map que o próprio jogo remonta a cada `room` (new Map(anterior) chama o
  // `set` de cada veio): um desvio do `Map.prototype.set` por até 10 s copia os que faltam (13/12:
  // em 4 s nem sempre vinha um `room`).
  if (document.documentElement.classList.contains('slInMine') && M.veins.size < 3) {
    const orig = Map.prototype.set;
    let full = null;
    Map.prototype.set = function (k, v) {
      try {
        if (v && v.vein && /MineVein/.test(String(v.vein.$typeName || ''))) full = this;
      } catch (e) { /* nada */ }
      return orig.call(this, k, v);
    };
    try {
      for (let i = 0; i < 100 && !full; i += 1) await sl(100);
    } finally {
      Map.prototype.set = orig;
    }
    if (full && full !== M.veins) {
      full.forEach((e, id) => { if (!M.veins.has(id)) M.veins.set(id, {vein: e.vein, at: e.at}); });
    }
  }
  return {ok: true, veins: M.veins.size};
}"""

# O que a rotina precisa ver a cada passo, só DOM (o gancho não é necessário).
STATE_JS = """({benign}) => {
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const cls = document.documentElement.classList;
  const benignRe = new RegExp(benign);
  const plate = document.querySelector('.mnPlate');
  const card = document.querySelector('.mnCard');
  const rise = [...document.querySelectorAll('.mnDown')].find(vis)
    || [...document.querySelectorAll('button')].filter(vis)
      .find((b) => /^Renascer$/i.test((b.innerText || '').trim()));
  return {
    inMine: cls.contains('slInMine'),
    pvp: cls.contains('slInMine') && !cls.contains('slMinePve'),
    afk: [...document.querySelectorAll('.twAfk,.dbkAfk')].some(vis)
      || [...document.querySelectorAll('.slModal')]
        .some((m) => vis(m) && /ainda está aí|ESTOU AQUI/i.test(m.innerText)),
    modals: [...document.querySelectorAll('.slModal')]
      .filter((m) => vis(m) && !benignRe.test(m.innerText))
      .map((m) => (m.innerText || '').slice(0, 60).replace(/\\n/g, ' ')),
    plate: plate && vis(plate) ? plate.innerText.replace(/\\n+/g, ' | ') : '',
    card: card && vis(card) ? card.innerText.replace(/\\n+/g, ' | ') : '',
    down: !!rise,
  };
}"""

# Um passo do ciclo dentro da mina (chamado ~1 vez por segundo). O alvo (`focus`) é a rubra por
# padrão (dono, 08/12: "o foco vai ser o veio vermelho, que só tem 1 no centro do mapa"): pronto,
# vai nele com o AUTO ligado (as 2 cargas encadeadas); voltando (~300 s), faz no intervalo os
# coloridos de `fill` que cabem antes dele renascer (a ida, as cargas e a volta; olha 2 veios à
# frente, para fazer um par no intervalo), mais os de `near` que estão a uma tela do herói, e, sem
# nenhum que caiba, espera num cristal perto dele (`crystal` falso: parado). Entre planos com as
# mesmas cargas, vai primeiro no veio mais alto na prioridade do painel (a ordem de `fill` e depois
# `near`; 13/12). Minerando um colorido que não é o alvo, o AUTO só fica ligado se mais uma carga
# ainda deixa chegar no alvo a tempo. Sem alvo (cristal no topo da prioridade, 13/12): o AUTO.
# `speed` em unidades do mundo por segundo (~150 andando, medido em 08/12).
#
# O clique no veio é o do próprio jogo (`world.mine.click(x, y)`, o mesmo que o toque no canvas
# chama depois de converter o ponto): o servidor leva o herói até o veio por onde der, com o veio na
# tela ou não. Com o navegador a 100% a câmera mostra só ~1.400 x 850 do mundo (08/12: o caminho
# por veios visíveis e setas ficava preso entre paredes); e o toque no canvas em cima de um rival,
# na Praça, miraria nele.
STEP_JS = """async ({focus, load, speed, slack, fill, crystal, near: nearby}) => {
  const M = window.__lvlMine;
  if (!M || !M.game) return {ok: false, why: 'sem_gancho'};
  const cls = document.documentElement.classList;
  if (!cls.contains('slInMine')) return {ok: true, inMine: false};
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const S = (M.step = M.step || {tgt: null, lastTap: 0, lastColored: 0, log: []});
  const say = (m) => { S.log.push(m); if (S.log.length > 30) S.log.shift(); };
  const world = M.game.scene.getScene('world');
  if (!world || !world.mine || typeof world.mine.click !== 'function' || !window.__lvlPerf) {
    return {ok: false, why: 'sem_mina'};
  }
  const own = window.__lvlPerf.inspect().own;
  if (!own) return {ok: false, why: 'sem_heroi'};
  const autoBtn = document.querySelector('button.mnAuto');
  // "Desligado" contém "ligado": vale o aria-pressed/classe `off` do botão, e o texto exato.
  const autoOn = () => !!autoBtn && (autoBtn.getAttribute('aria-pressed') === 'true'
    || (!autoBtn.classList.contains('off') && !/Desligado/.test(autoBtn.innerText)));
  const setAuto = (on) => {
    if (autoBtn && autoOn() !== on) {
      autoBtn.click();
      say('AUTO ' + (on ? 'ligado' : 'desligado'));
    }
  };
  const cardEl = document.querySelector('.mnCard');
  const cardText = cardEl && vis(cardEl) ? cardEl.innerText.replace(/\\n+/g, ' ') : '';
  const mm = cardText.match(/(\\d+):(\\d\\d)/);
  const card = {
    // "Veio Rubro Grande", "Veio Lunar Grande", "Veio Rico" (Praça, 08/12): pela cor, não
    // pela 1ª palavra.
    kind: /rubr/i.test(cardText) ? 'rubra' : /lunar/i.test(cardText) ? 'lunar'
      : /âmbar|ambar/i.test(cardText) ? 'ambar' : /rico/i.test(cardText) ? 'rico'
        : /cristal/i.test(cardText) ? 'cristal' : (cardText.split(' ')[0] || ''),
    state: /restantes/.test(cardText) ? 'mine' : /a caminho/.test(cardText) ? 'walk'
      : /para voltar/.test(cardText) ? 'back' : /cheio/.test(cardText) ? 'full'
        : (cardText ? '?' : ''),
    rem: mm ? Number(mm[1]) * 60 + Number(mm[2]) : 0,
  };
  const seat = (x) => (x && !x.coming && x.total > 0 ? 1 : 0);
  const base = (k) => String(k || '').replace(/-grande$/, '');
  const now = performance.now();
  const veins = [];
  M.veins.forEach((e) => {
    const v = e.vein;
    const left = v.respawnMs ? Math.max(0, (Number(v.respawnMs) - (now - e.at)) / 1000) : 0;
    // Veio grande ("uma vaga só", Praça): com alguém na vaga, está cheio.
    const seats = seat(v.left) + seat(v.right);
    const free = /-grande$/.test(v.kind) && seats ? 0 : v.loads - v.done - seats;
    veins.push({id: v.id, kind: base(v.kind), big: /-grande$/.test(v.kind), x: v.x, y: v.y, left,
      free: Math.max(0, free), ready: !v.gone && free > 0 && left <= 0,
      crowd: (v.crowd || []).length});
  });
  if (!veins.length) return {ok: true, inMine: true, phase: 'esperando os veios', card: cardText};
  // Na Praça, veio com rival a menos de 110 fica de fora (vai brigar pela vaga, e é onde ele está).
  const E = world.entities;
  const ownKind = ((E.entries.get(E.own) || {}).actor || {}).kind;
  const rivals = [];
  for (const [id, e] of E.entries) {
    const a = e.actor;
    if (id !== E.own && a && a.kind === ownKind && a.alive !== false) rivals.push(a);
  }
  // Chefe acordado (a Fornalha Viva acorda na Hora Vermelha, 08/12 20:30, ao lado da rubra do
  // centro): veio a menos de 500 dele fica de fora (dono: "ignore boss, vai pros veios").
  const bossCard = [...document.querySelectorAll('.mnBoss')].find(vis);
  const bossAt = bossCard && /ACORDAD/i.test(bossCard.innerText) && world.mine.bossMove;
  const nearBoss = (v) => !!bossAt && Math.hypot(bossAt.x - v.x, bossAt.y - v.y) < 500;
  const crowded = (v) => nearBoss(v)
    || rivals.some((a) => Math.hypot(a.x - v.x, a.y - (v.y - 30)) < 110);
  const click = (v) => {
    S.lastTap = Date.now();
    S.tgt = v.id;
    return world.mine.click(v.x, v.y - 30) !== false;
  };
  const secs = (a, b) => Math.hypot(a.x - b.x, a.y - b.y) * 1.2 / speed;
  // A carga do veio grande leva ~1:40 (Praça, 08/12: "Veio Rubro Grande 1:38 restantes 0 / 263").
  const loadOf = (v) => (v.big ? load * 1.6 : load);
  // Na Praça há mais de uma rubra (3 grandes e 1 comum em 08/12): o alvo é a que fica livre
  // primeiro contando a ida até ela.
  const when = (v) => Math.max(v.free > 0 ? v.left : (v.left > 0 ? v.left : loadOf(v) + 15),
    secs(own, v));
  const focused = veins.filter((v) => v.kind === focus);
  const safe = focused.filter((v) => !nearBoss(v));
  const R = (safe.length ? safe : focused).sort((x, y) => when(x) - when(y))[0];
  // A bag de agora vem em cada golpe (`blow.bag`): as raras que ainda estão nela (as caídas não).
  const bag = {};
  for (const st of M.bag || []) bag[st.itemId] = (bag[st.itemId] || 0) + Number(st.qty || 0);
  const out = (phase, extra) => ({ok: true, inMine: true, phase, card: cardText, auto: autoOn(),
    rares: M.rares, loads: M.loads, bag, log: S.log.slice(-6), ...(extra || {})});
  if (!focus) {
    // Só o cristal ligado (13/12): o AUTO do jogo, com a prioridade das raras toda desligada.
    setAuto(true);
    return out('cristal: AUTO');
  }
  // Minerando um colorido: a rubra encadeia as 2 cargas; os outros, só se ainda dá tempo.
  if (card.state === 'mine' && card.kind !== 'cristal') {
    S.lastColored = Date.now();
    if (!R || card.kind === focus) { setAuto(true); return out('minerando ' + card.kind); }
    const busy = R.left <= 0 && !R.ready;
    const next = /grande/i.test(cardText) ? load * 1.6 : load;
    const chain = busy || R.left >= card.rem + next + secs(own, R) - 5;
    setAuto(chain);
    return out('minerando ' + card.kind + (chain ? '' : ' (só esta carga)'));
  }
  // Entre duas cargas do mesmo veio o cartão some por um instante: o AUTO decide antes.
  if (Date.now() - S.lastColored < 4000) return out('entre cargas');
  const go = (T, why) => {
    if (card.state === 'walk' && card.kind === T.kind && S.tgt === T.id) {
      return out(why + ': a caminho');
    }
    if (Date.now() - S.lastTap < 2500) return out(why);
    setAuto(false);
    if (!click(T)) return out(why + ': o jogo não aceitou o clique');
    say('alvo ' + T.kind + ' ' + T.id + ' (' + why + ')');
    return out(why);
  };
  if (!R) {
    setAuto(true);
    return out('sem veio ' + focus + ' na sala: AUTO');
  }
  if (R.ready) {
    if (crowded(R)) return out(focus + ' pronta, rival em cima: espero');
    return go(R, focus + ' pronta');
  }
  const busy = R.left <= 0;
  const until = busy ? loadOf(R) + 15 : R.left;
  const label = focus + (busy ? ' ocupada' : ' em ' + Math.round(R.left) + 's');
  const dR = Math.hypot(R.x - own.x, R.y - own.y);
  // Cristal livre perto da rubra: onde esperar (clicar na rubra voltando só mostra o cartão).
  const near = veins.filter((v) => v.kind === 'cristal' && v.ready && !v.crowd && !crowded(v))
    .map((v) => ({v, d: Math.hypot(v.x - R.x, v.y - R.y)}))
    .filter((x) => x.d < 900).sort((a, b) => a.d - b.d)[0];
  const wait = (why) => {
    if (crystal === false) {
      // Cristal desligado (13/12): sem cristal nas esperas; parado até a pedra voltar.
      setAuto(false);
      return out(why + ': parado');
    }
    if (card.state === 'mine' && card.kind === 'cristal' && dR < 1000) return out(why);
    if (card.state === 'walk' && card.kind === 'cristal' && dR < 1000) return out(why);
    if (near) {
      if (Date.now() - S.lastTap > 3000) {
        setAuto(false);
        click(near.v);
        say('cristal ' + near.v.id + ' perto da ' + focus);
      }
      return out(why);
    }
    // Sem cristal livre perto: o AUTO minera o mais perto.
    setAuto(true);
    return out(why + ': AUTO');
  };
  if (!busy && R.left <= secs(own, R) + 4) return wait(label + ': indo');
  const hunt = fill || ['lunar', 'ambar'];
  const close = nearby || [];
  // "Perto" é a tela da Prioridade do AUTO do jogo ("cerca de uma tela": ~1.400 x 850 a 100%).
  const order = [...hunt, ...close];
  const rank = (k) => (order.indexOf(k) < 0 ? 99 : order.indexOf(k));
  const fills = veins.filter((v) => (hunt.includes(v.kind)
      || (close.includes(v.kind) && Math.hypot(v.x - own.x, v.y - own.y) < 700))
    && v.ready && !v.crowd && !crowded(v));
  const loadsOf = (v) => [...new Set([Math.min(2, v.free), 1])].filter((n) => n > 0);
  const opts = [];
  for (const a of fills) {
    for (const na of loadsOf(a)) {
      const ta = secs(own, a) + na * loadOf(a);
      if (ta + secs(a, R) <= until + slack) opts.push({v: a, n: na, total: na, t: ta + secs(a, R)});
      for (const b of fills) {
        if (b === a) continue;
        for (const nb of loadsOf(b)) {
          const t = ta + secs(a, b) + nb * loadOf(b) + secs(b, R);
          if (t <= until + slack) opts.push({v: a, n: na, total: na + nb, t});
        }
      }
    }
  }
  opts.sort((x, y) => (y.total - x.total) || (rank(x.v.kind) - rank(y.v.kind)) || (y.n - x.n)
    || (x.t - y.t));
  if (opts.length) {
    const o = opts[0];
    return go(o.v, o.v.kind + ' x' + o.n + ' (' + o.total + ' cargas até a ' + label + ')');
  }
  // Nada cabe: num cristal perto da rubra até ela voltar.
  return wait('esperando ' + label);
}"""

# Painel da Mineração (dock AVENTURA → "Mineração", `.slWin.slPanel-mining`, aba ENTRAR), visto
# na tela em 08/12: os portais são `button.pgC.b`/`button.pgC.r` (radio, `aria-checked`); a seção
# `section.pg` diz o escolhido em `data-gate` (pve = azul, pvp = vermelho); no vermelho, as salas
# da Praça são `button.pgB` (a da faixa do herói tem `.pgYou` "VOCÊ · Nv 449"; as de baixo têm
# `.low` "invadir · 10 min"); os bilhetes são `button.pgTkC.blue/.gold/.red` com a quantidade em
# `.x`; `button.goGate` "Entrar | 400+ · 1h" entra. `portal`: 'red' ou 'blue' (13/12, portal azul
# na mesma viagem). NUNCA uma sala `.low`. O Dourado ("Dourado x2 · 1h · qualquer portal") e a
# compra dele (`.pgTkBuy` "Comprar dourado 💎10", title "Comprar 1", que pede "Comprar o bilhete de
# hoje por 10 diamantes?" [COMPRAR]) só com `gold`/`buy` (17/12, dono: "caso a conta nao tenha
# ticket dourado, fica entendido que precisa comprar"); o Entrar com ele pede "USAR O BILHETE
# DOURADO?" [USAR DOURADO]. Sem `gold`, o Dourado nunca é escolhido. Com bilhete do dia sobrando
# num portal de `commons` (os de chave ligada), nem usa nem compra (dono, 17/12: "enquanto houver
# tickets comuns, o keeper nao consome nem compra dourado"); os dois aparecem na seção, o do
# outro portal desligado. O de chave desligada não conta (dono, 17/12: "as toogles devem ser
# isoladas").
ENTER_JS = """async ({benign, portal, gold, buy, maxPrice, commons}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const red = portal === 'red';
  const name = red ? 'vermelho' : 'azul';
  let bought = 0;
  const fail = (why, detail) => ({ok: false, why, detail: [...(detail || ['', '']),
    String(bought)].slice(-3)});
  const panel = () => document.querySelector('.slWin.slPanel-mining');
  let w = panel();
  if (!w) {
    const dock = [...document.querySelectorAll('button.slHudDockBtn')]
      .find((b) => b.dataset.cat === 'adventure');
    if (!dock) return {ok: false, why: 'sem_dock'};
    dock.click();
    await sl(600);
    const item = [...document.querySelectorAll('button.slHudDrawerItem')]
      .filter(vis).find((b) => /^Minera[çc][ãa]o/i.test(text(b)));
    if (!item) return {ok: false, why: 'sem_mineracao'};
    item.click();
    for (let i = 0; i < 30 && !(w = panel()); i += 1) await sl(250);
    if (!w) return {ok: false, why: 'sem_painel'};
    await sl(600);
  }
  const tab = [...w.querySelectorAll('.mnTabs button,.mnTabs [role=tab]')]
    .find((b) => /^ENTRAR$/i.test(text(b)));
  if (tab) { tab.click(); await sl(500); }
  let sec = null;
  for (let i = 0; i < 20 && !sec; i += 1) {
    sec = w.querySelector('section.pg');
    if (!sec) await sl(300);
  }
  if (!sec) return {ok: false, why: 'sem_portais'};
  const card = w.querySelector(red ? 'button.pgC.r' : 'button.pgC.b');
  if (!card) return {ok: false, why: 'sem_portal_' + name};
  if (card.getAttribute('aria-checked') !== 'true') card.click();
  const gate = red ? 'pvp' : 'pve';
  for (let i = 0; i < 20; i += 1) {
    await sl(300);
    sec = w.querySelector('section.pg');
    if (sec && sec.dataset.gate === gate) break;
  }
  if (!sec || sec.dataset.gate !== gate) return {ok: false, why: 'portal_nao_trocou'};
  if (red) {
    const own = [...sec.querySelectorAll('button.pgB')].find((b) => b.querySelector('.pgYou'));
    if (!own) return {ok: false, why: 'sem_sala_da_faixa'};
    if (own.classList.contains('low')) {
      return {ok: false, why: 'sala_de_invasor', detail: [text(own)]};
    }
    if (own.getAttribute('aria-pressed') !== 'true') { own.click(); await sl(500); }
  }
  const count = (b) => parseInt(text(b && b.querySelector('.x')).replace(/\\D/g, ''), 10) || 0;
  // A compra redesenha a seção (17/12: a `section.pg` velha ficou com "Dourado x1"): lida de novo.
  const secNow = () => w.querySelector('section.pg') || sec;
  const goldTk = () => secNow().querySelector('button.pgTkC.gold');
  const on = (p) => (commons || []).includes(p);
  if (gold) {
    const reds = on('red') ? count(secNow().querySelector('button.pgTkC.red')) : 0;
    const blues = on('blue') ? count(secNow().querySelector('button.pgTkC.blue')) : 0;
    if (reds > 0 || blues > 0) return fail('tem_bilhete_comum', [String(reds), String(blues)]);
  }
  if (gold && count(goldTk()) < 1) {
    // Sem dourado: compra 1 com diamante (17/12), só com o saldo do HUD (`.slMoneyDia`) cobrindo
    // o preço do botão e o preço no teto combinado com o dono.
    if (!buy) return fail('sem_bilhete_dourado');
    const b = sec.querySelector('.pgTkBuy') || w.querySelector('.pgTkBuy');
    if (!b || b.disabled) return fail('sem_compra');
    const price = parseInt(text(b).replace(/\\D/g, ''), 10) || 0;
    const dia = parseInt(text(document.querySelector('.slMoneyDia')).replace(/\\D/g, ''), 10);
    if (!price || Number.isNaN(dia)) return fail('sem_preco', [String(dia), String(price)]);
    if (price > maxPrice) return fail('preco_mudou', [String(dia), String(price)]);
    if (dia < price) return fail('sem_diamante', [String(dia), String(price)]);
    b.click();
    // 17/12, ao vivo: "COMPRAR 1 · Comprar o bilhete de hoje por 10 diamantes? Ele é vinculado."
    // [Cancelar] [COMPRAR]; comprado, o saldo do HUD cai e o Dourado sobe na hora.
    for (let i = 0; i < 25 && count(goldTk()) < 1; i += 1) {
      await sl(300);
      if (bought) continue;
      const ask = [...document.querySelectorAll('.slModal')]
        .filter((m) => vis(m) && /compr/i.test(m.innerText) && /diamante/i.test(m.innerText));
      if (!ask.length) continue;
      const m = ask[ask.length - 1];
      const btn = (re) => [...m.querySelectorAll('button')].find((x) => re.test(text(x)));
      const pm = text(m).match(/por (\\d+) diamante/i);
      if (!pm || Number(pm[1]) > maxPrice) {
        const c = btn(/^(Cancelar|Voltar)$/i);
        if (c) c.click();
        return fail('preco_mudou', [String(dia), pm ? pm[1] : '?']);
      }
      const ok = btn(/^COMPRAR$/i);
      if (!ok) return fail('compra_sem_botao', [text(m).slice(0, 120), String(price)]);
      ok.click();
      bought = Number(pm[1]);
    }
    if (count(goldTk()) < 1) return fail('compra_falhou', [String(dia), String(price)]);
    sec = secNow();
  }
  const tk = gold ? goldTk() : sec.querySelector(red ? 'button.pgTkC.red' : 'button.pgTkC.blue');
  if (!tk || tk.disabled || count(tk) < 1) {
    return fail(gold ? 'sem_bilhete_dourado' : 'sem_bilhete_' + name);
  }
  if (tk.getAttribute('aria-pressed') !== 'true') { tk.click(); await sl(500); }
  const other = [...secNow().querySelectorAll('button.pgTkC')]
    .some((b) => b !== tk && b.getAttribute('aria-pressed') === 'true');
  if (tk.getAttribute('aria-pressed') !== 'true' || other) return fail('bilhete_errado');
  const go = secNow().querySelector('button.goGate');
  if (!go || go.disabled) return fail('entrar_desligado', [text(go), '']);
  if (/invad/i.test(text(go))) return fail('sala_de_invasor', [text(go), '']);
  const label = text(go);
  const left = count(tk);
  go.click();
  await sl(2500);
  const benignRe = new RegExp(benign);
  let ask = [...document.querySelectorAll('.slModal')]
    .filter((m) => vis(m) && !benignRe.test(m.innerText));
  if (gold && ask.length && /BILHETE DOURADO/i.test(ask[ask.length - 1].innerText)) {
    // 17/12: "USAR O BILHETE DOURADO? Ele vale em qualquer portal. Usar agora no Portal azul
    // (1h)? Você ainda tem 2 bilhete(s) do dia deste portal." [Cancelar] [USAR DOURADO]. Com
    // bilhete do dia sobrando, o próprio jogo avisa: com a chave do portal ligada, cancela (a
    // conta acima já devia ter visto); desligada, o dourado segue (chaves isoladas).
    const m = ask[ask.length - 1];
    const left = Number((m.innerText.match(/ainda tem (\\d+) bilhete/i) || [])[1] || 0);
    if (left > 0 && on(portal)) {
      const c = [...m.querySelectorAll('button')].find((b) => /^Cancelar$/i.test(text(b)));
      if (c) c.click();
      return fail('tem_bilhete_comum', red ? [String(left), '0'] : ['0', String(left)]);
    }
    const use = [...m.querySelectorAll('button')]
      .find((b) => /^USAR DOURADO$/i.test(text(b)));
    if (use) {
      use.click();
      await sl(1500);
      ask = [...document.querySelectorAll('.slModal')]
        .filter((m) => vis(m) && !benignRe.test(m.innerText));
    }
  }
  if (ask.length) {
    // Uma confirmação aqui (fora a do dourado pedido) é de invadir ou do dourado sem pedir:
    // nunca é a do bilhete do dia.
    const m = ask[ask.length - 1];
    const back = [...m.querySelectorAll('button')]
      .find((b) => /^(Voltar|Cancelar|N[ãa]o)$/i.test(text(b)));
    if (back) back.click();
    return fail('confirmacao_inesperada', [text(m).slice(0, 120), '']);
  }
  return {ok: true, why: label, detail: [label, String(left), String(bought)]};
}"""

# Prioridade do AUTO (novidade do jogo vista em 13/12, na placa: `button.mnPrio` "Prioridade do
# AUTO: quando há uma pedra rara ligada perto do caçador (cerca de uma tela), ele vai nela antes do
# cristal, na ordem da lista. Sem rara por perto, minera a pedra mais próxima."). Abre
# `.mnPrioList[role=dialog]`: uma linha `.rows .r` por rara (a imagem diz qual: ambar-profundo,
# pedra-rubra, lagrima-lunar), com `.mnSwB[role=switch][aria-checked]` e as setas
# `[aria-label=Subir]`/`[aria-label=Descer]`; a última linha é o cristal (sem chave). Cada clique
# redesenha a lista: as linhas são lidas de novo a cada clique. `order`: os ids ligados, na ordem.
PRIO_JS = """async ({order}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const list = () => [...document.querySelectorAll('.mnPrioList')].find(vis) || null;
  let opened = false;
  if (!list()) {
    const b = document.querySelector('button.mnPrio');
    if (!b) return {ok: false, why: 'sem_prioridade'};
    b.click();
    opened = true;
    for (let i = 0; i < 10 && !list(); i += 1) await sl(200);
    if (!list()) return {ok: false, why: 'sem_lista'};
  }
  const item = (r) => {
    const img = r.querySelector('img');
    return img ? (img.getAttribute('src') || '').split('/').pop().replace(/\\.png.*$/, '') : '';
  };
  const rows = () => [...list().querySelectorAll('.rows .r')]
    .filter((r) => !r.classList.contains('last') && item(r) && r.querySelector('.mnSwB'));
  const on = (r) => r.querySelector('.mnSwB').getAttribute('aria-checked') === 'true';
  const before = rows().map((r) => item(r) + (on(r) ? ':on' : ':off')).join(',');
  let clicks = 0;
  for (let g = 0; g < 8; g += 1) {
    const bad = rows().find((r) => on(r) !== order.includes(item(r)));
    if (!bad) break;
    bad.querySelector('.mnSwB').click();
    clicks += 1;
    await sl(400);
  }
  for (let g = 0; g < 12; g += 1) {
    const rs = rows();
    let moved = false;
    for (let i = 0; i < order.length; i += 1) {
      const idx = rs.findIndex((r) => item(r) === order[i]);
      if (idx > i) {
        const up = rs[idx].querySelector('[aria-label=Subir]');
        if (up && !up.disabled) { up.click(); clicks += 1; await sl(400); moved = true; }
        break;
      }
    }
    if (!moved) break;
  }
  const final = rows().map((r) => item(r) + (on(r) ? ':on' : ':off'));
  const got = final.filter((x) => x.endsWith(':on')).map((x) => x.split(':')[0]);
  const x = list().querySelector('header button[aria-label=Fechar]');
  if (x && (opened || clicks)) x.click();
  return {ok: got.join(',') === order.join(','), why: got.join(',') || 'nenhuma',
    detail: [before, final.join(','), String(clicks)]};
}"""

# Modo do AUTO na Praça: `button.mnSt.peace` ("Pacífico: o AUTO só minera e não bate em ninguém")
# e `button.mnSt.war` ("Hostil: o AUTO larga a pedra e ataca quem aparecer na tela"),
# `aria-pressed`. Dono, 08/12: "vamos jogar sempre no hostil".
STANCE_JS = """async ({war}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const b = document.querySelector(war ? 'button.mnSt.war' : 'button.mnSt.peace');
  if (!b) return {ok: false, why: 'sem_modo'};
  if (b.getAttribute('aria-pressed') !== 'true') { b.click(); await sl(500); }
  return {ok: b.getAttribute('aria-pressed') === 'true', why: war ? 'hostil' : 'pacifico'};
}"""

# Fim do bilhete: o jogo tira o herói da mina e abre `.slModal.mnSum` ("FIM DA MINERAÇÃO | PORTAL
# ... | 5.485 | Pedrinha da Mina | ... | Tudo foi para a sua mochila. | Ir para a oficina |
# FECHAR").
SUMMARY_JS = """async (waitMs) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const t0 = Date.now();
  while (Date.now() - t0 < waitMs) {
    const m = [...document.querySelectorAll('.slModal.mnSum')].find(vis);
    if (m) {
      const tiles = [...m.querySelectorAll('.mnSumTile')]
        .map((t) => (t.innerText || '').replace(/\\n+/g, ' | '));
      const close = [...m.querySelectorAll('button')]
        .find((b) => /^FECHAR$/i.test((b.innerText || '').trim()));
      if (close) { close.click(); await sl(500); }
      return {ok: true, detail: tiles};
    }
    await sl(300);
  }
  return {ok: false, why: 'sem_resumo'};
}"""

CLOSE_PANEL_JS = """async () => {
  const w = document.querySelector('.slWin.slPanel-mining');
  if (w) { const x = w.querySelector('.slWinClose'); if (x) x.click(); }
  return {ok: true};
}"""

# Liga o AUTO (rotina desligada no meio da viagem: o herói segue minerando sozinho).
AUTO_ON_JS = """async () => {
  const b = document.querySelector('button.mnAuto');
  if (!b) return {ok: false, why: 'sem_auto'};
  const on = b.getAttribute('aria-pressed') === 'true'
    || (!b.classList.contains('off') && !/Desligado/.test(b.innerText));
  if (!on) b.click();
  return {ok: true};
}"""

# Bag cheia no vermelho (17/12, dono: "sempre que a bag no portal vermelho encher ... quase encher
# ou chegar próximo de encher, o keeper precisa desprezar as pedrinhas comuns, para caber mais pedra
# rara"; "≤2 livres → deixa 4"). A bag conta pilhas: cada `.mnCell` é uma casa (pedrinha até 300
# por casa; cada rara a sua) e a placa diz "Bag 1/28" (as casas mudam por conta e por portal: 42 no
# azul, 28 no vermelho na mesma conta). Só na Praça a célula vira botão (`.mnCell.tap`, "Clique
# para jogar fora: Pedrinha da Mina"; no azul "nada se perde"); o clique abre "JOGAR FORA" com a
# quantidade (`input.slNumInput`, padrão: tudo) e `.slBtn-danger` "Jogar fora" (visto ao vivo: 10
# de 168 saíram; com 182 + 30 de 3 pilhas, a bag foi de 4/30 para 3/30). Joga fora só a Pedrinha da
# Mina: as menores pilhas que liberam as casas que faltam para ficar com `keep` livres. Raras,
# Cristal Bruto, Coração e as casas `.next` ("Ampliar a bag da praça") nunca.
DISCARD_JS = """async ({below, keep, margin}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const text = (e) => ((e && e.innerText) || '').replace(/\\s+/g, ' ').trim();
  const cls = document.documentElement.classList;
  if (!cls.contains('slInMine') || cls.contains('slMinePve')) {
    return {ok: false, why: 'fora_da_praca'};
  }
  const plate = document.querySelector('button.mnBagB');
  const m = text(plate).match(/(\\d+)\\s*\\/\\s*(\\d+)/);
  if (!m) return {ok: false, why: 'sem_bag'};
  const used = Number(m[1]);
  const total = Number(m[2]);
  const free = total - used;
  const at = used + '/' + total;
  if (free > below) return {ok: true, why: 'folga', detail: ['0', at]};
  let bag = document.querySelector('aside.mnBag');
  const opened = !vis(bag);
  if (opened) {
    plate.click();
    for (let i = 0; i < 10 && !vis(bag); i += 1) {
      await sl(200);
      bag = document.querySelector('aside.mnBag');
    }
    if (!vis(bag)) return {ok: false, why: 'sem_bag_aberta', detail: ['0', at]};
  }
  const close = () => {
    const b = document.querySelector('aside.mnBag');
    const x = b && b.querySelector('header button');
    if (opened && x) x.click();
  };
  const stone = (c) => /pedrinha-da-mina\\.png/.test((c.querySelector('img') || {}).src || '')
    && /Pedrinha da Mina/.test(c.title || '');
  const cells = [...bag.querySelectorAll('.mnGrid .mnCell.tap')].filter(stone);
  const qty = (c) => parseInt(text(c.querySelector('b')).replace(/\\D/g, ''), 10) || 0;
  const piles = cells.map(qty).filter((n) => n > 0).sort((a, b) => a - b);
  const need = Math.max(1, keep - free);
  const piles0 = piles.slice(0, need).reduce((a, n) => a + n, 0);
  if (!piles0) { close(); return {ok: false, why: 'sem_pedrinha', detail: ['0', at]}; }
  // As pedrinhas seguem entrando enquanto a pergunta está aberta: um tanto a mais (`margin`) para a
  // pilha pequena sair inteira (ao vivo, 182 + 30: a casa saiu e 30 vieram de uma pilha cheia).
  const total0 = cells.map(qty).reduce((a, n) => a + n, 0);
  const drop = Math.min(total0, piles0 + margin);
  cells[0].click();
  let ask = null;
  for (let i = 0; i < 10 && !ask; i += 1) {
    await sl(200);
    ask = [...document.querySelectorAll('.slModal')].filter(vis)
      .find((x) => /JOGAR FORA/i.test(x.innerText)) || null;
  }
  if (!ask) { close(); return {ok: false, why: 'sem_pergunta', detail: ['0', at]}; }
  const cancel = () => {
    const c = [...ask.querySelectorAll('button')].find((b) => /^Cancelar$/i.test(text(b)));
    if (c) c.click();
  };
  const input = ask.querySelector('input.slNumInput');
  const item = text(ask.querySelector('.mnDiscard .it b'));
  if (!input || item !== 'Pedrinha da Mina' || Number(input.max) < drop) {
    cancel();
    close();
    const max = input ? input.max : '?';
    return {ok: false, why: 'pergunta_estranha', detail: ['0', at, item + ' max ' + max]};
  }
  const set = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set;
  set.call(input, String(drop));
  input.dispatchEvent(new Event('input', {bubbles: true}));
  input.dispatchEvent(new Event('change', {bubbles: true}));
  await sl(200);
  if (input.value !== String(drop)) {
    cancel();
    close();
    return {ok: false, why: 'quantidade_nao_pegou', detail: ['0', at, input.value]};
  }
  const go = [...ask.querySelectorAll('button.slBtn-danger')]
    .find((b) => /^Jogar fora$/i.test(text(b)));
  if (!go) { cancel(); close(); return {ok: false, why: 'sem_jogar_fora', detail: ['0', at]}; }
  go.click();
  await sl(1200);
  const after = text(plate).match(/(\\d+)\\s*\\/\\s*(\\d+)/);
  close();
  const now = after ? after[1] + '/' + after[2] : '?';
  return {ok: true, why: 'jogou', detail: [String(drop), at, now]};
}"""

# Caído na Praça (PvP). Visto em 08/12 (caiu 2 vezes seguidas para o mesmo caçador, Nv 463, ~1 min
# depois de renascer na mesma sala): `.slPvpDownBox.mnDown` "VOCÊ CAIU | DERRUBADO POR | ... | CAIU
# DA SUA BAG | ..." com `.mnDownRise` (Renascer), `.mnDownSwap` ("Trocar de sala em 29s", desligado
# até poder) e `.mnDownLeave` (Sair da mina). O bilhete corre caído. Com `swap`, espera o "Trocar de
# sala" (até `waitMs`) e troca, para sair de perto de quem derrubou; o jogo não troca com pedra rara
# na bag ("não com pedra rara ou Coração na bag"): sem trocar, renasce na mesma sala.
RISE_JS = """async ({swap, waitMs}) => {
  const sl = (ms) => new Promise((r) => setTimeout(r, ms));
  const vis = (e) => !!e && e.getBoundingClientRect().width > 0;
  const box = () => [...document.querySelectorAll('.mnDown')].find(vis) || null;
  const text = (e) => ((e && e.innerText) || '').replace(/\\n+/g, ' | ').slice(0, 300);
  let b = box();
  if (!b) return {ok: false, why: 'nao_caido'};
  const seen = text(b);
  if (swap) {
    const t0 = Date.now();
    while (Date.now() - t0 < waitMs) {
      b = box();
      if (!b) return {ok: true, why: 'levantou', detail: [seen]};
      const sw = b.querySelector('.mnDownSwap');
      if (sw && !sw.disabled && !sw.classList.contains('slBtn-busy')) {
        sw.click();
        for (let i = 0; i < 12 && box(); i += 1) await sl(500);
        if (!box()) return {ok: true, why: 'trocou_de_sala', detail: [seen]};
        break;
      }
      await sl(500);
    }
  }
  b = box();
  if (!b) return {ok: true, why: 'levantou', detail: [seen]};
  const rise = b.querySelector('.mnDownRise') || [...b.querySelectorAll('button')]
    .find((x) => /^Renascer$/i.test((x.innerText || '').trim()));
  if (!rise) return {ok: false, why: 'sem_renascer', detail: [seen]};
  rise.click();
  await sl(1200);
  return {ok: !box(), why: 'renasceu', detail: [seen]};
}"""


@dataclass(frozen=True, slots=True)
class MineState:
    in_mine: bool = False
    pvp: bool = False
    afk: bool = False
    modals: tuple[str, ...] = ()
    plate: str = ""
    card: str = ""
    down: bool = False


@dataclass(frozen=True, slots=True)
class Step:
    ok: bool
    why: str = ""
    in_mine: bool = True
    phase: str = ""
    card: str = ""
    rares: dict[str, int] = field(default_factory=dict)
    loads: int = 0
    bag: dict[str, int] = field(default_factory=dict)
    log: tuple[str, ...] = ()


class MineUI:
    def __init__(self, page: Page) -> None:
        self._page = page

    async def hook(self, reset: str = "") -> tuple[bool, str]:
        raw = await self._page.evaluate(HOOK_JS, {"reset": reset})
        if not isinstance(raw, dict):
            return False, "resposta_invalida"
        return bool(raw.get("ok")), str(raw.get("why") or "")

    async def state(self) -> MineState:
        raw = await self._page.evaluate(STATE_JS, {"benign": BENIGN_MODALS})
        if not isinstance(raw, dict):
            return MineState()
        return MineState(
            in_mine=bool(raw.get("inMine")),
            pvp=bool(raw.get("pvp")),
            afk=bool(raw.get("afk")),
            modals=tuple(str(m) for m in raw.get("modals") or ()),
            plate=str(raw.get("plate") or ""),
            card=str(raw.get("card") or ""),
            down=bool(raw.get("down")),
        )

    async def step(
        self,
        focus: str,
        load: float,
        speed: float,
        slack: float,
        fill: tuple[str, ...],
        crystal: bool = True,
        near: tuple[str, ...] = (),
    ) -> Step:
        """`focus` vazio: o AUTO do jogo. `crystal` falso: sem cristal nas esperas. `near`: raras
        que só entram no intervalo quando estão a uma tela do herói."""
        arg = {"focus": focus, "load": load, "speed": speed, "slack": slack, "fill": list(fill),
               "crystal": crystal, "near": list(near)}  # fmt: skip
        raw = await self._page.evaluate(STEP_JS, arg)
        if not isinstance(raw, dict):
            return Step(False, "resposta_invalida")
        return Step(
            ok=bool(raw.get("ok")),
            why=str(raw.get("why") or ""),
            in_mine=raw.get("inMine") is not False,
            phase=str(raw.get("phase") or ""),
            card=str(raw.get("card") or ""),
            rares=_counts(raw.get("rares")),
            loads=int(raw.get("loads") or 0),
            bag=_counts(raw.get("bag")),
            log=tuple(str(x) for x in raw.get("log") or ()),
        )

    async def rise(self, swap: bool = True, wait_ms: int = 35_000) -> Result:
        return _result(await self._page.evaluate(RISE_JS, {"swap": swap, "waitMs": wait_ms}))

    async def enter(
        self, portal: str, gold: bool = False, buy: bool = False, commons: tuple[str, ...] = ()
    ) -> Result:
        """`portal`: "red" ou "blue". `gold`: com o bilhete dourado; `buy`: sem nenhum, compra 1
        (até `GOLD_PRICE_MAX` diamantes, com o saldo cobrindo). `commons`: os portais de chave
        ligada, cujo bilhete do dia sobrando segura o dourado. `detail`: [botão, quantos havia,
        diamantes gastos na compra]."""
        arg = {"benign": BENIGN_MODALS, "portal": portal, "gold": gold, "buy": buy,
               "maxPrice": GOLD_PRICE_MAX, "commons": list(commons)}  # fmt: skip
        return _result(await self._page.evaluate(ENTER_JS, arg))

    async def prio(self, order: tuple[str, ...]) -> Result:
        """Põe a Prioridade do AUTO do jogo em `order` (ids das raras ligadas, na ordem)."""
        return _result(await self._page.evaluate(PRIO_JS, {"order": list(order)}))

    async def stance(self, war: bool) -> Result:
        return _result(await self._page.evaluate(STANCE_JS, {"war": war}))

    async def summary(self, wait_ms: int = 8000) -> Result:
        return _result(await self._page.evaluate(SUMMARY_JS, wait_ms))

    async def close_panel(self) -> Result:
        return _result(await self._page.evaluate(CLOSE_PANEL_JS))

    async def discard(self, below: int, keep: int, margin: int = 30) -> Result:
        """No vermelho, com `below` casas livres ou menos, joga fora as pedrinhas que liberam casas
        para ficar com `keep` livres (mais `margin`, as que chegam durante a pergunta). `detail`:
        [quantas, bag antes, bag depois]."""
        arg = {"below": below, "keep": keep, "margin": margin}
        return _result(await self._page.evaluate(DISCARD_JS, arg))

    async def auto_on(self) -> Result:
        return _result(await self._page.evaluate(AUTO_ON_JS))


def _counts(raw: object) -> dict[str, int]:
    if not isinstance(raw, dict):
        return {}
    return {str(k): int(v) for k, v in raw.items() if isinstance(v, (int, float))}
