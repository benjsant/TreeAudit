// TreeAudit — minimal JavaScript. File names are untrusted: only textContent is
// used, never innerHTML. State-changing requests carry the CSRF header.
"use strict";

const CSRF_HEADERS = { "Content-Type": "application/json", "X-TreeAudit-Request": "1" };

async function post(url, body) {
  const response = await fetch(url, {
    method: "POST",
    headers: CSRF_HEADERS,
    body: JSON.stringify(body),
    credentials: "same-origin",
  });
  let data = {};
  try {
    data = await response.json();
  } catch (error) {
    data = {};
  }
  if (!response.ok) {
    throw new Error(typeof data.detail === "string" ? data.detail : "requête refusée");
  }
  return data;
}

function showError(scope, message) {
  const target = scope?.querySelector("[data-error]");
  if (target) {
    target.textContent = message;
    target.hidden = false;
  }
}

// One decimal, with the French decimal comma, as decimal() in core/sizes.py.
function decimal(value) {
  return value.toFixed(1).replace(".", ",");
}

// Invisible characters of a name written as escapes, as visible() in shellcmd.py.
const INVISIBLE = /[\x00-\x1f\x7f-\x9f\u061c\u200e\u200f\u202a-\u202e\u2066-\u2069]/g;

function visible(text) {
  return text.replace(INVISIBLE, (char) => {
    const code = char.charCodeAt(0);
    return code < 0x100 ? `\\x${code.toString(16).padStart(2, "0")}` : `\\u${code.toString(16).padStart(4, "0")}`;
  });
}

function humanSize(bytes) {
  const units = ["o", "Kio", "Mio", "Gio", "Tio"];
  let value = bytes;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return unit === 0 ? `${value} o` : `${decimal(value)} ${units[unit]}`;
}

// --- starting jobs -------------------------------------------------------------------

// The job page follows the job just started: once it ends, even before the
// page saw it running, it goes to its result. Without that number (an old job
// met again later), a finished job stays on screen.
function followJob(started) {
  const id = started?.job?.id;
  const query = Number.isSafeInteger(id) ? `?suivre=${encodeURIComponent(id)}` : "";
  window.location.assign(`/jobs/current${query}`);
}

function setupStartButtons() {
  for (const button of document.querySelectorAll("[data-start-scan]")) {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        followJob(await post("/api/scans", { root_id: button.dataset.root, subpath: button.dataset.path }));
      } catch (error) {
        showError(button.closest(".actions, .choice"), error.message);
        button.disabled = false;
      }
    });
  }
  for (const button of document.querySelectorAll("[data-start-photo-dates]")) {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        // The page's adjustments come back with the result (checked by the server).
        const started = await post(`/api/scans/${encodeURIComponent(button.dataset.scan)}/photo-dates`, {
          dir: Number(button.dataset.dir),
          query: window.location.search.replace(/^\?/, ""),
        });
        followJob(started);
      } catch (error) {
        showError(button.closest(".actions, .choice"), error.message);
        button.disabled = false;
      }
    });
  }
  for (const button of document.querySelectorAll("[data-start-dupes]")) {
    button.addEventListener("click", async () => {
      button.disabled = true;
      try {
        const started = await post(`/api/scans/${encodeURIComponent(button.dataset.scan)}/dupes`, {
          micro: button.dataset.micro === "1",
        });
        followJob(started);
      } catch (error) {
        showError(button.closest(".actions, .choice"), error.message);
        button.disabled = false;
      }
    });
  }
}

// --- archives ------------------------------------------------------------------------------

function setupArchiveButtons() {
  for (const button of document.querySelectorAll("[data-start-archive]")) {
    button.addEventListener("click", async () => {
      const question =
        `Créer une archive vérifiée de « ${button.dataset.name} » dans ${button.dataset.where} ?\n\n` +
        "Le dossier d'origine ne sera pas modifié.";
      if (!window.confirm(question)) return;
      button.disabled = true;
      const body = button.dataset.root
        ? { root_id: button.dataset.root, subpath: button.dataset.path }
        : {};
      try {
        followJob(await post(button.dataset.endpoint, body));
      } catch (error) {
        showError(button.closest(".actions, .choice"), error.message);
        button.disabled = false;
      }
    });
  }
}

const ARCHIVE_STAGES = {
  preparing: "Préparation",
  writing: "Écriture",
  verifying: "Vérification",
  done: "Terminé",
};

// The counters of the current stage: the files read at least once are all
// counted after the first stage, while the longest reads are still to come.
function dupesProgress(p) {
  if (!p.stage) return `${p.candidates.toLocaleString("fr-FR")} fichiers à comparer`;
  let text = p.stage;
  if (p.stage_total) {
    text += ` : ${p.stage_done.toLocaleString("fr-FR")} / ${p.stage_total.toLocaleString("fr-FR")} fichiers`;
  }
  if (p.stage_bytes_total) {
    text += ` · ${humanSize(p.stage_bytes_done)} lus sur ${humanSize(p.stage_bytes_total)}`;
  } else {
    text += ` (${humanSize(p.bytes_read)} lus en tout)`;
  }
  return text;
}

function datesProgress(p) {
  const count = (n) => n.toLocaleString("fr-FR");
  if (!p.stage) return `${count(p.total)} photos et vidéos dans ce dossier`;
  let text = `${p.stage} : ${count(p.stage_done)} / ${count(p.stage_total)} fichiers`;
  if (p.dated) text += ` · ${count(p.dated)} datées`;
  if (p.reused) text += ` · ${count(p.reused)} déjà lues`;
  return text;
}

function archiveProgress(p) {
  const stage = ARCHIVE_STAGES[p.stage] || p.stage;
  if (p.stage === "preparing") {
    return `${stage} : ${p.entries_total.toLocaleString("fr-FR")} éléments trouvés`;
  }
  if (p.stage === "verifying") {
    return `${stage} : ${humanSize(p.bytes_verified)} relus sur ${humanSize(p.bytes_read)}`;
  }
  return (
    `${stage} : ${p.entries_done.toLocaleString("fr-FR")} / ` +
    `${p.entries_total.toLocaleString("fr-FR")} éléments ` +
    `(${humanSize(p.bytes_read)} / ${humanSize(p.bytes_total)})`
  );
}

const ARCHIVE_TITLES = {
  complete: "✔ Archive complète et vérifiée",
  incomplete: "⚠ Archive INCOMPLÈTE (vérifiée, mais il manque des éléments)",
  cancelled: "Archivage annulé : rien n'a été conservé",
  failed: "✘ Archivage échoué : rien n'a été conservé",
};

function showArchiveResult(job) {
  const box = document.querySelector("[data-archive-result]");
  if (!box || !job.archive) return;
  const field = (name) => box.querySelector(`[data-field="${name}"]`);
  const result = job.archive;
  field("archive-title").textContent = ARCHIVE_TITLES[job.status] || job.status;
  field("archive-path").textContent = visible(result.path || "");
  const details = [];
  if (result.verified) {
    details.push(
      `${result.entries.toLocaleString("fr-FR")} éléments, ${humanSize(result.bytes_read)} lus, ` +
        `archive de ${humanSize(result.archive_size)}`,
    );
  }
  if (result.failure) details.push(`Cause : ${result.failure}`);
  field("archive-details").textContent = details.join(" · ");
  const advice = field("archive-advice");
  advice.hidden = job.status !== "incomplete";
  advice.textContent = "Ne supprime pas l'original en te fiant à cette archive : regarde d'abord ce qui manque.";
  field("archive-same-disk").hidden = !(result.same_disk && result.path);
  const problems = field("archive-problems");
  problems.replaceChildren();
  for (const problem of result.problems) {
    const item = document.createElement("li");
    item.textContent = `${visible(problem.path)} : ${problem.message}`;
    problems.append(item);
  }
  const hidden = result.problem_count - result.problems.length;
  if (hidden > 0) {
    const item = document.createElement("li");
    item.textContent = `… et ${hidden.toLocaleString("fr-FR")} autres`;
    problems.append(item);
  }
  field("archive-problems-title").textContent = `Éléments manquants ou incertains (${result.problem_count})`;
  field("archive-problems-box").hidden = result.problem_count === 0;
  field("archive-problems-box").open = job.status === "incomplete";
  box.hidden = false;
}

// --- following a job -------------------------------------------------------------------

function setupJobMonitor() {
  const monitor = document.querySelector("[data-job-monitor]");
  if (!monitor) return;
  const field = (name) => monitor.querySelector(`[data-field="${name}"]`);
  const cancel = monitor.querySelector("[data-cancel-job]");

  cancel?.addEventListener("click", async () => {
    cancel.disabled = true;
    try {
      await post("/api/jobs/current/cancel", {});
    } catch (error) {
      field("error").textContent = error.message;
      field("error").hidden = false;
    }
  });

  let wasRunning = false;
  const followed = Number(new URLSearchParams(window.location.search).get("suivre"));

  async function refresh() {
    let data;
    try {
      const response = await fetch("/api/jobs/current", { credentials: "same-origin" });
      data = await response.json();
    } catch (error) {
      setTimeout(refresh, 2000);
      return;
    }
    const job = data.job;
    if (!job) return;
    field("label").textContent = visible(job.label);
    field("elapsed").textContent = decimal(job.elapsed);
    const p = job.progress;
    if (job.kind === "scan") {
      field("progress").textContent = `${p.entries.toLocaleString("fr-FR")} éléments vus`;
      field("current").textContent = p.current_dir ? visible(p.current_dir) : "–";
    } else if (job.kind === "compact") {
      field("progress").textContent = "Compactage de l'index…";
      field("current").textContent = "";
    } else if (job.kind === "photo_dates") {
      field("progress").textContent = datesProgress(p);
      field("current").textContent = p.errors ? `${p.errors} fichier(s) illisible(s)` : "–";
    } else if (job.kind === "archive") {
      field("progress").textContent = archiveProgress(p);
      field("current").textContent = p.problems ? `${p.problems} élément(s) à signaler` : "";
    } else {
      field("progress").textContent = dupesProgress(p);
      field("current").textContent = "–";
    }
    if (job.running) {
      wasRunning = true;
      field("state").textContent = job.cancel_requested ? "annulation en cours…" : "en cours";
      setTimeout(refresh, 1000);
      return;
    }
    // A search or a reading that broke (a disk unplugged: D-074) says why and
    // stays on screen, like a job that could not start.
    const broke = (job.kind === "dupes" || job.kind === "photo_dates") && job.status === "failed";
    const problem = job.error || (broke ? job.failure || "la tâche s'est arrêtée" : null);
    field("state").textContent = problem ? "échec" : "terminé";
    if (cancel) cancel.hidden = true;
    // The banner written when the page loaded no longer holds.
    const banner = document.querySelector("[data-running-banner]");
    if (banner) banner.hidden = true;
    if (problem) {
      field("error").textContent = problem;
      field("error").hidden = false;
    }
    if (job.kind === "archive") {
      showArchiveResult(job);
      return;
    }
    const link = field("result");
    let target = null;
    if (job.kind === "scan" && job.scan_id) {
      target = `/scans/${encodeURIComponent(job.scan_id)}`;
    } else if (job.kind === "dupes" && job.run_id) {
      target = `/dupes/${encodeURIComponent(job.run_id)}`;
    } else if (
      (job.kind === "compact" || job.kind === "photo_dates") &&
      job.result_url &&
      (job.result_url.startsWith("/scans/") || job.result_url.startsWith("/?"))
    ) {
      target = job.result_url;
    }
    if (target) {
      link.href = target;
      link.hidden = false;
      // A finished job goes straight to its result; an error stays on screen.
      if (!problem && (wasRunning || job.id === followed)) {
        // "Back" from the result then shows this page, not the result again.
        window.history.replaceState(null, "", "/jobs/current");
        window.location.assign(target);
      }
    }
  }
  refresh();
}

// --- basket (D-036) ------------------------------------------------------------------------
// The basket holds entry numbers only, per analysis, in this browser. Paths are
// always read back from the index by the server.

const BASKET_LIMIT = 100000;
const memoryBaskets = new Map();
let basketPersistent = true;

function basketKey(scan) {
  return `treeaudit-basket-${scan}`;
}

function readBasket(scan) {
  try {
    const raw = window.localStorage.getItem(basketKey(scan));
    const list = raw ? JSON.parse(raw) : [];
    if (Array.isArray(list)) return new Set(list.filter((n) => Number.isSafeInteger(n) && n > 0));
  } catch (error) {
    basketPersistent = false;
  }
  return new Set(memoryBaskets.get(scan) || []);
}

function writeBasket(scan, entries) {
  const list = [...entries].slice(0, BASKET_LIMIT);
  memoryBaskets.set(scan, list);
  try {
    window.localStorage.setItem(basketKey(scan), JSON.stringify(list));
  } catch (error) {
    basketPersistent = false;
  }
}

function setupBasket() {
  const bar = document.querySelector("[data-basket-bar]");
  if (!bar) return;
  const scan = bar.dataset.scan;
  const boxes = () => [...document.querySelectorAll("[data-basket-item]")];

  function refresh() {
    const entries = readBasket(scan);
    bar.querySelector("[data-basket-count]").textContent = entries.size.toLocaleString("fr-FR");
    for (const box of boxes()) box.checked = entries.has(Number(box.value));
    if (!basketPersistent) {
      bar.querySelector("[data-basket-count]").textContent +=
        " (ce navigateur ne garde pas le panier d'une page à l'autre)";
    }
  }

  function change(updates) {
    const entries = readBasket(scan);
    for (const [entry, wanted] of updates) {
      if (wanted) entries.add(entry);
      else entries.delete(entry);
    }
    writeBasket(scan, entries);
    refresh();
  }

  for (const box of boxes()) {
    box.addEventListener("change", () => change([[Number(box.value), box.checked]]));
  }
  for (const button of document.querySelectorAll("[data-basket-page]")) {
    button.addEventListener("click", () => {
      const wanted = button.dataset.basketPage === "add";
      change(boxes().map((box) => [Number(box.value), wanted]));
    });
  }
  window.addEventListener("storage", refresh);
  refresh();
}

function setupBasketView() {
  const view = document.querySelector("[data-basket-view]");
  if (!view) return;
  const scan = view.dataset.scan;
  const status = view.querySelector("[data-basket-status]");
  const list = view.querySelector("[data-basket-list]");
  const notes = view.querySelector("[data-basket-notes]");
  const filled = view.querySelectorAll("[data-basket-filled]");

  function note(text) {
    const item = document.createElement("li");
    item.textContent = text;
    notes.append(item);
  }

  async function load() {
    list.replaceChildren();
    notes.replaceChildren();
    const entries = readBasket(scan);
    for (const part of filled) part.hidden = entries.size === 0;
    if (entries.size === 0) {
      status.textContent = "Le panier est vide : coche des fichiers ou des dossiers dans l'explorateur.";
      return;
    }
    let data;
    try {
      data = await post(`/api/scans/${encodeURIComponent(scan)}/basket`, { entries: [...entries] });
    } catch (error) {
      status.textContent = `Impossible de lire le panier : ${error.message}`;
      return;
    }
    if (data.unknown.length) {
      for (const entry of data.unknown) entries.delete(entry);
      writeBasket(scan, entries);
      note(`${data.unknown.length} élément(s) introuvables dans cette analyse ont été retirés.`);
    }
    if (data.root_refused) note("Le dossier analysé entier n'est jamais proposé : il est ignoré.");
    if (data.covered.length) {
      note(`${data.covered.length} élément(s) sont déjà compris dans un dossier du panier.`);
    }
    for (const item of data.items) {
      const row = document.createElement("li");
      row.className = "item";
      const line = document.createElement("div");
      line.className = "item-main";
      const text = document.createElement("span");
      text.className = "item-text";
      const name = document.createElement("strong");
      name.className = "path";
      name.textContent = `${item.kind === "dir" ? "📁" : item.kind === "symlink" ? "🔗" : "📄"} ${visible(item.path)}`;
      const size = document.createElement("span");
      size.className = "size";
      size.textContent = item.size === null ? " · taille inconnue" : ` · ${humanSize(item.size)}`;
      text.append(name, size);
      if (item.protection) {
        const warn = document.createElement("span");
        warn.className = "warn-text small";
        warn.textContent = ` · 🛡️ protégé (${item.protection})`;
        text.append(warn);
      }
      if (!item.readable) {
        const warn = document.createElement("span");
        warn.className = "error-text small";
        warn.textContent = " · nom non affichable sans risque : pas de commande possible";
        text.append(warn);
      }
      const remove = document.createElement("button");
      remove.type = "button";
      remove.className = "button small";
      remove.textContent = "Retirer";
      remove.addEventListener("click", () => {
        const current = readBasket(scan);
        current.delete(item.entry);
        writeBasket(scan, current);
        load();
      });
      line.append(text, remove);
      row.append(line);
      list.append(row);
    }
    const total = `${humanSize(data.total)}${data.unknown_size ? " au moins" : ""}`;
    status.textContent = `${data.items.length.toLocaleString("fr-FR")} élément(s), ${total} sur le disque.`;
    for (const part of filled) part.hidden = data.items.length === 0;
  }

  view.querySelector("[data-basket-clear]")?.addEventListener("click", () => {
    if (!window.confirm("Vider le panier ? Rien n'est supprimé sur le disque.")) return;
    writeBasket(scan, new Set());
    load();
  });
  load();
}

// --- selections and proposed commands -----------------------------------------------------

function setupCommandBuilders() {
  for (const builder of document.querySelectorAll("[data-command-builder]")) {
    const picks = () => [...builder.querySelectorAll("[data-pick]")];

    builder.querySelector("[data-select-band]")?.addEventListener("click", (event) => {
      const band = event.currentTarget.dataset.selectBand;
      for (const box of picks()) {
        if (!box.disabled) box.checked = box.dataset.band === band;
      }
    });
    builder.querySelector("[data-select-all-groups]")?.addEventListener("click", () => {
      for (const box of picks()) box.checked = !box.disabled && box.dataset.empty !== "1";
    });
    builder.querySelector("[data-select-none]")?.addEventListener("click", () => {
      for (const box of picks()) box.checked = false;
    });

    const output = builder.querySelector("[data-command-output]");
    const text = builder.querySelector("[data-command-text]");
    const warnings = builder.querySelector("[data-warnings]");
    const errorBox = builder.querySelector("[data-error]");

    builder.querySelector("[data-build-command]")?.addEventListener("click", async () => {
      errorBox.hidden = true;
      warnings.replaceChildren();
      const chosen =
        builder.dataset.kind === "basket"
          ? [...readBasket(builder.dataset.scan)]
          : picks().filter((box) => box.checked).map((box) => Number(box.dataset.pick));
      if (chosen.length === 0) {
        showError(builder, "Coche au moins un élément.");
        return;
      }
      const action = builder.querySelector('input[name="action"]:checked').value;
      const body = { action };
      if (builder.dataset.kind === "basket") {
        body.entries = chosen;
      } else if (builder.dataset.kind === "dupes" || builder.dataset.kind === "images") {
        body.groups = chosen;
        if (builder.dataset.version) body.version = builder.dataset.version;
        body.keep = {};
        for (const number of chosen) {
          const radio = builder.querySelector(`input[name="keep-${number}"]:checked`);
          if (radio && !radio.hasAttribute("data-default")) body.keep[number] = Number(radio.value);
        }
      } else {
        body.numbers = chosen;
        body.min_confidence = Number(builder.dataset.minConfidence || 30);
      }
      try {
        const data = await post(builder.dataset.endpoint, body);
        const notes = [];
        if (action === "delete") notes.push("⚠ Suppression DÉFINITIVE : préfère la corbeille si tu as un doute.");
        if (action === "archive") notes.push("⚠ Une archive sur le même disque que l'original n'est pas une vraie sauvegarde.");
        if (data.outside_green && data.outside_green.length) {
          notes.push(`⚠ Sélection hors du vert (${data.outside_green.join(", ")}) : vérifie ces éléments.`);
        }
        for (const path of data.skipped || []) notes.push(`⚠ Ignoré (nom non affichable sans risque) : ${visible(path)}`);
        for (const warning of data.warnings || []) notes.push(`⚠ ${visible(warning)}`);
        for (const note of notes) {
          const item = document.createElement("li");
          item.textContent = note;
          warnings.append(item);
        }
        text.textContent = data.command || "(aucune commande possible pour cette sélection)";
        builder.querySelector("[data-copy]").hidden = !data.command;
        output.hidden = false;
      } catch (error) {
        showError(builder, error.message);
      }
    });

    builder.querySelector("[data-copy]")?.addEventListener("click", async () => {
      const status = builder.querySelector("[data-copy-status]");
      try {
        await navigator.clipboard.writeText(text.textContent);
        status.textContent = "copié";
      } catch (error) {
        status.textContent = "copie impossible : sélectionne le texte à la main";
      }
    });
  }
}

// --- theme: auto (system), light or dark ---------------------------------------------------

const THEMES = [
  { value: "auto", label: "🌓 Auto", title: "Thème : suit le système" },
  { value: "light", label: "☀️ Clair", title: "Thème : clair" },
  { value: "dark", label: "🌙 Sombre", title: "Thème : sombre" },
];

function setupTheme() {
  const button = document.querySelector("[data-theme-toggle]");
  if (!button) return;
  const root = document.documentElement;
  const show = () => {
    const current = THEMES.find((t) => t.value === (root.dataset.theme || "auto"));
    button.textContent = current.label;
    button.title = `${current.title} (cliquer pour changer)`;
  };
  button.addEventListener("click", () => {
    const index = THEMES.findIndex((t) => t.value === (root.dataset.theme || "auto"));
    const next = THEMES[(index + 1) % THEMES.length].value;
    if (next === "auto") delete root.dataset.theme;
    else root.dataset.theme = next;
    try {
      if (next === "auto") window.localStorage.removeItem("treeaudit-theme");
      else window.localStorage.setItem("treeaudit-theme", next);
    } catch (error) {
      // Not remembered in this browser: the choice lasts for this page only.
    }
    show();
  });
  show();
}

// --- forgetting analyses: TreeAudit's own records only (D-043) ----------------------

function setupForget() {
  for (const button of document.querySelectorAll("[data-forget-scan]")) {
    button.addEventListener("click", async () => {
      const question =
        `Oublier l'analyse « ${button.dataset.name} » ?\n\n` +
        "Seul ce que TreeAudit a enregistré est effacé (index, doublons) : tes fichiers ne sont pas touchés.";
      if (!window.confirm(question)) return;
      button.disabled = true;
      try {
        await post(`/api/scans/${encodeURIComponent(button.dataset.forgetScan)}/forget`, {});
        button.closest("li")?.remove();
      } catch (error) {
        window.alert(error.message);
        button.disabled = false;
      }
    });
  }
  document.querySelector("[data-compact-index]")?.addEventListener("click", async (event) => {
    const button = event.currentTarget;
    button.disabled = true;
    try {
      followJob(await post("/api/index/compact", {}));
    } catch (error) {
      showError(button.closest(".actions"), error.message);
      button.disabled = false;
    }
  });
}

// Proposed sub-folders: shown only, applied by the user's click (D-050).
function setupSuggestions() {
  const accept = (button) => {
    const field = document.querySelector(`input[name="${CSS.escape(button.dataset.target)}"]`);
    if (!field) return;
    field.value = button.dataset.suggestion;
    button.classList.add("accepted");
    button.textContent = `✔ ${button.dataset.suggestion}`;
  };
  for (const button of document.querySelectorAll("[data-suggestion]")) {
    button.addEventListener("click", () => accept(button));
  }
  document.querySelector("[data-accept-all-suggestions]")?.addEventListener("click", () => {
    for (const button of document.querySelectorAll("[data-suggestion]")) accept(button);
  });
}

function setupCompactForms() {
  // Ranger: an unfolded category is sent along, so it stays unfolded.
  for (const band of document.querySelectorAll("details[data-unfold]")) {
    band.addEventListener("toggle", () => {
      const marker = band.querySelector(":scope > input[name=ouvert]");
      if (marker) marker.disabled = !band.open;
    });
  }
  for (const form of document.querySelectorAll("form[data-compact-query]")) {
    form.addEventListener("submit", () => {
      for (const field of form.querySelectorAll("input[type=text], select")) {
        const unchanged = field.value === "" || field.value === (field.dataset.default ?? null);
        if (unchanged) field.disabled = true;
      }
    });
  }
}

// --- quitting (native mode, no terminal: D-038) -------------------------------------------

function setupQuit() {
  const button = document.querySelector("[data-quit]");
  button?.addEventListener("click", async () => {
    const question = "Arrêter TreeAudit ? Une analyse ou une archive en cours sera annulée.";
    if (!window.confirm(question)) return;
    button.disabled = true;
    try {
      await post("/api/quit", {});
    } catch (error) {
      button.disabled = false;
      window.alert(error.message);
      return;
    }
    const main = document.querySelector("main");
    const notice = document.createElement("p");
    notice.className = "notice info";
    notice.textContent = "TreeAudit est arrêté. Tu peux fermer cet onglet.";
    main.replaceChildren(notice);
  });
}

// An image TreeAudit refused to show (modified since the analysis, not an
// image...) gets a short message instead of the browser's broken icon.
function setupPreviews() {
  const replace = (img) => {
    const note = document.createElement("span");
    note.className = "preview-failed muted small";
    note.textContent = "Aperçu impossible (modifiée, déplacée, ou pas une image)";
    img.replaceWith(note);
  };
  for (const img of document.querySelectorAll(".preview img, .gallery img")) {
    // A lazy image not loaded yet may also report no size: only the others are checked now.
    if (img.loading !== "lazy" && img.complete && img.naturalWidth === 0) replace(img);
    else img.addEventListener("error", () => replace(img), { once: true });
  }
}

document.addEventListener("DOMContentLoaded", () => {
  setupPreviews();
  setupTheme();
  setupQuit();
  setupCompactForms();
  setupSuggestions();
  setupForget();
  setupStartButtons();
  setupArchiveButtons();
  setupJobMonitor();
  setupCommandBuilders();
  setupBasket();
  setupBasketView();
});
