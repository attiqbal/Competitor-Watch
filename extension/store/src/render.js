// Renders icons and Web Store images from the SVG/HTML sources in this folder.
// Run: node tests/extension/e2e.js --shots extension/store/src/shots, then node extension/store/src/render.js
const { chromium } = require("playwright");
const fs = require("fs");
const path = require("path");
const here = __dirname;
const icons = path.join(here, "../../icons");
(async () => {
  const browser = await chromium.launch();
  const svg = fs.readFileSync(path.join(here, "icon.svg"), "utf8");
  for (const size of [16, 32, 48, 128]) {
    const page = await browser.newPage({ viewport: { width: size, height: size }, deviceScaleFactor: 1 });
    await page.setContent(`<html><body style="margin:0;background:transparent">${svg.replace("<svg ", `<svg width="${size}" height="${size}" `)}</body></html>`);
    await page.screenshot({ path: path.join(icons, `icon${size}.png`), omitBackground: true, clip: { x: 0, y: 0, width: size, height: size } });
    await page.close();
  }
  for (const [file, w, h] of [["promo-small.html", 440, 280], ["promo-marquee.html", 1400, 560]]) {
    const p = path.join(here, file);
    if (!fs.existsSync(p)) continue;
    const page = await browser.newPage({ viewport: { width: w, height: h }, deviceScaleFactor: 1 });
    await page.goto("file://" + p);
    await page.screenshot({ path: path.join(here, "..", file.replace(".html", ".png")) });
    await page.close();
  }
  const shots = [
    ["popup-overview.png", "Your SEO score in one click", "63 checks for Google and AI search, scored out of 100, with the fixes that matter most first."],
    ["popup-issues.png", "Fixes, not jargon", "Plain-English steps for Shopify and WordPress. One click highlights the problem right on the page."],
    ["popup-ai.png", "See what ChatGPT can actually read", "Which AI crawlers you block, how much of your page they can see, and whether your product data is complete."],
    ["popup-compare.png", "Beat any competitor, side by side", "Scores, prices, review stars, product data, AI access and speed, plus a to-do list to win."],
    ["popup-page.png", "Preview your Google result", "Search and social previews, headings, topics, links and technical checks in one place."],
  ];
  if (fs.existsSync(path.join(here, "shots", shots[0][0]))) {
    for (let n = 0; n < shots.length; n++) {
      const [img, title, sub] = shots[n];
      const page = await browser.newPage({ viewport: { width: 1280, height: 800 }, deviceScaleFactor: 1 });
      await page.goto("file://" + path.join(here, "screenshot.html") + "?" + new URLSearchParams({ img, title, sub }));
      await page.waitForLoadState("networkidle");
      await page.screenshot({ path: path.join(here, "..", `screenshot-${n + 1}.png`) });
      await page.close();
    }
  }
  await browser.close();
  console.log("rendered");
})();
