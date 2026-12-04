// Small progressive enhancements. Every page works without this file.
(function () {
  const $ = (s, el = document) => el.querySelector(s);
  const $$ = (s, el = document) => Array.from(el.querySelectorAll(s));

  function toast(msg) {
    let t = $(".toast");
    if (!t) { t = document.createElement("div"); t.className = "toast"; t.setAttribute("role", "status"); document.body.appendChild(t); }
    t.textContent = msg; t.classList.add("show");
    clearTimeout(t._h); t._h = setTimeout(() => t.classList.remove("show"), 2200);
  }

  // Mobile menu
  const toggle = $(".nav-toggle");
  if (toggle) toggle.addEventListener("click", () => {
    const nav = $(".main-nav"); const open = nav.classList.toggle("open");
    toggle.setAttribute("aria-expanded", open);
  });

  // Buttons show a spinner while their form submits
  $$("form[data-loading]").forEach((f) => f.addEventListener("submit", () => {
    const b = $("button[type=submit],button:not([type])", f);
    if (b) { b.classList.add("loading"); if (b.dataset.loadingText) b.firstChild.textContent = b.dataset.loadingText + " "; }
  }));

  // Copy link buttons
  $$("[data-copy]").forEach((b) => b.addEventListener("click", async () => {
    const text = b.dataset.copy || location.href;
    try { await navigator.clipboard.writeText(text); toast(b.dataset.copyLabel || "Link copied"); } catch { prompt("Copy this", text); }
  }));
  $$("[data-print]").forEach((b) => b.addEventListener("click", () => window.print()));

  // Sortable tables: <th data-sort="num|text">; cells may carry data-v for the sort value
  $$("table[data-sortable]").forEach((table) => {
    $$("th[data-sort]", table).forEach((th, idx) => th.addEventListener("click", () => {
      const col = $$("th", th.parentElement).indexOf(th);
      const dir = th.getAttribute("aria-sort") === "descending" ? "ascending" : "descending";
      $$("th", table).forEach((h) => h.removeAttribute("aria-sort"));
      th.setAttribute("aria-sort", dir);
      const body = table.tBodies[0];
      const rows = Array.from(body.rows);
      const val = (r) => {
        const c = r.cells[col]; const v = c && (c.dataset.v ?? c.textContent.trim());
        if (th.dataset.sort === "num") { const n = parseFloat(v); return isNaN(n) ? -Infinity : n; }
        return (v || "").toLowerCase();
      };
      rows.sort((a, b) => { const x = val(a), y = val(b); return (x > y ? 1 : x < y ? -1 : 0) * (dir === "ascending" ? 1 : -1); });
      rows.forEach((r) => body.appendChild(r));
    }));
  });

  // Report: live progress while the analysis runs
  const prog = $("[data-progress-url]");
  if (prog) {
    const steps = $$(".progress-list li", prog);
    const msg = $("[data-progress-msg]", prog);
    const tick = async () => {
      try {
        const r = await fetch(prog.dataset.progressUrl, { headers: { Accept: "application/json" } });
        const d = await r.json();
        if (d.status !== "running") { location.reload(); return; }
        if (msg && d.progress) msg.textContent = d.progress + "…";
        const i = typeof d.step === "number" ? d.step : 0;
        steps.forEach((li, n) => { li.classList.toggle("done", n < i); li.classList.toggle("now", n === i); });
      } catch (e) { /* try again */ }
      setTimeout(tick, 1500);
    };
    setTimeout(tick, 800);
  }

  // Report: highlight the section in view
  const tabs = $$(".report-tabs a");
  if (tabs.length && "IntersectionObserver" in window) {
    const map = new Map(tabs.map((a) => [a.getAttribute("href").slice(1), a]));
    const obs = new IntersectionObserver((entries) => {
      entries.forEach((e) => {
        if (e.isIntersecting) { tabs.forEach((a) => a.classList.remove("on")); const a = map.get(e.target.id); if (a) { a.classList.add("on"); a.scrollIntoView({ block: "nearest", inline: "nearest" }); } }
      });
    }, { rootMargin: "-130px 0px -65% 0px" });
    map.forEach((_, id) => { const s = document.getElementById(id); if (s) obs.observe(s); });
  }

  // Report: tick off fixes (remembered in this browser)
  const fixes = $("[data-fixes]");
  if (fixes) {
    const key = "cw-fixes-" + fixes.dataset.fixes;
    let done = {}; try { done = JSON.parse(localStorage.getItem(key) || "{}"); } catch {}
    const items = $$(".fix", fixes);
    const bar = $("[data-fix-bar]"), label = $("[data-fix-label]");
    const update = () => {
      const n = items.filter((f) => f.classList.contains("is-done")).length;
      if (bar) bar.style.width = (items.length ? (100 * n) / items.length : 0) + "%";
      if (label) label.textContent = n + " of " + items.length + " done";
    };
    const sync = fixes.dataset.sync; // signed-in owner: ticks are saved on the server with the date
    items.forEach((f, i) => {
      const box = $("input[type=checkbox]", f); const id = f.dataset.id || i;
      if (sync ? f.dataset.done : done[id]) { f.classList.add("is-done"); if (box) box.checked = true; }
      if (box) box.addEventListener("change", () => {
        f.classList.toggle("is-done", box.checked);
        if (box.checked) done[id] = 1; else delete done[id];
        localStorage.setItem(key, JSON.stringify(done)); update();
        if (sync) {
          const body = new URLSearchParams({ done: box.checked ? "1" : "0" });
          fetch(sync + id, { method: "POST", body, credentials: "same-origin" })
            .then((r) => { if (!r.ok) throw r; if (box.checked) toast("Saved. We'll show what changed after this fix."); })
            .catch(() => toast("Couldn't save that. Check your connection and try again."));
        } else if (box.checked) toast("Nice. One less thing to fix.");
      });
    });
    update();
  }

  // Dashboard: filter the change feed
  $$("[data-filter-group]").forEach((group) => {
    const target = $(group.dataset.filterGroup);
    $$(".chip", group).forEach((chip) => chip.addEventListener("click", () => {
      $$(".chip", group).forEach((c) => c.classList.remove("on")); chip.classList.add("on");
      const f = chip.dataset.filter;
      $$("[data-cat]", target).forEach((li) => { li.hidden = f !== "all" && li.dataset.cat !== f; });
    }));
  });

  // Pricing: monthly / yearly toggle
  const bt = $("[data-billing]");
  if (bt) $$("button", bt).forEach((b) => b.addEventListener("click", () => {
    $$("button", bt).forEach((x) => x.classList.toggle("on", x === b));
    const yearly = b.dataset.period === "year";
    $$("[data-monthly]").forEach((el) => { el.textContent = yearly ? el.dataset.yearly : el.dataset.monthly; });
    $$("[data-per]").forEach((el) => { el.textContent = yearly ? el.dataset.perYear : el.dataset.per; });
    $$("input[data-interval]").forEach((i) => { i.value = yearly && !i.hasAttribute("data-no-yearly") ? "year" : "month"; });
  }));

  // Fixes page: "select all" for a group of fixes
  $$("[data-check-all]").forEach((box) => box.addEventListener("change", () => {
    $$(`input[data-group="${box.dataset.checkAll}"]`).forEach((c) => { c.checked = box.checked; });
  }));

  // Confirm dangerous actions without a browser dialog where we can
  $$("form[data-confirm]").forEach((f) => f.addEventListener("submit", (e) => {
    if (!window.confirm(f.dataset.confirm)) e.preventDefault();
  }));
})();
