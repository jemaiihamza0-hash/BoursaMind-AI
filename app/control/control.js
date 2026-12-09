"use strict";
// BoursaMind AI /control — same-origin console over /admin. The admin key is exchanged for an
// HttpOnly session cookie; mutations send the session's CSRF token. No secret is stored.

const state = { csrf: sessionStorage.getItem("bm_csrf") || "", docOffset: 0, scopes: {} };
const $ = (id) => document.getElementById(id);

async function api(path, options = {}) {
  const headers = { "Accept": "application/json" };
  if (options.body !== undefined) headers["Content-Type"] = "application/json";
  if (options.method && options.method !== "GET") headers["X-CSRF-Token"] = state.csrf;
  const response = await fetch(path, {
    method: options.method || "GET", headers, credentials: "same-origin",
    body: options.body === undefined ? undefined : JSON.stringify(options.body),
  });
  if (response.status === 401) { showLogin(); throw new Error("Session expirée"); }
  if (response.status === 204) return null;
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || ("HTTP " + response.status));
  return data;
}

function text(value) {
  if (value === null || value === undefined) return "—";
  if (typeof value === "object") return JSON.stringify(value);
  return String(value);
}

function date(epoch) {
  return epoch ? new Date(epoch * 1000).toLocaleString("fr-FR") : "—";
}

function table(id, columns, rows, actions) {
  const node = $(id);
  node.replaceChildren();
  const head = node.createTHead().insertRow();
  for (const [, label] of columns) {
    const th = document.createElement("th");
    th.textContent = label;
    head.appendChild(th);
  }
  if (actions) head.appendChild(document.createElement("th"));
  const body = node.createTBody();
  if (!rows.length) {
    const cell = body.insertRow().insertCell();
    cell.colSpan = columns.length + (actions ? 1 : 0);
    cell.textContent = "Aucune donnée";
    cell.className = "muted";
  }
  for (const row of rows) {
    const tr = body.insertRow();
    for (const [key] of columns) tr.insertCell().textContent = typeof key === "function" ? key(row) : text(row[key]);
    if (actions) {
      const cell = tr.insertCell();
      for (const [label, handler] of actions(row)) {
        const button = document.createElement("button");
        button.type = "button";
        button.textContent = label;
        button.addEventListener("click", () => handler(row).catch(error => alert(error.message)));
        cell.appendChild(button);
      }
    }
  }
}

function card(container, title, lines) {
  const box = document.createElement("div");
  box.className = "card";
  const h = document.createElement("h3");
  h.textContent = title;
  box.appendChild(h);
  const dl = document.createElement("dl");
  for (const [label, value] of lines) {
    const dt = document.createElement("dt");
    dt.textContent = label;
    const dd = document.createElement("dd");
    dd.textContent = text(value);
    dl.append(dt, dd);
  }
  box.appendChild(dl);
  container.appendChild(box);
}

function bytes(value) {
  if (value === null || value === undefined) return "—";
  const units = ["o", "Kio", "Mio", "Gio", "Tio"];
  let size = value, unit = 0;
  while (size >= 1024 && unit < units.length - 1) { size /= 1024; unit += 1; }
  return size.toFixed(unit ? 1 : 0) + " " + units[unit];
}

// --- Panels ---------------------------------------------------------------------------------

const panels = {
  async overview() {
    const data = await api("/admin/overview");
    const cards = $("overview-cards");
    cards.replaceChildren();
    const engine = data.engine;
    card(cards, "Moteur IA", [
      ["Génération", engine.generation === "off" ? "désactivée (mode extractif)" : engine.chat_model],
      ["Embeddings", engine.embedding_model],
      ["Ollama joignable", engine.ollama.reachable ? "oui" : "non"],
      ["Créneaux LLM", `${engine.llm_slots.active}/${engine.llm_slots.size} actifs, ${engine.llm_slots.waiting} en attente`],
    ]);
    const worker = data.worker;
    card(cards, "Connexion Collector / worker", [
      ["État", worker.state], ["Dernier événement", worker.last_event && worker.last_event.phase],
      ["Il y a (s)", worker.seconds_since_event], ["Demandes en file", worker.pending_requests],
    ]);
    const sync = data.sync || {};
    card(cards, "Synchronisation", [
      ["Curseur", sync.cursor], ["Dernier succès", sync.last_success], ["Dernière erreur", sync.last_error],
      ["En attente d'extraction Collector", sync.awaiting_extraction && sync.awaiting_extraction.versions],
      ["Réconciliation", sync.reconcile && `${sync.reconcile.offset}/${sync.reconcile.total}`],
    ]);
    card(cards, "Documents", Object.entries(sync.documents_by_status || {}));
    const build = data.financials || {};
    card(cards, "Observations financières", [
      ["Construit le", build.built_at], ["Documents", build.documents], ["Observations", build.observations],
      ["Lignes d'états", build.line_items], ["Non attribués", build.skipped],
    ]);
    const credentials = data.credentials;
    card(cards, "Clés API", [
      ["Clés actives", credentials.active_keys], ["Requêtes aujourd'hui", credentials.requests_today],
      ["Refusées aujourd'hui", credentials.refused_today], ...Object.entries(credentials.clients),
    ]);
    const resources = data.resources;
    card(cards, "Ressources", [
      ...Object.entries(resources.sizes_bytes).map(([name, size]) => [name, bytes(size)]),
      ["Disque libre", bytes(resources.disk.free)], ["Mémoire API", resources.api_memory_mib + " Mio"],
      ["Processeurs", resources.cpu_count],
    ]);
    table("models", [["name", "Modèle"], [(m) => bytes(m.size), "Taille"]], data.models || []);
    $("refreshed").textContent = "Actualisé à " + new Date().toLocaleTimeString("fr-FR");
  },

  async documents() {
    const params = new URLSearchParams({ offset: state.docOffset, limit: 50 });
    if ($("doc-status").value) params.set("status", $("doc-status").value);
    if ($("doc-q").value) params.set("q", $("doc-q").value);
    const data = await api("/admin/documents?" + params);
    table("documents", [["document", "Document"], ["status", "Statut"], ["kind", "Type"],
      ["collector_extraction", "Extraction Collector"], ["title", "Titre"]], data.items, (row) => [
      ["Détail", async () => {
        const detail = await api("/admin/documents/" + encodeURIComponent(row.document));
        $("document-detail").textContent = JSON.stringify(detail, null, 1);
        $("document-detail").hidden = false;
      }],
      ["Retraiter", async () => {
        await api("/admin/sync/requests", { method: "POST", body: { document: row.document } });
        alert("Demande transmise au worker de synchronisation.");
      }],
    ]);
    $("doc-next").disabled = !data.more;
    $("doc-prev").disabled = state.docOffset === 0;
  },

  async errors() {
    const data = await api("/admin/errors");
    table("failures", [["document", "Document"], ["count", "Tentatives"], ["last_error", "Erreur"], ["at", "Date"]],
      data.failures);
    table("quarantined", [["document", "Document"], ["status", "Statut"], ["detail", "Détail"], ["at", "Date"]],
      data.quarantined);
  },

  async financials() {
    const coverage = await api("/admin/financials");
    const build = $("fin-build");
    build.replaceChildren();
    card(build, "Dernière construction", Object.entries(coverage.build || {}));
    const rows = Object.entries(coverage.sectors).map(([sector, entry]) => ({
      sector, issuers: Object.keys(entry.issuers).length, documents: entry.documents,
      observations: entry.observations, verified: entry.verified, line_items: entry.line_items,
    }));
    table("sectors", [["sector", "Secteur"], ["issuers", "Émetteurs"], ["documents", "Documents"],
      ["observations", "Observations"], ["verified", "VERIFIED"], ["line_items", "Lignes"]], rows);
    const conflicts = await api("/admin/financials/conflicts?severity=conflict");
    table("conflicts", [["issuer", "Émetteur"], ["scope", "Périmètre"], ["period", "Période"], ["metric", "Indicateur"],
      [(row) => text(row.values || row.candidates || row.detail), "Valeurs"]], conflicts.disagreements);
  },

  async clients() {
    const data = await api("/admin/clients");
    state.scopes = data.scopes;
    const boxes = $("scope-boxes");
    if (boxes.querySelectorAll("input").length === 0) {
      for (const [scope, label] of Object.entries(data.scopes)) {
        const wrapper = document.createElement("label");
        const input = document.createElement("input");
        input.type = "checkbox";
        input.name = "scopes";
        input.value = scope;
        wrapper.append(input, " " + scope + " — " + label);
        boxes.appendChild(wrapper);
      }
    }
    table("clients", [["name", "Nom"], ["kind", "Type"], ["status", "Statut"], ["scopes", "Permissions"],
      [(c) => `${c.rpm}/min · ${c.daily}/j · ${c.concurrency}`, "Quotas"], ["active_keys", "Clés"],
      ["used_today", "Aujourd'hui"], [(c) => date(c.last_request), "Dernière requête"]], data.items, (row) => [
      ["Détail", async () => {
        const detail = await api("/admin/clients/" + row.id);
        $("client-detail").textContent = JSON.stringify(detail, null, 1);
        $("client-detail").hidden = false;
      }],
      ["Nouvelle clé", async () => {
        const issued = await api(`/admin/clients/${row.id}/keys`, { method: "POST", body: { days: 90 } });
        showToken(issued.token);
      }],
      ["Révoquer une clé", async () => {
        const key = prompt("Identifiant de la clé à révoquer (32 caractères hexadécimaux) :");
        if (key) { await api(`/admin/keys/${encodeURIComponent(key)}/revoke`, { method: "POST" }); panels.clients(); }
      }],
      ["Quotas", async () => {
        const rpm = Number(prompt("Requêtes par minute", row.rpm));
        const daily = Number(prompt("Requêtes par jour", row.daily));
        const concurrency = Number(prompt("Requêtes modèle simultanées", row.concurrency));
        if (rpm && daily && concurrency) {
          await api("/admin/clients/" + row.id, { method: "PUT",
            body: { scopes: row.scopes.split(" "), rpm, daily, concurrency } });
          panels.clients();
        }
      }],
      [row.status === "active" ? "Suspendre" : "Réactiver", async () => {
        await api(`/admin/clients/${row.id}/status`, { method: "PATCH",
          body: { status: row.status === "active" ? "suspended" : "active" } });
        panels.clients();
      }],
      ["Révoquer", async () => {
        if (confirm(`Révoquer définitivement « ${row.name} » et toutes ses clés ?`)) {
          await api(`/admin/clients/${row.id}/status`, { method: "PATCH", body: { status: "revoked" } });
          panels.clients();
        }
      }],
    ]);
  },

  async usage() {
    table("usage", [["client", "Client"], ["kind", "Type"], ["endpoint", "Route"], ["requests", "Requêtes"],
      ["refused", "Refusées"], ["errors", "Erreurs"], ["mean_ms", "Durée moy. (ms)"], [(u) => date(u.last), "Dernière"]],
      await api("/admin/usage"));
  },

  async audit() {
    table("audit", [[(a) => date(a.timestamp), "Date"], ["actor", "Acteur"], ["operation", "Opération"],
      ["target", "Cible"], ["result", "Résultat"]], await api("/admin/audit"));
  },
};

function showToken(token) {
  $("token-value").textContent = token;
  $("token").hidden = false;
}

let current = "overview";
function open(tab) {
  current = tab;
  for (const button of document.querySelectorAll("#tabs button")) button.classList.toggle("active", button.dataset.tab === tab);
  for (const panel of document.querySelectorAll("[data-panel]")) panel.hidden = panel.dataset.panel !== tab;
  panels[tab]().catch(error => { $("client-error").textContent = error.message; });
}

function showLogin() {
  $("login").hidden = false;
  $("tabs").hidden = $("app").hidden = $("who").hidden = true;
}

async function start() {
  try {
    const me = await api("/admin/whoami");
    $("who-name").textContent = me.client;
    $("login").hidden = true;
    $("tabs").hidden = $("app").hidden = $("who").hidden = false;
    open(current);
  } catch (error) {
    showLogin();
  }
}

document.addEventListener("DOMContentLoaded", () => {
  $("login-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("login-error").textContent = "";
    const key = $("login-key").value.trim();
    $("login-key").value = "";
    try {
      const session = await fetch("/admin/session", { method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" }, body: JSON.stringify({ key }) });
      const data = await session.json().catch(() => ({}));
      if (!session.ok) throw new Error(data.error || "Connexion refusée");
      state.csrf = data.csrf;
      sessionStorage.setItem("bm_csrf", data.csrf);
      start();
    } catch (error) {
      $("login-error").textContent = error.message;
    }
  });
  $("logout").addEventListener("click", async () => {
    await api("/admin/session", { method: "DELETE" }).catch(() => null);
    sessionStorage.removeItem("bm_csrf");
    showLogin();
  });
  for (const button of document.querySelectorAll("#tabs button")) button.addEventListener("click", () => open(button.dataset.tab));
  $("refresh").addEventListener("click", () => open("overview"));
  $("doc-filter").addEventListener("submit", (event) => { event.preventDefault(); state.docOffset = 0; open("documents"); });
  $("doc-next").addEventListener("click", () => { state.docOffset += 50; open("documents"); });
  $("doc-prev").addEventListener("click", () => { state.docOffset = Math.max(0, state.docOffset - 50); open("documents"); });
  $("token-hide").addEventListener("click", () => { $("token-value").textContent = ""; $("token").hidden = true; });
  $("client-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    $("client-error").textContent = "";
    const form = new FormData(event.target);
    const body = { name: form.get("name"), owner: form.get("owner"), kind: form.get("kind"),
      rpm: Number(form.get("rpm")), daily: Number(form.get("daily")), concurrency: Number(form.get("concurrency")),
      scopes: form.getAll("scopes") };
    if (body.kind === "admin") body.scopes = ["admin"];
    try {
      const created = await api("/admin/clients", { method: "POST", body });
      showToken(created.key.token);
      event.target.reset();
      panels.clients();
    } catch (error) {
      $("client-error").textContent = error.message;
    }
  });
  start();
});
