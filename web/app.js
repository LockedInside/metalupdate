/* MetalUpdate — logique de l'interface */
"use strict";

const $ = (sel) => document.querySelector(sel);

const state = {
  root: null,
  exclusions: [],
  artists: [], // résultats de la dernière comparaison
  scanning: false,
};

/* ---------------- Utilitaires API ---------------- */
async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  let data = {};
  try { data = await res.json(); } catch { /* réponse vide */ }
  if (!res.ok) throw new Error(data.error || `Erreur HTTP ${res.status}`);
  return data;
}

const post = (path, body) =>
  api(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body || {}),
  });

const esc = (s) =>
  String(s ?? "").replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));

/* ---------------- Configuration ---------------- */
function renderExclusions() {
  const box = $("#exclusions");
  box.innerHTML = "";
  for (const e of state.exclusions) {
    const chip = document.createElement("span");
    chip.className = "chip";
    const label = document.createElement("span");
    label.textContent = e;
    const rm = document.createElement("button");
    rm.textContent = "✕";
    rm.title = "Retirer l'exclusion";
    rm.addEventListener("click", async () => {
      state.exclusions = state.exclusions.filter((x) => x !== e);
      await post("/api/exclusions", { exclusions: state.exclusions });
      renderExclusions();
    });
    chip.append(label, rm);
    box.appendChild(chip);
  }
}

async function applyRoot(path) {
  if (!path) return;
  const res = await post("/api/root", { path });
  state.root = res.root;
  $("#rootPath").value = res.root;
  // Attendu de l'utilisateur : appliquer le dossier lance la comparaison.
  if (!state.scanning) startScan();
}

async function bindConfig() {
  $("#btnPick").addEventListener("click", async () => {
    const btn = $("#btnPick");
    btn.disabled = true;
    try {
      const res = await post("/api/picker", {});
      if (res.path) await applyRoot(res.path);
    } catch (e) {
      alert(e.message);
    } finally {
      btn.disabled = false;
    }
  });

  $("#btnApplyRoot").addEventListener("click", async () => {
    try {
      await applyRoot($("#rootPath").value.trim());
    } catch (e) {
      alert(e.message);
    }
  });

  const addExclusion = async () => {
    const input = $("#exclusionInput");
    // Plusieurs exclusions possibles, séparées par des virgules.
    const parts = input.value.split(",").map((s) => s.trim()).filter(Boolean);
    if (!parts.length) return;
    for (const value of parts) {
      if (!state.exclusions.includes(value)) state.exclusions.push(value);
    }
    input.value = "";
    await post("/api/exclusions", { exclusions: state.exclusions });
    renderExclusions();
  };
  $("#btnAddExclusion").addEventListener("click", addExclusion);
  $("#exclusionInput").addEventListener("keydown", (e) => {
    if (e.key === "Enter") addExclusion();
  });

  $("#btnScan").addEventListener("click", startScan);
  $("#btnHealth").addEventListener("click", checkHealth);
}

/* ---------------- Scan ---------------- */
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

function setScanStatus(html, opts = {}) {
  const { spinner = false, progress = null } = opts;
  const box = $("#scanStatus");
  box.classList.remove("hidden");
  const bar =
    progress === null
      ? ""
      : `<div class="progress${progress < 0 ? " indeterminate" : ""}"><div class="progress-fill"></div></div>`;
  box.innerHTML =
    `<div class="scan-status-line">${spinner ? '<span class="spinner"></span>' : ""}${html}</div>` +
    bar;
  if (progress !== null && progress >= 0) {
    const pct = Math.max(0, Math.min(100, Math.round(progress * 100)));
    box.querySelector(".progress-fill").style.width = pct + "%";
  }
}

/* ---------- Pré-vol MusicBrainz ---------- */
async function checkHealth() {
  const btn = $("#btnHealth");
  btn.disabled = true;
  setScanStatus("Vérification de l'état de MusicBrainz…", { spinner: true });
  try {
    renderHealth(await api("/api/health"));
  } catch (e) {
    setScanStatus(`Vérification impossible : ${esc(e.message)}`);
  } finally {
    btn.disabled = false;
  }
}

function renderHealth(health) {
  const box = $("#scanStatus");
  const icon =
    health.status === "ok" ? "✅" : health.status === "busy" ? "⚠️" : "❌";
  box.classList.remove("hidden");
  box.innerHTML =
    `<div class="scan-status-line health-${esc(health.status)}">` +
    `${icon} ${esc(health.message)}</div>`;
}

async function startScan(resume = false) {
  if (state.scanning) return;
  state.scanning = true;
  state.artists = [];
  renderResults();
  $("#btnScan").disabled = true;
  $("#btnHealth").disabled = true;
  setScanStatus("Lecture du dossier…", { spinner: true });

  if (!resume) {
    // Pré-vol : on vérifie l'état de MusicBrainz AVANT de lancer le scan,
    // pour ne pas rester des heures sur « 0/180 » si le serveur est saturé.
    setScanStatus("Vérification de l'état de MusicBrainz…", { spinner: true });
    let health = null;
    try {
      health = await api("/api/health");
    } catch {
      /* liaison locale en échec : on ne bloque pas, le scan essaiera quand même */
    }
    if (health) renderHealth(health);
    if (health && health.status !== "ok") {
      if (!confirm(`${health.message}\n\nLancer la comparaison quand même ?`)) {
        state.scanning = false;
        $("#btnScan").disabled = false;
        $("#btnHealth").disabled = false;
        return;
      }
      setScanStatus("Lancement de la comparaison…", { spinner: true });
    }
    try {
      await post("/api/scan", {});
    } catch (e) {
      finishScan(null, e.message);
      return;
    }
  }

  let idleRetries = 0;
  let netErrors = 0;
  for (;;) {
    let scan;
    try {
      scan = await api("/api/scan");
      netErrors = 0;
    } catch {
      // Erreur réseau : le serveur est probablement redémarré.
      // On n'attend pas indéfiniment, on signale après 4 échecs.
      netErrors += 1;
      if (netErrors > 4) {
        finishScan(
          null,
          "Liaison avec MetalUpdate perdue (application fermée ou redémarrée ?). " +
            "Relance MetalUpdate puis « Lancer la comparaison »."
        );
        return;
      }
      await sleep(1200);
      continue;
    }
    if (scan.status === "idle") {
      // Le serveur qui répond n'a pas reçu notre POST (instance redémarrée,
      // onglet orphelin, double instance…). On relance le scan côté serveur.
      idleRetries += 1;
      if (idleRetries > 2) {
        finishScan(
          null,
          "Aucun scan en cours côté serveur après 3 tentatives. " +
            "Ferme toute autre fenêtre MetalUpdate (Gestionnaire des tâches) et relance."
        );
        return;
      }
      setScanStatus("Relance du scan côté serveur…", { spinner: true });
      try {
        await post("/api/scan", {});
      } catch (e) {
        finishScan(null, e.message);
        return;
      }
      continue;
    }
    if (scan.status !== "running") {
      finishScan(scan);
      return;
    }
    const label =
      scan.total > 0
        ? `${esc(scan.current ?? "…")} — ${scan.done}/${scan.total} artiste(s) traité(s)`
        : "Lecture du dossier local…";
    // progress = -1 → barre indéterminée (total inconnu pendant la lecture)
    const pct = scan.total > 0 ? scan.done / scan.total : -1;
    setScanStatus(label, { spinner: true, progress: pct });
    renderResults(scan); // les cartes d'artistes apparaissent au fil de l'eau
    await sleep(1000);
  }
}

function finishScan(scan, error) {
  state.scanning = false;
  $("#btnScan").disabled = false;
  $("#btnHealth").disabled = false;
  if (error || (scan && scan.status === "error")) {
    setScanStatus(`Échec : ${esc(error || (scan && scan.error) || "erreur inconnue")}`);
    state.artists = (scan && scan.artists) || [];
    renderResults(scan || null);
    return;
  }
  state.artists = (scan && scan.artists) || [];
  const missing = state.artists.reduce((n, a) => n + (a.missingCount || 0), 0);
  setScanStatus(
    `Terminé en ${esc(scan ? scan.elapsed : "?")} s — ${state.artists.length} artistes, ` +
      `<strong>${missing}</strong> album(s) manquant(s).`
  );
  renderResults(scan || null);
}

/* ---------------- Résultats ---------------- */
function artistCard(a) {
  const card = document.createElement("div");
  card.className = `artist ${esc(a.status)}`;

  const dbLabel = a.dbName
    ? `${esc(a.dbName)}${a.dbCountry ? " (" + esc(a.dbCountry) + ")" : ""}`
    : esc(a.name);
  const localLabel = a.localCount === 1 ? "1 album local" : `${a.localCount} albums locaux`;

  let counts;
  if (a.status === "not-found" || a.status === "error") {
    counts = `<span class="none">${esc(a.status === "error" ? "erreur" : "non reconnu")}</span>`;
  } else {
    counts =
      `<span class="ok">${a.foundCount} trouvé(s)</span>` +
      (a.missingCount
        ? `<span class="missing">${a.missingCount} manquant(s)</span>`
        : `<span class="none">complet</span>`);
  }

  card.innerHTML = `
    <div class="artist-head">
      <div class="grow">
        <h3>${esc(a.name)}</h3>
        <div class="meta">${dbLabel} · ${localLabel}</div>
      </div>
      <div class="counts">${counts}</div>
      <div class="actions">
        <button class="small act-exclude" title="Ignorer ce dossier au prochain scan">Exclure</button>
        <button class="chevron" title="Détails">▾</button>
      </div>
    </div>
    <div class="artist-body hidden"></div>`;

  const body = card.querySelector(".artist-body");
  card.querySelector(".artist-head").addEventListener("click", (e) => {
    if (e.target.closest("button")) return;
    body.classList.toggle("hidden");
  });
  card.querySelector(".act-exclude").addEventListener("click", (e) => {
    e.stopPropagation();
    excludeArtist(a);
  });

  buildBody(body, a);
  return card;
}

function ulClass(items, cls) {
  const ul = document.createElement("ul");
  if (!items.length) {
    const li = document.createElement("li");
    li.innerHTML = `<span class="t" style="opacity:.5">—</span>`;
    ul.appendChild(li);
    return ul;
  }
  for (const it of items) {
    const li = document.createElement("li");
    li.className = cls;
    const t = document.createElement("div");
    const span = document.createElement("span");
    span.className = "t";
    span.textContent = it.title;
    if (it.matchedLocal) {
      const p = document.createElement("span");
      p.className = "path";
      p.textContent = it.matchedLocal;
      span.appendChild(p);
    }
    t.appendChild(span);
    const y = document.createElement("span");
    y.className = "y";
    y.textContent = it.year || "?";
    li.append(t, y);
    ul.appendChild(li);
  }
  return ul;
}

function buildBody(body, a) {
  body.innerHTML = "";

  if (a.status === "not-found" || a.status === "ambiguous") {
    const panel = document.createElement("div");
    panel.className = "status-panel";
    const msg = document.createElement("p");
    msg.className = "msg";
    msg.textContent =
      a.status === "not-found"
        ? "Artiste non reconnu dans MusicBrainz : indique le nom à rechercher ou choisis un des résultats ci-dessous."
        : "Plusieurs artistes possibles : choisis le bon pour continuer.";
    panel.appendChild(msg);

    // Recherche manuelle
    const row = document.createElement("div");
    row.className = "search-row";
    const input = document.createElement("input");
    input.type = "text";
    input.placeholder = "Nom de l'artiste dans MusicBrainz…";
    input.value = a.status === "not-found" ? a.name : "";
    const btn = document.createElement("button");
    btn.textContent = "Rechercher";
    const list = document.createElement("div");
    list.className = "cand-list";
    row.append(input, btn);
    panel.append(row, list);

    const renderCands = (artists) => {
      list.innerHTML = "";
      for (const c of artists) {
        const line = document.createElement("div");
        line.className = "cand";
        const who = document.createElement("div");
        who.className = "who";
        who.innerHTML =
          `${esc(c.name)}` +
          `<small>${[c.country, c.disambiguation, c.score ? "score " + c.score : ""]
            .filter(Boolean)
            .map(esc)
            .join(" · ")}</small>`;
        const pick = document.createElement("button");
        pick.className = "small";
        pick.textContent = "Choisir";
        pick.addEventListener("click", async () => {
          pick.disabled = true;
          try {
            const updated = await post("/api/artist/choose", { name: a.name, mbid: c.mbid });
            const idx = state.artists.findIndex((x) => x.name === a.name);
            state.artists[idx] = updated;
            renderResults();
          } catch (e) {
            alert(e.message);
            pick.disabled = false;
          }
        });
        line.append(who, pick);
        list.appendChild(line);
      }
      if (!artists.length) list.innerHTML = '<span class="t" style="opacity:.5">Aucun résultat.</span>';
    };

    btn.addEventListener("click", async () => {
      btn.disabled = true;
      try {
        const res = await post("/api/artist/search", { query: input.value.trim() });
        renderCands(res.artists);
      } catch (e) {
        list.innerHTML = "";
        alert(e.message);
      } finally {
        btn.disabled = false;
      }
    });
    if (a.candidates && a.candidates.length) renderCands(a.candidates);
    body.appendChild(panel);
    return;
  }

  if (a.status === "error") {
    const panel = document.createElement("div");
    panel.className = "status-panel error";
    panel.innerHTML = `<p class="msg">Erreur : ${esc(a.error || "inconnue")}</p>`;
    body.appendChild(panel);
    return;
  }

  if (a.status === "empty-db") {
    const panel = document.createElement("div");
    panel.className = "status-panel";
    panel.innerHTML =
      `<p class="msg">Aucun album studio trouvé dans MusicBrainz pour « ${esc(a.dbName || a.name)} ». ` +
      `Cet artiste n'a peut-être pas de discographie studio enregistrée.</p>`;
    body.appendChild(panel);
  }

  const col = (title, items, cls) => {
    const div = document.createElement("div");
    const h4 = document.createElement("h4");
    h4.textContent = title;
    div.append(h4, ulClass(items, cls));
    return div;
  };
  body.appendChild(col(`✓ Albums trouvés (${a.foundCount})`, a.found, "found"));
  body.appendChild(col(`✗ Manquants (${a.missingCount})`, a.missing, "miss"));
  if (a.extras && a.extras.length) {
    body.appendChild(col(`◌ Dans ta collection, pas dans la base (${a.extras.length})`, a.extras, "extra"));
  }
}

function excludeArtist(a) {
  if (!state.exclusions.includes(a.relPath)) state.exclusions.push(a.relPath);
  post("/api/exclusions", { exclusions: state.exclusions })
    .then((res) => {
      state.exclusions = res.exclusions;
      renderExclusions();
      state.artists = state.artists.filter((x) => x.name !== a.name);
      renderResults();
    })
    .catch((e) => alert(e.message));
}

function renderResults(scan) {
  const box = $("#results");
  box.innerHTML = "";
  const artists = (scan && scan.artists) || state.artists;

  if (!artists.length) {
    if (!state.scanning) {
      const p = document.createElement("div");
      p.className = "empty";
      p.textContent = "Lance une comparaison pour voir tes albums manquants.";
      box.appendChild(p);
    }
    return;
  }

  const head = document.createElement("div");
  head.className = "results-head";
  const totalMissing = artists.reduce((n, a) => n + (a.missingCount || 0), 0);
  head.innerHTML =
    `<h2>Artistes (${artists.length})</h2>` +
    `<div class="summary">${totalMissing} album(s) manquant(s) au total</div>`;
  box.appendChild(head);

  const sorted = [...artists].sort((x, y) => {
    const s = (x.status === "not-found" || x.status === "error") - (y.status === "not-found" || y.status === "error");
    if (s) return s;
    if ((y.missingCount || 0) !== (x.missingCount || 0))
      return (y.missingCount || 0) - (x.missingCount || 0);
    return x.name.localeCompare(y.name, "fr");
  });
  for (const a of sorted) box.appendChild(artistCard(a));
}

/* ---------------- Derniers résultats ---------------- */
async function restoreLastScan() {
  let ls;
  try {
    ls = await api("/api/last_scan");
  } catch {
    return;
  }
  if (!ls || !ls.artists || !ls.artists.length) return;

  state.artists = ls.artists;
  renderResults();

  const when = new Date(ls.saved_at * 1000).toLocaleString("fr-FR", {
    day: "numeric",
    month: "short",
    hour: "2-digit",
    minute: "2-digit",
  });
  const missing = state.artists.reduce((n, a) => n + (a.missingCount || 0), 0);
  let message;
  if (ls.status === "error") {
    message =
      `⏹ Dernier scan arrêté le ${when} : ${esc(ls.error || "erreur inconnue")} ` +
      `(${ls.artists.length} artiste(s) traité(s)). Clique sur « Lancer la comparaison » pour mettre à jour.`;
  } else {
    message =
      `💾 Derniers résultats du ${when} — ${state.artists.length} artiste(s), ` +
      `<strong>${missing}</strong> album(s) manquant(s). ` +
      `Clique sur « Lancer la comparaison » pour mettre à jour.`;
  }
  if (ls.root && state.root && ls.root !== state.root) {
    message += ` <span style="opacity:.7">(résultats du dossier ${esc(ls.root)})</span>`;
  }
  const box = $("#scanStatus");
  box.classList.remove("hidden");
  box.innerHTML = `<div class="scan-status-line last-scan">${message}</div>`;
}

/* ---------------- Init ---------------- */
(async function init() {
  bindConfig();
  try {
    const s = await api("/api/state");
    state.root = s.root;
    state.exclusions = s.exclusions || [];
    if (s.root) $("#rootPath").value = s.root;
    renderExclusions();
    if (s.scan && s.scan.status === "running") {
      startScan(true); // reprend le suivi sans relancer le scan
    } else if (s.scan && s.scan.status !== "idle") {
      finishScan(s.scan);
    } else {
      // Aucun scan en mémoire : on redonne les derniers résultats
      // enregistrés, pour ne pas repartir d'une page blanche.
      restoreLastScan();
    }
  } catch {
    /* premier lancement : rien à restaurer */
  }
})();
