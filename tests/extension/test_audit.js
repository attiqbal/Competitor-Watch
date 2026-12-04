// Runs the extension's audit in a real browser against two sample pages.
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");
const audit = fs.readFileSync(path.join(__dirname, "../../extension/audit.js"), "utf8");

const good = `<!doctype html><html lang="en"><head><title>Hand-poured Soy Candles | Acme Candles UK</title>
<meta name="description" content="Hand-poured soy wax candles made in Yorkshire. Free UK delivery over £30 and plastic-free packaging on every order.">
<meta name="viewport" content="width=device-width"><link rel="canonical" href="https://acme.test/products/lavender">
<meta property="og:image" content="x.jpg">
<script type="application/ld+json">{"@type":"Product","name":"Lavender","offers":{"price":"18"},"aggregateRating":{"ratingValue":"4.8"}}</script>
</head><body><h1>Lavender candle</h1><p>${"word ".repeat(300)}</p></body></html>`;
const bad = `<html><head><title>Home</title></head><body><img src="data:image/gif;base64,R0lGODlhAQABAAAAACw=" width="200"><p>hi</p></body></html>`;

(async () => {
  const browser = await chromium.launch();
  const page = await browser.newPage();
  const results = {};
  for (const [name, html] of [["good", good], ["bad", bad]]) {
    await page.setContent(html);
    results[name] = await page.evaluate(audit.replace(/if \(typeof module[\s\S]*$/, "") + "\nauditPage();");
  }
  await browser.close();
  const fails = (r) => r.checks.filter((c) => c.status === "fail").map((c) => c.label);
  console.log("good fails:", fails(results.good));
  console.log("bad fails:", fails(results.bad));
  if (fails(results.good).length !== 0) process.exit(1);
  for (const want of ["Meta description", "Main heading (H1)", "Mobile friendly", "Image descriptions (alt text)"]) {
    if (!fails(results.bad).includes(want)) { console.error("expected fail:", want); process.exit(1); }
  }
  console.log("extension audit OK");
})();
