/* Shared helpers for the storefront pages. No framework, no build step. */
(function () {
  "use strict";

  // Build DOM nodes with textContent only, so API data can never inject HTML.
  function h(tag, attrs, ...children) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on")) el.addEventListener(k.slice(2), v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const c of children.flat()) {
      if (c === null || c === undefined || c === false) continue;
      el.append(c instanceof Node ? c : document.createTextNode(String(c)));
    }
    return el;
  }

  const inr = new Intl.NumberFormat("en-IN", { style: "currency", currency: "INR", minimumFractionDigits: 0 });
  const formatPrice = (cents) => inr.format(cents / 100);

  function stockBadge(available) {
    if (available === 0) return h("span", { class: "badge out" }, h("i"), "Out of stock");
    if (available <= 3) return h("span", { class: "badge low" }, h("i"), `${available} left`);
    return h("span", { class: "badge ok" }, h("i"), `${available} available`);
  }

  // fetch wrapper: JSON in/out, returns { status, data, headers }.
  async function api(path, { method = "GET", body, headers = {} } = {}) {
    const res = await fetch(path, {
      method,
      headers: { "Content-Type": "application/json", ...headers },
      body: body === undefined ? undefined : JSON.stringify(body),
      cache: "no-store",
    });
    let data = null;
    try {
      data = await res.json();
    } catch (_) {
      data = null;
    }
    return { status: res.status, data, headers: res.headers };
  }

  // Free Render instances sleep when idle; tell the visitor if the first load is slow.
  function wakeNotice(el, afterMs = 3000) {
    const t = setTimeout(() => { if (el) el.hidden = false; }, afterMs);
    return () => { clearTimeout(t); if (el) el.hidden = true; };
  }

  window.Allo = { h, formatPrice, stockBadge, api, wakeNotice };
})();
