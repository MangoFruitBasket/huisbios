import { h, $, api, toast, poster, modal, shell, logo, inApp } from "/shared/ui.js";

const root = $("#root");
const KIND = { series: "Series", film: "Films" };
const STATE = { available: "Complete", partial: "Partly there", downloading: "Downloading", wanted: "Missing", unreleased: "Not released yet",
  pending: "Waiting for you", approved: "Approved", declined: "Declined", removed: "Removed from library" };
const SCOPE = { all: "All seasons", first: "First season", last: "Latest season", future: "Only new episodes" };
const PAGES = { home: "Home", library: "Library", missing: "Missing", downloads: "Downloads", torrents: "Torrents", nzb: "NZB", requests: "Requests", indexers: "Indexers", settings: "Settings" };
const TITLES = { ...PAGES, series: "Series without Sonarr" };
const NZB = { torrent: "Torrents", usenet: "NZB" };
const EXTRA = ["missing", "downloads", "indexers", "settings"];      // behind More on a phone
let me, turn = 0, poll, libKind = "series";

const size = b => { if (!b) return "0 GB"; const u = ["B", "KB", "MB", "GB", "TB"]; const i = Math.min(4, Math.floor(Math.log(b) / Math.log(1024))); return `${(b / 1024 ** i).toFixed(i > 2 && b / 1024 ** i < 100 ? 1 : 0)} ${u[i]}`; };
const pace = b => b >= 1 ? `${size(b)}/s` : "0 MB/s";
const stateOf = s => h("span.state", { class: s }, STATE[s] ?? s);
const date = (d, o = { day: "numeric", month: "short", year: "numeric" }) => new Date(d).toLocaleDateString("en-GB", o);
const one = (n, a, b = a + "s") => `${n} ${n === 1 ? a : b}`;
const lost = e => { if (e.status === 401) start(); else toast(e.message, true); };
const errors = list => list.map(e => h("p.note", {}, e));

// Runs an action from a button: blocks double taps and shows what happened
const act = (work, done) => async ev => {
  const b = ev.currentTarget; b.disabled = true;
  try { await work(); if (done) toast(done); } catch (e) { lost(e); } finally { b.disabled = false; }
};
const sure = (title, text, label, work) => {
  const d = modal(h(".stack", {}, h("h2", {}, title), h("p", {}, text),
    h(".row", {}, h("button.danger", { onclick: act(async () => { await work(); d.close(); }) }, label), h("button", { onclick: () => d.close() }, "Cancel"))));
};

async function start() {
  clearInterval(poll); sources = null; browser = {};
  try { me = await api("GET", "state"); } catch (e) { return root.replaceChildren(h("main.gate", {}, h("p", {}, e.message))); }
  document.title = me.name;
  if (me.user) { frame(); show(); } else gate();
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
  const error = h("p.bad", { role: "alert" }), go = h("button.main", {}, me.setup ? "Create account" : "Log in");
  root.replaceChildren(h("main.gate", {}, h("form", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("POST", me.setup ? "setup" : "login", { name: name.value.trim(), password: pass.value }); if (me.setup) location.hash = "settings"; start(); }
    catch (x) { error.textContent = x.message; go.disabled = false; }
  } }, h("h1", {}, inApp ? "Log in" : logo(me.name)), me.setup && h("p.dim", {}, "Create your owner account. You'll connect your apps next."),
    h("label", {}, "Name", name), h("label", {}, me.setup ? "Password (at least 10 characters)" : "Password", pass), error, go,
    inApp && !me.setup && h("button.plain", { type: "button", onclick: leave }, "Use another account"))));
}
function frame() {
  const input = h("input", { type: "search", placeholder: "Search for a film or series to add", "aria-label": "Search for a film or series to add", autocomplete: "off" });
  root.replaceChildren(h("header.mast", {}, logo(me.name),
    h("form.top", { role: "search", onsubmit: e => { e.preventDefault(); const q = input.value.trim(); if (q) location.hash = "find/" + encodeURIComponent(q); } }, input),
    h("button.plain", { onclick: async () => { await leave(); } }, "Log out")),
  h(".frame", {},
    h("aside.side", {},
      h("nav", { "aria-label": "Main" }, Object.entries(PAGES).map(([k, v]) => [h("a", { href: "#" + k, class: EXTRA.includes(k) ? "extra" : "" }, v),
        k === "indexers" && Object.entries(NZB).map(([p, l]) => h("a.sub.extra", { href: "#indexers/" + p }, l))]),
        h("button.more", { "aria-expanded": "false", onclick: e => e.currentTarget.setAttribute("aria-expanded", String($(".side nav").classList.toggle("open"))) }, "More"))),
    h(".page", {},
      h("main", { id: "main" }))));
}
async function count() {
  const { n } = await api("GET", "pending").catch(() => ({ n: 0 }));
  const a = $('nav a[href="#requests"]'); if (!a) return;
  a.querySelector(".count")?.remove(); if (n) a.append(h("span.count", { "aria-label": `${n} waiting` }, n));
}
async function show() {
  if (!$("#main")) return;
  clearInterval(poll);
  const mine = ++turn, [page, arg] = (location.hash.slice(1) || "home").split("/");
  const here = page === "indexers" ? "#indexers/" + (NZB[arg] ? arg : "torrent") : "#" + page;
  for (const a of document.querySelectorAll("nav a")) a.hash === here ? a.setAttribute("aria-current", "page") : a.removeAttribute("aria-current");
  $(".side nav").classList.remove("open"); $(".more").setAttribute("aria-expanded", "false"); $(".more").classList.toggle("chosen", EXTRA.includes(page));
  count();
  const fresh = async first => {
    try {
      const out = await (views[page] ?? views.home)(arg && decodeURIComponent(arg));
      if (mine !== turn) return;
      if (!first && ($("dialog[open], #main details[open]") || $("#main").contains(document.activeElement) && /INPUT|SELECT/.test(document.activeElement.tagName))) return;
      $("#main").replaceChildren(...[out].flat(9).filter(Boolean));
    } catch (e) {
      if (mine !== turn) return;
      if (e.status === 401) return start();
      if (first) $("#main").replaceChildren(h("h1", {}, TITLES[page] ?? "Search"), h("section", {}, h("p.note", {}, e.message), /not connected/.test(e.message) && h("p", {}, h("a", { href: "#settings" }, "Open Settings"))));
    }
  };
  $("#main").replaceChildren(h("p.dim", { role: "status" }, "Loading"));
  await fresh(true);
  const every = { home: 15000, downloads: 4000, torrents: 3000, nzb: 2000, series: 4000, requests: 30000 }[page];
  if (every && mine === turn) poll = setInterval(() => { if (!document.hidden) { fresh(false); if (page !== "downloads") count(); } }, every);
}

const views = {
  async home() {
    const [o, reqs] = await Promise.all([api("GET", "overview"), api("GET", "requests")]);
    if (!o.connected.length) return [h("h1", {}, "Home"), h("section.empty", {}, h("h2", {}, "Connect your apps"), h("p", {}, "Add Sonarr, Radarr, Prowlarr, NZBGet and Bazarr. You need their address and API key."),
      h("button.main", { onclick: () => location.hash = "settings" }, "Open Settings"))];
    const waiting = reqs.filter(r => r.status === "pending"), s = o.downloads.status;
    const active = o.downloads.rows.filter(r => r.state !== "queued").slice(0, 4), troubles = o.health.filter(x => !x.ok || x.data.warnings.length);
    return [h("h1", {}, "This week"),
      h("section", {}, programme(o.calendar)),
      waiting.length > 0 && h("section", {}, h("h2", {}, one(waiting.length, "request") + " waiting"), h(".stack", {}, waiting.slice(0, 3).map(ticket)), waiting.length > 3 && h("p", {}, h("a", { href: "#requests" }, "See all requests"))),
      h(".halves", {},
        h("section", {}, h("h2", {}, "Downloading"), s && h("p.dim", {}, s.paused ? "Paused" : `${pace(s.speed)}, ${size(s.left)} to go`),
          active.length ? h("ul.list", {}, active.map(r => download(r, false))) : h("p.dim", {}, "Nothing is downloading.")),
        h("section", {}, h("h2", {}, "Server"),
          h("ul.list", {}, Object.entries(o.libraries).filter(([, v]) => v).map(([k, v]) => h("li", {}, h("span.grow", {}, `${v.count} ${k === "film" ? "films" : "series"}`), h("span.num.dim", {}, size(v.size)))),
            s && h("li", {}, h("span.grow", {}, "Free for downloads"), h("span.num.dim", {}, size(s.free))),
            troubles.map(x => h("li", {}, h(".grow", {}, h("strong.bad", {}, x.name), x.ok ? x.data.warnings.map(w => h("p.small", {}, w)) : h("p.small", {}, x.error)))),
            !troubles.length && h("li.good", {}, "All connected apps are healthy."))))];
  },
  async library(kind) {
    if (KIND[kind]) libKind = kind;
    const all = await api("GET", "library/" + libKind);
    const name = h("input", { type: "search", placeholder: "Filter by title", "aria-label": "Filter by title", oninput: draw });
    const state = h("select", { "aria-label": "Status", onchange: draw }, h("option", { value: "" }, "Any status"), ["available", "partial", "wanted", "unreleased"].map(s => h("option", { value: s }, STATE[s])));
    const sort = h("select", { "aria-label": "Order", onchange: draw }, h("option", { value: "title" }, "By title"), h("option", { value: "added" }, "Newest first"), h("option", { value: "size" }, "Largest first"));
    const grid = h("div"); let limit = 120;
    function draw(e) {
      if (e) limit = 120;
      const q = name.value.toLowerCase();
      const rows = all.filter(t => t.title.toLowerCase().includes(q) && (!state.value || t.state === state.value))
        .sort(sort.value === "size" ? (a, b) => b.size - a.size : sort.value === "added" ? (a, b) => (b.added ?? "").localeCompare(a.added ?? "") : (a, b) => a.title.localeCompare(b.title));
      grid.replaceChildren(rows.length ? h(".posters", {}, rows.slice(0, limit).map(t => h("button.film", { onclick: () => title(t.kind, t.id) }, poster(t), h("span.title", {}, t.title),
        stateOf(t.busy ? "downloading" : t.state), t.kind === "series" && t.total > 0 && h("span.dim.small.num", {}, ` ${t.have}/${t.total}`)))) : h("p.dim", {}, all.length ? "No titles match these filters." : "Nothing here yet. Search above to add something."),
        rows.length > limit ? h("p", {}, h("button", { onclick: () => { limit += 240; draw(); } }, `Show more (${rows.length - limit} left)`)) : "");
    }
    draw();
    return [h(".row.apart", {}, h("h1", {}, "Library"), h(".row", {}, Object.entries(KIND).map(([k, v]) => h("button", { class: k === libKind ? "chosen" : "", "aria-pressed": String(k === libKind), onclick: () => { libKind = k; location.hash === "#library" ? show() : location.hash = "library"; } }, v)))),
      h("section", {}, h(".row.filters", {}, name, state, sort)), h("section", {}, grid)];
  },
  async find(q) {
    const r = await api("GET", "search?q=" + encodeURIComponent(q));
    return [h("h1", {}, `Results for “${q}”`), Object.entries(KIND).map(([k, label]) => h("section", {}, h("h2", {}, label),
      !r[k].ok ? h("p.note", {}, r[k].error) : r[k].data.length ? h(".posters", {}, r[k].data.map(t => h("button.film", { onclick: () => t.id ? title(k, t.id) : add(t) }, poster(t), h("span.title", {}, t.title),
        h("span.dim.small", {}, `${t.year ?? ""} `), t.state && stateOf(t.busy ? "downloading" : t.state)))) : h("p.dim", {}, "Nothing found.")))];
  },
  async missing() {
    const m = await api("GET", "missing");
    const block = (k, label, row) => h("section", {}, h("h2", {}, label), !m[k].ok ? h("p.note", {}, m[k].error) : !m[k].data ? h("p.dim", {}, "Bazarr is not connected yet.") : [
      h("p.dim.small", {}, m[k].data.total > m[k].data.items.length ? `${m[k].data.total} in total, showing ${m[k].data.items.length}.` : `${m[k].data.total} in total.`),
      m[k].data.items.length > 0 && h("ul.list", {}, m[k].data.items.map(row))]);
    const video = i => h("li", {}, h(".grow", {}, h("strong", {}, i.title), h("p.dim.small", {}, i.detail, i.date && `, ${date(i.date)}`)),
      h("button", { onclick: () => releases(i.kind, i.title_id, i.episode_id ? { episode: i.episode_id } : {}, `${i.title} ${i.detail}`) }, "Manual search"));
    return [h("h1", {}, "Missing"), block("series", "Episodes", video), block("film", "Films", video),
      block("subtitles", "Subtitles", i => h("li", {}, h(".grow", {}, h("strong", {}, i.title), i.detail && h("p.dim.small", {}, i.detail)),
        i.languages.map(l => h("button", { onclick: act(() => api("POST", "subtitles", { kind: i.kind, id: i.id, series_id: i.series_id, code: l.code, forced: l.forced, hi: l.hi }), `Bazarr searched for ${l.name} subtitles.`) }, `Search ${l.name}${l.forced ? " (forced)" : l.hi ? " (HI)" : ""}`))))];
  },
  async downloads() {
    const [d, past] = await Promise.all([api("GET", "downloads"), api("GET", "downloads/history").catch(() => [])]), s = d.status;
    const act2 = (path, body) => act(async () => { await api("POST", path, body); show(); });
    const speeds = [0, 5, 10, 25, 50, 100], now = s && s.limit != null ? s.limit / 1024 : s ? null : 0;
    if (now != null && !speeds.includes(now)) speeds.push(now);
    return [h(".row.apart", {}, h("h1", {}, "Downloads"), s && h(".row", {},
        h("label.tick", {}, "Limit", h("select", { onchange: async e => { try { await api("POST", "downloads/limit", { kb: Math.round(e.target.value * 1024) }); toast("Limit changed."); } catch (x) { lost(x); } e.target.blur(); } },
          now == null && h("option", { value: "", selected: true, disabled: true }, "Different"), speeds.sort((a, b) => a - b).map(v => h("option", { value: v, selected: v === now }, v ? `${+v.toFixed(1)} MB/s` : "None")))),
        h("button.main", { onclick: act2(s.paused ? "downloads/resume" : "downloads/pause") }, s.paused ? "Resume all" : "Pause all"),
        !s.paused && s.some_paused && h("button", { onclick: act2("downloads/resume") }, "Resume all"))),
      h("section", {}, !d.ok && (d.connected || !s) && h("p.note", {}, d.error), errors(d.errors), s && h("p.dim.num", {}, s.paused ? `Paused, ${size(s.left)} to go` : `${pace(s.speed)}, ${size(s.left)} to go`),
        s?.downloaders > 1 && s.limit !== 0 && h("p.dim.small", {}, "The limit counts for each downloader separately."),
        d.rows.length ? h("ul.list", {}, d.rows.map(r => download(r, true))) : h("p.dim", {}, "The queue is empty.")),
      past.length > 0 && h("section", {}, h("h2", {}, "Finished"), h("ul.list", {}, past.map(p => h("li", {}, h(".grow", {}, p.name, h("p.small", { class: p.ok ? "dim" : "bad" }, p.ok ? date(p.date) : `Failed (${(p.status.split("/")[1] ?? p.status).toLowerCase()}), ${date(p.date)}`)), h("span.num.dim", {}, size(p.size))))))];
  },
  async torrents() {
    const vpn = await api("GET", "vpn"), on = vpn.state === "on";
    const [src, list] = await Promise.all([sources ??= api("GET", "browse/sources"), on ? api("GET", "torrents").catch(e => ({ error: e.message })) : null]);
    const out = [h(".row.apart", {}, h("h1", {}, "Torrents"), on && h(".row", {}, h("button", { onclick: () => limits(list?.status?.settings) }, "Limits"), h("button.main", { onclick: () => newTorrent() }, "Add torrent"))),
      h("section", {}, vpnBox(vpn))];
    if (on) out.push(h("section", {}, h("h2", {}, "Your torrents"), list.error ? h("p.note", {}, list.error) : [
      h("p.dim.num", {}, `${pace(list.status.down)} down, ${pace(list.status.up)} up`),
      list.rows.length ? h("ul.list", {}, list.rows.map(torrent)) : h("p.dim", {}, "Nothing here yet. Find something below, or add a link or file.")]));
    // the search box and results stay in place while the rest of the page refreshes
    browser.torrent ??= finder(src, "torrent");
    out.push(browser.torrent);
    return out;
  },
  async nzb() {
    const [src, d] = await Promise.all([sources ??= api("GET", "browse/sources"), api("GET", "nzb")]), s = d.status, ready = s.servers.length > 0;
    const set = body => act(async () => { await api("PUT", "nzb/settings", body); show(); });
    browser.usenet ??= finder(src, "usenet");
    return [h(".row.apart", {}, h("h1", {}, "NZB"), ready && h(".row", {}, h("button", { onclick: () => nzbLimits(s) }, "Limits"), h("button", { onclick: set({ paused: !s.paused }) }, s.paused ? "Resume all" : "Pause all"), h("button.main", { onclick: () => newNzb() }, "Add NZB"))),
      !ready ? h("section.empty", {}, h("h2", {}, "Add your Usenet provider"), h("p", {}, "Downloads always use SSL, with a checked certificate."), h("button.main", { onclick: () => editServer() }, "Add provider")) : h("section", {},
        s.problem && h("p.note", {}, s.problem), s.servers.filter(x => x.problem).map(x => h("p.note", {}, `${x.host}: ${x.problem}`)),
        h("p.dim.num", {}, s.paused ? `Paused, ${size(s.left)} to go` : `${pace(s.speed)}, ${size(s.left)} to go, ${size(s.free)} free`),
        d.rows.length ? h("ul.list", {}, d.rows.map(nzbJob)) : h("p.dim", {}, "Nothing here yet. Find something below, or add an NZB file."),
        d.elsewhere && h("p.dim.small", {}, `${one(d.elsewhere.count, "other download")} in ${d.elsewhere.client}. See `, h("a", { href: "#downloads" }, "Downloads"), ".")),
      browser.usenet];
  },
  async indexers(which) {
    const kind = NZB[which] ? which : "torrent", d = await api("GET", "indexers"), rows = d.rows.filter(x => x.protocol === kind);
    return [h(".row.apart", {}, h("h1", {}, kind === "torrent" ? "Torrent indexers" : "NZB indexers"), h(".row", {},
        d.prowlarr && h("button", { onclick: act(async () => { const { added } = await api("POST", "indexers/prowlarr"); toast(added ? `${one(added, "indexer")} added.` : "Nothing new in Prowlarr."); sources = null; browser = {}; show(); }) }, "Check Prowlarr"),
        kind === "usenet" && !d.rows.some(x => x.host === "api.nzbgeek.info") && h("button", { onclick: () => editIndexer("usenet", { geek: true }) }, "Add NZBGeek"), kind === "torrent" && h("button.main", { onclick: () => siteList(rows) }, "Add from list"), h("button", { class: kind === "torrent" ? "" : "main", onclick: () => editIndexer(kind) }, kind === "torrent" ? "Add by address" : "Add indexer"))),
      h("section", {}, 
        d.problem && h("p.note", {}, d.problem),
        rows.length ? h("ul.list", {}, rows.map(indexer)) : h("p.dim", {}, "No indexers yet."),
        kind === "torrent" && h("p.dim.small", {}, "The VPN choice is about searching and opening torrent files. The downloads themselves always go through the VPN."))];
  },
  async requests() {
    const [reqs, f] = await Promise.all([api("GET", "requests"), api("GET", "friends")]);
    const open = reqs.filter(r => r.status === "pending"), rest = reqs.filter(r => r.status !== "pending");
    const link = code => `${f.url || "http://ADDRESS:8701"}/#invite=${code}`;
    return [h("h1", {}, "Requests"),
      h("section", {}, open.length ? h(".stack", {}, open.map(ticket)) : h("p.dim", {}, "Nothing is waiting for you.")),
      rest.length > 0 && h("section", {}, h("h2", {}, "Handled"), h(".stack", {}, rest.map(ticket))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, "Friends"), h("button.main", { onclick: () => invite(f, link) }, "Invite a friend")),
        f.people.length ? h("ul.list", {}, f.people.map(friend)) : h("p.dim", {}, "No friends yet. Send someone an invitation."),
        f.invites.length > 0 && [h("h3", {}, "Open invitations"), h("ul.list", {}, f.invites.map(i => h("li", {}, h(".grow", {}, i.note || "Invitation", h("p.dim.small", {}, `Valid until ${date(i.expires * 1000)}`)),
          h("button", { onclick: () => showLink(link(i.code)) }, "Show link"), h("button.danger", { onclick: act(async () => { await api("DELETE", "friends/invite/" + i.code); show(); }) }, "Cancel"))))])];
  },
  async series() {
    const s = await api("GET", "series"), c = s.copying, busy = !!c && !c.ended, all = s.compared.same + s.compared.other + s.compared.only;
    const mode = (m, text) => act(async () => { await api("PUT", "series", { mode: m }); show(); }, text);
    const over = () => sure("Let Thuisbios do your series?", "Stop the Sonarr container right after this, otherwise both download the same episodes. Bazarr gets its series from Sonarr, so new episodes won't get subtitles from Bazarr any more. You can go back at any time.", "Switch to Thuisbios", async () => { await api("PUT", "series", { mode: "on" }); show(); });
    const copy = act(async () => { await api("POST", "series/copy"); show(); });
    const quality = h("select", { onchange: async e => { try { await api("PUT", "series", { profile: +e.target.value }); toast("Quality saved."); } catch (x) { lost(x); } } }, s.profiles.map(p => h("option", { value: p.id, selected: p.id === s.profile }, p.name)));
    const hours = h("input", { type: "number", min: 1, max: 720, step: 1, required: true, value: s.stalled });
    const days = h("input", { type: "number", min: 1, max: 365, step: 1, required: true, value: s.share_days });
    const state = { on: ["on", "Thuisbios does your series", "It looks for new episodes every 15 minutes and files them in your series folder."],
      trial: ["waiting", "Trial: Sonarr works, Thuisbios watches", "Thuisbios chooses what it would download and compares that with Sonarr. It doesn't download or change anything."],
      off: ["idle", s.sonarr_known ? "Sonarr does your series" : "Not in use", s.sonarr_known ? "Copy your list first, then start a trial." : "Switch to Thuisbios to follow series here."] }[s.mode];
    return [h("h1", {}, TITLES.series),
      h(".vpn", { class: state[0] }, h(".row.apart", {}, h("div", {}, h("h2", {}, state[1]), h("p", {}, state[2])),
          h(".row", {}, s.mode === "off" ? s.sonarr_known && h("button", { class: s.series ? "main" : "", disabled: !s.folder || !s.series || busy, onclick: mode("trial", "The trial has started.") }, "Start trial") : h("button", { onclick: mode("off") }, s.mode === "on" ? "Go back to Sonarr" : "Stop trial"),
            s.mode !== "on" && h("button", { class: s.mode === "trial" || !s.sonarr_known ? "main" : "", disabled: !s.folder || busy, onclick: over }, "Switch to Thuisbios"))),
        s.mode === "on" && s.sonarr && h("p.bad", {}, "Sonarr is still running. Stop its container, otherwise both download the same episodes."),
        s.mode === "trial" && h("dl.facts", {}, [["Same choice", s.compared.same], ["Another choice", s.compared.other], ["Only Sonarr took it", s.compared.only]].map(([k, v]) => h("div", {}, h("dt", {}, k), h("dd.num", {}, v)))),
        s.mode === "trial" && !all && h("p.small", {}, "This fills up as Sonarr finds new episodes. That can take a few days.")),
      !s.folder && h("section", {}, h("h2", {}, "Your series folder is missing"), h("p", {}, "Add this line under volumes in your compose file, with the folder that Sonarr uses now in front."), h("code.link", {}, "- /mnt/user/YOUR-SERIES-FOLDER:/series")),
      !s.indexers && h("section", {}, h("p.note", {}, "There is no indexer to search yet. Add one under Indexers.")),
      s.stuck.length > 0 && h("section", {}, h("h2", {}, "Downloaded, but not filed yet"), h("p.dim", {}, "Thuisbios tries again every half hour."), h("ul.list", {}, s.stuck.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small", {}, x.release), h("p.small.bad", {}, x.problem)),
        h(".row", {}, h("button", { onclick: act(async () => { await api("POST", "series/stuck/" + x.id); show(); }) }, "Try again"), h("button", { onclick: act(async () => { await api("POST", `queue/series/${x.id}/drop`, { retry: true }); show(); }, "Looking for another one.") }, "Find another")))))),
      s.doubles.length > 0 && h("section", {}, h(".row.apart", {}, h("h2", {}, "Double episodes"), h("button", { onclick: () => toBin(s.doubles) }, "Move all to the bin")),
        h("p.dim", {}, `Thuisbios uses another file for ${s.doubles.length === 1 ? "this episode" : "these episodes"}. The extra files take up ${size(s.doubles.reduce((n, x) => n + x.size, 0))}. Check the names first: a special version you want to keep can be in here too.`),
        h("details", {}, h("summary", {}, one(s.doubles.length, "extra file")), h("ul.list", {}, s.doubles.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small", {}, `Extra: ${x.path.split("/").pop()} (${size(x.size)})`), h("p.small.dim", {}, `In use: ${x.keep.split("/").pop()}`)), h("button", { onclick: () => toBin([x]) }, "Move to the bin")))))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, one(s.series, "series", "series") + " in Thuisbios"), s.sonarr_known && h("button", { class: s.mode === "off" && !s.series ? "main" : "", disabled: !s.folder || busy, onclick: copy }, s.series ? "Copy new ones from Sonarr" : "Copy list from Sonarr")),
        busy ? h("p", { role: "status" }, `Copying ${c.at} of ${c.total}. You can leave this page.`) : s.sonarr_known && h("p.dim", {}, "Copying only reads from Sonarr. Nothing there changes."),
        c?.skipped.length > 0 && h("details", {}, h("summary", {}, `${c.skipped.length} not copied`), h("ul.list", {}, c.skipped.map(x => h("li", {}, x)))),
        s.warnings.length > 0 && h("details", {}, h("summary", {}, `${s.warnings.length} with a warning`), h("ul.list", {}, s.warnings.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.title), h("p.small.dim", {}, x.warning)))))),
        h(".row.filters", {}, h("label", {}, "Quality for new series", quality))),
      h("section", {}, h("h2", {}, "Cleaning up torrents"), h("p.dim", {}, "Only for torrents that Thuisbios chose itself. If nothing comes in for this many hours, it deletes the torrent and looks for another one. After filing, a torrent is shared until it reaches your ratio, or for at most this many days. Then its files are deleted. Your library keeps its own copy."),
        h("form.row.filters", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "series", { stalled: +hours.value, share_days: +days.value }); toast("Limits saved."); } catch (x) { lost(x); } } }, h("label", {}, "Hours without progress", hours), h("label", {}, "Days to share at most", days), h("button", {}, "Save limits"))),
      h("section", {}, h("h2", {}, "What happened"), s.log.length ? h("ul.list", {}, s.log.map(x => h("li", {}, h(".grow", {}, h("strong", {}, [x.series, x.what].filter(Boolean).join(": ")), h("p.dim.small", {}, x.detail)), h("span.dim.small.num", {}, date(x.created * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" }))))) : h("p.dim", {}, "Nothing yet.")),
      h("section", {}, h("p.dim.small", {}, "Episode data comes from ", h("a", { href: "https://www.tvmaze.com", target: "_blank", rel: "noreferrer" }, "TVmaze"), " (CC BY-SA 4.0), scene numbering from ", h("a", { href: "https://thexem.info", target: "_blank", rel: "noreferrer" }, "TheXEM"), "."))];
  },
  async settings() {
    const [list, f, news, idx, home] = await Promise.all([api("GET", "connections"), api("GET", "friends"), api("GET", "nzb/servers"), api("GET", "indexers"), api("GET", "home")]);
    const geek = idx.rows.find(x => x.host === "api.nzbgeek.info");
    const url = h("input", { value: f.url, placeholder: "https://request.example.com" });
    return [h("h1", {}, "Settings"),
      h("section", {}, h("h2", {}, "Connected apps"), h("p.dim", {}, "In Sonarr, Radarr, Prowlarr and Bazarr the API key is under Settings, General."), await Promise.all(list.map(connection))),
      h("section", {}, h(".row.apart", {}, h("h2", {}, TITLES.series), h("button", { onclick: () => location.hash = "series" }, "Open")), h("p.dim", {}, "Let Thuisbios follow, find and file your series itself. You can try it next to Sonarr first.")),
      h("section", {}, h(".row.apart", {}, h("h2", {}, "Usenet"), h("button", { onclick: () => editServer() }, "Add provider")), h("p.dim", {}, "The first provider does the work. Others fill in what it doesn't have. Always over SSL."),
        h("ul.list", {}, news.map((x, i) => h("li", {}, h(".grow", {}, h("strong", {}, x.host), h("p.dim.small", {}, `SSL port ${x.port}, ${one(x.connections, "connection")}`)), h("button", { onclick: () => editServer(x, i) }, "Edit"),
            h("button.danger", { onclick: () => sure(`Remove ${x.host}?`, "Downloads that still need it will wait or fail.", "Remove", async () => { await api("DELETE", "nzb/servers/" + i); show(); }) }, "Remove"))),
          h("li", {}, h(".grow", {}, h("strong", {}, "NZBGeek"), h("p.dim.small", {}, "Searches for NZB files. Needs your API key.")), h("span", { class: geek ? "good" : "dim" }, geek ? "Connected" : "Not connected"), h("button", { onclick: () => editIndexer("usenet", { geek: true, id: geek?.id }) }, geek ? "Change key" : "Add key")))),
      h("section", {}, h("h2", {}, "Friends app"), h("p.dim", {}, "The address your friends use. It goes into invitation links."),
        h("form.row", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/address", { url: url.value }); toast("Address saved."); } catch (x) { lost(x); } } }, h("label.grow", {}, "Address", url), h("button", {}, "Save address"))),
      adminPart(f),
      homeName(home),
      logBox(),
      h("section", {}, h("h2", {}, "Your account"), h(".row", {}, h("button", { onclick: changePassword }, "Change password"), h("button", { onclick: async () => { await leave(); } }, `Log out (${me.user})`)))];
  },
};

let sources, browser = {};
const GEEK = "https://api.nzbgeek.info/api";
const VPN = { on: "Connected", connecting: "Connecting", waiting: "Not connected, trying again", off: "Turned off", unavailable: "Not available" };
function vpnBox(v) {
  const s = v.setup, flip = on => act(async () => { await api("POST", "vpn", { on }); show(); });
  const same = v.address && v.address === v.own;
  return h(".vpn", { class: v.state }, h(".row.apart", {}, h("div", {}, h("h2", {}, s.provider ? VPN[v.state] : "Set up your VPN first"),
      h("p", {}, v.state === "on" ? "Torrents only go through the VPN." : v.state === "unavailable" ? v.message : s.provider ? "The torrent client is off and stays off until the VPN works." : "Without a working VPN the torrent client doesn't run.")),
    v.state !== "unavailable" && h(".row", {}, s.provider && (s.on ? h("button", { onclick: flip(false) }, "Disconnect") : h("button.main", { onclick: flip(true) }, "Connect")),
      h("button", { class: s.provider ? "" : "main", onclick: () => setupVpn(s) }, s.provider ? "VPN settings" : "Set up VPN"))),
    v.message && v.state === "waiting" && h("p.bad", {}, v.message),
    v.state === "on" && h("dl.facts", {}, h("div", {}, h("dt", {}, "Others see"), h("dd.num", { class: same ? "bad" : "" }, v.address ?? "Checking")), h("div", {}, h("dt", {}, "Your own address"), h("dd.num", {}, v.own ?? "Checking")),
      h("div", {}, h("dt", {}, "Open port"), h("dd.num", {}, v.port ?? (v.port_error ? "None" : "None yet")))),
    same && h("p.bad", {}, "Both addresses are the same. Check that your VPN provider really changes your address."),
    v.port_error && h("p.small", {}, `${v.port_error} Downloading works without an open port, but may be slower.`));
}
function indexer(x) {
  const change = body => act(async () => { await api("PATCH", "indexers/" + x.id, body); sources = null; browser = {}; show(); });
  const how = !x.direct ? "Through Prowlarr for now, with Prowlarr's own connection" : x.home ? `${x.host}, on your own network` : x.vpn ? `${x.host}, through the VPN` : `${x.host}, your normal connection`;
  return h("li", {}, h(".grow", {}, h("strong", {}, x.name), h("p.dim.small", {}, how)), h("span", { class: x.on ? "good" : "dim" }, x.on ? "On" : "Off"),
    h(".row", {}, x.direct && !x.home && h("button", { onclick: change({ vpn: !x.vpn }) }, x.vpn ? "Don't use VPN" : "Use VPN"),
      !x.direct && x.protocol === "torrent" && !x.suggest && h("button", { onclick: () => siteList([]) }, "Find in the list"),
      !x.direct && x.suggest && h("button", { onclick: () => editIndexer(x.protocol, x) }, "Connect without Prowlarr"),
      h("button", { onclick: change({ on: !x.on }) }, x.on ? "Turn off" : "Turn on"),
      h("button.danger", { onclick: () => sure(`Remove ${x.name}?`, x.kind === "site" ? "You can add it again from the list." : x.direct ? "You need its address and key to add it again." : "It stays in Prowlarr itself.", "Remove", async () => { await api("DELETE", "indexers/" + x.id); sources = null; browser = {}; show(); }) }, "Remove")));
}
function homeName(s) {
  const now = s.setup, label = now && s.providers.find(p => p.id === now.provider).label;
  return h("section", {}, h(".row.apart", {}, h("h2", {}, "Internet address of your home"), h(".row", {}, h("button", { onclick: () => editHome(s) }, now ? "Edit" : "Set up"),
      now && h("button.danger", { onclick: () => sure("Stop updating this address?", `${s.host} stays at ${label}, but no longer follows your home when your address changes.`, "Stop", async () => { await api("DELETE", "home"); show(); }) }, "Remove"))),
    h("p.dim", {}, "Your provider can change the address of your home. With a fixed name, everything that comes in from outside keeps working."),
    now && h("ul.list", {}, h("li", {}, h(".grow", {}, h("strong", {}, s.host), h("p.dim.small", {}, s.ip ? `Points to ${s.ip}. Checked ${date(s.checked * 1000, { day: "numeric", month: "short", hour: "2-digit", minute: "2-digit" })}, and again every 5 minutes.` : "Not checked yet since the last start."), s.problem && h("p.small.bad", {}, s.problem)), h("span", { class: s.problem || !s.ip ? "dim" : "good" }, s.problem ? "Trying again" : s.ip ? "Up to date" : "Waiting")),
      s.friends && h("li", {}, h(".grow", {}, h("strong", {}, s.friends.host), h("p.dim.small", {}, s.friends.same ? "The address of your friends app points here as well." : `The address of your friends app doesn't point here yet. Give it a CNAME record to ${s.host}. A change can take a few hours.`)), h("span", { class: s.friends.same ? "good" : "dim" }, s.friends.same ? "Correct" : "Not yet"))));
}
function editHome(s) {
  const now = s.setup, error = h("p.bad", { role: "alert" }), go = h("button.main", {}, "Test and save"), rest = h(".stack"), which = h("select", {}, s.providers.map(p => h("option", { value: p.id, selected: p.id === now?.provider }, p.label))); let inputs;
  const draw = () => {
    const p = s.providers.find(x => x.id === which.value), mine = now?.provider === p.id;
    inputs = Object.fromEntries(p.fields.map(f => [f.id, h("input", { type: f.secret ? "password" : "text", autocomplete: "off", required: !(f.secret && mine), value: mine && !f.secret ? now.values[f.id] : "", placeholder: f.secret && mine ? "Saved" : "" })]));
    rest.replaceChildren(h("p.dim.small", {}, p.help), ...p.fields.map(f => h("label", {}, f.label + (f.after ? ` (the part before ${f.after})` : ""), inputs[f.id])));
  };
  which.addEventListener("change", draw); draw();
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("PUT", "home", { provider: which.value, values: Object.fromEntries(Object.entries(inputs).map(([k, i]) => [k, i.value])) }); d.close(); toast("Address works and is saved."); show(); }
    catch (x) { error.textContent = x.message; go.disabled = false; }
  } }, h("h2", {}, "Internet address of your home"), h("label", {}, "Provider", which), rest, error, h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
function siteList(have) {
  const box = h("div", {}, h("p.dim", { role: "status" }, "Getting the list")), find = h("input", { type: "search", placeholder: "Filter by name", "aria-label": "Filter by name" });
  const d = modal(h(".stack", {}, h(".row.apart", {}, h("h2", {}, "Add a torrent site"), h("button", { onclick: () => d.close() }, "Close")), find, box, h("p.dim.small", {}, "The list comes from the Prowlarr project, and Thuisbios renews it every day. Only public sites without a login.")));
  api("GET", "sites").then(all => {
    const names = have.filter(x => x.direct).map(x => x.name);
    const draw = () => { const q = find.value.toLowerCase(), rows = all.filter(x => (x.name + x.description).toLowerCase().includes(q));
      box.replaceChildren(rows.length ? h("ul.list", {}, rows.map(x => h("li", {}, h(".grow", {}, h("strong", {}, x.name), h("p.dim.small", {}, [x.language, x.description].filter(Boolean).join(", ")), x.guarded && h("p.small", {}, "Often blocks programs, so it may not work.")),
        names.includes(x.name) ? h("span.good", {}, "Added") : h("button", { onclick: () => { d.close(); addSite(x); } }, "Choose")))) : h("p.dim", {}, "No site with this name.")); };
    find.addEventListener("input", draw); draw();
  }).catch(e => box.replaceChildren(h("p.note", {}, e.message)));
}
function addSite(x) {
  const url = h("select", {}, x.links.map(l => h("option", { value: l }, l))), vpn = h("input", { type: "checkbox", checked: true }), error = h("p.bad", { role: "alert" }), go = h("button.main", {}, "Test and save");
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("POST", "sites", { site: x.id, url: url.value, vpn: vpn.checked }); d.close(); toast(`${x.name} works and is saved.`); sources = null; browser = {}; show(); }
    catch (err) { error.textContent = err.message; go.disabled = false; }
  } }, h("h2", {}, x.name), h("p.dim", {}, x.description), h("label", {}, "Address", url), h("p.dim.small", {}, "If one address doesn't work, another one may."), h("label.tick", {}, vpn, "Use the VPN for this site"), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
function editIndexer(protocol, x) {
  const name = h("input", { required: true, maxLength: 60, value: x?.geek ? "NZBGeek" : x?.name ?? "" }), url = h("input", { required: true, placeholder: "https://", value: x?.geek ? GEEK : x?.suggest ?? "", autocomplete: "off" }), key = h("input", { type: "password", autocomplete: "off" });
  const kind = h("select", {}, protocol === "usenet" ? h("option", { value: "newznab" }, "Newznab") : [h("option", { value: "torznab" }, "Torznab: can search"), h("option", { value: "rss" }, "RSS: a list of the latest")]);
  const vpn = h("input", { type: "checkbox", checked: protocol !== "usenet" }), keyed = h("label", {}, "API key", key), error = h("p.bad", { role: "alert" }), go = h("button.main", {}, "Test and save");
  kind.addEventListener("change", () => keyed.hidden = kind.value === "rss");
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api(x?.id ? "PUT" : "POST", "indexers" + (x?.id ? "/" + x.id : ""), { name: name.value.trim(), kind: kind.value, url: url.value, api_key: key.value.trim(), vpn: vpn.checked }); d.close(); toast("Indexer works and is saved."); sources = null; browser = {}; show(); }
    catch (err) { error.textContent = err.message; go.disabled = false; }
  } }, h("h2", {}, x?.geek ? "Add NZBGeek" : x ? `Connect ${x.name} without Prowlarr` : "Add indexer"), x?.geek ? h("p.dim", {}, "You find your API key on nzbgeek.info, in your account.") : x && h("p.dim", {}, "Prowlarr doesn't share API keys. You find yours on the indexer's own website, under your account."),
    h("label", {}, "Name", name), h("label", {}, "Type", kind), h("label", {}, "Address", url), keyed, h("label.tick", {}, vpn, "Use the VPN for this indexer"), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
async function setupVpn(s) {
  const kind = h("select", {}, [["pia", "Private Internet Access"], ["wireguard", "Another provider (WireGuard file)"]].map(([v, l]) => h("option", { value: v, selected: v === s.provider }, l)));
  const user = h("input", { value: s.username, autocomplete: "off", placeholder: "p1234567" }), pass = h("input", { type: "password", autocomplete: "off", placeholder: s.provider === "pia" && s.saved ? "Saved" : "" });
  const region = h("select", {}, h("option", { value: s.region }, "Loading locations")), file = h("textarea", { rows: 9, spellcheck: false, placeholder: s.provider === "wireguard" && s.saved ? "Saved. Paste a new file to replace it." : "[Interface]\nPrivateKey = …" });
  const port = h("input", { type: "number", min: 1024, max: 65535, value: s.keep_port ?? "", placeholder: "None" });
  const pia = h(".stack", {}, h("label", {}, "PIA username", user), h("label", {}, "PIA password", pass), h("label", {}, "Location", region), h("p.dim.small", {}, "Locations with an open port download and share faster.")),
    other = h(".stack", {}, h("label", {}, "WireGuard file", file), h("label", {}, "Forwarded port, if your provider gave you one", port));
  const pick = () => { pia.hidden = kind.value !== "pia"; other.hidden = !pia.hidden; };
  kind.addEventListener("change", pick); pick();
  const error = h("p.bad", { role: "alert" }), go = h("button.main", {}, "Save and connect");
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api("PUT", "vpn", { provider: kind.value, username: user.value, password: pass.value, region: region.value, config: file.value, keep_port: +port.value || null }); d.close(); toast("VPN saved. Connecting now."); show(); }
    catch (x) { error.textContent = x.message; go.disabled = false; }
  } }, h("h2", {}, "VPN settings"), h("label", {}, "Provider", kind), pia, other, h("p.dim.small", {}, "Kept on your server, like your API keys."), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, "Cancel"), s.provider && h("button.danger", { type: "button", onclick: () => { d.close(); sure("Remove the VPN?", "The torrent client is switched off. Your torrents and files stay.", "Remove", async () => { await api("DELETE", "vpn"); show(); }); } }, "Remove"))));
  try {
    const all = await api("GET", "vpn/regions"), want = s.region || "nl_amsterdam";
    region.replaceChildren(...all.map(r => h("option", { value: r.id, selected: r.id === want }, r.name + (r.ports ? ", with open port" : ""))));
  } catch (e) { region.replaceChildren(h("option", { value: s.region }, s.region || "Could not load the locations")); if (kind.value === "pia") error.textContent = e.message; }
}
const toBin = list => sure(`Move ${one(list.length, "extra file")} to the bin?`, "They stay in the bin for 30 days, and are deleted after that. The files in use stay where they are.", "Move to the bin", async () => {
  const { moved } = await api("POST", "series/doubles", { paths: list.map(x => x.path) });
  toast(`${one(moved, "file")} moved to the bin.`); show();
});
function torrent(t) {
  const part = t.size ? 100 * t.done / t.size : 0, item = a => act(async () => { await api("POST", `torrents/${t.hash}/${a}`); show(); });
  const stopped = ["paused", "done", "error"].includes(t.state), files = h("input", { type: "checkbox" });
  return h("li", {}, h(".grow", {}, h("strong", {}, t.name), h(".bar", { role: "progressbar", "aria-valuenow": Math.round(part), "aria-label": "Progress" }, h("i", { width: part + "%", class: part >= 100 ? "go" : "" })),
      h("p.dim.small.num", {}, [`${Math.floor(part)}% of ${size(t.size)}`, t.state, t.down > 0 && `${size(t.down)}/s down`, t.up > 0 && `${size(t.up)}/s up`, `${one(t.seeds, "seed")}, ${one(t.peers, "peer")}`, `ratio ${t.ratio}`, t.moving ? "moving to your folder for manual downloads" : t.kept ? "in your folder for manual downloads" : t.folder && `in ${t.folder}`].filter(Boolean).join(", ")), t.error && h("p.small.bad", {}, t.error)),
    h(".row", {}, h("button", { onclick: item(stopped ? "resume" : "pause") }, stopped ? (t.state === "done" ? "Share again" : "Resume") : "Pause"), t.state === "queued" && h("button", { onclick: item("top") }, "Move to top"),
      t.details && h("button", { onclick: () => pickFiles(t) }, "Files"),
      h("button.danger", { onclick: () => { const d = modal(h(".stack", {}, h("h2", {}, "Remove this torrent?"), h("p", {}, t.name), t.own ? h("p.dim", {}, "Its files are deleted too. Episodes that are already in your library stay.") : h("label.tick", {}, files, "Also delete the files. This can't be undone."),
        h(".row", {}, h("button.danger", { onclick: act(async () => { await api("DELETE", `torrents/${t.hash}?files=${files.checked}`); d.close(); show(); }, "Torrent removed.") }, "Remove"), h("button", { onclick: () => d.close() }, "Cancel")))); } }, "Remove")));
}
async function pickFiles(t) {
  try {
    const rows = await api("GET", `torrents/${t.hash}/files`), ticks = rows.map(f => h("input", { type: "checkbox", checked: f.wanted }));
    const d = modal(h(".stack", {}, h("h2", {}, "Files"), h("p.dim", {}, "Only ticked files are downloaded."), h(".row", {}, h("button", { onclick: () => ticks.forEach(x => x.checked = true) }, "All"), h("button", { onclick: () => ticks.forEach(x => x.checked = false) }, "None")),
      h("div", {}, rows.map((f, i) => h("label.tick.small", {}, ticks[i], h("span.grow", {}, f.path), h("span.dim.num", {}, size(f.size))))),
      h(".row", {}, h("button.main", { onclick: act(async () => { await api("PUT", `torrents/${t.hash}/files`, { wanted: rows.filter((_, i) => ticks[i].checked).map(f => f.index) }); d.close(); }, "Choice saved.") }, "Save choice"), h("button", { onclick: () => d.close() }, "Cancel"))));
  } catch (e) { lost(e); }
}
function newTorrent(found) {
  const magnet = h("input", { placeholder: "magnet:?xt=…", autocomplete: "off" }), file = h("input", { type: "file", accept: ".torrent,application/x-bittorrent" });
  const go = h("button.main", {}, "Start download"), error = h("p.bad", { role: "alert" });
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try {
      const body = {};
      if (found) body.ticket = found.ticket;
      else if (file.files[0]) body.file = await readFile(file.files[0]);
      else body.magnet = magnet.value.trim();
      await api("POST", "torrents", body); d.close(); toast("Torrent added."); show();
    } catch (x) { error.textContent = x.message ?? "This file can't be read."; go.disabled = false; }
  } }, h("h2", {}, found ? found.title : "Add torrent"), found ? h("p.dim", {}, [found.source, size(found.size), found.seeds != null && one(found.seeds, "seed")].filter(Boolean).join(", ")) : [h("label", {}, "Magnet link", magnet), h("label", {}, "Or a torrent file", file)],
    h("p.dim.small", {}, "Saved in Manual downloads."), error, h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
function limits(s) {
  if (!s) return;
  const n = (v, o) => h("input", { type: "number", min: 0, step: "any", value: v, ...o }), down = n(s.down_kb / 1024), up = n(s.up_kb / 1024), ratio = n(s.ratio), active = n(s.active, { min: 1, max: 100, step: 1 });
  const d = modal(h("form.stack", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "torrents/settings", { down_kb: Math.round(down.value * 1024), up_kb: Math.round(up.value * 1024), ratio: +ratio.value, active: +active.value }); d.close(); toast("Limits saved."); show(); } catch (x) { lost(x); } } },
    h("h2", {}, "Limits"), h("label", {}, "Download speed in MB/s (0 means no limit)", down), h("label", {}, "Upload speed in MB/s (0 means no limit)", up), h("label", {}, "Stop sharing at this ratio (0 means keep sharing)", ratio), h("label", {}, "Downloads at the same time", active),
    h(".row", {}, h("button.main", {}, "Save limits"), h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
let logFile = null;
function logBox() {
  const test = h("input", { type: "checkbox", checked: true }), said = h("p.small", { role: "status" }), out = h(".row", {});
  const ready = () => {
    if (!logFile) return;
    const url = URL.createObjectURL(logFile);
    said.className = "small"; said.textContent = `Ready: ${size(logFile.size)}.`;
    out.replaceChildren(h("a.button", { href: url, download: "huisbios-log.txt" }, "Save the log"),
      navigator.canShare?.({ files: [logFile] }) ? h("button", { onclick: () => navigator.share({ files: [logFile] }).catch(() => {}) }, "Share") : "");
  };
  const go = h("button", { onclick: async () => {
    go.disabled = true; said.className = "dim small"; said.textContent = test.checked ? "Testing the disks. This can take a minute." : "Making the log."; out.replaceChildren();
    try {
      const r = await fetch("/api/log?test=" + test.checked);
      if (!r.ok) throw new Error((await r.json().catch(() => ({}))).detail ?? "The log could not be made.");
      logFile = new File([await r.blob()], "huisbios-log.txt", { type: "text/plain" }); ready();
    } catch (x) { said.className = "bad small"; said.textContent = x.message; } finally { go.disabled = false; }
  } }, "Make log");
  ready();
  return h("section", {}, h("h2", {}, "Log"), h("p.dim", {}, `Shows what happened and how fast. It holds names of releases, but no passwords, keys or addresses. Version ${me.version ?? "unknown"}.`),
    h("label.tick", {}, test, "Test the speed of the disks too"), h(".row", {}, go), said, out);
}
const JOB = { queued: "waiting", checking: "checking if it's complete", downloading: "downloading", waiting: "downloaded, waiting until another one is checked and unpacked", paused: "paused", verifying: "checking the files", repairing: "repairing", unpacking: "unpacking", done: "finished", failed: "failed" };
function nzbJob(j) {
  const busy = ["checking", "verifying", "repairing", "unpacking"].includes(j.state), ended = ["done", "failed"].includes(j.state) && !j.filing, part = busy ? j.stage : j.size ? 100 * j.done / j.size : 0;
  const item = a => act(async () => { await api("POST", `nzb/${j.id}/${a}`); show(); });
  return h("li", {}, h(".grow", {}, h("strong", {}, j.name), !ended && !j.filing && h(".bar", { role: "progressbar", "aria-valuenow": Math.round(part), "aria-label": "Progress" }, h("i", { width: part + "%", class: ["verifying", "repairing", "unpacking"].includes(j.state) ? "go" : "" })),
      h("p.dim.small.num", {}, j.filing ? "downloaded, not in your series folder yet" : j.state === "done" ? `${size(j.size)}, saved in ${j.result.startsWith("/") ? "your folder for manual downloads: " + j.result.split("/").pop() : j.result}` : [`${Math.floor(part)}%${busy ? "" : ` of ${size(j.size)}`}`, JOB[j.state], j.lost > 0 && `${one(j.lost, "part")} damaged or missing`].filter(Boolean).join(", ")),
      j.message && h("p.small", { class: j.state === "failed" ? "bad" : "" }, j.message),
      j.state === "failed" && j.place === "Manual downloads" && h("p.dim.small", {}, "You started this one yourself, so nothing else is tried.")),
    h(".row", {}, j.state === "failed" ? [h("button", { onclick: item("retry") }, "Try again"), j.verdict?.state === "broken" && h("button", { onclick: item("force") }, "Download anyway")]
      : !ended && ["queued", "checking", "downloading", "paused"].includes(j.state) && [h("button", { onclick: item(j.state === "paused" ? "resume" : "pause") }, j.state === "paused" ? "Resume" : "Pause"), j.state === "queued" && h("button", { onclick: item("top") }, "Move to top")],
      h("button", { class: ended ? "" : "danger", onclick: ended ? act(async () => { await api("DELETE", "nzb/" + j.id); show(); }) : () => sure("Remove this download?", j.name, "Remove", async () => { await api("DELETE", "nzb/" + j.id); show(); }) }, ended ? "Clear" : "Remove")));
}
const VERDICT = { complete: v => ["good", `Complete: all ${v.parts} parts are there.`], repairable: v => ["", `${v.missing} of ${v.parts} parts are missing, but it can be repaired.`],
  unclear: v => ["", `${v.missing} of ${v.parts} parts are missing. The names are disguised, so it's unclear if it can be repaired.`], broken: v => ["bad", `Broken: ${v.missing} of ${v.parts} parts are missing, more than can be repaired.`] };
const readFile = f => new Promise((ok, no) => { const r = new FileReader(); r.onload = () => ok(r.result.split(",")[1] ?? ""); r.onerror = () => no(new Error("This file can't be read.")); r.readAsDataURL(f); });
function newNzb(found) {
  const file = h("input", { type: "file", accept: ".nzb", required: !found }), pass = h("input", { autocomplete: "off", placeholder: "Usually not needed" }), said = h("p", { role: "status" });
  const go = h("button.main", {}, "Start download"), look = h("button", { type: "button", onclick: () => run("nzb/check", v => { const [c, t] = VERDICT[v.state](v); said.className = c; said.textContent = t; }) }, "Check first");
  const run = async (path, then) => {
    if (!found && !file.files[0]) return file.reportValidity();
    go.disabled = look.disabled = true; said.className = "dim"; said.textContent = path.endsWith("check") ? "Asking the news server for every part." : "";
    try { then(await api("POST", path, found ? { ticket: found.ticket, password: pass.value } : { file: await readFile(file.files[0]), name: file.files[0].name, password: pass.value })); }
    catch (x) { said.className = "bad"; said.textContent = x.message; } finally { go.disabled = look.disabled = false; }
  };
  const d = modal(h("form.stack", { onsubmit: e => { e.preventDefault(); run("nzb", () => { d.close(); toast("NZB added."); show(); }); } }, h("h2", {}, found ? found.title : "Add NZB"),
    found ? h("p.dim", {}, [found.source, size(found.size), found.date && date(found.date)].filter(Boolean).join(", ")) : h("label", {}, "NZB file", file), h("label", {}, "Password of the archive", pass),
    h("p.dim.small", {}, "Saved in Manual downloads."), said, h(".row", {}, go, look, h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
function nzbLimits(s) {
  const speed = h("input", { type: "number", min: 0, step: "any", value: s.limit_kb / 1024 }), pre = h("input", { type: "checkbox", checked: s.precheck });
  const d = modal(h("form.stack", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "nzb/settings", { limit_kb: Math.round(speed.value * 1024), precheck: pre.checked }); d.close(); toast("Limits saved."); show(); } catch (x) { lost(x); } } },
    h("h2", {}, "Limits"), h("label", {}, "Download speed in MB/s (0 means no limit)", speed), h("label.tick", {}, pre, "Check a sample of an NZB before downloading it (slower to start)"), h(".row", {}, h("button.main", {}, "Save limits"), h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
function editServer(x, index) {
  const f = { host: h("input", { required: true, value: x?.host ?? "", placeholder: "news.example.com", autocomplete: "off" }), port: h("input", { type: "number", required: true, min: 1, max: 65535, value: x?.port ?? 563 }), username: h("input", { value: x?.username ?? "", autocomplete: "off" }),
    password: h("input", { type: "password", autocomplete: "off", placeholder: x ? "Saved" : "" }), connections: h("input", { type: "number", required: true, min: 1, max: 100, value: x?.connections ?? 20 }) };
  const label = { host: "Server", port: "SSL port", username: "Username", password: "Password", connections: "Connections" }, error = h("p.bad", { role: "alert" }), go = h("button.main", {}, "Test and save");
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try { await api(x ? "PUT" : "POST", "nzb/servers" + (x ? "/" + index : ""), { host: f.host.value.trim(), port: +f.port.value, username: f.username.value.trim(), password: f.password.value, connections: +f.connections.value }); d.close(); toast("Provider works and is saved."); show(); }
    catch (err) { error.textContent = err.fields?.includes("host") ? "Enter only the server's name, like news.example.com" : err.message; go.disabled = false; }
  } }, h("h2", {}, x ? x.host : "Add Usenet provider"), Object.entries(f).map(([k, i]) => h("label", {}, label[k], i)), h("p.dim.small", {}, "Your provider tells you how many connections you may use."), error, h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
function finder(src, protocol) {
  const box = h("div"), q = h("input", { type: "search", placeholder: "Leave empty to browse the latest", "aria-label": protocol === "torrent" ? "Search torrents" : "Search NZB files" });
  const from = h("select", { "aria-label": "Indexer" }, h("option", { value: "all" }, "All indexers"), src[protocol].map(x => h("option", { value: x.id }, x.name)));
  const cat = h("select", { "aria-label": "Category" }, h("option", { value: "" }, "Everything"), src.categories.map(c => h("option", { value: c }, c[0].toUpperCase() + c.slice(1))));
  const sort = h("select", { "aria-label": "Order", onchange: () => draw() }, h("option", { value: "" }, "As found"), protocol === "torrent" ? h("option", { value: "seeds" }, "Most seeds") : h("option", { value: "grabs" }, "Most downloaded"), h("option", { value: "size" }, "Largest first"), h("option", { value: "date" }, "Newest first"));
  let rows = null, errors = [];
  const draw = () => {
    if (!rows) return;
    const k = sort.value, list = k ? [...rows].sort((a, b) => k === "date" ? (b.date ?? "").localeCompare(a.date ?? "") : (b[k] ?? -1) - (a[k] ?? -1)) : rows;
    box.replaceChildren(...errors.map(e => h("p.note", {}, e)), list.length ? h("ul.list", {}, list.map(r => h("li", {}, h(".grow", {}, h("strong", {}, r.title), h("p.dim.small.num", {}, [size(r.size), r.seeds != null && `${one(r.seeds, "seed")}, ${r.leeches ?? 0} downloading`, r.grabs != null && protocol === "usenet" && `${r.grabs} downloads`, r.locked && "password", r.date && date(r.date), r.source].filter(Boolean).join(", "))),
      h("button", { onclick: () => protocol === "torrent" ? newTorrent(r) : newNzb(r) }, "Download")))) : h("p.dim", {}, "Nothing found."));
  };
  const go = h("button.main", {}, "Search");
  return h("section", {}, h(".row.apart", {}, h("h2", {}, protocol === "torrent" ? "Find torrents" : "Find NZB files"), h("a", { href: "#indexers/" + protocol }, "Indexers")),
    !src[protocol].length ? h("p.dim", {}, "Add an indexer first, or connect Prowlarr in Settings to bring yours in.") : h("form.row.filters", { onsubmit: async e => {
      e.preventDefault(); go.disabled = true; box.replaceChildren(h("p.dim", { role: "status" }, "Searching. This can take a minute."));
      try { ({ items: rows, errors } = await api("GET", "browse?" + new URLSearchParams({ source: from.value, q: q.value, category: cat.value, protocol }))); draw(); } catch (x) { if (x.status === 401) start(); box.replaceChildren(h("p.note", {}, x.message)); } finally { go.disabled = false; }
    } }, q, from, cat, sort, go), box);
}
function programme(c) {
  const days = new Map(), today = new Date().toDateString();
  for (const i of c.items) { const k = new Date(i.date).toDateString(); days.set(k, [...(days.get(k) ?? []), i]); }
  const tomorrow = new Date(Date.now() + 864e5).toDateString();
  return [errors(c.errors), days.size ? h("dl.programme", {}, [...days].map(([k, items]) => [
    h("dt", { class: k === today ? "now" : "" }, k === today ? "Today" : k === tomorrow ? "Tomorrow" : date(k, { weekday: "long" }), h("span", {}, date(k, { day: "numeric", month: "long" }))),
    h("dd", {}, items.map(i => h(".show", {}, h("span.num.dim", {}, i.kind === "film" ? "Film" : new Date(i.date).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })),
      h("div", {}, h("strong", {}, i.title), h(".dim.small", {}, i.detail, i.have && h("span.good", {}, " In library"))))))]))
    : h("p.dim", {}, "Nothing is scheduled in the next seven days.")];
}
function download(r, tools) {
  const part = r.size ? 100 * (1 - r.left / r.size) : 0, item = a => act(async () => { await api("POST", `downloads/item/${r.id}/${a}`); show(); });
  const drop = retry => async () => { await api("POST", `queue/${r.kind}/${r.queue_id}/drop`, { retry }); show(); };
  const label = r.labels.length > 1 ? `${r.labels[0]} and ${r.labels.length - 1} more` : r.labels[0];
  return h("li", {}, h(".grow", {}, h("strong", {}, label ?? r.release), label && h("p.dim.small", {}, r.release),
      h(".bar", { role: "progressbar", "aria-valuenow": Math.round(part), "aria-label": "Progress" }, h("i", { width: part + "%", class: r.state === "unpacking" ? "go" : "" })),
      h("p.dim.small.num", {}, `${Math.round(part)}% of ${size(r.size)}, ${r.state}${r.id != null && r.client ? ` in ${r.client}` : ""}`, r.detail && ` (${r.detail})`), r.problems.map(p => h("p.small.bad", {}, p))),
    tools && r.own && h("button", { onclick: () => location.hash = r.client === "NZB" ? "nzb" : "torrents" }, `Open ${r.client}`),
    tools && !r.own && h(".row", {}, r.id != null && r.state !== "unpacking" && [h("button", { onclick: item(r.state === "paused" ? "resume" : "pause") }, r.state === "paused" ? "Resume" : "Pause"), h("button", { onclick: item("top") }, "Move to top")],
      r.queue_id != null && h("button", { onclick: () => sure("Find a different release?", `This removes “${r.release}”, blocks it and searches again.`, "Remove and search again", drop(true)) }, "Try another"),
      h("button.danger", { onclick: () => sure("Remove this download?", r.release, "Remove", r.queue_id != null ? drop(false) : async () => { await api("POST", `downloads/item/${r.id}/delete`); show(); }) }, "Remove")));
}
function ticket(r) {
  const open = r.status === "pending";
  return h("article.ticket", { class: open ? "open" : "" }, poster(r),
    h(".body", {}, h("h3", {}, r.title), h("p.dim.small", {}, [r.kind === "film" ? "Film" : "Series", r.year, r.kind === "series" && SCOPE[r.scope]].filter(Boolean).join(", ")),
      h("p.small", {}, `For ${r.people.join(", ") || "a removed friend"}, ${date(r.created * 1000)}`), r.reason && h("p.small", {}, `Reason: ${r.reason}`)),
    h(".stub", {}, open ? [h("button.main", { onclick: act(async () => { try { await api("POST", `requests/${r.id}/approve`, {}); } finally { show(); } }, `${r.title} approved.`) }, "Approve"),
      h("button", { onclick: () => decide(r) }, "More options")] : stateOf(r.progress)));
}
async function placement(kind) {
  const o = await api("GET", "options/" + kind);
  const profile = h("select", {}, o.profiles.map(p => h("option", { value: p.id, selected: p.id === o.profile }, p.name)));
  const folder = h("select", {}, o.folders.map(f => h("option", { value: f.path, selected: f.path === o.folder }, f.free ? `${f.path} (${size(f.free)} free)` : f.path)));
  return { fields: [h("label", {}, "Quality", profile), h("label", {}, "Folder", folder)], value: () => ({ profile: +profile.value || null, folder: folder.value || null }) };
}
const scopes = v => h("select", {}, Object.entries(SCOPE).map(([k, l]) => h("option", { value: k, selected: k === v }, l)));
async function decide(r) {
  try {
    const p = await placement(r.kind), scope = scopes(r.scope), reason = h("input", { maxLength: 300, placeholder: "Your friend sees this" });
    const d = modal(h(".stack", {}, h("h2", {}, r.title), h("p", {}, r.overview), r.kind === "series" && h("label", {}, "Seasons", scope), p.fields,
      h("button.main", { onclick: act(async () => { await api("POST", `requests/${r.id}/approve`, { ...p.value(), scope: r.kind === "series" ? scope.value : null }); d.close(); show(); }, `${r.title} approved.`) }, "Approve"),
      h("label", {}, "Reason for declining (optional)", reason),
      h(".row", {}, h("button.danger", { onclick: act(async () => { await api("POST", `requests/${r.id}/decline`, { reason: reason.value }); d.close(); show(); }, "Request declined.") }, "Decline"), h("button", { onclick: () => d.close() }, "Close"))));
  } catch (e) { lost(e); }
}
async function add(t) {
  try {
    const p = await placement(t.kind), scope = scopes("all");
    const d = modal(h(".stack", {}, h(".head", {}, poster(t), h(".stack", {}, h("h2", {}, t.title), h("p.dim", {}, t.year ?? ""), h("p.small", {}, t.overview))),
      t.kind === "series" && h("label", {}, "Seasons", scope), p.fields,
      h(".row", {}, h("button.main", { onclick: act(async () => { await api("POST", "library/" + t.kind, { ref: t.ref, scope: scope.value, ...p.value() }); d.close(); show(); }, `${t.title} added. The search has started.`) }, "Add and search"), h("button", { onclick: () => d.close() }, "Cancel"))));
  } catch (e) { lost(e); }
}
async function title(kind, id) {
  let t; try { t = await api("GET", `library/${kind}/${id}`); } catch (e) { return lost(e); }
  const files = h("input", { type: "checkbox" });
  const season = s => {
    const eps = t.episodes.filter(e => e.season === s.number).sort((a, b) => b.number - a.number);
    return h("details", {}, h("summary", {}, s.number ? `Season ${s.number}` : "Specials", h("span.dim.num", {}, `  ${s.have}/${s.total}${s.monitored ? "" : ", not followed"}`)),
      h(".row", {}, h("button", { onclick: act(async () => { await api("PUT", `library/series/${id}/season/${s.number}`, { on: !s.monitored }); d.close(); title(kind, id); }) }, s.monitored ? "Stop following" : "Follow and search"),
        h("button", { onclick: () => releases(kind, id, { season: s.number }, `${t.title} season ${s.number}`) }, "Manual search")),
      h("ul.eps", {}, eps.map(e => h("li", {}, h("span.num.dim", {}, e.number), h("span", {}, e.title, h("span.small", { class: e.have ? "good" : "dim" }, e.have ? "  In library" : e.date ? `  ${date(e.date)}` : "")),
        h("button.plain", { onclick: () => releases(kind, id, { episode: e.id }, `${t.title} S${s.number}E${e.number}`) }, "Manual search")))));
  };
  const d = modal(h(".stack", {}, h(".head", {}, poster(t), h(".stack", {}, h("h2", {}, t.title), h("p.dim", {}, [t.year, size(t.size)].filter(Boolean).join(", ")), stateOf(t.busy ? "downloading" : t.state))), h("p", {}, t.overview),
    h(".row", {}, h("button.main", { onclick: act(() => api("POST", `library/${kind}/${id}/search`, {}), "Search started.") }, kind === "film" ? "Search now" : "Search all missing"),
      (kind === "film" || t.own) && h("button", { onclick: () => releases(kind, id, {}, t.title) }, "Manual search"), h("button", { onclick: () => d.close() }, "Close")),
    t.own && h("label", {}, "Quality", h("select", { onchange: async e => { try { await api("PUT", "series/" + id, { profile: +e.target.value }); toast("Quality saved."); } catch (x) { lost(x); } } }, t.own.profiles.map(p => h("option", { value: p.id, selected: p.id === t.own.profile }, p.name)))),
    t.own && h("label", {}, "Language", h("select", { onchange: async e => { try { await api("PUT", "series/" + id, { language: e.target.value }); toast("Language saved."); } catch (x) { lost(x); } } },
      [["", `Original version${t.own.language ? ` (${t.own.language})` : ""}`], ...t.own.languages.filter(l => l !== t.own.language).map(l => [l, l]), ["any", "Any language"]].map(([k, v]) => h("option", { value: k, selected: k === t.own.wanted_language }, v)))),
    kind === "series" && h("div", {}, [...t.seasons].sort((a, b) => (b.number || -1) - (a.number || -1)).map(season)),
    h("details", {}, h("summary.bad", {}, "Remove from library"), h("label.tick", {}, files, t.own ? "Also remove the files. They stay in the bin for 30 days." : "Also delete the files. This can't be undone."),
      h("button.danger", { onclick: act(async () => { await api("DELETE", `library/${kind}/${id}?files=${files.checked}`); d.close(); show(); }, `${t.title} removed.`) }, "Remove"))));
}
async function releases(kind, id, where, name) {
  const box = h("div", {}, h("p.dim", { role: "status" }, "Asking all indexers. This can take a minute."));
  const d = modal(h(".stack", {}, h(".row.apart", {}, h("h2", {}, name), h("button", { onclick: () => d.close() }, "Close")), box));
  try {
    const { rows, errors: wrong } = await api("GET", `library/${kind}/${id}/releases?` + new URLSearchParams(where));
    const both = new Set(rows.map(r => r.protocol)).size > 1, list = h("div"); let limit = 60;
    const type = h("select", { "aria-label": "Type", onchange: () => draw() }, [["", "NZB and torrents"], ["usenet", "Only NZB"], ["torrent", "Only torrents"]].map(([k, v]) => h("option", { value: k }, v)));
    const order = h("select", { "aria-label": "Order", onchange: () => draw() }, [["", "Best first"], ["size", "Largest first"], ["small", "Smallest first"], ["seeders", "Most seeders"], ["age", "Newest first"]].map(([k, v]) => h("option", { value: k }, v)));
    const by = { size: (a, b) => b.size - a.size, small: (a, b) => a.size - b.size, seeders: (a, b) => (b.seeders ?? -1) - (a.seeders ?? -1), age: (a, b) => a.age - b.age };
    const draw = more => {
      if (!more) limit = 60;
      const found = rows.filter(r => !type.value || r.protocol === type.value); if (order.value) found.sort(by[order.value]);
      list.replaceChildren(found.length ? h("ul.list", {}, found.slice(0, limit).map(r => h("li", {}, h(".grow", {}, h("strong.small", {}, r.title),
        h("p.dim.small", {}, [r.protocol === "torrent" ? "Torrent" : "NZB", r.quality, size(r.size), one(r.age, "day") + " old", r.indexer, r.languages.join(" and "), r.seeders != null && `${r.seeders} seeders`].filter(Boolean).join(", ")), r.why.map(w => h("p.small.bad", {}, w))),
        h("button", { class: r.ok ? "main" : "", onclick: act(async () => { await api("POST", `library/${kind}/grab`, { guid: r.guid, indexer_id: r.indexer_id }); d.close(); }, "Sent to the downloader.") }, r.ok ? "Download" : "Download anyway")))) : h("p.dim", {}, "No releases found."),
        found.length > limit ? h("button", { onclick: () => { limit += 100; draw(true); } }, `Show more (${found.length - limit} left)`) : "");
    };
    box.replaceChildren(...errors(wrong).filter(Boolean), rows.length ? h(".row.filters", {}, both && type, order) : "", list); draw();
  } catch (e) { box.replaceChildren(h("p.note", {}, e.message)); }
}
function appUpdates(a) {
  const code = h("input", { type: "password", autocomplete: "off", required: true });
  return h(".stack", {}, h("h3", {}, "App updates"),
    a.version ? h("p.dim", {}, `Phones with an older version are offered ${a.version}. New versions come along when you update the server.`)
      : !a.there ? h("p.dim", {}, "This version of the server has no app update in it.")
      : [h("p.dim", {}, "Enter the code you got with the app. You do this once. After that, new versions of the app come along when you update the server."),
        h("form.row", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/app", { code: code.value }); toast("The app can update itself now."); show(); } catch (x) { lost(x); } } },
          h("label.grow", {}, "Update code", code), h("button", {}, "Save code"))]);
}
function adminPart(f) {
  const [near, far] = f.admin_addresses.concat("", ""), home = h("input", { value: near || location.origin, inputMode: "url" }), away = h("input", { value: far, inputMode: "url", placeholder: "http://100.101.102.103:8700" });
  return h("section.stack", {}, h("h2", {}, "Admin part in the Android app"), h("p.dim", {}, "The app shows it only when it can reach one of these addresses, so at home or over your VPN. Who may see it is under Requests, Friends, Edit."),
    h("form.row", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/admin", { urls: [home.value, away.value] }); toast("Addresses saved."); show(); } catch (x) { lost(x); } } },
      h("label.grow", {}, "Address at home", home), h("label.grow", {}, "Tailscale address (optional)", away), h("button", {}, "Save addresses")),
    !near && h("p.small", {}, "Not saved yet."), appUpdates(f.app));
}
function friend(p) {
  const put = (body, text) => act(async () => { await api("PUT", "friends/" + p.id, body); show(); }, text);
  return h("li", {}, h(".grow", {}, h("strong", {}, p.name), h("p.dim.small", {}, [p.active ? null : "Blocked", p.weekly_limit ? `${p.used} of ${p.weekly_limit} used this week` : `${p.used} this week, no limit`, p.auto_approve ? "approved automatically" : null, p.admin ? "admin" : null].filter(Boolean).join(", "))),
    h("button", { onclick: () => {
      const auto = h("input", { type: "checkbox", checked: !!p.auto_approve }), limit = h("input", { type: "number", min: 0, max: 100, value: p.weekly_limit }), own = h("input", { type: "checkbox", checked: !!p.admin }), pass = h("input", { type: "password", autocomplete: "new-password", minLength: 10 });
      const d = modal(h("form.stack", { onsubmit: async e => { e.preventDefault(); try { await api("PUT", "friends/" + p.id, { auto_approve: auto.checked, weekly_limit: +limit.value, admin: own.checked, ...(pass.value && { password: pass.value }) }); d.close(); toast("Changes saved."); show(); } catch (x) { lost(x); } } },
        h("h2", {}, p.name), h("label.tick", {}, auto, "Approve requests automatically"), h("label", {}, "Requests per week (0 means no limit)", limit), h(".stack", {}, h("label.tick", {}, own, "Admin"),
          h("p.dim.small", {}, "Can do everything here that you can, also for other friends, settings and removing files. Logs in with the same name and password, and sees this part in the Android app whenever it can be reached. Works on your wifi or over Tailscale.")), h("label", {}, "New password (leave empty to keep the current one)", pass),
        h(".row", {}, h("button.main", {}, "Save changes"), h("button", { type: "button", onclick: () => d.close() }, "Cancel"),
          h("button.danger", { type: "button", onclick: () => { d.close(); sure(`Remove ${p.name}?`, "This removes the account and any requests that are still waiting.", "Remove friend", async () => { await api("DELETE", "friends/" + p.id); show(); }); } }, "Remove friend"))));
    } }, "Edit"), h("button", { onclick: put({ active: !p.active }, p.active ? `${p.name} is blocked.` : `${p.name} can log in again.`) }, p.active ? "Block" : "Unblock"));
}
function invite(f, link) {
  const note = h("input", { maxLength: 60, placeholder: "Who is it for?" }), auto = h("input", { type: "checkbox" }), limit = h("input", { type: "number", min: 0, max: 100, value: 5 });
  const d = modal(h("form.stack", { onsubmit: async e => { e.preventDefault(); try { const { code } = await api("POST", "friends/invite", { note: note.value, auto_approve: auto.checked, weekly_limit: +limit.value }); d.close(); show(); showLink(link(code)); } catch (x) { lost(x); } } },
    h("h2", {}, "Invite a friend"), !f.url && h("p.note", {}, "Set the friends app address in Settings first, so the link is correct."), h("label", {}, "Note for yourself", note), h("label", {}, "Requests per week (0 means no limit)", limit), h("label.tick", {}, auto, "Approve requests automatically"),
    h(".row", {}, h("button.main", {}, "Create link"), h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
function showLink(url) {
  const d = modal(h(".stack", {}, h("h2", {}, "Invitation link"), h("p.dim", {}, "Works once, for seven days. Send it only to the person it's for."), h("code.link", {}, url),
    h(".row", {}, navigator.clipboard && h("button.main", { onclick: act(() => navigator.clipboard.writeText(url), "Link copied.") }, "Copy link"), h("button", { onclick: () => d.close() }, "Close"))));
}
function changePassword() {
  const field = (auto, min) => h("input", { type: "password", required: true, autocomplete: auto, minLength: min });
  const current = field("current-password", 1), fresh = field("new-password", 10), again = field("new-password", 10);
  const error = h("p.bad", { role: "alert" }), go = h("button.main", {}, "Change password");
  const d = modal(h("form.stack", { onsubmit: async e => {
    e.preventDefault(); error.textContent = "";
    if (fresh.value !== again.value) return error.textContent = "The new passwords aren't the same.";
    go.disabled = true;
    try { await api("PUT", "password", { current: current.value, new: fresh.value }); d.close(); toast("Password changed. Other devices are logged out."); }
    catch (x) { if (x.status === 401) { d.close(); start(); } error.textContent = x.message; go.disabled = false; }
  } }, h("h2", {}, "Change password"), h("input", { hidden: true, autocomplete: "username", value: me.user }), h("label", {}, "Current password", current), h("label", {}, "New password (at least 10 characters)", fresh), h("label", {}, "New password again", again), error,
    h(".row", {}, go, h("button", { type: "button", onclick: () => d.close() }, "Cancel"))));
}
async function connection(c) {
  const eng = c.engines.find(e => e.id === c.config.engine) ?? c.engines[0], on = !!c.config.url;
  const example = { series: 8989, film: 7878, indexers: 9696, downloader: 6789, subtitles: 6767 }[c.role];
  const f = { url: h("input", { required: true, value: c.config.url ?? "", placeholder: `http://192.168.1.10:${example}` }) };
  for (const n of eng.needs.slice(1)) f[n] = h("input", { type: n === "username" ? "text" : "password", autocomplete: "off", value: c.config[n] ?? "", placeholder: c.saved.includes(n) ? "Saved" : "" });
  let place;
  if (on && (c.role === "series" || c.role === "film")) place = await placement(c.role).catch(() => null);
  const go = h("button", { class: on ? "" : "main" }, on ? "Save and test" : "Connect");
  return h(".conn", {}, h(".row.apart", {}, h("h3", {}, eng.label), h("span", { class: on ? "good" : "dim" }, on ? "Connected" : "Not connected")),
    h("form", { onsubmit: async e => {
      e.preventDefault(); go.disabled = true;
      try { const r = await api("PUT", "connections/" + c.role, { engine: eng.id, ...Object.fromEntries(Object.entries(f).map(([k, i]) => [k, i.value.trim()])), ...(place?.value() ?? {}) }); sources = null; browser = {}; toast(`${eng.label} ${r.version} connected.`); show(); }
      catch (x) { lost(x); go.disabled = false; }
    } }, Object.entries(f).map(([k, i]) => h("label", {}, { url: "Address", api_key: "API key", username: "Username", password: "Password" }[k], i)), place?.fields.map((x, i) => (x.firstChild.data = i ? "Default folder" : "Default quality", x)),
      h(".row", {}, go, on && h("button.plain", { type: "button", onclick: () => sure(`Disconnect ${eng.label}?`, `${eng.label} itself keeps running and nothing in it changes.`, "Disconnect", async () => { await api("DELETE", "connections/" + c.role); show(); }) }, "Disconnect"))));
}
addEventListener("hashchange", () => { document.querySelectorAll("dialog").forEach(d => d.close()); show(); });
shell(); start();
