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

export class ApiError extends Error {
  constructor(status, body) {
    const d = body?.detail;
    super(typeof d === "string" ? d : Array.isArray(d) ? d.map(x => x.msg).join(". ") : "Something went wrong.");
    this.status = status; this.code = body?.code; this.fields = Array.isArray(d) ? d.map(x => x.loc?.at(-1)) : [];
  }
}
export async function api(method, path, body) {
  let r;
  try {
    r = await fetch("/api/" + path, { method, headers: { "x-app": "huisbios", ...(body ? { "content-type": "application/json" } : {}) },
      body: body ? JSON.stringify(body) : undefined });
  } catch { throw new ApiError(0, { detail: "No connection to the server.", code: "offline" }); }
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
export function poster(item) {
  const box = h("span.poster", {}, item.title);
  if (item.poster) box.append(h("img", { src: item.poster, alt: "", loading: "lazy", referrerPolicy: "no-referrer", onerror: e => e.target.remove() }));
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
