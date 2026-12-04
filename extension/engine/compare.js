/*
 * Side-by-side comparison of two audited pages (yours and a competitor's),
 * plus the product-data checklist used by the "AI & Schema" tab.
 */
(function (root) {
  "use strict";

  // Google's merchant listing fields, in the order shoppers notice them.
  function productChecklist(p) {
    if (!p) return [];
    return [
      { key: "name", label: "Product name", ok: !!p.name, need: "required" },
      { key: "image", label: "Image", ok: !!p.hasImage, need: "required" },
      { key: "price", label: "Price", ok: p.price !== null && p.price !== undefined && !Number.isNaN(p.price), need: "required" },
      { key: "currency", label: "Currency", ok: !!p.currency, need: "required" },
      { key: "availability", label: "Stock status", ok: !!p.availability, need: "recommended" },
      { key: "description", label: "Description", ok: !!p.hasDescription, need: "recommended" },
      { key: "brand", label: "Brand", ok: !!p.brand, need: "recommended" },
      { key: "id", label: "GTIN / SKU / MPN", ok: !!(p.gtin || p.sku || p.mpn), need: "recommended" },
      { key: "rating", label: "Review stars", ok: !!(p.rating && p.rating.value), need: "recommended" },
      { key: "shipping", label: "Shipping details", ok: !!p.hasShipping, need: "recommended" },
      { key: "returns", label: "Returns policy", ok: !!p.hasReturns, need: "recommended" },
    ];
  }

  function productCompleteness(p) {
    const list = productChecklist(p);
    if (!list.length) return null;
    return Math.round((list.filter((x) => x.ok).length / list.length) * 100);
  }

  function altCoverage(data) {
    const imgs = ((data.pf && data.pf.images) || []).filter((i) => i.role !== "presentation" && i.alt !== "");
    if (!imgs.length) return null;
    return Math.round((imgs.filter((i) => i.alt !== null && i.alt !== undefined).length / imgs.length) * 100);
  }

  function aiBotsAllowed(audit) {
    const list = (audit.facts.bot_access || []).filter((b) => b.search);
    return { allowed: list.filter((b) => b.allowed).length, total: list.length };
  }

  function money(p) {
    if (!p || p.price === null || p.price === undefined || Number.isNaN(p.price)) return null;
    const sym = { GBP: "£", USD: "$", EUR: "€", AUD: "A$", CAD: "C$" }[p.currency] || (p.currency ? p.currency + " " : "");
    return sym + (Math.round(p.price * 100) / 100).toFixed(p.price % 1 ? 2 : 0);
  }

  // row: { label, you, them, youText, themText, better: "higher" | "lower" | null, group }
  function rows(mine, theirs) {
    const a = mine.data, b = theirs.data;
    const A = mine.audit, B = theirs.audit;
    const pa = (a.structured.products || [])[0], pb = (b.structured.products || [])[0];
    const out = [];
    const add = (group, label, you, them, better, fmt) => {
      const f = fmt || ((v) => (v === null || v === undefined ? "–" : typeof v === "boolean" ? (v ? "Yes" : "No") : String(v)));
      out.push({ group, label, you, them, youText: f(you), themText: f(them), better });
    };
    add("Score", "Overall SEO score", A.score, B.score, "higher");
    for (const cat of Object.keys(A.categories)) add("Score", cat, A.categories[cat].score, B.categories[cat].score, "higher");

    add("Content", "Title length", (a.title || "").length, (b.title || "").length, null, (v) => (v ? `${v} chars` : "Missing"));
    add("Content", "Meta description", !!a.metaDescription, !!b.metaDescription, "higher");
    add("Content", "Words on page", a.text.words, b.text.words, "higher");
    add("Content", "Words AI crawlers see", a.raw ? a.raw.words : null, b.raw ? b.raw.words : null, "higher");
    add("Content", "Main headings (H1)", A.facts.h1s.length, B.facts.h1s.length, null);
    add("Content", "Subheadings (H2–H3)", a.headings.filter((h) => h.level === 2 || h.level === 3).length, b.headings.filter((h) => h.level === 2 || h.level === 3).length, "higher");
    add("Content", "Readability (0–100)", a.text.readability ? a.text.readability.flesch : null, b.text.readability ? b.text.readability.flesch : null, "higher");
    add("Content", "Images with alt text", altCoverage(a), altCoverage(b), "higher", (v) => (v === null ? "No images" : v + "%"));

    if (pa || pb) {
      add("Product", "Price (from product data)", pa ? pa.price : null, pb ? pb.price : null, null, () => "");
      out[out.length - 1].youText = money(pa) || "–";
      out[out.length - 1].themText = money(pb) || "–";
      add("Product", "Product data complete", productCompleteness(pa), productCompleteness(pb), "higher", (v) => (v === null ? "None" : v + "%"));
      add("Product", "Review stars in Google", pa && pa.rating ? pa.rating.value : null, pb && pb.rating ? pb.rating.value : null, "higher",
        (v) => (v ? `★ ${v}` : "None"));
      add("Product", "Number of reviews", pa && pa.rating ? pa.rating.count : null, pb && pb.rating ? pb.rating.count : null, "higher");
      add("Product", "Shipping in data", !!(pa && pa.hasShipping), !!(pb && pb.hasShipping), "higher");
      add("Product", "Returns in data", !!(pa && pa.hasReturns), !!(pb && pb.hasReturns), "higher");
    }

    const ba = aiBotsAllowed(A), bb = aiBotsAllowed(B);
    add("AI search", "AI search bots allowed", ba.allowed, bb.allowed, "higher", (v) => `${v} of ${ba.total}`);
    add("AI search", "FAQ on page", A.facts.has_faq, B.facts.has_faq, "higher");
    add("AI search", "llms.txt", a.llmsTxt ? a.llmsTxt.found : null, b.llmsTxt ? b.llmsTxt.found : null, "higher");
    add("AI search", "Structured data types", (a.structured.types || []).length, (b.structured.types || []).length, "higher");

    const pfa = a.perf || {}, pfb = b.perf || {};
    add("Speed", "Largest paint (LCP)", pfa.lcp ?? null, pfb.lcp ?? null, "lower", (v) => (v == null ? "–" : (v / 1000).toFixed(1) + "s"));
    add("Speed", "Layout shift (CLS)", pfa.cls ?? null, pfb.cls ?? null, "lower", (v) => (v == null ? "–" : v.toFixed(2)));
    add("Speed", "Page weight", pfa.transferKB ?? null, pfb.transferKB ?? null, "lower", (v) => (v == null ? "–" : v >= 1024 ? (v / 1024).toFixed(1) + " MB" : v + " KB"));
    add("Speed", "Requests", pfa.requests ?? null, pfb.requests ?? null, "lower");

    add("Links", "Internal links", A.facts.internal_links.length, B.facts.internal_links.length, "higher");

    for (const r of out) {
      const x = typeof r.you === "boolean" ? Number(r.you) : r.you;
      const y = typeof r.them === "boolean" ? Number(r.them) : r.them;
      r.winner = null;
      if (r.better && x !== null && x !== undefined && y !== null && y !== undefined && x !== y) {
        r.winner = (r.better === "higher" ? x > y : x < y) ? "you" : "them";
      }
    }
    return out;
  }

  // Topics the competitor writes about that you don't mention at all.
  function topicGap(mine, theirs) {
    const myText = ((mine.data.pf && mine.data.pf.main_text) || "").toLowerCase() + " " + (mine.data.title || "").toLowerCase();
    return (theirs.data.text.topTerms || []).filter((t) => !myText.includes(t.term)).slice(0, 8).map((t) => t.term);
  }

  // Plain-English "how to beat them" actions, most valuable first.
  function insights(mine, theirs) {
    const A = mine.audit, B = theirs.audit, a = mine.data, b = theirs.data;
    const pa = (a.structured.products || [])[0], pb = (b.structured.products || [])[0];
    const ahead = [], behind = [];
    const host = b.host ? b.host.replace(/^www\./, "") : "They";

    if (B.score > A.score) behind.push(`${host} scores ${B.score} to your ${A.score}. Fixing your ${A.counts.critical + A.counts.warning} critical and important issues closes most of that gap.`);
    else if (A.score > B.score) ahead.push(`Your page scores ${A.score} to their ${B.score}.`);

    if (pb && pb.rating && pb.rating.value && !(pa && pa.rating && pa.rating.value))
      behind.push(`They show review stars in Google (★ ${pb.rating.value}${pb.rating.count ? `, ${pb.rating.count} reviews` : ""}) and you don't. Turn on review schema in your reviews app: stars lift clicks.`);
    else if (pa && pa.rating && pa.rating.value && !(pb && pb.rating && pb.rating.value))
      ahead.push("You have review stars in Google; they don't.");

    if (pa && pb && pa.price != null && pb.price != null && pa.currency === pb.currency && pa.price !== pb.price) {
      const diff = Math.abs(pa.price - pb.price), pct = Math.round((diff / Math.max(pa.price, pb.price)) * 100);
      if (pb.price < pa.price) behind.push(`They're ${money({ price: diff, currency: pb.currency })} (${pct}%) cheaper. If you can't match the price, lead with what they lack: delivery speed, returns, bundles or reviews.`);
      else ahead.push(`You're ${money({ price: diff, currency: pa.currency })} (${pct}%) cheaper. Say so in your title or description.`);
    }

    const ca = productCompleteness(pa), cb = productCompleteness(pb);
    if (cb !== null && (ca === null || cb - ca >= 15)) {
      const missing = productChecklist(pa).filter((x) => !x.ok).map((x) => x.label.toLowerCase());
      behind.push(`Their product data is ${cb}% complete, yours ${ca === null ? "is missing" : ca + "%"}.${missing.length ? " Add: " + missing.slice(0, 4).join(", ") + "." : ""} Complete data wins Google Shopping and AI shopping answers.`);
    }
    if (pb && pb.hasShipping && pb.hasReturns && !(pa && pa.hasShipping && pa.hasReturns))
      behind.push("Their shipping and returns show in Google listings; yours don't. Add them in Merchant Center or your SEO app.");

    if (b.text.words > a.text.words * 1.5 && b.text.words - a.text.words > 150)
      behind.push(`Their page has about ${b.text.words} words to your ${a.text.words}. Add useful detail: sizes, materials, care, delivery and FAQs.`);
    else if (a.text.words > b.text.words * 1.5 && a.text.words - b.text.words > 150)
      ahead.push(`Your page has more useful text (${a.text.words} vs ${b.text.words} words).`);

    if (B.facts.has_faq && !A.facts.has_faq) behind.push("They answer buyer questions in an FAQ; you don't. AI assistants quote FAQs, so add 3–5.");
    const ba = aiBotsAllowed(A), bb = aiBotsAllowed(B);
    if (ba.allowed < bb.allowed) behind.push(`Your robots.txt blocks ${bb.allowed - ba.allowed} more AI search bot(s) than theirs, so ChatGPT and Perplexity can cite them but not you.`);
    else if (ba.allowed > bb.allowed) ahead.push(`AI search tools can read your page more fully than theirs (${ba.allowed} vs ${bb.allowed} bots allowed).`);
    if (a.raw && b.raw && b.raw.words > a.raw.words * 1.5 && b.raw.words - a.raw.words > 100)
      behind.push(`AI crawlers see ${b.raw.words} words on their page but only ${a.raw.words} on yours. Put your key content in the HTML.`);

    const la = (a.perf || {}).lcp, lb = (b.perf || {}).lcp;
    if (la && lb && la > lb * 1.3 && la - lb > 500) behind.push(`Their main content appears ${((la - lb) / 1000).toFixed(1)}s faster. Compress your main image and remove unused apps.`);
    else if (la && lb && lb > la * 1.3 && lb - la > 500) ahead.push(`Your page loads its main content ${((lb - la) / 1000).toFixed(1)}s faster.`);

    const gap = topicGap(mine, theirs);
    if (gap.length) behind.push(`They mention topics you don't: ${gap.slice(0, 6).join(", ")}. Cover the ones that matter to your buyers.`);

    return { ahead, behind, gap };
  }

  function compare(mine, theirs) {
    return { rows: rows(mine, theirs), ...insights(mine, theirs) };
  }

  const api = { compare, productChecklist, productCompleteness, money, topicGap };
  root.CWCompare = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
