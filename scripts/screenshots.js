// Take screenshots of the main pages: node scripts/screenshots.js http://localhost:8000 out-dir owner@example.com
const { chromium, devices } = require("playwright");

(async () => {
  const base = process.argv[2] || "http://localhost:8000";
  const out = process.argv[3] || "screenshots";
  const email = process.argv[4] || "owner@example.com";
  const fs = require("fs");
  fs.mkdirSync(out, { recursive: true });
  const browser = await chromium.launch();
  const errors = [];

  const shoot = async (page, path, name, full = true) => {
    await page.goto(base + path, { waitUntil: "networkidle" });
    await page.waitForTimeout(500);
    await page.screenshot({ path: `${out}/${name}.png`, fullPage: full });
  };

  const desk = await browser.newContext({ viewport: { width: 1360, height: 900 }, deviceScaleFactor: 2 });
  const p = await desk.newPage();
  p.on("console", (m) => m.type() === "error" && errors.push(m.text()));
  p.on("pageerror", (e) => errors.push(String(e)));
  await shoot(p, "/", "01-landing");
  await shoot(p, "/sample", "02-report");
  await shoot(p, "/pricing", "05-pricing");
  // progress screen: start a report against a site that won't answer quickly
  await p.goto(base + "/");
  await p.fill("input[name=url]", "example.invalid");
  await p.click("form .url-form button");
  await p.waitForTimeout(1200);
  await p.screenshot({ path: `${out}/06-progress.png` });
  // sign in (test mode shows the link)
  await p.goto(base + "/login");
  await p.fill("input[name=email]", email);
  await p.click("form button[type=submit]");
  const link = await p.getAttribute("a.btn-lg", "href");
  await p.goto(link);
  await shoot(p, "/dashboard", "03-dashboard");
  await shoot(p, "/account", "04-account");

  const phone = await browser.newContext({ ...devices["iPhone 14"] });
  const m = await phone.newPage();
  await shoot(m, "/", "07-landing-phone");
  await shoot(m, "/sample", "08-report-phone");

  await browser.close();
  console.log(errors.length ? "Console errors:\n" + errors.join("\n") : "No console errors");
})();
