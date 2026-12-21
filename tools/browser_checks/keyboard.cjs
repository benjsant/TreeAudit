// Keyboard use (not shipped), in the Playwright image:
//   node keyboard.cjs <engine> <base url> <root label> [screenshot dir]
// 1. A journey with the keyboard only (Tab, Shift+Tab, Enter, Space):
//    analysis, duplicates search, one group ticked, command prepared (shown,
//    never run), theme switched.
// 2. Every page reachable by links (2 per route shape): Tab through it from the
//    top and check that each visible control is reached, shows where the focus
//    is, lies in the window, and has a name; no positive tabindex, no trap.
// Never presses a key on "Quitter", "Oublier", "Vider le panier" or "Compacter".
const pw = require("/app/node_modules/playwright");

const [engine, base, rootLabel, shots] = process.argv.slice(2);
const origin = new URL(base).origin;
const AVOID = /Quitter|Oublier|Vider le panier|Compacter|Archiver/;

// Runs in the page: what a screen reader would call the element.
function nameOf(el) {
  if (!el) return "";
  const label = el.getAttribute("aria-label");
  if (label) return label.trim();
  const by = el.getAttribute("aria-labelledby");
  if (by) return by.split(/\s+/).map((id) => document.getElementById(id)?.innerText || "").join(" ").trim();
  if (el.labels && el.labels.length) return [...el.labels].map((l) => l.innerText).join(" ").trim();
  const text = (el.innerText || "").trim();
  if (text) return text.replace(/\s+/g, " ");
  const img = el.querySelector && el.querySelector("img[alt]");
  if (img && img.alt) return img.alt;
  return (el.getAttribute("title") || "").trim();
}

function describeActive() {
  const el = document.activeElement;
  // Past the last control the focus goes to the browser's own toolbar; Firefox
  // still names the last control as active, but the page no longer has focus.
  if (!document.hasFocus() || !el || el === document.body || el === document.documentElement) return null;
  const cs = getComputedStyle(el);
  const outline = cs.outlineStyle !== "none" && parseFloat(cs.outlineWidth) > 0;
  const shadow = cs.boxShadow && cs.boxShadow !== "none";
  const r = el.getBoundingClientRect();
  const inView = r.bottom > 0 && r.right > 0 && r.top < innerHeight && r.left < innerWidth && r.width > 0;
  return {
    kb: el.dataset.kb || null,
    group: el.type === "radio" ? `radio:${el.name}` : null,
    tag: el.tagName.toLowerCase() + (el.type ? `[${el.type}]` : ""),
    name: window.__nameOf(el).slice(0, 60),
    styled: outline || Boolean(shadow),
    inView,
  };
}

async function prepare(page) {
  await page.addInitScript(`window.__nameOf = ${nameOf.toString()};`);
}

async function active(page) {
  return page.evaluate(describeActive);
}

async function tabTo(page, pattern, max = 400) {
  for (let i = 0; i < max; i++) {
    await page.keyboard.press("Tab");
    const now = await active(page);
    if (now && pattern.test(now.name)) {
      if (AVOID.test(now.name)) throw new Error(`refused target: ${now.name}`);
      return now;
    }
  }
  throw new Error(`not reached by Tab: ${pattern}`);
}

async function journey(page, log) {
  await page.goto(base + "/");
  await tabTo(page, /Analyser un dossier/);
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/scan\/new/);
  if (!(await page.locator("[data-start-scan]").count())) {
    await tabTo(page, new RegExp(rootLabel));
    await page.keyboard.press("Enter");
    await page.locator("[data-start-scan]").waitFor();
  }
  log("dossier choisi au clavier");
  await tabTo(page, /^Analyser «/);
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/scans\/\d+$/, { timeout: 120000 });
  log("analyse lancée par Entrée, bilan ouvert");
  await tabTo(page, /^Chercher les doublons$/);
  await page.keyboard.press("Enter");
  await page.waitForURL(/\/dupes\/\d+$/, { timeout: 120000 });
  log("doublons lancés par Entrée, résultat ouvert");
  // Reach the first group's checkbox, tick it with Space.
  let found = null;
  for (let i = 0; !found && i < 200; i++) {
    await page.keyboard.press("Tab");
    const now = await active(page);
    if (now && now.tag === "input[checkbox]" && !/Tout/.test(now.name)) found = now;
  }
  if (!found) throw new Error("no group checkbox reached");
  await page.keyboard.press("Space");
  const ticked = await page.evaluate(() => document.activeElement.checked);
  log(`case « ${found.name || "(sans nom)"} » cochée par Espace : ${ticked}`);
  await tabTo(page, /^Préparer la commande$/);
  await page.keyboard.press("Enter");
  await page.locator("[data-command-output]").waitFor({ state: "visible", timeout: 10000 });
  const text = await page.locator("[data-command-text]").textContent();
  if (!text.trim()) throw new Error("empty command");
  log("commande préparée par Entrée et affichée (jamais lancée)");
  if (shots) await page.screenshot({ path: `${shots}/${engine}-command.png`, fullPage: false });
  await page.keyboard.press("Shift+Tab");
  const back = await active(page);
  log(`Maj+Tab revient en arrière : ${back ? back.name : "(rien)"}`);
  // From the top of a page: Firefox does not bring the focus back from its
  // own toolbar after the last control.
  await page.goto(base + "/");
  const before = await page.evaluate(() => document.documentElement.dataset.theme || "auto");
  await tabTo(page, /Auto|Clair|Sombre/);
  await page.keyboard.press("Enter");
  const after = await page.evaluate(() => document.documentElement.dataset.theme || "auto");
  log(`thème changé par Entrée : ${before} → ${after}`);
}

async function sweep(page) {
  const expected = await page.evaluate(() => {
    const sel =
      'a[href],button:not([disabled]),input:not([type=hidden]):not([disabled]),select:not([disabled]),' +
      'textarea:not([disabled]),summary,[tabindex]:not([tabindex="-1"])';
    const hiddenByDetails = (el) => {
      for (let a = el.parentElement; a; a = a.parentElement) {
        if (a.tagName === "DETAILS" && !a.open) {
          const summary = a.querySelector(":scope > summary");
          if (!(summary && (summary === el || summary.contains(el)))) return true;
        }
      }
      return false;
    };
    const out = [];
    const groups = new Set();
    document.querySelectorAll(sel).forEach((el, i) => {
      const cs = getComputedStyle(el);
      if (!el.getClientRects().length || cs.visibility === "hidden" || el.closest("[hidden],[inert]")) return;
      if (hiddenByDetails(el)) return;
      if (el.type === "radio") {
        if (groups.has(el.name)) return;
        groups.add(el.name);
      }
      el.dataset.kb = String(i);
      out.push({ kb: String(i), group: el.type === "radio" ? `radio:${el.name}` : null, name: window.__nameOf(el).slice(0, 60), positive: el.tabIndex > 0 });
    });
    return out;
  });
  await page.evaluate(() => document.activeElement && document.activeElement.blur());
  await page.evaluate(() => window.scrollTo(0, 0));
  const reached = new Set();
  const problems = { unstyled: [], outOfView: [], unnamed: [] };
  let first = null;
  let ended = false;
  let trapped = false;
  let last = null;
  let still = 0;
  const visited = new Set();
  for (let i = 0; i < expected.length * 2 + 20; i++) {
    await page.keyboard.press("Tab");
    const now = await active(page);
    if (!now) {
      if (reached.size) { ended = true; break; }
      continue;
    }
    const key = now.group || now.kb || `${now.tag}:${now.name}`;
    // Headless Firefox keeps the focus on the last control: the end of the page.
    if (key === last) {
      if (++still >= 3) { ended = true; break; }
      continue;
    }
    still = 0;
    last = key;
    if (first === null) first = { key, name: now.name };
    else if (key === first.key) { ended = true; break; }
    else if (visited.has(key)) { trapped = true; break; }
    visited.add(key);
    reached.add(now.group || now.kb);
    if (!now.styled) problems.unstyled.push(now.name || now.tag);
    if (!now.inView) problems.outOfView.push(now.name || now.tag);
    if (!now.name) problems.unnamed.push(now.tag);
  }
  const unreached = expected.filter((e) => !reached.has(e.group || e.kb)).map((e) => e.name || "(sans nom)");
  return {
    controls: expected.length,
    first: first ? first.name : null,
    unreached,
    positive: expected.filter((e) => e.positive).map((e) => e.name),
    trapped: trapped || !ended,
    ...problems,
  };
}

async function main() {
  const browser = await pw[engine].launch();
  const ctx = await browser.newContext({ viewport: { width: 1280, height: 900 }, colorScheme: "light" });
  await prepare(ctx);
  const page = await ctx.newPage();
  const errors = [];
  page.on("pageerror", (e) => errors.push(String(e)));
  const steps = [];
  await journey(page, (s) => steps.push(s));
  console.log(JSON.stringify({ journey: steps }));

  const queue = [base + "/"];
  const seen = new Set();
  const perShape = new Map();
  const bad = [];
  let pages = 0;
  while (queue.length && pages < 80) {
    const url = queue.shift();
    if (seen.has(url)) continue;
    seen.add(url);
    const u = new URL(url);
    if (u.pathname.startsWith("/export/")) continue;
    const shape = u.pathname.replace(/\/\d+/g, "/N") + (u.search ? "?" : "");
    if ((perShape.get(shape) || 0) >= 2) continue;
    perShape.set(shape, (perShape.get(shape) || 0) + 1);
    await page.goto(url, { waitUntil: "load" });
    await page.waitForTimeout(200);
    for (const href of await page.locator("a[href]").evaluateAll((as) => as.map((a) => a.href))) {
      const v = new URL(href);
      v.hash = "";
      if (v.origin === origin && !v.pathname.startsWith("/api/") && !v.pathname.startsWith("/static/") && !seen.has(v.href)) queue.push(v.href);
    }
    const result = await sweep(page);
    pages += 1;
    const path = url.slice(origin.length);
    const wrong =
      result.unreached.length || result.positive.length || result.trapped ||
      result.unstyled.length || result.outOfView.length || result.unnamed.length ||
      result.first !== "Aller au contenu";
    if (wrong) bad.push({ path, ...result });
    if (shots && pages <= 6) {
      // The focus on the third control, as the user sees it.
      await page.goto(url, { waitUntil: "load" });
      for (let i = 0; i < 3; i++) await page.keyboard.press("Tab");
      await page.screenshot({ path: `${shots}/${engine}-page${pages}.png` });
    }
  }
  console.log(JSON.stringify({ pages, problems: bad, pageErrors: errors }, null, 1));
  await browser.close();
}

main().catch((e) => {
  console.error(e);
  process.exit(1);
});
