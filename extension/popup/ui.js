/* Rendering helpers for the popup. Every piece of page text goes through textContent, never innerHTML. */
(function (root) {
  "use strict";

  function h(tag, attrs, ...kids) {
    const el = document.createElement(tag);
    for (const [k, v] of Object.entries(attrs || {})) {
      if (v === null || v === undefined || v === false) continue;
      if (k === "class") el.className = v;
      else if (k === "text") el.textContent = v;
      else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
      else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
      else el.setAttribute(k, v === true ? "" : v);
    }
    for (const kid of kids.flat()) {
      if (kid === null || kid === undefined || kid === false) continue;
      el.append(kid instanceof Node ? kid : document.createTextNode(String(kid)));
    }
    return el;
  }

  const tone = (s) => (s >= 80 ? "" : s >= 55 ? "ok" : "bad");
  const SEV_LABEL = { critical: "Critical", warning: "Important", tip: "Tip", info: "Info" };
  const PLATFORM_LABEL = { shopify: "Shopify", woocommerce: "WooCommerce", wordpress: "WordPress", wix: "Wix", squarespace: "Squarespace", webflow: "Webflow", bigcommerce: "BigCommerce", magento: "Magento" };
  const TYPE_LABEL = { home: "Home page", product: "Product page", collection: "Collection page", other: "Page" };

  function card(title, right, ...body) {
    return h("div", { class: "card" }, title ? h("h3", {}, h("span", { text: title }), right || null) : null, ...body);
  }

  function pill(score) {
    return h("span", { class: "score-pill " + tone(score), text: String(score) });
  }

  function catBars(categories) {
    return h("div", { class: "cats" }, Object.entries(categories).map(([name, c]) =>
      h("div", { class: "cat" },
        h("div", { class: "row" }, h("span", { text: name }), h("span", { text: String(c.score) })),
        h("div", { class: "bar" }, h("i", { class: tone(c.score), style: { width: c.score + "%" } })))));
  }

  function ms(v) { return v == null ? "–" : v >= 1000 ? (v / 1000).toFixed(1) + "s" : Math.round(v) + "ms"; }
  function kb(v) { return v == null ? "–" : v >= 1024 ? (v / 1024).toFixed(1) + " MB" : v + " KB"; }

  function speedTiles(perf) {
    perf = perf || {};
    const t = (label, value, cls) => h("div", { class: "tile " + (cls || "") }, h("b", { text: value }), h("span", { text: label }));
    const r = (v, good, poor) => (v == null ? "" : v <= good ? "good" : v <= poor ? "ok" : "bad");
    return h("div", { class: "tiles" },
      t("Largest paint", ms(perf.lcp), r(perf.lcp, 2500, 4000)),
      t("Layout shift", perf.cls == null ? "–" : perf.cls.toFixed(2), r(perf.cls, 0.1, 0.25)),
      t("Server reply", ms(perf.ttfb), r(perf.ttfb, 800, 1800)),
      t("Page weight", kb(perf.transferKB), r(perf.transferKB, 2048, 5120)));
  }

  function findingEl(f, opts) {
    opts = opts || {};
    const body = h("div", { class: "body" },
      h("p", { text: f.detail }),
      h("div", { class: "fix" }, h("b", { text: "How to fix" }), h("span", { text: f.fix })),
      f.fix_platform ? h("div", { class: "fix" }, h("b", { text: "In " + (opts.platformLabel || "your platform") }), h("span", { text: f.fix_platform })) : null,
      opts.actions && opts.actions.length ? h("div", { class: "actions" }, opts.actions) : null);
    return h("details", { class: "finding " + f.severity, open: opts.open || null },
      h("summary", {}, h("span", { class: "sev " + f.severity, text: SEV_LABEL[f.severity] }), h("span", { class: "t", text: f.title }), h("span", { class: "id", text: f.rule })),
      body);
  }

  function checklist(items) {
    return h("ul", { class: "checklist" }, items.map((x) => h("li", { class: (x.ok ? "" : "no ") + (x.need === "recommended" ? "rec" : ""), title: x.need === "required" ? "Required by Google" : "Recommended", text: x.label })));
  }

  // Rough Google display limits (about 580px for titles, 920px for descriptions on desktop).
  function cut(s, n) { s = s || ""; return s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + " …" : s; }

  function serpPreview(data) {
    let crumbs = "";
    try { const u = new URL(data.url); crumbs = u.hostname + u.pathname.split("/").filter(Boolean).slice(0, 3).map((p) => " › " + decodeURIComponent(p)).join(""); } catch (e) { crumbs = data.url; }
    const p = (data.structured.products || [])[0];
    const site = (data.og && data.og["og:site_name"]) || (data.host || "").replace(/^www\./, "");
    const desc = data.metaDescription || ((data.pf && data.pf.main_text) || "").slice(0, 160);
    return h("div", { class: "serp" },
      h("div", { class: "site" }, h("div", { class: "fav", text: data.favicon ? "◆" : "?" }), h("div", {}, h("div", { text: site }), h("div", { class: "crumb", text: crumbs }))),
      h("div", { class: "stitle", text: cut(data.title || "(no title — Google will make one up)", 62) }),
      p && p.rating && p.rating.value ? h("div", { class: "stars", text: `★★★★★ Rating: ${p.rating.value}${p.rating.count ? ` · ${p.rating.count} reviews` : ""}${p.price != null ? ` · ${root.CWCompare.money(p)}` : ""}${p.availability ? " · " + p.availability.replace(/([a-z])([A-Z])/g, "$1 $2") : ""}` }) : null,
      h("div", { class: "sdesc", text: cut(desc, 158) || "(no description)" }));
  }

  function socialPreview(data) {
    const og = data.og || {};
    const img = og["og:image"];
    const imgEl = h("div", { class: "img", text: img ? "" : "No og:image — links will show without a picture" });
    if (img && /^https?:\/\//.test(img)) imgEl.style.backgroundImage = `url("${img.replace(/"/g, "%22")}")`;
    return h("div", { class: "social" }, imgEl,
      h("div", { class: "txt" }, h("small", { text: (data.host || "").replace(/^www\./, "") }), h("b", { text: og["og:title"] || data.title || "(no title)" }),
        h("div", { class: "muted small", text: cut(og["og:description"] || data.metaDescription || "", 120) })));
  }

  function toast(msg) {
    const t = document.getElementById("toast");
    t.textContent = msg;
    t.classList.add("show");
    clearTimeout(toast._t);
    toast._t = setTimeout(() => t.classList.remove("show"), 1800);
  }

  // Plain-text report for the clipboard (pastes nicely into email, Slack or a ticket).
  function reportText(data, audit) {
    const lines = [];
    lines.push(`SEO audit: ${data.url}`);
    lines.push(`Score ${audit.score}/100 (${audit.grade}) · ${audit.counts.critical} critical · ${audit.counts.warning} important · ${audit.counts.tip} tips`);
    lines.push(Object.entries(audit.categories).map(([k, v]) => `${k} ${v.score}`).join(" · "));
    lines.push("");
    for (const f of audit.findings) {
      lines.push(`[${SEV_LABEL[f.severity]}] ${f.title} (${f.rule})`);
      lines.push(`  ${f.detail}`);
      lines.push(`  Fix: ${f.fix}${f.fix_platform ? " " + f.fix_platform : ""}`);
    }
    lines.push("");
    lines.push(`Checked with Competitor Watch (rules ${audit.rule_version}) on ${new Date().toLocaleString()}.`);
    return lines.join("\n");
  }

  root.UI = { h, card, pill, catBars, speedTiles, findingEl, checklist, serpPreview, socialPreview, toast, reportText, tone, SEV_LABEL, PLATFORM_LABEL, TYPE_LABEL, ms, kb };
})(typeof globalThis !== "undefined" ? globalThis : this);
