"use strict";

// [clé, onglet, intitulé des tournois]
const CATEGORIES = [
  ["atp", "ATP", "ATP"], ["wta", "WTA", "WTA"], ["team", "Équipes", "Par équipes"], ["challenger", "Challenger", "ATP Challenger"], ["wta125", "WTA 125", "WTA 125"],
  ["itf_m", "ITF hommes", "ITF masculin"], ["itf_w", "ITF femmes", "ITF féminin"], ["itf_x", "ITF autres", "ITF"],
  ["unknown", "Non précisé", "Tournoi"], ["other", "Autres", "Autre circuit"],
];
const CATEGORY_NAME = Object.fromEntries(CATEGORIES.map((c) => [c[0], c[2]]));
const SURFACES = [["hard", "dur"], ["clay", "terre battue"], ["grass", "gazon"], ["indoor", "dur en salle"]];
const SURFACE_NAME = Object.fromEntries(SURFACES);
const TABS = [["all", "Tous"], ["live", "Direct"], ["odds", "Cotes"], ["closed", "Terminés"], ["upcoming", "Prévus"]];

const $ = (id) => document.getElementById(id);
const state = { day: null, matches: [], status: null, last: null, loadId: 0, detail: null, folded: new Set() };

/* --- Petits outils ------------------------------------------------------- */

// Crée un élément. Les textes venus de l'API passent par textContent, jamais par du HTML.
function h(tag, props, ...children) {
  const node = document.createElement(tag);
  for (const [name, value] of Object.entries(props || {})) {
    if (value === null || value === undefined || value === false) continue;
    if (name.startsWith("on")) node.addEventListener(name.slice(2), value);
    else if (name === "class") node.className = value;
    else node.setAttribute(name, value === true ? "" : value);
  }
  for (const child of children.flat()) {
    if (child !== null && child !== undefined && child !== false) node.append(child);
  }
  return node;
}

const number = (value, digits) => value.toLocaleString("fr-FR", { minimumFractionDigits: digits, maximumFractionDigits: digits });
const odd = (value) => (value ? number(value, value < 1.02 ? 3 : 2) : "-");
const plural = (n, word) => `${n} ${word}${n > 1 ? "s" : ""}`;
const plain = (text) => (text || "").normalize("NFD").replace(/[\u0300-\u036f]/g, "").toLowerCase();
const classes = (...names) => names.filter(Boolean).join(" ") || null;

function localDay(iso) {
  const [y, m, d] = iso.split("-").map(Number);
  return new Date(y, m - 1, d);
}
const dayName = (iso, long) => localDay(iso).toLocaleDateString("fr-FR",
  long ? { weekday: "long", day: "numeric", month: "long" } : { weekday: "short", day: "numeric", month: "short" });
const shortDay = (iso) => `${iso.slice(8)}/${iso.slice(5, 7)} ${["DI", "LU", "MA", "ME", "JE", "VE", "SA"][localDay(iso).getDay()]}`;
const moment = (at) => (at ? `${dayName(at.day)} à ${at.time}` : "-");

async function getJson(url, options) {
  const response = await fetch(url, options);
  const data = await response.json().catch(() => ({}));
  if (!response.ok) throw new Error(data.error || data.message || `Erreur ${response.status}`);
  return data;
}

const post = (url, body) => getJson(url, {
  method: "POST", body: JSON.stringify(body || {}),
  headers: { "Content-Type": "application/json", "X-Requested-With": "cotes-tennis" },
});

function remember(key, value) { try { localStorage.setItem(key, JSON.stringify(value)); } catch (e) { /* rien */ } }
function recall(key, fallback) {
  try { const v = JSON.parse(localStorage.getItem(key)); return v === null ? fallback : v; } catch (e) { return fallback; }
}

// Le favori a la plus petite cote. Cotes égales ou absentes : pas de favori.
function favourite(pair) {
  if (!pair || pair.home === pair.away) return null;
  return pair.home < pair.away ? "home" : "away";
}
const chance = (pair, side) => 100 / pair[side] / (1 / pair.home + 1 / pair.away);

/* --- État, date, messages --------------------------------------------------- */

function renderStatus() {
  const s = state.status;
  const parts = [];
  if (s.running) parts.push("Actualisation en cours");
  else if (s.last) parts.push("Actualisé à ", h("b", {}, s.last.day === s.today ? s.last.time : moment(s.last)));
  else parts.push("Aucune cote relevée pour l'instant");
  if (!s.running && s.next) parts.push(`, prochaine à ${s.next.time}`);
  parts.push(`. API : ${plural(s.calls.used, "appel")} sur ${s.calls.limit} aujourd'hui.`);
  $("status").replaceChildren(...parts);
  $("refresh").disabled = s.running || !s.has_key;

  const notice = $("notice");
  let content = null;
  let bad = false;
  if (!s.has_key) {
    content = [h("b", {}, "Il manque votre clé API gratuite."), h("ol", {},
      h("li", {}, "Ouvrez ", h("a", { href: "https://prop-line.com/#get-started", target: "_blank", rel: "noopener" }, "prop-line.com"),
        " et demandez une clé avec votre adresse e-mail. Aucune carte bancaire n'est demandée."),
      h("li", {}, "Ouvrez ce fichier avec le Bloc-notes : ", h("code", {}, s.env_file)),
      h("li", {}, "Collez la clé juste après ", h("code", {}, "PROPLINE_API_KEY="), " puis enregistrez. Les matchs arrivent tout seuls."))];
  } else if (s.error) {
    bad = true;
    content = [s.error.message, s.last ? " Les cotes affichées datent de la dernière actualisation réussie." : ""];
  } else if (s.stale) {
    content = ["Les cotes affichées sont anciennes. Une actualisation est prévue automatiquement."];
  } else if (s.interval > s.wanted * 1.2) {
    content = [`Pour ne pas dépasser le quota du jour, l'actualisation passe à une toutes les ${Math.ceil(s.interval)} minutes.`];
  }
  notice.hidden = !content;
  notice.classList.toggle("bad", bad);
  if (content) notice.replaceChildren(...content);
}

function setDay(day) { state.day = day; renderDay(); loadMatches(); }

function shiftDay(step) {
  const from = localDay(state.day === "all" ? state.status.today : state.day);
  from.setDate(from.getDate() + step);
  setDay(from.toLocaleDateString("sv-SE"));
}

function renderDay() {
  $("day-label").textContent = state.day === "all" ? "À VENIR" : shortDay(state.day);
  $("day").value = state.day === "all" ? "" : state.day;
}

async function pollStatus() {
  try {
    const fresh = await getJson("/api/status");
    // Après minuit, « aujourd'hui » suit le changement de date.
    if (state.day === null || (state.status && state.day === state.status.today)) state.day = fresh.today;
    state.status = fresh;
    renderStatus();
    renderDay();
    const mark = `${fresh.last ? fresh.last.iso : ""}|${state.day}|${fresh.has_key}`;
    if (mark !== state.last && !fresh.running) {
      state.last = mark;
      await loadMatches();
    }
  } catch (error) {
    $("notice").hidden = false;
    $("notice").classList.add("bad");
    $("notice").textContent = window.ONLINE ? `Données inaccessibles : ${error.message}` : "Le site ne répond plus. Relancez start.bat, puis rechargez cette page.";
  }
}

/* --- Filtres --------------------------------------------------------------- */

const DEFAULTS = { category: "", tab: "all", surface: "", level: "", draw: "", book: "avg", sort: "tournament", doubles: false };
const filters = Object.assign({}, DEFAULTS, recall("filtres", {}));
const stars = new Set(recall("etoiles", []));

const inCategory = (m, key) => (key ? m.category === key : m.category !== "other") && (filters.doubles || !m.doubles);

function renderFilters() {
  const count = (key) => state.matches.filter((m) => inCategory(m, key)).length;
  const choose = (name, value) => () => { filters[name] = value; applyFilters(); };
  $("categories").replaceChildren(...[["", "Tout"], ...CATEGORIES].map(([key, label]) => {
    const total = count(key);
    if (!total && ["team", "itf_x", "unknown", "other"].includes(key) && filters.category !== key) return "";
    return h("button", { type: "button", "aria-pressed": String(filters.category === key), onclick: choose("category", key) },
      label, h("small", {}, ` ${total}`));
  }));
  $("tabs").replaceChildren(...TABS.map(([key, label]) => h("button",
    { type: "button", "aria-pressed": String(filters.tab === key), onclick: choose("tab", key) }, label)));
}

function visibleMatches() {
  const words = plain($("search").value).split(/\s+/).filter(Boolean);
  return state.matches.filter((m) => {
    if (!inCategory(m, filters.category)) return false;
    if (filters.tab === "live" && m.state !== "live") return false;
    if (filters.tab === "closed" && m.state !== "closed") return false;
    if (filters.tab === "upcoming" && !["upcoming", "started"].includes(m.state)) return false;
    if (filters.tab === "odds" && !shownOdds(m)) return false;
    if (filters.surface && (m.surface || "none") !== filters.surface) return false;
    if (filters.level && m.level !== filters.level) return false;
    if (filters.draw === "main" && m.qualifying) return false;
    if (filters.draw === "quali" && !m.qualifying) return false;
    const text = plain(`${m.home} ${m.away} ${CATEGORY_NAME[m.category]} ${m.tournament || ""}`);
    return words.every((w) => text.includes(w));
  });
}

function applyFilters() {
  remember("filtres", filters);
  renderFilters();
  renderMatches();
}

/* --- Liste des matchs --------------------------------------------------------- */

// Cote actuelle, ou dernière cote d'avant-match quand le match est fini. Jamais de valeur supposée.
const shownOdds = (m) => m.now || (m.state === "closed" ? m.last : null);

function star(key, label) {
  return h("button", { type: "button", class: "star", "aria-pressed": String(stars.has(key)), "aria-label": label, title: label,
    onclick: (event) => {
      event.stopPropagation();
      if (stars.has(key)) stars.delete(key); else stars.add(key);
      remember("etoiles", [...stars].slice(-400));
      renderMatches();
    } }, stars.has(key) ? "★" : "☆");
}

function oddsBox(m, side) {
  const pair = shownOdds(m);
  if (!pair) {
    const why = m.state === "closed" ? "Aucune cote relevée avant le match" : m.listed ? "Cotes suspendues" : "Cotes indisponibles";
    return h("div", { class: "box empty", title: why }, "-");
  }
  const notes = [];
  let arrow = null;
  if (m.now && m.open && filters.book !== "best") {
    const change = (m.now[side] / m.open[side] - 1) * 100;
    if (Math.abs(change) >= 0.5) {
      arrow = h("i", {}, change > 0 ? " ▲" : " ▼");
      notes.push(`${change > 0 ? "+" : "-"}${number(Math.abs(change), 1)} % depuis l'ouverture`);
    }
  }
  if (!m.now) notes.push("Dernière cote relevée avant le match");
  else if (m.best) notes.push(`Meilleure : ${odd(m.best[side])} (${m.best[`${side}_book`]})`, plural(m.books, "bookmaker"));
  return h("div", { class: classes("box", favourite(pair) === side && "fav"), title: notes.join("\n") },
    h("b", {}, odd(pair[side]), arrow), h("small", {}, `${number(chance(pair, side), 0)} %`));
}

function scoreCells(m) {
  const s = m.score;
  if (!s) return m.state === "closed" ? null : h("div", { class: "score" }, h("div", { class: "sets" }, "-", h("br"), "-"));
  const cell = (cls, a, b) => h("div", { class: cls }, a, h("br"), b);
  const cells = [];
  const total = s.games && !s.sets.length;     // détail des sets inconnu : total de jeux
  if (s.won) cells.push(cell("sets", s.won[0], s.won[1]));
  s.sets.forEach((set, i) => cells.push(cell(m.state === "live" && i === s.sets.length - 1 ? "now" : null, set[0], set[1])));
  if (total) cells.push(h("div", { class: "games", title: "Total de jeux gagnés. L'API ne donne pas le détail des sets de ce match." }, s.games[0], h("br"), s.games[1]));
  if (s.points) {
    const value = { 0: 0, 15: 1, 30: 2, 40: 3, A: 4 };
    const rank = s.points.map((p) => (p in value ? value[p] : Number(p) || 0));
    const point = (i) => h("span", { class: rank[i] > rank[1 - i] ? "ahead" : null }, String(s.points[i]));
    cells.push(h("div", { class: "points" }, point(0), h("br"), point(1)));
  }
  return h("div", { class: "score" }, ...cells);
}

function scoreText(s) {
  if (!s) return "";
  const parts = [];
  if (s.won) parts.push(`sets ${s.won.join("-")}`);
  if (s.sets.length) parts.push(s.sets.map((x) => x.join("-")).join(", "));
  else if (s.games) parts.push(`total de jeux ${s.games.join("-")}`);
  return parts.length ? ` : ${parts.join(" ; ")}` : "";
}

function matchRow(m, showDay, showTournament) {
  const open = () => showDetail(m.id);
  const winner = m.score ? m.score.winner : null;
  const player = (side, tag, props, ...more) => h(tag, props, h("span", { class: winner === side ? "win" : null }, m[side]),
    m.score && m.score.server === side ? h("i", { class: "ball", title: "Au service" }) : null, ...more);
  const when = m.state === "live" ? [h("span", { class: "live" }, m.state_label)]
    : m.state === "closed" ? [m.state_label, m.score && m.score.games && !m.score.sets.length ? h("small", {}, "total de jeux") : null] : [m.start.time, m.state_label ? h("small", {}, m.state_label) : null];
  if (showDay) when.push(h("small", {}, shortDay(m.start.day)));
  return h("div", { class: classes("match", m.state === "live" && "live-row", m.state === "closed" && "done"), onclick: open },
    star(`m${m.id}`, "Suivre ce match"),
    h("div", { class: "when", title: `${dayName(m.start.day, true)} à ${m.start.time}` }, ...when),
    h("div", { class: "who" },
      player("home", "button", { type: "button", title: "Voir toutes les cotes" }, m.qualifying ? h("small", {}, "qualif.") : null),
      player("away", "div", {}, showTournament && m.tournament ? h("small", {}, m.tournament) : null)),
    scoreCells(m) || h("div"),
    h("div", { class: "open", title: m.open ? `Première cote relevée ${moment(m.open.at)}` : "Pas de cote d'ouverture relevée" },
      odd(m.open && m.open.home), h("br"), odd(m.open && m.open.away)),
    h("div", { class: "odds" }, oddsBox(m, "home"), oddsBox(m, "away")),
    h("div", { class: "go", "aria-hidden": "true" }, "›"));
}

function surfacePicker(m) {
  const select = h("select", {
    "aria-label": `Surface de ${m.tournament}`,
    title: m.surface_origin ? `Origine : ${m.surface_origin}` : "La source ne donne pas la surface. Choisissez-la une fois : elle sera mémorisée.",
    onchange: async (event) => {
      try {
        await post("/api/surface", { match_id: m.id, surface: event.target.value || null });
        await loadMatches();
      } catch (error) { event.target.value = m.surface || ""; alert(error.message); }
    },
  }, h("option", { value: "" }, "surface ?"), ...SURFACES.map(([key, name]) => h("option", { value: key }, name)));
  select.value = m.surface || "";
  return select;
}

function block(key, title, rows, options) {
  const folded = state.folded.has(key);
  return h("section", { class: "event" },
    h("div", { class: "strip" }, options.star ? star(key, "Mettre ce tournoi en haut") : h("i"), title,
      h("span", { class: "head o" }, "Ouv."),
      h("div", { class: "duo" }, h("span", { class: "head" }, "1"), h("span", { class: "head" }, "2")),
      h("button", { type: "button", class: "fold", "aria-expanded": String(!folded), "aria-label": folded ? "Déplier" : "Replier",
        onclick: () => { if (folded) state.folded.delete(key); else state.folded.add(key); renderMatches(); } }, folded ? "▼" : "▲")),
    ...(folded ? [] : rows.map((m) => matchRow(m, options.day, options.tournament))));
}

function groupBy(list, keyOf) {
  const groups = new Map();
  for (const m of list) {
    const key = keyOf(m);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(m);
  }
  return [...groups];
}

function renderMatches() {
  const list = visibleMatches();
  const target = $("matches");
  if (!list.length) {
    let text = "Aucun match enregistré pour cette date.";
    if (state.status && !state.status.has_key) text = "Les matchs apparaîtront ici dès que votre clé API sera enregistrée.";
    else if (state.status && !state.status.last) text = state.status.error ? "Aucune cote n'a encore pu être récupérée. Le site réessaie tout seul." : "Première récupération en cours. Les matchs arrivent dans un instant.";
    else if (state.matches.length) text = "Aucun match ne correspond à vos filtres ou à votre recherche.";
    target.replaceChildren(h("div", { class: "empty-list" }, h("p", {}, text),
      state.matches.length ? h("button", { type: "button", class: "pill", onclick: resetFilters }, "Effacer les filtres") : null, " ",
      $("search").value && state.day !== "all" ? h("button", { type: "button", class: "pill", onclick: () => setDay("all") }, "Chercher dans tous les jours à venir") : null));
    return;
  }
  const day = state.day === "all";
  const blocks = [];
  const followed = list.filter((m) => stars.has(`m${m.id}`));
  if (followed.length) blocks.push(block("suivis", h("h2", {}, h("span", {}, "Mes matchs")), followed, { day, tournament: true }));
  const rest = list.filter((m) => !stars.has(`m${m.id}`));
  if (filters.sort === "time") {
    for (const [key, rows] of groupBy(rest, (m) => (day ? m.start.day : ""))) {
      blocks.push(block(`j${key}`, h("h2", {}, h("span", {}, key ? dayName(key, true) : "Tous les tournois, par heure")), rows, { tournament: true }));
    }
  } else {
    const rank = Object.fromEntries(CATEGORIES.map((c, i) => [c[0], i]));
    const groups = groupBy(rest, (m) => `t${m.category}|${m.doubles ? "d" : "s"}|${m.tournament || ""}`).sort(([ka, [a]], [kb, [b]]) =>
      stars.has(kb) - stars.has(ka) || rank[a.category] - rank[b.category] || a.doubles - b.doubles
      || (a.tournament || "~").localeCompare(b.tournament || "~", "fr", { numeric: true }));
    for (const [key, rows] of groups) {
      const m = rows[0];
      const title = h("h2", {}, h("span", {}, `${CATEGORY_NAME[m.category]} - ${m.doubles ? "doubles" : "simples"}: `),
        m.tournament || "non communiqué", m.tournament ? [", ", surfacePicker(m)] : null);
      blocks.push(block(key, title, rows, { star: true, day }));
    }
  }
  target.replaceChildren(...blocks);
}

function resetFilters() {
  Object.assign(filters, DEFAULTS, { book: filters.book, sort: filters.sort });
  $("search").value = "";
  syncControls();
  applyFilters();
}

async function loadMatches() {
  const id = ++state.loadId;
  try {
    const data = await getJson(`/api/matches?date=${encodeURIComponent(state.day)}&book=${encodeURIComponent(filters.book)}`);
    if (id !== state.loadId) return;   // une demande plus récente est partie
    state.matches = data.matches;
    const select = $("book");
    select.replaceChildren(...[...select.options].slice(0, 2), ...data.books.map((b) => h("option", { value: b.key }, b.title)));
    select.value = filters.book;
    if (!select.value) { filters.book = "avg"; select.value = "avg"; }
    renderFilters();
    renderMatches();
  } catch (error) {
    if (id === state.loadId) $("matches").replaceChildren(h("div", { class: "empty-list" }, h("p", {}, `Lecture des matchs impossible : ${error.message}`)));
  }
}

/* --- Détail d'un match -------------------------------------------------------- */

function chart(m) {
  const points = m.series.map((p) => ({ ...p, t: Date.parse(p.at.iso) }));
  if (points.length < 2) {
    return h("p", { class: "note" }, points.length
      ? "Une seule cote relevée pour l'instant. La courbe apparaît dès le premier changement." : "Aucune cote relevée pour ce match.");
  }
  // La cote reste valable jusqu'au dernier relevé : on prolonge la courbe jusque-là.
  const lastSeen = m.now && m.now_at ? Date.parse(m.now_at.iso) : 0;
  const end = Math.max(points[points.length - 1].t, lastSeen);
  const start = points[0].t;
  const W = 740, H = 210, L = 40, R = 14, T = 12, B = 24;
  const values = points.flatMap((p) => [p.home, p.away]);
  // Échelle logarithmique : 1,20 -> 1,30 reste lisible à côté de 8,00 -> 9,00.
  const low = Math.log(Math.max(1.001, Math.min(...values) * 0.95)), high = Math.log(Math.max(...values) * 1.05);
  const x = (t) => L + (t - start) / Math.max(1, end - start) * (W - L - R);
  const y = (v) => T + (high - Math.log(v)) / (high - low) * (H - T - B);
  const NS = "http://www.w3.org/2000/svg";
  const s = (tag, attrs, text) => {
    const node = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) node.setAttribute(k, v);
    if (text !== undefined) node.textContent = text;
    return node;
  };
  const svg = s("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", tabindex: "0",
    "aria-label": `Évolution des cotes de ${m.home} et ${m.away}. Le tableau des changements suit.` });
  let previous = Infinity;
  for (const v of [1.01, 1.1, 1.25, 1.5, 2, 3, 5, 8, 12, 20, 40, 80]) {
    if (Math.log(v) <= low || Math.log(v) >= high || previous - y(v) < 18) continue;
    previous = y(v);
    svg.append(s("line", { x1: L, x2: W - R, y1: y(v), y2: y(v), stroke: "var(--grid)" }),
      s("text", { x: L - 6, y: y(v) + 4, "text-anchor": "end" }, number(v, 2)));
  }
  const sameDay = points[0].at.day === new Date(end).toLocaleDateString("sv-SE", { timeZone: "Europe/Paris" });
  const label = (t) => new Date(t).toLocaleString("fr-FR", { timeZone: "Europe/Paris", hour: "2-digit", minute: "2-digit",
    ...(sameDay ? {} : { day: "numeric", month: "short" }) });
  svg.append(s("text", { x: L, y: H - 6 }, label(start)), s("text", { x: W - R, y: H - 6, "text-anchor": "end" }, label(end)));
  for (const side of ["home", "away"]) {
    // Courbe en escalier : une cote ne change qu'au moment du relevé.
    let path = "";
    points.forEach((p, i) => { path += i ? `H${x(p.t)}V${y(p[side])}` : `M${x(p.t)} ${y(p[side])}`; });
    svg.append(s("path", { d: `${path}H${x(end)}`, fill: "none", "stroke-width": 2, "vector-effect": "non-scaling-stroke",
      stroke: side === "home" ? "var(--series-1)" : "var(--series-2)" }));
  }
  const cross = s("line", { y1: T, y2: H - B, stroke: "var(--soft)", "vector-effect": "non-scaling-stroke", visibility: "hidden" });
  svg.append(cross);
  const tip = h("div", { class: "tip", hidden: true });
  const show = (i) => {
    const p = points[i];
    cross.setAttribute("x1", x(p.t)); cross.setAttribute("x2", x(p.t)); cross.setAttribute("visibility", "visible");
    tip.replaceChildren(h("small", {}, moment(p.at) + (p.live ? ", en direct" : "")),
      h("div", { style: "--c:var(--series-1)" }, h("b", {}, odd(p.home)), ` ${m.home}`),
      h("div", { style: "--c:var(--series-2)" }, h("b", {}, odd(p.away)), ` ${m.away}`));
    tip.hidden = false;
    const ratio = x(p.t) / W;
    tip.style.left = ratio < 0.5 ? `calc(${ratio * 100}% + 10px)` : "auto";
    tip.style.right = ratio < 0.5 ? "auto" : `calc(${(1 - ratio) * 100}% + 10px)`;
  };
  const hide = () => { tip.hidden = true; cross.setAttribute("visibility", "hidden"); };
  let current = points.length - 1;
  svg.addEventListener("pointermove", (event) => {
    const box = svg.getBoundingClientRect();
    const at = (event.clientX - box.left) / box.width * W;
    current = points.reduce((best, p, i) => (Math.abs(x(p.t) - at) < Math.abs(x(points[best].t) - at) ? i : best), 0);
    show(current);
  });
  svg.addEventListener("pointerleave", hide);
  svg.addEventListener("focus", () => show(current));
  svg.addEventListener("blur", hide);
  svg.addEventListener("keydown", (event) => {
    const step = { ArrowLeft: -1, ArrowRight: 1 }[event.key];
    if (!step) return;
    event.preventDefault();
    current = Math.min(points.length - 1, Math.max(0, current + step));
    show(current);
  });
  return h("div", {}, h("p", { class: "legend" }, h("span", { style: "--c:var(--series-1)" }, m.home), h("span", { style: "--c:var(--series-2)" }, m.away)),
    h("div", { class: "chart" }, svg, tip));
}

const table = (heads, rows) => h("div", { class: "scroll" }, h("table", {},
  h("thead", {}, h("tr", {}, ...heads.map((t) => h("th", { scope: "col" }, t)))), h("tbody", {}, ...rows)));
const row = (cells, cls) => h("tr", { class: cls }, ...cells.map((c) => (c instanceof HTMLTableCellElement ? c : h("td", {}, c))));

function summary(m) {
  const before = m.series.filter((p) => !p.live);
  const open = before[0], close = before[before.length - 1], fav = favourite(m.now);
  const line = (side) => row([m[side], odd(open && open[side]), odd(close && close[side]),
    h("td", { class: fav === side ? "fav" : null }, odd(m.now && m.now[side])),
    m.prob ? `${number(m.prob[side], 1)} %` : "-", m.prob ? `${number(m.prob[`raw_${side}`], 1)} %` : "-"]);
  return [table(["Moyenne des bookmakers", "Ouverture", "Dernière avant match", "Actuelle", "Probabilité", "Probabilité brute"], [line("home"), line("away")]),
    h("p", { class: "note" }, m.prob ? `Marge moyenne des bookmakers : ${number(m.prob.margin, 1)} %. La probabilité brute vaut 1 ÷ cote. L'autre retire cette marge pour atteindre 100 %.`
      : "Aucune cote ouverte en ce moment pour ce match."),
    open ? h("p", { class: "note" }, `Première cote relevée ${moment(open.at)}.`) : null];
}

async function loadMarkets(id, box) {
  box.replaceChildren(h("p", { class: "note" }, "Chargement des autres cotes…"));
  try {
    const data = await getJson(`/api/match/${encodeURIComponent(id)}/markets`);
    if (!data.markets.length) { box.replaceChildren(h("p", { class: "note" }, "Aucune autre cote proposée pour ce match.")); return; }
    const line = (leg, signed) => (leg.point === null ? leg.name : `${leg.name} ${signed && leg.point > 0 ? "+" : ""}${leg.point.toLocaleString("fr-FR")}`);
    const rows = data.markets.flatMap((g) => g.legs.map((leg, i) => row([
      i ? "" : `${g.market}${g.period === "Match" ? "" : `, ${g.period.toLowerCase()}`}`, line(leg, g.signed), odd(leg.average), `${odd(leg.best)} ${leg.best_book}`, i ? "" : String(g.books)])));
    box.replaceChildren(table(["Marché", "Choix", "Moyenne", "Meilleure", "Books"], rows), h("p", { class: "note" }, `Relevé à ${data.time}.`));
  } catch (error) {
    box.replaceChildren(h("p", { class: "note" }, `Cotes indisponibles : ${error.message}`), marketsButton(id, box));
  }
}
const marketsButton = (id, box) => h("button", { type: "button", class: "pill", onclick: () => loadMarkets(id, box) }, "Afficher les autres cotes");

async function showDetail(id) {
  const dialog = $("detail");
  state.detail = id;
  let m;
  try { m = await getJson(`/api/match/${encodeURIComponent(id)}`); } catch (error) { alert(`Match illisible : ${error.message}`); return; }
  if (state.detail !== id) return;
  const kind = [CATEGORY_NAME[m.category], m.level, m.qualifying ? "qualifications" : null, SURFACE_NAME[m.surface]].filter(Boolean).join(", ");
  const extra = h("div", {});
  extra.append(marketsButton(id, extra), h("p", { class: "note" }, window.ONLINE ? "Handicaps, totaux de jeux et sets." : "Handicaps, totaux de jeux, sets. Chaque affichage utilise un appel à l'API."));
  const books = m.books.map((b) => {
    const note = !b.active ? "retirée" : b.suspended ? "suspendue" : !b.in_average ? "hors moyenne" : "";
    return row([b.title, odd(b.open && b.open.home), odd(b.open && b.open.away), odd(b.home), odd(b.away), note || b.at.time], note && note !== "hors moyenne" ? "off" : null);
  });
  const changes = m.series.slice().reverse().map((p) => row([moment(p.at) + (p.live ? ", en direct" : ""), odd(p.home), odd(p.away)]));
  dialog.replaceChildren(
    h("div", { class: "sheet-head" },
      h("div", {}, h("h2", { id: "detail-title" }, `${m.home} contre ${m.away}`),
        h("p", {}, `${m.tournament || "Tournoi non communiqué"} (${kind})`), h("p", {}, `${dayName(m.start.day, true)} à ${m.start.time}${m.state_label ? `. ${m.state_label}` : ""}${scoreText(m.score)}`)),
      h("button", { type: "button", class: "pill", onclick: () => dialog.close() }, "Fermer")),
    h("div", { class: "sheet" }, ...summary(m).filter(Boolean),
      h("h3", {}, "Évolution de la cote moyenne"), chart(m),
      changes.length > 1 ? h("details", {}, h("summary", {}, `Voir les ${changes.length} relevés`), table(["Date", m.home, m.away], changes)) : null,
      h("h3", {}, `Vainqueur du match, ${plural(m.books.length, "bookmaker")}`),
      books.length ? table(["Bookmaker", `Ouv. ${m.home}`, `Ouv. ${m.away}`, m.home, m.away, "Relevé"], books) : h("p", { class: "note" }, "Aucun bookmaker ne propose ce match pour l'instant."),
      h("h3", {}, "Autres cotes"), extra));
  if (!dialog.open) dialog.showModal();
  dialog.scrollTop = 0;
}

/* --- Démarrage ------------------------------------------------------------------ */

const SELECTS = ["surface", "level", "draw", "sort"];
function syncControls() {
  for (const id of SELECTS) $(id).value = filters[id];
  $("doubles").checked = filters.doubles;
}
for (const id of SELECTS) $(id).addEventListener("change", () => { filters[id] = $(id).value; applyFilters(); });
$("doubles").addEventListener("change", () => { filters.doubles = $("doubles").checked; applyFilters(); });
$("book").addEventListener("change", () => { filters.book = $("book").value; remember("filtres", filters); loadMatches(); });
$("search").addEventListener("input", renderMatches);
$("day-before").addEventListener("click", () => shiftDay(-1));
$("day-after").addEventListener("click", () => shiftDay(1));
$("day").addEventListener("change", () => setDay($("day").value || state.status.today));
$("day").addEventListener("click", () => { try { $("day").showPicker(); } catch (e) { /* ouvert par le navigateur */ } });

$("detail").addEventListener("click", (event) => { if (event.target === $("detail")) $("detail").close(); });
$("detail").addEventListener("close", () => { state.detail = null; });

function themeLabel() { $("theme").textContent = document.documentElement.dataset.theme === "dark" ? "Mode clair" : "Mode sombre"; }
$("theme").addEventListener("click", () => {
  const next = document.documentElement.dataset.theme === "dark" ? "light" : "dark";
  document.documentElement.dataset.theme = next;
  try { localStorage.setItem("theme", next); } catch (e) { /* rien */ }
  themeLabel();
});

$("refresh").addEventListener("click", async () => {
  try {
    const result = await post("/api/refresh");
    if (!result.ok) { $("notice").hidden = false; $("notice").classList.remove("bad"); $("notice").textContent = result.message; return; }
    $("refresh").disabled = true;
    setTimeout(pollStatus, 1500);
    setTimeout(pollStatus, 6000);
  } catch (error) { pollStatus(); }
});

syncControls();
themeLabel();
pollStatus();
setInterval(pollStatus, 15000);
document.addEventListener("visibilitychange", () => { if (!document.hidden) pollStatus(); });
