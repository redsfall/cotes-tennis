"use strict";
// Version en ligne : la page lit un fichier chiffré au lieu du serveur local.
// Le mot de passe est vérifié dans le navigateur et n'est envoyé nulle part.
window.ONLINE = true;

(() => {
  const FILE = "donnees.coffre";
  const KEY_NAME = "acces-cotes", SURFACES_NAME = "surfaces";
  const CHECK_EVERY = 60000;      // recherche d'un nouveau relevé
  const OLD_AFTER = 90 * 60;      // secondes avant de prévenir que les cotes datent
  const vault = { bytes: null, tag: null, checked: 0, key: null, data: null };
  const by = (id) => document.getElementById(id);

  /* --- Mémoire de l'appareil --- */
  const load = (name) => { try { return localStorage.getItem(name); } catch (e) { return null; } };
  const store = (name, value) => {
    try { if (value === null) localStorage.removeItem(name); else localStorage.setItem(name, value); } catch (e) { /* rien */ }
  };
  const toText = (bytes) => btoa(String.fromCharCode(...bytes));
  const toBytes = (text) => Uint8Array.from(atob(text), (c) => c.charCodeAt(0));

  /* --- Coffre --- */
  async function download() {
    const response = await fetchFile(FILE, { cache: "no-cache" });
    if (!response.ok) throw new Error(`fichier de cotes introuvable (${response.status}).`);
    const bytes = new Uint8Array(await response.arrayBuffer());
    const tag = toText(bytes.slice(0, 28));
    const changed = tag !== vault.tag;
    Object.assign(vault, { bytes, tag, checked: Date.now() });
    return changed;
  }

  async function derive(password) {
    const base = await crypto.subtle.importKey("raw", new TextEncoder().encode(password.trim()), "PBKDF2", false, ["deriveBits"]);
    return new Uint8Array(await crypto.subtle.deriveBits(
      { name: "PBKDF2", hash: "SHA-256", salt: vault.bytes.slice(0, 16), iterations: 600000 }, base, 256));
  }

  async function open(raw) {
    const key = await crypto.subtle.importKey("raw", raw, "AES-GCM", false, ["decrypt"]);
    const packed = await crypto.subtle.decrypt({ name: "AES-GCM", iv: vault.bytes.slice(16, 28) }, key, vault.bytes.slice(28));
    const stream = new Blob([packed]).stream().pipeThrough(new DecompressionStream("gzip"));
    vault.data = JSON.parse(await new Response(stream).text());
    vault.key = raw;
  }

  async function refresh(force) {
    if (!force && Date.now() - vault.checked < CHECK_EVERY) return;
    if (!(await download())) return;
    try { await open(vault.key); } catch (e) {
      // Mot de passe changé sur GitHub : on le redemande.
      store(KEY_NAME, null);
      location.reload();
    }
  }

  /* --- Réponses attendues par app.js --- */
  const today = () => new Date().toLocaleDateString("sv-SE", { timeZone: "Europe/Paris" });
  const surfaceKey = (m) => `${m.category.startsWith("itf") ? "itf" : m.category}:${(m.tournament || "").replace(/^[MW]\d+ /, "")}`;
  const surfaces = () => { try { return JSON.parse(load(SURFACES_NAME)) || {}; } catch (e) { return {}; } };

  function withSurface(m, chosen) {
    const mine = m.tournament && chosen[surfaceKey(m)];
    return mine ? { ...m, surface: mine, surface_origin: "vous" } : m;
  }

  function probabilities(pair) {
    if (!pair) return null;
    const home = 100 / pair.home, away = 100 / pair.away, total = home + away;
    return { home: 100 * home / total, away: 100 * away / total };
  }

  function forBook(m, book) {
    if (book === "avg") return m;
    let now = null, open = m.open, last = m.last;
    if (book === "best") now = m.best && { home: m.best.home, away: m.best.away };
    else {
      const mine = m.detail.books.find((b) => b.key === book);
      open = mine ? mine.open : null;
      last = mine ? mine.last : null;
      if (mine && mine.active && !mine.suspended) now = { home: mine.home, away: mine.away };
    }
    if (m.state === "closed") now = null;
    return { ...m, now, open, last, prob: probabilities(now) };
  }

  function status() {
    const s = vault.data.status;
    const age = s.last ? (Date.now() - Date.parse(s.last.iso)) / 1000 : null;
    return { today: today(), last: s.last, age, stale: age !== null && age > OLD_AFTER, next: null, running: false,
      error: s.error, has_key: true, interval: 1, wanted: 1, calls: s.calls };
  }

  async function answer(url, options) {
    const { pathname, searchParams } = new URL(url, "https://local.invalid");
    const parts = pathname.split("/").map(decodeURIComponent);      // ["", "api", ...]
    if (parts[2] === "status") { await refresh(false); return status(); }
    if (parts[2] === "refresh") { await refresh(true); return { ok: true }; }
    if (parts[2] === "surface") {
      const { match_id: id, surface } = JSON.parse(options.body);
      const m = vault.data.matches.find((x) => x.id === id);
      const chosen = surfaces();
      if (surface) chosen[surfaceKey(m)] = surface; else delete chosen[surfaceKey(m)];
      store(SURFACES_NAME, JSON.stringify(chosen));
      return { ok: true };
    }
    const chosen = surfaces();
    if (parts[2] === "matches") {
      const day = searchParams.get("date"), from = today();
      return { books: vault.data.books, day, matches: vault.data.matches
        .filter((m) => (day === "all" ? m.start.day >= from : m.start.day === day))
        .map((m) => forBook(withSurface(m, chosen), searchParams.get("book") || "avg")) };
    }
    const m = vault.data.matches.find((x) => x.id === parts[3]);
    if (!m) throw new Error("Ce match n'est plus dans le dernier relevé.");
    if (parts[4] === "markets") return { markets: m.markets, time: vault.data.made.time };
    return { ...withSurface(m, chosen), ...m.detail };
  }

  const fetchFile = window.fetch.bind(window);
  window.fetch = async (url, options) => {
    if (!String(url).startsWith("/api/")) return fetchFile(url, options);
    try { return new Response(JSON.stringify(await answer(url, options)), { status: 200 }); } catch (error) {
      return new Response(JSON.stringify({ error: error.message }), { status: 503 });
    }
  };

  /* --- Entrée --- */
  function start() {
    by("lock").hidden = true;
    by("site").hidden = false;
    const script = document.createElement("script");
    script.src = "app.js";
    document.body.append(script);
  }

  function say(text) { by("lock-message").textContent = text; }

  by("lock-form").addEventListener("submit", async (event) => {
    event.preventDefault();
    const button = by("lock-button");
    button.disabled = true;
    say("Ouverture…");
    try {
      if (!vault.bytes) await download();
      const raw = await derive(by("password").value);
      try { await open(raw); } catch (e) { say("Mot de passe incorrect."); by("password").select(); return; }
      store(KEY_NAME, by("remember").checked ? toText(raw) : null);
      by("password").value = "";
      start();
    } catch (error) { say(`Ouverture impossible : ${error.message}`); } finally { button.disabled = false; }
  });

  by("lock-out").addEventListener("click", () => { store(KEY_NAME, null); location.reload(); });

  (async () => {
    const saved = load(KEY_NAME);
    try {
      await download();
      if (saved) { await open(toBytes(saved)); start(); return; }
      say("");
    } catch (error) {
      if (saved && vault.bytes) { store(KEY_NAME, null); say("Le mot de passe a changé. Saisissez le nouveau."); } else say(`Chargement impossible : ${error.message}`);
    }
    by("lock-form").hidden = false;
    by("password").focus();
  })();
})();
