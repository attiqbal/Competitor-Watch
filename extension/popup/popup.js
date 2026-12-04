/* Popup controller: runs the audit on the open tab and renders the five tabs. */
(function () {
  "use strict";
  const { h, card, pill, catBars, speedTiles, findingEl, checklist, serpPreview, socialPreview, toast, reportText, tone, PLATFORM_LABEL, TYPE_LABEL } = UI;
  const $ = (id) => document.getElementById(id);
  const CACHE_MS = 5 * 60 * 1000;

  const state = { tab: null, data: null, audit: null, filter: "all", compare: null };

  // ---------- Running the audit ----------

  function appLink(path, params) {
    const u = new URL(path || "/", APP_URL);
    for (const [k, v] of Object.entries(params || {})) if (v) u.searchParams.set(k, v);
    u.searchParams.set("utm_source", "extension");
    return u.href;
  }

  async function collectTab(tabId) {
    await chrome.scripting.executeScript({ target: { tabId }, files: ["engine/collect.js"] });
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId }, func: () => globalThis.CWCollect.collectLive({ deep: true }) });
    return result;
  }

  async function run(force) {
    showStatus("Checking this page…");
    // ?tab=<id> lets the popup page be opened in a tab for automated tests and screenshots.
    const forced = Number(new URLSearchParams(location.search).get("tab"));
    const [tab] = forced ? [await chrome.tabs.get(forced)] : await chrome.tabs.query({ active: true, currentWindow: true });
    state.tab = tab;
    if (!tab || !/^https?:/.test(tab.url || "")) {
      return showStatus("Open a website, then click the Competitor Watch icon to audit that page.", true);
    }
    const key = "audit:" + tab.url;
    let data = null;
    if (!force) {
      const cached = (await chrome.storage.session.get(key))[key];
      if (cached && Date.now() - cached.at < CACHE_MS) data = cached.data;
    }
    if (!data) {
      try {
        data = await collectTab(tab.id);
      } catch (e) {
        return showStatus("Chrome doesn't let extensions read this page (for example the Chrome Web Store or a browser settings page). Try another site.", true);
      }
      await chrome.storage.session.set({ [key]: { at: Date.now(), data } }).catch(() => {});
    }
    state.data = data;
    state.audit = CWRules.audit(data);
    const prev = await saveHistory(data.url, state.audit.score);
    renderAll(prev);
    restoreCompare();
  }

  async function saveHistory(url, score) {
    const k = url.split("#")[0];
    const { history = {} } = await chrome.storage.local.get("history");
    const list = history[k] || [];
    const last = list.length ? list[list.length - 1] : null;
    const previous = list.filter((x) => Date.now() - x.t > CACHE_MS).pop() || null;
    if (!last || last.s !== score || Date.now() - last.t > 3600e3) list.push({ t: Date.now(), s: score });
    history[k] = list.slice(-20);
    const keys = Object.keys(history);
    if (keys.length > 300) keys.sort((a, b) => history[a].slice(-1)[0].t - history[b].slice(-1)[0].t).slice(0, keys.length - 300).forEach((x) => delete history[x]);
    await chrome.storage.local.set({ history });
    return previous;
  }

  function showStatus(msg, final) {
    $("status").hidden = false;
    $("status").replaceChildren(final ? h("div", { style: { fontSize: "28px" } }, "🔎") : h("div", { class: "spinner" }), h("p", { text: msg }));
    document.querySelectorAll(".panel").forEach((p) => (p.hidden = true));
  }

  // ---------- Rendering ----------

  function renderAll(prev) {
    const { data, audit } = state;
    $("status").hidden = true;
    $("hero").hidden = false;
    $("tabs").hidden = false;
    const circ = 2 * Math.PI * 52;
    const fg = $("ring-fg");
    fg.style.strokeDasharray = String(circ);
    requestAnimationFrame(() => { fg.style.strokeDashoffset = String(circ * (1 - audit.score / 100)); });
    fg.style.stroke = audit.score >= 80 ? "var(--good)" : audit.score >= 55 ? "var(--ok)" : "var(--bad)";
    $("score").textContent = audit.score;
    $("grade").textContent = audit.grade;
    $("page-url").textContent = data.url.replace(/^https?:\/\/(www\.)?/, "");
    $("page-url").title = data.url;
    $("chips").replaceChildren(
      h("span", { class: "chip accent", text: TYPE_LABEL[audit.facts.page_type] || "Page" }),
      data.platform ? h("span", { class: "chip", text: PLATFORM_LABEL[data.platform] || data.platform }) : null,
      h("span", { class: "chip", text: `${audit.counts.passed}/${audit.counts.total} checks passed` }));
    $("counts").replaceChildren(
      h("span", {}, h("i", { class: "dot critical" }), h("b", { text: audit.counts.critical }), " critical"),
      h("span", {}, h("i", { class: "dot warning" }), h("b", { text: audit.counts.warning }), " important"),
      h("span", {}, h("i", { class: "dot tip" }), h("b", { text: audit.counts.tip }), " tips"));
    if (prev && prev.s !== audit.score) {
      const d = audit.score - prev.s;
      $("trend").replaceChildren(h("span", { class: d > 0 ? "up" : "down", text: (d > 0 ? "▲ " : "▼ ") + Math.abs(d) }), ` since ${new Date(prev.t).toLocaleDateString()}`);
    } else $("trend").textContent = "";
    renderOverview();
    renderIssues();
    renderAI();
    renderPage();
    renderCompare();
    selectTab(state.currentTab || "overview");
  }

  function selectTab(name) {
    state.currentTab = name;
    document.querySelectorAll("#tabs button").forEach((b) => b.setAttribute("aria-selected", String(b.dataset.tab === name)));
    document.querySelectorAll(".panel").forEach((p) => (p.hidden = p.id !== "tab-" + name));
    $("main").scrollTop = 0;
  }

  const platformLabel = () => PLATFORM_LABEL[state.data.platform] || "your platform";

  function renderOverview() {
    const { data, audit } = state;
    const top = audit.findings.filter((f) => f.severity !== "info").slice(0, 3);
    $("tab-overview").replaceChildren(
      card("Scores by area", null, catBars(audit.categories)),
      card("Fix these first", top.length ? h("button", { class: "btn", onclick: () => selectTab("issues"), text: `All ${audit.findings.filter((f) => f.severity !== "info").length} →` }) : null,
        top.length ? top.map((f, i) => findingEl(f, { open: i === 0, platformLabel: platformLabel(), actions: actionsFor(f) }))
          : h("div", { class: "empty", text: "Nothing to fix on this page. Nice work." })),
      card("Speed on your visit", null, speedTiles(data.perf),
        h("p", { class: "muted small", style: { margin: "8px 0 0" }, text: "Measured as this page loaded for you, so it reflects your connection and device. The full report adds Google's real-visitor data." })),
      h("a", { class: "cta", href: appLink("/", { url: data.host }), target: "_blank", rel: "noopener", text: "Find your competitors and see the full report →" }),
      h("a", { class: "cta secondary", href: "#", onclick: (e) => { e.preventDefault(); selectTab("compare"); }, text: "Compare this page with a competitor" }));
  }

  // "Show on page" buttons for issues we can point at.
  const HIGHLIGHT = { "IMG-01": "img-noalt", "IMG-02": "img-noalt", "CNT-07": "h1", "CNT-08": "headings", "LNK-03": "vague-links", "IMG-04": "img-nodims", "IMG-05": "img-lazy" };

  function actionsFor(f) {
    const acts = [];
    if (HIGHLIGHT[f.rule]) acts.push(h("button", { class: "btn", onclick: () => highlightOnPage(HIGHLIGHT[f.rule]), text: "Show on page" }));
    acts.push(h("button", { class: "btn", onclick: () => copy(`${f.title}\n${f.detail}\nFix: ${f.fix}${f.fix_platform ? "\n" + f.fix_platform : ""}`), text: "Copy" }));
    if (f.rule.startsWith("ECO-") || f.rule === "AIR-02") acts.push(h("a", { class: "btn", href: "https://search.google.com/test/rich-results?url=" + encodeURIComponent(state.data.url), target: "_blank", rel: "noopener", text: "Test in Google" }));
    if (f.rule === "TEC-02" || f.rule === "TEC-03" || f.rule === "IMG-03") acts.push(h("a", { class: "btn", href: "https://pagespeed.web.dev/analysis?url=" + encodeURIComponent(state.data.url), target: "_blank", rel: "noopener", text: "PageSpeed" }));
    return acts;
  }

  function renderIssues() {
    const { audit } = state;
    const sevs = [["all", "All"], ["critical", "Critical"], ["warning", "Important"], ["tip", "Tips"]];
    const cats = Object.keys(audit.categories).filter((c) => audit.categories[c].issues);
    const filters = h("div", { class: "filters" },
      sevs.map(([k, label]) => h("button", { class: state.filter === k ? "on" : "", onclick: () => { state.filter = k; renderIssues(); }, text: label + (k === "all" ? "" : ` ${audit.counts[k]}`) })),
      cats.map((c) => h("button", { class: state.filter === c ? "on" : "", onclick: () => { state.filter = c; renderIssues(); }, text: c })));
    const list = audit.findings.filter((f) => state.filter === "all" || f.severity === state.filter || f.category === state.filter);
    $("tab-issues").replaceChildren(filters,
      list.length ? list.map((f) => findingEl(f, { platformLabel: platformLabel(), actions: actionsFor(f) })) : h("div", { class: "empty", text: "No issues here." }),
      h("p", { class: "muted small", text: `${audit.counts.passed} of ${audit.counts.total} checks passed. Rules ${audit.rule_version}, the same rules as the web app's full report.` }));
  }

  function renderAI() {
    const { data, audit } = state;
    const f = audit.facts;
    const air = audit.findings.filter((x) => x.category === "AI readiness" && x.severity !== "info");
    const bots = f.bot_access || [];
    const botTable = h("table", {},
      h("tr", {}, h("th", { text: "Crawler" }), h("th", { text: "Used for" }), h("th", { class: "num", text: "Access" })),
      bots.map((b) => h("tr", {}, h("td", { text: b.bot }), h("td", { class: "muted", text: b.purpose }),
        h("td", { class: "num " + (b.allowed ? "yes" : b.search ? "no-text" : "muted"), text: b.allowed ? "Allowed" : "Blocked" }))));
    const raw = data.raw;
    const seen = data.text.words || 0;
    const pct = raw && seen ? Math.min(100, Math.round((raw.words / seen) * 100)) : null;
    const products = data.structured.products || [];
    const p = products[0];

    const kids = [
      card("AI search readiness", pill(audit.categories["AI readiness"].score),
        h("p", { style: { margin: "0 0 6px" }, text: air.length ? `${air.length} thing${air.length > 1 ? "s" : ""} could stop ChatGPT, Claude, Perplexity or Google's AI answers from finding and quoting this page.` : "AI assistants can find, read and quote this page." }),
        air.map((x) => findingEl(x, { platformLabel: platformLabel(), actions: actionsFor(x) }))),
      card("What AI crawlers see", null,
        raw ? h("div", {},
          h("div", { class: "row small" }, h("span", { text: "Shoppers see" }), h("b", { text: `${seen} words` })),
          h("div", { class: "bar" }, h("i", { style: { width: "100%" } })),
          h("div", { class: "row small", style: { marginTop: "6px" } }, h("span", { text: "AI crawlers see (no JavaScript)" }), h("b", { text: `${raw.words} words${pct !== null ? ` · ${pct}%` : ""}` })),
          h("div", { class: "bar" }, h("i", { class: tone(pct || 0), style: { width: (pct || 0) + "%" } })),
          h("p", { class: "muted small", style: { margin: "8px 0 0" }, text: "ChatGPT, Claude and Perplexity read the HTML your server sends and don't run JavaScript. Content added later by apps and widgets is invisible to them." }))
          : h("p", { class: "muted", text: "Couldn't read the page's original HTML." }),
        h("div", { class: "row small", style: { marginTop: "8px" } }, h("span", { text: "llms.txt" }), h("b", { class: data.llmsTxt && data.llmsTxt.found ? "yes" : "muted", text: data.llmsTxt && data.llmsTxt.found ? "Found" : "Not found (optional)" })),
        h("div", { class: "row small" }, h("span", { text: "robots.txt" }), h("b", { class: data.robotsTxt && data.robotsTxt.found ? "yes" : "muted", text: data.robotsTxt && data.robotsTxt.found ? "Found" : "Not found" }))),
      card("Who can read this page", null, botTable),
    ];

    if (p || f.page_type === "product") {
      kids.push(card("Product data for Google", p ? pill(CWCompare.productCompleteness(p)) : null,
        p ? h("div", {},
          h("div", { class: "row", style: { marginBottom: "8px" } },
            h("b", { text: p.name || "(no name)" }),
            h("span", { text: [CWCompare.money(p), p.availability ? p.availability.replace(/([a-z])([A-Z])/g, "$1 $2") : null].filter(Boolean).join(" · ") })),
          checklist(CWCompare.productChecklist(p)),
          h("p", { class: "muted small", style: { margin: "8px 0 0" }, text: `${products.length > 1 ? products.length + " product blocks found. " : ""}Read from ${p.source === "microdata" ? "microdata" : "JSON-LD"}. ✕ = required by Google, – = recommended for Shopping and AI shopping answers.` }))
          : h("p", { text: "This looks like a product page but has no Product structured data, so Google can't show its price, stock or review stars." }),
        h("a", { class: "btn", href: "https://search.google.com/test/rich-results?url=" + encodeURIComponent(data.url), target: "_blank", rel: "noopener", text: "Test in Google's Rich Results Test" })));
    }

    const sd = data.structured;
    kids.push(card("Structured data found", null,
      sd.types.length ? h("div", { class: "terms" }, sd.types.slice(0, 30).map((t) => h("span", { text: t }))) : h("p", { class: "muted", style: { margin: 0 }, text: "None. Structured data helps Google and AI tools understand what the page is." }),
      sd.jsonLdErrors ? h("p", { class: "no-text small", text: `${sd.jsonLdErrors} JSON-LD block(s) can't be read (broken JSON).` }) : null,
      h("div", { class: "row small", style: { marginTop: "8px" } }, h("span", { text: "Organization / brand" }), h("b", { class: sd.organization ? "yes" : "muted", text: sd.organization ? `Yes${sd.organization.sameAs && sd.organization.sameAs.length ? `, ${sd.organization.sameAs.length} social links` : ""}` : "No" })),
      h("div", { class: "row small" }, h("span", { text: "FAQ" }), h("b", { class: f.has_faq ? "yes" : "muted", text: sd.faqCount ? `${sd.faqCount} questions in data` : f.has_faq ? "On page" : "No" })),
      h("div", { class: "row small" }, h("span", { text: "Breadcrumbs" }), h("b", { class: sd.breadcrumb ? "yes" : "muted", text: sd.breadcrumb ? "Yes" : "No" }))));
    $("tab-ai").replaceChildren(...kids);
  }

  function renderPage() {
    const { data, audit } = state;
    const f = audit.facts;
    const r = data.text.readability;
    const stat = (label, value, cls) => h("div", { class: "row small" }, h("span", { text: label }), h("b", { class: cls || "", text: String(value) }));
    const imgs = (data.pf.images || []);
    const noAlt = imgs.filter((i) => i.alt === null && i.role !== "presentation").length;
    const lc = data.linkCheck;
    $("tab-page").replaceChildren(
      card("Google preview", null, serpPreview(data),
        h("p", { class: "muted small", style: { margin: "8px 0 0" }, text: `Title ${(data.title || "").length}/60 characters · description ${(data.metaDescription || "").length}/155` })),
      card("Social share preview", null, socialPreview(data)),
      card("Headings", h("span", { class: "muted", text: `${data.headings.length}` }),
        data.headings.length ? h("ul", { class: "outline" }, data.headings.slice(0, 80).map((x) => h("li", { style: { paddingLeft: (x.level - 1) * 12 + "px" } }, h("span", { class: "lvl", text: "H" + x.level }), x.text || "(empty)")))
          : h("p", { class: "muted", text: "No headings." })),
      card("Words and topics", null,
        stat("Words on the page", data.text.words),
        r ? stat("Reading ease (0–100, higher is easier)", `${r.flesch} · ${r.flesch >= 60 ? "easy" : r.flesch >= 45 ? "fair" : "hard"}`) : null,
        r ? stat("Average sentence", `${r.avgSentenceWords} words`) : null,
        h("p", { class: "muted small", style: { margin: "8px 0 4px" }, text: "Most used words (what Google sees this page as about):" }),
        h("div", { class: "terms" }, (data.text.topTerms || []).map((t) => h("span", {}, t.term, h("b", { text: String(t.count) }))))),
      card("Links and images", null,
        stat("Internal links", f.internal_links.length),
        stat("External sites linked", data.links.externalHosts.length),
        stat("Nofollow links", data.links.nofollow),
        lc ? stat(`Broken internal links (checked ${lc.checked})`, lc.broken.length, lc.broken.length ? "no-text" : "yes") : null,
        stat("Images", imgs.length),
        stat("Images without alt text", noAlt, noAlt ? "no-text" : "yes")),
      card("Technical", null,
        stat("HTTP status", (data.http && data.http.status) || (data.perf && data.perf.status) || "–"),
        stat("Indexable", /noindex/.test(f.meta_robots + f.x_robots_tag) ? "No (noindex)" : "Yes", /noindex/.test(f.meta_robots + f.x_robots_tag) ? "no-text" : "yes"),
        stat("Canonical", data.canonical ? (data.canonical.resolved === data.url.split("#")[0] ? "This page" : data.canonical.resolved || data.canonical.href) : "Missing"),
        stat("Language", data.lang || "Not set"),
        stat("hreflang tags", data.hreflang.length),
        stat("Sitemap", data.sitemap ? (data.sitemap.found ? "Found" : "Not found") : "–", data.sitemap && data.sitemap.found ? "yes" : ""),
        stat("Render-blocking files", f.blocking_head_resources),
        stat("Requests / third-party hosts", data.perf ? `${data.perf.requests || "–"} / ${data.perf.thirdPartyHosts ?? "–"}` : "–"),
        stat("Platform", PLATFORM_LABEL[data.platform] || "Not detected")));
  }

  // ---------- Compare ----------

  function compareKey() { return "lastCompare:" + state.data.url.split("#")[0]; }

  async function restoreCompare() {
    const k = compareKey();
    const saved = (await chrome.storage.session.get(k))[k];
    if (!saved) return;
    const res = (await chrome.storage.session.get(saved.key))[saved.key];
    if (res && res.state === "done") showCompareResult(res.data);
    else if (res && res.state === "running" && Date.now() - res.started < 45000) {
      setCompareBusy(`Reading ${res.url}…`);
      pollCompare(saved.key, res.url);
    }
  }

  function normaliseUrl(s) {
    s = (s || "").trim();
    if (!s) return null;
    if (!/^https?:\/\//i.test(s)) s = "https://" + s;
    try { const u = new URL(s); return /\./.test(u.hostname) ? u.href : null; } catch (e) { return null; }
  }

  function renderCompare(result) {
    const panel = $("tab-compare");
    const input = h("input", { id: "cmp-url", type: "url", placeholder: "Competitor page, e.g. rival.co.uk/products/…", autocomplete: "off", "aria-label": "Competitor page address" });
    const btn = h("button", { class: "btn primary", type: "submit", id: "cmp-go", text: "Compare" });
    const form = h("form", { class: "compare-form", onsubmit: (e) => { e.preventDefault(); startCompare(input.value); } }, input, btn);
    const recentBox = h("div", { class: "recent", id: "cmp-recent" });
    chrome.storage.local.get("recentCompetitors").then(({ recentCompetitors = [] }) => {
      recentBox.replaceChildren(...recentCompetitors.slice(0, 6).map((u) => h("button", { title: u, onclick: () => { input.value = u; startCompare(u); }, text: u.replace(/^https?:\/\/(www\.)?/, "") })));
    });
    panel.replaceChildren(
      card("Compare with a competitor", null,
        h("p", { class: "muted small", style: { margin: "0 0 8px" }, text: "Paste the competitor's matching page: their version of this product, collection or home page. We open it in a background tab and run the same checks." }),
        form, recentBox),
      h("div", { id: "cmp-result" }));
    if (result) showCompareResult(result);
  }

  function setCompareBusy(msg) {
    const box = $("cmp-result");
    if (!box) return;
    box.replaceChildren(card(null, null, h("div", { class: "status", style: { padding: "18px" } }, h("div", { class: "spinner" }), h("p", { text: msg }))));
    const go = $("cmp-go");
    if (go) go.disabled = true;
  }

  async function startCompare(value) {
    const url = normaliseUrl(value);
    if (!url) return toast("Enter a website address");
    // Ask for that site only, with and without www and on http or https, so redirects still work.
    const base = new URL(url).hostname.replace(/^www\./, "");
    const origins = ["https", "http"].flatMap((s) => [`${s}://${base}/*`, `${s}://*.${base}/*`]);
    // Must be the first await in the click handler: Chrome only shows the prompt during a user gesture.
    let granted = false;
    try { granted = await chrome.permissions.request({ origins }); } catch (e) { granted = false; }
    setCompareBusy(`Reading ${url.replace(/^https?:\/\//, "")}…`);
    const { recentCompetitors = [] } = await chrome.storage.local.get("recentCompetitors");
    await chrome.storage.local.set({ recentCompetitors: [url, ...recentCompetitors.filter((x) => x !== url)].slice(0, 10) });
    const key = "compare:" + state.data.url.split("#")[0] + "|" + url;
    await chrome.storage.session.set({ [compareKey()]: { key } });
    let res = null;
    if (granted) res = await chrome.runtime.sendMessage({ type: "auditUrl", url, key }).catch((e) => ({ state: "error", error: String(e) }));
    if (!res || res.state !== "done") {
      // Fallback: read the HTML directly (no speed data, no JavaScript content).
      const data = await fetchAndCollect(url).catch(() => null);
      if (data) res = { state: "done", data };
    }
    if (res && res.state === "done") showCompareResult(res.data);
    else showCompareError(granted ? (res && res.error) || "Couldn't read that page." : "Chrome needs your OK to read that site. Click Compare again and choose Allow.");
  }

  async function pollCompare(key, url) {
    for (let i = 0; i < 30; i++) {
      await new Promise((r) => setTimeout(r, 1500));
      const res = (await chrome.storage.session.get(key))[key];
      if (res && res.state === "done") return showCompareResult(res.data);
      if (res && res.state === "error") return showCompareError(res.error);
    }
    showCompareError("That took too long. Try again.");
  }

  async function fetchAndCollect(url) {
    const r = await fetch(url, { credentials: "omit" });
    if (!r.ok) throw new Error("HTTP " + r.status);
    const html = await r.text();
    const doc = new DOMParser().parseFromString(html, "text/html");
    const data = CWCollect.collectFromDocument(doc, { url: r.url || url, rendered: false, html });
    data.raw = CWCollect.rawHtmlFacts(html, url);
    data.http = { status: r.status, finalUrl: r.url, xRobots: r.headers.get("x-robots-tag") };
    const origin = new URL(url).origin;
    const [robots, llms] = await Promise.all([
      fetch(origin + "/robots.txt", { credentials: "omit" }).then(async (x) => (x.ok ? x.text() : null)).catch(() => null),
      fetch(origin + "/llms.txt", { credentials: "omit" }).then((x) => x.ok && !/text\/html/.test(x.headers.get("content-type") || "")).catch(() => false),
    ]);
    data.robotsTxt = robots && !/^\s*</.test(robots) ? { found: true, text: robots.slice(0, 60000) } : { found: false };
    data.llmsTxt = { found: !!llms };
    data.fetchedOnly = true;
    return data;
  }

  function showCompareError(msg) {
    const go = $("cmp-go");
    if (go) go.disabled = false;
    $("cmp-result").replaceChildren(card(null, null, h("p", { class: "no-text", style: { margin: 0 }, text: msg })));
  }

  function showCompareResult(theirData) {
    if (!$("cmp-result")) renderCompare();
    const go = $("cmp-go");
    if (go) go.disabled = false;
    const mine = { data: state.data, audit: state.audit };
    const theirs = { data: theirData, audit: CWRules.audit(theirData) };
    const c = CWCompare.compare(mine, theirs);
    state.compare = { theirs, c };
    const myHost = (state.data.host || "").replace(/^www\./, "");
    const theirHost = (theirData.host || "").replace(/^www\./, "");
    let group = null;
    const rowsEl = [];
    for (const r of c.rows) {
      if (r.group !== group) { group = r.group; rowsEl.push(h("tr", { class: "group" }, h("td", { colspan: "3", text: group }))); }
      rowsEl.push(h("tr", {}, h("td", { text: r.label }),
        h("td", { class: "num " + (r.winner === "you" ? "win" : r.winner === "them" ? "lose" : ""), text: r.youText }),
        h("td", { class: "num " + (r.winner === "them" ? "win" : ""), text: r.themText })));
    }
    $("cmp-result").replaceChildren(
      card(null, null, h("div", { class: "vs" },
        h("div", { class: "side" }, h("b", { style: { color: `var(--${state.audit.score >= theirs.audit.score ? "good" : "bad"})` }, text: String(state.audit.score) }), h("span", { text: "You · " + myHost })),
        h("div", { class: "mid", text: "vs" }),
        h("div", { class: "side" }, h("b", { text: String(theirs.audit.score) }), h("span", { text: theirHost })))),
      c.behind.length ? card("How to beat them", null, h("ul", { class: "plain" }, c.behind.map((x) => h("li", { text: x })))) : null,
      c.ahead.length ? card("Where you're ahead", null, h("ul", { class: "plain" }, c.ahead.map((x) => h("li", { text: x })))) : null,
      card("Side by side", null, h("table", {},
        h("tr", {}, h("th", { text: "" }), h("th", { class: "num", text: "You" }), h("th", { class: "num", text: theirHost.slice(0, 18) })), rowsEl),
        theirData.fetchedOnly ? h("p", { class: "muted small", text: "Read from their HTML only, so speed figures are missing for them." }) : null),
      h("a", { class: "cta", href: appLink("/", { url: state.data.host, competitors: theirData.host }), target: "_blank", rel: "noopener", text: `Track ${theirHost} every week: prices, products, rankings →` }));
  }

  // ---------- Page highlighting ----------

  async function highlightOnPage(kind) {
    try {
      const [{ result }] = await chrome.scripting.executeScript({
        target: { tabId: state.tab.id },
        args: [kind],
        func: (k) => {
          document.querySelectorAll("[data-cw-mark]").forEach((el) => { el.style.outline = el.dataset.cwOutline || ""; el.removeAttribute("data-cw-mark"); });
          document.querySelectorAll(".cw-badge").forEach((b) => b.remove());
          const vague = new Set(["click here", "read more", "here", "more", "learn more", "this link"]);
          const pick = {
            "img-noalt": () => [...document.images].filter((i) => !i.hasAttribute("alt") && i.getAttribute("role") !== "presentation"),
            "img-nodims": () => [...document.images].filter((i) => !i.getAttribute("width") || !i.getAttribute("height")),
            "img-lazy": () => [...document.images].slice(0, 2).filter((i) => (i.getAttribute("loading") || "").toLowerCase() === "lazy"),
            h1: () => [...document.querySelectorAll("h1")],
            headings: () => [...document.querySelectorAll("h1,h2,h3,h4,h5,h6")],
            "vague-links": () => [...document.querySelectorAll("a[href]")].filter((a) => vague.has((a.textContent || "").trim().toLowerCase())),
          }[k];
          const els = pick ? pick() : [];
          els.forEach((el) => {
            el.dataset.cwOutline = el.style.outline;
            el.setAttribute("data-cw-mark", "");
            el.style.outline = "3px solid #e11d48";
            el.style.outlineOffset = "2px";
            if (k === "headings" || k === "h1") {
              const b = document.createElement("span");
              b.className = "cw-badge";
              b.textContent = el.tagName;
              b.style.cssText = "position:absolute;z-index:2147483647;background:#e11d48;color:#fff;font:700 11px/1.4 system-ui;padding:1px 5px;border-radius:4px;pointer-events:none";
              const r = el.getBoundingClientRect();
              b.style.left = r.left + window.scrollX + "px";
              b.style.top = Math.max(0, r.top + window.scrollY - 18) + "px";
              document.body.appendChild(b);
            }
          });
          const visible = els.find((el) => el.getBoundingClientRect().width > 0);
          if (visible) visible.scrollIntoView({ behavior: "smooth", block: "center" });
          setTimeout(() => {
            document.querySelectorAll("[data-cw-mark]").forEach((el) => { el.style.outline = el.dataset.cwOutline || ""; el.removeAttribute("data-cw-mark"); });
            document.querySelectorAll(".cw-badge").forEach((b) => b.remove());
          }, 12000);
          return els.length;
        },
      });
      toast(result ? `Marked ${result} on the page in red` : "Nothing visible to mark");
    } catch (e) {
      toast("Couldn't mark the page");
    }
  }

  // ---------- Misc ----------

  async function copy(text) {
    try { await navigator.clipboard.writeText(text); toast("Copied"); } catch (e) { toast("Couldn't copy"); }
  }

  document.querySelectorAll("#tabs button").forEach((b) => b.addEventListener("click", () => selectTab(b.dataset.tab)));
  $("rerun").addEventListener("click", () => run(true));
  $("export").addEventListener("click", () => { if (state.audit) copy(reportText(state.data, state.audit)); });

  // Exposed for tests.
  window.__cw = { state, run, renderAll, showCompareResult, selectTab };

  if (typeof chrome !== "undefined" && chrome.tabs) run(false);
})();
