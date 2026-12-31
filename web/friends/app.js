import { h, $, api, toast, poster, modal, shell, logo, inApp, lang, locale, follow, chooser, AIRING } from "/shared/ui.js";

const TEXT = {
  en: {
    login: "Log in", logout: "Log out", name: "Name", password: "Password", newpass: "Choose a password (at least 10 characters)",
    join: "Create account", welcome: "You're invited", joinText: "Create an account to request films and series.", noAccount: "No account yet? Ask for an invitation link.",
    openApp: "Open in the app", haveApp: "Do you have the Android app?", inAlready: n => `You're logged in as ${n}. To use this invitation, log out and open the link again.`,
    find: "What do you want to watch?", hint: "Search for a film or series", none: "Nothing found. Check the spelling or try the original title.",
    failed: "Part of the search isn't working right now, so results may be missing.", mine: "Your requests", fresh: "New on the server", results: "Search results",
    noRequests: "You haven't asked for anything yet. Search for a title to start.", ask: "Request", askAgain: "Request again", askRest: "Request the rest", withdraw: "Withdraw", language: "Language", device: "Same as this device", close: "Close",
    season: n => n ? `Season ${n}` : "Specials", episodes: n => n === 1 ? "1 episode" : `${n} episodes`, of: (a, b) => `${a} of ${b} ready`, loading: "Loading episodes", loadingFilm: "Loading",
    ready: "Ready to watch", airs: d => `Airs ${d}`, aired: d => `Aired ${d}`, looking: d => `Aired ${d}, being searched for`, noDate: "Date not known yet", next: "Next episode", noNext: "No date known for a next episode.",
    dates: { cinema: "In cinemas", digital: "Digital release", disc: "Disc release" }, noInfo: "The details can't be loaded right now.",
    tell: "Let us know when you've finished watching.", finish: "Finished watching", finished: "Finished", unfinish: "Not finished after all",
    asked: "Requested", film: "Film", series: "Series", seasons: n => n === 1 ? "1 season" : `${n} seasons`, which: "Which seasons?",
    all: "All seasons", first: "Only the first season", last: "Only the latest season", reason: "Reason",
    quota: (u, l) => l ? `${Math.max(l - u, 0)} of ${l} requests left this week` : "",
    state: { available: "Ready to watch", partial: "Partly available", downloading: "Downloading", wanted: "Being searched for", unreleased: "Not released yet",
      pending: "Waiting for approval", approved: "Approved", declined: "Declined", removed: "File deleted" },
    error: { already_there: "This is already on the server or on its way.", already_asked: "You already asked for this.", limit: "You've used all your requests for this week.",
      not_found: "This title can't be found right now.", invite: "This invitation was used or has expired. Ask for a new one.", name_taken: "That name is taken. Choose another.",
      decided: "This request was already handled.", offline: "No connection to the server.", 401: "That name and password don't match.", 429: "Too many attempts. Wait a while and try again.",
      422: "Use a name of 2 to 40 characters and a password of at least 10.", 502: "The server can't search right now. Try again later.", other: "Something went wrong. Try again." },
  },
  nl: {
    login: "Inloggen", logout: "Uitloggen", name: "Naam", password: "Wachtwoord", newpass: "Kies een wachtwoord (minstens 10 tekens)",
    join: "Account maken", welcome: "Je bent uitgenodigd", joinText: "Maak een account om films en series aan te vragen.", noAccount: "Nog geen account? Vraag om een uitnodigingslink.",
    openApp: "Openen in de app", haveApp: "Heb je de Android-app?", inAlready: n => `Je bent ingelogd als ${n}. Log uit en open de link opnieuw om deze uitnodiging te gebruiken.`,
    find: "Wat wil je kijken?", hint: "Zoek een film of serie", none: "Niets gevonden. Controleer de spelling of probeer de originele titel.",
    failed: "Een deel van het zoeken werkt nu niet, dus er kunnen resultaten ontbreken.", mine: "Jouw aanvragen", fresh: "Nieuw op de server", results: "Zoekresultaten",
    noRequests: "Je hebt nog niets aangevraagd. Zoek een titel om te beginnen.", ask: "Aanvragen", askAgain: "Opnieuw aanvragen", askRest: "Vraag de rest aan", withdraw: "Intrekken", language: "Taal", device: "Zoals dit apparaat", close: "Sluiten",
    season: n => n ? `Seizoen ${n}` : "Specials", episodes: n => n === 1 ? "1 aflevering" : `${n} afleveringen`, of: (a, b) => `${a} van ${b} klaar`, loading: "Afleveringen laden", loadingFilm: "Laden",
    ready: "Klaar om te kijken", airs: d => `Te zien vanaf ${d}`, aired: d => `Uitgezonden op ${d}`, looking: d => `Uitgezonden op ${d}, wordt gezocht`, noDate: "Datum nog niet bekend", next: "Volgende aflevering", noNext: "Nog geen datum bekend voor een volgende aflevering.",
    dates: { cinema: "In de bioscoop", digital: "Digitaal uit", disc: "Op schijf uit" }, noInfo: "De details kunnen nu niet worden geladen.",
    tell: "Laat het weten als je klaar bent met kijken.", finish: "Klaar met kijken", finished: "Uitgekeken", unfinish: "Toch niet klaar",
    asked: "Aangevraagd", film: "Film", series: "Serie", seasons: n => n === 1 ? "1 seizoen" : `${n} seizoenen`, which: "Welke seizoenen?",
    all: "Alle seizoenen", first: "Alleen het eerste seizoen", last: "Alleen het nieuwste seizoen", reason: "Reden",
    quota: (u, l) => l ? `Nog ${Math.max(l - u, 0)} van ${l} aanvragen deze week` : "",
    state: { available: "Klaar om te kijken", partial: "Deels beschikbaar", downloading: "Wordt gedownload", wanted: "Wordt gezocht", unreleased: "Nog niet uit",
      pending: "Wacht op goedkeuring", approved: "Goedgekeurd", declined: "Afgewezen", removed: "Bestand verwijderd" },
    error: { already_there: "Deze staat al op de server of is onderweg.", already_asked: "Je hebt deze al aangevraagd.", limit: "Je aanvragen voor deze week zijn op.",
      not_found: "Deze titel is nu niet te vinden.", invite: "Deze uitnodiging is gebruikt of verlopen. Vraag om een nieuwe.", name_taken: "Die naam is al bezet. Kies een andere.",
      decided: "Deze aanvraag is al afgehandeld.", offline: "Geen verbinding met de server.", 401: "Die naam en dat wachtwoord kloppen niet samen.", 429: "Te veel pogingen. Wacht even en probeer het opnieuw.",
      422: "Gebruik een naam van 2 tot 40 tekens en een wachtwoord van minstens 10.", 502: "De server kan nu niet zoeken. Probeer het later opnieuw.", other: "Er ging iets mis. Probeer het opnieuw." },
  },
};
const t = TEXT[lang];
const say = e => t.error[e.code] ?? t.error[e.status] ?? t.error.other;
const root = $("#root");
const stateOf = s => h("span.state", { class: s }, t.state[s] ?? s);
let me, seq = 0, timer;

async function start() {
  try { me = await api("GET", "state"); }
  catch (e) { return root.replaceChildren(h("main.gate", {}, h("p", {}, say(e)))); }
  document.title = me.name;
  const code = new URLSearchParams(location.hash.slice(1)).get("invite");
  if (me.user) { await follow(me); if (code) history.replaceState(null, "", "/"); home(); if (code) toast(t.inAlready(me.user), true); } else gate(code);
}

// An invitation normally opens in the app by itself. For when it opened in the browser anyway; the app's own pages say "wv".
const appLink = code => /Android/.test(navigator.userAgent) && !/; wv\)/.test(navigator.userAgent) && location.protocol === "https:" &&
  `intent://${location.host}/#invite=${encodeURIComponent(code)}#Intent;scheme=https;package=nl.thuisbios.app;S.browser_fallback_url=${encodeURIComponent(location.href)};end`;

function gate(code) {
  const app = code && appLink(code);
  const name = h("input", { required: true, autocomplete: "username", minLength: code ? 2 : 1, maxLength: 40 });
  const pass = h("input", { required: true, type: "password", autocomplete: code ? "new-password" : "current-password", minLength: code ? 10 : 1 });
  const error = h("p.bad", { role: "alert" });
  const go = h("button.main", {}, code ? t.join : t.login);
  root.replaceChildren(h("main.gate", {}, h("form", { onsubmit: async e => {
    e.preventDefault(); go.disabled = true; error.textContent = "";
    try {
      await api("POST", code ? "join" : "login", { name: name.value.trim(), password: pass.value, ...(code && { code }) });
      history.replaceState(null, "", "/"); start();
    } catch (x) { error.textContent = say(x); go.disabled = false; }
  } }, code && !inApp && h("div", {}, logo(me.name)), h("h1", {}, code ? t.welcome : inApp ? t.login : logo(me.name)), code && h("p.dim", {}, t.joinText),
    h("label", {}, t.name, name), h("label", {}, code ? t.newpass : t.password, pass), error, go,
    !code && h("p.dim.small", {}, t.noAccount), app && h("p.dim.small", {}, t.haveApp + " ", h("a", { href: app }, t.openApp)))));
}

function home() {
  const input = h("input", { type: "search", placeholder: t.hint, autocomplete: "off", enterKeyHint: "search", oninput: () => { clearTimeout(timer); timer = setTimeout(find, 450); } });
  root.replaceChildren(h("header.mast", {}, logo(me.name),
    h("button.plain", { onclick: async () => { await api("POST", "logout").catch(() => {}); start(); } }, `${t.logout} (${me.user})`)),
  h(".wrap", {}, h("div", {},
      h("form.find", { role: "search", onsubmit: e => { e.preventDefault(); clearTimeout(timer); find(); input.blur(); } }, h("label", {}, t.find, input)),
      h("p.dim.small", { id: "quota" })),
    h("main", { id: "main" }, h("div", { id: "results" }), h("div", { id: "home" })),
    h("footer", {}, h("label.tick.small", {}, t.language, chooser(me, t.device, lost)))));
  showQuota(me.quota); fill();
}
const showQuota = q => { me.quota = q; $("#quota").textContent = t.quota(q.used, q.limit); };
const lost = e => { if (e.status === 401) start(); else toast(say(e), true); };

async function find() {
  const q = $(".find input").value.trim(), mine = ++seq;
  $("#home").hidden = q.length > 1;
  if (q.length < 2) return $("#results").replaceChildren();
  try {
    const r = await api("GET", "search?q=" + encodeURIComponent(q));
    if (mine !== seq) return;
    $("#results").replaceChildren(h("section", {}, h("h2", {}, t.results), r.failed && h("p.note", {}, t.failed),
      r.items.length ? h(".posters", {}, r.items.map(card)) : h("p.dim", { role: "status" }, t.none)));
  } catch (e) { if (mine === seq) lost(e); }
}
const card = i => h("button.film", { onclick: () => open(i) }, poster(i), h("span.title", {}, i.title),
  h("span.dim.small", {}, `${t[i.kind]} ${i.year ?? ""} `), (i.asked || i.state) && stateOf(i.asked ? "pending" : i.state));

const date = d => new Date(d).toLocaleDateString(locale, { day: "numeric", month: "short", year: "numeric" });
const later = e => e.date && new Date(e.date) > new Date();
const airing = e => e.have ? h("span.small.good", {}, t.ready) : h("span.small.dim", {}, !e.date ? t.noDate : (later(e) ? t.airs : e.wanted ? t.looking : t.aired)(date(e.date)));
function season(s, x) {
  const eps = x.episodes.filter(e => e.season === s.number).sort((a, b) => b.number - a.number);
  const name = [t.season(s.number), h("span.dim.small", {}, "  " + (x.state ? t.of(s.have, s.total) : t.episodes(s.total)))];
  return eps.length ? h("details", {}, h("summary", {}, name), h("ul.eps", {}, eps.map(e => h("li", {}, h("span.num.dim", {}, e.number), h("span", {}, h("div", {}, e.title), airing(e)))))) : h("p", {}, name);
}
function details(x) {
  if (x.kind === "film") return x.state === "available" ? [] : Object.entries(x.dates).map(([k, v]) => h("p", {}, `${t.dates[k]}: ${date(v)}`));
  const next = x.episodes.filter(e => e.season && !e.have && later(e)).sort((a, b) => new Date(a.date) - new Date(b.date))[0];
  return [h("p", {}, next ? [h("strong", {}, t.next + ": "), `S${next.season}E${next.number}, ${date(next.date)}`] : x.episodes.length ? t.noNext : ""),
    h("div", {}, [...x.per_season].sort((a, b) => (b.number || -1) - (a.number || -1)).map(s => season(s, x)))];
}

// mine: one of your own requests, so there is nothing left to ask
function open(i, mine = false) {
  // fixed: another app on the server takes care of it, so there is nothing to ask
  const can = !mine && !i.asked && !i.fixed && ["partial", "wanted", null, undefined].includes(i.state);
  const scope = h("select", {}, ["all", "first", "last"].map(s => h("option", { value: s }, t[s])));
  const pick = can && !i.state && i.kind === "series" && i.seasons > 1;
  const go = h("button.main", { onclick: async () => {
    go.disabled = true;
    try {
      const r = await api("POST", "requests", { kind: i.kind, ref: i.ref, scope: pick ? scope.value : i.scope || "all" });
      d.close(); toast(t.asked); showQuota(r.quota); $(".find input").value = ""; find(); fill(); scrollTo(0, 0);
    } catch (e) { go.disabled = false; lost(e); }
  } }, i.state === "partial" ? t.askRest : t.ask);
  const more = h(".stack", { "aria-live": "polite" }, h("p.dim", {}, i.kind === "film" ? t.loadingFilm : t.loading));
  const facts = x => [t[i.kind], i.year, AIRING[x.airing], i.kind === "series" && i.seasons ? t.seasons(i.seasons) : null].filter(Boolean).join(", "), line = h("p.dim", {}, facts(i));
  api("GET", "title/" + i.ref).then(x => { line.textContent = facts(x); more.replaceChildren(...details(x).flat()); }, e => { if (e.status === 401) { d.close(); start(); } else more.replaceChildren(h("p.dim", {}, e.status === 429 ? say(e) : t.noInfo)); });
  const d = modal(h(".stack", {}, h(".head", {}, poster(i), h(".stack", {}, h("h2", {}, i.title),
      line,
      (i.asked || i.state) && stateOf(i.asked ? "pending" : i.state))),
    !mine && i.fixed && i.state !== "available" && h("p.note", {}, t.error.already_there),
    h("p", {}, i.overview), pick && h("label", {}, t.which, scope),
    h(".row", {}, can && go, h("button", { onclick: () => d.close() }, t.close)), more));
}

async function fill() {
  try {
    const [mine, fresh] = await Promise.all([api("GET", "requests"), api("GET", "new")]);
    if (!$("#home")) return;
    $("#home").replaceChildren(
      h("section", {}, h("h2", {}, t.mine), mine.some(canFinish) && h("p.dim.tell", {}, t.tell), mine.length ? h(".stack", {}, mine.map(ticket)) : h("p.dim", {}, t.noRequests)),
      fresh.length ? h("section", {}, h("h2", {}, t.fresh), h(".posters", {}, fresh.map(card))) : "");
  } catch (e) { lost(e); }
}
// Saying you're finished with something you asked for, or taking that back
async function watched(e, r, done) {
  e.target.disabled = true;
  try { await api("PUT", `requests/${r.id}/watched`, { done }); } catch (x) { lost(x); }
  fill();
}
// there is something to watch, and they haven't said they're done with it
const canFinish = r => !r.done && ["available", "partial"].includes(r.progress);
// what was deleted can be asked for again, so it opens like a title that isn't there
const look = r => r.progress === "removed" ? open({ ...r, state: null }) : open({ ...r, state: r.progress }, true);
const ticket = r => h("article.ticket", {}, poster(r),
  h(".body", {}, h("h3", {}, h("button.peek", { onclick: () => look(r) }, r.title)), h("p.dim.small", {}, [t[r.kind], r.year, r.scope !== "all" && t[r.scope]].filter(Boolean).join(", ")),
    r.reason && h("p.small", {}, `${t.reason}: ${r.reason}`)),
  h(".stub", {}, r.done ? h("span.state.available", {}, t.finished) : stateOf(r.progress),
    r.done ? h("button.plain", { onclick: e => watched(e, r, false) }, t.unfinish)
      : canFinish(r) && h("button", { onclick: e => watched(e, r, true) }, t.finish),
    r.progress === "removed" && h("button", { onclick: () => look(r) }, t.askAgain),
    r.progress === "pending" && h("button", { onclick: async e => {
    e.target.disabled = true;
    try { showQuota((await api("DELETE", "requests/" + r.id)).quota); } catch (x) { lost(x); }
    fill();
  } }, t.withdraw)));

addEventListener("hashchange", start);
setInterval(() => { if (!document.hidden && $("#home") && !$("#home").hidden && !$("dialog")) fill(); }, 60000);
shell(); start();
