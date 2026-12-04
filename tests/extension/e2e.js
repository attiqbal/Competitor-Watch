// End-to-end test: loads the real extension in Chromium, audits a fixture shop page,
// checks the findings, then compares it with a fixture competitor.
// Run: node tests/extension/e2e.js [--shots DIR]   (needs Playwright's Chromium)
const { chromium } = require("playwright");
const http = require("http");
const fs = require("fs");
const os = require("os");
const path = require("path");

const ROOT = path.join(__dirname, "../..");
const FIX = path.join(__dirname, "fixtures");
const shotsDir = process.argv.includes("--shots") ? process.argv[process.argv.indexOf("--shots") + 1] : null;

function serve(dir) {
  return new Promise((resolve) => {
    const types = { ".html": "text/html; charset=utf-8", ".txt": "text/plain", ".xml": "application/xml", ".css": "text/css", ".js": "text/javascript" };
    const srv = http.createServer((req, res) => {
      let p = decodeURIComponent(req.url.split("?")[0]);
      if (p.endsWith("/")) p += "index";
      const candidates = [path.join(dir, p), path.join(dir, p + ".html")];
      const file = candidates.find((c) => c.startsWith(dir) && fs.existsSync(c) && fs.statSync(c).isFile());
      if (!file) { res.writeHead(404, { "content-type": "text/html" }); return res.end("<h1>Not found</h1>"); }
      res.writeHead(200, { "content-type": types[path.extname(file)] || "application/octet-stream" });
      res.end(fs.readFileSync(file));
    });
    srv.listen(0, "127.0.0.1", () => resolve(srv));
  });
}

function prepareExtension() {
  // Same extension, plus host access so the test doesn't need a click to grant activeTab.
  const dir = fs.mkdtempSync(path.join(os.tmpdir(), "cw-ext-"));
  fs.cpSync(path.join(ROOT, "extension"), dir, { recursive: true });
  const m = JSON.parse(fs.readFileSync(path.join(dir, "manifest.json"), "utf8"));
  m.host_permissions = ["<all_urls>"];
  fs.writeFileSync(path.join(dir, "manifest.json"), JSON.stringify(m));
  return dir;
}

let failures = 0;
function expect(cond, msg) {
  console.log((cond ? "  ok   " : "  FAIL ") + msg);
  if (!cond) failures++;
}

(async () => {
  const shop = await serve(path.join(FIX, "shop"));
  const rival = await serve(path.join(FIX, "rival"));
  // Friendly host names mapped to the local servers (also makes screenshots look real).
  const shopUrl = "http://www.acmecandles.co.uk/products/lavender-candle";
  const rivalUrl = "http://rivalcandles.co.uk/products/lavender";
  const hostRules = `MAP www.acmecandles.co.uk:80 127.0.0.1:${shop.address().port},MAP rivalcandles.co.uk:80 127.0.0.1:${rival.address().port}`;
  const ext = prepareExtension();
  const ctx = await chromium.launchPersistentContext("", {
    headless: true,
    channel: "chromium",
    args: [`--disable-extensions-except=${ext}`, `--load-extension=${ext}`, `--host-resolver-rules=${hostRules}`],
    deviceScaleFactor: shotsDir ? 2 : 1,
    viewport: { width: 1280, height: 800 },
  });
  try {
    let [sw] = ctx.serviceWorkers();
    if (!sw) sw = await ctx.waitForEvent("serviceworker");
    const id = new URL(sw.url()).host;

    const page = await ctx.newPage();
    await page.goto(shopUrl, { waitUntil: "load" });
    const tabId = await sw.evaluate(async (u) => (await chrome.tabs.query({ url: u + "*" }))[0].id, shopUrl);

    const popup = await ctx.newPage();
    await popup.setViewportSize({ width: 440, height: 600 });
    await popup.goto(`chrome-extension://${id}/popup/popup.html?tab=${tabId}`);
    await popup.waitForSelector("#hero:not([hidden])", { timeout: 30000 });
    const st = await popup.evaluate(() => {
      const { audit, data } = window.__cw.state;
      return { score: audit.score, rules: audit.findings.map((f) => f.rule + ":" + f.severity), cats: audit.categories, platform: data.platform, type: audit.facts.page_type, raw: data.raw, words: data.text.words, bots: audit.facts.bot_access };
    });
    console.log("Your page score:", st.score, st.rules.join(" "));
    const has = (r) => st.rules.some((x) => x.startsWith(r));
    expect(st.type === "product", "detects a product page");
    expect(st.platform === "shopify", "detects Shopify");
    expect(has("AIR-01:critical"), "AIR-01 flags PerplexityBot blocked in robots.txt");
    expect(has("AIR-08"), "AIR-08 flags text added by JavaScript");
    expect(has("CNT-07"), "CNT-07 flags two H1s");
    expect(has("CNT-08"), "CNT-08 flags heading skip H1 to H4");
    expect(has("CNT-02"), "CNT-02 flags short title");
    expect(has("ECO-03"), "ECO-03 flags price mismatch (22 in data vs £24 on page)");
    expect(has("ECO-04"), "ECO-04 flags missing brand and identifier");
    expect(has("ECO-06"), "ECO-06 flags missing shipping and returns");
    expect(has("ECO-10"), "ECO-10 flags broken JSON-LD");
    expect(has("IMG-01"), "IMG-01 flags images without alt");
    expect(has("IMG-05"), "IMG-05 flags lazy-loaded main image");
    expect(has("LNK-01"), "LNK-01 finds the broken /missing-page link");
    expect(has("LNK-03"), "LNK-03 flags 'click here'");
    expect(has("IDX-04"), "IDX-04 flags missing canonical");
    expect(has("TEC-07"), "TEC-07 flags no HTTPS");
    expect(!has("IDX-02"), "Googlebot is allowed by robots.txt");
    expect(st.bots.find((b) => b.bot === "GPTBot").allowed === false, "GPTBot shown as blocked");
    expect(st.bots.find((b) => b.bot === "ClaudeBot").allowed === true, "ClaudeBot shown as allowed");
    expect(st.raw && st.raw.words < st.words / 2, "raw HTML has far fewer words than the rendered page");
    expect(st.score >= 0 && st.score < 60, "score reflects the problems");

    if (shotsDir) {
      fs.mkdirSync(shotsDir, { recursive: true });
      for (const t of ["overview", "issues", "ai", "page"]) {
        await popup.evaluate((x) => window.__cw.selectTab(x), t);
        await popup.waitForTimeout(400);
        await popup.screenshot({ path: path.join(shotsDir, `popup-${t}.png`) });
      }
    }

    // Compare with the rival.
    await popup.evaluate(() => window.__cw.selectTab("compare"));
    await popup.fill("#cmp-url", rivalUrl);
    await popup.click("#cmp-go");
    await popup.waitForSelector(".vs", { timeout: 45000 });
    const cmp = await popup.evaluate(() => {
      const c = window.__cw.state.compare;
      return { them: c.theirs.audit.score, behind: c.c.behind, ahead: c.c.ahead, rows: c.c.rows.map((r) => [r.label, r.youText, r.themText, r.winner]) };
    });
    console.log("Rival score:", cmp.them);
    console.log("How to beat them:\n - " + cmp.behind.join("\n - "));
    expect(cmp.them > st.score, "rival scores higher");
    expect(cmp.behind.some((x) => /review stars/.test(x)), "insight: they have review stars");
    expect(cmp.behind.some((x) => /cheaper/.test(x)), "insight: they're cheaper");
    expect(cmp.rows.some((r) => r[0] === "Price (from product data)" && r[1] === "£22" && r[2] === "£19"), "price row shows £22 vs £19");
    expect(cmp.rows.some((r) => r[0] === "llms.txt" && r[2] === "Yes"), "rival llms.txt found");
    const left = await sw.evaluate(async (u) => (await chrome.tabs.query({})).filter((t) => (t.url || "").startsWith(u)).length, rivalUrl);
    expect(left === 0, "background tab for the competitor was closed");
    if (shotsDir) {
      await popup.waitForTimeout(300);
      await popup.screenshot({ path: path.join(shotsDir, "popup-compare.png") });
      await popup.setViewportSize({ width: 440, height: 1400 });
      await popup.evaluate(() => { document.body.style.maxHeight = "none"; document.body.style.overflow = "visible"; document.getElementById("main").style.overflow = "visible"; });
      await popup.screenshot({ path: path.join(shotsDir, "popup-compare-full.png"), fullPage: true });
    }
  } finally {
    await ctx.close();
    shop.close();
    rival.close();
  }
  console.log(failures ? `\n${failures} check(s) failed` : "\nextension e2e OK");
  process.exit(failures ? 1 : 0);
})().catch((e) => { console.error(e); process.exit(1); });
