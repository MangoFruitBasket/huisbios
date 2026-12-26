// The admin part in Dutch. The English sentence is the key, both for the texts of this page (T) and for what the server says (S).
import { lang, translator } from "/shared/ui.js";
import { PAGE, SERVER } from "./nl.js";

const nl = lang === "nl";
const fill = (text, values) => { let i = 0; return text.replace(/\{(\d?)\}/g, (_, n) => values[n === "" ? i++ : +n]); };

/** T("Cancel") or T`${n} waiting`. After a | comes only what tells two meanings of a word apart. */
export function T(text, ...values) {
  const key = typeof text === "string" ? text : text.join("{}");
  return fill(nl && PAGE[key] || key.split("|")[0], values);
}

const escape = s => s.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
// {} is anything, {w} one word, {s} something that is translated itself
const PATTERNS = !nl ? [] : Object.keys(SERVER).filter(k => /\{\w?\}/.test(k)).sort((a, b) => b.length - a.length).map(k =>
  [new RegExp("^" + k.split(/(\{\w?\})/).map(p => ({ "{}": "(.+?)", "{w}": "(\\S+)", "{s}": "(.+)" })[p] ?? escape(p)).join("") + "$", "s"), k.match(/\{\w?\}/g), SERVER[k]]);

/** What the server says. A sentence that isn't in the list, such as one of Sonarr itself, stays as it is. */
export function S(text) {
  if (!nl || typeof text !== "string" || !text) return text;
  if (SERVER[text]) return SERVER[text];
  for (const [r, holes, to] of PATTERNS) {
    const m = r.exec(text);
    if (m) return fill(to, m.slice(1).map((v, i) => holes[i] === "{s}" ? S(v) : v));
  }
  const parts = text.split(/(?<=\.) (?=[A-Z])/);            // several sentences
  if (parts.length > 1) return parts.map(S).join(" ");
  const at = text.indexOf(": ");                              // a name in front
  return at > 0 ? text.slice(0, at + 2) + S(text.slice(at + 2)) : text;
}
translator(S);
