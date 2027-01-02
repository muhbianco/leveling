"use strict";

// Painel do Leveling Keeper. Sem build: um arquivo, fetch na própria origem.
// Horários chegam em ISO com "Z" e são mostrados no fuso de São Paulo.
// Cada conta Google vê só a própria instância: o servidor escolhe o slot pela sessão.

const TZ = "America/Sao_Paulo";
const STATUS_EVERY_MS = 5000;
const SHOT_EVERY_MS = 30000;
const EVENTS_LIMIT = 100;
const EVENTS_OPEN_KEY = "lk.events.open";

const PHASES = {
  desligado: ["Desligado", "off"],
  abrindo: ["Abrindo o jogo", "busy"],
  entrando: ["Entrando", "busy"],
  jogando: ["Jogo conectado", "ok"],
  reconectando: ["Conexão em dúvida", "warn"],
  manutencao: ["Jogo em manutenção", "warn"],
  precisa_login: ["Precisa de login", "bad"],
  assumido: ["Assumido por outro aparelho", "off"],
  erro: ["Desligado por erro", "bad"],
};

const SOURCES = {
  painel: "cadastrada neste painel",
  servidor: "arquivo de segredos do servidor",
};

const ERRORS = {
  sem_vaga: "Sem vaga: o servidor já roda o máximo de instâncias.",
  sem_chave: "O servidor ainda não tem a chave para guardar senhas. Avise o dono.",
  sem_instancia: "Sua instância não existe mais. Atualize a página.",
  sem_conta_extra: "A 2ª conta é só do dono, depois da instância principal e com uma vaga livre.",
  apague_a_extra_antes:
    "Apague a 2ª conta antes: a instância principal não sai enquanto ela existir.",
  contas_demais: "Limite de contas cadastradas. Remova uma antes de adicionar outra.",
  conta_em_uso:
    "Essa conta já está ativa na outra instância deste servidor: o jogo derrubaria as duas. Troque a conta de lá antes.",
  conta_ativa: "Essa é a conta em uso. Troque para outra antes de remover.",
  conta_do_servidor: "Essa conta vem do arquivo de segredos do servidor e não sai pelo painel.",
  conta_nao_encontrada: "Conta não encontrada. Atualize a página.",
  troca_falhou: "Não deu para limpar o navegador do servidor. Tente trocar de novo.",
  sem_permissao: "Esta conta não pede acesso à instância de outro jogador.",
  proprio_slot: "Essa instância é a sua.",
  slot_nao_encontrado: "Essa instância não está mais no ar. Atualize a página.",
  ja_liberado: "Você já tem acesso a essa instância.",
  pedido_pendente: "Já tem um pedido seu esperando o dono responder.",
  pedido_recusado: "O dono recusou o último pedido. Dá para pedir de novo quando ele expirar.",
  pedidos_demais: "Pedidos demais abertos. Espere alguns expirarem.",
  acessos_demais: "Acessos demais liberados. Revogue algum antes.",
  pedido_nao_encontrado: "Esse pedido expirou ou já foi respondido. Atualize a página.",
  acesso_nao_encontrado: "Esse acesso já acabou. Atualize a página.",
  outra_conta: "Esse pedido é para outra conta Google.",
  prazo_invalido: "Escolha um tempo da lista.",
  motivo_invalido: "Escreva o motivo (de 3 a 200 caracteres).",
  destino_invalido: "Escolha um jogador da lista ou todos.",
};

// Estado do aviso de pedido de acesso (WhatsApp do dono da instância).
const NOTIFY = {
  enviando: "Enviando o pedido…",
  enviado: "Pedido enviado no WhatsApp do dono.",
  falhou: "O WhatsApp falhou. O pedido está no painel do dono; dá para pedir de novo.",
  sem_telefone: "O dono não tem WhatsApp cadastrado. O pedido está no painel dele.",
  sem_whatsapp: "O WhatsApp não está configurado no servidor. O pedido está no painel do dono.",
};

const DURATIONS = {
  "1h": "1 hora",
  "4h": "4 horas",
  "12h": "12 horas",
  sempre: "sempre aberto",
};

const $ = (id) => document.getElementById(id);
let csrf = "";
let current = null;
let slotSwitchSig = "";

// Conta do dono escolhida nesta aba (OWNER_SLOTS, 21/12): `?vaga=N` vai em toda chamada no
// cabeçalho X-Keeper-Slot (o servidor só aceita uma vaga da própria sessão); `?vaga=nova` mostra o
// cadastro da 2ª conta. Sem `vaga`: a instância principal, como sempre.
const VAGA = new URLSearchParams(location.search).get("vaga") || "";
const chosenSlot = /^[1-8]$/.test(VAGA) ? VAGA : "";
const addingExtra = VAGA === "nova";
let lastShot = 0;
let busy = false;
let eventsSig = "";
let accountsSig = "";
let sharedSig = "";
let myAccessSig = "";
let takeoverUntil = 0;
let takeoverTimer = null;
let takeoverDismissed = "";
const BASE_TITLE = document.title;

const timeFmt = new Intl.DateTimeFormat("pt-BR", {
  timeZone: TZ, day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit",
});

const hourFmt = new Intl.DateTimeFormat("pt-BR", { timeZone: TZ, hour: "2-digit", minute: "2-digit" });
function fmtHour(iso) {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : hourFmt.format(d);
}

function fmtTime(iso) {
  const d = new Date(iso);
  return Number.isNaN(d.getTime()) ? "" : timeFmt.format(d);
}

function fmtSeconds(s) {
  if (s === null || s === undefined) return "—";
  if (s < 60) return `há ${Math.round(s)} s`;
  if (s < 3600) return `há ${Math.round(s / 60)} min`;
  return `há ${(s / 3600).toFixed(1)} h`;
}

async function api(path, options = {}) {
  const headers = { ...(options.headers || {}) };
  if (chosenSlot) headers["X-Keeper-Slot"] = chosenSlot;
  if (options.method && options.method !== "GET") {
    headers["X-CSRF-Token"] = csrf;
    if (options.body) headers["Content-Type"] = "application/json";
  }
  const res = await fetch(path, { ...options, headers, credentials: "same-origin", cache: "no-store" });
  if (res.status === 401) {
    window.location.replace("/");
    throw new Error("login");
  }
  return res;
}

function showError(id, message) {
  const el = $(id);
  el.textContent = message || "";
  el.hidden = !message;
}

function renderSetup(s) {
  const full = s.capacity.used >= s.capacity.max;
  const free = s.capacity.max - s.capacity.used;
  $("setup-title").textContent = addingExtra ? "Sua 2ª conta" : "Sua instância";
  $("setup-submit").textContent = addingExtra ? "Criar 2ª conta" : "Criar minha instância";
  let text = `Informe o caçador e a senha do jogo para criar sua instância (${free} de ${s.capacity.max} vagas livres).`;
  if (addingExtra) {
    text =
      `Informe o caçador e a senha da sua 2ª conta do jogo (${free} de ${s.capacity.max} vagas livres). ` +
      "Ela ganha chave, rotinas e tela remota próprias, sem mercado nem cérebro.";
  }
  $("setup-capacity").textContent = full ? `Sem vaga: o servidor já roda ${s.capacity.max} instâncias.` : text;
  for (const el of $("setup-form").elements) el.disabled = full;
}

// Abas das contas do dono (aparecem com 2 contas, ou com a 2ª ainda por criar).
function renderSlotSwitch(s) {
  const own = s.owner_slots || [];
  const active = addingExtra || !s.slot ? null : s.slot.id;
  const sig = JSON.stringify([own, s.can_add_extra, active, addingExtra]);
  if (sig === slotSwitchSig) return;
  slotSwitchSig = sig;
  const nav = $("slot-switch");
  nav.hidden = own.length < 2 && !s.can_add_extra;
  if (nav.hidden) return;
  const tabs = own.map((o, i) => {
    const tab = el("a", `slot-tab${o.id === active ? " active" : ""}`);
    tab.href = o.extra ? `/?vaga=${o.id}` : "/";
    tab.append(el("span", "name", o.name ? `Conta ${i + 1} · ${o.name}` : `Conta ${i + 1}`));
    tab.append(el("span", "state", o.desired_on ? "ligada" : "desligada"));
    if (o.pending) tab.append(el("span", "badge warn", o.pending === 1 ? "1 pedido" : `${o.pending} pedidos`));
    if (o.id === active) tab.setAttribute("aria-current", "page");
    return tab;
  });
  if (s.can_add_extra) {
    const add = el("a", `slot-tab add${addingExtra ? " active" : ""}`, "+ Adicionar 2ª conta");
    add.href = "/?vaga=nova";
    tabs.push(add);
  }
  nav.replaceChildren(...tabs);
}

function renderPanel(s) {
  const [label, tone] = PHASES[s.phase] || [s.phase, "warn"];
  const toggle = $("toggle");
  toggle.setAttribute("aria-pressed", String(s.desired_on));
  toggle.classList.toggle("on", s.desired_on);
  $("toggle-label").textContent = s.desired_on ? "Keeper ligado" : "Keeper desligado";
  const badge = $("phase");
  badge.textContent = label;
  badge.className = `badge ${tone}`;
  $("phase-since").textContent = s.phase_since ? `desde ${fmtTime(s.phase_since)}` : "";
  $("reason").textContent = s.desired_on ? s.reason || "" : s.off_detail || "";
  $("signal").textContent = s.desired_on ? fmtSeconds(s.signal_age) : "—";
  $("reconnects").textContent = String(s.reconnects_24h);
  $("retry").textContent = s.retry_in ? `em ${Math.ceil(s.retry_in)} s` : "—";
  $("viewers").textContent = s.remote_viewers ? `${s.remote_viewers} conectada(s)` : "fechada";
  $("vnc").href = s.vnc_url;
  $("reload").disabled = !s.desired_on;
  $("retry-login").hidden = !(s.login_latched || (s.phase === "precisa_login" && s.has_credentials));
  renderAccounts(s.slot);
}

function el(tag, className, text) {
  const node = document.createElement(tag);
  if (className) node.className = className;
  if (text !== undefined) node.textContent = text;
  return node;
}

function accountButton(label, action, account, extra = "") {
  const btn = el("button", `button small ${extra}`.trim(), label);
  btn.type = "button";
  btn.dataset.action = action;
  btn.dataset.id = account.id;
  btn.dataset.name = account.username;
  return btn;
}

function renderAccounts(slot) {
  // Redesenha só quando muda: o status chega a cada 5 s e não pode roubar foco nem clique.
  const sig = JSON.stringify([slot.accounts, slot.max_accounts]);
  if (sig === accountsSig) return;
  accountsSig = sig;
  const items = slot.accounts.map((a) => {
    const li = el("li", a.active ? "active" : "");
    li.append(el("span", "name", a.username), el("span", "origin", SOURCES[a.source] || a.source));
    const actions = el("span", "row-actions");
    if (a.active) {
      actions.append(el("span", "badge ok", "ativa"));
    } else {
      actions.append(accountButton("Usar esta", "activate", a));
      if (a.source === "painel") actions.append(accountButton("Remover", "remove", a, "danger"));
    }
    li.append(actions);
    return li;
  });
  if (!slot.accounts.some((a) => a.active)) {
    items.unshift(el("li", "empty", "Nenhuma conta ativa: escolha uma ou adicione abaixo."));
  }
  $("accounts").replaceChildren(...items);
  const full = slot.accounts.filter((a) => a.source === "painel").length >= slot.max_accounts;
  $("add-account").querySelector("summary").textContent = full
    ? `Trocar senha (limite de ${slot.max_accounts} contas)`
    : "Adicionar conta ou trocar senha";
}

function render(s) {
  // A vaga da URL não é (mais) desta sessão, ou a 2ª conta não cabe: volta para a principal.
  if ((chosenSlot && !s.slot) || (addingExtra && !s.can_add_extra)) {
    window.location.replace("/");
    return;
  }
  current = s;
  csrf = s.csrf;
  $("who").textContent = s.access && s.access.admin ? `${s.email} · admin` : s.email;
  renderSlotSwitch(s);
  $("delete-slot").textContent = s.slot && s.slot.extra ? "Apagar esta 2ª conta" : "Apagar minha instância";
  const hasSlot = Boolean(s.slot) && !addingExtra;
  $("setup").hidden = hasSlot;
  $("panel").hidden = !hasSlot;
  if (hasSlot) renderPanel(s);
  else renderSetup(s);
  renderShared(s.access);
  renderMyAccess(s.access);
  renderTakeover(s);
}

function personName(name, email) {
  return name || email.split("@")[0];
}

function accessButton(label, action, data, extra = "") {
  const btn = el("button", `button small ${extra}`.trim(), label);
  btn.type = "button";
  btn.dataset.accessAction = action;
  for (const [key, value] of Object.entries(data)) btn.dataset[key] = String(value);
  return btn;
}

// "até 12/11, 14:00" ou "sempre aberto".
function untilText(iso) {
  return iso ? `até ${fmtTime(iso)}` : "sempre aberto";
}

function durationText(key) {
  return DURATIONS[key] || key;
}

// Instâncias dos outros (admin e jogador): pedir, acompanhar o pedido e abrir a tela liberada.
// O jogador só vê o acesso que pediu: o "aberta para todos" não chega para ele.
function renderShared(access) {
  const box = $("shared");
  const list = access && access.shared;
  box.hidden = !list;
  if (!list) return;
  // Redesenha só quando muda: o status chega a cada 5 s e não pode roubar o clique.
  const sig = JSON.stringify(list);
  if (sig === sharedSig) return;
  sharedSig = sig;
  if (!list.length) {
    $("shared-list").replaceChildren(el("li", "empty", "Nenhuma outra instância no ar agora."));
    return;
  }
  $("shared-list").replaceChildren(
    ...list.map((item) => {
      const a = item.access;
      const li = el("li", a.state === "liberado" ? "active" : "");
      const [phase, tone] = PHASES[item.phase] || [item.phase, "warn"];
      const who = personName(item.name, item.email);
      li.append(
        el("span", "name", who),
        el("span", "origin", item.email),
        el("span", `badge ${tone}`, phase),
      );
      const actions = el("span", "row-actions");
      const note = el("p", "hint wide");
      if (a.state === "liberado") {
        const open = el("a", "button small primary", "Abrir tela remota");
        open.href = a.remote_url;
        open.target = "_blank";
        open.rel = "noopener";
        actions.append(open);
        if (a.scope === "voce") actions.append(accessButton("Sair", "leave", { id: a.grant_id }));
        const scope = a.scope === "todos" ? "Aberta para todos" : "Liberada para você";
        note.textContent = `${scope}, ${untilText(a.expires_at)}. Motivo: ${a.reason || "—"}.`;
        if (!item.desired_on) {
          note.textContent += " O keeper dele está desligado: a tela fica vazia até ele ligar.";
        }
      } else if (a.state === "pendente") {
        if (a.notify === "falhou") {
          actions.append(accessButton("Pedir de novo", "request", { slot: item.slot_id, who }));
        }
        actions.append(accessButton("Cancelar", "cancel", { id: a.request_id }));
        note.textContent =
          `${NOTIFY[a.notify] || "Pedido enviado."} Pedido: ${durationText(a.duration)}. ` +
          `Convite vale até ${fmtTime(a.expires_at)}.`;
      } else if (a.state === "recusado") {
        note.textContent = `O dono recusou. Novo pedido a partir de ${fmtTime(a.expires_at)}.`;
      } else {
        actions.append(
          accessButton("Pedir acesso", "request", { slot: item.slot_id, who }, "primary"),
        );
      }
      li.append(actions);
      if (note.textContent) li.append(note);
      return li;
    }),
  );
}

// Formulário único de pedido, fora da lista: o redesenho da lista não apaga o que se digitou.
function openRequestForm(slot, who) {
  const form = $("request-form");
  form.elements.slot.value = slot;
  $("request-title").textContent = `Pedir acesso à instância de ${who}`;
  form.hidden = false;
  form.elements.reason.focus();
}

function closeRequestForm() {
  const form = $("request-form");
  form.reset();
  form.hidden = true;
}

// Pedidos que chegaram para a minha instância, quem tem acesso a ela e o "abrir minha instância".
function renderMyAccess(access) {
  const incoming = (access && access.incoming) || [];
  const granted = (access && access.granted) || [];
  const people = (access && access.people) || [];
  const sig = JSON.stringify([incoming, granted, people]);
  if (sig === myAccessSig) return;
  myAccessSig = sig;
  $("incoming").replaceChildren(
    ...incoming.map((r) => {
      const li = el("li", "pending");
      const who = personName(r.name, r.email);
      li.append(
        el("span", "name", `${who} pede ${durationText(r.duration)}`),
        el("span", "origin", `${r.email} · convite até ${fmtTime(r.expires_at)}`),
      );
      const actions = el("span", "row-actions");
      actions.append(
        accessButton("Aceitar", "approve", { id: r.id }, "primary"),
        accessButton("Recusar", "deny", { id: r.id }, "danger"),
      );
      li.append(actions, el("p", "hint wide", `Motivo: ${r.reason || "—"}`));
      return li;
    }),
  );
  $("granted").replaceChildren(
    ...granted.map((g) => {
      const li = el("li", "active");
      const all = g.audience === "todos";
      const origin = g.origin === "pedido" ? "pedido aceito" : "aberta por você";
      li.append(
        el("span", "name", all ? "Todos os jogadores" : personName(g.name, g.audience)),
        el("span", "origin", `${origin} · ${untilText(g.expires_at)}`),
      );
      const actions = el("span", "row-actions");
      actions.append(accessButton("Fechar", "revoke", { id: g.id, all: all ? "1" : "" }, "danger"));
      li.append(actions, el("p", "hint wide", `Motivo: ${g.reason || "—"}`));
      return li;
    }),
  );
  // Destinos do "abrir": todos + cada jogador admin. Mantém a escolha atual se ela ainda existe.
  const select = $("open-audience");
  const chosen = select.value;
  select.replaceChildren(
    new Option("Todos os jogadores", "*"),
    ...people.map((p) => new Option(`${personName(p.name, p.email)} (${p.email})`, p.email)),
  );
  if ([...select.options].some((o) => o.value === chosen)) select.value = chosen;
}

async function onAccessAction(event) {
  const btn = event.target.closest("button[data-access-action]");
  if (!btn) return;
  const errorId = btn.closest("#shared") ? "shared-error" : "my-access-error";
  showError(errorId, "");
  const { accessAction: action, id, slot, who, all } = btn.dataset;
  const path = `/api/access/requests/${encodeURIComponent(id || "")}`;
  let res;
  if (action === "request") {
    openRequestForm(slot, who);
    return;
  } else if (action === "cancel") {
    res = await send(path, "DELETE");
  } else if (action === "approve") {
    res = await send(`${path}/approve`, "POST");
  } else if (action === "deny") {
    res = await send(`${path}/deny`, "POST");
  } else if (action === "revoke" || action === "leave") {
    const ask = action === "leave"
      ? "Abrir mão do acesso a essa instância?"
      : all
        ? "Fechar a instância para todos? Quem estiver na tela remota cai na hora."
        : "Fechar esse acesso? A tela remota de quem recebeu cai na hora.";
    if (!window.confirm(ask)) return;
    res = await send(`/api/access/grants/${encodeURIComponent(id)}`, "DELETE");
  } else {
    return;
  }
  await afterAccess(res, errorId);
}

async function afterAccess(res, errorId) {
  if (!res) return false;
  if (!res.ok) {
    const invalid = "Confira o tempo e o motivo (de 3 a 200 caracteres).";
    showError(errorId, await errorFrom(res, "Não foi possível. Tente de novo.", invalid));
    await refreshStatus();
    return false;
  }
  render(await res.json());
  return true;
}

function bindAccessForms() {
  const request = $("request-form");
  request.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("shared-error", "");
    const data = new FormData(request);
    const res = await send("/api/access/requests", "POST", {
      slot: Number(data.get("slot")),
      duration: String(data.get("duration")),
      reason: String(data.get("reason") || ""),
    });
    if (await afterAccess(res, "shared-error")) closeRequestForm();
  });
  $("request-cancel").addEventListener("click", closeRequestForm);

  const open = $("open-form");
  open.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError("my-access-error", "");
    const data = new FormData(open);
    const audience = String(data.get("audience"));
    const duration = String(data.get("duration"));
    if (
      audience === "*" &&
      duration === "sempre" &&
      !window.confirm("Abrir para todos os jogadores, sem prazo? Fica aberta até você fechar.")
    ) {
      return;
    }
    const res = await send("/api/access/grants", "POST", {
      audience,
      duration,
      reason: String(data.get("reason") || ""),
    });
    if (await afterAccess(res, "my-access-error")) {
      open.elements.reason.value = "";
      $("open-box").open = false;
    }
  });
}

// O dono assumiu o jogo em outro aparelho e o keeper saiu. Por 5 min o painel oferece o "keeper
// assume"; sem resposta, nada acontece (o keeper nunca volta sozinho). A contagem é local, a partir
// do takeover.left do último status; o título da aba avisa mesmo em segundo plano.
function renderTakeover(s) {
  const modal = $("takeover-modal");
  const offer = s.slot ? s.takeover : null;
  const open = Boolean(offer) && offer.expires_at !== takeoverDismissed;
  const wasOpen = !modal.hidden;
  if (open) {
    takeoverUntil = Date.now() + offer.left * 1000;
    if (!takeoverTimer) takeoverTimer = setInterval(updateTakeoverCountdown, 500);
    updateTakeoverCountdown();
  } else {
    takeoverUntil = 0;
    if (takeoverTimer) clearInterval(takeoverTimer);
    takeoverTimer = null;
    document.title = BASE_TITLE;
  }
  modal.hidden = !open;
  if (open && !wasOpen) $("takeover-dismiss").focus();
}

function updateTakeoverCountdown() {
  const left = Math.max(0, Math.ceil((takeoverUntil - Date.now()) / 1000));
  const text = `${Math.floor(left / 60)}:${String(left % 60).padStart(2, "0")}`;
  $("takeover-count").textContent = text;
  if (left <= 0) {
    $("takeover-modal").hidden = true;
    document.title = BASE_TITLE;
    return;
  }
  document.title = `(${text}) Você assumiu o jogo`;
}

async function takeoverAction(path) {
  const res = await send(path, "POST");
  if (res && res.ok) {
    render(await res.json());
  } else {
    await refreshStatus();
  }
  await refreshEvents();
}

async function refreshStatus() {
  try {
    const res = await api("/api/status");
    if (res.ok) render(await res.json());
  } catch (err) {
    // Rede caiu ou sessão expirou: o próximo ciclo tenta de novo.
  }
}

async function refreshEvents() {
  if (!current || !current.slot) return;
  try {
    const res = await api(`/api/events?limit=${EVENTS_LIMIT}`);
    if (!res.ok) return;
    const { events } = await res.json();
    // Só redesenha quando muda: não mexe na rolagem de quem está lendo o log.
    const sig = events.map((e) => `${e.at}|${e.kind}|${e.message}`).join("\n");
    if (sig === eventsSig) return;
    eventsSig = sig;
    const last = events[0];
    $("events-last").textContent = last ? `${fmtTime(last.at)} · ${last.message}` : "";
    const list = $("events");
    list.replaceChildren(
      ...events.map((e) => {
        const li = document.createElement("li");
        li.className = `ev ${e.kind}`;
        const when = document.createElement("time");
        when.dateTime = e.at;
        when.textContent = fmtTime(e.at);
        const text = document.createElement("span");
        text.textContent = e.message;
        li.append(when, text);
        return li;
      }),
    );
  } catch (err) {
    // idem
  }
}

const MARKET_STATES = {
  parado: ["Parado", "off"],
  esperando: ["Esperando", "busy"],
  lendo: ["Lendo", "busy"],
  sombra: ["Sombra", "ok"],
  ativo: ["Ativo", "ok"],
  rodando: ["Rodando", "ok"],
  "sem chaves": ["Sem chaves", "off"],
  "caçando": ["Caçando", "ok"],
  erro: ["Erro", "bad"],
};

function setToggle(id, on) {
  const btn = $(id);
  btn.setAttribute("aria-pressed", String(on));
  btn.classList.toggle("on", on);
}

// Moeda do lucro (02/12): a bolinha corre para o lado que lucra e a seta aponta para ele.
function setProfitSide(gold) {
  const btn = $("routine-gold");
  btn.classList.toggle("gold", gold);
  btn.classList.toggle("crystal", !gold);
  btn.setAttribute(
    "aria-label",
    gold ? "Lucro em ouro. Tocar para lucrar em diamante" : "Lucro em diamante. Tocar para lucrar em ouro",
  );
  btn.title = gold
    ? "A recompra traz o mesmo diamante que vendeu, e a sobra de cada volta fica em ouro"
    : "A recompra traz o mesmo diamante que vendeu. A sobra de cada volta fica em ouro e vira " +
      "diamante depois, em compras pequenas à parte";
}

// Lucro real do câmbio (25/12): o que as ordens do robô trouxeram menos o que levaram, nas duas
// moedas. O número antigo só somava o ouro das voltas, já na venda, e não mostrava o diamante.
const signed = (n, text) => `${n < 0 ? "−" : "+"}${text}`;
const tenths = (n) => Math.round(Math.abs(n) / 1e5) / 10; // milhões, com uma casa
const millions = (n) => `${tenths(n).toLocaleString("pt-BR")} mi de ouro`;
const dayMonth = (s) =>
  new Date(s * 1000).toLocaleDateString("pt-BR", { timeZone: TZ, day: "2-digit", month: "2-digit" });

function profitLines(result) {
  if (!result || !result.since) return ["nenhuma ordem encheu ainda"];
  const lines = result.periods.map((p) => {
    const when = p.days === null ? `desde ${dayMonth(result.since)}` : p.days === 1 ? "24 h" : `${p.days} dias`;
    const worth = p.worth === null ? "" : ` ≈ ${signed(p.worth, fmtInt(Math.abs(p.worth)))} 💎`;
    return `${when}: ${signed(p.diamonds, fmtInt(Math.abs(p.diamonds)))} 💎 e ${signed(tenths(p.gold) ? p.gold : 0, millions(p.gold))}${worth}`;
  });
  if (result.price) lines.push(`com o 💎 a ${fmtInt(result.price)}, o meio do câmbio na última olhada`);
  return lines;
}

function transitLines(result, gold) {
  if (!result) return ["—"];
  const lines = [];
  const { diamonds, gold: paid } = result.waiting;
  const buying = result.buying;
  if (diamonds) lines.push(`${fmtInt(diamonds)} 💎 vendidos por ${millions(paid)}, esperando a recompra`);
  if (result.selling) lines.push(`${fmtInt(result.selling)} 💎 anunciados para venda`);
  if (buying.diamonds) lines.push(`${fmtInt(buying.diamonds)} 💎 em compras novas abertas, por ${millions(buying.gold)}`);
  // Só em Diamante: em Ouro o lucro já está no ouro da conta. As chaves não guardam este ouro.
  if (!gold && tenths(result.credit)) {
    lines.push(`${millions(result.credit)} de lucro das voltas que ainda não virou 💎 (as chaves usam o ouro primeiro)`);
  }
  return lines.length ? lines : ["nada"];
}

const asLines = (lines) => lines.map((text) => el("span", "line", text));

// Pausas do mercado (25/12): quanto foi a espera do timer e quanto foi outra coisa.
function fmtSpan(s) {
  const min = Math.round(s / 60);
  if (min < 1) return "menos de 1 min";
  const h = Math.floor(min / 60);
  return [h ? `${fmtInt(h)} h` : "", min % 60 ? `${min % 60} min` : ""].filter(Boolean).join(" ");
}
const causesText = (causes) => causes.map(([why, s]) => `${why} (${fmtSpan(s)})`).join(" · ");

function pauseRow(pause, now) {
  const li = el("li", now ? "pending" : "", "");
  const [from, to] = [fmtWhen(pause.start * 1000), hourFmt.format(new Date(pause.end * 1000))];
  li.append(
    el("span", "name", now ? `Desde ${from}, ${fmtSpan(pause.seconds)} até agora` : `${from} a ${to}, ${fmtSpan(pause.seconds)}`),
    el("span", "origin", causesText(pause.causes)),
  );
  return li;
}

function renderPauses(pauses) {
  const { count, seconds, days, since, causes, last } = pauses || { count: 0, last: [] };
  const fresh = since && Date.now() / 1000 - since < days * 86400;
  $("market-pauses-sum").textContent = count
    ? `Pausas que terminaram ${fresh ? `desde ${dayMonth(since)}` : `nos últimos ${days} dias`}: ` +
      `${fmtInt(count)}, ${fmtSpan(seconds)} no total. ${causesText(causes)}.`
    : "Quanto tempo o mercado ficou sem olhar os preços e por quê. A espera do timer (2, 4, 8, até 15 min) é normal.";
  const rows = last.map((p) => pauseRow(p, false));
  if (pauses && pauses.now) rows.unshift(pauseRow(pauses.now, true));
  if (!rows.length) rows.push(el("li", "empty", "Nenhuma registrada ainda."));
  $("market-pauses").replaceChildren(...rows);
}

// Chaves e pedras (20/12): o resumo da última olhada (preços do histórico, teto e piso, pedidos e
// o ouro das chaves), e as notas do plano.
function materialsText(info, notes) {
  const n = notes || [];
  if (!info || !Object.keys(info).length) return n.length ? n.join(" · ") : "—";
  const parts = [];
  if (info.stone_ref) {
    const day = info.stone_day ? ` em 72 h e ${fmtInt(info.stone_day)} no dia` : "";
    const cap = info.stone_cap ? ` a ${fmtInt(info.stone_cap)}` : "";
    parts.push(`Pedra vendida a ${fmtInt(info.stone_ref)}${day} (anúncio de ${fmtInt(info.stone_floor || 0)}${cap})`);
  }
  // A guarda das pedras (21/12): cresce 30% de cada entrada e não vai à venda.
  if (info.stones !== null && info.stones !== undefined) {
    const hasGuard = info.stones_guard !== null && info.stones_guard !== undefined;
    const guard = hasGuard ? `, ${fmtInt(info.stones_guard)} na guarda` : "";
    const listed = fmtInt(info.stones_listed || 0);
    parts.push(`${fmtInt(info.stones)} pedras na bolsa${guard}, ${listed} à venda`);
  }
  if (info.key_ceiling) {
    const ref = info.key_ref ? `chave vendida a ${fmtInt(info.key_ref)}, ` : "";
    parts.push(`${ref}pedido a ${fmtInt(info.key_request || 0)}, na vitrine até ${fmtInt(info.key_ceiling)}`);
    // Os pedidos dos outros não mudam o nosso preço; mostram quem está na frente.
    const rival = Math.max(0, ...Object.values(info.key_rivals || {}));
    if (rival) parts.push(`maior pedido de outro jogador ${fmtInt(rival)}`);
  }
  if (info.keys !== null && info.keys !== undefined) {
    parts.push(`${fmtInt(info.keys)} chaves + ${fmtInt(info.keys_coming || 0)} pedidas de ${fmtInt(info.key_target)}`);
  }
  if (info.hold_gold) parts.push(`${fmtInt(info.hold_gold)} de ouro guardado para as chaves`);
  return parts.join(" · ") || n.join(" · ") || "—";
}

const ROUTINE_SWITCHES = [
  "routine-market",
  "routine-materials",
  "routine-dungeons",
  "routine-mine",
  "routine-mine-blue",
  "routine-mine-gold",
  "routine-cards",
  "routine-throne",
  "routine-brain",
  "routine-brain-auto",
];

// Keeper desligado = rotinas desligadas (02/12). Ligada por engano ainda dá para desligar.
function lockRoutines(keeperOn) {
  for (const id of ROUTINE_SWITCHES) {
    const btn = $(id);
    btn.disabled = !keeperOn && !btn.classList.contains("on");
  }
  $("routines-off").hidden = keeperOn;
}

// A mina no meio de um bilhete (19/12, dono: "O keeper nunca sai de uma mineração. Se a flag for
// desligada durante a mineração. Exigir confirmação no keeper e avisar que vai perder x tempo de
// mineração"): o texto da confirmação, com o portal e os minutos que se perdem. `lastMine` é o
// último estado da mina (fora do `current`, que o status troca inteiro).
let lastMine = null;
function mineLeaveText(portal, minutes, what) {
  const where = portal ? ` no portal ${portal}` : "";
  const lost = minutes ? `${fmtInt(minutes)} min de mineração` : "o resto do bilhete";
  return `O herói está minerando${where}. ${what} tira o herói da mina e perde ${lost}. Continuar?`;
}
function mineLive() {
  const n = lastMine;
  if (!n || !n.ticket_flag) return null;
  const left = n.ticket_left_s;
  const minutes = left === null || left === undefined ? null : Math.ceil(left / 60);
  return { flag: n.ticket_flag, portal: PORTAL_NAMES[n.portal] || "", minutes };
}

// O erro de uma chave aparece logo abaixo dela e entra na tela (20/12, dono: "não houve feedback
// nenhum. o erro fica escondido no console"): no fim da lista, longe da chave, ficava fora da tela.
const ROUTINE_ANCHORS = {
  market: "routine-market",
  materials: "routine-materials",
  dungeons: "dungeon-turn",
  mine: "routine-mine",
  mine_blue: "routine-mine-blue",
  mine_hostile: "mine-hostile",
  mine_boss: "mine-boss",
  mine_gold: "routine-mine-gold",
  mine_gold_count: "mine-gold-count",
  mine_gold_portal: "mine-gold-count",
  mine_hour: "mine-hour",
  mine_prio: "mine-prio",
  cards: "routine-cards",
  cards_target: "cards-target",
  throne: "routine-throne",
  throne_trick: "throne-trick",
  throne_talent: "throne-talent",
  hunt_talent: "throne-hunt-talent",
  status_slot: "throne-status",
  light_draw: "light-draw",
  throne_now: "throne-fight",
  gold_profit: "routine-gold",
  brain: "routine-brain",
  brain_auto: "routine-brain-auto",
};

function showRoutineError(key, message) {
  const el = $("routines-error");
  const target = ROUTINE_ANCHORS[key] ? $(ROUTINE_ANCHORS[key]) : null;
  // Os seletores ficam dentro de um rótulo (ou da lista de minérios): o erro vem depois dele.
  const anchor = target ? target.closest(".actions > *") : null;
  if (anchor && el.previousElementSibling !== anchor) anchor.after(el);
  showError("routines-error", message);
  if (message) el.scrollIntoView({ block: "nearest", behavior: "smooth" });
}

async function setRoutine(key, on, confirmLeave = false) {
  showError("routines-error", "");
  const live = mineLive();
  if (on === false && !confirmLeave && live && live.flag === key) {
    if (!window.confirm(mineLeaveText(live.portal, live.minutes, "Desligar agora"))) return;
    confirmLeave = true;
  }
  const body = { [key]: on };
  if (confirmLeave) body.confirm_leave = true;
  const res = await send("/api/routines", "POST", body);
  if (!res) return;
  if (res.status === 409) {
    let body = {};
    try {
      body = await res.json();
    } catch {
      body = {};
    }
    if (body.detail === "mina_em_andamento") {
      // O painel ainda não sabia do bilhete: o servidor diz o tempo.
      if (window.confirm(mineLeaveText(body.portal, body.minutes, "Desligar agora"))) {
        await setRoutine(key, on, true);
      }
      return;
    }
    if (body.detail === "cartas_ocupado") {
      // Cartas (20/12, dono: "não funciona se o heroi estiver fazendo masmorra ou mina").
      showRoutineError(key, `As cartas não começaram: ${body.reason || "o herói está ocupado"}.`);
    } else if (body.detail === "keeper_desligado") {
      // Desligou o keeper, tudo desligou junto (02/12): rotina só liga com ele ligado.
      showRoutineError(key, "Ligue o keeper primeiro: com ele desligado as rotinas ficam desligadas.");
    } else if (body.detail === "masmorra_em_uso") {
      // Só uma instância faz masmorra por vez: a que ligou primeiro tem a vez.
      const instance = body.instance || null;
      showRoutineError(
        key,
        instance
          ? `Não ligou: a masmorra está ligada na instância ${instance}. Só uma por vez: espere ela desligar.`
          : "Não ligou: a masmorra está ligada em outra instância. Só uma por vez.",
      );
    } else {
      showRoutineError(key, "Não foi possível mudar a rotina. Tente de novo.");
    }
    marketSig = "";
    await refreshMarket();
    return;
  }
  if (!res.ok) {
    showRoutineError(key, "Não foi possível mudar a rotina. Tente de novo.");
    return;
  }
  marketSig = "";
  await refreshMarket();
}

// Desenho econômico (02/01): o que a página está fazendo agora, logo abaixo da chave.
function renderLightDraw(d) {
  const el = $("light-draw-now");
  const rates = d && d.rates;
  const num = (n) => n.toLocaleString("pt-BR", { maximumFractionDigits: 1 });
  const text = {
    economico: rates
      ? `Agora: ${num(rates.steps)} quadros calculados e ${num(rates.images)} imagens por segundo`
      : "Começando a desenhar menos…",
    normal: "Tela remota aberta: desenho normal",
    espera: "Espera o jogo entrar",
    recusado: "O jogo não aceitou: desenho normal",
  }[d && d.state];
  el.textContent = text || "";
  el.hidden = !text;
}
function renderDungeons(d) {
  const [label, tone] = MARKET_STATES[d.state] || [d.state, "off"];
  const badge = $("dungeon-state");
  badge.textContent = label;
  badge.className = `badge ${tone}`;
  const back = d.return_to ? ` · volta para a ${d.return_to}` : "";
  // Sem motivo do servidor (a rotina nunca rodou nesta sessão): o estado da chave.
  const off = !(current && current.routines && current.routines.dungeons);
  $("dungeon-reason").textContent = `${d.reason || (off ? "chave Masmorras desligada" : "")}${back}`;
  $("dungeon-now").textContent = d.active && d.current ? `${d.current} · ${d.hud || ""}` : "—";
  const keys = Object.entries(d.keys || {}).map(([k, v]) => `${k} ${fmtInt(v)}`);
  // As que ficam na bolsa (20/12): Dimensional trancada ou acima do nível do herói.
  const kept = Object.entries(d.kept || {}).map(([k, v]) => `${k} ${fmtInt(v)}`);
  const keysText = keys.length ? keys.join(" · ") : "—";
  $("dungeon-keys").textContent = kept.length ? `${keysText} (ficam: ${kept.join(" · ")})` : keysText;
  const done = Object.entries(d.done || {}).map(([k, v]) => `${k} ${fmtInt(v)}`);
  $("dungeon-done").textContent = done.length ? done.join(" · ") : "nenhuma";
  $("dungeon-extra").textContent = `${fmtInt(d.portals || 0)} · ${fmtInt(d.stones || 0)} pedras`;
}
// Cartas (20/12, dono: "precisa ter uma caixa pra selecionar qual das sombras/cartas upar.
// mostrar quantas tentativas ja tem cada selecao"): a caixa lista as sombras da última olhada,
// com as tentativas do keeper; vazio = a de ATK mais perto de subir.
const triesText = (n) => `${fmtInt(n)} ${n === 1 ? "tentativa" : "tentativas"}`;
// A garantia do jogo é da passagem (Épico → Lendário vale para todas as épicas): "tentativa 5 de 10".
const tryText = (s) =>
  s.next_try ? (s.next_try >= s.of ? "a próxima é garantida" : `tentativa ${s.next_try} de ${s.of}`) : "garantia não lida";
function renderCards(c, flags) {
  const choice = (flags && flags.cards_target) || "";
  const shadows = (c && c.shadows) || [];
  const sel = $("cards-target");
  const options = [["", "a de ATK mais perto de subir", false]];
  for (const s of shadows) {
    if (s.rank < 0) options.push([s.species, `${s.species} · sem carta`, true]);
    else if (!s.passage) options.push([s.species, `${s.species} · ${s.rank_name} ${s.attr} (no topo)`, true]);
    else options.push([s.species, `${s.species} · ${s.rank_name} ${s.attr} · ${tryText(s)}`, false]);
  }
  if (choice && !options.some(([v]) => v === choice)) options.push([choice, choice, false]);
  const sig = JSON.stringify([options, choice]);
  if (sel.dataset.sig !== sig && document.activeElement !== sel) {
    sel.textContent = "";
    for (const [value, label, disabled] of options) {
      const opt = el("option", "", label);
      opt.value = value;
      opt.disabled = disabled && value !== choice;
      sel.append(opt);
    }
    sel.value = choice;
    sel.dataset.sig = sig;
  }
  const badge = $("cards-state");
  const list = $("cards-list");
  list.textContent = "";
  if (!c) {
    badge.textContent = "—";
    badge.className = "badge off";
    $("cards-reason").textContent = "";
    return;
  }
  const [label, tone] = MARKET_STATES[c.state] || [c.state, "off"];
  badge.textContent = label;
  badge.className = `badge ${tone}`;
  const off = !(flags && flags.cards);
  // Desligada sozinha no fim (20/12): o motivo do fim fica na linha.
  $("cards-reason").textContent = c.reason || (off ? c.ended || "chave Subir cartas desligada" : "");
  for (const s of shadows) {
    const picked = s.species === (c.target || "");
    const li = el("li", `tk ck-r${s.rank}${picked ? " live" : ""}${s.rank < 0 ? " off" : ""}`);
    const card = s.rank < 0 ? "sem carta" : `${s.rank_name} ${s.attr}`;
    const keeper = `keeper: ${triesText(s.tries)}, ${fmtInt(s.ups)} subiu`;
    const all = s.tries_all > s.tries ? ` (em todas as raridades: ${triesText(s.tries_all)})` : "";
    const note = s.passage ? `${s.passage}: ${tryText(s)} · ${keeper}${all}` : "";
    li.append(
      el("span", "tk-name", s.species),
      el("span", "tk-count", card),
      el("span", "tk-game", s.atk ? `ATK ${fmtInt(s.atk)}` : ""),
      el("span", "tk-note", note),
    );
    list.append(li);
  }
  $("cards-target-now").textContent = c.target ? `${c.target}${c.need ? ` · ${c.need}` : ""}` : "—";
  $("cards-next").textContent = !off && c.next_at ? c.next_at : "—";
  $("cards-done").textContent = `${fmtInt(c.fusions || 0)} (${fmtInt(c.ups || 0)} subiram)`;
  $("cards-last").textContent = c.last || "—";
}
// Trono da Tormenta (01/01): a luta do dia, as mecânicas dela e a peça que não voltou.
const THRONE_BUILDS = [
  ["throne-talent", "throne_talent", "árvore"],
  ["throne-hunt-talent", "hunt_talent", "árvore"],
  ["throne-status", "status_slot", "Status"],
];
function setThroneBuilds(routines) {
  for (const [id, key, noun] of THRONE_BUILDS) {
    const sel = $(id);
    if (!sel.options.length) {
      for (const n of [1, 2]) sel.append(new Option(`${noun} ${n}`, String(n)));
      sel.append(new Option("não trocar", "0"));
    }
    if (document.activeElement !== sel) sel.value = String(routines[key] ?? 0);
  }
}
function renderThrone(t, flags) {
  const badge = $("throne-state");
  const list = $("throne-mecs");
  list.textContent = "";
  $("throne-fight").disabled = !t || !!t.now_refusal;
  $("throne-fight").title = (t && t.now_refusal) || "Sai para a luta do dia já";
  if (!t) {
    badge.textContent = "—";
    badge.className = "badge off";
    $("throne-reason").textContent = "";
    return;
  }
  const [label, tone] = MARKET_STATES[t.state] || [t.state, "off"];
  badge.textContent = label;
  badge.className = `badge ${tone}`;
  const back = t.return_to ? ` · volta para a ${t.return_to}` : "";
  const off = !(flags && flags.throne);
  $("throne-reason").textContent = `${t.reason || (off ? "chave Trono da Tormenta desligada" : "")}${back}`;
  const missing = (t.missing || []).join(", ");
  $("throne-missing").textContent = missing ? `Falta vestir: ${missing}. Está na bolsa; o keeper tenta de novo.` : "";
  // No meio da luta elas estão fora de propósito.
  $("throne-missing").hidden = !missing || t.active;
  for (const m of t.active ? t.mecs || [] : []) {
    const li = el("li", `tk${m.ok ? "" : " off"}`);
    li.append(el("span", "tk-name", m.name), el("span", "tk-count", m.perf ? "perfeita" : m.ok ? "certa" : "errada"));
    list.append(li);
  }
  const next = t.next || {};
  $("throne-next").textContent = next.boss ? `${next.boss} · ${next.stage} · ${next.when}` : "—";
  renderThroneRoad(t.road || {});
  $("throne-today").textContent = t.today || "—";
  const life = t.max_hp ? ` · ${fmtInt(Math.round((t.hp / t.max_hp) * 100))}% da vida` : "";
  $("throne-now").textContent = t.active ? `${t.boss || "—"}${t.stage ? ` · ${t.stage}` : ""}${life}` : "—";
  const last = t.last || {};
  const when = last.at ? new Date(last.at).toLocaleDateString("pt-BR", { day: "2-digit", month: "2-digit" }) : "";
  $("throne-last").textContent = last.at
    ? `${when}: ${last.won ? "venceu" : "perdeu"} ${last.boss}${last.stage ? ` (${last.stage})` : ""} · ${last.summary}`
    : "—";
}
// Cada chefe do Trono: o Desafio da vez e quantos dos 50 já foram, como na tela do jogo.
function renderThroneRoad(road) {
  const list = $("throne-road");
  list.textContent = "";
  const bosses = road.bosses || [];
  const at = road.at ? new Date(road.at).toLocaleString("pt-BR", { day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "";
  $("throne-road-title").textContent = at ? `Progresso por chefe · lido ${at}` : "Progresso por chefe: aparece quando o keeper olhar a tela do Trono";
  bosses.forEach((b, i) => {
    const li = el("li", `tk tk-gold${b.dark ? " off" : ""}`);
    li.append(el("span", "tk-name", b.dark && !/[a-z]/i.test(b.name) ? `${i + 1}º chefe` : b.name));
    li.append(el("span", "tk-game", b.stage));
    li.append(el("span", "tk-count", b.total ? `${fmtInt(b.won)} de ${fmtInt(b.total)}` : ""));
    if (b.total) {
      const bar = el("span", "road-bar");
      const fill = el("i", "");
      fill.style.width = `${Math.min(100, (b.won / b.total) * 100)}%`;
      bar.append(fill);
      li.append(bar);
    }
    list.append(li);
  });
}
async function throneNow() {
  showError("routines-error", "");
  const res = await send("/api/throne/now", "POST");
  if (!res) return;
  if (!res.ok) {
    let body = {};
    try {
      body = await res.json();
    } catch {
      body = {};
    }
    if (body.detail === "trono_agora_recusado" && body.reason) {
      showRoutineError("throne_now", `Não deu para lutar agora: ${body.reason}.`);
    } else if (body.detail === "keeper_desligado") {
      showRoutineError("throne_now", "Ligue o keeper primeiro: com ele desligado não há luta.");
    } else {
      showRoutineError("throne_now", "Não foi possível pedir a luta agora. Tente de novo.");
    }
  }
  marketSig = "";
  await refreshMarket();
}
// Mina (08/12): a hora da viagem (0 a 23, Brasília) e o que a rotina está fazendo.
const RARE_NAMES = { "pedra-rubra": "rubra", "lagrima-lunar": "lunar", "ambar-profundo": "âmbar" };
const PORTAL_NAMES = { red: "vermelho", blue: "azul", gold: "dourado" };
// Prioridade dos minérios (13/12, dono: "fazer as toogles seguir prioridade por ordem"): os
// ligados numerados, na ordem, com as setas; os desligados embaixo. Ligar põe no fim da lista.
const ORES = ["rubra", "lunar", "ambar", "cristal"];
const ORE_LABELS = { rubra: "Rubra", lunar: "Lunar", ambar: "Âmbar", cristal: "Cristal bruto" };
const minePrio = () => {
  const prio = current && current.routines && current.routines.mine_prio;
  return prio && prio.length ? prio : ORES;
};
function renderMinePrio() {
  const list = $("mine-prio");
  const prio = minePrio();
  const sig = prio.join(",");
  if (list.dataset.sig === sig) return;
  list.dataset.sig = sig;
  list.textContent = "";
  const rows = [...prio, ...ORES.filter((o) => !prio.includes(o))];
  rows.forEach((ore, i) => {
    const on = i < prio.length;
    const li = document.createElement("li");
    li.className = "ore-row";
    const n = document.createElement("span");
    n.className = "ore-n";
    n.textContent = on ? `${i + 1}` : "";
    const sw = document.createElement("button");
    sw.type = "button";
    sw.className = `toggle ore${on ? " on" : ""}`;
    sw.dataset.ore = ore;
    sw.dataset.act = "toggle";
    sw.setAttribute("aria-pressed", String(on));
    sw.innerHTML = '<span class="knob"></span><span class="label"></span>';
    sw.querySelector(".label").textContent = ORE_LABELS[ore];
    li.append(n, sw);
    for (const [act, text, label, off] of [
      ["up", "↑", "Subir", !on || i === 0],
      ["down", "↓", "Descer", !on || i === prio.length - 1],
    ]) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "ore-move";
      b.dataset.ore = ore;
      b.dataset.act = act;
      b.textContent = text;
      b.disabled = off;
      b.setAttribute("aria-label", `${label} ${ORE_LABELS[ore]}`);
      li.append(b);
    }
    list.append(li);
  });
}
function changeMinePrio(ore, act) {
  const prio = [...minePrio()];
  const i = prio.indexOf(ore);
  let next = prio;
  if (act === "toggle") next = i < 0 ? [...prio, ore] : prio.filter((o) => o !== ore);
  else if (act === "up" && i > 0) [next[i - 1], next[i]] = [next[i], next[i - 1]];
  else if (act === "down" && i >= 0 && i < prio.length - 1) [next[i], next[i + 1]] = [next[i + 1], next[i]];
  else return;
  if (!next.length) {
    showRoutineError("mine_prio", "Deixe pelo menos um minério ligado.");
    return;
  }
  setRoutine("mine_prio", next);
}
// Bilhete dourado (17/12): quantos por dia (1 a 10) e em qual portal. Escolha, não rotina: vale
// com o keeper desligado também.
function setMineGold(routines) {
  const count = $("mine-gold-count");
  if (!count.options.length) {
    for (let n = 1; n <= 10; n += 1) count.append(new Option(String(n), String(n)));
  }
  if (document.activeElement !== count) count.value = String(routines.mine_gold_count ?? 1);
  const portal = $("mine-gold-portal");
  if (document.activeElement !== portal) portal.value = routines.mine_gold_portal || "blue";
}
// "Minerar agora" (dono, 14/12): a última opção da hora. Não é hora: pede a viagem já e o
// seletor volta para a hora marcada.
const MINE_NOW = "now";
function setMineHour(hour) {
  const sel = $("mine-hour");
  if (!sel.options.length) {
    for (let h = 0; h < 24; h += 1) {
      sel.append(new Option(`${String(h).padStart(2, "0")}:00`, String(h)));
    }
    sel.append(new Option("Minerar agora", MINE_NOW));
  }
  if (document.activeElement !== sel) sel.value = String(hour ?? 4);
}
async function mineNow() {
  showError("routines-error", "");
  const res = await send("/api/mine/now", "POST");
  if (!res) return;
  if (!res.ok) {
    let body = {};
    try {
      body = await res.json();
    } catch {
      body = {};
    }
    if (body.detail === "mina_agora_recusada" && body.reason) {
      showRoutineError("mine_hour", `Não deu para minerar agora: ${body.reason}.`);
    } else if (body.detail === "keeper_desligado") {
      showRoutineError("mine_hour", "Ligue o keeper primeiro: com ele desligado a mina não sai.");
    } else {
      showRoutineError("mine_hour", "Não foi possível pedir a mina agora. Tente de novo.");
    }
  }
  marketSig = "";
  await refreshMarket();
}
const rareText = (rares) =>
  Object.entries(rares || {})
    .map(([k, v]) => `${fmtInt(v)} ${RARE_NAMES[k] || k}`)
    .join(" · ") || "nenhuma rara";
// Mini-jogos dos veios (18/12): bolinhas tocadas e sequências quebradas.
// Os bilhetes já fechados da viagem mais o de agora.
function sumGames(...all) {
  const out = {};
  for (const g of all) for (const [k, v] of Object.entries(g || {})) out[k] = (out[k] || 0) + v;
  return out;
}
function gamesText(g) {
  if (!g) return "";
  const pots = g.pots ? ` · ${fmtInt(g.pots)} poções de vida` : "";
  if (!g.crack && !g.rachar) return pots;
  return ` · ${fmtInt(g.crack)} bolinhas (${fmtInt(g.perfect)} perfeitas) · ${fmtInt(g.broke)} sequências (+${fmtInt(g.ore)} pedras)${pots}`;
}
// A Fornalha Viva na viagem (19/12): lutas, quedas dela, golpes levados e sacos.
function bossText(b) {
  if (!b || !b.lutas) return "";
  return ` · Fornalha: ${fmtInt(b.lutas)} lutas, ${fmtInt(b.quedas || 0)} quedas, ${fmtInt(b.golpes || 0)} golpes levados, ${fmtInt(b.sacos || 0)} sacos`;
}
function renderMine(n) {
  const [label, tone] = MARKET_STATES[n.state] || [n.state, "off"];
  const badge = $("mine-state");
  badge.textContent = label;
  badge.className = `badge ${tone}`;
  const back = n.return_to ? ` · volta para a ${n.return_to}` : "";
  $("mine-reason").textContent = `${n.reason || ""}${back}`;
  $("mine-now").textContent = n.active ? `${n.phase || "—"}${n.card ? ` · ${n.card}` : ""}` : "—";
  // Pegas (todas as cargas) e na bag (as que não caíram: é o que fica na saída).
  const kept = (bag) => rareText(Object.fromEntries(Object.entries(bag || {}).filter(([k]) => k in RARE_NAMES)));
  const where = PORTAL_NAMES[n.portal] || "";
  const portal = where ? ` (${n.ticket === "gold" ? `dourado no ${where}` : where})` : "";
  $("mine-trip").textContent = n.active
    ? `bilhete ${fmtInt(n.tickets)}${portal} · ${fmtInt(n.loads)} cargas · pegou ${rareText(n.rares)} · na bag ${kept(n.bag)} · guardou ${kept(n.kept)} · ${fmtInt(n.downs)} quedas${n.dropped ? ` · ${fmtInt(n.dropped)} pedrinhas jogadas fora` : ""}${gamesText(sumGames(n.games_trip, n.games))}${bossText(n.boss)}`
    : "—";
  const t = n.last_trip || {};
  const used = Object.entries(t.used || {})
    .filter(([, v]) => v)
    .map(([k, v]) => `${fmtInt(v)} ${PORTAL_NAMES[k] || k}`)
    .join(" + ");
  renderMineDay(n.day);
  const lastDay = (n.last_day || "").split("-").reverse().slice(0, 2).join("/");
  $("mine-last").textContent = n.last_day
    ? `${lastDay}: ${t.result === "ok" ? `${fmtInt(t.tickets)} ${t.tickets === 1 ? "bilhete" : "bilhetes"}${used ? ` (${used})` : ""} · ${fmtInt(t.loads)} cargas · guardou ${kept(t.kept)} · ${fmtInt(t.downs)} quedas` : t.result || "—"}`
    : "—";
}
// Os bilhetes de hoje (dono, 20/12: "Deixando claro os contadores do dia"): por bilhete, os
// jogados hoje (o dourado com o limite do painel), o que o jogo mostrou por último e o porquê;
// a próxima viagem e se o Minerar agora sai (o motivo antes do clique).
const TICKET_LABELS = { red: "Vermelho", blue: "Azul", gold: "Dourado" };
function renderMineDay(day) {
  const list = $("mine-day");
  const ask = $("mine-ask");
  list.textContent = "";
  ask.className = "";
  $("mine-next").textContent = (day && day.next) || "—";
  if (!day) {
    ask.textContent = "—";
    return;
  }
  for (const t of day.tickets || []) {
    const li = el("li", `tk tk-${t.key}${t.on ? "" : " off"}${t.key === day.live ? " live" : ""}`);
    let count;
    if (t.limit !== null && t.limit !== undefined) count = `${fmtInt(t.used)} de ${fmtInt(t.limit)} hoje`;
    else if (t.used) count = `${fmtInt(t.used)} hoje`;
    else count = t.played ? "jogado hoje" : "nenhum hoje";
    const seen = t.seen_at ? ` às ${fmtHour(t.seen_at)}` : "";
    const game = t.left === null || t.left === undefined ? "jogo: não visto hoje" : `jogo: ${fmtInt(t.left)}${seen}`;
    li.append(
      el("span", "tk-name", TICKET_LABELS[t.key] || t.key),
      el("span", "tk-count", count),
      el("span", "tk-game", game),
      el("span", "tk-note", t.note || ""),
    );
    list.append(li);
  }
  if (day.running) ask.textContent = "a viagem já está rodando";
  else if (day.now_blocked) {
    ask.textContent = `não sai agora: ${day.now_blocked}`;
    ask.className = "warn-text";
  } else if (day.now_asked) ask.textContent = "pedido: sai em instantes";
  else if (day.now_hint) ask.textContent = `sai, mas ${day.now_hint}`;
  else ask.textContent = "pode pedir (a última opção da hora)";
}
const BRAIN_STATES = {
  desligado: ["Desligado", "off"],
  parado: ["Parado", "off"],
  esperando: ["Esperando", "ok"],
  chamando: ["Chamando", "busy"],
  teto: ["No teto", "bad"],
  erro: ["Erro", "bad"],
};
const CALL_STATUS = {
  conselho: "esperando seu ok",
  aplicado: "aplicado",
  recusado: "recusado",
  vencido: "vencido",
  nota: "só nota",
  erro: "erro",
};
const usd = (n) => `US$ ${Number(n || 0).toFixed(2).replace(".", ",")}`;
let brainPending = null;
let brainSig = "";

function renderBrain(b) {
  $("brain").hidden = false;
  const [label, tone] = BRAIN_STATES[b.state] || [b.state, "off"];
  const badge = $("brain-state");
  badge.textContent = label;
  badge.className = `badge ${tone}`;
  $("brain-reason").textContent = b.reason || "";
  const c = b.cost || {};
  const model = b.model ? ` · ${b.model} (${b.effort})` : "";
  $("brain-cost").textContent =
    `${usd(c.day)} de ${usd(c.day_cap)} · ${usd(c.month)} de ${usd(c.month_cap)}${model}`;
  $("brain-active").textContent = (b.active || []).join(" · ") || "nenhum";
  $("brain-rules").textContent =
    (b.rules || []).map((r) => `${r.name} (pelo ${r.label})`).join(" · ") || "nenhuma";
  const ms = b.measure || {};
  const rate = (v, h) => `${v === null || v === undefined ? "—" : fmtInt(v)} em ${h || 0} h`;
  $("brain-measure").textContent = `${rate(ms.on_gold_hour, ms.on_hours)} · ${rate(ms.off_gold_hour, ms.off_hours)}`;
  brainPending = b.pending ? b.pending.id : null;
  $("brain-pending").hidden = !b.pending;
  if (b.pending) {
    $("brain-pending-text").textContent = [...(b.pending.asks || []), b.pending.note]
      .filter(Boolean)
      .join(" · ");
  }
  const sig = JSON.stringify(b.calls);
  if (sig === brainSig) return;
  brainSig = sig;
  const items = (b.calls || []).map((call) => {
    const li = el("li", call.status === "erro" ? "pending" : "", "");
    const head = `${fmtTime(call.at)} · ${call.category} · ${CALL_STATUS[call.status] || call.status} · ${usd(call.cost_usd)}`;
    const body = [
      (call.triggers || []).join("; "),
      (call.asks || []).join("; "),
      call.window ? `janela: ${call.window}` : "",
      call.note,
      call.error,
    ]
      .filter(Boolean)
      .join(" — ");
    li.append(el("span", "name", head), el("span", "origin", body));
    return li;
  });
  if (!items.length) items.push(el("li", "empty", "Nenhuma chamada ainda."));
  $("brain-calls").replaceChildren(...items);
}

async function brainAction(path, body) {
  showError("brain-error", "");
  const res = await send(path, "POST", body);
  if (!res) return false;
  if (!res.ok) {
    let msg = "Não foi possível falar com o cérebro. Tente de novo.";
    try {
      const data = await res.json();
      if (typeof data.detail === "string" && data.detail !== "sem_cerebro") msg = data.detail;
    } catch (err) {
      // corpo sem JSON
    }
    showError("brain-error", msg);
    return false;
  }
  marketSig = "";
  brainSig = "";
  await refreshMarket();
  return true;
}

const LOT_STATES = { estoque: "em estoque", vendendo: "à venda", comprando: "recomprando" };
const MATERIAL_NAMES = {
  "pedra-encantamento": "Pedra",
  "chave-ogro-tirano": "Ogro",
  "chave-matriarca-tumular": "Matriarca",
  "chave-minotauro-do-labirinto": "Minotauro",
  "chave-colosso-glacial": "Colosso",
};
const fmtInt = (n) => (n === null || n === undefined ? "—" : Number(n).toLocaleString("pt-BR"));
let marketSig = "";

// Moedas do jogo (08/12), em toda vaga desde 21/12 (antes só na do mercado): na seção Inventário,
// com os principais saldos na Visão geral. Sem o cartão as duas somem. Quantidade nula = o jogo ainda não mandou o item: "—", nunca
// zero.
let coinsSig = "";
let coinsShown = false;
let heldSig = "";
const COIN_UNKNOWN = "Ainda não lido: o jogo manda quando o item muda ou quando o keeper entra.";

function setCoin(id, qty) {
  const node = $(`coin-${id}`);
  if (!node) return;
  const unknown = qty === null || qty === undefined;
  node.textContent = fmtInt(qty);
  node.title = unknown ? COIN_UNKNOWN : "";
  const row = node.closest(".coin");
  if (row) row.classList.toggle("unknown", unknown);
}

function renderCurrencies(c) {
  const show = !!c;
  $("currencies").hidden = !show;
  if (!show) return;
  setCoin("diamonds", c.diamonds);
  setCoin("gold", c.gold);
  for (const it of [...(c.items || []), ...(c.mining || [])]) setCoin(it.id, it.qty);
  const keys = c.keys || { total: null, list: [] };
  setCoin("keys", keys.total);
  if (!coinsShown) {
    // A lista de chaves abre sozinha só na lateral (tela larga); no celular fica o total.
    coinsShown = true;
    $("coin-keys-box").open = window.matchMedia("(min-width: 960px)").matches;
    $("coin-orders-box").open = window.matchMedia("(min-width: 960px)").matches;
  }
  const sig = JSON.stringify(keys.list);
  if (sig !== coinsSig) {
    coinsSig = sig;
    $("coin-key-list").replaceChildren(
      ...keys.list.map((k) => {
        const li = el("li", "coin", "");
        li.append(el("span", "coin-name", k.name), el("span", "coin-qty", fmtInt(k.qty)));
        return li;
      }),
    );
  }
  renderHeld(c);
  const age = $("coins-age");
  const on = !!(current && current.desired_on);
  if (c.age_s === null || c.age_s === undefined) {
    age.textContent = "Esperando o jogo mandar a carteira: só lê com o keeper jogando.";
  } else if (!on) {
    age.textContent = `Keeper desligado: valores da última leitura, ${fmtSeconds(c.age_s)}.`;
  } else {
    age.textContent = `Lido do jogo ${fmtSeconds(c.age_s)}.`;
  }
  age.classList.toggle("stale", c.age_s !== null && c.age_s !== undefined && c.age_s > 600);
}

// No mercado (dono, 15/12: "não consigo ver a currency que está dentro do mercado nem as ordens
// que estão abertas"): o que as ordens seguram e a lista delas, do que o jogo mandou.
const HELD_ITEM_CLASS = {
  "pedra-encantamento": "c-stone",
  "insignia-comandante": "c-commander",
  "insignia-marechal": "c-marshal",
  "nucleo-monarca": "c-core",
  "nucleo-absoluto": "c-absolute",
};
const fmtWhen = (ms) =>
  ms ? new Date(ms).toLocaleString("pt-BR", { timeZone: TZ, day: "2-digit", month: "2-digit", hour: "2-digit", minute: "2-digit" }) : "—";
function heldRow(cls, name, qty, where) {
  const li = el("li", `coin ${cls}`, "");
  li.append(el("span", "dot"), el("span", "coin-name", name), el("span", "coin-qty", fmtInt(qty)));
  li.title = `${fmtInt(qty)} ${where}`;
  return li;
}
function orderRow(o) {
  const li = el("li", "coin order", "");
  const name = el("span", "coin-name", "");
  // Câmbio: "Venda 10💎"; anúncio: "Venda 30 Pedra de Encantamento"; pedido de compra:
  // "Compra 10 Chave do Ogro Tirano (faltam 4)".
  const exchange = o.kind === "venda" || o.kind === "compra";
  const verb = o.kind === "venda" || o.kind === "anuncio" ? "Venda" : "Compra";
  const asked = o.kind === "pedido" && o.of ? o.of : o.qty;
  const what = exchange ? `${fmtInt(o.qty)}💎` : `${fmtInt(asked)} ${o.name}`;
  const left = o.kind === "pedido" && asked !== o.qty ? ` (faltam ${fmtInt(o.qty)})` : "";
  name.append(`${verb} ${what}${left}`);
  if (!o.robot) name.append(el("span", "tag", "à mão"));
  const coin = o.currency === "diamante" ? "💎" : "";
  li.append(name, el("span", "coin-qty", `${fmtInt(o.unit)}${coin}`));
  li.title =
    `${fmtInt(o.unit)} ${o.currency === "diamante" ? "💎" : "ouro"} cada · total ${fmtInt(o.total)} ` +
    `${o.currency === "diamante" ? "💎" : "ouro"} · vence ${fmtWhen(o.expires_ms)} · ` +
    (o.robot ? "do robô" : "feita à mão");
  return li;
}
function renderHeld(c) {
  const mk = c.market || null;
  const sig = JSON.stringify([mk && mk.diamonds, mk && mk.gold, mk && mk.items, mk && mk.orders]);
  if (sig !== heldSig) {
    heldSig = sig;
    if (!mk) {
      $("coin-market-list").replaceChildren(
        el("li", "empty-line", "Ainda não lido: o jogo manda as ordens quando o mercado abre."),
      );
      $("coin-order-list").replaceChildren();
    } else {
      $("coin-market-list").replaceChildren(
        heldRow("c-diamond", "Diamante", mk.diamonds, "nas vendas de câmbio"),
        heldRow("c-gold", "Ouro", mk.gold, "nas compras de câmbio e no que falta chegar dos pedidos"),
        ...(mk.items || []).map((it) => heldRow(HELD_ITEM_CLASS[it.id] || "", it.name, it.qty, "anunciado")),
      );
      $("coin-order-list").replaceChildren(...(mk.orders || []).map(orderRow));
    }
  }
  $("coin-orders").textContent = mk ? fmtInt((mk.orders || []).length) : "—";
  const age = $("coins-market-age");
  if (!mk) {
    age.textContent = "";
    return;
  }
  const parts = [];
  if (c.diamonds !== null && c.diamonds !== undefined && c.gold !== null && c.gold !== undefined) {
    parts.push(`Bolsa + mercado: ${fmtInt(c.diamonds + mk.diamonds)}💎 · ${fmtInt(c.gold + mk.gold)} ouro.`);
  }
  const slots = mk.listings && mk.listings.limit ? ` · ${mk.listings.active} de ${mk.listings.limit} anúncios` : "";
  parts.push(`Ordens lidas do jogo ${fmtSeconds(mk.age_s)}${slots}.`);
  age.textContent = parts.join(" ");
  age.classList.toggle("stale", mk.age_s > 1800);
}

async function refreshMarket() {
  const card = $("market");
  if (!current || !current.slot) {
    card.hidden = true;
    renderCurrencies(null);
    return;
  }
  try {
    const res = await api("/api/market");
    if (res.status === 404) {
      card.hidden = true;
      renderCurrencies(null);
      return;
    }
    if (!res.ok) return;
    const m = await res.json();
    card.hidden = false;
    current.routines = m.flags || { market: false, dungeons: false, gold_profit: false };
    lastMine = m.mine || null;
    setToggle("routine-market", current.routines.market);
    setToggle("routine-materials", !!current.routines.materials);
    setToggle("routine-dungeons", current.routines.dungeons);
    setToggle("routine-mine", !!current.routines.mine);
    setToggle("routine-mine-blue", !!current.routines.mine_blue);
    setToggle("routine-mine-gold", !!current.routines.mine_gold);
    setToggle("mine-hostile", !!current.routines.mine_hostile);
    setToggle("mine-boss", !!current.routines.mine_boss);
    setToggle("routine-cards", !!current.routines.cards);
    setToggle("routine-throne", !!current.routines.throne);
    setToggle("throne-trick", !!current.routines.throne_trick);
    setToggle("light-draw", !!current.routines.light_draw);
    renderLightDraw(m.draw);
    setThroneBuilds(current.routines);
    setMineGold(current.routines);
    setMineHour(current.routines.mine_hour);
    renderMinePrio();
    setProfitSide(!!current.routines.gold_profit);
    setToggle("routine-brain", !!current.routines.brain);
    setToggle("routine-brain-auto", !!current.routines.brain_auto);
    lockRoutines(!!current.desired_on);
    // Vaga sem mercado (01/12): só a chave de masmorras.
    const hasMarket = m.has_market !== false;
    for (const btn of card.querySelectorAll(".market-only")) btn.hidden = !hasMarket;
    $("market-detail").hidden = !hasMarket;
    renderCurrencies(m.currencies || null);
    $("dungeon-hint").hidden = hasMarket;
    const holder = m.dungeon_turn && m.dungeon_turn.blocked_by;
    const turn = $("dungeon-turn");
    // Com a chave desta ligada, ela espera; desligada, só liga quando a outra desligar.
    turn.textContent = !holder
      ? ""
      : current.routines.dungeons
        ? `Masmorra ligada na instância ${holder}: só uma por vez. Esta espera a vez.`
        : `A vez das masmorras é da instância ${holder}: esta só liga quando ela desligar.`;
    turn.hidden = !holder;
    if (m.dungeons) renderDungeons(m.dungeons);
    if (m.mine) renderMine(m.mine);
    renderCards(m.cards || null, current.routines);
    renderThrone(m.throne || null, current.routines);
    if (m.brain) renderBrain(m.brain);
    else $("brain").hidden = true;
    const [label, tone] = MARKET_STATES[m.state] || [m.state, "off"];
    const badge = $("market-state");
    badge.textContent = label;
    badge.className = `badge ${tone}`;
    $("market-reason").textContent = m.reason || "";
    $("market-wallet").textContent = m.wallet
      ? `${fmtInt(m.wallet.diamonds)}💎 · ${fmtInt(m.wallet.gold)} ouro`
      : "—";
    $("market-working").textContent = m.working
      ? `${fmtInt(m.working.diamonds)}💎 · ${fmtInt(m.working.gold)} ouro`
      : "—";
    $("market-book").textContent =
      m.best_ask || m.best_bid ? `${fmtInt(m.best_ask)} / ${fmtInt(m.best_bid)}` : "—";
    $("market-trend").textContent =
      m.trend_per_day === null || m.trend_per_day === undefined
        ? "sem série ainda"
        : `${(m.trend_per_day * 100).toFixed(2)}% ao dia`;
    const mats = Object.entries(m.materials || {}).map(
      ([k, v]) => `${MATERIAL_NAMES[k] || k} ${fmtInt(v)}`,
    );
    $("market-materials").textContent = mats.length ? mats.join(" · ") : "—";
    $("market-mat-notes").textContent = materialsText(m.materials_info, m.materials_notes);
    $("market-profit").replaceChildren(...asLines(profitLines(m.result)));
    $("market-transit").replaceChildren(
      ...asLines(transitLines(m.result, !!current.routines.gold_profit)),
    );
    renderPauses(m.pauses);
    // Ordens de câmbio ativas que o livro não conhece (do dono, ou um post sem confirmação que
    // ainda vai ser adotado) e posts esperando a conferência em Minhas vendas.
    const outside = (m.untracked || []).map(
      (o) => `${o.side} ${fmtInt(o.diamonds)}💎 a ${fmtInt(o.unit)}`,
    );
    const pending = (m.uncertain || []).map((a) => `conferindo: ${a}`);
    $("market-untracked").textContent = [...outside, ...pending].join(" · ") || "nenhuma";
    // Listas só redesenham quando mudam.
    const sig = JSON.stringify([m.plan, m.refused, m.lots]);
    if (sig !== marketSig) {
      marketSig = sig;
      const plan = (m.plan || []).map((a) => {
        const verb = a.side === "venda" ? "Vender" : "Comprar";
        const kind = a.kind === "cancelar" ? "Cancelar" : verb;
        const li = el("li", "", "");
        li.append(
          el("span", "name", `${kind} ${a.diamonds}💎 a ${fmtInt(a.unit)}`),
          el("span", "origin", a.reason + (a.pivot ? " (pivô)" : "")),
        );
        return li;
      });
      for (const r of m.refused || []) {
        const li = el("li", "pending", "");
        li.append(
          el("span", "name", `Recusado (${r.code})`),
          el("span", "origin", `${r.detail}: ${r.action.side} ${r.action.diamonds}💎 a ${fmtInt(r.action.unit)}`),
        );
        plan.push(li);
      }
      if (!plan.length) plan.push(el("li", "empty", (m.notes || [])[0] || "Nada a fazer."));
      $("market-plan").replaceChildren(...plan);
      const lots = (m.lots || []).map((lot) => {
        const li = el("li", "", "");
        const cost = lot.cost_unit ? `custo ${fmtInt(lot.cost_unit)}` : "";
        const sale = lot.sale_unit ? `vendido a ${fmtInt(lot.sale_unit)}` : "";
        const stuck = lot.stuck_since ? " · sem venda com lucro" : "";
        // Ordem trocada em parte (28/12): o que já saiu espera ela acabar para fechar no livro.
        const done = lot.state === "vendendo" ? "vendidos" : "comprados";
        const traded = lot.traded ? `mais ${fmtInt(lot.traded)}💎 já ${done} nesta ordem` : "";
        li.append(
          el("span", "name", `${fmtInt(lot.diamonds)}💎 ${LOT_STATES[lot.state] || lot.state}`),
          el("span", "origin", [cost, sale, traded, lot.origin].filter(Boolean).join(" · ") + stuck),
        );
        return li;
      });
      if (!lots.length) lots.push(el("li", "empty", "Livro ainda não iniciado."));
      $("market-lots").replaceChildren(...lots);
    }
    const read = m.last_read_at ? `última leitura ${fmtTime(m.last_read_at)}` : "sem leitura ainda";
    const schema = m.schema ? `esquema ${m.schema}` : "sem esquema";
    $("market-meta").textContent = `${read} · ${schema} · modo ${m.mode}`;
  } catch (err) {
    // idem
  }
}

async function refreshShot(force = false) {
  const empty = $("shot-empty");
  if (!current || !current.slot || !current.desired_on) {
    $("shot").hidden = true;
    empty.textContent = "Sem imagem: o navegador do servidor está fechado.";
    empty.hidden = false;
    return;
  }
  if ($("shot").hidden) empty.textContent = "Carregando a tela do servidor…";
  if (!force && Date.now() - lastShot < SHOT_EVERY_MS) return;
  lastShot = Date.now();
  try {
    const res = await api("/api/screenshot");
    if (!res.ok) return;
    const blob = await res.blob();
    const img = $("shot");
    const old = img.src;
    img.src = URL.createObjectURL(blob);
    if (old.startsWith("blob:")) URL.revokeObjectURL(old);
    img.hidden = false;
    empty.hidden = true;
  } catch (err) {
    // idem
  }
}

async function send(path, method, body) {
  if (busy) return null;
  busy = true;
  try {
    return await api(path, { method, body: body ? JSON.stringify(body) : undefined });
  } finally {
    busy = false;
  }
}

async function errorFrom(
  res,
  fallback = "Não foi possível salvar. Tente de novo.",
  invalid = "Confira o nome de caçador e a senha.",
) {
  try {
    const data = await res.json();
    if (typeof data.detail === "string" && ERRORS[data.detail]) return ERRORS[data.detail];
  } catch (err) {
    // corpo sem JSON
  }
  if (res.status === 422) return invalid;
  return fallback;
}

function bindCredentialsForm(formId, errorId) {
  const form = $(formId);
  form.addEventListener("submit", async (event) => {
    event.preventDefault();
    showError(errorId, "");
    const data = new FormData(form);
    const extra = addingExtra && formId === "setup-form";
    const res = await send("/api/accounts", "POST", {
      username: String(data.get("username") || ""),
      password: String(data.get("password") || ""),
      new_extra: extra,
    });
    if (!res) return;
    if (!res.ok) {
      showError(errorId, await errorFrom(res));
      return;
    }
    if (extra) {
      // A 2ª conta nasceu: esta aba passa a ser dela.
      const body = await res.json();
      window.location.replace(`/?vaga=${body.slot.id}`);
      return;
    }
    form.reset();
    const details = form.closest("details");
    if (details) details.open = false;
    render(await res.json());
    await tick(true);
  });
}

async function onAccountAction(event) {
  const btn = event.target.closest("button[data-action]");
  if (!btn || !current || !current.slot) return;
  showError("account-error", "");
  const { action, id, name } = btn.dataset;
  const path = `/api/accounts/${encodeURIComponent(id)}`;
  let res;
  if (action === "activate") {
    if (
      current.desired_on &&
      !window.confirm(`Trocar para ${name}? O navegador do servidor fecha e entra com ${name}.`)
    ) {
      return;
    }
    res = await send(`${path}/activate`, "POST");
  } else if (action === "remove") {
    if (!window.confirm(`Remover a conta ${name} do painel? A senha cadastrada é apagada.`)) return;
    res = await send(path, "DELETE");
  } else {
    return;
  }
  if (!res) return;
  if (!res.ok) {
    showError("account-error", await errorFrom(res, "Não foi possível. Tente de novo."));
    return;
  }
  render(await res.json());
  await tick(true);
}

function bindEventsBox() {
  const box = $("events-box");
  try {
    box.open = window.localStorage.getItem(EVENTS_OPEN_KEY) === "1";
  } catch (err) {
    // armazenamento bloqueado: começa fechado
  }
  box.addEventListener("toggle", () => {
    try {
      window.localStorage.setItem(EVENTS_OPEN_KEY, box.open ? "1" : "0");
    } catch (err) {
      // idem
    }
  });
}

async function tick(force = false) {
  // O status roda mesmo com a aba escondida (é leve): é ele que abre o aviso de assumir.
  await refreshStatus();
  if (addingExtra) return; // só o cadastro da 2ª conta na tela
  if (document.hidden && !force) return;
  await refreshEvents();
  await refreshMarket();
  await refreshShot(force);
}

document.addEventListener("DOMContentLoaded", () => {
  $("toggle").addEventListener("click", async () => {
    if (!current || !current.slot) return;
    // Desligar o keeper fecha o navegador: o bilhete da mina em andamento se perde também.
    const live = current.desired_on ? mineLive() : null;
    if (live && !window.confirm(mineLeaveText(live.portal, live.minutes, "Desligar o keeper agora"))) {
      return;
    }
    const res = await send("/api/power", "POST", { on: !current.desired_on });
    if (res && res.ok) render(await res.json());
    await refreshEvents();
    marketSig = "";
    await refreshMarket(); // desligou: as rotinas desligaram junto no servidor
  });
  $("routine-market").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.market);
    setRoutine("market", on);
  });
  $("routine-materials").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.materials);
    setRoutine("materials", on);
  });
  $("routine-cards").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.cards);
    setRoutine("cards", on);
  });
  $("cards-target").addEventListener("change", (event) => {
    setRoutine("cards_target", event.target.value);
  });
  $("routine-throne").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.throne);
    setRoutine("throne", on);
  });
  // O truque e os talentos são escolhas (01/01): valem com o keeper desligado.
  $("throne-trick").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.throne_trick);
    setRoutine("throne_trick", on);
  });
  // Desenho econômico (02/01): escolha, vale com o keeper desligado.
  $("light-draw").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.light_draw);
    setRoutine("light_draw", on);
  });
  for (const [id, key] of THRONE_BUILDS) {
    $(id).addEventListener("change", (event) => setRoutine(key, Number(event.target.value)));
  }
  $("throne-fight").addEventListener("click", throneNow);
  $("routine-dungeons").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.dungeons);
    setRoutine("dungeons", on);
  });
  $("routine-mine").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.mine);
    setRoutine("mine", on);
  });
  $("routine-mine-blue").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.mine_blue);
    setRoutine("mine_blue", on);
  });
  $("routine-mine-gold").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.mine_gold);
    setRoutine("mine_gold", on);
  });
  // Modo da mina vermelha (18/12): escolha, vale com o keeper desligado (fora do lock das rotinas).
  $("mine-hostile").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.mine_hostile);
    setRoutine("mine_hostile", on);
  });
  // A Fornalha Viva (19/12): escolha, vale com o keeper desligado.
  $("mine-boss").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.mine_boss);
    setRoutine("mine_boss", on);
  });
  $("mine-gold-count").addEventListener("change", (event) => {
    setRoutine("mine_gold_count", Number(event.target.value));
  });
  $("mine-gold-portal").addEventListener("change", (event) => {
    setRoutine("mine_gold_portal", event.target.value);
  });
  $("mine-prio").addEventListener("click", (event) => {
    const btn = event.target.closest("button[data-act]");
    if (btn && !btn.disabled) changeMinePrio(btn.dataset.ore, btn.dataset.act);
  });
  $("mine-hour").addEventListener("change", (event) => {
    const sel = event.target;
    if (sel.value === MINE_NOW) {
      // Volta para a hora marcada antes do pedido (o refresh não mexe no seletor com foco).
      const routines = current && current.routines;
      sel.value = String(routines && routines.mine_hour != null ? routines.mine_hour : 4);
      sel.blur();
      mineNow();
      return;
    }
    setRoutine("mine_hour", Number(sel.value));
  });
  $("routine-gold").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.gold_profit);
    setRoutine("gold_profit", on);
  });
  $("routine-brain").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.brain);
    setRoutine("brain", on);
  });
  $("routine-brain-auto").addEventListener("click", () => {
    const on = !(current && current.routines && current.routines.brain_auto);
    setRoutine("brain_auto", on);
  });
  $("brain-approve").addEventListener("click", () => {
    if (brainPending !== null) brainAction(`/api/brain/advice/${brainPending}/approve`);
  });
  $("brain-reject").addEventListener("click", () => {
    if (brainPending !== null) brainAction(`/api/brain/advice/${brainPending}/reject`);
  });
  $("brain-ask-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const input = $("brain-question");
    const question = input.value.trim();
    if (!question) return;
    if (await brainAction("/api/brain/ask", { question })) {
      input.value = "";
      showError("brain-error", "");
      $("brain-reason").textContent = "Pergunta enviada: a resposta chega em até 1 min nas últimas chamadas.";
    }
  });
  $("brain-reset").addEventListener("click", () => {
    const ok = window.confirm("Desfazer os ajustes do cérebro em vigor? O motor volta ao padrão.");
    if (ok) brainAction("/api/brain/reset");
  });
  $("reload").addEventListener("click", async () => {
    await send("/api/reload", "POST");
    setTimeout(() => tick(true), 3000);
  });
  $("retry-login").addEventListener("click", async () => {
    await send("/api/retry-login", "POST");
    await tick(true);
  });
  $("delete-slot").addEventListener("click", async () => {
    const extra = Boolean(current && current.slot && current.slot.extra);
    const ok = window.confirm(
      extra
        ? "Apagar esta 2ª conta? O navegador dela no servidor fecha, as contas cadastradas nela são apagadas e a vaga fica livre. A conta principal continua."
        : "Apagar sua instância? O navegador do servidor fecha, o cadastro do jogo é apagado e a vaga fica livre.",
    );
    if (!ok) return;
    const res = await send("/api/slot", "DELETE");
    if (res && res.ok && extra) window.location.replace("/");
    else if (res && res.ok) render(await res.json());
    else if (res) showError("account-error", await errorFrom(res, "Não foi possível apagar. Tente de novo."));
  });
  $("logout").addEventListener("click", async () => {
    await send("/auth/logout", "POST");
    window.location.replace("/");
  });
  bindCredentialsForm("setup-form", "setup-error");
  bindCredentialsForm("creds-form", "account-error");
  $("accounts").addEventListener("click", onAccountAction);
  $("shared").addEventListener("click", onAccessAction);
  $("my-access").addEventListener("click", onAccessAction);
  bindAccessForms();
  $("takeover-retake").addEventListener("click", () => takeoverAction("/api/takeover/retake"));
  $("takeover-dismiss").addEventListener("click", () => {
    // Fecha já na tela; o servidor também descarta a oferta (o link do WhatsApp deixa de valer).
    if (current && current.takeover) takeoverDismissed = current.takeover.expires_at;
    $("takeover-modal").hidden = true;
    document.title = BASE_TITLE;
    takeoverAction("/api/takeover/dismiss");
  });
  bindEventsBox();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) tick(true);
  });
  tick(true);
  setInterval(() => tick(false), STATUS_EVERY_MS);
});

// Camada de apresentação. Mantém os elementos que já recebem dados e comandos.
document.addEventListener("DOMContentLoaded", () => {
  const main = document.querySelector("main");
  const panel = $("panel");
  const market = $("market");
  const coins = $("currencies");
  const power = panel.querySelector(".power");
  const shot = panel.querySelector(".shot");
  const make = (tag, cls, label) => {
    const el = document.createElement(tag);
    if (cls) el.className = cls;
    if (label) el.textContent = label;
    return el;
  };
  function button(label, run, cls = "ux-button") {
    const btn = make("button", cls, label);
    btn.type = "button";
    btn.addEventListener("click", run);
    return btn;
  }
  // Ilustrações vetoriais locais. Os desenhos não dependem de recursos do jogo.
  const drawings = {
    inicio:"M3 10 12 3l9 7v11h-6v-7H9v7H3Z",
    rotinas:"M4 6h16v15H4zM8 3v6m8-6v6M4 11h16M8 15l3 3 5-5",
    mercado:"M4 10v11h16V10M2 10l2-6h16l2 6q-2 5-5 1-2 4-5 0-3 4-5 0-3 4-5-1M9 21v-6h6v6",
    inventario:"M3 7l9-4 9 4v10l-9 4-9-4zM3 7l9 4 9-4M12 11v10M8 5l9 4",
    cerebro:"M12 5C10 1 5 3 6 7c-4 0-5 6-2 8-1 5 5 8 8 4 3 4 9 1 8-4 3-2 2-8-2-8 1-4-4-6-6-2v14M6 7l2 2m10-2-2 2M4 15l4-2m12 2-4-2",
    eventos:"M3 12a9 9 0 1 0 2-6L3 9m0-6v6h6m3-2v6l4 2",
    contas:"M16 21v-2a6 6 0 0 0-6-6H8a6 6 0 0 0-6 6v2M9 3a4 4 0 1 0 .01 0M16 4q6 3 0 7m2 3q4 1 4 7",
    monitor:"M2 4h20v13H2zM12 17v4m-5 0h10",
    chevron:"M6 9l6 6 6-6",
    attention:"M12 2a10 10 0 1 0 .01 0M12 7v6m0 3v1"
  };
  function svgNode(tag, attrs) {
    const n = document.createElementNS("http://www.w3.org/2000/svg",tag);
    for (const [key,value] of Object.entries(attrs)) n.setAttribute(key,value);
    return n;
  }
  function icon(key) {
    const svg = svgNode("svg",{viewBox:"0 0 24 24","aria-hidden":true,class:"line-icon"});
    svg.append(svgNode("path",{d:drawings[key]}));
    return svg;
  }
  const stamps = {
    castle:[".....a.....","....aaa....",".....a.....","..a.aaa.a..",".aaa.aa.aa.",".aaaaaaaaa.",".aaaabaaaa.","aaaabbbaaaa","aaaabbbaaaa","aaa.....aaa"],
    avatar:[".....aaa.....","...aaccca...d","..acccccca.d.","..accbbbccad.",".accbbbbbcad.",".acbbbbbcbda.",".acbewbewbda.",".accbbbbccda.","..aaccaccad..",".accccwccda..","aacbcacbcdaa."],
    dungeon:["....aaa....","..aaccaaa..",".acwwcwcca.",".awcbbbcwa.","accbpppbcca","acbpwpcpbca","aabpcbpabaa","acbppccpbca","acbbpppbbca","aawccccccaa","bccaaaaaccb"],
    mine:["...sss.....","..swwss..g.","....swwsgd.",".....swss..",".....gdws..","....gd.sws.","...gd...ss.","..gd....s..",".gd...s....","gd...sssss."],
    cards:["...aaaaaa..","...awwwwacd","..saaaaaacd",".swnnnnnacd","swnnnwnnacd","swnnwwwnacd","swnnnwnnacd",".snnnnnnacd","..swwwwwa.d","...aaaaaa.."],
    throne:["g...g...g","gg.ggg.gg","ggggggggg","gwgwgwgwg","ggggggggg",".ddddddd.","..nnnnn..",".nhnhnhn.","nnnnnnnnn"],
    diamonds:["..nnnnn..",".nwwhwwn.","nhwhhhnhn",".nhhhnhn.","..nnhnn..","...nhn...","....n...."],
    gold:["..ggggg..",".gwwwwwg.","gwwgggggd","gwggwgggd","gwggwgggd",".ggggggd.","..ddddd.."],
    "pedra-encantamento":["....c....","...cwc...","..cwcca..",".cwcccaa.","cwccccaaa",".ccaaaaa.","..aaaaa.."],
    keys:[".....ggg.","....gw.wg","....g..dg","....gggg.","...gg....","g.gg.....",".ggg.....","gg..g...."]
  };
  const colors = {a:"#9061df",b:"#241739",c:"#cd99ff",d:"#94501d",g:"#ffc44b",w:"#fff6d9",s:"#9daacb",p:"#7944cd",e:"#ffd799",h:"#65e3ff",n:"#3285e8"};
  function stamp(key) {
    const map = stamps[key];
    const svg = svgNode("svg",{viewBox:"0 0 "+map[0].length+" "+map.length,class:"stamp "+key,"aria-hidden":true});
    const paths = {};
    map.forEach((row,y)=>[...row].forEach((color,x)=>{
      if (color !== ".") paths[color] = (paths[color] || "")+"M"+x+" "+y+"h1v1h-1Z";
    }));
    for (const [color,d] of Object.entries(paths)) {
      svg.append(svgNode("path",{d,fill:key==="castle" ? "currentColor" : colors[color]}));
    }
    return svg;
  }
  function horizon() {
    const svg = svgNode("svg",{viewBox:"0 0 320 60",preserveAspectRatio:"none",class:"horizon","aria-hidden":true});
    const peaks = [[2,6,4,13,8,25,18,27,20,40,28,32,21,29,11,19,14],
      [0,0,2,6,9,11,7,16,15,24,41,29,49,31,25,9,11],
      [0,0,0,3,6,4,12,9,16,11,15,28,21,18,10,24,14]];
    peaks.forEach((values,i)=>{
      let path = "M0 60";
      for (let x=0; x<320; x+=2) {
        const k = Math.floor(x/20);
        const y = values[k] + (values[k+1]-values[k])*(x%20)/20;
        path += "V"+(60-Math.round(y+Math.sin(x*8)*1.3))+"h2";
      }
      svg.append(svgNode("path",{d:path+"V60Z",fill:["#63559d","#473d80","#282650"][i]}));
    });
    return svg;
  }

  const titles = {
    inicio: "Visão geral", rotinas: "Rotinas", mercado: "Mercado",
    inventario: "Inventário", cerebro: "Cérebro", eventos: "Eventos",
    contas: "Contas e acesso"
  };
  const nav = make("nav", "ux-nav");
  nav.setAttribute("aria-label", "Seções do Keeper");
  const pages = {};
  const links = {};
  const heading = make("h2", "ux-title");
  heading.tabIndex = -1;
  for (const [key, name] of Object.entries(titles)) {
    links[key] = button(name, () => go(key));
    links[key].prepend(icon(key));
    nav.append(links[key]);
    const wrap = make("div", "ux-page");
    wrap.hidden = true;
    wrap.setAttribute("aria-label", name);
    wrap.setAttribute("role", "region");
    pages[key] = wrap;
    panel.append(wrap);
  }
  const top = document.querySelector(".top");
  const rail = make("aside", "ux-rail");
  main.before(rail);
  top.querySelector("h1").replaceChildren(stamp("castle"),"Keeper");
  const profile = make("details","profile");
  const person = make("summary");
  const identity = make("span","identity");
  const player = make("strong");
  const slotName = make("span","muted");
  // Pedido de acesso à outra conta: as abas ficam fechadas aqui dentro, então o aviso vem para fora.
  const elsewhere = make("span","badge warn");
  elsewhere.hidden = true;
  elsewhere.title = "Pedido de acesso na outra conta";
  identity.append(player, slotName, elsewhere);
  person.append(stamp("avatar"),identity,icon("chevron"));
  profile.append(person,$("slot-switch"),$("who"),$("logout"));
  rail.append(top, profile, nav);
  const themes = { system: "Sistema", dark: "Escuro", light: "Claro" };
  const theme = make("select", "ux-button");
  theme.setAttribute("aria-label", "Tema de cores");
  for (const [value, name] of Object.entries(themes)) theme.add(new Option("Tema · " + name, value));
  try {
    const saved = localStorage.getItem("keeper.theme");
    theme.value = Object.hasOwn(themes, saved) ? saved : "dark";
  } catch {}
  function setTheme() { document.documentElement.dataset.theme = theme.value; }
  setTheme();
  theme.onchange = () => {
    setTheme();
    try { localStorage.setItem("keeper.theme", theme.value); } catch {}
  };
  rail.append(theme);
  const titleRow = make("div","title-row");
  titleRow.append(heading, $("toggle"));
  panel.prepend(titleRow);
  const home = pages.inicio;
  const facts = panel.querySelector(".facts");
  const hero = make("div", "ux-hero");
  const connection = power.querySelector(".phase");
  const signal = make("span","last-signal");
  const elapsed = make("span","",$("signal").textContent);
  $("signal").removeAttribute("id");
  elapsed.id = "signal";
  signal.append("Último sinal ",elapsed);
  connection.append(signal);
  $("vnc").prepend(icon("monitor"));
  hero.append(horizon(),connection, $("vnc"));
  power.prepend(hero);
  $("vnc").classList.add("primary");
  const summary = make("details", "ux-help");
  summary.append(make("summary", "", "Como alternar entre o Keeper e o jogo"), power.querySelector(".hint"));
  const info = facts.querySelector("dl");
  info.firstElementChild.remove();
  summary.querySelector("summary").textContent = "Detalhes da conexão e ajuda";
  summary.prepend(summary.querySelector("summary"),$("phase-since"),info);
  power.append(summary);
  facts.remove();
  power.classList.add("facts");
  const notice = button("Sugestão do Cérebro pendente · Revisar →", () => go("cerebro"), "ux-notice");
  const stats = make("section", "card ux-stats");
  const routineHeader = make("div","section-heading");
  routineHeader.append(make("h2", "", "Rotinas"),button("Configurar",()=>go("rotinas"),"link"));
  stats.append(routineHeader);
  const balances = make("section", "card ux-balances");
  balances.append(make("h2", "", "Saldos"));
  const mirrors = [];
  function mirror(id, cls) {
    const value = make("span", cls);
    mirrors.push([$(id), value, cls]);
    return value;
  }
  const routines = [
    ["dungeon", "Masmorras", "dungeon-now"],
    ["mine", "Mina", "mine-now"],
    ["cards", "Cartas", "cards-target-now"],
    ["throne", "Trono", "throne-now"]
  ];
  for (const [key, name, metric] of routines) {
    const row = button("", () => { choose(key); go("rotinas"); }, "ux-row");
    const description = make("span", "ux-description");
    description.append(make("strong", "", name), mirror(metric, "muted"));
    row.append(stamp(key), description, mirror(key + "-state", "badge"));
    stats.append(row);
  }
  for (const [id, label] of [["diamonds","Diamantes"],["gold","Ouro"],["pedra-encantamento","Pedras"],["keys","Chaves"]]) {
    const row = make("div", "ux-row");
    row.append(stamp(id), make("span", "", label), mirror("coin-" + id, "coin-qty"));
    balances.append(row);
  }
  balances.append(mirror("coins-age","ux-age"));
  balances.append(button("Ver inventário →", () => go("inventario"), "link"));
  const recent = make("section", "card ux-recent");
  const eventHeading = make("div","section-heading");
  eventHeading.append(make("h2","","Eventos recentes"),button("Ver todos →",()=>go("eventos"),"link"));
  const latest = make("ol","events");
  function refreshRecent() {
    const rows = Array.from($("events").children).slice(0,3);
    latest.replaceChildren(...rows.map(row=>{
      const item = row.cloneNode(true);
      item.hidden = false;
      return item;
    }));
    if (!rows.length) latest.append(make("li","muted","Sem eventos recentes."));
  }
  new MutationObserver(refreshRecent).observe($("events"),{childList:true});
  refreshRecent();
  recent.append(eventHeading,latest);
  shot.prepend(make("h2", "", "Tela do jogo"));
  const requests = button("Pedido de acesso pendente · Revisar →", () => go("contas"), "ux-notice");
  notice.replaceChildren(icon("attention"),"Sugestão do Cérebro aguarda aprovação",make("strong","","Revisar →"));
  requests.prepend(icon("attention"));
  home.append(power, notice, requests, stats, balances, recent, shot);
  pages.inventario.append(coins);
  pages.contas.append($("account"), $("my-access"));
  // O bloco compartilhado também precisa funcionar antes de criar a primeira vaga.
  const events = $("events-box");
  const search = make("input", "ux-search");
  search.type = "search";
  search.placeholder = "Buscar nos eventos carregados";
  search.setAttribute("aria-label", search.placeholder);
  const empty = make("p", "muted", "Nenhum evento encontrado.");
  events.querySelector("summary").after(search, empty);
  pages.eventos.append(events);
  function filterEvents() {
    const needle = search.value.trim().toLocaleLowerCase("pt-BR");
    let count = 0;
    for (const li of $("events").children) {
      li.hidden = !li.textContent.toLocaleLowerCase("pt-BR").includes(needle);
      if (!li.hidden) count++;
    }
    empty.hidden = !needle || !!count;
  }
  search.oninput = filterEvents;
  new MutationObserver(filterEvents).observe($("events"), { childList: true });
  filterEvents();

  // Os controles continuam dentro de #market para preservar permissões e erros.
  const tabs = make("div", "ux-tabs");
  const controls = market.querySelector(".actions");
  const groups = {};
  const tabButtons = {};
  let selected = "dungeon";
  function choose(key) {
    selected = key;
    for (const [id, group] of Object.entries(groups)) {
      group.hidden = id !== key;
      tabButtons[id].setAttribute("aria-pressed", String(id === key));
    }
  }
  const details = $("market-detail");
  const brain = $("brain");
  for (const [key, name] of routines) {
    const group = make("div", "ux-group");
    const start = $(key + "-state").closest("h2");
    let next = start.nextElementSibling;
    group.append(start);
    while (next && !next.matches("h2, #market-detail, #dungeon-hint")) {
      const after = next.nextElementSibling;
      group.append(next);
      next = after;
    }
    groups[key] = group;
    tabButtons[key] = button(name, () => choose(key));
    tabs.append(tabButtons[key]);
    market.append(group);
  }
  groups.dungeon.append($("dungeon-hint"));
  market.append($("light-box"));
  const actions = {};
  for (const [key, host] of Object.entries({...groups, market: details, brain})) {
    const box = make("div", "actions ux-actions");
    host.querySelector("h2").after(box);
    actions[key] = box;
  }
  for (const item of Array.from(controls.children)) {
    const id = item.id || item.htmlFor || "";
    const key = id.includes("brain") ? "brain" : item.matches(".market-only") ? "market"
      : id.includes("dungeon") ? "dungeon" : id.includes("cards") ? "cards"
        : id.includes("throne") ? "throne" : "mine";
    actions[key].append(item);
  }
  controls.replaceWith(tabs);
  market.querySelector("h2").remove();
  const tradeTabs = make("div", "ux-tabs");
  const trades = [];
  for (const [name, elements] of [
    ["Resumo", [details.querySelector("dl"), $("market-reason")]],
    ["Estratégia", [$("market-plan").previousElementSibling, $("market-plan")]],
    ["Lotes", [$("market-lots").previousElementSibling, $("market-lots")]]
  ]) {
    const btn = button(name, () => {
      for (const [other, nodes] of trades) {
        other.setAttribute("aria-pressed", String(btn === other));
        for (const node of nodes) node.hidden = other !== btn;
      }
    });
    trades.push([btn, elements]);
    tradeTabs.append(btn);
  }
  const orders = button("Ordens ↗", () => {
    go("inventario");
    $("coin-orders-box").open = true;
    $("coin-orders-box").querySelector("summary").focus();
  });
  tradeTabs.append(orders);
  actions.market.after(tradeTabs);
  tradeTabs.firstChild.click();
  choose(selected);
  const marketHost = make("div", "ux-market");
  marketHost.append(market);
  panel.append(marketHost);
  const dialog = make("dialog", "card ux-dialog");
  dialog.setAttribute("aria-label", "Ir para uma seção");
  document.body.append(dialog);
  const menu = button("Seções · Ctrl K", openMenu);
  rail.append(menu);
  function openMenu() {
    if (!$("takeover-modal").hidden || panel.hidden) return;
    dialog.replaceChildren(make("h2", "", "Ir para"));
    for (const [key, link] of Object.entries(links)) {
      if (!link.hidden) dialog.append(button(titles[key], () => { dialog.close(); go(key); }));
    }
    dialog.append(button("Fechar", () => dialog.close(), "link"));
    dialog.showModal();
  }
  document.addEventListener("keydown", e => {
    if ((e.ctrlKey || e.metaKey) && e.key.toLowerCase() === "k" && !panel.hidden) {
      e.preventDefault();
      if (dialog.open) dialog.close(); else openMenu();
    }
  });
  let active = "inicio";
  function go(key) {
    if (links[key].hidden) return;
    active = key;
    sync();
    if (key === "eventos") events.open = true;
    heading.focus({preventScroll:true});
    window.scrollTo(0, 0);
    if (nav.scrollWidth > nav.clientWidth) nav.scrollLeft = links[key].offsetLeft - 16;
  }
  // "Próxima viagem" traz a hora ou o motivo de não haver uma (keeper desligado, chave desligada).
  function nextTrip(text) {
    if (/^[-—…]?$/.test(text)) return "Sem viagem agendada";
    if (/^(hoje|amanhã|às) /.test(text)) return "Próxima viagem: " + text;
    return text[0].toLocaleUpperCase("pt-BR") + text.slice(1);
  }
  function sync() {
    const ready = !panel.hidden;
    const owner = current?.owner_slots?.find(o=>o.id===current?.slot?.id);
    const name = addingExtra ? "Nova conta"
      : current?.slot?.accounts?.find(a=>a.active)?.username || owner?.name || "Minha conta";
    const pending = (current?.owner_slots || []).filter(o=>o.id!==owner?.id).reduce((n,o)=>n+o.pending,0);
    const asks = pending ? (pending === 1 ? "1 pedido" : `${pending} pedidos`) : "";
    if (elsewhere.textContent !== asks) elsewhere.textContent = asks;
    elsewhere.hidden = !pending;
    if (player.textContent !== name) player.textContent = name;
    slotName.textContent = ready ? (current?.slot?.extra ? "Conta 2" : "Conta 1") : "Acesso";
    $("toggle").hidden = !ready;
    if (!ready && !profile.open && !$("slot-switch").hidden) profile.open = true;
    const enabled = ready && !market.hidden;
    const trade = enabled && !details.hidden;
    const advice = trade && !brain.hidden;
    if (!ready || !$("takeover-modal").hidden) dialog.close();
    nav.hidden = menu.hidden = !ready;
    links.rotinas.hidden = stats.hidden = !enabled;
    links.mercado.hidden = !trade;
    links.cerebro.hidden = !advice;
    orders.hidden = coins.hidden;
    links.inventario.hidden = balances.hidden = !ready || coins.hidden;
    requests.hidden = !$("incoming").childElementCount;
    notice.hidden = !advice || $("brain-pending").hidden;
    if (!ready || links[active].hidden) active = "inicio";
    for (const [key, page] of Object.entries(pages)) {
      page.hidden = key !== active || ["rotinas","mercado","cerebro"].includes(key);
      if (key === active) links[key].setAttribute("aria-current", "page");
      else links[key].removeAttribute("aria-current");
    }
    if (heading.textContent !== titles[active]) heading.textContent = titles[active];
    marketHost.hidden = !["rotinas","mercado","cerebro"].includes(active);
    market.dataset.view = active;
    $("shared").classList.toggle("ux-away", ready && active !== "contas");
    for (const [source, dest, cls] of mirrors) {
      let value = source.textContent || "—";
      if (/^[-—…]$/.test(value)) {
        if (source.id === "dungeon-now") value = "Na sessão: " + $("dungeon-done").textContent;
        if (source.id === "mine-now") value = nextTrip($("mine-next").textContent);
        if (source.id === "cards-target-now") value = "Fusões: " + $("cards-done").textContent;
        if (source.id === "throne-now") {
          const next = $("throne-next").textContent.split(" · ").slice(0, 2).join(" · ");
          value = (next === "—" ? "" : next + " · ") + $("throne-today").textContent;
        }
        if (cls === "ux-age") value = "";
      }
      if (dest.textContent !== value) dest.textContent = value;
      if (cls === "ux-age") dest.classList.toggle("stale",source.classList.contains("stale"));
      if (cls === "badge") dest.className = source.className;
    }
  }
  const observer = new MutationObserver(sync);
  for (const node of [panel, market, details, brain, coins, $("brain-pending"), $("takeover-modal")]) {
    observer.observe(node, {attributes:true, attributeFilter:["hidden"]});
  }
  // Conta, abas e pedidos aparecem no perfil do menu.
  for (const id of ["incoming","accounts","slot-switch"]) observer.observe($(id), {childList:true});
  for (const metric of ["dungeon-done","mine-next","cards-done","throne-today","throne-next"]) {
    observer.observe($(metric),{childList:true,subtree:true,characterData:true});
  }
  for (const [node] of mirrors) {
    observer.observe(node, {childList:true, characterData:true, subtree:true, attributes:true, attributeFilter:["class"]});
  }
  document.body.classList.add("ux");
  sync();
});
