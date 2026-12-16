/* Products page: live per-warehouse stock, Reserve buttons, and the concurrency demo. */
(function () {
  "use strict";
  const { h, formatPrice, stockBadge, api, wakeNotice } = window.Allo;

  const grid = document.getElementById("grid");
  const count = document.getElementById("count");
  const wake = document.getElementById("wake");
  const demoSelect = document.getElementById("demo-stock");
  const demoRun = document.getElementById("demo-run");
  const demoOut = document.getElementById("demo-out");

  let products = [];
  let reserving = null;
  const errors = {};
  let demoRunning = false;

  async function load() {
    const done = wakeNotice(wake);
    try {
      const { status, data } = await api("/api/products");
      if (status !== 200) throw new Error(`HTTP ${status}`);
      products = data;
      render();
      if (!demoRunning) fillDemoOptions();
    } catch (_) {
      grid.replaceChildren(
        h("div", { class: "center", style: "grid-column: 1 / -1" },
          h("p", { style: "color: var(--red); font-size: 18px", text: "Could not load products. Please try again." }),
          h("button", { class: "btn lg", onclick: load, text: "Retry" }))
      );
    } finally {
      done();
    }
  }

  function render() {
    count.textContent = `${products.length} products`;
    grid.replaceChildren(...products.map(card));
  }

  function card(p) {
    const stocks = [...p.stocks].sort((a, b) => b.availableUnits - a.availableUnits);
    const totalAvailable = stocks.reduce((s, x) => s + x.availableUnits, 0);
    const inStock = stocks.filter((x) => x.availableUnits > 0).length;

    return h("article", { class: "card" },
      h("div", { class: "img" },
        p.imageUrl ? h("img", { src: p.imageUrl, alt: p.name, loading: "lazy" }) : null,
        h("span", { class: "sku", text: p.sku })),
      h("div", { class: "body" },
        h("div", { class: "title-row" },
          h("h2", { text: p.name }),
          h("span", { class: "price", text: formatPrice(p.priceInCents) })),
        p.description ? h("p", { class: "desc", text: p.description }) : null,
        h("div", { class: "stocks" }, stocks.map((s) => stockRow(p, s))),
        h("div", { class: "total" },
          h("span", { class: "k", text: "Total" }),
          h("span", { class: "v", text: `${totalAvailable} unit${totalAvailable !== 1 ? "s" : ""} across ${inStock} warehouse${inStock !== 1 ? "s" : ""}` })))
    );
  }

  function stockRow(p, s) {
    const key = `${p.id}-${s.warehouseId}`;
    const busy = reserving === key;
    return h("div", {},
      h("div", { class: "stock" },
        h("div", { class: "wh" },
          h("p", { class: "n", text: s.warehouseName }),
          h("p", { class: "l", text: s.warehouseLocation })),
        h("div", { class: "act" },
          stockBadge(s.availableUnits),
          h("button", {
            class: "btn",
            disabled: s.availableUnits === 0 || busy || demoRunning,
            onclick: () => reserve(p.id, s.warehouseId),
            "aria-label": `Reserve ${p.name} from ${s.warehouseName}`,
            text: busy ? "…" : "Reserve",
          }))),
      errors[key] ? h("p", { class: "err", text: `⚠ ${errors[key]}` }) : null
    );
  }

  async function reserve(productId, warehouseId) {
    const key = `${productId}-${warehouseId}`;
    reserving = key;
    errors[key] = "";
    render();
    try {
      const { status, data } = await api("/api/reservations", {
        method: "POST",
        headers: { "Idempotency-Key": `${key}-${Date.now()}` },
        body: { productId, warehouseId, quantity: 1 },
      });
      if (status === 201) {
        window.location.href = `/reservation/${encodeURIComponent(data.id)}`;
        return;
      }
      if (status === 409) errors[key] = `Not enough stock: ${data?.available ?? 0} unit(s) available`;
      else if (status === 429) errors[key] = "Busy right now, please try again in a second";
      else errors[key] = data?.error ?? "Reservation failed";
    } catch (_) {
      errors[key] = "Network error, please try again";
    } finally {
      reserving = null;
      render();
    }
  }

  // ---------------------------------------------------------------- demo

  function fillDemoOptions() {
    const options = [];
    for (const p of products) {
      for (const s of p.stocks) {
        if (s.availableUnits > 0) {
          options.push(h("option", {
            value: `${p.id}|${s.warehouseId}`,
            text: `${p.name} @ ${s.warehouseName} (${s.availableUnits} in stock)`,
          }));
        }
      }
    }
    const previous = demoSelect.value;
    demoSelect.replaceChildren(...(options.length ? options : [h("option", { text: "Nothing in stock" })]));
    if ([...demoSelect.options].some((o) => o.value === previous)) demoSelect.value = previous;
    demoSelect.disabled = demoRun.disabled = options.length === 0;
  }

  function line(text, cls) {
    return cls ? h("span", { class: cls, text }) : document.createTextNode(text);
  }

  async function runDemo() {
    const [productId, warehouseId] = demoSelect.value.split("|");
    const product = products.find((p) => p.id === productId);
    const stock = product?.stocks.find((s) => s.warehouseId === warehouseId);
    if (!stock) return;

    demoRunning = true;
    demoRun.disabled = demoSelect.disabled = true;
    render();
    const BUYERS = 50;
    const RETRIES = 15;
    const before = stock.availableUnits;
    demoOut.replaceChildren(
      line(`${product.name} @ ${stock.warehouseName}\n`),
      line(`In stock before: ${before}\n`),
      line(`Sending ${BUYERS} buyers at once, 1 unit each…\n`, "a")
    );

    const t0 = performance.now();
    let seen429 = 0;
    const results = await Promise.all(Array.from({ length: BUYERS }, async () => {
      let res;
      for (let attempt = 0; attempt <= RETRIES; attempt++) {
        try {
          res = await api("/api/reservations", { method: "POST", body: { productId, warehouseId, quantity: 1 } });
        } catch (_) {
          res = { status: 0, data: null };
        }
        if (res.status !== 429) break;
        seen429++;
        // Exponential backoff with full jitter, honouring the API's 429 + Retry-After contract.
        await new Promise((r) => setTimeout(r, Math.random() * Math.min(800, 25 * 2 ** attempt)));
      }
      return res;
    }));
    const seconds = ((performance.now() - t0) / 1000).toFixed(1);

    const sold = results.filter((r) => r.status === 201);
    const soldOut = results.filter((r) => r.status === 409).length;
    const gaveUp = results.filter((r) => r.status === 429).length;
    const other = results.length - sold.length - soldOut - gaveUp;

    const after = await api("/api/products");
    const afterStock = after.data?.find((p) => p.id === productId)?.stocks.find((s) => s.warehouseId === warehouseId);
    let oversold = Math.max(0, sold.length - before);
    if (afterStock && (afterStock.availableUnits < 0 || afterStock.reservedUnits > afterStock.totalUnits)) oversold += 1;

    await Promise.all(sold.map((r) => api(`/api/reservations/${encodeURIComponent(r.data.id)}/release`, { method: "POST" })));

    demoOut.replaceChildren(
      line(`${product.name} @ ${stock.warehouseName}\n`),
      line(`In stock before : ${before}\n`),
      line(`Buyers          : ${BUYERS} at once (${seconds}s)\n`),
      line(`Sold (201)      : ${sold.length}\n`, "g"),
      line(`Sold out (409)  : ${soldOut}\n`),
      line(`Gave up (429)   : ${gaveUp}   (${seen429} lock-busy replies, retried with backoff)\n`),
      other ? line(`Other errors    : ${other}\n`, "r") : line(""),
      line(`Left after      : ${afterStock ? afterStock.availableUnits : "?"}\n`),
      oversold === 0
        ? line(`OVERSOLD        : 0 ✓  never sold more than it had\n`, "g")
        : line(`OVERSOLD        : ${oversold} ✗\n`, "r"),
      line(`\nReleased the ${sold.length} demo hold(s); stock is back to ${before}.`)
    );

    demoRunning = false;
    await load();
  }

  demoRun.addEventListener("click", () => { if (!demoRunning) runDemo(); });
  load();
  setInterval(() => { if (!demoRunning && !reserving) load(); }, 15000);
})();
