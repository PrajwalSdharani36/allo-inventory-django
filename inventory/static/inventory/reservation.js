/* Reservation page: countdown, confirm and cancel. */
(function () {
  "use strict";
  const { h, formatPrice, api } = window.Allo;

  const root = document.getElementById("root");
  const view = document.getElementById("view");
  const id = root.dataset.reservationId;

  let reservation = null;
  let state = "loading"; // active | confirmed | released | expired | error
  let message = "";
  let busy = false;
  let ticker = null;

  async function load() {
    const { status, data } = await api(`/api/reservations/${encodeURIComponent(id)}`).catch(() => ({ status: 0 }));
    if (status !== 200) {
      state = "error";
      message = status === 404 ? "Reservation not found" : "Failed to load reservation";
      return render();
    }
    reservation = data;
    if (data.status === "CONFIRMED") state = "confirmed";
    else if (data.status === "RELEASED") state = "released";
    else if (new Date(data.expiresAt) <= new Date()) state = "expired";
    else state = "active";
    render();
  }

  async function confirm() {
    busy = true; message = ""; render();
    try {
      const { status, data } = await api(`/api/reservations/${encodeURIComponent(id)}/confirm`, {
        method: "POST",
        headers: { "Idempotency-Key": `confirm-${id}` },
      });
      if (status === 410) { state = "expired"; message = "Your reservation expired before payment was confirmed."; }
      else if (status === 200) state = "confirmed";
      else message = data?.error ?? "Confirmation failed. Please try again.";
    } catch (_) {
      message = "Network error, please try again.";
    } finally {
      busy = false; render();
    }
  }

  async function cancel() {
    busy = true; message = ""; render();
    try {
      const { status, data } = await api(`/api/reservations/${encodeURIComponent(id)}/release`, { method: "POST" });
      if (status === 200) state = "released";
      else message = data?.error ?? "Cancellation failed.";
    } catch (_) {
      message = "Network error, please try again.";
    } finally {
      busy = false; render();
    }
  }

  function countdown(clockEl) {
    clearInterval(ticker);
    const tick = () => {
      const ms = new Date(reservation.expiresAt).getTime() - Date.now();
      if (ms <= 0) { clearInterval(ticker); state = "expired"; return render(); }
      const total = Math.floor(ms / 1000);
      clockEl.textContent = `${Math.floor(total / 60)}:${String(total % 60).padStart(2, "0")}`;
      clockEl.classList.toggle("critical", total <= 60);
    };
    tick();
    ticker = setInterval(tick, 1000);
  }

  function stateBox(kind, icon, title, text, button) {
    return h("div", { class: `state ${kind}` },
      h("div", { class: "icon", text: icon }),
      h("h2", { text: title }),
      h("p", { text }),
      h("a", { class: "btn lg", href: "/", style: "display:inline-block;text-decoration:none", text: button }));
  }

  function summary() {
    if (!reservation) return null;
    return h("div", { class: "mini" },
      h("p", { class: "eyebrow", style: "margin:0 0 4px", text: "Order summary" }),
      h("div", {}, h("span", { text: reservation.productName }), h("span", { text: formatPrice(reservation.priceInCents * reservation.quantity) })),
      h("div", { style: "font-size:12px" }, h("span", { text: `From ${reservation.warehouseName}` }), h("span", { text: `× ${reservation.quantity}` })));
  }

  function render() {
    clearInterval(ticker);
    if (state === "error") {
      view.replaceChildren(h("div", { class: "center", style: "padding:48px 0" },
        h("p", { style: "color: var(--red); font-size: 18px", text: message }),
        h("a", { class: "btn lg ghost", href: "/", style: "display:inline-block;text-decoration:none", text: "← Back to products" })));
      return;
    }
    if (state === "confirmed") {
      view.replaceChildren(stateBox("ok", "✓", "Order confirmed!", "Your purchase was successful. The units were deducted from warehouse stock.", "Continue shopping"), summary());
      return;
    }
    if (state === "released") {
      view.replaceChildren(stateBox("gone", "✕", "Reservation cancelled", "The hold was released. The units are available again.", "Back to products"), summary());
      return;
    }
    if (state === "expired") {
      view.replaceChildren(stateBox("bad", "⏱", "Reservation expired", message || "Your hold lapsed and the units went back on sale.", "Try again"), summary());
      return;
    }

    const r = reservation;
    const clock = h("span", { class: "clock" });
    view.replaceChildren(
      h("div", { class: "panel" },
        h("div", { class: "head" },
          h("div", { class: "row" },
            h("p", { class: "eyebrow", style: "margin:0", text: "Reservation" }),
            h("span", { class: "mono", style: "font-size:10px;color:rgba(255,255,255,.2)", text: `${r.id.slice(0, 8)}…` })),
          h("h1", { text: r.productName }),
          h("p", { class: "mono", style: "color:var(--muted);font-size:12px;margin:2px 0 0", text: r.productSku })),
        h("div", { class: "content" },
          h("div", { class: "timer" },
            h("div", {}, h("p", { class: "lbl", text: "Hold expires in" }), clock),
            h("div", { style: "text-align:right" },
              h("p", { class: "mono", style: "font-size:10px;color:rgba(255,255,255,.3);margin:0 0 4px", text: "PENDING" }),
              h("span", { class: "dot amber pulse" }))),
          h("div", { class: "summary" },
            h("div", {}, h("span", { text: "Warehouse" }), h("span", { text: r.warehouseName })),
            h("div", {}, h("span", { text: "Quantity" }), h("span", { text: String(r.quantity) })),
            h("div", {}, h("span", { text: "Unit price" }), h("span", { text: formatPrice(r.priceInCents) })),
            h("div", { class: "tot" }, h("span", { text: "Total" }), h("span", { text: formatPrice(r.priceInCents * r.quantity) }))),
          message ? h("div", { class: "alert", text: message }) : null,
          h("div", { class: "actions" },
            h("button", { class: "btn lg ghost", disabled: busy, onclick: cancel, text: "Cancel" }),
            h("button", { class: "btn lg", disabled: busy, onclick: confirm, text: busy ? "Processing…" : "Confirm purchase" })),
          h("p", { class: "fine", text: "Confirming permanently deducts the units from warehouse stock" })))
    );
    countdown(clock);
  }

  load();
})();
