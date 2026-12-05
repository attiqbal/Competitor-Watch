// Unit tests for the extension's engine (no browser needed): robots.txt parsing, scoring,
// and that the rule IDs match the web app's catalogue (app/seo/rules.json) when it's present.
// Run: node tests/extension/test_engine.js
const fs = require("fs");
const path = require("path");
const robots = require("../../extension/engine/robots.js");
const rules = require("../../extension/engine/rules.js");

let failures = 0;
const expect = (cond, msg) => { console.log((cond ? "  ok   " : "  FAIL ") + msg); if (!cond) failures++; };

// robots.txt
const r = robots.parse(`
User-agent: *
Disallow: /cart
Allow: /cart/public
Disallow: /*?sort_by=

User-agent: GPTBot
User-agent: CCBot
Disallow: /

User-agent: Googlebot
Disallow: /private$
`);
const can = (ua, p) => robots.canFetch(r, ua, "https://x.com" + p);
expect(can("Googlebot", "/products/a"), "Googlebot allowed on products");
expect(!can("Googlebot", "/private"), "$ anchors the end");
expect(can("Googlebot", "/private/x"), "$ doesn't match longer paths");
expect(can("Googlebot", "/cart"), "Googlebot uses its own group, not *");
expect(!can("Bingbot", "/cart"), "* group blocks /cart");
expect(can("Bingbot", "/cart/public"), "longer Allow wins");
expect(!can("Bingbot", "/collections/x?sort_by=price"), "wildcard matches query");
expect(!can("GPTBot", "/"), "grouped user-agents share rules (GPTBot)");
expect(!can("CCBot", "/anything"), "grouped user-agents share rules (CCBot)");
expect(can("ClaudeBot", "/products/a"), "unlisted bot falls back to *");
expect(robots.canFetch(robots.parse(""), "GPTBot", "https://x.com/"), "empty robots.txt allows all");
expect(robots.canFetch(robots.parse("User-agent: *\nDisallow:"), "GPTBot", "https://x.com/a"), "empty Disallow allows all");

// Scoring: same formula as app/seo/rules.py score()
const f = (sev, n) => Array.from({ length: n }, () => ({ severity: sev }));
expect(rules.score([]) === 100, "no findings = 100");
expect(rules.score(f("critical", 1)) === 85, "one critical = 85");
expect(rules.score(f("critical", 5)) === 55, "criticals capped at -45");
expect(rules.score([...f("critical", 5), ...f("warning", 9), ...f("tip", 20)]) === 15, "all caps = 15");
expect(rules.score(f("info", 3)) === 100, "info doesn't count");

// A minimal clean page produces no critical findings.
const clean = {
  url: "https://shop.example/products/mug", host: "shop.example", title: "Blue Ceramic Mug, 350ml | Shop Example", metaDescription: "A hand-thrown blue ceramic mug that holds 350ml. Dishwasher safe, made in Cornwall. Free UK delivery over £30.",
  metaRobots: null, viewport: "width=device-width", lang: "en-GB", favicon: true, og: { "og:title": "x", "og:description": "x", "og:image": "x" }, hreflang: [],
  headings: [{ level: 1, text: "Blue Ceramic Mug" }], text: { words: 400 }, security: { https: true }, platform: "shopify",
  structured: { types: ["Product"], jsonLdErrors: 0, rawProducts: [{ "@type": "Product", name: "Blue Ceramic Mug", image: "x", brand: "Shop", sku: "M1", description: "word ".repeat(120), aggregateRating: { ratingValue: 5 }, offers: { price: "18", priceCurrency: "GBP", availability: "InStock", shippingDetails: {}, hasMerchantReturnPolicy: {} } }] },
  pf: { page_type: "product", canonicals: ["https://shop.example/products/mug"], images: [{ src: "/files/mug.jpg", alt: "Blue mug", width: 600, height: 600, loading: "", role: "", index: 0 }], internal_links: [1, 2, 3, 4], vague_anchor_texts: [], visible_prices: [18], compare_at_prices: [], main_text: "Size 350ml. Material ceramic. Care: dishwasher safe. FAQ", word_count: 400, twitter_card: "summary", has_faq_text: true, mixed_content: [] },
  robotsTxt: { found: true, text: "User-agent: *\nDisallow: /cart" }, llmsTxt: { found: true },
};
const a = rules.audit(clean);
expect(a.counts.critical === 0 && a.counts.warning === 0, `clean product page has no critical/important issues (${a.findings.map((x) => x.rule).join(",")})`);
expect(a.score >= 95, "clean page scores 95+");

// ECO-07 reads the buy area only: "(sold out)" on another product's size in a widget doesn't count.
const fbt = JSON.parse(JSON.stringify(clean));
fbt.pf.main_text += " Frequently bought together UK 6.5 (sold out)";
fbt.pf.buy_text = clean.pf.main_text;
expect(!rules.audit(fbt).findings.some((x) => x.rule === "ECO-07"), "ECO-07 ignores sold-out text outside the buy area");
fbt.pf.buy_text = "Sold out " + clean.pf.main_text;
expect(rules.audit(fbt).findings.some((x) => x.rule === "ECO-07"), "ECO-07 still fires when the buy area says sold out");

// Parity with the web app's rule catalogue.
const catalogue = path.join(__dirname, "../../app/seo/rules.json");
if (fs.existsSync(catalogue)) {
  const json = JSON.parse(fs.readFileSync(catalogue, "utf8"));
  const pyIds = new Set(json.rules.map((x) => x.id));
  const jsIds = new Set(rules.ruleIds());
  // need several pages, the sitemap, the owner's input, or Lighthouse (the extension measures speed during the visit instead)
  const serverOnly = new Set(["CNT-03", "AIR-06", "AIR-07", "IDX-14", "SPD-01", "SPD-02", "SPD-03"]);
  const extOnly = new Set(["AIR-08"]);
  const missing = [...pyIds].filter((id) => !jsIds.has(id) && !serverOnly.has(id));
  const extra = [...jsIds].filter((id) => !pyIds.has(id) && !extOnly.has(id));
  expect(missing.length === 0, "every web app rule is in the extension " + (missing.length ? missing.join(",") : ""));
  expect(extra.length === 0, "no unknown rule IDs in the extension " + (extra.length ? extra.join(",") : ""));
  expect(json.rule_version === rules.RULE_VERSION, `same rule_version (${json.rule_version} vs ${rules.RULE_VERSION})`);
} else {
  console.log("  skip parity check (app/seo/rules.json not on this branch yet)");
}

console.log(failures ? `\n${failures} check(s) failed` : "\nengine tests OK");
process.exit(failures ? 1 : 0);
