// Runs inside the web page. Must be self-contained: it is injected with chrome.scripting.
function auditPage() {
  const q = (sel) => document.querySelector(sel);
  const qa = (sel) => Array.from(document.querySelectorAll(sel));
  const meta = (name) => (q(`meta[name="${name}"]`) || {}).content || "";
  const checks = [];
  const add = (status, label, detail) => checks.push({ status, label, detail });

  const title = (document.title || "").trim();
  if (!title) add("fail", "Page title", "Missing. Google needs a title to show your page.");
  else if (title.length < 30) add("warn", "Page title", `Short (${title.length} characters): "${title}". Aim for 30–65 with your main product words.`);
  else if (title.length > 65) add("warn", "Page title", `Long (${title.length} characters), Google may cut it off: "${title}"`);
  else add("pass", "Page title", `"${title}" (${title.length} characters)`);

  const desc = meta("description").trim();
  if (!desc) add("fail", "Meta description", "Missing. Google will pick random text from the page for the snippet.");
  else if (desc.length < 70 || desc.length > 160) add("warn", "Meta description", `${desc.length} characters. Aim for 70–160.`);
  else add("pass", "Meta description", `${desc.length} characters`);

  const h1s = qa("h1").map((h) => h.textContent.trim()).filter(Boolean);
  if (h1s.length === 0) add("fail", "Main heading (H1)", "No H1 heading on the page.");
  else if (h1s.length > 1) add("warn", "Main heading (H1)", `${h1s.length} H1 headings. One is clearer for Google.`);
  else add("pass", "Main heading (H1)", `"${h1s[0].slice(0, 80)}"`);

  const robots = meta("robots").toLowerCase();
  if (robots.includes("noindex")) add("fail", "Visible to Google", "This page tells Google not to index it (noindex).");
  else add("pass", "Visible to Google", "No noindex tag.");

  const canonical = q('link[rel="canonical"]');
  if (!canonical) add("warn", "Canonical link", "Missing. It tells Google which address is the main one.");
  else add("pass", "Canonical link", canonical.href);

  const imgs = qa("img").filter((i) => i.width > 50 || i.naturalWidth > 50);
  const noAlt = imgs.filter((i) => !(i.getAttribute("alt") || "").trim());
  if (imgs.length === 0) add("pass", "Image descriptions (alt text)", "No large images.");
  else if (noAlt.length === 0) add("pass", "Image descriptions (alt text)", `All ${imgs.length} images described.`);
  else add(noAlt.length / imgs.length > 0.3 ? "fail" : "warn", "Image descriptions (alt text)", `${noAlt.length} of ${imgs.length} images have no description.`);

  let product = null;
  for (const s of qa('script[type="application/ld+json"]')) {
    try {
      const data = JSON.parse(s.textContent);
      const items = [].concat(data, data["@graph"] || []);
      for (const it of items) {
        const t = [].concat(it && it["@type"]);
        if (t.includes("Product") || t.includes("ProductGroup")) product = it;
      }
    } catch (e) { /* ignore broken JSON */ }
  }
  const isProduct = location.pathname.includes("/products/") || !!q('meta[property="og:type"][content="product"]');
  if (product) {
    const hasOffer = !!(product.offers || product.hasVariant);
    add(hasOffer ? "pass" : "warn", "Product data for Google", hasOffer ? "Price and stock can show in Google results." : "Product data found but no price/offer.");
    if (!product.aggregateRating) add("warn", "Review stars", "No review rating in the product data, so no stars in Google.");
  } else if (isProduct) {
    add("fail", "Product data for Google", "This looks like a product page but has no Product structured data.");
  }

  const words = (document.body.innerText || "").split(/\s+/).filter(Boolean).length;
  if (words < 250) add("warn", "Amount of text", `About ${words} words. Thin pages rank less well; add useful detail.`);
  else add("pass", "Amount of text", `About ${words} words.`);

  if (!q('meta[name="viewport"]')) add("fail", "Mobile friendly", "No viewport tag; the page may not fit phones.");
  else add("pass", "Mobile friendly", "Has a viewport tag.");

  if (!q('meta[property="og:image"]')) add("warn", "Social sharing image", "No og:image, so links shared on social media show no picture.");
  else add("pass", "Social sharing image", "Set.");

  const lang = document.documentElement.getAttribute("lang");
  if (!lang) add("warn", "Page language", "No lang attribute on the page.");

  return { url: location.href, host: location.hostname, checks };
}

if (typeof module !== "undefined") module.exports = { auditPage };
