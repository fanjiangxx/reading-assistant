const key = "reading-desk-v1";
export const defaults = Object.freeze({
  left: 264, right: 372, hideLeft: false, hideRight: false, focus: false,
  font: "serif", size: 18, line: 1.9, theme: "paper"
});
const limits = {left:[208,400], right:[312,520], size:[14,24], line:[1.5,2.3]};
const options = {font:["serif","sans"], theme:["paper","white","night"]};
const clamp = (n, min, max) => Math.min(max, Math.max(min, n));

function sanitize(data) {
  const clean = {...defaults};
  for (const [name, fallback] of Object.entries(defaults)) {
    const value = data?.[name];
    if (typeof value !== typeof fallback) continue;
    if (options[name] && !options[name].includes(value)) continue;
    if (limits[name]) {
      const [min, max] = limits[name];
      const scaled = name === "line" ? value * 10 : value;
      if (!Number.isInteger(scaled) || value < min || value > max) continue;
    }
    clean[name] = value;
  }
  return clean;
}

export function readPrefs(storage) {
  try { return sanitize(JSON.parse((storage || localStorage).getItem(key))); }
  catch { return {...defaults}; }
}

export function savePrefs(storage, prefs) {
  try {
    (storage || localStorage).setItem(key, JSON.stringify(sanitize(prefs)));
    return true;
  } catch { return false; }
}

export function panel(view, tab, width) {
  if (view === "library") return view;
  return width < 1024 ? tab : "all";
}

export function toggleFocus(prefs) {
  prefs.focus = !prefs.focus;
}

export function fit(prefs, width) {
  const left = prefs.hideLeft || prefs.focus ? 0 : prefs.left;
  const right = prefs.hideRight || prefs.focus ? 0 : prefs.right;
  const budget = Math.max(520, width - 432);
  const l = Math.min(left, budget - (right ? 312 : 0));
  return {left:l, right:Math.min(right, budget - l)};
}

export function maxWidth(side, prefs, width) {
  const other = side === "left" ? "right" : "left";
  return Math.max(limits[side][0], Math.min(limits[side][1], width - 432 - fit(prefs, width)[other]));
}

export function bindDivider(el, side, prefs, width, paint, save) {
  const direction = side === "left" ? 1 : -1;
  const min = limits[side][0];
  const max = () => maxWidth(side, prefs, width());
  const current = () => fit(prefs, width())[side];
  let drag = null;
  function resize(value) {
    const snapshot = fit(prefs, width());
    const other = side === "left" ? "right" : "left";
    if (snapshot[other]) prefs[other] = snapshot[other];
    prefs[side] = clamp(Math.round(value), min, max());
    paint();
  }
  el.addEventListener("pointerdown", e => {
    if (e.button !== 0 || drag) return;
    e.preventDefault();
    el.focus();
    el.setPointerCapture(e.pointerId);
    drag = {id:e.pointerId, x:e.clientX, start:current()};
  });
  el.addEventListener("pointermove", e => {
    if (drag && drag.id === e.pointerId) resize(drag.start + direction * (e.clientX - drag.x));
  });
  function finish(e) {
    if (!drag || drag.id !== e.pointerId) return;
    drag = null;
    if (el.hasPointerCapture(e.pointerId)) el.releasePointerCapture(e.pointerId);
    save();
  }
  for (const event of ["pointerup","pointercancel","lostpointercapture"]) el.addEventListener(event, finish);
  el.addEventListener("dblclick", () => { resize(defaults[side]); save(); });
  el.addEventListener("keydown", e => {
    const delta = direction * (e.shiftKey ? 32 : 8);
    const values = {ArrowLeft:current()-delta, ArrowRight:current()+delta, Home:min, End:max(), Enter:defaults[side]};
    if (!Object.hasOwn(values, e.key)) return;
    e.preventDefault();
    resize(values[e.key]);
    save();
  });
}
