import { h, $, api, toast, poster, modal, shell, logo, inApp, locale, follow, chooser, AIRING, airingMark } from "/shared/ui.js";
import { T, S } from "./words.js";

const root = $("#root");
const KIND = { series: T("Series"), film: T("Films") };
const kindOn = (box, kind) => { box.append(h("span.kind", {}, kind === "film" ? T("Film") : T("Series|one"))); return box; };
const STATE = { available: T("Complete"), partial: T("Partly there"), downloading: T("Downloading"), wanted: T("Missing"), unreleased: T("Not released yet"),
  pending: T("Waiting for you"), approved: T("Approved"), declined: T("Declined"), removed: T("File deleted") };
const SCOPE = { all: T("All seasons"), first: T("First season"), last: T("Latest season"), future: T("Only new episodes") };
const PAGES = { home: T("Home"), library: T("Library"), missing: T("Missing"), downloads: T("Downloads"), subtitles: T("Subtitles"), requests: T("Requests"), indexers: T("Indexers"), settings: T("Settings") };
const BELOW = { torrents: T("Torrents"), nzb: T("NZB"), history: T("History") };          // pages under Downloads: in the menu on a computer, buttons at the top on a phone
const TITLES = { ...PAGES, ...BELOW, series: T("Series without Sonarr"), films: T("Films without Radarr"), inbox: T("Inbox") };
const START = { digital: T("From digital release"), cinema: T("From cinema release"), now: T("Right away") };
const EDITION = { "": T("No preference"), extended: T("Extended version"), director: T("Director's cut"), imax: "IMAX", theatrical: T("Normal cinema version") };
const FILM_DATE = { cinema: T("In cinemas"), digital: T("Digital release"), disc: T("Disc release") };
// Every part of Settings has its own page. Series and films are pages of their own.
const SETTINGS = {
  apps: [T("Connected apps"), T("Sonarr, Radarr, Prowlarr, NZBGet and Bazarr")],
  series: [TITLES.series, T("Let Thuisbios follow, find and file your series itself")],
  films: [TITLES.films, T("Let Thuisbios find and file your films itself")],
  bin: [T("Bin"), T("Replaced and removed files")],
  players: [T("Plex and Jellyfin"), T("Show new films and episodes there right away")],
  subtitles: [T("Subtitles"), T("OpenSubtitles and SubDL, and when to look for subtitles")],
  torrents: [T("Torrents"), T("Speed, sharing and cleaning up")],
  usenet: [T("Usenet"), T("Your providers and NZBGeek")],
  connection: [T("Connection"), T("Friends app, calendar link, the address of your home and the VPN")],
  statistics: [T("Statistics"), T("What was downloaded, from where and what failed")],
  android: [T("Android app"), T("The admin part on your phone and app updates")],
  log: [T("Log"), T("Make a log when something is slow or goes wrong")],
  account: [T("Your account"), T("Language, password and logging out")],
};
const NZB = { torrent: T("Torrents"), usenet: T("NZB") };
const EXTRA = ["missing", "indexers", "settings"];      // behind More on a phone
let me, turn = 0, poll, ringing, libKind = "series", drawn = null;

const size = b => { if (!b) return "0 GB"; const u = ["B", "KB", "MB", "GB", "TB"]; const i = Math.min(4, Math.floor(Math.log(b) / Math.log(1024))); return `${(b / 1024 ** i).toFixed(i > 2 && b / 1024 ** i < 100 ? 1 : 0)} ${u[i]}`; };
const pace = b => b >= 1 ? `${size(b)}/s` : "0 MB/s";
const stateOf = s => h("span.state", { class: s }, STATE[s] ?? S(s));
const date = (d, o = { day: "numeric", month: "short", year: "numeric" }) => new Date(d).toLocaleDateString(locale, o);
const one = (n, a, b = a + "s") => `${n} ${T(n === 1 ? a : b)}`;
const lost = e => { if (e.status === 401) start(); else toast(e.message, true); };
const errors = list => list.map(e => h("p.note", {}, S(e)));

// Runs an action from a button: blocks double taps and shows what happened
const act = (work, done) => async ev => {
  const b = ev.currentTarget; b.disabled = true;
  try { await work(); if (done) toast(done); } catch (e) { lost(e); } finally { b.disabled = false; }
};
// What work gives back is shown afterwards: a message inside the dialog would close with it.
const sure = (title, text, label, work) => {
  const d = modal(h(".stack", {}, h("h2", {}, title), h("p", {}, text),
    h(".row", {}, h("button.danger", { onclick: act(async () => { const said = await work(); d.close(); if (typeof said === "string") toast(said); }) }, label), h("button", { onclick: () => d.close() }, T("Cancel")))));
};

async function start() {
  clearInterval(poll); clearInterval(ringing); sources = null; browser = {};
  try { me = await api("GET", "state"); } catch (e) { return root.replaceChildren(h("main.gate", {}, h("p", {}, e.message))); }
  document.title = me.name;
  if (me.user) { await follow(me); frame(); show(); } else gate();
}
// In the app this logs out of the friends part as well, see MainActivity.kt.
async function leave() {
  await api("POST", "logout").catch(() => {});
  if (inApp) window.ThuisbiosSave?.leave?.();
  start();
}
function gate() {
  const name = h("input", { required: true, autocomplete: "username", minLength: me.setup ? 2 : 1 });
  const pass = h("input", { type: "password", required: true, autocomplete: me.setup ? "new-password" : "current-password", minLength: me.setup ? 10 : 1 });
  const error = h("p.bad", { role: "alert" }), go = h("button.main", {}, me.setup ? T("Create account") : T("Log in"));
  root.replaceChildren(h("main.gate", {}, h("form", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("POST", me.setup ? "setup" : "login", { name: name.value.trim(), password: pass.value }); if (me.setup) location.hash = "settings/apps"; start(); }
    catch (x) { error.textContent = x.message; go.disabled = false; }
  } }, h("h1", {}, inApp ? T("Log in") : logo(me.name)), me.setup && h("p.dim", {}, T("Create your owner account. You'll connect your apps next.")),
    h("label", {}, T("Name"), name), h("label", {}, me.setup ? T("Password (at least 10 characters)") : T("Password"), pass), error, go,
    inApp && !me.setup && h("button.plain", { type: "button", onclick: leave }, T("Use another account")))));
}
function frame() {
  const input = h("input", { type: "search", placeholder: T("Search for a film or series to add"), "aria-label": T("Search for a film or series to add"), autocomplete: "off",
    onclick: () => seek(), oninput: () => { const q = input.value; input.value = ""; seek(q); } });
  root.replaceChildren(h("header.mast", {}, logo(me.name),
    h("form.top", { role: "search", onsubmit: e => { e.preventDefault(); seek(); } }, input),
    bell(),
    h("button.plain", { onclick: async () => { await leave(); } }, T("Log out"))),
  h(".frame", {},
    h("aside.side", {},
      h("nav", { "aria-label": T("Main") }, Object.entries(PAGES).map(([k, v]) => [h("a", { href: "#" + k, class: EXTRA.includes(k) ? "extra" : "" }, h("span.word", {}, v, (k === "downloads" || k === "subtitles") && h("span.bulb", { hidden: true, role: "img", "aria-label": T("Busy") }))),
        k === "downloads" && Object.entries(BELOW).map(([p, l]) => h("a.sub.below", { href: "#" + p }, l)),
        k === "indexers" && Object.entries(NZB).map(([p, l]) => h("a.sub.extra", { href: "#indexers/" + p }, l))]),
        h("button.more", { "aria-expanded": "false", onclick: e => e.currentTarget.setAttribute("aria-expanded", String($(".side nav").classList.toggle("open"))) }, T("More")),
        me.version && h("p.version", {}, T`Version ${me.version}`))),
    h(".page", {},
      // a form that someone is filling in isn't drawn again
      h("main", { id: "main", oninput: e => e.target.form?.setAttribute("data-touched", ""), onsubmit: e => e.target.removeAttribute("data-touched") }))));
  drawn = null;
  lights();
  // the number on the bell stays right on every page
  clearInterval(ringing);
  ringing = setInterval(() => { if (!document.hidden) count(); }, 30000);
}
// Opens the inbox. Its number is how many things are open.
function bell() {
  const a = h("a.bell", { href: "#inbox", "aria-label": T("Inbox"), title: T("Inbox") });
  a.innerHTML = '<svg viewBox="0 0 24 24" aria-hidden="true" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M6 9a6 6 0 0 1 12 0c0 6.500 2.500 8 2.500 8h-17s2.500-1.500 2.500-8M10 20.500a2.100 2.100 0 0 0 4 0"/></svg>';
  return a;
}
// On a phone, a light in the menu shows that something is being downloaded or gets subtitles
let looking;
async function lights() {
  if (!document.hidden && matchMedia("(max-width: 52rem)").matches) {
    try {
      const now = await api("GET", "activity");
      for (const [k, on] of Object.entries(now)) { const x = $(`.side a[href="#${k}"] .bulb`); if (x && on != null) x.hidden = !on; }
    } catch { /* the next time then */ }
  }
  clearTimeout(looking);
  if ($(".side nav")) looking = setTimeout(lights, 8000);
}
const tabs = page => h("nav.tabs", { "aria-label": T("Downloads") }, Object.entries({ downloads: PAGES.downloads, ...BELOW }).map(([k, v]) => h("a", { href: "#" + k, "aria-current": k === page && "page" }, v)));
// Searching for something to add: over the page, with the results while you type
let looks;
function seek(typed = "") {
  if (looks) return;
  let turn = 0, timer, shown = "";
  const input = h("input", { type: "search", value: typed, placeholder: T("Search for a film or series to add"), "aria-label": T("Search for a film or series to add"), autocomplete: "off", enterKeyHint: "search",
    oninput: () => { clearTimeout(timer); timer = setTimeout(look, 350); } });
  const out = h("div.found", { ontouchmove: () => input.blur() }), say = h("p.dim", { role: "status" });          // scrolling puts the keyboard away
  // before anything is typed: what is popular right now and you don't have yet
  let suggestions;
  async function idle(again) {
    const mine = ++turn;
    shown = ""; say.textContent = ""; out.classList.remove("old");
    out.replaceChildren(...suggestions ? suggested(suggestions) : []);
    if (again !== true) d.scrollTop = 0;
    if (suggestions && again !== true) return;
    try {
      const r = await api("GET", "popular");
      if (mine !== turn) return;
      suggestions = r;
      out.replaceChildren(...suggested(r));
    } catch (e) { if (mine === turn) lost(e); }
  }
  async function look(again) {
    clearTimeout(timer);
    const q = input.value.trim();
    if (q.length < 2) return idle(again);
    if (q === shown && again !== true) return;
    const mine = ++turn;
    shown = q; out.classList.add("old");          // what was found before stays, dimmed, until there is something newer
    if (!out.children.length) say.textContent = T("Searching");
    try {
      const r = await api("GET", "search?q=" + encodeURIComponent(q));
      if (mine !== turn) return;
      // one list, the best known first; what a part of the search couldn't find stands above it
      const all = Object.keys(KIND).flatMap(k => r[k].ok ? r[k].data : []).sort((a, b) => b.known - a.known), failed = Object.entries(KIND).filter(([k]) => !r[k].ok);
      say.textContent = all.length || failed.length ? "" : T("Nothing found.");
      out.replaceChildren(...failed.map(([k, label]) => h("p.note", {}, h("strong", {}, label + ": "), S(r[k].error))),
        h(".posters", {}, all.map(t => h("button.film", { onclick: () => t.id ? title(t.kind, t.id) : t.app ? there(t) : add(t) }, kindOn(poster(t), t.kind), h("span.title", {}, t.title),
          h("span.dim.small", {}, `${t.year ?? ""} `), t.app ? h("span.state", {}, T`Already in ${t.app}`) : t.state && stateOf(t.busy ? "downloading" : t.state)))));
      out.classList.remove("old");
      if (again !== true) d.scrollTop = 0;
    } catch (e) {
      if (mine !== turn) return;
      shown = ""; say.textContent = ""; out.classList.remove("old"); lost(e);
    }
  }
  document.activeElement?.blur();                 // otherwise closing puts you back in the search box, with the keyboard open
  const d = modal(h("form.seek", { role: "search", onsubmit: e => { e.preventDefault(); look(); input.blur(); } }, input, h("button", { type: "button", onclick: () => d.close() }, T("Close"))), say, out);
  d.classList.add("finder");
  window.ThuisbiosApp?.cover?.(true);             // the app has a header of its own above the page; from 1.6 on it can go
  d.addEventListener("close", () => { clearTimeout(timer); turn++; looks = null; window.ThuisbiosApp?.cover?.(false); });
  looks = () => look(true);
  input.focus();
  look();
}
function suggested({ items, errors, key, made }) {
  const notes = errors.map(e => h("p.note", {}, S(e)));
  if (!items.length) return [...notes, h("p.dim", {}, !key ? T("Popular titles show here once a TMDB key is filled in under Settings, Films without Radarr.") : made ? T("You have everything that is popular right now.") : T("The list of popular titles is being made. Open the search again in a minute."))];
  return [h("h2", {}, T("Popular now")), h("p.dim.small", {}, T("Trending this week on TMDB, without what you have already. Renewed every 12 hours.")), ...notes,
    h(".posters.suggested", {}, items.map(t => h(".pick", {}, h("button.film", { onclick: () => about(t) }, scored(kindOn(poster(t), t.kind), t), h("span.title", {}, t.title), h("span.dim.small", {}, t.year ?? "")),
      h("button.quick", { onclick: () => add(t), "aria-label": T`Add ${t.title}` }, "+"))))];
}
// The key for the scores on the posters of popular titles
function scoresKey(s) {
  const key = h("input", { type: "password", autocomplete: "off", placeholder: s.key ? T("Saved") : "" }), save = h("button.main", {}, T("Save"));
  const put = async (value, text) => { save.disabled = true; try { await api("PUT", "scores", { key: value }); toast(text); show(true); } catch (e) { lost(e); } finally { save.disabled = false; } };
  return h("section", {}, h("h2", {}, T("IMDb and Rotten Tomatoes scores")),
    h("p.dim", {}, T("The popular titles in the search show their scores when MDBList is connected. A key is free: make an account there, then copy the key under Preferences, API. "), h("a", { href: "https://mdblist.com/preferences/#api", target: "_blank", rel: "noreferrer" }, T("Open MDBList"))),
    h("form.row.filters", { onsubmit: e => { e.preventDefault(); if (key.value.trim()) put(key.value.trim(), T("Key works and is saved.")); } }, h("label", {}, T("API key"), key), save,
      s.key && h("button", { type: "button", onclick: () => put("", T("The scores are switched off.")) }, T("Disconnect")), h("span", { class: s.key ? "good" : "dim" }, s.key ? T("Connected") : T("Not connected"))));
}
// The grades of IMDb and Rotten Tomatoes, each with its mark. From 60 percent Rotten Tomatoes calls it fresh, and the popcorn stands up.
const mark = (name, text) => h("img", { src: `/app/${name}.svg`, alt: text, title: text });
const score = (icon, value) => h("span.score", {}, icon, value);
function grades({ scores }) {
  const { imdb, rt, audience } = scores ?? {};
  if (!imdb && !rt && !audience) return [];
  return [imdb && h("span.score.top", {}, h("span.imdb", {}, "IMDb"), imdb.toLocaleString(locale, { minimumFractionDigits: 1 })),
    rt && score(mark(rt >= 60 ? "fresh" : "rotten", rt >= 60 ? T("Critics: fresh") : T("Critics: rotten")), `${rt}%`),
    audience && score(mark(audience >= 60 ? "popcorn" : "spilled", audience >= 60 ? T("Audience: liked it") : T("Audience: didn't like it")), `${audience}%`)].filter(Boolean);
}
// At the bottom of a poster
function scored(box, t) {
  const all = grades(t);
  if (all.length) box.append(h("span.scores", {}, all));
  return box;
}
// More about a title that isn't in the library yet. What the list already knows shows right away, the rest follows.
async function about(t) {
  const more = h("div.stack", {}, h("p.dim", { role: "status" }, T("Loading")));
  const go = h("button.main", { onclick: () => { d.close(); add(t); } }, T("Add")), watch = h("div");
  const facts = x => [t.kind === "film" ? T("Film") : T("Series|one"), t.year, AIRING[x.airing]].filter(Boolean).join(", "), line = h("p.dim", {}, facts(t));
  const d = modal(h(".stack", {}, h(".head", {}, poster(t), h(".stack", {}, h("h2", {}, t.title), line, grades(t).length ? h("p.small.scores.inline", {}, grades(t)) : t.rating && h("p.small.dim", {}, T`Rated ${t.rating.toLocaleString(locale)} out of 10 on TMDB`))),
    h("p", {}, t.overview), watch, h(".row", {}, go, h("button", { onclick: () => d.close() }, T("Close"))), more));
  // the trailer is looked up on its own: without one, or without TMDB, the rest is all there
  api("GET", "trailer/" + encodeURIComponent(t.ref)).then(({ url }) => url && watch.append(h("a.button.watch", { href: url, target: "_blank", rel: "noreferrer" }, "▶ " + T("Watch trailer"))), () => {});
  try {
    const full = await api("GET", "title/" + encodeURIComponent(t.ref));
    line.textContent = facts(full);
    if (full.app) go.replaceWith(h("p.note", {}, already(full)));
    more.replaceChildren(...dates(full), ...full.seasons.length ? [h("div", {}, seasonList(full))] : []);
  } catch (e) {
    if (e.status === 401) return lost(e);
    more.replaceChildren(h("p.note", {}, e.message));
  }
}
async function count() {
  const { n, inbox, urgent } = await api("GET", "pending").catch(() => ({}));
  if (n === undefined) return;          // the next time then
  const badge = (a, n, label, kind = "") => { if (!a) return; a.querySelector(".count")?.remove(); if (n) a.append(h("span.count", { class: kind, "aria-label": label }, n)); };
  badge($('nav a[href="#requests"]'), n, T`${n} waiting`);
  badge($(".bell"), inbox, T`${inbox} open`, urgent ? "urgent" : "");
}
// Everything that needs you in one list. The server keeps the lines, here they get their words and buttons.
const go = (to, label) => h("button", { onclick: () => { location.hash = to; } }, label);
const open = x => h("button", { onclick: () => title(x.kind, x.title_id) }, T("Open"));
const LINES = {
  disk: () => [T("The disk is full"), [T("NZB downloads wait until there is room again.")], [go("nzb", T("Open NZB")), go("settings/bin", T("Open Bin"))]],
  write: x => [T("Downloads can't be written to"), [S(x.problem)], [go("nzb", T("Open NZB"))]],
  folder: x => [x.kind === "film" ? T("The films folder can't be reached") : T("The series folder can't be reached"), [S(x.problem)], [go("settings/" + (x.kind === "film" ? "films" : "series"), T("Open Settings"))]],
  setup: x => [x.kind === "film" ? TITLES.films : TITLES.series, [S(x.problem)], [go("settings/" + (x.kind === "film" ? "films" : "series"), T("Open Settings"))]],
  vpn: x => [T("The VPN gets no connection, so torrents wait"), [x.message && S(x.message)], [go("torrents", T("Open Torrents"))]],
  usenet: x => [T("No Usenet provider works, so NZB downloads wait"), x.problems.map(p => S(p)), [go("settings/usenet", T("Open Settings"))]],
  provider: x => [T`Problem with ${x.host}`, [S(x.problem)], [go("settings/usenet", T("Open Settings"))]],
  filed: x => [T`${x.title}: downloaded, but not filed`, [x.release, h("span.bad", {}, S(x.problem))], [
    h("button", { onclick: act(async () => { await api("POST", `${x.kind === "film" ? "films" : "series"}/stuck/${x.id}`); show(); }, T("Trying again.")) }, T("Try again")), open(x)]],
  app: x => [x.warnings ? T`${x.name} gives a warning` : T`${x.name} doesn't answer`, x.warnings ? x.warnings.map(w => S(w)) : [S(x.problem)], [go("settings/apps", T("Open Settings"))]],
  warning: x => [x.title, [S(x.problem)], [open(x)]],
  warnings: x => [T`${x.items.length} series or films have a warning`, [h("details", {}, h("summary", {}, T("Show them")), h("ul.list", {}, x.items.map(w => h("li", {}, h(".grow", {}, h("strong", {}, w.title), h("p.small.dim", {}, S(w.problem))), open(w)))))], []],
  doubles: x => [x.n === 1 ? T("1 double episode file can go to the bin") : T`${x.n} double episode files can go to the bin`, [T("Check the names first, then move them there.")], [go("settings/series", T("Show them"))]],
};
function inboxLine(x) {
  // a suggestion brings its own words and two answers
  const [head, text, buttons] = LINES[x.what]?.(x) ?? [x.title, [x.text], (x.actions ?? []).map((a, i) => h("button", { class: i ? "" : "main", onclick: act(async () => { await api("POST", a.path, a.body); show(); }) }, a.label))];
  const hide = x.group !== "urgent" && h("button.plain", { onclick: act(async () => { await api("POST", "inbox/hide", { key: x.key }); show(); }, T("Hidden. It comes back when something changes.")) }, T("Hide"));
  return h("li", { class: x.group }, h(".grow", {}, h("strong", {}, head), text.filter(Boolean).map(t => t instanceof Node && t.tagName === "DETAILS" ? t : h("p.small", {}, t)),
    h("p.dim.small.num", {}, T`Since ${moment(x.since)}`)), h(".row", {}, buttons, hide));
}
async function inbox() {
  const [{ lines }, reqs, over] = await Promise.all([api("GET", "inbox"), api("GET", "requests"), api("GET", "finished")]);
  count();
  const waiting = reqs.filter(r => r.status === "pending"), of = group => lines.filter(x => x.group === group);
  const urgent = of("urgent"), ideas = of("suggestions");
  let needs = of("needs");
  const warned = needs.filter(x => x.what === "warning");
  if (warned.length > 3) needs = [...needs.filter(x => x.what !== "warning"), { key: "warnings", what: "warnings", group: "needs", since: warned[0].since, items: warned }];
  const group = (name, ...content) => h("section", {}, h("h2", {}, name), content);
  return [h("h1", {}, T("Inbox")),
    urgent.length > 0 && group(T("Urgent"), h("ul.list", {}, urgent.map(inboxLine))),
    (waiting.length || over.length || needs.length) > 0 && group(T("Needs you"), waiting.length > 0 && h(".stack", {}, waiting.map(ticket)),
      (over.length || needs.length) > 0 && h("ul.list", {}, over.map(finishedRow), needs.map(inboxLine))),
    ideas.length > 0 && group(T("Suggestions"), h("ul.list", {}, ideas.map(inboxLine))),
    !(urgent.length || waiting.length || over.length || needs.length || ideas.length) && h("section.empty", {}, h("h2", {}, T("Nothing needs you.")), h("p", {}, T("Problems and new requests show up here, and go by themselves once they are solved.")))];
}
// The same page again, after doing something on it, stays as it is until the new one is there: also how far you had scrolled
async function show(anew = false) {
  if (!$("#main")) return;
  const same = !anew && drawn === location.hash, top = scrollY;
  drawn = location.hash;
  looks?.();                                      // something was added from the results
  clearInterval(poll);
  const mine = ++turn, [page, arg] = (location.hash.slice(1) || "home").split("/");
  const here = page === "indexers" ? "#indexers/" + (NZB[arg] ? arg : "torrent") : page === "series" || page === "films" ? "#settings" : "#" + page;
  for (const a of document.querySelectorAll("nav a, a.bell")) a.hash === here ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  $('.side a[href="#downloads"]').classList.toggle("within", page in BELOW);
  $(".side nav").classList.remove("open"); $(".more").setAttribute("aria-expanded", "false"); $(".more").classList.toggle("chosen", EXTRA.includes(here.slice(1).split("/")[0]));
  count();
  const fresh = async first => {
    try {
      const out = await (views[page] ?? views.home)(arg && decodeURIComponent(arg));
      if (mine !== turn) return;
      if (!first && ($("dialog[open], #main details[open]") || $("#main").contains(document.activeElement) && /INPUT|SELECT/.test(document.activeElement.tagName) || $("#main form[data-touched]"))) return;
      $("#main").replaceChildren(...[out].flat(9).filter(Boolean));
      if (first && same) scrollTo(0, top);
    } catch (e) {
      if (mine !== turn) return;
      if (e.status === 401) return start();
      if (first) $("#main").replaceChildren(h("h1", {}, TITLES[page] ?? T("Search")), h("section", {}, h("p.note", {}, e.message), /not connected/.test(e.text) && h("p", {}, h("a", { href: "#settings/apps" }, T("Open Settings")))));
    }
  };
  if (!same) $("#main").replaceChildren(h("p.dim", { role: "status" }, T("Loading")));
  $("#main").inert = same;                        // no second press on what is about to change
  await fresh(true);
  if (mine === turn && $("#main")) $("#main").inert = false;
  const every = { home: 15000, inbox: 15000, downloads: 4000, torrents: 3000, nzb: 2000, series: 4000, films: 4000, requests: 30000 }[arg === "move" ? "" : page];          // the page to move titles keeps what you ticked
  if (every && mine === turn) poll = setInterval(() => { if (!document.hidden) { fresh(false); if (page !== "downloads") count(); } }, every);
}

const views = {
  async home() {
    const [o, reqs, open] = await Promise.all([api("GET", "overview"), api("GET", "requests"), api("GET", "pending")]);
    if (!o.connected.length) return [h("h1", {}, T("Home")), h("section.empty", {}, h("h2", {}, T("Connect your apps")), h("p", {}, T("Add Sonarr, Radarr, Prowlarr, NZBGet and Bazarr. You need their address and API key.")),
      h("button.main", { onclick: () => location.hash = "settings/apps" }, T("Open Settings")))];
    const waiting = reqs.filter(r => r.status === "pending"), s = o.downloads.status;
    const active = o.downloads.rows.filter(r => r.state !== "queued").slice(0, 4);
    return [h("h1", {}, T("This week")),
      h("section", {}, programme(o.calendar)),
      waiting.length > 0 && h("section", {}, h("h2", {}, T`${one(waiting.length, "request")} waiting`), h(".stack", {}, waiting.slice(0, 3).map(ticket)), waiting.length > 3 && h("p", {}, h("a", { href: "#requests" }, T("See all requests")))),
      h(".halves", {},
        h("section", {}, h("h2", {}, T("Downloading")), s && h("p.dim", {}, s.paused ? T("Paused") : T`${pace(s.speed)}, ${size(s.left)} to go`),
          active.length ? h("ul.list", {}, active.map(r => download(r, false))) : h("p.dim", {}, T("Nothing is downloading."))),
        h("section", {}, h("h2", {}, T("Server")),
          h("ul.list", {}, Object.entries(o.libraries).filter(([, v]) => v).map(([k, v]) => h("li", {}, h("span.grow", {}, `${v.count} ${k === "film" ? T("films") : T("series|many")}`), h("span.num.dim", {}, size(v.size)))),
            s && h("li", {}, h("span.grow", {}, T("Free for downloads")), h("span.num.dim", {}, size(s.free))),
            h("li", {}, open.inbox ? h("a.grow", { href: "#inbox", class: open.urgent ? "bad" : "" }, open.inbox === 1 ? T("1 thing needs you") : T`${open.inbox} things need you`)
              : h("span.grow.good", {}, T("Nothing needs you."))))))];
  },
  inbox,
  async library(kind) {
    if (KIND[kind]) libKind = kind;
    const all = await api("GET", "library/" + libKind);
    // what you chose here stays until you go to another page
    // the filters also stay between films and series; what was ticked doesn't
    if (browser.library?.kind !== libKind) browser.library = { name: "", state: "", airing: "", sort: "title", ...browser.library, kind: libKind, limit: 120, chosen: new Map(), on: false };
    const kept = browser.library;
    const name = h("input", { type: "search", value: kept.name, placeholder: T("Filter by title"), "aria-label": T("Filter by title"), oninput: draw });
    const state = h("select", { "aria-label": T("Status"), onchange: draw }, h("option", { value: "" }, T("Any status")), ["available", "partial", "wanted", "unreleased"].map(s => h("option", { value: s, selected: s === kept.state }, STATE[s])));
    const airing = libKind === "series" && h("select", { "aria-label": T("Ended or continuing"), onchange: draw }, h("option", { value: "" }, T("Ended or not")), Object.entries(AIRING).map(([k, v]) => h("option", { value: k, selected: k === kept.airing }, v)));
    const sort = h("select", { "aria-label": T("Order"), onchange: draw }, [["title", T("By title")], ["added", T("Newest first")], ["size", T("Largest first")]].map(([k, v]) => h("option", { value: k, selected: k === kept.sort }, v)));
    const grid = h("div"), labels = new Map(), shown = libKind; let rows = [], now = { busy: {}, have: {} };
    // on the poster: the subtitles that are there, and that Thuisbios looks for them. Only these labels change, so the page stays where it was
    const mark = () => labels.forEach((x, id) => x.replaceChildren(now.busy[id] ? h("span.seeking", {}, SEEKING[now.busy[id]]) : "",
      ...(now.have[id] ?? []).map(l => h("span.lang", { role: "img", "aria-label": LANGS[l][1], title: LANGS[l][1] }, LANGS[l][0]))));
    const marked = t => { const p = poster(t), x = h("span.marks"); labels.set(t.id, x); p.append(x); return p; };
    const ask = async () => { try { now = await api("GET", "subtitles/posters/" + shown); mark(); } catch { /* the next time then */ } };
    const picks = picking(kept, all, { open: () => rows, count: n => shown === "film" ? one(n, "film") : one(n, "series", "series|many"), draw: () => draw(),
      tools: [[T("Search"), "", list => searchMany(shown, list, kept)], [T("Remove"), "danger", list => removeMany(shown, list, kept)]] });
    const tile = t => {
      const b = h("button.film", { "aria-pressed": kept.on ? String(kept.chosen.has(t.id)) : null, onclick: () => { if (!kept.on) return title(t.kind, t.id); picks.flip(t); b.setAttribute("aria-pressed", String(kept.chosen.has(t.id))); } }, marked(t), h("span.title", {}, t.title),
        stateOf(t.busy ? "downloading" : t.state), t.kind === "series" && t.total > 0 && h("span.dim.small.num", {}, ` ${t.have}/${t.total}`));
      return b;
    };
    function draw(e) {
      if (e) kept.limit = 120;
      Object.assign(kept, { name: name.value, state: state.value, sort: sort.value }, airing && { airing: airing.value });
      const limit = kept.limit;
      labels.clear();
      const q = name.value.toLowerCase();
      rows = all.filter(t => t.title.toLowerCase().includes(q) && (!state.value || t.state === state.value) && (!airing || !airing.value || t.airing === airing.value))
        .sort(sort.value === "size" ? (a, b) => b.size - a.size : sort.value === "added" ? (a, b) => (b.added ?? "").localeCompare(a.added ?? "") : (a, b) => a.title.localeCompare(b.title));
      grid.replaceChildren(rows.length ? h(".posters", {}, rows.slice(0, limit).map(tile)) : h("p.dim", {}, all.length ? T("No titles match these filters.") : T("Nothing here yet. Search above to add something.")),
        rows.length > limit ? h("p", {}, h("button", { onclick: () => { kept.limit += 240; draw(); } }, T`Show more (${rows.length - limit} left)`)) : "");
      mark(); picks.tell();
    }
    draw();
    (async () => { await ask(); do { await new Promise(r => setTimeout(r, 4000)); if (!document.hidden && grid.isConnected) await ask(); } while (grid.isConnected); })();
    return [h(".row.apart.kinds", {}, h("h1", {}, T("Library")), h(".row", {}, Object.entries(KIND).map(([k, v]) => h("button", { class: k === libKind ? "chosen" : "", "aria-pressed": String(k === libKind), onclick: () => { libKind = k; location.hash === "#library" ? show(true) : location.hash = "library"; } }, v)))),
      h("section", {}, h(".row.filters", {}, name, state, airing, sort, all.length > 0 && picks.start), airing && all.length > 0 && h("p.legend.small.dim", {}, Object.keys(AIRING).filter(k => all.some(t => t.airing === k)).map(k => h("span", {}, airingMark(k), AIRING[k])))), h("section", {}, grid, picks.bar)];
  },
  async missing() {
    const m = await api("GET", "missing"), kept = browser.missing ??= { series: { chosen: new Map(), on: false }, film: { chosen: new Map(), on: false } };
    const block = (k, label, row, start, bar) => h("section", {}, h(".row.apart", {}, h("h2", {}, label), start), !m[k].ok ? h("p.note", {}, S(m[k].error)) : !m[k].data ? h("p.dim", {}, T("Bazarr is not connected yet.")) : [
      h("p.dim.small", {}, m[k].data.total > m[k].data.items.length ? T`${m[k].data.total} in total, showing ${m[k].data.items.length}.` : T`${m[k].data.total} in total.`),
      m[k].data.items.length > 0 && h("ul.list", {}, m[k].data.items.map(row)), bar]);
    const video = i => h("li", {}, h(".grow", {}, h("button.plain.others", { onclick: () => title(i.kind, i.title_id) }, h("strong", {}, i.title)), h("p.dim.small", {}, i.detail, i.date && `, ${date(i.date)}`),
        i.looked && h("p.dim.small", {}, h("button.plain.others", { onclick: () => searches(i.kind, i.title_id, i.episode_id, `${i.title} ${i.detail}`) }, lastSearch(i.looked)))),
      h("button", { onclick: () => releases(i.kind, i.title_id, i.episode_id ? { episode: i.episode_id } : {}, `${i.title} ${i.detail}`) }, T("Manual search")));
    // a list to tick takes the place of the usual one
    const part = (k, label, count, tools) => {
      const all = m[k].ok ? m[k].data.items.map(i => ({ ...i, id: i.episode_id ?? i.title_id, name: `${i.title} ${i.detail}`.trim() })) : [];
      const picks = picking(kept[k], all, { open: () => all, count, tools, draw: () => { const now = make(); box.replaceWith(now); box = now; picks.tell(); } });
      const tick = i => h("li", {}, h("label.tick", {}, h("input", { type: "checkbox", checked: kept[k].chosen.has(i.id), onchange: () => picks.flip(i) }), h("span.grow", {}, h("strong", {}, i.title), h("span.dim.small", {}, i.detail, i.date && `, ${date(i.date)}`))));
      const make = () => { const s = block(k, label, i => kept[k].on ? tick(all.find(x => x.id === (i.episode_id ?? i.title_id))) : video(i), all.length > 0 && picks.start, all.length > 0 && picks.bar); if (kept[k].on) s.querySelector(".list")?.classList.add("picks"); return s; };
      let box = make();
      picks.tell();
      return box;
    };
    return [h("h1", {}, T("Missing")),
      part("series", T("Episodes"), n => one(n, "episode"), [[T("Search"), "", list => searchMany("series", list, kept.series)], [T("Stop following"), "danger", list => stopFollowing(list, kept.series)]]),
      part("film", T("Films"), n => one(n, "film"), [[T("Search"), "", list => searchMany("film", list, kept.film)], [T("Remove"), "danger", list => removeMany("film", list, kept.film)]]),
      block("subtitles", T("Subtitles"), i => h("li", {}, h(".grow", {}, h("strong", {}, i.title), i.detail && h("p.dim.small", {}, i.detail)),
        i.languages.map(l => h("button", { onclick: act(() => api("POST", "subtitles", { kind: i.kind, id: i.id, series_id: i.series_id, code: l.code, forced: l.forced, hi: l.hi }), T`Bazarr searched for ${S(l.name)} subtitles.`) }, T`Search ${S(l.name)}${l.forced ? T(" (forced)") : l.hi ? T(" (HI)") : ""}`))))];
  },
  async downloads() {
    const [d, past] = await Promise.all([api("GET", "downloads"), api("GET", "downloads/history").catch(() => [])]), s = d.status;
    const act2 = (path, body) => act(async () => { await api("POST", path, body); show(); });
    const speeds = [0, 5, 10, 25, 50, 100], now = s && s.limit != null ? s.limit / 1024 : s ? null : 0;
    if (now != null && !speeds.includes(now)) speeds.push(now);
    return [tabs("downloads"), h(".row.apart", {}, h("h1", {}, T("Downloads")), s && h(".row", {},
        h("label.tick", {}, T("Limit"), h("select", { onchange: async e => { try { await api("POST", "downloads/limit", { kb: Math.round(e.target.value * 1024) }); toast(T("Limit changed.")); } catch (x) { lost(x); } e.target.blur(); } },
          now == null && h("option", { value: "", selected: true, disabled: true }, T("Different")), speeds.sort((a, b) => a - b).map(v => h("option", { value: v, selected: v === now }, v ? T`${+v.toFixed(1)} MB/s` : T("None"))))),
        h("button.main", { onclick: act2(s.paused ? "downloads/resume" : "downloads/pause") }, s.paused ? T("Resume all") : T("Pause all")),
        !s.paused && s.some_paused && h("button", { onclick: act2("downloads/resume") }, T("Resume all")))),
      h("section", {}, !d.ok && (d.connected || !s) && h("p.note", {}, S(d.error)), errors(d.errors), s && h("p.dim.num", {}, s.paused ? T`Paused, ${size(s.left)} to go` : T`${pace(s.speed)}, ${size(s.left)} to go`),
        s?.downloaders > 1 && s.limit !== 0 && h("p.dim.small", {}, T("The limit counts for each downloader separately.")),
        d.rows.length ? h("ul.list", {}, d.rows.map(r => download(r, true))) : h("p.dim", {}, T("The queue is empty."))),
      past.length > 0 && h("section", {}, h("h2", {}, T("Finished")), h("ul.list", {}, past.map(p => h("li", {}, h(".grow", {}, p.name, h("p.small", { class: p.ok ? "dim" : "bad" }, p.ok ? date(p.date) : T`Failed (${(p.status.split("/")[1] ?? p.status).toLowerCase()}), ${date(p.date)}`)), h("span.num.dim", {}, size(p.size))))))];
  },
  // Draws itself again in parts, so that what you opened or looked back at stays
  async subtitles() {
    const busy = h("div"), whole = h("div.stack"), planned = h("div"), log = h("div"), past = new Map(), drawn = new Map();
    const draw = (box, from, make) => {
      const text = JSON.stringify(from);
      if (drawn.get(box) === text) return;
      drawn.set(box, text);
      const open = new Set([...box.querySelectorAll("details[open]")].map(x => x.dataset.key));
      box.replaceChildren(...[make()].flat(9).filter(Boolean));
      box.querySelectorAll("details").forEach(x => { x.open = open.has(x.dataset.key); });
    };
    const list = () => { const rows = [...past.values()].filter(j => j.rows.length).sort((a, b) => b.number - a.number); draw(log, rows, () => rows.length ? rows.map(hunt) : h("p.dim", {}, T("Nothing yet."))); };
    const check = x => h("li", {}, h(".grow", {}, h("strong", {}, x.label), h("p.dim.small.num", {}, T`Check ${x.check} of ${x.of}`)),
      h(".when.small", {}, x.next * 1000 <= Date.now() ? T("Soon") : [h("p.num", {}, moment(x.next)), h("p.dim.num", {}, ahead(x.next))]));
    const fill = async () => {
      const s = await api("GET", "subtitles"), running = s.jobs.filter(j => j.running), auto = s.automatic.film || s.automatic.series;
      s.jobs.forEach(j => j.running || past.set(j.number, j));
      draw(busy, [running, s.loans], () => running.length || s.loans.length ? [running.map(hunt), s.loans.length > 0 && h("ul.list", {}, s.loans.map(loan))] : h("p.dim", {}, T("No subtitles are being searched right now.")));
      draw(whole, s.library, () => completion(s.library, fill));
      draw(planned, [s.planned, s.without, auto, Math.floor(Date.now() / 60000)], () => [
        s.planned.length ? h("ul.list", {}, s.planned.slice(0, 20).map(check)) : h("p.dim", {}, auto ? T("No checks are planned.") : T("Thuisbios doesn't look for subtitles by itself now. You turn that on in the settings.")),
        s.planned.length > 20 && h("details", { "data-key": "rest" }, h("summary", {}, T`Show ${s.planned.length - 20} more`), h("ul.list", {}, s.planned.slice(20).map(check))),
        [["nl", n => T`${n} without Dutch subtitles after the last try`], ["en", n => T`${n} without English subtitles after the last try`]].map(([l, said]) =>
          s.without[l].length > 0 && h("details", { "data-key": "without-" + l }, h("summary", {}, said(s.without[l].length)), h("ul.list", {}, s.without[l].map(x => h("li", {}, x)))))]);
      list();
      return s;
    };
    const first = await fill();
    const more = h("button", { onclick: act(async () => {
      const rows = await api("GET", "subtitles/history?before=" + Math.min(...past.keys()));
      rows.forEach(j => past.set(j.number, j)); list();
      if (rows.length < 50) more.replaceWith(h("p.dim.small", {}, T("There is nothing older.")));
    }) }, T("Show older searches"));
    (async () => { do { await new Promise(r => setTimeout(r, 3000)); if (!document.hidden && log.isConnected) await fill().catch(() => {}); } while (log.isConnected); })();
    return [h(".row.apart", {}, h("h1", {}, T("Subtitles")), h("button", { onclick: () => location.hash = "settings/subtitles" }, T("Settings"))),
      h("section", {}, h("h2", {}, T("Busy now")), busy),
      h("section", {}, h("h2", {}, T("What you already have")), whole),
      h("section", {}, h("h2", {}, T("Planned checks")), h("p.dim", {}, T("When nothing was found for a new download, Thuisbios looks again after 6 hours, and after 1, 3, 7, 14 and 30 days.")), planned),
      h("section", {}, h("h2", {}, T("What happened")), log, first.jobs.length >= 20 && h(".row", {}, more))];
  },
  // What you look for and how far you went back stays while you are on the page
  async history() {
    const box = h("div"), say = h("div"), more = h("button", {}, T("Show older downloads"));
    let rows = [], asked = 0;
    const fill = async older => {
      const mine = ++asked, q = new URLSearchParams({ kind: sought.kind, q: sought.q, before: older ? rows.at(-1).id : 0 });
      const d = await api("GET", "history?" + q);
      if (mine !== asked) return;
      rows = older ? [...rows, ...d.rows] : d.rows;
      say.replaceChildren(...d.problems.map(p => h("p.note", {}, S(p))), ...(d.reading ? [h("p.dim.small", {}, T("The history of Sonarr or Radarr is still being read. Open this page again in a minute."))] : []));
      box.replaceChildren(...rows.length ? downloaded(rows).flat() : [h("p.dim", {}, sought.q || sought.kind ? T("Nothing found.") : T("Nothing yet."))]);
      more.hidden = !d.more;
    };
    more.onclick = act(() => fill(true));
    let timer;
    const kind = h("select", { onchange: () => { sought.kind = kind.value; fill().catch(lost); } }, Object.entries({ "": T("Everything"), film: T("Films"), series: T("Series"), other: T("Other") }).map(([k, v]) => h("option", { value: k, selected: k === sought.kind }, v)));
    const input = h("input", { type: "search", value: sought.q, oninput: () => { sought.q = input.value; clearTimeout(timer); timer = setTimeout(() => fill().catch(lost), 300); } });
    await fill();
    return [tabs("history"), h("h1", {}, T("History")), h("section", {}, h("p.dim", {}, T("What was downloaded, when and with what. The newest first.")),
      h(".row.filters", {}, h("label", {}, T("Show"), kind), h("label", {}, T("Search"), input)), say, box, h(".row", {}, more))];
  },
  async torrents() {
    const vpn = await api("GET", "vpn"), on = vpn.state === "on";
    const [src, list] = await Promise.all([sources ??= api("GET", "browse/sources"), on ? api("GET", "torrents").catch(e => ({ error: e.message })) : null]);
    const out = [tabs("torrents"), h(".row.apart", {}, h("h1", {}, T("Torrents")), on && h(".row", {}, h("button", { onclick: () => location.hash = "settings/torrents" }, T("Limits")), h("button.main", { onclick: () => newTorrent() }, T("Add torrent")))),
      h("section", {}, vpnBox(vpn))];
    if (on) out.push(h("section", {}, h("h2", {}, T("Your torrents")), list.error ? h("p.note", {}, list.error) : [
      h("p.dim.num", {}, T`${pace(list.status.down)} down, ${pace(list.status.up)} up`, list.slow_until && [". ", h("a", { href: "#settings/torrents" }, T`Slower until ${list.slow_until}`)]),
      list.rows.length ? [[T("Downloading"), list.rows.filter(t => !complete(t)), T("Nothing is downloading now.")], [T("Seeding"), list.rows.filter(complete), T("Nothing is seeding now.")]].map(([name, rows, none]) =>
        [h("h3.part", {}, rows.length ? `${name} (${rows.length})` : name), rows.length ? h("ul.list", {}, rows.map(torrent)) : h("p.dim", {}, none)]) : h("p.dim", {}, T("Nothing here yet. Find something below, or add a link or file."))]));
    // the search box and results stay in place while the rest of the page refreshes, until you go to another page
    browser.torrent ??= finder(src, "torrent");
    out.push(browser.torrent);
    return out;
  },
  async nzb() {
    const [src, d] = await Promise.all([sources ??= api("GET", "browse/sources"), api("GET", "nzb")]), s = d.status, ready = s.servers.length > 0;
    const set = body => act(async () => { await api("PUT", "nzb/settings", body); show(); });
    browser.usenet ??= finder(src, "usenet");
    return [tabs("nzb"), h(".row.apart", {}, h("h1", {}, T("NZB")), ready && h(".row", {}, h("button", { onclick: () => nzbLimits(s) }, T("Limits")), h("button", { onclick: set({ paused: !s.paused }) }, s.paused ? T("Resume all") : T("Pause all")), h("button.main", { onclick: () => newNzb() }, T("Add NZB")))),
      !ready ? h("section.empty", {}, h("h2", {}, T("Add your Usenet provider")), h("p", {}, T("Downloads always use SSL, with a checked certificate.")), h("button.main", { onclick: () => editServer() }, T("Add provider"))) : h("section", {},
        s.problem && h("p.note", {}, S(s.problem)), s.servers.filter(x => x.problem).map(x => h("p.note", {}, `${x.host}: ${S(x.problem)}`)),
        h("p.dim.num", {}, s.paused ? T`Paused, ${size(s.left)} to go` : T`${pace(s.speed)}, ${size(s.left)} to go, ${size(s.free)} free`),
        d.rows.length ? h("ul.list", {}, d.rows.map(nzbJob)) : h("p.dim", {}, T("Nothing here yet. Find something below, or add an NZB file.")),
        d.elsewhere && h("p.dim.small", {}, T`${one(d.elsewhere.count, "other download")} in ${d.elsewhere.client.split(" and ").join(T(" and "))}. See `, h("a", { href: "#downloads" }, T("Downloads")), ".")),
      browser.usenet];
  },
  async indexers(which) {
    const kind = NZB[which] ? which : "torrent", d = await api("GET", "indexers"), rows = d.rows.filter(x => x.protocol === kind);
    return [h(".row.apart", {}, h("h1", {}, kind === "torrent" ? T("Torrent indexers") : T("NZB indexers")), h(".row", {},
        d.prowlarr && h("button", { onclick: act(async () => { const { added } = await api("POST", "indexers/prowlarr"); toast(added ? T`${one(added, "indexer")} added.` : T("Nothing new in Prowlarr.")); sources = null; browser = {}; show(); }) }, T("Check Prowlarr")),
        kind === "usenet" && !d.rows.some(x => x.host === "api.nzbgeek.info") && h("button", { onclick: () => editIndexer("usenet", { geek: true }) }, T("Add NZBGeek")), kind === "torrent" && h("button.main", { onclick: () => siteList(rows) }, T("Add from list")), h("button", { class: kind === "torrent" ? "" : "main", onclick: () => editIndexer(kind) }, kind === "torrent" ? T("Add by address") : T("Add indexer")))),
      h("section", {}, 
        d.problem && h("p.note", {}, S(d.problem)),
        rows.length ? h("ul.list", {}, rows.map(indexer)) : h("p.dim", {}, T("No indexers yet.")),
        kind === "torrent" && h("p.dim.small", {}, T("The VPN choice is about searching and opening torrent files. The downloads themselves always go through the VPN.")))];
  },
  async requests() {
    const [reqs, f, over] = await Promise.all([api("GET", "requests"), api("GET", "friends"), api("GET", "finished")]);
    const open = reqs.filter(r => r.status === "pending"), rest = reqs.filter(r => r.status !== "pending");
    const link = code => `${f.url || "http://ADDRESS:8701"}/#invite=${code}`;
    return [h("h1", {}, T("Requests")),
      h("section", {}, open.length ? h(".stack", {}, open.map(ticket)) : h("p.dim", {}, T("Nothing is waiting for you."))),
      over.length > 0 && h("section", {}, h("h2", {}, T("Finished watching")), h("ul.list", {}, over.map(finishedRow))),
      rest.length > 0 && h("section", {}, h("h2", {}, T("Handled")), h(".stack", {}, rest.map(ticket))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T("Friends")), h("button.main", { onclick: () => invite(f, link) }, T("Invite a friend"))),
        f.people.length ? h("ul.list", {}, f.people.map(friend)) : h("p.dim", {}, T("No friends yet. Send someone an invitation.")),
        f.invites.length > 0 && [h("h3", {}, T("Open invitations")), h("ul.list", {}, f.invites.map(i => h("li", {}, h(".grow", {}, i.note || T("Invitation"), h("p.dim.small", {}, T`Valid until ${date(i.expires * 1000)}`)),
          h("button", { onclick: () => showLink(link(i.code)) }, T("Show link")), h("button.danger", { onclick: act(async () => { await api("DELETE", "friends/invite/" + i.code); show(); }) }, T("Cancel")))))])];
  },
  async series(part) {
    if (part === "move") return moving("series");
    const s = await api("GET", "series"), c = s.copying, busy = !!c && !c.ended, all = s.compared.same + s.compared.other + s.compared.only;
    const mode = (m, text) => act(async () => { await api("PUT", "series", { mode: m }); show(); }, text);
    const over = () => sure(T("Let Thuisbios do your series?"), T("Stop the Sonarr container right after this, otherwise both download the same episodes. Bazarr gets its series from Sonarr, so new episodes won't get subtitles from Bazarr any more. You can go back at any time."), T("Switch to Thuisbios"), async () => { await api("PUT", "series", { mode: "on" }); show(); });
    const copy = act(async () => { await api("POST", "series/copy"); show(); });
    const quality = h("select", { onchange: async e => { try { await api("PUT", "series", { profile: +e.target.value }); toast(T("Quality saved.")); } catch (x) { lost(x); } } }, s.profiles.map(p => h("option", { value: p.id, selected: p.id === s.profile }, p.name)));
    const { wishes, reset, picture } = ranking("series", s);
    const state = { on: ["on", T("Thuisbios does your series"), T("It looks for new episodes every 15 minutes and files them in your series folder.")],
      trial: ["waiting", T("Trial: Sonarr works, Thuisbios watches"), T("Thuisbios chooses what it would download and compares that with Sonarr. It doesn't download or change anything.")],
      off: ["idle", s.sonarr_known ? T("Sonarr does your series") : T("Not in use"), s.sonarr_known ? T("Copy your list first, then start a trial.") : T("Switch to Thuisbios to follow series here.")] }[s.mode];
    return [back(), h("h1", {}, TITLES.series),
      h(".vpn", { class: state[0] }, h(".row.apart", {}, h("div", {}, h("h2", {}, state[1]), h("p", {}, state[2])),
          h(".row", {}, s.mode === "off" ? s.sonarr_known && h("button", { class: s.series ? "main" : "", disabled: !s.folder || !s.series || busy, onclick: mode("trial", T("The trial has started.")) }, T("Start trial")) : h("button", { onclick: mode("off") }, s.mode === "on" ? T("Go back to Sonarr") : T("Stop trial")),
            s.mode !== "on" && h("button", { class: s.mode === "trial" || !s.sonarr_known ? "main" : "", disabled: !s.folder || busy, onclick: over }, T("Switch to Thuisbios")))),
        s.both.length > 0 && h("p.bad", {}, T`These series are in both Thuisbios and Sonarr, so both download the same episodes: ${s.both.join(", ")}. Remove them in Sonarr, or turn off monitoring there.`),
        s.mode === "trial" && h("dl.facts", {}, [[T("Same choice"), s.compared.same], [T("Another choice"), s.compared.other], [T("Only Sonarr took it"), s.compared.only]].map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd.num", {}, v)))),
        s.mode === "trial" && !all && h("p.small", {}, T("This fills up as Sonarr finds new episodes. That can take a few days."))),
      !s.folder && h("section", {}, h("h2", {}, T("Your series folder is missing")), h("p", {}, T("Add this line under volumes in your compose file, with the folder that Sonarr uses now in front.")), h("code.link", {}, "- /mnt/user/YOUR-SERIES-FOLDER:/series")),
      !s.indexers && h("section", {}, h("p.note", {}, T("There is no indexer to search yet. Add one under Indexers."))),
      stuck("series", s.stuck),
      s.doubles.length > 0 && h("section", {}, h(".row.apart", {}, h("h2", {}, T("Double episodes")), h("button", { onclick: () => toBin(s.doubles) }, T("Move all to the bin"))),
        h("p.dim", {}, T`Thuisbios uses another file for ${s.doubles.length === 1 ? T("this episode") : T("these episodes")}. The extra files take up ${size(s.doubles.reduce((n, x) => n + x.size, 0))}. Check the names first: a special version you want to keep can be in here too.`),
        h("details", {}, h("summary", {}, one(s.doubles.length, "extra file")), h("ul.list", {}, s.doubles.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small", {}, T`Extra: ${x.path.split("/").pop()} (${size(x.size)})`), h("p.small.dim", {}, T`In use: ${x.keep.split("/").pop()}`)), h("button", { onclick: () => toBin([x]) }, T("Move to the bin"))))))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, one(s.series, "series", "series|many") + " in Thuisbios"), s.sonarr_known && s.mode === "on" ? h("button", { onclick: () => location.hash = "series/move" }, T("Move series from Sonarr")) : s.sonarr_known && h("button", { class: s.mode === "off" && !s.series ? "main" : "", disabled: !s.folder || busy, onclick: copy }, s.series ? T("Copy new ones from Sonarr") : T("Copy list from Sonarr"))),
        busy ? h("p", { role: "status" }, T`Copying ${c.at} of ${c.total}. You can leave this page.`) : s.sonarr_known && h("p.dim", {}, s.mode === "on" ? T("Series that are only in Sonarr aren't shown in your library. Choose which ones Thuisbios takes over.") : T("Copying only reads from Sonarr. Nothing there changes.")),
        c?.skipped.length > 0 && h("details", {}, h("summary", {}, T`${c.skipped.length} not copied`), h("ul.list", {}, c.skipped.map(x => h("li", {}, S(x))))),
        s.mode === "off" && s.sonarr_known && s.series > 0 && h("p", {}, h("a", { href: "#series/move" }, T("Take copied series off the list"))),
        s.warnings.length > 0 && h("details", {}, h("summary", {}, T`${s.warnings.length} with a warning`), h("ul.list", {}, s.warnings.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small.dim", {}, S(x.warning))))))),
        h(".row.filters", {}, h("label", {}, T("Quality for new series"), quality))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T("Order of preferences")), reset), h("p.dim", {}, T("The first line counts most. The next one only decides between releases that are equal in everything above it. This is for new downloads: nothing is replaced only for its subtitles.")), wishes, picture),
      happened(s.log),
      h("section", {}, h("p.dim.small", {}, T("Episode data comes from "), h("a", { href: "https://www.tvmaze.com", target: "_blank", rel: "noreferrer" }, "TVmaze"), T(" (CC BY-SA 4.0), scene numbering from "), h("a", { href: "https://thexem.info", target: "_blank", rel: "noreferrer" }, "TheXEM"), "."))];
  },
  async films(part) {
    if (part === "move") return moving("film");
    const s = await api("GET", "films"), c = s.copying, busy = !!c && !c.ended, all = s.compared.same + s.compared.other + s.compared.only, ready = s.folder && s.key && !busy;
    const put = async (body, text) => { try { await api("PUT", "films", body); toast(text); return true; } catch (x) { lost(x); } };
    const go = (m, text) => async () => { await api("PUT", "films", { mode: m }); show(); return text; };
    const over = () => sure(s.copied ? T("Let Thuisbios do all your films?") : T("Let Thuisbios do your new films?"), s.radarr_known && !s.copied ? T("From now on you only see the films here that you add in Thuisbios, and Thuisbios downloads those. Keep Radarr running: it goes on with the films it has. You can move those later, one by one or all at once.") : s.radarr_known ? T("The films from Radarr come along, and nothing you have is downloaded again. Stop the Radarr container right after this, otherwise both download the same films. If you use NZBGet only for films, it can stop as well. You can go back at any time.") : T("Thuisbios looks for the films you add and files them in your films folder."), T("Switch to Thuisbios"), go("on"));
    const stop = () => sure(s.mode === "on" ? T("Go back to Radarr?") : T("Stop the trial?"), T("Radarr has to be running for this. Films that are only in Thuisbios aren't shown or looked for until you start again. Their files stay where they are."), s.mode === "on" ? T("Go back to Radarr") : T("Stop trial"), go("off"));
    const trial = () => sure(T("Start the trial?"), T("From now on Thuisbios downloads the films you add here. Radarr keeps the films it has, and doesn't get new ones from Thuisbios."), T("Start trial"), go("trial", T("The trial has started.")));
    const fetchList = async () => { await api("POST", "films/copy"); show(); };
    const copy = act(fetchList);
    const quality = h("select", { onchange: e => put({ profile: +e.target.value }, T("Quality saved.")) }, s.profiles.map(p => h("option", { value: p.id, selected: p.id === s.profile }, p.name)));
    const key = h("input", { type: "password", autocomplete: "off", required: true, minLength: 20, placeholder: s.key ? T("Saved") : "" }), check = h("button", { class: s.key ? "" : "main" }, T("Test and save"));
    const { wishes, reset, picture } = ranking("films", s);
    const wait = h("input", { type: "number", min: 1, max: 730, step: 1, required: true, value: s.wait });
    const NAMES = { sd: "SD", 720: "720p", 1080: "1080p", 2160: "4K" };
    const sizes = ["sd", "720", "1080", "2160"].map(k => {
      const input = h("input", { type: "number", min: .2, max: 200, step: "any", required: true, value: s.sizes[k], oninput: () => tell() }), hint = h("span.dim.small.num"), tell = () => { hint.textContent = input.value ? T`${(input.value * 2.5).toLocaleString(locale, { maximumFractionDigits: 1 })} GB for a film of 2.5 hours` : ""; };
      tell(); return [k, { input, hint, tell }];
    });
    const standard = h("button", { type: "button", onclick: () => { for (const [k, x] of sizes) { x.input.value = s.standard_sizes[k]; x.tell(); } sizes[0][1].input.form.requestSubmit(); } }, T("Standard sizes"));
    const state = { on: ["on", T("Thuisbios does your films"), T("It looks for new releases every 15 minutes and files them in your films folder.")],
      trial: ["on", T("Trial: Thuisbios does new films, Radarr keeps its own"), T("What you add here, Thuisbios downloads itself. For the films in Radarr it only notes what it would have chosen.")],
      off: ["idle", s.radarr_known ? T("Radarr does your films") : T("Not in use"), s.radarr_known ? T("Switch to Thuisbios for new films only, or copy your list first to try it with everything.") : T("Switch to Thuisbios to have films here.")] }[s.mode];
    return [back(), h("h1", {}, TITLES.films),
      h(".vpn", { class: state[0] }, h(".row.apart", {}, h("div", {}, h("h2", {}, state[1]), h("p", {}, state[2])),
          h(".row", {}, s.mode === "off" ? s.radarr_known && h("button", { class: s.copied ? "main" : "", disabled: !ready || !s.copied, onclick: trial }, T("Start trial")) : h("button", { onclick: stop }, s.mode === "on" ? T("Go back to Radarr") : T("Stop trial")),
            s.mode !== "on" && h("button", { class: s.mode === "trial" || !s.copied ? "main" : "", disabled: !ready, onclick: over }, T("Switch to Thuisbios")))),
        s.both.length > 0 && h("p.bad", {}, T`These films are in both Thuisbios and Radarr, so both can download them: ${s.both.length > 6 ? T`${s.both.slice(0, 5).join(", ")} and ${s.both.length - 5} more` : s.both.join(", ")}. Stop Radarr, or remove them there or turn off monitoring.`),
        s.mode === "trial" && h("dl.facts", {}, [[T("Same choice"), s.compared.same], [T("Another choice"), s.compared.other], [T("Only Radarr took it"), s.compared.only]].map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd.num", {}, v)))),
        s.mode === "trial" && !all && h("p.small", {}, T("This fills up as Radarr downloads films. That can take a while."))),
      !s.folder && h("section", {}, h("h2", {}, T("Your films folder is missing")), h("p", {}, T("Add this line under volumes in your compose file, with the folder that Radarr uses now in front.")), h("code.link", {}, "- /mnt/user/YOUR-FILMS-FOLDER:/films")),
      h("section", {}, h("h2", {}, T("TMDB key")), h("p.dim", {}, T("The film data comes from TMDB. A key is free with an account there. The API key and the read access token both work. "), h("a", { href: "https://www.themoviedb.org/settings/api", target: "_blank", rel: "noreferrer" }, T("Open TMDB"))),
        h("form.row.filters", { onsubmit: async e => { e.preventDefault(); check.disabled = true; if (await put({ tmdb_key: key.value.trim() }, T("Key works and is saved."))) show(); check.disabled = false; } }, h("label", {}, T("API key"), key), check, h("span", { class: s.key ? "good" : "dim" }, s.key ? T("Connected") : T("Not connected")))),
      !s.indexers && h("section", {}, h("p.note", {}, T("There is no indexer to search yet. Add one under Indexers."))),
      stuck("films", s.stuck),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T`${one(s.own, "film")} in Thuisbios`), s.radarr_known && s.mode === "on" ? h("button", { onclick: () => location.hash = "films/move" }, T("Move films from Radarr")) : s.radarr_known && h("button", { disabled: !ready, onclick: copy }, s.copied ? T("Copy new ones from Radarr") : T("Copy list from Radarr"))),
        s.copied > 0 && h("p", {}, T`${one(s.copied, "film")} copied from Radarr, which still takes care of them.`),
        busy ? h("p", { role: "status" }, T`Copying ${c.at} of ${c.total}. You can leave this page.`) : s.radarr_known && h("p.dim", {}, s.mode === "on" ? T("Films that are only in Radarr aren't shown in your library. Choose which ones Thuisbios takes over.") : T("Copying only reads from Radarr. Nothing there changes.")),
        c?.skipped.length > 0 && h("details", {}, h("summary", {}, T`${c.skipped.length} not copied`), h("ul.list", {}, c.skipped.map(x => h("li", {}, S(x))))),
        s.mode === "off" && s.radarr_known && s.copied > 0 && h("p", {}, h("a", { href: "#films/move" }, T("Take copied films off the list"))),
        s.warnings.length > 0 && h("details", {}, h("summary", {}, T`${s.warnings.length} with a warning`), h("ul.list", {}, s.warnings.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small.dim", {}, S(x.warning))))))),
        h(".row.filters", {}, h("label", {}, T("Quality for new films"), quality))),
      h("section", {}, h("h2", {}, T("Films that are still in the cinema")), h("p", {}, T("Thuisbios waits for the digital or disc release. As long as no date is known for that, it starts looking this many days after the cinema release.")),
        h("form.row.filters", { onsubmit: e => { e.preventDefault(); put({ wait: +wait.value }, T("Choice saved.")); } }, h("label", {}, T("Days after the cinema release"), wait), h("button", {}, T("Save"))),
        h("p.small.dim", {}, T`The standard is ${s.standard_wait} days. More days help against cinema recordings under a false name.`)),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T("Order of preferences")), reset), h("p.dim", {}, T("The first line counts most. The next one only decides between releases that are equal in everything above it. This is for new downloads: nothing is replaced only for its subtitles.")), wishes, picture),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T("Largest size")), standard), h("p.dim", {}, T("In GB for each hour of film. Larger releases aren't picked by themselves. You can still choose them in a manual search.")),
        h("form.row.filters", { onsubmit: async e => { e.preventDefault(); await put({ sizes: Object.fromEntries(sizes.map(([k, x]) => [k, +x.input.value])) }, T("Sizes saved.")); } }, sizes.map(([k, x]) => h("label", {}, NAMES[k], x.input, x.hint)), h("button", {}, T("Save sizes")))),
      happened(s.log),
      h("section.credit", {}, h("img", { src: "/app/tmdb.svg", alt: "TMDB", width: "7rem", onerror: e => e.target.replaceWith("TMDB") }), h("p.dim.small", {}, "This product uses the TMDB API but is not endorsed or certified by TMDB."))];
  },
  settings(part) {
    if (parts[part]) return parts[part]();
    return [h("h1", {}, T("Settings")), h("nav.menu", { "aria-label": T("Settings") }, Object.entries(SETTINGS).map(([k, [name, about]]) =>
      h("a", { href: k === "series" || k === "films" ? "#" + k : "#settings/" + k }, h("strong", {}, name), h("span.dim.small", {}, about))))];
  },
};

// Ticking several titles or episodes, to do something with all of them. kept has what is chosen, so that a new drawing of the page keeps it.
function picking(kept, all, { open, count, draw, tools }) {
  const there = new Map(all.map(x => [x.id, x]));
  for (const id of [...kept.chosen.keys()]) there.has(id) ? kept.chosen.set(id, there.get(id)) : kept.chosen.delete(id);
  if (!all.length) kept.on = false;
  const turn = on => { kept.on = on; kept.chosen.clear(); draw(); if (!on) start.focus({ preventScroll: true }); };
  const start = h("button", { onclick: () => turn(true) }, T("Select"));
  const every = h("input", { type: "checkbox", onchange: () => { for (const x of open()) every.checked ? kept.chosen.set(x.id, x) : kept.chosen.delete(x.id); draw(); } });
  const total = h("p", { role: "status" }), press = tools.map(([text, look, work]) => h("button", { class: look, onclick: () => work([...kept.chosen.values()]) }, text));
  const bar = h(".choice.many", {}, h(".row.apart", {}, total, h("label.tick", {}, every, T("Choose all"))), h(".row", {}, press, h("button.plain", { onclick: () => turn(false) }, T("Cancel"))));
  const tell = () => {
    const rows = open(), n = rows.filter(x => kept.chosen.has(x.id)).length;
    bar.hidden = !kept.on; start.hidden = kept.on; bar.toggleAttribute("data-picking", kept.on);
    every.checked = n > 0 && n === rows.length; every.indeterminate = n > 0 && n < rows.length; every.disabled = !rows.length;
    for (const x of press) x.disabled = !kept.chosen.size;
    total.textContent = kept.chosen.size ? T`${count(kept.chosen.size)} chosen` : T("Nothing chosen yet");
  };
  return { start, bar, tell, flip: x => { kept.chosen.has(x.id) ? kept.chosen.delete(x.id) : kept.chosen.set(x.id, x); tell(); } };
}
const finished = kept => { kept.chosen.clear(); kept.on = false; show(); };
const names = list => h("ul.names.small", { tabIndex: 0 }, list.map(x => h("li", {}, x.name ?? (x.year ? `${x.title} (${x.year})` : x.title))));
// Without a dialog for a few: nothing is lost by searching
function searchMany(kind, list, kept) {
  const count = n => list[0].episode_id ? one(n, "episode") : kind === "film" ? one(n, "film") : one(n, "series", "series|many");
  const wanted = {};
  for (const x of list) x.episode_id ? (wanted[x.title_id] ??= []).push(x.episode_id) : wanted[x.id] = null;
  const go = async () => { await api("POST", `library/${kind}/search`, { wanted }); finished(kept); return T`Searching for ${count(list.length)}, one after the other. You can leave this page.`; };
  if (list.length > 20) return sure(T`Search for ${count(list.length)}?`, T("Thuisbios does them one after the other, so this can take hours. What you have already or isn't out yet is skipped. Indexers often allow a limited number of searches per day."), T("Search"), go);
  go().then(toast, lost);
}
function removeMany(kind, list, kept) {
  const count = n => kind === "film" ? one(n, "film") : one(n, "series", "series|many"), files = h("input", { type: "checkbox" });
  const d = modal(h(".stack", {}, h("h2", {}, T`Remove ${count(list.length)}?`), names(list), h("p", {}, T("They leave your library, and nothing looks for them any more. The files stay where they are, unless you choose otherwise.")),
    h("label.tick", {}, files, list.every(x => x.bin) ? kind === "film" ? T("Also remove the files. They stay in the bin for 7 days.") : T("Also remove the files. They stay in the bin for 30 days.") : T("Also delete the files. This can't be undone.")),
    h(".row", {}, h("button.danger", { onclick: act(async () => {
      const { done, left } = await api("POST", `library/${kind}/remove`, { ids: list.map(x => x.title_id ?? x.id), files: files.checked });
      d.close(); finished(kept);
      if (left.length) { const e = modal(h(".stack", {}, h("h2", {}, T`${count(left.length)} not removed`), h("ul.list", {}, left.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small", {}, S(x.why)))))), h(".row", {}, h("button", { onclick: () => e.close() }, T("Close"))))); }
      else toast(T`Removed: ${count(done.length)}.`);
    }) }, T`Remove ${count(list.length)}`), h("button", { onclick: () => d.close() }, T("Cancel")))));
}
function stopFollowing(list, kept) {
  const n = one(list.length, "episode");
  const d = modal(h(".stack", {}, h("h2", {}, T`Stop following ${n}?`), names(list), h("p", {}, T("Thuisbios no longer looks for them and they leave this page. The series and your files stay. You can follow a season again on the page of the series.")),
    h(".row", {}, h("button.danger", { onclick: act(async () => { await api("POST", "library/series/unfollow", { episodes: list.map(x => x.episode_id) }); d.close(); finished(kept); }, T`No longer following ${n}.`) }, T("Stop following")), h("button", { onclick: () => d.close() }, T("Cancel")))));
}

// Choose what Thuisbios takes over from Sonarr or Radarr. Until then it isn't in the library.
async function moving(kind) {
  const series = kind === "series", app = series ? "Sonarr" : "Radarr", page = series ? "series" : "films", m = await api("GET", "move/" + kind), job = m.job, on = m.mode === "on";
  const count = n => one(n, series ? "series" : "film", series ? "series|many" : "films");
  const top = [h("a.back", { href: "#" + page }, TITLES[page]), h("h1", {}, series ? T("Move series from Sonarr") : T("Move films from Radarr"))];
  const go = async (refs, action) => { await api("POST", "move/" + kind, { refs, action }); show(); };
  const DOING = { over: T("Moving to Thuisbios"), back: T`Moving back to ${app}`, keep: T("Keeping in Thuisbios"), drop: T("Taking off the list") };
  if (job && !job.ended) {
    const said = h("p", { role: "status" }), bar = h("i");
    const draw = j => { said.textContent = T`${j.at} of ${j.total}: ${j.title}`; bar.style.width = `${100 * j.at / j.total}%`; };
    draw(job);
    (async () => {
      do {
        await new Promise(r => setTimeout(r, 1500));
        if (!said.isConnected || document.hidden) continue;
        try { const j = await api("GET", `move/${kind}/job`); if (!j || j.ended) { if (said.isConnected) show(); return; } draw(j); } catch { /* the next time then */ }
      } while (said.isConnected);
    })();
    return [top, h("section", {}, h("h2", {}, DOING[job.action]), said, h(".bar", {}, bar), h("p.dim", {}, T("You can leave this page.")))];
  }
  // A list to tick. "All" leaves out what can't be done now, and what is better chosen one by one
  const picker = (rows, label, easy, about, buttons) => {
    const chosen = new Set(), list = h("ul.list.picks"), all = h("input", { type: "checkbox", onchange: () => { for (const r of open()) all.checked ? chosen.add(r.ref) : chosen.delete(r.ref); draw(); } });
    const name = h("input", { type: "search", placeholder: T("Filter by title"), "aria-label": T("Filter by title"), oninput: () => draw() });
    const seen = () => rows.filter(r => r.title.toLowerCase().includes(name.value.trim().toLowerCase())), open = () => seen().filter(easy);
    const press = buttons.map(([text, main, work]) => h("button", { class: main ? "main" : "", onclick: act(() => work([...chosen])) }, text)), total = h("p", { role: "status" });
    const tell = () => {
      const free = open(), n = free.filter(r => chosen.has(r.ref)).length;
      all.checked = n > 0 && n === free.length; all.indeterminate = n > 0 && n < free.length; all.disabled = !free.length;
      for (const x of press) x.disabled = !chosen.size;
      total.textContent = chosen.size ? T`${count(chosen.size)} chosen` : T("Nothing chosen yet");
    };
    const draw = () => {
      const now = seen();
      list.replaceChildren(...now.map(r => { const { stop, lines } = about(r); return h("li", {}, h("label.tick", {}, h("input", { type: "checkbox", checked: chosen.has(r.ref), disabled: stop, onchange: e => { e.target.checked ? chosen.add(r.ref) : chosen.delete(r.ref); tell(); } }), poster(r),
        h("span.grow", {}, h("strong", {}, r.title), h("span.dim.small", {}, [r.year, series ? T`${r.have} of ${r.total} episodes` : r.have ? T("Film is there") : T("Film is missing"), r.size > 0 && size(r.size), !r.followed && T`Not followed in ${app}`].filter(Boolean).join(", ")), lines))); }),
        ...(now.length ? [] : [h("li.dim", {}, T("No titles match these filters."))]));
      tell();
    };
    draw();
    return [h(".row.filters", {}, name, h("label.tick", {}, all, label)), list, h(".row.apart.choice", {}, total, h(".row", {}, press))];
  };
  const { rows, both } = m.rows.ok ? m.rows.data : { rows: [], both: [] }, mixed = both.some(r => !r.copied);
  const giveBack = refs => sure(T`Move back to ${app}?`, T`${app} looks for it again, just as before, and it leaves your library here. The files stay where they are.`, T("Move back"), () => go(refs, "back"));
  const drop = refs => sure(T`Take ${count(refs.length)} off the list in Thuisbios?`, T`${app} goes on with them. Your files stay, and nothing changes in ${app}. Downloads that Thuisbios started for them are stopped.`, T("Take off the list"), () => go(refs, "drop"));
  const OVER = { over: n => T`${n} moved to Thuisbios.`, back: n => T`${n} moved back to ${app}.`, keep: n => T`${n} kept in Thuisbios. ${app} no longer looks for them.`, drop: n => T`${n} taken off the list. ${app} goes on with them.` };
  const LEFT = { over: n => T`${n} not moved, so ${app} keeps doing these:`, back: n => T`${n} not moved back:`, keep: n => T`${n} not done:`, drop: n => T`${n} not done:` };
  return [top,
    job && h("section", {}, h("h2", {}, T("Last time")), job.done.length > 0 && h("p.good", {}, OVER[job.action](count(job.done.length))),
      job.done.some(x => x.why) && h("ul.list", {}, job.done.filter(x => x.why).map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small", {}, S(x.why)))))),
      job.left.length > 0 && [h("p.bad", {}, LEFT[job.action](count(job.left.length))), h("ul.list", {}, job.left.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small", {}, S(x.why))))))]),
    !m.rows.ok && h("section", {}, h("p.note", {}, S(m.rows.error))),
    both.length > 0 && h("section", {}, h("h2", {}, T`In both Thuisbios and ${app}`),
      h("p", {}, on ? T`These came along when the whole list was copied, or were added here by hand. As long as they are in both, both can download them. Choose who does what.` : T`These came along when the whole list was copied, or were added here by hand. ${app} does them now.`),
      h("p.dim", {}, T`What isn't in ${app} isn't listed here, and stays in Thuisbios.`),
      picker(both, mixed ? T("Choose all that were copied") : T("Choose all"), r => mixed ? r.copied : true, r => ({ lines: [
        mixed && !r.copied && h("span.small", {}, T`Not from the copy: added here on ${date(r.added * 1000)}`), r.loads > 0 && h("span.small", {}, T("Thuisbios is downloading for it")), r.problem && h("span.small.bad", {}, S(r.problem))] }),
      [[T("Take off the list here"), true, async refs => drop(refs)], ...(on ? [[T("Keep in Thuisbios"), false, refs => go(refs, "keep")]] : [])])),
    !on ? h("section", {}, h("p.note", {}, T`Moving works once you have switched to Thuisbios. Until then ${app} does everything.`)) : [
      h("section", {}, h("h2", {}, T`Only in ${app}`), h("p", {}, series ? T("Thuisbios keeps the folder, the episodes you have and which seasons you follow. Nothing you have is downloaded again. From then on Thuisbios looks for new episodes, and Sonarr stops doing that for this series.") : T("Thuisbios keeps the folder, the file you have and the quality you want. Nothing you have is downloaded again. From then on Thuisbios looks for the film if it is missing, and Radarr stops doing that. A film that is only in the cinema waits for its digital or disc release, or the number of days you set when no date is known.")),
        h("p.dim", {}, T`Nothing is deleted, also not in ${app}. Keep ${app} running for what you leave there.`)),
      m.rows.ok && (rows.length ? h(".picking", {}, picker(rows, T("Choose all"), r => !r.busy, r => ({ stop: r.busy, lines: r.busy && h("span.small.bad", {}, T`${app} is downloading it. You can move it when that is done.`) }), [[T("Move to Thuisbios"), true, refs => go(refs, "over")]])) : h("p.dim", {}, T`Nothing is only in ${app}.`))],
    m.moved.length > 0 && h("section", {}, h(".row.apart", {}, h("h2", {}, T`Moved from ${app}`), m.moved.length > 1 && h("button", { onclick: () => giveBack(m.moved.map(x => x.ref)) }, T("Move all back"))),
      h("ul.list", {}, m.moved.map(x => h("li", {}, h("span.grow", {}, x.title), h("button", { onclick: () => giveBack([x.ref]) }, T("Move back"))))))];
}

// The parts that the pages about series and films share
const WISH = { quality: [T("Best picture"), T("The highest quality that the profile allows")], both: [T("Dutch and English subtitles"), T("Both in one release")], dutch: [T("Dutch subtitles"), T("As far as the indexer or the name tells")],
  other: [T("Not only other languages"), T("Avoids releases with only Danish subtitles, for example")], season: [T("Season in one piece"), T("What is above this can be a reason to take separate episodes")],
  english: [T("English subtitles"), T("As far as the indexer or the name tells")] };
function ranking(path, s) {
  const wishes = h("ol.list.order"), reset = h("button", { onclick: () => reorder(s.standard_order) }, T("Standard order"));
  const reorder = async (order, at) => {
    try { await api("PUT", path, { order }); s.order = order; draw(); toast(T("Order saved.")); if (at) { const li = wishes.children[order.indexOf(at[0])]; (li.querySelector(`[data-by="${at[1]}"]:not(:disabled)`) ?? li.querySelector("button:not(:disabled)")).focus(); } }
    catch (x) { lost(x); }
  };
  const about = k => k === "quality" && !s.bluray_first ? T("The highest resolution that the profile allows") : WISH[k][1];
  const draw = () => {
    reset.disabled = s.order.join() === s.standard_order.join();
    wishes.replaceChildren(...s.order.map((k, i) => {
      const move = (by, sign, label) => h("button", { "data-by": by, "aria-label": label, title: label, disabled: !s.order[i + by], onclick: () => { const o = [...s.order]; [o[i], o[i + by]] = [o[i + by], o[i]]; reorder(o, [k, by]); } }, sign);
      return h("li", {}, h("span.num.dim", {}, i + 1), h(".grow", {}, h("strong", {}, WISH[k][0]), h("p.dim.small", {}, about(k))), move(-1, "↑", T`Move ${WISH[k][0]} up`), move(1, "↓", T`Move ${WISH[k][0]} down`));
    }));
  };
  draw();
  const source = h("select", { onchange: async e => {
    try { await api("PUT", path, { bluray_first: e.target.value === "bluray" }); s.bluray_first = e.target.value === "bluray"; draw(); toast(T("Choice saved.")); }
    catch (x) { e.target.value = s.bluray_first ? "bluray" : "subtitles"; lost(x); }
  } }, [["subtitles", T("Subtitles decide first (standard)")], ["bluray", T("Bluray goes first, also without subtitles")]].map(([k, v]) => h("option", { value: k, selected: (k === "bluray") === s.bluray_first }, v)));
  const picture = [h("h3.part.picture", {}, T("Picture quality")),
    h("p.dim.small", {}, T("It is two things. The resolution (720p, 1080p, 4K) says how sharp the picture is, and the source what it was made from. A Bluray usually has a little more detail than WEB, the copy from a streaming service, but at the same resolution that is hard to see, and a WEB copy often brings the service's subtitles with it. So by itself subtitles decide first, and Bluray or WEB only when the subtitles are equal. A recording from TV counts as lower than both.")),
    h(".row.filters", {}, h("label", {}, T("Bluray or WEB of the same resolution"), source))];
  return { wishes, reset, picture };
}
const happened = log => h("section", {}, h("h2", {}, T("What happened")), log.length ? h("ul.list", {}, log.map(x => h("li", {}, h(".grow", {}, h("strong", {}, [x.series, S(x.what)].filter(Boolean).join(": ")), x.tries ? h("details.small", {}, h("summary", {}, T("Show each try")), x.tries.map(t => h("p.dim.small", {}, S(t)))) : h("p.dim.small", {}, S(x.detail))), h("span.dim.small.num", {}, date(x.created * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))))) : h("p.dim", {}, T("Nothing yet.")));
const stuck = (path, list) => list.length > 0 && h("section", {}, h("h2", {}, T("Downloaded, but not filed yet")), h("p.dim", {}, T("Thuisbios tries again every half hour.")), h("ul.list", {}, list.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small", {}, x.release), h("p.small.bad", {}, S(x.problem))),
        h(".row", {}, h("button", { onclick: act(async () => { await api("POST", `${path}/stuck/${x.id}`); show(); }) }, T("Try again")), h("button", { onclick: act(async () => { await api("POST", `queue/${path === "films" ? "film" : "series"}/${x.id}/drop`, { retry: true }); show(); }, T("Looking for another one.")) }, T("Find another")))))));
const back = () => h("a.back", { href: "#settings" }, T("Settings"));
const heading = part => [back(), h("h1", {}, SETTINGS[part][0])];
const parts = {
  async bin() {
    const box = h("div");
    // filled again in place, so that you stay where you are in a long list
    const fill = async () => {
      const { rows } = await api("GET", "bin"), total = size(rows.reduce((n, x) => n + x.size, 0));
      const wipe = (list, title, text, label) => sure(title, text, label, async () => {
        let deleted = 0;
        try { for (const kind of new Set(list.map(x => x.kind))) deleted += (await api("POST", "bin/delete", { kind, paths: list.filter(x => x.kind === kind).map(x => x.path) })).deleted; return T`${one(deleted, "file")} deleted.`; } finally { await fill().catch(lost); }
      });
      box.replaceChildren(h("div", {}, h(".row.apart", {}, h("h1", {}, SETTINGS.bin[0]), rows.length > 0 && h("button.danger", { onclick: () =>
        wipe(rows, T("Empty the bin?"), T`This deletes ${one(rows.length, "file")} (${total}) for good. This can't be undone.`, T("Empty bin")) }, T("Empty bin"))),
        h("section", {}, h("p.dim", {}, T("Files that were replaced or removed. Series stay here for 30 days and films for 7, and are then deleted by themselves. What Radarr or Sonarr removes is not in here.")),
          rows.length ? [h("p.num", {}, T`${one(rows.length, "file")}, ${total}`), h("ul.list", {}, rows.map(x => {
            const name = x.path.split("/").pop();
            return h("li", {}, h(".grow", {}, h("strong.name", {}, name), h("p.dim.small.num", {}, [KIND[x.kind], size(x.size), x.subtitles > 0 && T`with ${one(x.subtitles, "subtitle")}`].filter(Boolean).join(", ")),
                h("p.dim.small.num", {}, x.clears ? T`Will be deleted on ${date(x.until * 1000)}` : T`In the bin since ${date(x.since * 1000)}`)),
              h("button.danger", { "aria-label": T`Delete ${name}`, onclick: () => wipe([x], T("Delete this file?"), T`${name} is deleted for good. This can't be undone.`, T("Delete")) }, T("Delete")));
          }))] : h("p", {}, T("The bin is empty.")))));
    };
    await fill();
    return [back(), box];
  },
  async apps() {
    const [list, scores] = await Promise.all([api("GET", "connections"), api("GET", "scores")]);
    return [heading("apps"), h("section", {}, h("p.dim", {}, T("In Sonarr, Radarr, Prowlarr and Bazarr the API key is under Settings, General.")), await Promise.all(list.map(connection))), scoresKey(scores)];
  },
  async players() {
    const list = await api("GET", "players");
    return [heading("players"), h("section", {}, h("p.dim", {}, T("When Thuisbios has filed something, it asks your player to look at its folders. This works for what Thuisbios does itself.")), h("p.dim", {}, T("Thuisbios also reads from it who watched what, or ticked it as watched.")), list.map(playerForm))];
  },
  async subtitles() {
    const s = await api("GET", "subtitles"), any = s.sites.some(x => x.on && x.id !== "release");
    const box = (kind, text) => h("label.tick", {}, h("input", { type: "checkbox", checked: s.automatic[kind], disabled: !any && !s.automatic[kind], onchange: async e => {
      try { await api("PUT", "subtitles/automatic/" + kind, { on: e.target.checked }); toast(e.target.checked ? T("New downloads get subtitles from now on.") : T("Thuisbios no longer looks by itself.")); } catch (x) { lost(x); e.target.checked = !e.target.checked; } } }), text);
    return [heading("subtitles"),
      h("section", {}, h("h2", {}, T("Look by itself")), h("p.dim", {}, T("After each new download, Thuisbios checks which subtitles there are, and finds the Dutch and English ones that are missing. English comes first, because it helps to time the Dutch. For what you already have there is a button on the Subtitles page.")),
        box("film", T("For new films")), box("series", T("For new episodes")), !any && h("p.dim.small", {}, T("Connect a site below first."))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T("Searches")), h("button", { onclick: () => location.hash = "subtitles" }, T("Open"))), h("p.dim", {}, T("What is being searched, what is planned and what happened is on the Subtitles page."))),
      h("section", {}, h("h2", {}, T("Subtitle sites")), h("p.dim", {}, T("Thuisbios asks them in this order, and only goes on when the first has nothing that fits. When one has reached its limit for the day, it uses the next one and lets the rest wait in line.")), s.sites.map((x, i) => (x.id === "release" ? otherRelease : subtitleSite)(x, i > 0 && s.sites, s))),
      s.changed.length > 0 && h("section", {}, h("h2", {}, T("Corrected with the speech")), h("p.dim", {}, T("Subtitle files that you had and that were clearly off. The old one can be put back for 30 days.")), h("ul.list", {}, s.changed.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.label), h("p.small.file", {}, x.file.split("/").pop()),
        h("p.dim.small.num", {}, T`Moved up to ${x.moved.toFixed(1)} seconds.`, " ", date(x.created * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))), h("button", { onclick: act(async () => { await api("DELETE", "subtitles/changed/" + x.id); show(); }, T("Put back.")) }, T("Put back")))))),
      s.bad.length > 0 && h("section", {}, h("h2", {}, T("Bad subtitles")), h("ul.list", {}, s.bad.map(x => h("li", {}, h(".grow", {}, h("strong", {}, `${x.label}, ${x.language ? LANGUAGE.of(x.language) : T("unknown language")}`), h("p.small", {}, REASON[x.reason]),
        h("p.dim.small.file", {}, x.built_in ? T("Built into the video") : [x.site || T("Not found by Thuisbios"), x.name || x.file.split("/").pop()].join(": ")), h("p.dim.small.file", {}, T`Video: ${x.release}`), h("p.small.file", {}, x.instead ? T`Replaced by ${x.instead}` : x.result ? S(x.result) : T("Nothing in its place yet.")),
        h("p.dim.small.num", {}, date(x.created * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))), h("button", { onclick: act(async () => { await api("DELETE", "subtitles/bad/" + x.id); show(); }, T("Counts again.")) }, x.built_in ? T("Not bad after all") : T("Put back"))))))];
  },
  async torrents() {
    const s = await api("GET", "torrents/settings"), l = s.limits;
    const n = (value, o) => h("input", { type: "number", min: 0, step: "any", required: true, value, ...o }), whole = { min: 1, step: 1 };
    const save = (path, body) => async e => { e.preventDefault(); try { await api("PUT", path, body()); toast(T("Limits saved.")); } catch (x) { lost(x); } };
    const form = (submit, rows) => h("form.stack.limits", { onsubmit: submit }, rows.map(([text, input]) => h("label", {}, text, input)), h(".row", {}, h("button", {}, T("Save limits"))));
    const down = n(l?.down_kb / 1024), up = n(l?.up_kb / 1024), ratio = n(l?.ratio, { max: 1000 }), active = n(l?.active, { ...whole, max: 100 }), sharing = n(l?.sharing, { ...whole, max: 200 });
    const slow = s.slow, on = h("input", { type: "checkbox", checked: slow.on }), start = h("input", { type: "time", required: true, value: slow.start }), end = h("input", { type: "time", required: true, value: slow.end });
    const slowDown = n(slow.down_kb / 1024), slowUp = n(slow.up_kb / 1024), own = n(s.own_days, { step: 1, max: 3650 });
    const hours = n(s.stalled, { ...whole, max: 720 }), days = n(s.share_days, { ...whole, max: 365 });
    return [heading("torrents"),
      h("section", {}, h("h2", {}, T("Speed and sharing")), h("p.dim", {}, T("For all torrents, also the ones you add yourself.")),
        l ? form(save("torrents/settings", () => ({ down_kb: Math.round(down.value * 1024), up_kb: Math.round(up.value * 1024), ratio: +ratio.value, active: +active.value, sharing: +sharing.value })),
          [[T("Download speed in MB/s (0 means no limit)"), down], [T("Upload speed in MB/s (0 means no limit)"), up], [T("Stop sharing at this ratio (0 means keep sharing)"), ratio], [T("Downloads at the same time"), active], [T("Torrents that share at the same time"), sharing]])
          : h("p.note", {}, T("You can only see and change these while the VPN is connected.")),
        l && h("p.dim.small.under", {}, T("The rest waits in line to share. A torrent that nobody is downloading from doesn't count, because it doesn't use your disk."))),
      h("section", {}, h("h2", {}, T("Slower at set times")), h("p.dim", {}, T("Every day between these times, torrents go no faster than this. The end can be after midnight. Outside these times your normal limits count. NZB downloads don't change.")),
        s.slow_now && h("p.small.good", {}, T`On now, until ${slow.end}.`),
        h("form.stack.limits", { onsubmit: save("torrents/slow", () => ({ on: on.checked, start: start.value, end: end.value, down_kb: Math.round(slowDown.value * 1024), up_kb: Math.round(slowUp.value * 1024) })) },
          h("label.tick", {}, on, T("Slower at set times")), h(".row.times", {}, h("label.grow", {}, T("From"), start), h("label.grow", {}, T("Until"), end)), h("p.dim.small", {}, T`It is ${s.clock} on your server now.`),
          h("label", {}, T("Download speed in MB/s (0 means your normal limit)"), slowDown), h("label", {}, T("Upload speed in MB/s (0 means your normal limit)"), slowUp), h(".row", {}, h("button", {}, T("Save limits"))))),
      h("section", {}, h("h2", {}, T("Cleaning up torrents")), h("p.dim", {}, T("For torrents that Thuisbios chose itself: series, films and releases it only takes the subtitles from. If nothing comes in for this many hours, it deletes the torrent and looks for another one. A finished torrent is shared until it reaches your ratio, or for at most this many days. Then its files are deleted. Your library keeps its own copy.")),
        form(save("torrents/cleaning", () => ({ stalled: +hours.value, share_days: +days.value })), [[T("Hours without progress"), hours], [T("Days to share at most"), days]])),
      h("section", {}, h("h2", {}, T("Torrents you added yourself")), h("p.dim", {}, T("This many days after the download was complete, Thuisbios stops sharing it and takes it off the list. The files always stay, and you delete those yourself. This also counts for torrents that are in the list now.")),
        form(save("torrents/own", () => ({ days: +own.value })), [[T("Days on the list (0 means until you remove them)"), own]]),
        s.let_go.length > 0 && h("details", {}, h("summary", {}, T("Taken off the list, files are still there")), h("ul.list", {}, s.let_go.map(x => h("li", {}, h(".grow", {}, h("strong.name", {}, x.name), h("p.dim.small.num", {}, [date(x.at * 1000), size(x.size), x.kept ? T("in your folder for manual downloads") : T`in ${S("Manual downloads")}`].join(", ")))))))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T("VPN")), h("button", { onclick: () => location.hash = "torrents" }, T("Open"))), h("p.dim", {}, T("You see and change the VPN on the Torrents page.")))];
  },
  async statistics() {
    const box = h("div.stats");
    const pick = h("select", { onchange: () => { range = { preset: pick.value, first: from.value, last: until.value }; fill().catch(lost); } }, Object.entries(RANGE).map(([k, v]) => h("option", { value: k }, v)));
    const own = () => { if (!from.value || !until.value) return; if (from.value > until.value) [from.value, until.value] = [until.value, from.value]; range = { preset: "own", first: from.value, last: until.value }; fill().catch(lost); };
    const from = h("input", { type: "date", required: true, onchange: own }), until = h("input", { type: "date", required: true, onchange: own });
    let asked = 0;
    const fill = async () => {
      const mine = ++asked, days = { week: 7, month: 30, year: 365 }[range.preset], back = n => { const d = new Date(); d.setDate(d.getDate() - n); return [d.getFullYear(), d.getMonth() + 1, d.getDate()].map(x => String(x).padStart(2, "0")).join("-"); };
      const q = new URLSearchParams(days ? { first: back(days - 1), last: back(0) } : range.preset === "own" ? { first: range.first, last: range.last } : {});
      box.classList.add("old");
      try {
        const s = await api("GET", "statistics?" + q);
        if (mine !== asked) return;
        pick.value = range.preset; from.value = s.first; until.value = s.last;
        box.replaceChildren(...[statistics(s)].flat(9).filter(Boolean));
      } finally { if (mine === asked) box.classList.remove("old"); }
    };
    await fill();
    return [heading("statistics"), h(".row.filters.range", {}, h("label", {}, T("Period"), pick), h("label", {}, T("From"), from), h("label", {}, T("Until"), until)), box];
  },
  async usenet() {
    const [news, idx] = await Promise.all([api("GET", "nzb/servers"), api("GET", "indexers")]);
    const geek = idx.rows.find(x => x.host === "api.nzbgeek.info");
    return [back(), h(".row.apart", {}, h("h1", {}, SETTINGS.usenet[0]), h("button", { onclick: () => editServer() }, T("Add provider"))),
      h("section", {}, h("p.dim", {}, T("The first provider does the work. Others fill in what it doesn't have. Always over SSL.")),
        h("ul.list", {}, news.map((x, i) => h("li", {}, h(".grow", {}, h("strong", {}, x.host), h("p.dim.small", {}, T`SSL port ${x.port}, ${one(x.connections, "connection")}`)), h("button", { onclick: () => editServer(x, i) }, T("Edit")),
            h("button.danger", { onclick: () => sure(T`Remove ${x.host}?`, T("Downloads that still need it will wait or fail."), T("Remove"), async () => { await api("DELETE", "nzb/servers/" + i); show(); }) }, T("Remove")))),
          h("li", {}, h(".grow", {}, h("strong", {}, "NZBGeek"), h("p.dim.small", {}, T("Searches for NZB files. Needs your API key."))), h("span", { class: geek ? "good" : "dim" }, geek ? T("Connected") : T("Not connected")), h("button", { onclick: () => editIndexer("usenet", { geek: true, id: geek?.id }) }, geek ? T("Change key") : T("Add key")))))];
  },
  async connection() {
    const [f, home, week] = await Promise.all([api("GET", "friends"), api("GET", "home"), api("GET", "week")]);
    const url = h("input", { value: f.url, placeholder: "https://request.example.com" });
    return [heading("connection"),
      h("section", {}, h("h2", {}, T("Friends app")), h("p.dim", {}, T("The address your friends use. It goes into invitation links.")),
        h("form.row", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/address", { url: url.value }); toast(T("Address saved.")); show(); } catch (x) { lost(x); } } }, h("label.grow", {}, T("Address"), url), h("button", {}, T("Save address")))),
      weekLink(week),
      homeName(home),
      h("section", {}, h(".row.apart", {}, h("h2", {}, T("VPN")), h("button", { onclick: () => location.hash = "torrents" }, T("Open"))), h("p.dim", {}, T("You see and change the VPN on the Torrents page.")))];
  },
  async android() {
    return [heading("android"), adminPart(await api("GET", "friends"))];
  },
  log: () => [heading("log"), logBox(), h("section", {}, h("h2", {}, T("Timing of subtitles")), h("p.dim", {}, T("How the last 20 subtitles were aligned, line by line. Send this when the timing of one is off.")), timingReport())],
  account: () => [heading("account"),
    h("section.stack", {}, h("label", {}, T("Language"), chooser(me, T("Same as this device"), lost)), h("p.dim.small", {}, T("Everyone chooses their own. Texts from Sonarr, Radarr and other apps stay in English.")), h(".row", {}, h("button", { onclick: changePassword }, T("Change password")), h("button", { onclick: async () => { await leave(); } }, T`Log out (${me.user})`)))],
};

let sources, browser = {};
// The history: a heading for each day, and per download when, what and with what
const sought = { kind: "", q: "" };
function downloaded(rows) {
  const days = [], time = t => new Date(t * 1000).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" });
  for (const x of rows) {
    const day = date(x.at * 1000, { weekday: "long", day: "numeric", month: "long", year: "numeric" });
    if (days.at(-1)?.[0] !== day) days.push([day, []]);
    days.at(-1)[1].push(x);
  }
  const ended = x => {
    if (x.state === "started") return x.subtitles ? T("Only for its subtitles") : null;
    const when = date(x.ended * 1000) === date(x.at * 1000) ? time(x.ended) : moment(x.ended);
    return x.state === "done" ? (x.ended - x.at >= 60 ? T`In your library at ${when}` : T("In your library")) : T`Failed: ${S(x.why) || T("No reason given.")}`;
  };
  return days.map(([day, list]) => [h("h2.day", {}, day), h("ul.list", {}, list.map(x => h("li", {}, h(".grow", {},
    h("strong", {}, x.title || x.release, x.n > 1 && h("span.dim.small", {}, " " + one(x.n, "episode"))),
    x.release && x.release !== x.title && h("p.small.file", {}, x.release),
    h("p.dim.small", {}, [NZB[x.protocol], x.source, x.size && size(x.size), x.app !== "Thuisbios" && T`via ${x.app}`].filter(Boolean).join(", ")),
    ended(x) && h("p.small", { class: x.state === "failed" ? "bad" : "dim" }, ended(x)),
    x.explained && h("p.small", {}, h("button.plain.others", { onclick: () => whyTaken(x) }, T("Why this one?")))),
  h("span.dim.small.num", {}, time(x.at)))))]);
}

// Why a release was taken: what else there was at that moment, and what was known about its subtitles
const AHEAD = { edition: T("the edition you chose"), quality: T("picture quality"), source: T("Bluray or WEB"), multi: T("no MULTi in its name"), repair: T("a repaired version"), both: T("Dutch and English subtitles"), dutch: T("Dutch subtitles"), other: T("subtitles in only other languages"),
  english: T("English subtitles"), size: T("file size"), usenet: T("NZB goes before torrent"), shared: T("fewer people share it"), newer: T("it is older"),
  whole: T("it isn't a whole season"), fewer: T("it holds more episodes"), first: T("it starts at a later episode"), pack: T("its subtitles don't beat those of the whole season") };
const ORDERED = { quality: T("picture quality"), both: T("Dutch and English together"), dutch: T("Dutch subtitles"), other: T("not only other languages"), english: T("English subtitles"), season: T("season in one piece"), source: T("Bluray or WEB") };
const SEASON = { whole: T("No separate episode fitted your order better, so the season was taken in one piece."), rest: T("The season in one piece, for the episodes that didn't get a release of their own with better subtitles."),
  back: T("The release of its own didn't work out, so the season in one piece was used.") };
function episodesOf(list) {
  const seasons = [...new Set(list.map(e => e[0]))];
  return seasons.map(s => { const n = list.filter(e => e[0] === s).map(e => e[1]); return `${T`Season ${s}`}, ${n.length === 1 ? T`Episode ${n[0]}` : T`Episodes ${n.join(", ")}`}`; }).join(". ");
}
const STARTED = { itself: T("Found by a search that Thuisbios did by itself."), asked: T("Found by a search that you started."), news: T("Found among the newest uploads.") };
const subsOf = s => expected(s).text || T("Nothing known about subtitles");
const releaseLine = (r, extra) => h("li", {}, h(".grow", {}, h("strong.small.file", {}, r.title), h("p.dim.small", {}, [NZB[r.protocol], r.quality, r.size && size(r.size), r.source].filter(Boolean).join(", ")),
  h("p.small", { class: expected(r.subs).look }, subsOf(r.subs)), extra));
function cameWith(c) {
  const names = list => list.map(x => LANGUAGE.of(x)).join(", ");
  const all = [c.text.length > 0 && names(c.text), c.some?.length > 0 && T`only with some episodes: ${names(c.some)}`, c.pictures.length > 0 && T`as pictures only: ${names(c.pictures)}`, c.unnamed && T("one without a language")].filter(Boolean);
  if (c.unread) all.push(T("what is inside the video couldn't be read"));
  return T`Came with the download: ${all.join("; ") || T("no subtitles")}.`;
}
function verdict(p) {
  if (p.verdict === "hand") return T("You chose this one yourself.");
  if (p.verdict === "unknown") return T("Nothing was known about its subtitles beforehand, so what came with it is luck.");
  if (p.verdict === "fresh") return T("It came by with Dutch and English subtitles expected, so nothing else was looked up.");
  if (p.verdict === "only") return T("It was the only suitable release, so there was nothing to choose between.");
  if (p.verdict === "same") return T("Your subtitle preference made no difference: the same release would have been taken without it.");
  return T("Your subtitle preference made the difference.");
}
function explanation(d) {
  const p = d.pick;
  if (!p) return [h("p", {}, T`${d.app} chose this one, not Thuisbios. Your subtitle preference had no part in it, so any subtitles you got are luck.`),
    h("p.small.dim", {}, expected(d.subs).text || T("The name says nothing about subtitles."))];
  const without = i => p.season === "apart" ? T`Without it, this episode would have come with the whole season: ${i.title}. ${subsOf(i.subs)}.` : T`Without it, this one would have been taken: ${i.title}. ${subsOf(i.subs)}.`;
  return [p.episodes && h("p.small.dim", {}, episodesOf(p.episodes)),
    h("p", {}, h("strong", {}, verdict(p))),
    p.instead && h("p.small", {}, without(p.instead)),
    SEASON[p.season] && h("p.small", {}, SEASON[p.season]),
    p.came && h("p", {}, cameWith(p.came)),
    h("p.small.dim", {}, [p.how !== "hand" && STARTED[p.how], p.earlier && T`Taken from the releases found on ${moment(p.earlier)}.`].filter(Boolean).join(" ")),
    h("h3", {}, T("Expected subtitles")), h("p.small", { class: expected(p.picked.subs).look }, subsOf(p.picked.subs)), p.picked.why.map(w => h("p.small.bad", {}, S(w))),
    p.verdict !== "hand" && [
      h("h3", {}, T("Other suitable releases")), p.others.length ? h("ul.list", {}, p.others.map(r => releaseLine(r, h("p.small.dim", {}, r.behind === "failed" ? T("Ranked higher, but couldn't be started.") : r.behind ? T`Lost on: ${AHEAD[r.behind]}.` : T("Equal to the chosen one, which came first."))))) : h("p.dim.small", {}, T("There were none.")),
      p.refused.length > 0 && h("details", {}, h("summary", {}, T("Releases that weren't suitable")), h("ul.list", {}, p.refused.map(r => releaseLine(r, r.why.map(w => h("p.small.bad", {}, S(w))))))),
      h("p.small.dim", {}, T`${one(p.found, "release")} found, ${p.suitable} suitable. Of the suitable ones, something was known about the subtitles of ${p.told}.`),
      h("p.small.dim", {}, T`Your order at that time: ${p.order.map(k => ORDERED[k]).join(", ")}.`),
      errors(p.errors || [])]];
}
async function whyTaken(x) {
  const box = h(".stack", {}, h("p.dim", { role: "status" }, T("Loading")));
  const d = modal(h(".stack", {}, h("h2", {}, T("Why this one?")), h("p.small.file", {}, x.release), box, h(".row", {}, h("button", { onclick: () => d.close() }, T("Close")))));
  try { box.replaceChildren(...explanation(await api("GET", `history/${x.id}/why`)).flat(Infinity).filter(Boolean)); }
  catch (e) { box.replaceChildren(h("p.note", {}, e.message)); }
}

// The statistics page. Each chart has one thing in it, so its heading says what the colour is
const RANGE = { week: T("Last 7 days"), month: T("Last 30 days"), year: T("Last 12 months"), all: T("Everything"), own: T("Own dates") };
let range = { preset: "month" };
const onDay = (d, o) => date(d + "T12:00:00", o);
const span = (c, unit) => unit === "month" ? onDay(c.from, { month: "long", year: "numeric" }) : unit === "year" ? c.from.slice(0, 4) : c.from === c.until ? onDay(c.from) : `${onDay(c.from, { day: "numeric", month: "short" })} – ${onDay(c.until)}`;
function chart(name, columns, key, unit) {
  const most = Math.max(...columns.map(c => c[key]));
  if (!most) return h("p.dim.small.none", {}, T("Nothing in this period."));
  const tip = h("div.tip", { hidden: true }), bars = columns.map(c => h("span.col", {}, h("i", {}))), plot = h("div.plot", { tabIndex: 0, role: "group", "aria-label": T`${name}: chart. Use the arrow keys for each value.` }, bars, tip);
  bars.forEach((b, i) => { b.firstChild.style.height = columns[i][key] ? `max(2px, ${100 * columns[i][key] / most}%)` : 0; });
  const said = h("span.unseen", { role: "status" });
  let at = -1;
  const point = (i, aloud) => {
    bars[at]?.classList.remove("at"); at = i; tip.hidden = i < 0;
    if (i < 0) return;
    bars[i].classList.add("at");
    tip.replaceChildren(h("strong", {}, columns[i][key].toLocaleString(locale)), " ", h("span", {}, span(columns[i], unit)));
    if (aloud) said.textContent = tip.textContent;
    const middle = bars[i].offsetLeft + bars[i].offsetWidth / 2;
    tip.style.left = Math.max(0, Math.min(plot.clientWidth - tip.offsetWidth, middle - tip.offsetWidth / 2)) + "px";
  };
  const find = e => { const r = plot.getBoundingClientRect(); point(Math.max(0, Math.min(bars.length - 1, Math.floor((e.clientX - r.left) / r.width * bars.length)))); };
  plot.addEventListener("pointermove", find); plot.addEventListener("pointerdown", find);
  plot.addEventListener("pointerleave", e => { if (e.pointerType === "mouse") point(-1); });
  plot.addEventListener("blur", () => point(-1));
  plot.addEventListener("keydown", e => { const to = { ArrowLeft: Math.max(0, at - 1), ArrowRight: Math.min(bars.length - 1, at + 1), Home: 0, End: bars.length - 1 }[e.key]; if (to != null) { e.preventDefault(); point(to, true); } });
  const end = c => unit === "year" ? c.from.slice(0, 4) : onDay(c.from, unit === "month" ? { month: "short", year: "numeric" } : { day: "numeric", month: "short" });
  return h("div.chart", { class: key }, h("div.top-line.small.dim.num", {}, most.toLocaleString(locale)), plot, h("div.ends.small.dim.num", {}, h("span", {}, end(columns[0])), columns.length > 1 && h("span", {}, end(columns.at(-1)))), said);
}
function statistics(s) {
  const t = s.total, count = n => n.toLocaleString(locale), site = id => ({ opensubtitles: "OpenSubtitles", subdl: "SubDL", release: T("Another release") })[id] ?? id;
  const panel = (name, key, about) => h("section.panel", {}, h("h2", {}, name), h("p.figure", {}, count(t[key])), h("p.dim.small", {}, about || "\u00a0"), chart(name, s.columns, key, s.unit));
  const most = Math.max(1, ...s.indexers.map(x => x.grab)), day = { day: "numeric", month: "long", year: "numeric" };
  return [s.problems.map(p => h("p.note", {}, S(p))),
    s.reading && h("p.dim.small", {}, T("The history of Sonarr or Radarr is still being read. Open this page again in a minute.")),
    h("div.panels", {}, panel(T("Films downloaded"), "film"), panel(T("Episodes downloaded"), "series", t.shows > 0 && T`of ${one(t.shows, "different series", "different series")}`),
      panel(T("Subtitles added"), "subtitle", s.sites.length > 0 && s.sites.map(x => `${site(x.id)} ${count(x.n)}`).join(", ")), panel(T("Failed downloads"), "failed", t.grab > 0 && T`of ${one(t.grab, "started download")}`)),
    h("p.num.total", {}, T`Together ${size(t.size)} of films and episodes.`),
    s.columns.length > 1 && h("details", {}, h("summary", {}, T("Numbers in a table")), h("div.wide", {}, h("table", {}, h("thead", {}, h("tr", {}, [T("Period"), T("Films"), T("Episodes"), T("Subtitles"), T("Failed")].map(x => h("th", {}, x)))),
      h("tbody", {}, s.columns.toReversed().map(c => h("tr", {}, h("th", {}, span(c, s.unit)), ["film", "series", "subtitle", "failed"].map(k => h("td", {}, count(c[k]))))))))),
    h("section", {}, h("h2", {}, T("Downloads per indexer")), h("p.dim", {}, T("How many downloads were started from each indexer, and how many of those failed. A whole season is one download. What you picked yourself under Indexers counts too.")),
      s.indexers.length ? h("ul.list.sources", {}, s.indexers.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.name || T("Unknown indexer")), x.protocol && h("span.dim.small", {}, " " + NZB[x.protocol]), h(".bar", { "aria-hidden": "true" }, h("i", { width: 100 * x.grab / most + "%" }))),
        h("span.num.amount", {}, h("strong", {}, count(x.grab)), h("span.small", { class: x.failed ? "bad" : "dim" }, x.failed ? T`${x.failed} failed` : T("none failed")))))) : h("p.dim", {}, T("Nothing in this period."))),
    s.failed.length > 0 && h("section", {}, h("h2", {}, T("Latest failed downloads")), h("ul.list", {}, s.failed.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title || x.release), h("p.small.file", {}, x.release), h("p.small.bad", {}, S(x.why) || T("No reason given.")), h("p.dim.small", {}, [x.source, x.app].filter(Boolean).join(", "))), h("span.dim.small.num", {}, moment(x.at)))))),
    h("section", {}, h("h2", {}, T("From when this counts")), s.since.length ? h("ul.list", {}, s.since.map(x => h("li", {}, h("strong.grow", {}, x.app), h("span.num", {}, T`from ${date(x.at * 1000, day)}`)))) : h("p.dim", {}, T("Nothing yet.")),
      h("p.dim.small.under", {}, T("Before this page was there, Thuisbios didn't keep everything, so its first days can be incomplete. Of titles that were removed from Sonarr or Radarr earlier, the history is gone there as well. A better version of something you had counts again.")))];
}
const GEEK = "https://api.nzbgeek.info/api";
const VPN = { on: T("Connected"), connecting: T("Connecting"), waiting: T("Not connected, trying again"), off: T("Turned off"), unavailable: T("Not available") };
function vpnBox(v) {
  const s = v.setup, flip = on => act(async () => { await api("POST", "vpn", { on }); show(); });
  const same = v.address && v.address === v.own;
  return h(".vpn", { class: v.state }, h(".row.apart", {}, h("div", {}, h("h2", {}, s.provider ? VPN[v.state] : T("Set up your VPN first")),
      h("p", {}, v.state === "on" ? T("Torrents only go through the VPN.") : v.state === "unavailable" ? S(v.message) : s.provider ? T("The torrent client is off and stays off until the VPN works.") : T("Without a working VPN the torrent client doesn't run."))),
    v.state !== "unavailable" && h(".row", {}, s.provider && (s.on ? h("button", { onclick: flip(false) }, T("Disconnect")) : h("button.main", { onclick: flip(true) }, T("Connect"))),
      h("button", { class: s.provider ? "" : "main", onclick: () => setupVpn(s) }, s.provider ? T("VPN settings") : T("Set up VPN")))),
    v.message && v.state === "waiting" && h("p.bad", {}, S(v.message)),
    v.state === "on" && h("dl.facts", {}, h("div", {}, h("dt", {}, T("Others see")), h("dd.num", { class: same ? "bad" : "" }, v.address ?? T("Checking"))), h("div", {}, h("dt", {}, T("Your own address")), h("dd.num", {}, v.own ?? T("Checking"))),
      h("div", {}, h("dt", {}, T("Open port")), h("dd.num", {}, v.port ?? (v.port_error ? T("None") : T("None yet"))))),
    same && h("p.bad", {}, T("Both addresses are the same. Check that your VPN provider really changes your address.")),
    v.port_error && h("p.small", {}, T`${S(v.port_error)} Downloading works without an open port, but may be slower.`));
}
function indexer(x) {
  const change = body => act(async () => { await api("PATCH", "indexers/" + x.id, body); sources = null; browser = {}; show(); });
  const how = !x.direct ? T("Through Prowlarr for now, with Prowlarr's own connection") : x.home ? T`${x.host}, on your own network` : x.vpn ? T`${x.host}, through the VPN` : T`${x.host}, your normal connection`;
  return h("li", {}, h(".grow", {}, h("strong", {}, x.name), h("p.dim.small", {}, how)), h("span", { class: x.on ? "good" : "dim" }, x.on ? T("On") : T("Off")),
    h(".row", {}, x.direct && !x.home && h("button", { onclick: change({ vpn: !x.vpn }) }, x.vpn ? T("Don't use VPN") : T("Use VPN")),
      !x.direct && x.protocol === "torrent" && !x.suggest && h("button", { onclick: () => siteList([]) }, T("Find in the list")),
      !x.direct && x.suggest && h("button", { onclick: () => editIndexer(x.protocol, x) }, T("Connect without Prowlarr")),
      h("button", { onclick: change({ on: !x.on }) }, x.on ? T("Turn off") : T("Turn on")),
      h("button.danger", { onclick: () => sure(T`Remove ${x.name}?`, x.kind === "site" ? T("You can add it again from the list.") : x.direct ? T("You need its address and key to add it again.") : T("It stays in Prowlarr itself."), T("Remove"), async () => { await api("DELETE", "indexers/" + x.id); sources = null; browser = {}; show(); }) }, T("Remove"))));
}
function homeName(s) {
  const now = s.setup, label = now && s.providers.find(p => p.id === now.provider).label;
  return h("section", {}, h(".row.apart", {}, h("h2", {}, T("Internet address of your home")), h(".row", {}, h("button", { onclick: () => editHome(s) }, now ? T("Edit") : T("Set up")),
      now && h("button.danger", { onclick: () => sure(T("Stop updating this address?"), T`${s.host} stays at ${label}, but no longer follows your home when your address changes.`, T("Stop"), async () => { await api("DELETE", "home"); show(); }) }, T("Remove")))),
    h("p.dim", {}, T("Your provider can change the address of your home. With a fixed name, everything that comes in from outside keeps working.")),
    now && h("ul.list", {}, h("li", {}, h(".grow", {}, h("strong", {}, s.host), h("p.dim.small", {}, s.ip ? T`Points to ${s.ip}. Checked ${date(s.checked * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}, and again every 5 minutes.` : T("Not checked yet since the last start.")), s.problem && h("p.small.bad", {}, S(s.problem))), h("span", { class: s.problem || !s.ip ? "dim" : "good" }, s.problem ? T("Trying again") : s.ip ? T("Up to date") : T("Waiting"))),
      s.friends && h("li", {}, h(".grow", {}, h("strong", {}, s.friends.host), h("p.dim.small", {}, s.friends.same ? T("The address of your friends app points here as well.") : T`The address of your friends app doesn't point here yet. Give it a CNAME record to ${s.host}. A change can take a few hours.`)), h("span", { class: s.friends.same ? "good" : "dim" }, s.friends.same ? T("Correct") : T("Not yet")))));
}
function editHome(s) {
  const now = s.setup, error = h("p.bad", { role: "alert" }), go = h("button.main", {}, T("Test and save")), rest = h(".stack"), which = h("select", {}, s.providers.map(p => h("option", { value: p.id, selected: p.id === now?.provider }, p.label))); let inputs;
  const draw = () => {
    const p = s.providers.find(x => x.id === which.value), mine = now?.provider === p.id;
    inputs = Object.fromEntries(p.fields.map(f => [f.id, h("input", { type: f.secret ? "password" : "text", autocomplete: "off", required: !(f.secret && mine), value: mine && !f.secret ? now.values[f.id] : "", placeholder: f.secret && mine ? T("Saved") : "" })]));
    rest.replaceChildren(h("p.dim.small", {}, S(p.help)), ...p.fields.map(f => h("label", {}, S(f.label) + (f.after ? T` (the part before ${f.after})` : ""), inputs[f.id])));
  };
  which.addEventListener("change", draw); draw();
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("PUT", "home", { provider: which.value, values: Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, i.value])) }); d.close(); toast(T("Address works and is saved.")); show(); }
    catch (x) { error.textContent = x.message; go.disabled = false; }
  } }, h("h2", {}, T("Internet address of your home")), h("label", {}, T("Provider"), which), rest, error, h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
function siteList(have) {
  const box = h("div", {}, h("p.dim", { role: "status" }, T("Getting the list"))), find = h("input", { type: "search", placeholder: T("Filter by name"), "aria-label": T("Filter by name") });
  const d = modal(h(".stack", {}, h(".row.apart", {}, h("h2", {}, T("Add a torrent site")), h("button", { onclick: () => d.close() }, T("Close"))), find, box, h("p.dim.small", {}, T("The list comes from the Prowlarr project, and Thuisbios renews it every day. Only public sites without a login."))));
  api("GET", "sites").then(all => {
    const names = have.filter(x => x.direct).map(x => x.name);
    const draw = () => { const q = find.value.toLowerCase(), rows = all.filter(x => (x.name + x.description).toLowerCase().includes(q));
      box.replaceChildren(rows.length ? h("ul.list", {}, rows.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.name), h("p.dim.small", {}, [x.language, x.description].filter(Boolean).join(", ")), x.guarded && h("p.small", {}, T("Often blocks programs, so it may not work."))),
        names.includes(x.name) ? h("span.good", {}, T("Added")) : h("button", { onclick: () => { d.close(); addSite(x); } }, T("Choose"))))) : h("p.dim", {}, T("No site with this name."))); };
    find.addEventListener("input", draw); draw();
  }).catch(e => box.replaceChildren(h("p.note", {}, e.message)));
}
function addSite(x) {
  const url = h("select", {}, x.links.map(l => h("option", { value: l }, l))), vpn = h("input", { type: "checkbox", checked: true }), error = h("p.bad", { role: "alert" }), go = h("button.main", {}, T("Test and save"));
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("POST", "sites", { site: x.id, url: url.value, vpn: vpn.checked }); d.close(); toast(T`${x.name} works and is saved.`); sources = null; browser = {}; show(); }
    catch (err) { error.textContent = err.message; go.disabled = false; }
  } }, h("h2", {}, x.name), h("p.dim", {}, x.description), h("label", {}, T("Address"), url), h("p.dim.small", {}, T("If one address doesn't work, another one may.")), h("label.tick", {}, vpn, T("Use the VPN for this site")), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
function editIndexer(protocol, x) {
  const name = h("input", { required: true, maxLength: 60, value: x?.geek ? "NZBGeek" : x?.name ?? "" }), url = h("input", { required: true, placeholder: "https://", value: x?.geek ? GEEK : x?.suggest ?? "", autocomplete: "off" }), key = h("input", { type: "password", autocomplete: "off" });
  const kind = h("select", {}, protocol === "usenet" ? h("option", { value: "newznab" }, "Newznab") : [h("option", { value: "torznab" }, T("Torznab: can search")), h("option", { value: "rss" }, T("RSS: a list of the latest"))]);
  const vpn = h("input", { type: "checkbox", checked: protocol !== "usenet" }), keyed = h("label", {}, T("API key"), key), error = h("p.bad", { role: "alert" }), go = h("button.main", {}, T("Test and save"));
  kind.addEventListener("change", () => keyed.hidden = kind.value === "rss");
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api(x?.id ? "PUT" : "POST", "indexers" + (x?.id ? "/" + x.id : ""), { name: name.value.trim(), kind: kind.value, url: url.value, api_key: key.value.trim(), vpn: vpn.checked }); d.close(); toast(T("Indexer works and is saved.")); sources = null; browser = {}; show(); }
    catch (err) { error.textContent = err.message; go.disabled = false; }
  } }, h("h2", {}, x?.geek ? T("Add NZBGeek") : x ? T`Connect ${x.name} without Prowlarr` : T("Add indexer")), x?.geek ? h("p.dim", {}, T("You find your API key on nzbgeek.info, in your account.")) : x && h("p.dim", {}, T("Prowlarr doesn't share API keys. You find yours on the indexer's own website, under your account.")),
    h("label", {}, T("Name"), name), h("label", {}, T("Type"), kind), h("label", {}, T("Address"), url), keyed, h("label.tick", {}, vpn, T("Use the VPN for this indexer")), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
async function setupVpn(s) {
  const kind = h("select", {}, [["pia", "Private Internet Access"], ["wireguard", T("Another provider (WireGuard file)")]].map(([v, l]) => h("option", { value: v, selected: v === s.provider }, l)));
  const user = h("input", { value: s.username, autocomplete: "off", placeholder: "p1234567" }), pass = h("input", { type: "password", autocomplete: "off", placeholder: s.provider === "pia" && s.saved ? T("Saved") : "" });
  const region = h("select", {}, h("option", { value: s.region }, T("Loading locations"))), file = h("textarea", { rows: 9, spellcheck: false, placeholder: s.provider === "wireguard" && s.saved ? T("Saved. Paste a new file to replace it.") : "[Interface]\nPrivateKey = …" });
  const port = h("input", { type: "number", min: 1024, max: 65535, value: s.keep_port ?? "", placeholder: T("None") });
  const pia = h(".stack", {}, h("label", {}, T("PIA username"), user), h("label", {}, T("PIA password"), pass), h("label", {}, T("Location"), region), h("p.dim.small", {}, T("Locations with an open port download and share faster."))),
    other = h(".stack", {}, h("label", {}, T("WireGuard file"), file), h("label", {}, T("Forwarded port, if your provider gave you one"), port));
  const pick = () => { pia.hidden = kind.value !== "pia"; other.hidden = !pia.hidden; };
  kind.addEventListener("change", pick); pick();
  const error = h("p.bad", { role: "alert" }), go = h("button.main", {}, T("Save and connect"));
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("PUT", "vpn", { provider: kind.value, username: user.value, password: pass.value, region: region.value, config: file.value, keep_port: +port.value || null }); d.close(); toast(T("VPN saved. Connecting now.")); show(); }
    catch (x) { error.textContent = x.message; go.disabled = false; }
  } }, h("h2", {}, T("VPN settings")), h("label", {}, T("Provider"), kind), pia, other, h("p.dim.small", {}, T("Kept on your server, like your API keys.")), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")), s.provider && h("button.danger", { type: "button", onclick: () => { d.close(); sure(T("Remove the VPN?"), T("The torrent client is switched off. Your torrents and files stay."), T("Remove"), async () => { await api("DELETE", "vpn"); show(); }); } }, T("Remove")))));
  try {
    const all = await api("GET", "vpn/regions"), want = s.region || "nl_amsterdam";
    region.replaceChildren(...all.map(r => h("option", { value: r.id, selected: r.id === want }, r.name + (r.ports ? T(", with open port") : ""))));
  } catch (e) { region.replaceChildren(h("option", { value: s.region }, s.region || T("Could not load the locations"))); if (kind.value === "pia") error.textContent = e.message; }
}
const toBin = list => sure(T`Move ${one(list.length, "extra file")} to the bin?`, T("They stay in the bin for 30 days, and are deleted after that. The files in use stay where they are."), T("Move to the bin"), async () => {
  const { moved } = await api("POST", "series/doubles", { paths: list.map(x => x.path) });
  show();
  return T`${one(moved, "file")} moved to the bin.`;
});
// everything is in: it seeds, waits for its turn to, or is finished with that. After an error only the size tells
const complete = t => ["seeding", "waiting to share", "done"].includes(t.state) || t.state === "error" && t.size > 0 && t.done >= t.size;
function torrent(t) {
  const part = t.size ? 100 * t.done / t.size : 0, item = a => act(async () => { await api("POST", `torrents/${t.hash}/${a}`); show(); });
  const stopped = ["paused", "done", "error"].includes(t.state), files = h("input", { type: "checkbox" });
  return h("li", {}, h(".grow", {}, h("strong", {}, t.name), h(".bar", { role: "progressbar", "aria-valuenow": Math.round(part), "aria-label": T("Progress") }, h("i", { width: part + "%", class: part >= 100 ? "go" : "" })),
      h("p.dim.small.num", {}, [T`${Math.floor(part)}% of ${size(t.size)}`, S(t.state), t.down > 0 && T`${size(t.down)}/s down`, t.up > 0 && T`${size(t.up)}/s up`, `${one(t.seeds, "seed")}, ${one(t.peers, "peer")}`, T`ratio ${t.ratio}`, t.moving ? T("moving to your folder for manual downloads") : t.kept ? T("in your folder for manual downloads") : t.folder && T`in ${S(t.folder)}`].filter(Boolean).join(", ")), t.error && h("p.small.bad", {}, S(t.error))),
    h(".row", {}, h("button", { onclick: item(stopped ? "resume" : "pause") }, stopped ? (t.state === "done" ? T("Share again") : T("Resume")) : T("Pause")), t.state === "queued" && h("button", { onclick: item("top") }, T("Move to top")),
      t.details && h("button", { onclick: () => pickFiles(t) }, T("Files")),
      h("button.danger", { onclick: () => { const d = modal(h(".stack", {}, h("h2", {}, T("Remove this torrent?")), h("p", {}, t.name), t.own ? h("p.dim", {}, T("Its files are deleted too. Episodes that are already in your library stay.")) : h("label.tick", {}, files, T("Also delete the files. This can't be undone.")),
        h(".row", {}, h("button.danger", { onclick: act(async () => { await api("DELETE", `torrents/${t.hash}?files=${files.checked}`); d.close(); show(); }, T("Torrent removed.")) }, T("Remove")), h("button", { onclick: () => d.close() }, T("Cancel"))))); } }, T("Remove"))));
}
async function pickFiles(t) {
  try {
    const rows = await api("GET", `torrents/${t.hash}/files`), ticks = rows.map(f => h("input", { type: "checkbox", checked: f.wanted }));
    const d = modal(h(".stack", {}, h("h2", {}, T("Files")), h("p.dim", {}, T("Only ticked files are downloaded.")), h(".row", {}, h("button", { onclick: () => ticks.forEach(x => x.checked = true) }, T("All")), h("button", { onclick: () => ticks.forEach(x => x.checked = false) }, T("None"))),
      h("div", {}, rows.map((f, i) => h("label.tick.small", {}, ticks[i], h("span.grow", {}, f.path), h("span.dim.num", {}, size(f.size))))),
      h(".row", {}, h("button.main", { onclick: act(async () => { await api("PUT", `torrents/${t.hash}/files`, { wanted: rows.filter((_, i) => ticks[i].checked).map(f => f.index) }); d.close(); }, T("Choice saved.")) }, T("Save choice")), h("button", { onclick: () => d.close() }, T("Cancel")))));
  } catch (e) { lost(e); }
}
function newTorrent(found) {
  const magnet = h("input", { placeholder: "magnet:?xt=…", autocomplete: "off" }), file = h("input", { type: "file", accept: ".torrent,application/x-bittorrent" });
  const go = h("button.main", {}, T("Start download")), error = h("p.bad", { role: "alert" });
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try {
      const body = {};
      if (found) body.ticket = found.ticket;
      else if (file.files[0]) body.file = await readFile(file.files[0]);
      else body.magnet = magnet.value.trim();
      await api("POST", "torrents", body); d.close(); toast(T("Torrent added.")); show();
    } catch (x) { error.textContent = x.message ?? T("This file can't be read."); go.disabled = false; }
  } }, h("h2", {}, found ? found.title : T("Add torrent")), found ? h("p.dim", {}, [found.source, size(found.size), found.seeds != null && one(found.seeds, "seed")].filter(Boolean).join(", ")) : [h("label", {}, T("Magnet link"), magnet), h("label", {}, T("Or a torrent file"), file)],
    h("p.dim.small", {}, T("Saved in Manual downloads.")), error, h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
let logFile = null;
function logBox() {
  const test = h("input", { type: "checkbox", checked: true }), said = h("p.small", { role: "status" }), out = h(".row", {});
  const ready = () => {
    if (!logFile) return;
    const url = URL.createObjectURL(logFile);
    said.className = "small"; said.textContent = T`Ready: ${size(logFile.size)}.`;
    out.replaceChildren(h("a.button", { href: url, download: "huisbios-log.txt" }, T("Save the log")),
      navigator.canShare?.({ files: [logFile] }) ? h("button", { onclick: () => navigator.share({ files: [logFile] }).catch(() => {}) }, T("Share")) : "");
  };
  const go = h("button", { onclick: async () => {
    go.disabled = true; said.className = "dim small"; said.textContent = test.checked ? T("Testing the disks. This can take a minute.") : T("Making the log."); out.replaceChildren();
    try {
      const r = await fetch("/api/log?test=" + test.checked);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? T("The log could not be made."));
      logFile = new File([await r.blob()], "huisbios-log.txt", { type: "text/plain" }); ready();
    } catch (x) { said.className = "bad small"; said.textContent = x.message; } finally { go.disabled = false; }
  } }, T("Make log"));
  ready();
  return h("section", {}, h("p.dim", {}, T`Shows what happened and how fast. It holds names of releases, but no passwords, keys or addresses. Version ${me.version ?? T("unknown")}.`),
    h("label.tick", {}, test, T("Test the speed of the disks too")), h(".row", {}, go), said, out);
}
const JOB = { queued: T("waiting"), checking: T("checking if it's complete"), downloading: T("downloading"), waiting: T("downloaded, waiting until another one is checked and unpacked"), paused: T("paused"), verifying: T("checking the files"), repairing: T("repairing"), unpacking: T("unpacking"), done: T("finished"), failed: T("failed") };
function nzbJob(j) {
  const busy = ["checking", "verifying", "repairing", "unpacking"].includes(j.state), ended = ["done", "failed"].includes(j.state) && !j.filing, part = busy ? j.stage : j.size ? 100 * j.done / j.size : 0;
  const item = a => act(async () => { await api("POST", `nzb/${j.id}/${a}`); show(); });
  return h("li", {}, h(".grow", {}, h("strong", {}, j.name), !ended && !j.filing && h(".bar", { role: "progressbar", "aria-valuenow": Math.round(part), "aria-label": T("Progress") }, h("i", { width: part + "%", class: ["verifying", "repairing", "unpacking"].includes(j.state) ? "go" : "" })),
      h("p.dim.small.num", {}, j.filing ? T("downloaded, not in your series folder yet") : j.state === "done" ? T`${size(j.size)}, saved in ${j.result.startsWith("/") ? T("your folder for manual downloads: ") + j.result.split("/").pop() : S(j.result)}` : [`${Math.floor(part)}%${busy ? "" : T` of ${size(j.size)}`}`, JOB[j.state], j.lost > 0 && T`${one(j.lost, "part")} damaged or missing`].filter(Boolean).join(", ")),
      j.message && h("p.small", { class: j.state === "failed" ? "bad" : "" }, S(j.message)),
      j.state === "failed" && j.place === "Manual downloads" && h("p.dim.small", {}, T("You started this one yourself, so nothing else is tried."))),
    h(".row", {}, j.state === "failed" ? [h("button", { onclick: item("retry") }, T("Try again")), j.verdict?.state === "broken" && h("button", { onclick: item("force") }, T("Download anyway"))]
      : !ended && ["queued", "checking", "downloading", "paused"].includes(j.state) && [h("button", { onclick: item(j.state === "paused" ? "resume" : "pause") }, j.state === "paused" ? T("Resume") : T("Pause")), j.state === "queued" && h("button", { onclick: item("top") }, T("Move to top"))],
      h("button", { class: ended ? "" : "danger", onclick: ended ? act(async () => { await api("DELETE", "nzb/" + j.id); show(); }) : () => sure(T("Remove this download?"), j.name, T("Remove"), async () => { await api("DELETE", "nzb/" + j.id); show(); }) }, ended ? T("Clear") : T("Remove"))));
}
const VERDICT = { complete: v => ["good", T`Complete: all ${v.parts} parts are there.`], repairable: v => ["", T`${v.missing} of ${v.parts} parts are missing, but it can be repaired.`],
  unclear: v => ["", T`${v.missing} of ${v.parts} parts are missing. The names are disguised, so it's unclear if it can be repaired.`], broken: v => ["bad", T`Broken: ${v.missing} of ${v.parts} parts are missing, more than can be repaired.`] };
const readFile = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.split(",")[1] ?? ""); r.onerror = () => no(new Error(T("This file can't be read."))); r.readAsDataURL(f); });
function newNzb(found) {
  const file = h("input", { type: "file", accept: ".nzb", required: !found }), pass = h("input", { autocomplete: "off", placeholder: T("Usually not needed") }), said = h("p", { role: "status" });
  const go = h("button.main", {}, T("Start download")), look = h("button", { type: "button", onclick: () => run("nzb/check", v => { const [c, t] = VERDICT[v.state](v); said.className = c; said.textContent = t; }) }, T("Check first"));
  const run = async (path, then) => {
    if (!found && !file.files[0]) return file.reportValidity();
    go.disabled = look.disabled = true; said.className = "dim"; said.textContent = path.endsWith("check") ? T("Asking the news server for every part.") : "";
    try { then(await api("POST", path, found ? { ticket: found.ticket, password: pass.value } : { file: await readFile(file.files[0]), name: file.files[0].name, password: pass.value })); }
    catch (x) { said.className = "bad"; said.textContent = x.message; } finally { go.disabled = look.disabled = false; }
  };
  const d = modal(h("form.stack", { onsubmit: e => { e.preventDefault(); run("nzb", () => { d.close(); toast(T("NZB added.")); show(); }); } }, h("h2", {}, found ? found.title : T("Add NZB")),
    found ? h("p.dim", {}, [found.source, size(found.size), found.date && date(found.date)].filter(Boolean).join(", ")) : h("label", {}, T("NZB file"), file), h("label", {}, T("Password of the archive"), pass),
    h("p.dim.small", {}, T("Saved in Manual downloads.")), said, h(".row", {}, go, look, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
function nzbLimits(s) {
  const speed = h("input", { type: "number", min: 0, step: "any", value: s.limit_kb / 1024 }), pre = h("input", { type: "checkbox", checked: s.precheck });
  const d = modal(h("form.stack", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "nzb/settings", { limit_kb: Math.round(speed.value * 1024), precheck: pre.checked }); d.close(); toast(T("Limits saved.")); show(); } catch (x) { lost(x); } } },
    h("h2", {}, T("Limits")), h("label", {}, T("Download speed in MB/s (0 means no limit)"), speed), h("label.tick", {}, pre, T("Check a sample of an NZB before downloading it (slower to start)")), h(".row", {}, h("button.main", {}, T("Save limits")), h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
function editServer(x, index) {
  const f = { host: h("input", { required: true, value: x?.host ?? "", placeholder: "news.example.com", autocomplete: "off" }), port: h("input", { type: "number", required: true, min: 1, max: 65535, value: x?.port ?? 563 }), username: h("input", { value: x?.username ?? "", autocomplete: "off" }),
    password: h("input", { type: "password", autocomplete: "off", placeholder: x ? T("Saved") : "" }), connections: h("input", { type: "number", required: true, min: 1, max: 100, value: x?.connections ?? 20 }) };
  const label = { host: T("Server"), port: T("SSL port"), username: T("Username"), password: T("Password"), connections: T("Connections") }, error = h("p.bad", { role: "alert" }), go = h("button.main", {}, T("Test and save"));
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api(x ? "PUT" : "POST", "nzb/servers" + (x ? "/" + index : ""), { host: f.host.value.trim(), port: +f.port.value, username: f.username.value.trim(), password: f.password.value, connections: +f.connections.value }); d.close(); toast(T("Provider works and is saved.")); show(); }
    catch (err) { error.textContent = err.fields?.includes("host") ? T("Enter only the server's name, like news.example.com") : err.message; go.disabled = false; }
  } }, h("h2", {}, x ? x.host : T("Add Usenet provider")), Object.entries(f).map(([k, i]) => h("label", {}, label[k], i)), h("p.dim.small", {}, T("Your provider tells you how many connections you may use.")), error, h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
function finder(src, protocol) {
  const box = h("div"), q = h("input", { type: "search", placeholder: T("Leave empty to browse the latest"), "aria-label": protocol === "torrent" ? T("Search torrents") : T("Search NZB files") });
  const from = h("select", { "aria-label": T("Indexer") }, h("option", { value: "all" }, T("All indexers")), src[protocol].map(x => h("option", { value: x.id }, x.name)));
  const cat = h("select", { "aria-label": T("Category") }, h("option", { value: "" }, T("Everything")), src.categories.map(c => h("option", { value: c }, T(c[0].toUpperCase() + c.slice(1)))));
  const sort = h("select", { "aria-label": T("Order"), onchange: () => draw() }, h("option", { value: "" }, T("As found")), protocol === "torrent" ? h("option", { value: "seeds" }, T("Most seeds")) : h("option", { value: "grabs" }, T("Most downloaded")), h("option", { value: "size" }, T("Largest first")), h("option", { value: "date" }, T("Newest first")));
  let rows = null, errors = [];
  const draw = () => {
    if (!rows) return;
    const k = sort.value, list = k ? [...rows].sort((a, b) => k === "date" ? (b.date ?? "").localeCompare(a.date ?? "") : (b[k] ?? -1) - (a[k] ?? -1)) : rows;
    box.replaceChildren(...errors.map(e => h("p.note", {}, e)), list.length ? h("ul.list", {}, list.map(r => h("li", {}, h(".grow", {}, h("strong", {}, r.title), h("p.dim.small.num", {}, [size(r.size), r.seeds != null && T`${one(r.seeds, "seed")}, ${r.leeches ?? 0} downloading`, r.grabs != null && protocol === "usenet" && T`${r.grabs} downloads`, r.locked && T("password"), r.date && date(r.date), r.source].filter(Boolean).join(", "))),
      h("button", { onclick: () => protocol === "torrent" ? newTorrent(r) : newNzb(r) }, T("Download"))))) : h("p.dim", {}, T("Nothing found.")));
  };
  const go = h("button.main", {}, T("Search"));
  return h("section", {}, h(".row.apart", {}, h("h2", {}, protocol === "torrent" ? T("Find torrents") : T("Find NZB files")), h("a", { href: "#indexers/" + protocol }, T("Indexers"))),
    !src[protocol].length ? h("p.dim", {}, T("Add an indexer first, or connect Prowlarr under Settings, Connected apps, to bring yours in.")) : h("form.row.filters", { onsubmit: async e => {
      e.preventDefault(); go.disabled = true; box.replaceChildren(h("p.dim", { role: "status" }, T("Searching. This can take a minute.")));
      try { ({ items: rows, errors } = await api("GET", "browse?" + new URLSearchParams({ source: from.value, q: q.value, category: cat.value, protocol }))); draw(); } catch (x) { if (x.status === 401) start(); box.replaceChildren(h("p.note", {}, x.message)); } finally { go.disabled = false; }
    } }, q, from, cat, sort, go), box);
}
function programme(c) {
  const days = new Map(), today = new Date().toDateString();
  // a film has a day and no time, and that day is the same everywhere
  for (const i of c.items) { const k = new Date(i.kind === "film" ? i.date.slice(0, 10) + "T00:00" : i.date).toDateString(); days.set(k, [...(days.get(k) ?? []), i]); }
  const tomorrow = new Date(Date.now() + 864e5).toDateString();
  return [errors(c.errors), days.size ? h("dl.programme", {}, [...days].map(([k, items]) => [
    h("dt", { class: k === today ? "now" : "" }, k === today ? T("Today") : k === tomorrow ? T("Tomorrow") : date(k, { weekday: "long" }), h("span", {}, date(k, { day: "numeric", month: "long" }))),
    h("dd", {}, items.map(i => h(".show", {}, h("span.num.dim", {}, i.kind === "film" ? T("Film") : new Date(i.date).toLocaleTimeString(locale, { hour: "2-digit", minute: "2-digit" })),
      h("div", {}, h("strong", {}, i.title), h(".dim.small", {}, i.kind === "film" ? S(i.detail) : i.detail, i.have && h("span.good", {}, T(" In library")))))))]))
    : h("p.dim", {}, T("Nothing is scheduled in the next seven days."))];
}
function download(r, tools) {
  const part = r.size ? 100 * (1 - r.left / r.size) : 0, item = a => act(async () => { await api("POST", `downloads/item/${r.id}/${a}`); show(); });
  const drop = retry => async () => { await api("POST", `queue/${r.kind}/${r.queue_id}/drop`, { retry }); show(); };
  const label = r.labels.length > 1 ? T`${r.labels[0]} and ${r.labels.length - 1} more` : r.labels[0];
  return h("li", {}, h(".grow", {}, h("strong", {}, label ?? r.release), label && h("p.dim.small", {}, r.release),
      h(".bar", { role: "progressbar", "aria-valuenow": Math.round(part), "aria-label": T("Progress") }, h("i", { width: part + "%", class: r.state === "unpacking" ? "go" : "" })),
      h("p.dim.small.num", {}, T`${Math.round(part)}% of ${size(r.size)}, ${S(r.state)}${r.id != null && r.client ? T` in ${r.client}` : ""}`, r.detail && ` (${S(r.detail)})`), r.problems.map(p => h("p.small.bad", {}, S(p)))),
    tools && r.own && h("button", { onclick: () => location.hash = r.client === "NZB" ? "nzb" : "torrents" }, T`Open ${r.client}`),
    tools && !r.own && h(".row", {}, r.id != null && r.state !== "unpacking" && [h("button", { onclick: item(r.state === "paused" ? "resume" : "pause") }, r.state === "paused" ? T("Resume") : T("Pause")), h("button", { onclick: item("top") }, T("Move to top"))],
      r.queue_id != null && h("button", { onclick: () => sure(T("Find a different release?"), T`This removes “${r.release}”, blocks it and searches again.`, T("Remove and search again"), drop(true)) }, T("Try another")),
      h("button.danger", { onclick: () => sure(T("Remove this download?"), r.release, T("Remove"), r.queue_id != null ? drop(false) : async () => { await api("POST", `downloads/item/${r.id}/delete`); show(); }) }, T("Remove"))));
}
function ticket(r) {
  const open = r.status === "pending";
  return h("article.ticket", { class: open ? "open" : "" }, poster(r),
    h(".body", {}, h("h3", {}, h("button.peek", { onclick: act(() => peek(r)) }, r.title)), h("p.dim.small", {}, [r.kind === "film" ? T("Film") : T("Series|one"), r.year, r.kind === "series" && SCOPE[r.scope]].filter(Boolean).join(", ")),
      h("p.small", {}, T`For ${r.people.join(", ") || T("a removed friend")}, ${date(r.created * 1000)}`), r.reason && h("p.small", {}, T`Reason: ${r.reason}`),
      r.viewers?.length > 0 && h("p.small.good", {}, watchedBy(r.viewers.map(v => r.kind === "series" ? `${v.name} (${v.all ? T("all episodes") : one(v.n, "episode")})` : v.name)))),
    h(".stub", {}, open ? [h("button.main", { onclick: act(async () => { try { await api("POST", `requests/${r.id}/approve`, {}); } finally { show(); } }, T`${r.title} approved.`) }, T("Approve")),
      h("button", { onclick: () => decide(r) }, T("More options"))] : stateOf(r.progress)));
}
// From Plex and Jellyfin, under the names they have there
const watchedBy = names => T`Watched by ${names.join(", ")}`;
// A title that someone said they are finished with: you keep it or remove it
function finishedRow(x) {
  const answer = remove => api("POST", "finished/" + encodeURIComponent(x.ref), { remove });
  const gone = () => [x.kind === "film"
    ? x.bin ? T("The film leaves your library. Its files stay in the bin for 7 days.") : T("The film leaves your library and its files are deleted. This can't be undone.")
    : x.bin ? T("The whole series leaves your library. Its files stay in the bin for 30 days.") : T("The whole series leaves your library and its files are deleted. This can't be undone."),
    x.busy.length ? T`Asked for it too, but didn't say they're finished: ${x.busy.join(", ")}.` : ""].join(" ");
  return h("li", {}, h(".grow", {}, h("button.others", { onclick: act(() => peek(x)) }, x.title),
      h("p.dim.small", {}, x.done.map(d => `${d.name}, ${date(d.at * 1000)}`).join(" · "))),
    h(".row", {}, x.library_id != null && h("button.danger", { onclick: () => sure(T`Remove ${x.title}?`, gone(), T("Remove"), async () => { await answer(true); show(); return T`${x.title} removed.`; }) }, T("Remove")),
      h("button", { onclick: act(async () => { await answer(false); show(); }) }, T("Keep"))));
}
// A title from the requests: the popup of the library, or what is known about it when it isn't there yet
async function peek(r) {
  const t = await api("GET", `requests/${r.id}/title`).catch(e => { if (e.status === 401 || e.status === 404) throw e; toast(e.message, true); }) ?? { ...r, id: null, seasons: [], episodes: [], dates: {} };
  if (t.id) return title(t.kind, t.id);
  const d = modal(h(".stack", {}, h(".head", {}, poster(t), h(".stack", {}, h("h2", {}, t.title), h("p.dim", {}, [t.year, AIRING[t.airing], r.kind === "series" && SCOPE[r.scope]].filter(Boolean).join(", ")), stateOf(r.progress))), h("p", {}, t.overview),
    dates(t),
    t.app && h("p.note", {}, already(t)),
    r.status === "pending" && !t.app && h("p.dim.small", {}, T("Approving adds it to the library and starts the search. After that you can also search by hand here.")),
    h(".row", {}, t.app ? r.status === "pending" && h("button", { onclick: () => { d.close(); decide(r); } }, T("More options")) : r.status === "pending" ? [h("button.main", { onclick: act(async () => { try { await api("POST", `requests/${r.id}/approve`, {}); } finally { show(); } d.close(); await peek(r); }, T`${r.title} approved.`) }, T("Approve")),
        h("button", { onclick: () => { d.close(); decide(r); } }, T("More options"))] : t.ref && h("button.main", { onclick: () => { d.close(); add(t); } }, T("Add and search")),
      h("button", { onclick: () => d.close() }, T("Close"))),
    h("div", {}, seasonList(t))));
}
// The seasons of a title that isn't in the library, newest first
const seasonList = t => [...t.seasons].sort((a, b) => (b.number || -1) - (a.number || -1)).map(s => {
  const eps = t.episodes.filter(e => e.season === s.number).sort((a, b) => b.number - a.number), name = [s.number ? T`Season ${s.number}` : T("Specials"), h("span.dim.num", {}, `  ${one(s.total, "episode")}`)];
  return eps.length ? h("details", {}, h("summary", {}, name), h("ul.eps", {}, eps.map(e => h("li", {}, h("span.num.dim", {}, e.number), h("span", {}, e.title, e.date && h("span.small.dim", {}, `  ${date(e.date)}`)))))) : h("p", {}, name);
});
// Where a new title goes. What only films of our own have, the moment and the edition, is for adding it yourself.
async function placement(kind, own) {
  const o = await api("GET", "options/" + kind), pick = (all, now) => h("select", {}, Object.entries(all).map(([k, l]) => h("option", { value: k, selected: k === now }, l)));
  const profile = h("select", {}, o.profiles.map(p => h("option", { value: p.id, selected: p.id === o.profile }, p.name)));
  const folder = h("select", {}, o.folders.map(f => h("option", { value: f.path, selected: f.path === o.folder }, f.free ? T`${f.path} (${size(f.free)} free)` : f.path)));
  const more = own && o.starts && { start: pick(START, "digital"), edition: pick(EDITION, "") };
  return { built_in: !!o.starts, fields: [h("label", {}, T("Quality"), profile), !o.starts && h("label", {}, T("Folder"), folder), more && [h("label", {}, T("Start looking"), more.start), h("label", {}, T("Edition"), more.edition)]].flat().filter(Boolean),
    value: () => ({ profile: +profile.value || null, folder: folder.value || null, ...(more && { start: more.start.value, edition: more.edition.value }) }) };
}
const scopes = v => h("select", {}, Object.entries(SCOPE).map(([k, l]) => h("option", { value: k, selected: k === v }, l)));
async function decide(r) {
  try {
    const p = await placement(r.kind), scope = scopes(r.scope), reason = h("input", { maxLength: 300, placeholder: T("Your friend sees this") });
    const d = modal(h(".stack", {}, h("h2", {}, r.title), h("p", {}, r.overview), r.kind === "series" && h("label", {}, T("Seasons"), scope), p.fields,
      h("button.main", { onclick: act(async () => { await api("POST", `requests/${r.id}/approve`, { ...p.value(), scope: r.kind === "series" ? scope.value : null }); d.close(); show(); }, T`${r.title} approved.`) }, T("Approve")),
      h("label", {}, T("Reason for declining (optional)"), reason),
      h(".row", {}, h("button.danger", { onclick: act(async () => { await api("POST", `requests/${r.id}/decline`, { reason: reason.value }); d.close(); show(); }, T("Request declined.")) }, T("Decline")), h("button", { onclick: () => d.close() }, T("Close")))));
  } catch (e) { lost(e); }
}
// In the library of another app that is still running: adding it here would download everything again
const already = t => T`This title is already in ${t.app}, so Thuisbios doesn't download it again.`;
function there(t) {
  const d = modal(h(".stack", {}, h(".head", {}, poster(t), h(".stack", {}, h("h2", {}, t.title), h("p.dim", {}, [t.year, AIRING[t.airing]].filter(Boolean).join(", ")), t.state && stateOf(t.state), h("p.small", {}, t.overview))),
    h("p.note", {}, already(t)), h(".row", {}, h("button", { onclick: () => d.close() }, T("Close")))));
}
const dates = t => Object.entries(t.dates ?? {}).map(([k, v]) => h("p.small.dim", {}, `${FILM_DATE[k]}: ${date(v)}`));
async function add(t) {
  try {
    const p = await placement(t.kind, true), scope = scopes("all");
    const d = modal(h(".stack", {}, h(".head", {}, poster(t), h(".stack", {}, h("h2", {}, t.title), h("p.dim", {}, [t.year, AIRING[t.airing]].filter(Boolean).join(", ")), dates(t), h("p.small", {}, t.overview))),
      t.kind === "series" && h("label", {}, T("Seasons"), scope), p.fields,
      h(".row", {}, h("button.main", { onclick: act(async () => { await api("POST", "library/" + t.kind, { ref: t.ref, scope: scope.value, ...p.value() }); d.close(); show(); }, T`${t.title} added. The search has started.`) }, T("Add and search")), h("button", { onclick: () => d.close() }, T("Cancel")))));
  } catch (e) { lost(e); }
}
const LANGUAGE = new Intl.DisplayNames(locale, { type: "language" });
// The subtitles of one episode: Dutch and English first, and a long list of others behind a button
function subtitles({ built_in, separate }) {
  const rank = x => /^nl\b/.test(x.language) ? 0 : /^en\b/.test(x.language) ? 1 : x.language ? 2 : 3;
  const line = (label, list) => {
    const rows = list.map(x => {
      const extra = [x.forced && T("forced"), x.hi && T("SDH"), x.image && T("image"), x.bad && T("marked as bad")].filter(Boolean).join(", ");
      const name = x.language ? LANGUAGE.of(x.language) : x.name ? T`unknown language, “${x.name}”` : T("unknown language");
      return { rank: rank(x), text: extra ? `${name} (${extra})` : name };
    }).sort((a, b) => a.rank - b.rank || a.text.localeCompare(b.text, locale));
    const names = r => [...new Set(r.map(x => x.text))], all = names(rows), first = names(rows.filter(x => x.rank < 2)), out = h("span", {}, all.join(", "));
    if (all.length > first.length + 3) out.replaceChildren(first.join(", "), first.length ? " " : "", h("button.plain.others", { onclick: () => out.replaceChildren(all.join(", ")) }, first.length ? T`and ${all.length - first.length} more` : T`${all.length} languages, no Dutch or English`));
    return h("p", {}, label, out);
  };
  if (built_in && !built_in.length && !separate.length) return [h("p", {}, T("No subtitles"))];
  return [!built_in ? h("p", {}, T("Built-in subtitles can't be read from this file.")) : built_in.length > 0 && line(T("Built in: "), built_in), separate.length > 0 && line(T("Separate file: "), separate)].filter(Boolean);
}
const SEEKING = { search: T("Searching subtitles"), wait: T("Subtitles: in line"), loan: T("Downloading for subtitles") };
const LANGS = { nl: ["NL", T("Dutch subtitles")], en: ["ENG", T("English subtitles")] };
const REASON = { timing: T("The timing is wrong"), translation: T("Bad translation"), other: T("Belongs to another film or episode"), part: T("Not complete"), else: T("Something else") };
const nameOf = x => [x.language ? LANGUAGE.of(x.language) : T("unknown language"), x.hi && T("SDH"), x.forced && T("forced")].filter(Boolean).join(", ");
// Which one is bad, and why. It goes to the bin, and the search for another one shows in its place
function badSubtitle(kind, id, episode, name, v, done) {
  const rank = x => /^nl\b/.test(x.language) ? 0 : /^en\b/.test(x.language) ? 1 : 2;
  const list = [...v.separate.map(x => ({ ...x, ask: { file: x.file } })), ...(v.built_in ?? []).map((x, i) => ({ ...x, ask: { track: i } })).filter(x => !x.bad)].sort((a, b) => rank(a) - rank(b));
  const pick = (group, rows) => rows.map(([value, ...text], i) => h("label.tick", {}, h("input", { type: "radio", name: group, value, checked: !i }), h("span", {}, text)));
  const f = h("form.stack", {}, h("h2", {}, T("Bad subtitle")), h("p", {}, name),
    h("fieldset.stack", {}, h("legend", {}, T("Which one?")), pick("which", list.map((x, i) => [i, nameOf(x), h("span.dim.small.file", {}, " ", x.ask.file ?? T("built in"))]))),
    h("fieldset.stack", {}, h("legend", {}, T("What is wrong?")), pick("why", Object.entries(REASON))),
    h("p.dim.small", {}, T("Thuisbios never takes this one again for this video and looks for the next best one. A separate file goes to the bin. A built-in one stays in the video, but no longer counts.")),
    h(".row", {}, h("button.main", {}, T("Report and find another")), h("button", { type: "button", onclick: () => d.close() }, T("Cancel"))));
  const d = modal(f);
  f.onsubmit = e => {
    e.preventDefault();
    const x = new FormData(f);
    d.close();
    findSubtitles(kind, id, { ...(episode && { episode }), ...list[x.get("which")].ask, reason: x.get("why") }, name, done, "/bad");
  };
}
const badButton = (kind, id, episode, name, v, done) => (v.separate.length || v.built_in?.some(x => !x.bad)) && h("button.plain.others", { onclick: () => badSubtitle(kind, id, episode, name, v, done) }, T("Bad subtitle"));
const repairButton = (kind, id, episode, name, v, done) => v.separate.some(x => /^nl\b/.test(x.language) && !x.forced && /\.srt$/i.test(x.file)) && h("button.plain.others", { onclick: () => findSubtitles(kind, id, { ...(episode && { episode }), timing: true }, name, done) }, T("Align again"));
// Only tries, with subtitles that are known to be right, whether the sound of this video can check timing
const speechButton = (kind, id, episode, name, v, done) => [...v.built_in ?? [], ...v.separate.filter(x => !x.image)].some(x => !x.forced && !x.bad) && h("button.plain.others", { onclick: () => findSubtitles(kind, id, { ...(episode && { episode }), speech: true }, name, done) }, T("Test with speech"));
// Everything about the last alignments in one file, to look into what is off
function timingReport(ask = "") {
  const said = h("p.small", { role: "status" }), out = h(".row", {});
  const go = h("button", { onclick: async () => {
    go.disabled = true; said.textContent = "";
    try {
      const r = await fetch("/api/subtitles/reports" + ask);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? T("The report could not be made."));
      const file = new File([await r.blob()], "thuisbios-timing.txt", { type: "text/plain" });
      if (!file.size) { said.textContent = T("Nothing was aligned yet."); return; }
      said.textContent = T`Ready: ${size(file.size)}.`;
      out.replaceChildren(h("a.button", { href: URL.createObjectURL(file), download: file.name }, T("Save the report")), navigator.canShare?.({ files: [file] }) ? h("button", { onclick: () => navigator.share({ files: [file] }).catch(() => {}) }, T("Share")) : "");
    } catch (x) { said.textContent = x.message; } finally { go.disabled = false; }
  } }, T("Make timing report"));
  return h(".stack", {}, h(".row", {}, go), said, out);
}
const canAlign = v => ["nl", "en"].every(l => [...v.built_in ?? [], ...v.separate].some(x => x.language.split("-")[0] === l && !x.forced && !x.image && !x.bad));
const DAMAGE = { none: T("Left as it is"), late: T("3.7 seconds late"), far: T("48 seconds early"), speed: T("Other speed (25 instead of 24 frames)"), both: T("Other speed and 12 seconds late"), cut: T("25 seconds cut out halfway"), breaks: T("Three breaks added"), other: T("Subtitle that doesn't belong here") };
async function alignTest(id, episode, name) {
  const box = h("div"), file = h("input", { type: "file", accept: ".srt,.vtt,.ass,.ssa,text/plain,application/x-subrip" }), own = h("button.main", {}, T("Break and repair the built-in one"));
  const d = modal(h(".stack", {}, h("h2", {}, T("Test subtitle timing")), h("p", {}, name),
    h("p.dim.small", {}, T("Thuisbios breaks the timing of the Dutch subtitle on purpose, repairs it with the English one and measures the difference with the original. Only in memory: your files stay as they are.")), h(".row", {}, own),
    h("p.dim.small", {}, T("Or choose a Dutch subtitle for this episode from a subtitle site. Thuisbios repairs it with the English one and compares it with the Dutch one you already have. The file isn't saved.")), h("label", {}, T("Dutch subtitle from a subtitle site"), file),
    box, h(".row", {}, h("button", { onclick: () => d.close() }, T("Close")))));
  const sec = x => x.toLocaleString(locale, { maximumFractionDigits: 2 }), from = x => x === "built in" ? T("built in") : x;
  const row = (what, says, ok) => h("li", {}, h(".grow", {}, h("strong", {}, what), h("p.dim.small.num", {}, says)), h("span", { class: ok ? "good" : "bad" }, ok ? T("Passed") : T("Failed")));
  const run = async body => {
    own.disabled = file.disabled = true;
    box.replaceChildren(h("p.dim", { role: "status" }, T("Reading the whole file. This can take a few minutes for a large one.")));
    try {
      const r = await api("POST", `library/series/${id}/episode/${episode}/align-test`, body), o = r.other;
      const list = o ? [row(T("Does it belong to this episode?"), o.sure ? T("Yes, sure enough to use") : T("Too unsure, so Thuisbios would not use it"), o.sure),
          o.good != null ? row(T("Is the timing right?"), T`${sec(o.before)} s off, after the repair ${sec(o.after)} s. ${o.good}% within half a second, compared on ${o.compared} lines with the same words.`, o.good >= 90)
            : h("li", {}, h(".grow", {}, h("strong", {}, T("Is the timing right?")), h("p.dim.small", {}, T`Can't be measured: only ${o.compared} lines have the same words as the Dutch one you have.`)))]
        : r.rows.map(x => { const other = x.damage === "other";
          return row(DAMAGE[x.damage], other ? (x.sure ? T("Was changed, and that is wrong") : T("Recognised and left alone")) : [T`${sec(x.before)} s off, after the repair ${sec(x.after)} s`, T`${x.good}% of the lines within half a second`, !x.sure && T("too unsure to use")].filter(Boolean).join(", "), other ? !x.sure : x.sure && x.good >= 95); });
      box.replaceChildren(h("ul.list", {}, list), h("p.dim.small", {}, o && T`From the subtitle site: ${r.theirs} lines. `, T`Dutch: ${from(r.dutch)}, ${r.lines[0]} lines. English: ${from(r.english)}, ${r.lines[1]} lines.`));
    } catch (e) { box.replaceChildren(h("p.note", {}, e.message)); }
    own.disabled = file.disabled = false; file.value = "";
  };
  own.addEventListener("click", () => run());
  file.addEventListener("change", async () => {
    if (!file.files[0]) return;
    const data = await file.files[0].arrayBuffer(), [a, b] = new Uint8Array(data), kind = a === 0xFF && b === 0xFE ? "utf-16le" : a === 0xFE && b === 0xFF ? "utf-16be" : "utf-8";
    let text; try { text = new TextDecoder(kind, { fatal: true }).decode(data); } catch { text = new TextDecoder("windows-1252").decode(data); }
    run({ text });
  });
}
// What is known about the subtitles of a release that isn't here yet, and whether that is good news
function expected(r) {
  const langs = l => { const all = [...l].sort((a, b) => (b === "nl") - (a === "nl") || (b === "en") - (a === "en")).map(x => /^[a-z]{2,3}(-\w+)?$/.test(x) ? LANGUAGE.of(x) : x); return all.length > 6 ? T`${all.slice(0, 6).join(", ")} and ${all.length - 6} more` : all.join(", "); };
  const all = [r.listed.length > 0 && T`The indexer lists: ${langs(r.listed)}`, r.named.length > 0 && T`The name says: ${langs(r.named)}`,
    r.several === "subs" && T("The name says: several subtitles"), r.several === "audio" && T("The name says MULTi, which is mostly about sound")].filter(Boolean);
  return { text: all.join(". "), look: r.points > 1 ? "good" : r.points < 0 ? "bad" : "dim" };
}
// What would be picked for a season, with the subtitles that are known. Only looks, downloads nothing
async function previewSeason(id, season, name) {
  const box = h(".stack", {}, h("p.dim", { role: "status" }, T("Asking all indexers, for each episode if needed. This can take a few minutes.")));
  const d = modal(h(".stack", {}, h("h2", {}, T("Preview choice")), h("p", {}, name), h("p.dim.small", {}, T("Shows what Thuisbios would pick if you had nothing of this season yet. Nothing is downloaded or changed.")), box, h(".row", {}, h("button", { onclick: () => d.close() }, T("Close")))));
  const which = r => r.all ? T("Whole season") : r.episodes.length === 1 ? T`Episode ${r.episodes[0]}` : T`Episodes ${r.episodes.join(", ")}`;
  const release = r => h("li", {}, h(".grow", {}, h("p.dim.small", {}, which(r)), h("strong.small", {}, r.title), h("p.dim.small", {}, [r.protocol === "torrent" ? T("Torrent") : T("NZB"), r.quality, size(r.size), r.source].filter(Boolean).join(", ")),
    h("p.small", { class: expected(r).look }, expected(r).text || T("Nothing known about subtitles")), r.why.map(w => h("p.small.bad", {}, S(w)))));
  try {
    const r = await api("POST", `library/series/${id}/season/${season}/preview`);
    box.replaceChildren(...errors(r.errors), h("h3", {}, T("Would be picked")), r.picks.length ? h("ul.list", {}, r.picks.map(release)) : h("p", {}, T("There is no suitable release now.")),
      r.picks.length > 0 && r.missing.length > 0 ? h("p.bad", {}, T`Nothing suitable for: ${r.missing.join(", ")}`) : "",
      r.have.length ? h("h3", {}, T("You have")) : "", h("ul.list", {}, r.have.map(x => h("li", {}, h(".grow", {}, h("p.dim.small", {}, which(x)), h("strong.small", {}, x.title))))),
      h("p.dim.small", {}, T`${r.looked} releases found, ${r.suitable} suitable.`),
      ...r.sources.map(x => h("p.dim.small", {}, x.bridged ? T`${x.name}: runs through Prowlarr, which leaves out what the indexer knows about subtitles.` : T`${x.name}: tells the subtitles of ${x.listed} of ${x.found} releases.`)),
      r.known.length ? h("details", {}, h("summary", {}, T("All releases with something known about subtitles")), h("ul.list", {}, r.known.map(release))) : "");
  } catch (e) { box.replaceChildren(h("p.note", {}, e.message)); }
}
// When something was last searched for, what that came to, and what comes next
const moment = t => date(t * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", ...(new Date(t * 1000).getFullYear() !== new Date().getFullYear() && { year: "numeric" }) });
const ahead = t => { const m = Math.max(1, Math.round((t * 1000 - Date.now()) / 60000)), f = new Intl.RelativeTimeFormat(locale); return m < 60 ? f.format(m, "minute") : m < 36 * 60 ? f.format(Math.round(m / 60), "hour") : f.format(Math.round(m / 1440), "day"); };
const HOW = { itself: T("By itself"), asked: T("By hand"), list: T("Manual search"), news: T("From the newest uploads") };
const outcome = r => r.state === "taken" ? T`Chosen: ${r.release}` : r.state === "trial" ? T`Would have been chosen: ${r.release}` : !r.found ? r.errors.length ? T("Not every indexer could be asked.") : T("No releases found.")
  : r.state === "later" ? T("A suitable release was found, but the downloader didn't take it.") : r.fits ? T`${one(r.found, "release")} found, ${r.fits} suitable.` : T`${one(r.found, "release")} found, none suitable.`;
const lastSearch = l => l.last ? T`Last searched ${moment(l.last.earlier || l.last.created)}. ${outcome(l.last)}` : l.at ? T`Last searched ${moment(l.at)}` : T("Not searched for yet");
const reasons = r => r.state === "taken" || r.state === "trial" ? r.earlier && h("p.small.dim", {}, T`Taken on ${moment(r.created)} from the releases found earlier, on ${moment(r.earlier)}.`) : [r.state === "unsuitable" && h("p.small.file", {}, T`Best: ${r.release}`), r.why.length > 0 && h("ul.steps.reasons.small", {}, r.why.map(([w, n]) => h("li", {}, `${n}× `, S(w)))), ...errors(r.errors)];
const NEXT = { now: () => T("Is being searched for now."), busy: () => T("Is being downloaded, so no search is needed."), unwatched: () => T("Isn't followed, so Thuisbios doesn't search for it by itself."),
  done: kind => kind === "film" ? T("You have what you asked for, so the searching has stopped.") : T("Is in your library. It is only replaced when something better is among the newest uploads."),
  waiting: (kind, at) => at ? T`Isn't out yet. Thuisbios starts looking on ${date(at * 1000)}.` : T("Has no release date yet, so Thuisbios doesn't search for it yet."),
  planned: (kind, at) => T`Next search: from ${moment(at)}.`, soon: () => T("Next search: within about half an hour, or a little later when many titles are waiting."),
  news: () => T("Came out too long ago for a search of its own every day. Thuisbios still checks the newest uploads for it, and you can start a search yourself.") };
function searchInfo(kind, id, episode, l, news, indexers) {
  const box = h("div"), next = l.next.state;
  const checks = ["now", "planned", "soon", "news"].includes(next) || next === "done" && kind === "series";
  return h(".stack", {}, h("div", {}, h("p", {}, lastSearch(l)), l.last && reasons(l.last)), h("p.small", {}, NEXT[next](kind, l.next.at)),
    checks && h("p.small.dim", {}, T("Besides these searches, Thuisbios checks the newest uploads of all indexers every 15 minutes."), " ", news.at && (news.new === null ? T`Last time: ${moment(news.at)}.` : T`Last time: ${moment(news.at)}, ${one(news.new, "new upload")}.`), news.failed && ` ${T`The check of ${moment(news.failed)} failed.`} ${news.next * 1000 - Date.now() < 60000 ? T("The next try is within a minute.") : T`The next try is at ${moment(news.next)}.`}`),
    checks && news.gaps.map(g => h("p.small", {}, T`Between ${moment(g.from)} and ${moment(g.to)} not every upload of ${g.name} could be seen. That is why Thuisbios searches once more for everything that is missing.`)),
    checks && news.errors.length > 0 && h("div.small", {}, h("p.dim", {}, news.failed ? T("Why it failed:") : T("Didn't answer at the last check:")), h("ul.steps.reasons", {}, news.errors.map(e => h("li", {}, S(e))))),
    !indexers && h("p.note", {}, T("No indexer is switched on, so nothing can be found.")),
    h("details", { ontoggle: async e => {
      if (!e.target.open || box.childNodes.length) return;
      try {
        const rows = await api("GET", `library/${kind}/${id}/searches${episode ? "?episode=" + episode : ""}`);
        box.replaceChildren(rows.length ? h("ul.list", {}, rows.map(r => h("li", {}, h(".grow", {}, h("p.small.dim.num", {}, [moment(r.created), HOW[r.how], r.times > 1 && T`tried ${r.times} times`].filter(Boolean).join(", ")), h("p.small.file", {}, outcome(r)), reasons(r))))) : h("p.dim.small", {}, T("Nothing saved yet. Results are kept from this version on.")));
      } catch (x) { lost(x); }
    } }, h("summary", {}, T("Search history")), box));
}
async function searches(kind, id, episode, name) {
  let l; try { l = (await api("GET", `library/${kind}/${id}`)).looked; } catch (e) { return lost(e); }
  const mine = episode ? l?.items[episode] : l;
  if (!mine) return;
  const d = modal(h(".stack", {}, h("h2", {}, name), searchInfo(kind, id, episode, mine, l.news, l.indexers), h(".row", {}, h("button", { onclick: () => d.close() }, T("Close")))));
}
// Whether a title as a whole is followed, with the button to change that
function followed(kind, id, t, again) {
  const series = kind === "series";
  if (!series && t.monitored && t.have) return;
  const put = (body, said) => act(async () => { await api("PUT", `library/${kind}/${id}/follow`, body); again(); }, said);
  const missing = t.episodes.filter(e => e.season > 0 && e.monitored && !e.have && e.date && new Date(e.date) <= new Date());
  const ask = () => {
    const seasons = [...new Set(missing.map(e => e.season))].sort((a, b) => a - b);
    const pick = (body, said) => act(async () => { await api("PUT", `library/${kind}/${id}/follow`, body); d.close(); again(); }, said);
    const d = modal(h(".stack", {}, h("h2", {}, T`Follow ${t.title}?`), h("p", {}, T("New episodes are looked for from now on. These older ones are missing:")),
      h("ul", {}, seasons.map(n => h("li", {}, `${T`Season ${n}`}: ${one(missing.filter(e => e.season === n).length, "episode")}`))),
      h(".row", {}, h("button.main", { onclick: pick({ on: true }, T`You follow ${t.title}.`) }, T("Only new episodes")), h("button", { onclick: pick({ on: true, missing: true }, T("Search started.")) }, T("Also search the missing ones")), h("button", { onclick: () => d.close() }, T("Cancel")))));
  };
  const why = series ? t.monitored ? t.seasons.some(s => s.number && s.monitored) ? T("New episodes are looked for automatically.") : T("Only new seasons are looked for, because no season below is followed.") : T("New and missing episodes aren't looked for.") : t.monitored ? T("This film is looked for automatically.") : T("This film isn't looked for.");
  return h(".row.apart", {}, h(".grow", {}, h("strong", {}, t.monitored ? T("Followed") : T("Not followed")), h("p.dim.small", {}, why)),
    t.monitored ? h("button", { onclick: put({ on: false }, T`No longer following ${t.title}.`) }, T("Stop following"))
      : h("button", { onclick: series && missing.length ? ask : put({ on: true, missing: !series && t.state === "wanted" }, T`You follow ${t.title}.`) }, T("Follow")));
}
async function title(kind, id) {
  let t; try { t = await api("GET", `library/${kind}/${id}`); } catch (e) { return lost(e); }
  const files = h("input", { type: "checkbox" });
  const choice = (rows, now, body, text) => h("select", { onchange: async e => { try { await api("PUT", `${kind === "film" ? "films" : "series"}/${id}`, body(e.target.value)); toast(text); } catch (x) { lost(x); } } }, rows.map(([k, v]) => h("option", { value: k, selected: k === now }, v)));
  const season = s => {
    const on = t.monitored && s.monitored;          // a series that isn't followed keeps what was chosen for its seasons, but nothing is looked for
    const eps = t.episodes.filter(e => e.season === s.number).sort((a, b) => b.number - a.number), subs = new Map(eps.map(e => [e.id, h("div.subs.small.dim")]));
    // reading the files can wake up a disk, so only for a season that someone opens
    let part;
    const look = async e => {
      part = e.target;
      if (!t.own || !s.have || !part.open || part.dataset.read) return;
      part.dataset.read = "yes";
      const say = x => eps.forEach(e => e.have && subs.get(e.id).replaceChildren(x));
      say(T("Looking for subtitles"));
      try { const found = await api("GET", `library/series/${id}/season/${s.number}/subtitles`); say(""); for (const [k, v] of Object.entries(found)) { const name = `${t.title} S${s.number}E${eps.find(e => e.id === +k)?.number}`; subs.get(+k)?.replaceChildren(...subtitles(v), badButton(kind, id, +k, name, v, again) || "", " ", repairButton(kind, id, +k, name, v, again) || "", " ", speechButton(kind, id, +k, name, v, again) || "", " ", canAlign(v) ? h("button.plain.others", { onclick: () => alignTest(id, +k, name) }, T("Test subtitle timing")) : ""); } }
      catch (x) { say(""); delete part.dataset.read; lost(x); }
    };
    const again = () => { delete part.dataset.read; look({ target: part }); };
    return h("details", { ontoggle: look }, h("summary", {}, s.number ? T`Season ${s.number}` : T("Specials"), h("span.dim.num", {}, `  ${s.have}/${s.total}${on ? "" : T(", not followed")}`)),
      h(".row", {}, h("button", { onclick: act(async () => { await api("PUT", `library/series/${id}/season/${s.number}`, { on: !on }); d.close(); title(kind, id); }) }, on ? T("Stop following") : T("Follow and search")),
        h("button", { onclick: () => releases(kind, id, { season: s.number }, T`${t.title} season ${s.number}`) }, T("Manual search")),
        t.own && s.number > 0 && h("button", { onclick: () => previewSeason(id, s.number, T`${t.title} season ${s.number}`) }, T("Preview choice")),
        t.own && s.have > 0 && h("button", { onclick: () => findSubtitles(kind, id, { season: s.number }, T`${t.title} season ${s.number}`, again) }, T("Subtitle search")),
        t.own && s.have > 0 && h("button", { onclick: () => findSubtitles(kind, id, { season: s.number, timing: true }, T`${t.title} season ${s.number}`, again) }, T("Align again"))),
      h("ul.eps", {}, eps.map(e => h("li", {}, h("span.num.dim", {}, e.number), h("span", {}, e.title, h("span.small", { class: e.have ? "good" : "dim" }, e.have ? T("  In library") : e.date ? `  ${date(e.date)}` : "")),
        h(".acts", {}, h("button.plain", { onclick: () => releases(kind, id, { episode: e.id }, `${t.title} S${s.number}E${e.number}`) }, T("Manual search")),
          t.own && e.have && h("button.plain", { onclick: () => findSubtitles(kind, id, { episode: e.id }, `${t.title} S${s.number}E${e.number}`, again) }, T("Subtitle search"))),
        (x => x && (x.last || x.at || x.next.state !== "waiting" && x.next.state !== "done" && x.next.state !== "unwatched") && h("div.last.small.dim", {}, h("button.plain.others", { onclick: () => searches(kind, id, e.id, `${t.title} S${s.number}E${e.number}`) }, lastSearch(x))))(t.looked?.items[e.id]),
        t.viewers?.[`${s.number}:${e.number}`] && h("div.last.small.good", {}, watchedBy(t.viewers[`${s.number}:${e.number}`])),
        subs.get(e.id)))));
  };
  // reading the file can wake up a disk, so the rest doesn't wait for it
  const mine = h("div.subs.small.dim"), search = h("button", { hidden: true, onclick: () => findSubtitles(kind, id, {}, t.title, fill) }, T("Subtitle search"));
  const fill = async () => {
    if (kind !== "film" || !t.have) return;
    if (!mine.childNodes.length) mine.replaceChildren(T("Looking for subtitles"));
    try { const { files: f } = await api("GET", `library/film/${id}/subtitles?files=true`); search.hidden = !f; mine.replaceChildren(...f ? [h("strong", {}, T("Subtitles")), ...subtitles(f), badButton(kind, id, null, t.title, f, fill) || "", " ", repairButton(kind, id, null, t.title, f, fill) || "", " ", speechButton(kind, id, null, t.title, f, fill) || ""] : []); } catch { mine.replaceChildren(); }
  };
  fill();
  // what is being looked for right now, for a series with the episode
  const live = h("div", { "aria-live": "polite" });
  const follow = async () => {
    for (let last = ""; ;) {
      let j;
      try { j = (await api("GET", `library/${kind}/${id}/subtitles`)).jobs.find(j => j.running); } catch { return; }
      const text = j ? JSON.stringify(j) : "";
      if (text !== last) { live.replaceChildren(j ? hunt(j) : ""); if (last && !j) fill(); last = text; }
      await new Promise(r => setTimeout(r, j ? 1500 : 5000));
      if (!d.isConnected || !d.open) return;
    }
  };
  if (kind === "film" || t.own) setTimeout(follow);
  const d = modal(h(".stack", {}, h(".head", {}, poster(t), h(".stack", {}, h("h2", {}, t.title), h("p.dim", {}, [t.year, AIRING[t.airing], size(t.size)].filter(Boolean).join(", ")), stateOf(t.busy ? "downloading" : t.state), kind === "film" && t.viewers?.["0:0"] && h("p.small.good", {}, watchedBy(t.viewers["0:0"])), kind === "series" && t.watched_all?.length > 0 && h("p.small.good", {}, T`All episodes watched by ${t.watched_all.join(", ")}`), mine, dates(t))), live, h("p", {}, t.overview), followed(kind, id, t, () => { d.close(); title(kind, id); }),
    h(".row", {}, (t.monitored || !t.own || kind === "series") && h("button.main", { onclick: act(() => api("POST", `library/${kind}/${id}/search`, {}), T("Search started.")) }, kind === "film" ? T("Search now") : T("Search all missing")),
      (kind === "film" || t.own) && h("button", { onclick: () => releases(kind, id, {}, t.title) }, T("Manual search")), search, h("button", { onclick: () => d.close() }, T("Close"))),
    kind === "film" && t.looked && searchInfo(kind, id, null, t.looked, t.looked.news, t.looked.indexers),
    t.own?.warning && h("p.note", {}, S(t.own.warning)),
    kind === "film" && t.own?.file && h("p.small", {}, T`You have: ${[t.own.file.quality, ...(t.own.file.editions ?? []).map(e => EDITION[e] ?? e)].filter(Boolean).join(", ")}`),
    t.own && h("label", {}, T("Quality"), choice(t.own.profiles.map(p => [p.id, p.name]), t.own.profile, v => ({ profile: +v }), T("Quality saved."))),
    t.own && h("label", {}, T("Language"), choice([["", T`Original version${t.own.language ? ` (${S(t.own.language)})` : ""}`], ...t.own.languages.filter(l => l !== t.own.language).map(l => [l, S(l)]), ["any", T("Any language")]], t.own.wanted_language, v => ({ language: v }), T("Language saved."))),
    t.own?.start && [h("label", {}, T("Start looking"), choice(Object.entries(START), t.own.start, v => ({ start: v }), T("Choice saved."))),
      !t.own.file && t.own.starts && new Date(t.own.starts) > new Date() && h("p.small.dim", {}, T`Thuisbios starts looking on ${date(t.own.starts)}.`),
      h("label", {}, T("Edition"), choice(Object.entries(EDITION), t.own.edition, v => ({ edition: v }), T("Choice saved."))),
      h("p.small.dim", {}, T("If your edition isn't there yet, Thuisbios takes the normal version first and replaces it later."))],
    t.own?.collection && collection(t.own.collection, () => d.close()),
    kind === "series" && h("div", {}, [...t.seasons].sort((a, b) => (b.number || -1) - (a.number || -1)).map(season)),
    h("details", {}, h("summary.bad", {}, T("Remove from library")), h("label.tick", {}, files, t.own ? kind === "film" ? T("Also remove the files. They stay in the bin for 7 days.") : T("Also remove the files. They stay in the bin for 30 days.") : T("Also delete the files. This can't be undone.")),
      h("button.danger", { onclick: act(async () => { await api("DELETE", `library/${kind}/${id}?files=${files.checked}`); d.close(); show(); }, T`${t.title} removed.`) }, T("Remove")))));
}
// The other films of the same collection, asked for when someone opens it
function collection({ id, title: name }, leave) {
  const box = h("div", {}, h("p.dim", { role: "status" }, T("Loading")));
  const fill = async () => {
    const c = await api("GET", "films/collections/" + id), missing = c.parts.filter(p => !p.id && !p.app);
    const put = p => api("POST", "library/film", { ref: p.ref });
    box.replaceChildren(h("label.tick", {}, h("input", { type: "checkbox", checked: c.follow, onchange: async e => { try { await api("PUT", "films/collections/" + id, { on: e.target.checked }); toast(e.target.checked ? T("New parts are added by themselves.") : T("New parts are no longer added.")); await fill(); } catch (x) { lost(x); e.target.checked = !e.target.checked; } } }), T("Follow this collection: add new parts by themselves")),
      missing.length > 1 ? h("button", { onclick: act(async () => { try { for (const p of missing) await put(p); } finally { await fill(); } }, T("All added.")) }, T`Add all ${missing.length} missing`) : "",
      h("ul.list", {}, c.parts.map(p => h("li", {}, h(".grow", {}, h("strong", {}, p.title), h("p.dim.small", {}, p.year ?? T("No date yet"))),
        p.id ? [stateOf(p.state), h("button.plain", { onclick: () => { leave(); title("film", p.id); } }, T("Open"))] : p.app ? h("span.state", {}, T`Already in ${p.app}`) : h("button", { onclick: act(async () => { await put(p); await fill(); }, T`${p.title} added. The search has started.`) }, T("Add"))))));
  };
  return h("details", { ontoggle: async e => { if (e.target !== e.currentTarget || !e.target.open) return; try { await fill(); } catch (x) { box.replaceChildren(h("p.note", {}, x.message)); } } }, h("summary", {}, name), box);
}
async function releases(kind, id, where, name) {
  const box = h("div", {}, h("p.dim", { role: "status" }, T("Asking all indexers. This can take a minute.")));
  const d = modal(h(".stack", {}, h(".row.apart", {}, h("h2", {}, name), h("button", { onclick: () => d.close() }, T("Close"))), box));
  try {
    const { rows, errors: wrong } = await api("GET", `library/${kind}/${id}/releases?` + new URLSearchParams(where));
    const both = new Set(rows.map(r => r.protocol)).size > 1, list = h("div"); let limit = 60;
    const type = h("select", { "aria-label": T("Type"), onchange: () => draw() }, [["", T("NZB and torrents")], ["usenet", T("Only NZB")], ["torrent", T("Only torrents")]].map(([k, v]) => h("option", { value: k }, v)));
    const order = h("select", { "aria-label": T("Order"), onchange: () => draw() }, [["", T("Best first")], ["size", T("Largest first")], ["small", T("Smallest first")], ["seeders", T("Most seeders")], ["age", T("Newest first")]].map(([k, v]) => h("option", { value: k }, v)));
    const by = { size: (a, b) => b.size - a.size, small: (a, b) => a.size - b.size, seeders: (a, b) => (b.seeders ?? -1) - (a.seeders ?? -1), age: (a, b) => a.age - b.age };
    const draw = more => {
      if (!more) limit = 60;
      const found = rows.filter(r => !type.value || r.protocol === type.value); if (order.value) found.sort(by[order.value]);
      list.replaceChildren(found.length ? h("ul.list", {}, found.slice(0, limit).map(r => h("li", {}, h(".grow", {}, h("strong.small", {}, r.title),
        h("p.dim.small", {}, [r.protocol === "torrent" ? T("Torrent") : T("NZB"), r.quality, size(r.size), T`${one(r.age, "day")} old`, r.indexer, r.languages.map(S).join(T(" and ")), r.seeders != null && T`${r.seeders} seeders`].filter(Boolean).join(", ")), r.subs.points && r.subs.points !== 1 ? h("p.small", { class: expected(r.subs).look }, T("Subtitles"), ". ", expected(r.subs).text) : "",
        r.subs.missing?.length ? h("p.small.good", {}, r.subs.files > 1 ? T`Not every episode you have has these subtitles: ${r.subs.missing.map(x => LANGUAGE.of(x)).join(", ")}` : T`What you have lacks these subtitles: ${r.subs.missing.map(x => LANGUAGE.of(x)).join(", ")}`) : "", r.why.map(w => h("p.small.bad", {}, S(w)))),
        h("button", { class: r.ok ? "main" : "", onclick: act(async () => { await api("POST", `library/${kind}/grab`, { guid: r.guid, indexer_id: r.indexer_id }); d.close(); }, T("Sent to the downloader.")) }, r.ok ? T("Download") : T("Download anyway"))))) : h("p.dim", {}, T("No releases found.")),
        found.length > limit ? h("button", { onclick: () => { limit += 100; draw(true); } }, T`Show more (${found.length - limit} left)`) : "");
    };
    box.replaceChildren(...errors(wrong).filter(Boolean), rows.length ? h(".row.filters", {}, both && type, order) : "", list); draw();
  } catch (e) { box.replaceChildren(h("p.note", {}, e.message)); }
}
function appUpdates(a) {
  const code = h("input", { type: "password", autocomplete: "off", required: true });
  return h(".stack", {}, h("h3", {}, T("App updates")),
    a.version ? h("p.dim", {}, T`Phones with an older version are offered ${a.version}. New versions come along when you update the server.`)
      : !a.there ? h("p.dim", {}, T("This version of the server has no app update in it."))
      : [h("p.dim", {}, T("Enter the code you got with the app. You do this once. After that, new versions of the app come along when you update the server.")),
        h("form.row", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/app", { code: code.value }); toast(T("The app can update itself now.")); show(); } catch (x) { lost(x); } } },
          h("label.grow", {}, T("Update code"), code), h("button", {}, T("Save code")))]);
}
function adminPart(f) {
  const [near, far] = f.admin_addresses.concat("", ""), home = h("input", { value: near || location.origin, inputMode: "url" }), away = h("input", { value: far, inputMode: "url", placeholder: "http://100.101.102.103:8700" });
  return h("section.stack", {}, h("h2", {}, T("Admin part in the Android app")), h("p.dim", {}, T("The app shows it only when it can reach one of these addresses, so at home or over your VPN. Who may see it is under Requests, Friends, Edit.")),
    h("form.row", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/admin", { urls: [home.value, away.value] }); toast(T("Addresses saved.")); show(); } catch (x) { lost(x); } } },
      h("label.grow", {}, T("Address at home"), home), h("label.grow", {}, T("Tailscale address (optional)"), away), h("button", {}, T("Save addresses"))),
    !near && h("p.small", {}, T("Not saved yet.")), appUpdates(f.app), alerts(f.alerts));
}
// What stands still also goes to the phone of the owner
function alerts(a) {
  return h(".stack", {}, h("h3", {}, T("Alerts")),
    h("label.tick", {}, h("input", { type: "checkbox", checked: a.on, onchange: async e => { const on = e.target.checked; try { await api("PUT", "alerts", { on }); toast(on ? T("You get alerts on your phone.") : T("No more alerts on your phone.")); } catch (x) { lost(x); e.target.checked = !on; } } }), T("Alert me when downloading stands still")),
    h("p.dim.small", {}, T("A full disk, a folder that can't be reached, a VPN without connection or no working Usenet provider. Needs version 1.7 of the app.")),
    !a.to ? h("p.note", {}, T("No phone gets these alerts yet. Make your own account admin under Requests, Friends, Edit. With several admins, they go to the first one."))
      : !a.phone ? h("p.note", {}, T`No phone gets these alerts yet: ${a.to} isn't logged in on the app.`)
      : h("p.small", {}, T`They go to the phone of ${a.to}.`));
}
function friend(p) {
  const put = (body, text) => act(async () => { await api("PUT", "friends/" + p.id, body); show(); }, text);
  return h("li", {}, h(".grow", {}, h("strong", {}, p.name), h("p.dim.small", {}, [p.active ? null : T("Blocked"), p.weekly_limit ? T`${p.used} of ${p.weekly_limit} used this week` : T`${p.used} this week, no limit`, p.auto_approve ? T("approved automatically") : null, p.admin ? T("admin") : null].filter(Boolean).join(", "))),
    h("button", { onclick: () => {
      const auto = h("input", { type: "checkbox", checked: !!p.auto_approve }), limit = h("input", { type: "number", min: 0, max: 100, value: p.weekly_limit }), own = h("input", { type: "checkbox", checked: !!p.admin }), pass = h("input", { type: "password", autocomplete: "new-password", minLength: 10 });
      const d = modal(h("form.stack", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/" + p.id, { auto_approve: auto.checked, weekly_limit: +limit.value, admin: own.checked, ...(pass.value && { password: pass.value }) }); d.close(); toast(T("Changes saved.")); show(); } catch (x) { lost(x); } } },
        h("h2", {}, p.name), h("label.tick", {}, auto, T("Approve requests automatically")), h("label", {}, T("Requests per week (0 means no limit)"), limit), h(".stack", {}, h("label.tick", {}, own, T("Admin")),
          h("p.dim.small", {}, T("Can do everything here that you can, also for other friends, settings and removing files. Logs in with the same name and password, and sees this part in the Android app whenever it can be reached. Works on your wifi or over Tailscale."))), h("label", {}, T("New password (leave empty to keep the current one)"), pass),
        h(".row", {}, h("button.main", {}, T("Save changes")), h("button", { type: "button", onclick: () => d.close() }, T("Cancel")),
          h("button.danger", { type: "button", onclick: () => { d.close(); sure(T`Remove ${p.name}?`, T("This removes the account and any requests that are still waiting."), T("Remove friend"), async () => { await api("DELETE", "friends/" + p.id); show(); }); } }, T("Remove friend")))));
    } }, T("Edit")), h("button", { onclick: put({ active: !p.active }, p.active ? T`${p.name} is blocked.` : T`${p.name} can log in again.`) }, p.active ? T("Block") : T("Unblock")));
}
function invite(f, link) {
  const note = h("input", { maxLength: 60, placeholder: T("Who is it for?") }), auto = h("input", { type: "checkbox" }), limit = h("input", { type: "number", min: 0, max: 100, value: 5 });
  const d = modal(h("form.stack", { onsubmit: async e => { e.preventDefault(); try { const { code } = await api("POST", "friends/invite", { note: note.value, auto_approve: auto.checked, weekly_limit: +limit.value }); d.close(); show(); showLink(link(code)); } catch (x) { lost(x); } } },
    h("h2", {}, T("Invite a friend")), !f.url && h("p.note", {}, T("Set the friends app address under Settings, Connection first, so the link is correct.")), h("label", {}, T("Note for yourself"), note), h("label", {}, T("Requests per week (0 means no limit)"), limit), h("label.tick", {}, auto, T("Approve requests automatically")),
    h(".row", {}, h("button.main", {}, T("Create link")), h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
// The browser only gives its clipboard to a page over HTTPS, and at home this page usually isn't
async function copyText(text) {
  if (navigator.clipboard) return navigator.clipboard.writeText(text);
  const box = h("textarea", { value: text, readOnly: true });
  document.body.append(box); box.select();
  const done = document.execCommand("copy");
  box.remove();
  if (!done) throw new Error(T("Copying doesn't work in this browser. Select the link and copy it yourself."));
}
function weekLink(w) {
  const problem = { address: T("Save the address of your friends app above first. Until then this link can't work from outside."), https: T("The address of your friends app doesn't start with https, so this link can't work from outside yet."),
    home: T("The address of your friends app only works inside your home, so this link can't work from outside yet.") }[w.problem];
  return h("section.stack", {}, h("h2", {}, T("Calendar link")), h("p.dim", {}, T("A secret link to what comes out today and in the 7 days after it, for example for a morning report. It only shows titles, episodes and dates. Whoever has the link can read that, so share it with nobody else.")),
    h("label.tick", {}, h("input", { type: "checkbox", checked: w.on, onchange: async e => { const on = e.target.checked; try { await api("PUT", "week", { on }); toast(on ? T("The calendar link is on.") : T("The calendar link is off.")); e.target.blur(); show(); } catch (x) { lost(x); e.target.checked = !on; } } }), T("Calendar link is on")),
    w.on && problem && h("p.note", {}, problem),
    w.on && w.link && [h("code.link", {}, w.link), h("p.dim.small", {}, w.used ? T`Last used ${moment(w.used)}` : T("Not used yet")),
      h(".row", {}, h("button.main", { onclick: act(() => copyText(w.link), T("Link copied.")) }, T("Copy link")),
        h("button", { onclick: () => sure(T("Make a new link?"), T("The link you have now stops working at once. Put the new one everywhere you use it."), T("Make a new link"), async () => { await api("POST", "week/new"); show(); return T("The old link no longer works."); }) }, T("New link")))]);
}
function showLink(url) {
  const d = modal(h(".stack", {}, h("h2", {}, T("Invitation link")), h("p.dim", {}, T("Works once, for seven days. Send it only to the person it's for.")), h("code.link", {}, url),
    h(".row", {}, navigator.clipboard && h("button.main", { onclick: act(() => navigator.clipboard.writeText(url), T("Link copied.")) }, T("Copy link")), h("button", { onclick: () => d.close() }, T("Close")))));
}
function changePassword() {
  const field = (auto, min) => h("input", { type: "password", required: true, autocomplete: auto, minLength: min });
  const current = field("current-password", 1), fresh = field("new-password", 10), again = field("new-password", 10);
  const error = h("p.bad", { role: "alert" }), go = h("button.main", {}, T("Change password"));
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); error.textContent = "";
    if (fresh.value !== again.value) return error.textContent = T("The new passwords aren't the same.");
    go.disabled = true;
    try { await api("PUT", "password", { current: current.value, new: fresh.value }); d.close(); toast(T("Password changed. Other devices are logged out.")); }
    catch (x) { if (x.status === 401) { d.close(); start(); } error.textContent = x.message; go.disabled = false; }
  } }, h("h2", {}, T("Change password")), h("input", { hidden: true, autocomplete: "username", value: me.user }), h("label", {}, T("Current password"), current), h("label", {}, T("New password (at least 10 characters)"), fresh), h("label", {}, T("New password again"), again), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, T("Cancel")))));
}
const viewerSwitch = (p, place, text) => h("label.tick", {}, h("input", { type: "checkbox", checked: p.show[place], onchange: async e => {
  try { await api("PUT", `players/${p.id}/viewers`, { [place]: e.target.checked }); toast(T("Saved")); } catch (x) { lost(x); e.target.checked = !e.target.checked; } } }), text);
function playerForm(p) {
  const url = h("input", { required: true, value: p.url, placeholder: `http://192.168.1.10:${p.id === "plex" ? 32400 : 8096}` }), key = h("input", { type: "password", autocomplete: "off", required: !p.on, placeholder: p.on ? T("Saved") : "" }), go = h("button", { class: p.on ? "" : "main" }, p.on ? T("Save and test") : T("Connect"));
  return h(".conn", {}, h(".row.apart", {}, h("h3", {}, p.label), h("span", { class: p.on ? "good" : "dim" }, p.on ? T("Connected") : T("Not connected"))),
    h("p.dim.small", {}, p.id === "plex" ? T("You need your Plex token. Plex explains where to find it: ") : T("Make an API key in Jellyfin under Dashboard, API keys."), p.id === "plex" && h("a", { href: "https://support.plex.tv/articles/204059436-finding-an-authentication-token-x-plex-token/", target: "_blank", rel: "noreferrer" }, "support.plex.tv")),
    h("form", { onsubmit: async e => {
      e.preventDefault(); go.disabled = true;
      try { const { libraries } = await api("PUT", "players/" + p.id, { url: url.value.trim(), api_key: key.value.trim() }); toast(T`${p.label} works and is saved. It has ${one(libraries, "library", "libraries")} with films or series.`); show(); }
      catch (x) { lost(x); go.disabled = false; }
    } }, h("label", {}, T("Address"), url), h("label", {}, p.id === "plex" ? T("Plex token") : T("API key"), key),
      h(".row", {}, go, p.on && h("button.plain", { type: "button", onclick: () => sure(T`Disconnect ${p.label}?`, T`${p.label} itself keeps running and nothing in it changes.`, T("Disconnect"), async () => { await api("DELETE", "players/" + p.id); show(); }) }, T("Disconnect")))),
    p.on && [viewerSwitch(p, "requests", T("Show who watched on requests")), viewerSwitch(p, "library", T("Show who watched on films and episodes")),
      p.ticks_refused && h("p.note.small", {}, T("Plex didn't say who you share with, so for others only what they played counts, not what they ticked."))]);
}
const askFirst = (p, all) => all && h(".row", {}, h("button", { onclick: act(async () => { await api("PUT", "subtitles/order", { order: [p.id, ...all.map(x => x.id).filter(x => x !== p.id)] }); show(); }, T("Order saved.")) }, p.id === "release" ? T("Ask this first") : T`Ask ${p.label} first`));
// A release that is being downloaded for its subtitles
const loan = x => h("li", {}, h(".grow", {}, h("strong", {}, x.label), h("p.dim.small", {}, SEEKING.loan), h("p.small.file", {}, x.release)), h("span.small.num", {}, `${x.size ? Math.min(100, Math.floor(100 * x.done / x.size)) : 0}%`));
// The third source: only the subtitles out of another release of the same film or episode
function otherRelease(p, all, s) {
  const most = h("input", { type: "number", required: true, min: .1, max: 200, step: "any", value: s.most });
  return h(".conn", {}, h(".row.apart", {}, h("h3", {}, T("Another release")), h("span", { class: p.on ? "good" : "dim" }, p.on ? T("On") : T("Off"))), askFirst(p, all),
    h("p.dim.small", {}, T("Downloads another release that is known to have the Dutch or English subtitles that are missing, takes only those and gives them the timing of your video. Your own video stays. An NZB download is deleted right after, a torrent when it has been shared.")),
    p.total > 0 && h("p.small.num", {}, T`Downloaded today: ${p.today}. In total: ${p.total}.`),
    s.loans.length > 0 && h("ul.list", {}, s.loans.map(loan)),
    h("label.tick", {}, h("input", { type: "checkbox", checked: p.on, onchange: async e => { try { await api("PUT", "subtitles/release", { on: e.target.checked }); show(); } catch (x) { lost(x); } } }), T("Use other releases")),
    h("form", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "subtitles/release", { most: +most.value }); toast(T("Limits saved.")); } catch (x) { lost(x); } } }, h("label", {}, T("At most this many GB"), most), h(".row", {}, h("button", {}, T("Save limits")))));
}
function subtitleSite(p, all) {
  const open = p.id === "opensubtitles", go = h("button", { class: p.on ? "" : "main" }, p.on ? T("Save and test") : T("Connect"));
  const secret = () => h("input", { type: "password", autocomplete: "off", required: !p.on, placeholder: p.on ? T("Saved") : "" });
  const key = secret(), password = secret(), name = h("input", { required: true, autocomplete: "off", value: p.username });
  const link = (url, text) => h("a", { href: url, target: "_blank", rel: "noreferrer" }, text);
  // before it is connected the choice goes along with the key, afterwards it works right away
  const vpn = h("input", { type: "checkbox", checked: p.vpn, onchange: async () => {
    if (!p.on) return;
    vpn.disabled = true;
    try { await api("PUT", `subtitles/sites/${p.id}/vpn`, { on: vpn.checked }); toast(vpn.checked ? T`${p.label} now goes through the VPN.` : T`${p.label} now uses your normal connection.`); }
    catch (x) { vpn.checked = !vpn.checked; lost(x); }
    vpn.disabled = false;
  } }), through = h("label.tick", {}, vpn, T("Search and download through the VPN"));
  return h(".conn", {}, h(".row.apart", {}, h("h3", {}, p.label), h("span", { class: p.on && !p.resting ? "good" : "dim" }, p.resting ? T("Limit reached, continues later") : p.on ? T("Connected") : T("Not connected"))),
    askFirst(p, all),
    open ? h("p.dim.small", {}, T("Needs a free account and an API key. You make the key on their site under API consumers: "), link("https://www.opensubtitles.com/en/consumers", "opensubtitles.com"))
      : h("p.dim.small", {}, T("Only needs an API key, which is free with an account: "), link("https://subdl.com/panel/api", "subdl.com")),
    (p.on || p.total > 0) && h("p.small.num", {}, p.allowed ? T`Downloaded today: ${p.today} of ${p.allowed}. In total: ${p.total}.` : T`Downloaded today: ${p.today}. In total: ${p.total}.`, p.bad > 0 && " ", p.bad > 0 && T`Reported as bad: ${p.bad}.`),
    p.on && [through, h("p.dim.small", {}, T`Tested before it changes. When the VPN is down, ${p.label} is skipped and never asked over your normal connection.`)],
    h("form", { onsubmit: async e => {
      e.preventDefault(); go.disabled = true;
      try { await api("PUT", "subtitles/sites/" + p.id, { api_key: key.value.trim(), ...(!p.on && { vpn: vpn.checked }), ...(open && { username: name.value.trim(), password: password.value }) }); toast(T`${p.label} works and is saved.`); show(); }
      catch (x) { lost(x); go.disabled = false; }
    } }, h("label", {}, T("API key"), key), open && [h("label", {}, T("Username"), name), h("label", {}, T("Password"), password)], !p.on && through,
      h(".row", {}, go, p.on && h("button.plain", { type: "button", onclick: () => sure(T`Disconnect ${p.label}?`, T("Subtitles that you have stay."), T("Disconnect"), async () => { await api("DELETE", "subtitles/sites/" + p.id); show(); }) }, T("Disconnect")))));
}
// One search for subtitles: each video with its steps. The one that is being done is open, of the others only the result shows
function hunt(j) {
  const when = j.running ? j.rows.length ? j.of > 1 ? T`Busy with ${j.rows.length} of ${j.of}` : T("Busy") : T("Waiting for its turn") : date(j.ended * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" });
  const steps = r => h("ol.steps.small", {}, r.steps.map(x => h("li", {}, S(x))));
  return h(".hunt", {}, h(".row.apart", {}, h("strong", {}, j.label), h("span.dim.small.num", {}, [j.library ? T("Library") : j.automatic ? T("By itself") : T("By hand"), when].join(", "))),
    h("ul.list", {}, j.rows.map((r, i) => h("li", {}, h(".grow", {}, j.of > 1 && h("strong.small", {}, r.label), r.state === "running" ? steps(r) : [h("p.small", { class: r.state }, S(r.result)), h("details.small", { "data-key": `${j.number}/${i}`, open: j.speech }, h("summary", {}, T("Show each step")), steps(r))])))));
}
// Subtitles for what you already have: the button, and then how far it is
function completion(l, again) {
  const pause = on => act(async () => { await api("PUT", "subtitles/library", { on }); await again(); });
  const start = () => h("button", { onclick: () => completeLibrary(again) }, T("Complete my library"));
  if (l.state === "off") return [h("p.dim", {}, T("Looks for the Dutch and English subtitles that your films and episodes miss. It first shows how many there are.")), h(".row", {}, start())];
  const part = l.total ? 100 * l.done / l.total : 100;
  return [h(".bar", { role: "progressbar", "aria-valuenow": Math.round(part), "aria-label": T("Progress") }, h("i", { width: part + "%", class: part >= 100 ? "go" : "" })),
    h("p.num", {}, [T`${l.done} of ${l.total} done`, l.waiting > 0 && T`${l.waiting} wait for another try`, l.without > 0 && T`${l.without} not found`].filter(Boolean).join(", ")),
    h("p.dim.small", {}, l.state === "paused" ? T("Paused. The one that was being done is finished first.") : l.state === "done" ? T("Finished.")
      : l.open && l.used >= l.share ? T`Today's ${l.share} downloads from OpenSubtitles are used. That site goes on tomorrow.` : T("Goes on in the background. New downloads go first.")),
    h(".row", {}, l.state === "running" ? h("button", { onclick: pause(false) }, T("Pause")) : l.state === "paused" ? h("button", { onclick: pause(true) }, T("Go on")) : start())];
}
// What is missing, and only then Start
async function completeLibrary(done) {
  const box = h(".stack", {}, h("p.dim", { role: "status" }, T("Counting what is missing. This can take a few minutes.")));
  const d = modal(h(".stack", {}, h("h2", {}, T("Complete my library")), box));
  const close = text => h("button", { type: "button", onclick: () => d.close() }, text);
  try {
    const [s, m] = await Promise.all([api("GET", "subtitles"), api("GET", "subtitles/library/missing")]);
    const radarr = h("input", { type: "checkbox", onchange: () => fill() }), auto = h("input", { type: "checkbox", checked: true });
    const off = !s.automatic.film || !s.automatic.series, theirs = m.radarr.films, counted = h(".stack");
    const go = h("button.main", { onclick: act(async () => { await api("POST", "subtitles/library", { radarr: radarr.checked, automatic: off && auto.checked }); d.close(); await done(); }) }, T("Start"));
    const fill = () => {
      const sum = key => m.own[key] + (radarr.checked ? m.radarr[key] : 0), films = sum("films"), episodes = sum("episodes");
      go.disabled = !films && !episodes;
      counted.replaceChildren(...films || episodes ? [h("p", {}, T`${one(films, "film")} and ${one(episodes, "episode")} miss Dutch or English subtitles.`),
        h("ul.list", {}, [[T("Only Dutch is missing"), "nl"], [T("Only English is missing"), "en"], [T("Both are missing"), "both"]].map(([text, key]) => h("li", {}, h(".grow", {}, text), h("span.num", {}, sum(key)))))]
        : [h("p", {}, T("Nothing is missing here: everything has Dutch and English subtitles."))]);
    };
    fill();
    box.replaceChildren(counted,
      theirs ? h("label.tick", {}, radarr, theirs === 1 ? T("Also the film that Radarr takes care of") : T`Also the ${theirs} films that Radarr takes care of`) : "",
      off ? h("label.tick", {}, auto, T("Also look by itself after new downloads, which then go first")) : "",
      h("p.dim.small", {}, T`At most ${m.share} downloads a day come from OpenSubtitles, so the rest stays for new downloads. What has to wait for that stays in line.`),
      s.sites.some(x => x.id === "release" && x.on) ? h("p.dim.small", {}, T("It can also download another release for its subtitles, one at a time.")) : "",
      h(".row", {}, go, close(T("Cancel"))));
  } catch (e) { box.replaceChildren(h("p.note", {}, e.message), h(".row", {}, close(T("Close")))); }
}
// Looks for subtitles while you watch. It goes on when you close this
async function findSubtitles(kind, id, body, name, done, bad = "") {
  const box = h("div", { "aria-live": "polite" }, h("p.dim", {}, T("Starting"))), fresh = h(".stack");
  const d = modal(h(".stack", {}, h("h2", {}, body.speech ? T("Test with speech") : body.timing ? T("Align again") : T("Subtitle search")), h("p", {}, name), box, (body.timing || body.speech) && fresh,
    body.speech && h("p.dim.small", {}, T("Compares the sound with the subtitles that are there, to see whether that finds the right timing. Changes nothing. Choose a video whose subtitles you know are right.")),
    h("p.dim.small", {}, body.speech ? T("You can close this. It goes on, and Subtitles shows the result.") : T("You can close this. The search goes on, and Subtitles shows how it is going.")), h(".row", {}, h("button", { onclick: () => d.close() }, T("Close")))));
  try {
    const { searching = true } = await api("POST", `library/${kind}/${id}/subtitles${bad}`, body) ?? {};
    if (!searching) box.replaceChildren(h("p", {}, T("Reported. Thuisbios only looks for another one in Dutch or English, and when a subtitle site is connected.")));
    for (let last = ""; searching && d.isConnected && d.open;) {
      const [j] = (await api("GET", `library/${kind}/${id}/subtitles`)).jobs, text = JSON.stringify(j);
      if (j && text !== last) { last = text; const open = [...box.querySelectorAll("details")].map(x => x.open); box.replaceChildren(hunt(j)); box.querySelectorAll("details").forEach((x, i) => { x.open = open[i] ?? x.open; }); }
      if (!j?.running) { if ((body.timing || body.speech) && j) fresh.replaceChildren(timingReport(`?kind=${kind}&id=${id}`)); break; }
      await new Promise(r => setTimeout(r, 1000));
    }
  } catch (e) { box.replaceChildren(h("p.note", {}, e.message)); }
  done?.();
}
async function connection(c) {
  const eng = c.engines.find(e => e.id === c.config.engine) ?? c.engines[0], on = !!c.config.url;
  const example = { series: 8989, film: 7878, indexers: 9696, downloader: 6789, subtitles: 6767 }[c.role];
  const f = { url: h("input", { required: true, value: c.config.url ?? "", placeholder: `http://192.168.1.10:${example}` }) };
  for (const n of eng.needs.slice(1)) f[n] = h("input", { type: n === "username" ? "text" : "password", autocomplete: "off", value: c.config[n] ?? "", placeholder: c.saved.includes(n) ? T("Saved") : "" });
  let place;
  if (on && (c.role === "series" || c.role === "film")) place = await placement(c.role).then(p => p.built_in ? null : p, () => null);
  const go = h("button", { class: on ? "" : "main" }, on ? T("Save and test") : T("Connect"));
  // for Sonarr and Radarr, which you may turn off for a while to try without them
  const hush = on && (c.role === "series" || c.role === "film") && h("label.tick", {}, h("input", { type: "checkbox", checked: c.quiet, onchange: async e => {
    try { await api("PUT", `connections/${c.role}/quiet`, { on: e.target.checked }); toast(e.target.checked ? T`No more warnings when ${eng.label} is off.` : T`You are warned again when ${eng.label} is off.`); }
    catch (x) { lost(x); e.target.checked = !e.target.checked; }
  } }), T`Don't warn when ${eng.label} is off`);
  return h(".conn", {}, h(".row.apart", {}, h("h3", {}, eng.label), h("span", { class: on ? "good" : "dim" }, on ? T("Connected") : T("Not connected"))),
    h("form", { onsubmit: async e => {
      e.preventDefault(); go.disabled = true;
      try { const r = await api("PUT", "connections/" + c.role, { engine: eng.id, ...Object.fromEntries(Object.entries(f).map(([k, i]) => [k, i.value.trim()])), ...(place?.value() ?? {}) }); sources = null; browser = {}; toast(T`${eng.label} ${r.version} connected.`); show(); }
      catch (x) { lost(x); go.disabled = false; }
    } }, Object.entries(f).map(([k, i]) => h("label", {}, { url: T("Address"), api_key: T("API key"), username: T("Username"), password: T("Password") }[k], i)), place?.fields.map((x, i) => (x.firstChild.data = i ? T("Default folder") : T("Default quality"), x)),
      h(".row", {}, go, on && h("button.plain", { type: "button", onclick: () => sure(T`Disconnect ${eng.label}?`, T`${eng.label} itself keeps running and nothing in it changes.`, T("Disconnect"), async () => { await api("DELETE", "connections/" + c.role); show(); }) }, T("Disconnect")))), hush);
}
addEventListener("hashchange", () => { document.querySelectorAll("dialog").forEach(d => d.close()); browser = {}; show(); });
shell(); start();
