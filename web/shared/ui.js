// Small helpers for both apps. Text always goes in as text, never as HTML.
export function h(tag, props = {}, ...children) {
  const [name, ...classes] = tag.split(".");
  const el = document.createElement(name || "div");
  if (classes.length) el.className = classes.join(" ");
  for (const [k, v] of Object.entries(props ?? {})) {
    if (v == null || v === false) continue;
    if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
    else if (k === "class") el.className += " " + v;
    else if (k === "width") el.style.width = v;
    else if (k in el && !["list", "role", "spellcheck"].includes(k)) el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  el.append(...children.flat(9).filter(c => c != null && c !== false).map(c => c instanceof Node ? c : String(c)));
  return el;
}
export const $ = s => document.querySelector(s);

// The Android app has this header itself, above its tabs.
export const inApp = / Thuisbios\//.test(navigator.userAgent);
document.documentElement.classList.toggle("in-app", inApp);
export const logo = name => h("span.logo", {}, h("span.name", {}, name));

// The language: what this person chose, otherwise that of the device. A page has one language from start to end, so a change loads it again.
// In the Android app both parts share one choice, see Language in MainActivity.kt.
const both = window.ThuisbiosApp;
const kept = () => { try { return (both ? both.lang() : localStorage.getItem("lang")) ?? ""; } catch { return ""; } };
export const lang = kept() || (navigator.language?.startsWith("nl") ? "nl" : "en");
export const locale = { en: "en-GB", nl: "nl-NL" }[lang];
document.documentElement.lang = lang;
function use(code) {
  if (both) return both.use(code);            // the app opens both parts again
  try { localStorage.setItem("lang", code); } catch { return; }
  if (kept() === code) location.reload();
}
// After logging in: the choice of this account, perhaps made on another device
export async function follow(me) {
  const other = both?.other();                // chosen in the other part of the app
  if (other != null) {
    await api("PUT", "language", { lang: other }).then(() => { both.done(); me.lang = other; }, () => {});
  } else if (me.lang !== kept()) use(me.lang);
}
export const chooser = (me, device, lost) => h("select", { onchange: async e => {
  try { await api("PUT", "language", { lang: e.target.value }); use(e.target.value); } catch (x) { lost(x); }
} }, [["", device], ["en", "English"], ["nl", "Nederlands"]].map(([k, v]) => h("option", { value: k, selected: k === me.lang, lang: k || null }, v)));

let translate = x => x;                       // for what the server says; the admin part has a list for it
export const translator = f => translate = f;

export class ApiError extends Error {
  constructor(status, body) {
    const d = body?.detail;
    const text = typeof d === "string" ? d : Array.isArray(d) ? d.map(x => x.msg).join(". ") : "Something went wrong.";
    super(translate(text));
    this.status = status; this.text = text; this.code = body?.code; this.fields = Array.isArray(d) ? d.map(x => x.loc?.at(-1)) : [];
  }
}
export async function api(method, path, body) {
  let r;
  asking++;
  try {
    r = await fetch("/api/" + path, { method, headers: { "x-app": "huisbios", ...(body ? { "content-type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined });
  } catch { throw new ApiError(0, { detail: "No connection to the server.", code: "offline" }); } finally { asking--; }
  newest = r.headers.get("x-build") ?? newest;
  const data = await r.json().catch(() => null);
  if (!r.ok) throw new ApiError(r.status, data);
  return data;
}
export function toast(text, bad = false) {
  $(".toast")?.remove();
  const t = h("div.toast", { role: bad ? "alert" : "status", class: bad ? "bad" : "" }, text);
  (document.querySelector("dialog[open]") ?? document.body).append(t);
  setTimeout(() => t.remove(), bad ? 7000 : 3500);
}
// Whether a series gets more episodes: the words, and a small mark for on its poster
export const AIRING = {
  continuing: { en: "Continuing", nl: "Loopt nog" }[lang], ended: { en: "Ended", nl: "Afgelopen" }[lang],
  undecided: { en: "May or may not return", nl: "Nog niet bekend of er meer komt" }[lang], upcoming: { en: "Not started yet", nl: "Nog niet begonnen" }[lang],
};
const DRAWN = {
  continuing: '<path d="M18.5 9A7 7 0 1 0 19 13.5" fill="none"/><path d="M19.5 4.5V10H14" fill="none"/>',
  ended: '<path d="M6.5 21V4" fill="none"/><path d="M6.5 4.5h11l-2.5 4 2.5 4h-11z" fill="currentColor"/>',
  undecided: '<path d="M8.5 8.8a3.6 3.6 0 1 1 5.2 3.2c-1.2.7-1.7 1.3-1.7 2.8" fill="none"/><path d="M12 19.2h.01" fill="none"/>',
  upcoming: '<circle cx="12" cy="12" r="8" fill="none"/><path d="M12 7.5V12l3.5 2" fill="none"/>',
};
export function airingMark(kind) {
  const x = h("span.airing", { class: kind, role: "img", "aria-label": AIRING[kind], title: AIRING[kind] });
  x.innerHTML = `<svg viewBox="0 0 24 24" aria-hidden="true" stroke="currentColor" stroke-width="2.6" stroke-linecap="round" stroke-linejoin="round">${DRAWN[kind]}</svg>`;
  return x;
}
export function poster(item) {
  const box = h("span.poster", {}, item.title);
  if (item.poster) box.append(h("img", { src: item.poster, alt: "", loading: "lazy", referrerPolicy: "no-referrer", onerror: e => e.target.remove() }));
  if (AIRING[item.airing]) box.append(airingMark(item.airing));
  return box;
}
export function modal(...content) {
  const d = h("dialog", {}, content);
  d.addEventListener("close", () => d.remove());
  d.addEventListener("click", e => { if (e.target === d) d.close(); });
  document.body.append(d);
  d.showModal();
  return d;
}
export const shell = () => { if ("serviceWorker" in navigator) navigator.serviceWorker.register("/sw.js").catch(() => {}); };

// After an update the server has newer files than a page that was still open. That page loads itself again, once nobody is busy with it.
const mine = document.documentElement.dataset.build, typed = new Map();          // field → whether nothing is lost with it: a search, or a form that was sent
let newest = mine, asking = 0, active = performance.now(), asked = active, tried = -Infinity;
for (const e of ["pointerdown", "pointermove", "keydown", "wheel", "touchmove", "scroll"]) addEventListener(e, () => { active = performance.now(); }, { capture: true, passive: true });
addEventListener("input", e => { active = performance.now(); typed.set(e.target, e.target.type === "search" || !e.target.form); }, true);
addEventListener("submit", e => { for (const x of e.target.elements) if (typed.has(x)) typed.set(x, true); }, true);
function busy() {
  const still = (performance.now() - active) / 1000;
  for (const x of typed.keys()) if (!x.isConnected || x.type !== "checkbox" && !x.value) typed.delete(x);
  if (asking || $("[data-picking]") && still < 1800 || still < 60 && !document.hidden || $("dialog[open], .toast") || [...typed.values()].includes(false)) return true;
  // someone may still be reading what they opened or searched for
  return still < 300 && (typed.size > 0 || Boolean($("#main details[open]")));
}
async function fresh() {
  const now = performance.now();
  if (now - asked > 60000 && !document.hidden) { asked = now; await api("GET", "build").catch(() => {}); }
  if (newest === mine || busy() || now - tried < 60000) return;
  tried = now;
  // only when the new page is really there, so it can never keep loading
  const page = await fetch("/", { cache: "reload" }).then(r => r.ok ? r.text() : "", () => "");
  if (page.includes(`data-build="${newest}"`) && !busy()) location.reload();
}
if (mine) {
  setInterval(fresh, 5000);
  document.addEventListener("visibilitychange", () => { if (!document.hidden) { asked = -Infinity; fresh(); } });
}
