/*
 * Competitor Watch – SEO rules for the extension.
 *
 * A line-by-line port of the web app's rule engine (app/seo/rules.py, rule_version below), so the
 * extension's score and the full report always agree: same rule IDs, severities, wording and scoring.
 * If you change a rule here, change it in rules.py too (tests/extension/test_rules_parity.js checks the IDs).
 *
 * One extra rule only the extension can check, because it sees the page as the shopper does:
 *   AIR-08  AI crawlers see much less text than shoppers (content added by JavaScript)
 * TEC-02/TEC-03 use speed measured during the user's own visit instead of PageSpeed Insights.
 */
(function (root) {
  "use strict";

  const RULE_VERSION = "2026.12.3";
  const CRITICAL = "critical", WARNING = "warning", TIP = "tip", INFO = "info";
  const CATEGORIES = {
    IDX: "Indexability", CNT: "Content", IMG: "Images", LNK: "Links",
    ECO: "Ecommerce", SOC: "Social", TEC: "Technical", AIR: "AI readiness",
  };
  const AI_SEARCH_BOTS = ["OAI-SearchBot", "ChatGPT-User", "PerplexityBot", "Claude-SearchBot", "Bingbot"];
  const AI_TRAINING_BOTS = ["GPTBot", "ClaudeBot", "Google-Extended", "CCBot"];
  // Shown in the AI tab; only the two lists above feed the score (same as the web app).
  const AI_BOT_INFO = {
    "OAI-SearchBot": "ChatGPT search results",
    "ChatGPT-User": "ChatGPT reading a link for a user",
    "PerplexityBot": "Perplexity answers",
    "Claude-SearchBot": "Claude search results",
    "Bingbot": "Bing and Microsoft Copilot",
    "Googlebot": "Google Search and AI Overviews",
    "GPTBot": "OpenAI model training",
    "ClaudeBot": "Anthropic model training",
    "Google-Extended": "Gemini model training",
    "CCBot": "Common Crawl (used by many AI models)",
  };
  const RANKABLE = new Set(["home", "product", "collection"]);
  // BCP 47 tag as hreflang uses it: language, optional script (zh-Hans), optional region (en-GB, es-419).
  const LANG_RE = /^(x-default|[a-z]{2,3}(-[A-Za-z]{4})?(-[A-Za-z]{2}|-\d{3})?)$/i;
  // Refused or failed this time (rate limit, bot protection, timeout): reported as unchecked, never as broken.
  const UNCHECKED_STATUSES = new Set([0, 401, 403, 405, 408, 425, 429, 500, 502, 503, 504, 520, 521, 522, 523, 524, 599]);
  const FILENAME_ALT = /^(img|dsc|image|photo|untitled)?[_\- ]?\d+(\.(jpe?g|png|webp))?$|\.(jpe?g|png|webp|gif)$/i;

  const RULES = [];
  function rule(id, fn) { RULES.push([id, fn]); }

  function F(rule, severity, title, detail, fix, fixShopify) {
    return [{ rule, severity, category: CATEGORIES[rule.split("-")[0]], title, detail, fix, fix_shopify: fixShopify || "" }];
  }

  function path_(url) {
    try { const p = new URL(url).pathname.replace(/\/+$/, ""); return p || "/"; } catch (e) { return "/"; }
  }
  function netloc(url) {
    try { return new URL(url).host.toLowerCase(); } catch (e) { return ""; }
  }
  function hasFilterParams(url) {
    try {
      const q = new URL(url).searchParams;
      return ["filter", "sort_by", "page"].some((k) => q.has(k)) || [...q.keys()].some((k) => k.startsWith("filter."));
    } catch (e) { return false; }
  }
  function arr(v) { return v == null ? [] : Array.isArray(v) ? v : [v]; }
  const plural = (n, s) => (n > 1 ? s : "");
  const g = (n) => String(Number(n));

  // ---------------- Facts ----------------
  // Builds the same PageFacts object the Python engine uses, from what collect.js gathered.
  function buildFacts(d) {
    const pf = d.pf || {};
    const sd = d.structured || {};
    const finalUrl = (d.http && d.http.finalUrl) || d.url;
    const status = (d.http && d.http.status) || (d.perf && d.perf.status) || 200;
    const f = {
      url: d.url,
      final_url: d.url,
      status: status === 0 ? 200 : status,
      page_type: pf.page_type || "other",
      is_shopify: d.platform === "shopify",
      redirect_hops: 0,
      http_redirects_to_https: null,
      x_robots_tag: ((d.http && d.http.xRobots) || "").toLowerCase(),
      html_bytes: (d.raw && d.raw.bytes) || (d.text && d.text.htmlBytes) || 0,
      robots_disallows_googlebot: false,
      robots_blocked_ai_search: [],
      robots_blocked_ai_training: [],
      in_sitemap: null,
      has_llms_txt: d.llmsTxt ? !!d.llmsTxt.found : null,
      lang: d.lang || null,
      title: d.title || null,
      title_count: pf.title_count || 0,
      meta_description: d.metaDescription || null,
      meta_robots: (d.metaRobots || "").toLowerCase(),
      viewport: !!d.viewport,
      favicon: !!d.favicon,
      canonicals: pf.canonicals || [],
      canonical_in_body: !!pf.canonical_in_body,
      canonical_status: null,
      hreflangs: (d.hreflang || []).map((h) => [h.lang, h.href]),
      headings: (d.headings || []).map((h) => [h.level, h.text]),
      h1s: (d.headings || []).filter((h) => h.level === 1 && h.text).map((h) => h.text),
      word_count: pf.word_count || 0,
      main_text: pf.main_text || "",
      buy_text: pf.buy_text || "",
      script_count: pf.script_count || 0,
      blocking_head_resources: pf.blocking_head_resources || 0,
      mixed_content: pf.mixed_content || [],
      images: pf.images || [],
      internal_links: pf.internal_links || [],
      external_blank_no_noopener: pf.external_blank_no_noopener || 0,
      vague_anchor_texts: pf.vague_anchor_texts || [],
      link_statuses: (d.linkCheck && d.linkCheck.statuses) || {},
      og: d.og || {},
      twitter_card: pf.twitter_card || null,
      json_ld_errors: sd.jsonLdErrors || 0,
      json_ld_types: sd.types || [],
      products: sd.rawProducts || [],
      organization: sd.organization ? { sameAs: sd.organization.sameAs || [] } : null,
      has_website_schema: !!sd.website,
      has_breadcrumbs: (sd.breadcrumb || 0) > 0,
      has_faq: !!sd.hasFaqSchema || !!pf.has_faq_text,
      visible_prices: pf.visible_prices || [],
      compare_at_prices: pf.compare_at_prices || [],
      reviews_visible: !!pf.reviews_visible,
      vitals: vitalsFrom(d.perf),
      competitor_descriptions: d.competitorDescriptions || [],
      ai_shelf_topics: [],
      merchant_center: null,
      // Extension-only facts
      raw: d.raw || null,
      rendered_words: (d.text && d.text.words) || 0,
      https: d.security ? d.security.https : true,
      robots_found: !!(d.robotsTxt && d.robotsTxt.found),
      has_robots_txt: d.robotsTxt ? (d.robotsTxt.found ? true : [404, 410].includes(d.robotsTxt.status) ? false : null) : null,
      uncrawlable_links: pf.uncrawlable_links || 0,
    };
    if (finalUrl && finalUrl !== d.url) { f.final_url = finalUrl; f.redirect_hops = 1; }
    if (d.http && d.http.redirected && d.http.finalUrl && path_(d.http.finalUrl) === path_(d.url)) f.redirect_hops = 0;
    // A live tab may be a page Google never sees (e.g. logged-in). Trust the tab's own address.
    f.final_url = d.url;
    if (d.robotsTxt && d.robotsTxt.found && root.CWRobots) {
      const parsed = root.CWRobots.parse(d.robotsTxt.text);
      f.robots_disallows_googlebot = !root.CWRobots.canFetch(parsed, "Googlebot", f.final_url);
      f.robots_blocked_ai_search = AI_SEARCH_BOTS.filter((b) => !root.CWRobots.canFetch(parsed, b, f.final_url));
      f.robots_blocked_ai_training = AI_TRAINING_BOTS.filter((b) => !root.CWRobots.canFetch(parsed, b, f.final_url));
      if (f.robots_disallows_googlebot) f.robots_blocked_ai_search = [];
      f.bot_access = Object.keys(AI_BOT_INFO).map((b) => ({ bot: b, purpose: AI_BOT_INFO[b], allowed: root.CWRobots.canFetch(parsed, b, f.final_url), search: b === "Googlebot" || AI_SEARCH_BOTS.includes(b) }));
    } else {
      f.bot_access = Object.keys(AI_BOT_INFO).map((b) => ({ bot: b, purpose: AI_BOT_INFO[b], allowed: true, search: b === "Googlebot" || AI_SEARCH_BOTS.includes(b) }));
    }
    return f;
  }

  // Core Web Vitals thresholds (web.dev): LCP 2.5s/4s, CLS 0.1/0.25.
  function vitalsFrom(p) {
    if (!p || (p.lcp == null && p.cls == null)) return p && p.heavyImages && p.heavyImages.length ? { heavy_images: p.heavyImages } : null;
    const rate = (v, good, poor) => (v == null ? null : v <= good ? "good" : v <= poor ? "needs_improvement" : "poor");
    return {
      source: "visit",
      lcp_ms: p.lcp == null ? null : p.lcp,
      cls: p.cls == null ? null : p.cls,
      lcp_rating: rate(p.lcp, 2500, 4000),
      cls_rating: rate(p.cls, 0.1, 0.25),
      inp_rating: null,
      heavy_images: p.heavyImages || [],
    };
  }

  // ---------------- Indexability ----------------

  rule("IDX-01", (f) => {
    if (RANKABLE.has(f.page_type) && (f.meta_robots.includes("noindex") || f.x_robots_tag.includes("noindex")))
      return F("IDX-01", CRITICAL, "Page is hidden from Google (noindex)",
        `This ${f.page_type} page tells Google not to index it, so it can't appear in search results.`,
        "Remove the noindex robots tag or X-Robots-Tag header.",
        "Check your theme's theme.liquid for a robots meta tag, and any SEO app that sets noindex. For a product, make sure it is Active and published to the Online Store.");
    return [];
  });

  rule("IDX-02", (f) => {
    if (f.robots_disallows_googlebot)
      return F("IDX-02", CRITICAL, "robots.txt blocks Google from this page", "Googlebot is not allowed to crawl this address.",
        "Remove the Disallow rule that matches this page.",
        "Online Store > Themes > Edit code > robots.txt.liquid (if you added one). Shopify's default robots.txt doesn't block product pages.");
    return [];
  });

  rule("IDX-03", (f) => {
    if (f.status >= 400)
      return F("IDX-03", CRITICAL, `Page returns an error (HTTP ${f.status})`, "Google drops pages that return errors.",
        "Fix the page or redirect it to the closest live page.",
        "Online Store > Navigation > URL Redirects: redirect the old address to a live product or collection.");
    const soft = f.status === 200 && f.word_count < 150 && /\b(page not found|404|no longer available|doesn't exist)\b/.test((f.main_text || "").toLowerCase());
    if (soft)
      return F("IDX-03", CRITICAL, "Looks like a 'not found' page that returns OK (soft 404)",
        "The page says it can't be found but tells Google everything is fine.",
        "Return a real 404 status, or redirect to a relevant page.");
    return [];
  });

  rule("IDX-04", (f) => {
    if (f.status === 200 && !f.canonicals.length)
      return F("IDX-04", WARNING, "No canonical link",
        "A canonical link tells Google which address is the main one when the same page has several.",
        'Add <link rel="canonical" href="..."> in the page head.',
        "Shopify themes add this with {{ canonical_url }} in theme.liquid. If it's missing, your theme was edited: add it back.");
    return [];
  });

  rule("IDX-05", (f) => {
    if (!f.canonicals.length) return [];
    const c = f.canonicals[0];
    if (f.canonical_status != null && f.canonical_status !== 200)
      return F("IDX-05", CRITICAL, "Canonical points to a broken or redirected page",
        `The canonical link points to ${c}, which returns HTTP ${f.canonical_status}.`, "Point the canonical at the live address of this page.");
    if (path_(c) !== path_(f.final_url) || netloc(c) !== netloc(f.final_url)) {
      if (f.page_type === "product" && f.final_url.includes("/collections/") && path_(c).startsWith("/products/")) return [];
      if (hasFilterParams(f.url)) return [];
      return F("IDX-05", WARNING, "Canonical points to a different page", `This page asks Google to rank ${c} instead of itself.`,
        "If this page should rank on its own, set its canonical to its own address.");
    }
    return [];
  });

  rule("IDX-06", (f) => {
    const distinct = new Set(f.canonicals).size;
    if (distinct > 1 || f.canonical_in_body) {
      const why = distinct > 1 ? "several different canonical links" : "a canonical link outside the page head";
      return F("IDX-06", WARNING, "Conflicting canonical links", `The page has ${why}; Google may ignore all of them.`,
        "Keep exactly one canonical link, in the <head>.",
        "This usually happens when an SEO app adds its own canonical as well as the theme. Turn one of them off.");
    }
    return [];
  });

  rule("IDX-07", (f) => {
    let out = [];
    if (f.redirect_hops > 1)
      out = out.concat(F("IDX-07", WARNING, `Redirect chain (${f.redirect_hops} hops)`, "Each extra redirect slows the page and can lose ranking signals.",
        "Link and redirect straight to the final address."));
    if (f.http_redirects_to_https === false)
      out = out.concat(F("IDX-07", WARNING, "The http:// version doesn't redirect to https://", "Visitors and Google can reach an insecure copy of the site.",
        "Redirect all http:// requests to https://.", "Online Store > Domains: make sure SSL is active and your primary domain is set."));
    return out;
  });

  rule("IDX-08", (f) => {
    if (f.in_sitemap === false && (f.page_type === "product" || f.page_type === "collection"))
      return F("IDX-08", TIP, "Page isn't in the sitemap", "Sitemaps help Google find pages quickly.", "Add the page to sitemap.xml.",
        "Shopify builds the sitemap itself: unlisted pages are usually unpublished or hidden from the Online Store channel.");
    return [];
  });

  rule("IDX-09", (f) => {
    if (!f.hreflangs.length) return [];
    const bad = f.hreflangs.map(([code]) => code).filter((code) => !LANG_RE.test(code || ""));
    const selfRef = f.hreflangs.some(([, href]) => href && path_(href) === path_(f.final_url) && netloc(href) === netloc(f.final_url));
    const problems = [];
    if (bad.length) problems.push(`invalid language codes: ${bad.slice(0, 5).join(", ")}`);
    if (!selfRef) problems.push("no hreflang entry pointing back at this page");
    if (problems.length) {
      const text = problems.join("; ");
      return F("IDX-09", WARNING, "Language/region tags (hreflang) have errors", text.charAt(0).toUpperCase() + text.slice(1).toLowerCase() + ".",
        "Use codes like en-GB, include this page in its own list.",
        "Settings > Markets handles hreflang automatically; errors usually come from apps or manual theme code.");
    }
    return [];
  });

  rule("IDX-10", (f) => {
    if (f.mixed_content.length)
      return F("IDX-10", WARNING, `${f.mixed_content.length} insecure (http://) files on a secure page`,
        `Browsers may block them and show a warning. First: ${f.mixed_content[0].slice(0, 100)}`, "Change those file links to https://.");
    return [];
  });

  rule("IDX-11", (f) => {
    if (f.page_type === "product" && f.final_url.includes("/collections/") && f.canonicals.length && !path_(f.canonicals[0]).startsWith("/products/"))
      return F("IDX-11", WARNING, "Product has two addresses without the right canonical",
        "This product opens at /collections/.../products/... and its canonical doesn't point at /products/....",
        "Set the canonical to the /products/ address.",
        "In your theme, link to products with {{ product.url }} rather than {{ product.url | within: collection }}.");
    return [];
  });

  rule("IDX-12", (f) => {
    if (hasFilterParams(f.url) && !f.canonicals.length && !f.meta_robots.includes("noindex"))
      return F("IDX-12", TIP, "Filtered or sorted page can be indexed",
        "Filter, sort and page-number addresses create many near-duplicate pages.", "Give them a canonical to the main collection page.");
    return [];
  });

  // ---------------- Content ----------------

  rule("CNT-01", (f) => {
    if (!f.title)
      return F("CNT-01", CRITICAL, "Page title is missing", "Google uses the title as the blue link in results.",
        "Add a title that says what the page is about.",
        "Products: edit the product > Search engine listing > Page title. Home: Online Store > Preferences.");
    return [];
  });

  rule("CNT-02", (f) => {
    if (!f.title) return [];
    const n = f.title.length;
    if (n > 60)
      return F("CNT-02", WARNING, `Title is long (${n} characters)`, `Google usually cuts titles off at about 60 characters: "${f.title.slice(0, 80)}"`,
        "Put the most important words first and trim to 60 characters.", "Edit the page's Search engine listing > Page title.");
    if (n < 20)
      return F("CNT-02", WARNING, `Title is short (${n} characters)`, `"${f.title}" doesn't give Google much to go on.`,
        "Aim for 30–60 characters: what it is, a key detail, then your brand.", "Edit the page's Search engine listing > Page title.");
    return [];
  });

  rule("CNT-04", (f) => {
    if (!(f.page_type === "product" || f.page_type === "collection") || !f.title) return [];
    const name = (f.products[0] && f.products[0].name) || f.h1s[0] || null;
    if (!name || typeof name !== "string") return [];
    const ws = (name.toLowerCase().match(/[a-z0-9]+/g) || []).filter((w) => w.length > 2);
    if (ws.length && !ws.some((w) => f.title.toLowerCase().includes(w)))
      return F("CNT-04", TIP, "Title doesn't mention the product name", `The page is about "${name}" but the title doesn't say so.`,
        "Include the product or collection name in the title.");
    return [];
  });

  rule("CNT-05", (f) => {
    if (f.status === 200 && !f.meta_description)
      return F("CNT-05", WARNING, "No meta description",
        "Without one, Google picks text from the page for the snippet under your link, often badly.",
        "Write a 70–155 character description that sells the click.",
        "Edit the page > Search engine listing > Meta description. Home: Online Store > Preferences.");
    return [];
  });

  rule("CNT-06", (f) => {
    if (!f.meta_description) return [];
    const n = f.meta_description.length;
    if (n > 155) return F("CNT-06", TIP, `Meta description is long (${n} characters)`, "Google usually cuts it off at about 155 characters.",
      "Trim it, keeping the key selling point early.");
    if (n < 50) return F("CNT-06", TIP, `Meta description is short (${n} characters)`, "There's room to say more about why to click.",
      "Aim for 70–155 characters.");
    return [];
  });

  rule("CNT-07", (f) => {
    if (f.status !== 200) return [];
    if (!f.h1s.length)
      return F("CNT-07", WARNING, "No main heading (H1)", "The H1 tells visitors and Google what the page is about.",
        "Add one H1 with the page's main topic.",
        "Some themes show the logo as the H1 on the home page only; check the theme's header and product templates.");
    if (f.h1s.length > 1)
      return F("CNT-07", WARNING, `${f.h1s.length} main headings (H1)`,
        `Several H1s blur the page's topic: ${f.h1s.slice(0, 3).map((h) => `'${h.slice(0, 40)}'`).join(", ")}.`,
        "Keep one H1 and make the others H2.",
        "Often caused by a theme section or app adding its own H1. Change it to H2 in the section's settings or code.");
    return [];
  });

  rule("CNT-08", (f) => {
    const levels = f.headings.filter(([, t]) => t).map(([l]) => l);
    for (let i = 0; i + 1 < levels.length; i++) {
      const a = levels[i], b = levels[i + 1];
      if (b > a + 1)
        return F("CNT-08", TIP, `Heading levels skip (H${a} to H${b})`,
          "Skipped levels make the page outline harder for screen readers and search engines.", "Use headings in order: H1, then H2, then H3.");
    }
    return [];
  });

  rule("CNT-09", (f) => {
    if (f.page_type === "product") {
      const desc = f.products.map((p) => String(p.description || "")).join(" ");
      const n = desc.trim() ? desc.trim().split(/\s+/).length : f.word_count;
      if (n < 100)
        return F("CNT-09", WARNING, `Thin product description (about ${n} words)`,
          "Short descriptions give Google and shoppers little reason to choose this product.",
          "Write at least 100 words: what it is, who it's for, materials, sizes, care, delivery.", "Edit the product > Description.");
    }
    if (f.page_type === "collection" && f.word_count < 120)
      return F("CNT-09", WARNING, "Collection page has little or no intro text",
        "Collection pages rank better with a short introduction about the range.", "Add 50–150 words above or below the products.",
        "Products > Collections > edit > Description (your theme must show it).");
    return [];
  });

  function shingles(text, n) {
    n = n || 5;
    const ws = (String(text).toLowerCase().match(/[a-z0-9]+/g) || []);
    const out = new Set();
    for (let i = 0; i + n <= ws.length; i++) out.add(ws.slice(i, i + n).join(" "));
    return out;
  }

  rule("CNT-10", (f) => {
    if (f.page_type !== "product" || !f.competitor_descriptions.length) return [];
    const mine = f.products.map((p) => String(p.description || "")).join(" ").trim() || f.main_text;
    const a = shingles(mine);
    if (a.size < 20) return [];
    let best = 0;
    for (const o of f.competitor_descriptions) {
      if (!o) continue;
      const b = shingles(o);
      let both = 0;
      a.forEach((x) => { if (b.has(x)) both++; });
      best = Math.max(best, both / a.size);
    }
    if (best >= 0.5)
      return F("CNT-10", WARNING, `Description is ${Math.round(best * 100)}% the same as a competitor's`,
        "Copied (often manufacturer) descriptions give Google no reason to rank you over other sellers.",
        "Rewrite it in your own words with your own details and photos.", "Edit the product > Description.");
    return [];
  });

  rule("CNT-11", (f) => {
    if (!f.lang)
      return F("CNT-11", TIP, "Page language not set", "The <html lang> attribute tells browsers and Google the language.",
        'Add lang="en-GB" to the <html> tag.', 'In theme.liquid: <html lang="{{ request.locale.iso_code }}">.');
    return [];
  });

  // ---------------- Images ----------------

  rule("IMG-01", (f) => {
    const content = f.images.filter((i) => i.role !== "presentation" && i.alt !== "");
    const missing = content.filter((i) => i.alt === null || i.alt === undefined);
    if (missing.length)
      return F("IMG-01", WARNING, `${missing.length} of ${content.length} images have no description (alt text)`,
        "Alt text helps blind shoppers and lets your images appear in Google Images.", "Describe each product image in a few words.",
        "Products > open product > click each image > Add alt text.");
    return [];
  });


  rule("IMG-02", (f) => {
    if (f.page_type !== "product") return [];
    const big = f.images.filter((i) => (i.width || 0) >= 300 || i.src.includes("products/") || i.src.includes("/files/"));
    if (!big.length) return [];
    const alt = big[0].alt;
    if (alt == null || !alt.trim() || FILENAME_ALT.test(alt.trim()))
      return F("IMG-02", WARNING, "Main product image has no proper description", `Its alt text is ${!alt ? "missing" : `'${alt}'`}.`,
        "Describe the product in the image, e.g. 'Lavender soy candle in amber glass jar'.",
        "Products > open product > click the first image > Add alt text.");
    return [];
  });

  rule("IMG-04", (f) => {
    const missing = f.images.filter((i) => !i.width || !i.height);
    if (missing.length >= 3)
      return F("IMG-04", TIP, `${missing.length} images have no width/height`,
        "The page can jump around while images load (layout shift), which Google measures.", "Set width and height on images.",
        "Use Shopify's image_tag filter, which adds width and height automatically.");
    return [];
  });

  rule("IMG-06", (f) => {
    const named = f.images.filter((i) => i.alt && FILENAME_ALT.test(i.alt.trim()));
    if (named.length >= 2)
      return F("IMG-06", TIP, `${named.length} images use a file name as alt text`,
        `For example "${named[0].alt.slice(0, 40)}". File names don't describe the image to blind visitors or Google Images.`,
        "Replace them with a few words describing what the image shows.",
        "Products > open product > click the image > Edit alt text.");
    return [];
  });
  rule("IDX-13", (f) => {
    if (f.uncrawlable_links >= 3)
      return F("IDX-13", TIP, `${f.uncrawlable_links} links search engines can't follow`,
        "Links with no href, or a javascript: href, work for visitors but crawlers can't follow them to find your pages.",
        'Use normal <a href="/page"> links for navigation.');
    return [];
  });
  rule("TEC-08", (f) => {
    if (f.page_type === "home" && f.has_robots_txt === false)
      return F("TEC-08", TIP, "No robots.txt file",
        "Crawlers treat a missing robots.txt as 'allow everything', which is fine, but you lose the place to list your sitemap and control crawlers.",
        "Add /robots.txt with 'User-agent: *', 'Allow: /' and a 'Sitemap:' line.");
    return [];
  });
  rule("IMG-05", (f) => {
    // A theme that already marks a priority (hero) image, or loads an early image eagerly, has handled LCP.
    if (f.images.some((i) => i.fetchpriority === "high")) return [];
    if (f.images.slice(0, 3).some((i) => i.loading === "eager")) return [];
    const big = f.images.slice(0, 3).filter((i) => (i.width || 0) >= 300);
    const first = big.length ? big : f.images.slice(0, 1);
    if (first.length && first[0].loading === "lazy" && (f.page_type === "home" || f.page_type === "product"))
      return F("IMG-05", WARNING, "Main image is lazy-loaded", "The first big image loads late, which slows Largest Contentful Paint.",
        'Don\'t lazy-load the first image; consider fetchpriority="high".', "In the theme, give the first image loading: 'eager' in image_tag.");
    return [];
  });

  rule("IMG-03", (f) => {
    const imgs = (f.vitals && f.vitals.heavy_images) || [];
    if (imgs.length) {
      const first = imgs[0];
      return F("IMG-03", TIP, `${imgs.length} image${plural(imgs.length, "s")} could be smaller or in a modern format`,
        `Large or old-format images slow the page. Example: ${first.url.slice(0, 100)} (${first.kb} KB).`,
        "Compress images and serve WebP/AVIF.",
        "Upload images no wider than 2048px; Shopify's CDN serves WebP when you use image_url / image_tag in the theme.");
    }
    return [];
  });

  // ---------------- Links ----------------

  rule("LNK-01", (f) => {
    const broken = Object.entries(f.link_statuses).filter(([, s]) => s >= 400 && !UNCHECKED_STATUSES.has(s)).map(([u]) => u);
    if (broken.length)
      return F("LNK-01", WARNING, `${broken.length} broken internal link${plural(broken.length, "s")}`,
        "Links to missing pages waste visitors' clicks and Google's crawl. First: " + broken[0],
        "Update or remove the links, or redirect the missing pages.",
        "Online Store > Navigation > URL Redirects, and check menus under Navigation.");
    return [];
  });

  rule("LNK-02", (f) => {
    if (f.status === 200 && f.internal_links.length < 3)
      return F("LNK-02", TIP, "Very few internal links", "Pages with few links in or out are harder for Google to find and value.",
        "Link to related products and collections.");
    return [];
  });

  rule("LNK-03", (f) => {
    if (f.vague_anchor_texts.length)
      return F("LNK-03", TIP, `${f.vague_anchor_texts.length} links say only '${f.vague_anchor_texts[0]}'`,
        "Link text should say where it goes.", "Use descriptive link text, like 'See our soy candles'.");
    return [];
  });

  rule("LNK-04", (f) => {
    const redirected = Object.entries(f.link_statuses).filter(([, s]) => s >= 300 && s < 400).map(([u]) => u);
    if (redirected.length)
      return F("LNK-04", TIP, `${redirected.length} internal links go through a redirect`,
        "Linking straight to the final address is faster. First: " + redirected[0], "Update the links to the final address.");
    return [];
  });

  rule("LNK-05", (f) => {
    if (f.external_blank_no_noopener)
      return F("LNK-05", TIP, `${f.external_blank_no_noopener} external links open a new tab without rel=noopener`,
        "A small security and performance issue.", 'Add rel="noopener" to links with target="_blank".');
    return [];
  });

  // ---------------- Structured data and ecommerce ----------------

  function offers(p) {
    const out = arr(p.offers).slice();
    for (const v of arr(p.hasVariant)) if (v && typeof v === "object" && v.offers) out.push(...arr(v.offers));
    return out.filter((x) => x && typeof x === "object");
  }
  function offerPrice(o) {
    for (const key of ["price", "lowPrice"]) {
      const v = o[key];
      if (v === undefined || v === null) continue;
      const n = parseFloat(String(v).replace(/,/g, ""));
      if (Number.isFinite(n) && /^\s*-?[\d.,]+\s*$/.test(String(v))) return n;
    }
    return null;
  }

  rule("ECO-01", (f) => {
    if (f.page_type === "product" && f.status === 200 && !f.products.length)
      return F("ECO-01", CRITICAL, "No Product structured data", "Google can't show price, stock or review stars for this product in results.",
        "Add Product JSON-LD with name, image, offers (price, currency, availability).",
        "Most modern Shopify themes include it. If yours doesn't, switch to a current theme or use an SEO app that adds Product schema.");
    return [];
  });

  rule("ECO-02", (f) => {
    if (!f.products.length) return [];
    const os = offers(f.products[0]);
    if (!os.length)
      return F("ECO-02", CRITICAL, "Product data has no price (offers)", "Without offers, Google won't show price or stock.",
        "Add offers with price, priceCurrency and availability.");
    const o = os[0];
    const missing = ["priceCurrency", "availability"].filter((k) => !o[k]).concat(offerPrice(o) !== null ? [] : ["price"]);
    if (missing.length)
      return F("ECO-02", CRITICAL, "Product price data is incomplete", `Missing: ${missing.join(", ")}.`, "Add the missing fields to the offer.");
    return [];
  });

  rule("ECO-03", (f) => {
    if (!f.products.length || !f.visible_prices.length) return [];
    const prices = [...new Set(offers(f.products[0]).map(offerPrice).filter((p) => p !== null))];
    if (prices.length && !f.visible_prices.some((v) => prices.some((p) => Math.abs(v - p) < 0.01)))
      return F("ECO-03", CRITICAL, "Price in Google data doesn't match the price on the page",
        `Structured data says ${g(Math.min(...prices))}; the page shows ${g(f.visible_prices[0])}. Google can penalise mismatches in Shopping.`,
        "Make the structured data use the same price as the page.",
        "Usually a theme and an app both outputting Product data, or a discount app changing only the visible price.");
    return [];
  });

  rule("ECO-04", (f) => {
    if (!f.products.length) return [];
    const p = f.products[0];
    const missing = ["image", "brand"].filter((k) => !p[k]);
    if (!["sku", "gtin", "gtin13", "gtin12", "gtin8", "gtin14", "mpn", "productGroupID"].some((k) => p[k])) missing.push("sku/gtin/mpn");
    if (missing.length)
      return F("ECO-04", WARNING, "Product data is missing details", `Missing: ${missing.join(", ")}.`,
        "Add brand, image and an identifier (GTIN barcode if you have one).",
        "Products > edit > Vendor (brand), SKU and Barcode fields feed this in most themes.");
    return [];
  });

  rule("ECO-05", (f) => {
    if (f.page_type === "product" && f.reviews_visible && f.products.length && !f.products.some((p) => p.aggregateRating || p.review) && !f.json_ld_types.includes("AggregateRating"))
      return F("ECO-05", WARNING, "Reviews on the page but no review stars for Google",
        "Shoppers can see reviews, but Google can't, so no stars in results.", "Add aggregateRating to the Product data.",
        "Most review apps (Judge.me, Yotpo, Okendo) have a setting to add review schema. Turn it on.");
    return [];
  });

  rule("ECO-06", (f) => {
    if (!f.products.length) return [];
    const os = offers(f.products[0]);
    const ship = os.some((o) => o.shippingDetails);
    const ret = os.some((o) => o.hasMerchantReturnPolicy);
    if (os.length && (!ship || !ret)) {
      const missing = [];
      if (!ship) missing.push("shipping details");
      if (!ret) missing.push("returns policy");
      return F("ECO-06", WARNING, `No ${missing.join(" or ")} in product data`,
        "Google shows delivery costs and returns in free product listings when they're in the data.",
        "Add shippingDetails and hasMerchantReturnPolicy to offers.",
        "Set them in Google Merchant Center (Shipping and returns), or use an SEO app that adds them to schema.");
    }
    return [];
  });

  rule("ECO-07", (f) => {
    if (f.page_type !== "product" || !f.products.length) return [];
    // Only the product's own buy area: a sold-out size in a dropdown or another product's widget doesn't count.
    const text = (f.buy_text || f.main_text).toLowerCase().slice(0, 3000);
    const looksOos = text.includes("sold out") || text.includes("out of stock");
    const avail = offers(f.products[0]).map((o) => String(o.availability || "")).join(" ");
    if (looksOos && avail.includes("InStock") && !avail.includes("OutOfStock"))
      return F("ECO-07", WARNING, "Page says sold out but data says in stock", "Google may show the product as available when it isn't.",
        "Make availability match: OutOfStock when sold out.");
    return [];
  });

  rule("ECO-08", (f) => {
    if (!f.products.length) return [];
    const p = f.products[0];
    const types = arr(p["@type"]);
    const multi = Array.isArray(p.offers) && p.offers.length > 1;
    const low = f.main_text.toLowerCase().slice(0, 4000);
    if (!multi && !types.includes("ProductGroup") && /\b(size|colour|color)\b/.test(low) && low.includes("select"))
      return F("ECO-08", TIP, "Variants aren't described in product data",
        "Google can show size and colour options when each variant has its own offer.", "Use ProductGroup with hasVariant, or one offer per variant.");
    return [];
  });

  rule("ECO-09", (f) => {
    let out = [];
    if (f.page_type === "collection" && !f.has_breadcrumbs)
      out = out.concat(F("ECO-09", TIP, "No breadcrumb data on collection page", "Breadcrumbs can replace the URL in Google results.",
        "Add BreadcrumbList structured data."));
    if (f.page_type === "home" && (!f.organization || !f.has_website_schema)) {
      const missing = [["Organization", f.organization], ["WebSite", f.has_website_schema]].filter(([, ok]) => !ok).map(([x]) => x);
      out = out.concat(F("ECO-09", TIP, `Home page has no ${missing.join(" or ")} data`,
        "Helps Google show your brand name, logo and site search.", "Add Organization (logo, social links) and WebSite JSON-LD.",
        "Many themes add this when your logo and social links are set in Theme settings."));
    }
    return out;
  });

  rule("ECO-10", (f) => {
    let out = [];
    if (f.json_ld_errors)
      out = out.concat(F("ECO-10", WARNING, `${f.json_ld_errors} broken structured-data block${plural(f.json_ld_errors, "s")}`,
        "Google ignores JSON-LD it can't read.", "Fix the JSON syntax (test with Google's Rich Results Test)."));
    if (f.products.length > 1) {
      const names = new Set(f.products.map((p) => String(p.name)));
      const prices = new Set(f.products.map((p) => { const o = offers(p)[0]; return o ? offerPrice(o) : null; }).filter((x) => x !== null));
      if (prices.size > 1 || names.size > 1)
        out = out.concat(F("ECO-10", WARNING, `${f.products.length} different Product data blocks`, "Conflicting product data confuses Google.",
          "Keep one Product block.", "Usually the theme and an SEO or review app both add Product schema. Turn one off."));
    }
    return out;
  });

  rule("ECO-11", (f) => {
    if (f.page_type !== "product") return [];
    const text = (f.products.map((p) => String(p.description || "")).join(" ") + " " + f.main_text).toLowerCase();
    const found = ["size", "material", "dimension", "weight", "care", "ingredient", "made from", "fit", "cm", "mm"].filter((w) => text.includes(w));
    if (found.length < 2)
      return F("ECO-11", TIP, "Few buying details", "Shoppers (and AI assistants) look for size, materials, dimensions and care.",
        "Add a short specs list to the description.");
    return [];
  });

  rule("ECO-12", (f) => {
    if (f.page_type !== "product" || !f.products.length || !f.compare_at_prices.length) return [];
    const prices = offers(f.products[0]).map(offerPrice).filter((p) => p !== null);
    const was = Math.max(...f.compare_at_prices);
    const shown = f.visible_prices.length ? Math.min(...f.visible_prices) : was;
    if (prices.length && prices.some((p) => Math.abs(p - was) < 0.01) && shown < was)
      return F("ECO-12", TIP, "Sale price not reflected in product data", `The page shows a reduced price but the data still says ${g(was)}.`,
        "Use the sale price as the offer price (optionally add priceSpecification for the original price).");
    return [];
  });

  // ---------------- Social ----------------

  rule("SOC-01", (f) => {
    const missing = ["og:title", "og:description", "og:image"].filter((k) => !f.og[k]);
    if (missing.length)
      return F("SOC-01", WARNING, `Missing social sharing tags: ${missing.join(", ")}`,
        "Links shared on Facebook, WhatsApp and others look bare without them.", "Add Open Graph tags.",
        "Most themes add these; set a social sharing image in Online Store > Preferences.");
    return [];
  });

  rule("SOC-02", (f) => {
    const w = parseInt(f.og["og:image:width"] || 0, 10), h = parseInt(f.og["og:image:height"] || 0, 10);
    if (!Number.isFinite(w) || !Number.isFinite(h)) return [];
    if (w && h && (w < 1200 || h < 630))
      return F("SOC-02", TIP, `Social image is small (${w}×${h})`, "Shared links look best with an image of at least 1200×630.",
        "Use a larger image.", "Online Store > Preferences > Social sharing image.");
    return [];
  });

  rule("SOC-03", (f) => {
    if (!f.twitter_card)
      return F("SOC-03", TIP, "No twitter:card tag", "Controls how links look on X (Twitter).", 'Add <meta name="twitter:card" content="summary_large_image">.');
    return [];
  });

  // ---------------- Technical ----------------

  rule("TEC-01", (f) => {
    if (f.status === 200 && !f.viewport)
      return F("TEC-01", CRITICAL, "Not set up for mobile (no viewport tag)",
        "Google ranks the mobile version of your site. Without a viewport tag the page shows zoomed out on phones.",
        'Add <meta name="viewport" content="width=device-width, initial-scale=1">.');
    return [];
  });

  rule("TEC-02", (f) => {
    const v = f.vitals || {};
    const poor = [
      ["Largest Contentful Paint", "lcp_rating", `${((v.lcp_ms || 0) / 1000).toFixed(1)}s`],
      ["Interaction to Next Paint", "inp_rating", `${Math.round(v.inp_ms || 0)}ms`],
      ["Layout shift", "cls_rating", `${(v.cls || 0).toFixed(2)}`],
    ].filter(([, key]) => v[key] === "poor");
    if (poor.length) {
      const src = v.source === "field" ? "real visitors (Chrome data)" : v.source === "visit" ? "your visit just now" : "a lab test";
      return F("TEC-02", WARNING, "Page speed is poor (Core Web Vitals)",
        `From ${src}: ` + poor.map(([n, , val]) => `${n} ${val}`).join(", ") + ". Slow pages rank and convert worse.",
        "Remove unused apps and scripts, compress images, avoid lazy-loading the main image.",
        "Each Shopify app adds code; uninstall ones you don't use and remove their leftover theme code.");
    }
    return [];
  });

  rule("TEC-03", (f) => {
    const v = f.vitals || {};
    if (["lcp_rating", "inp_rating", "cls_rating"].some((k) => v[k] === "poor")) return [];
    const meh = [["loading (LCP)", "lcp_rating"], ["responsiveness (INP)", "inp_rating"], ["layout shift (CLS)", "cls_rating"]]
      .filter(([, k]) => v[k] === "needs_improvement").map(([n]) => n);
    if (meh.length)
      return F("TEC-03", TIP, "Page speed needs improvement", "Core Web Vitals need work on " + meh.join(", ") + ".",
        "See the PageSpeed Insights report for this page for specific fixes.");
    return [];
  });

  rule("TEC-04", (f) => {
    if (f.html_bytes > 1000000 || f.blocking_head_resources > 50)
      return F("TEC-04", TIP, "Heavy page code", `HTML is ${Math.floor(f.html_bytes / 1024)} KB with ${f.blocking_head_resources} render-blocking files.`,
        "Remove unused apps and scripts.", "Uninstalled Shopify apps often leave code in theme.liquid; remove it.");
    return [];
  });

  rule("TEC-05", (f) => {
    // Judged on the HTML as first delivered (what Google's first pass and AI crawlers read).
    const words = f.raw ? f.raw.mainWords : f.word_count;
    const scripts = f.raw ? f.raw.scripts : f.script_count;
    if (f.status === 200 && words < 40 && scripts > 10)
      return F("TEC-05", WARNING, "Content seems to need JavaScript",
        `Only about ${words} words are in the page's HTML. Google and AI tools may not see the rest.`,
        "Render important content in the HTML (server-side).");
    return [];
  });

  rule("TEC-06", (f) => {
    if (f.page_type === "home" && !f.favicon)
      return F("TEC-06", TIP, "No favicon", "Google shows the favicon next to your result on mobile.", "Add a site icon.",
        "Online Store > Themes > Customize > Theme settings > Favicon.");
    return [];
  });

  rule("TEC-07", (f) => {
    if (f.https === false)
      return F("TEC-07", CRITICAL, "Page isn't secure (no HTTPS)",
        "Browsers mark the page 'Not secure' and Google prefers secure pages.",
        "Serve the site over HTTPS and redirect http:// to https://.",
        "Online Store > Domains: make sure SSL is active (Shopify provides it free).");
    return [];
  });

  // ---------------- AI-search readiness ----------------

  rule("AIR-01", (f) => {
    let out = [];
    if (f.robots_blocked_ai_search.length)
      out = out.concat(F("AIR-01", CRITICAL, "AI search tools are blocked",
        `robots.txt blocks ${f.robots_blocked_ai_search.join(", ")}, so ChatGPT, Perplexity and similar can't cite your site.`,
        "Allow AI search crawlers in robots.txt.", "Online Store > Themes > Edit code > robots.txt.liquid."));
    if (f.robots_blocked_ai_training.length && f.page_type === "home")
      out = out.concat(F("AIR-01", INFO, "AI training crawlers are blocked",
        `robots.txt blocks ${f.robots_blocked_ai_training.join(", ")}. That's a business choice, not an error.`,
        "No action needed unless you want your content used for AI training."));
    return out;
  });

  rule("AIR-02", (f) => {
    // The web app reads static HTML; here we check the HTML as first delivered when we have it.
    const raw = f.raw;
    const hasProducts = raw ? raw.products > 0 : f.products.length > 0;
    const hasPrices = raw ? raw.visiblePrices > 0 || raw.ogPrice : f.visible_prices.length > 0 || !!f.og["og:price:amount"];
    if (f.page_type === "product" && !hasProducts && !hasPrices)
      return F("AIR-02", WARNING, "Price isn't in the page's HTML",
        "Price and stock seem to load only with JavaScript or in images, so AI assistants and Google may miss them.",
        "Put price, availability and key specs in the HTML.");
    return [];
  });

  rule("AIR-03", (f) => {
    if ((f.page_type === "product" || f.page_type === "collection") && !f.has_faq)
      return F("AIR-03", TIP, "No FAQ section", "AI assistants and Google pick up clear answers to common buyer questions.",
        "Add 3–5 FAQs (delivery, sizing, care, returns).",
        "Add a collapsible-content section in the theme editor, or use metafields for per-product FAQs.");
    return [];
  });

  rule("AIR-04", (f) => {
    if (f.page_type === "home" && f.has_llms_txt === false)
      return F("AIR-04", INFO, "No /llms.txt (optional)",
        "A community proposal that summarises your site for AI tools. Google says it doesn't use it, and no major AI " +
        "search engine has confirmed using it, so it doesn't affect your score.",
        "Optional: add /llms.txt with a short description and links to your key pages.");
    return [];
  });

  rule("AIR-05", (f) => {
    if (f.page_type === "home" && !(f.organization && f.organization.sameAs && f.organization.sameAs.length))
      return F("AIR-05", TIP, "Brand isn't linked to your social profiles",
        "Organization data with sameAs links helps Google and AI tools recognise your brand.",
        "Add Organization JSON-LD with sameAs links to your social profiles.",
        "Add your social links in Theme settings > Social media; many themes then output them.");
    return [];
  });

  // AIR-06 (buying guides) and AIR-07 (Merchant Center) need the owner's input; they run in the web app only.

  rule("AIR-08", (f) => {
    if (!f.raw || f.status !== 200) return [];
    const seen = f.rendered_words, raw = f.raw.words;
    if (seen >= 150 && raw < seen * 0.5)
      return F("AIR-08", WARNING, `AI crawlers see only ${Math.round((raw / seen) * 100)}% of this page's text`,
        `Shoppers see about ${seen} words, but the HTML first delivered has about ${raw}. ChatGPT, Claude and Perplexity crawlers don't run JavaScript, so they miss the rest.`,
        "Render product details, prices and FAQs in the HTML, not only with JavaScript (apps, widgets, tabs that load later).",
        "Review and FAQ apps often load by JavaScript. Choose apps that output their content in the theme's HTML.");
    return [];
  });

  rule("AIR-09", (f) => {
    const r = f.meta_robots + "," + f.x_robots_tag;
    if (r.includes("nosnippet") || /max-snippet\s*:\s*0\b/.test(r))
      return F("AIR-09", WARNING, "Page forbids quoting (nosnippet)",
        "Google and AI answers can't quote text from this page, so it rarely gets cited.",
        "Remove nosnippet / max-snippet:0 from the robots tag unless you need it.",
        "Check theme.liquid and SEO apps for a robots meta tag with nosnippet.");
    return [];
  });

  // ---------------- Running and scoring ----------------

  // Extra how-to steps for WordPress (Yoast / Rank Math), shown when the page runs on WordPress.
  const FIX_WORDPRESS = {
    "IDX-01": "Edit the page > Yoast SEO > Advanced > 'Allow search engines to show this page' = Yes. Also check Settings > Reading > 'Discourage search engines' is off.",
    "IDX-04": "Yoast and Rank Math add canonicals automatically; if missing, check the SEO plugin is active.",
    "CNT-01": "Edit the page > Yoast/Rank Math box > SEO title.",
    "CNT-02": "Edit the page > Yoast/Rank Math box > SEO title.",
    "CNT-05": "Edit the page > Yoast/Rank Math box > Meta description.",
    "CNT-06": "Edit the page > Yoast/Rank Math box > Meta description.",
    "IMG-01": "Media > Library > click each image > Alternative Text.",
    "ECO-01": "WooCommerce adds Product schema; Yoast WooCommerce SEO or Rank Math improve it.",
    "ECO-04": "Products > edit > Inventory > SKU, and add a brand (Products > Brands in WooCommerce 9.6+).",
    "ECO-06": "Rank Math Pro and Yoast WooCommerce SEO can add shipping and returns to Product schema.",
    "SOC-01": "Yoast > Social, or Rank Math > Titles & Meta > Social, sets Open Graph tags.",
    "AIR-01": "Yoast and Rank Math let you edit robots.txt under Tools > File editor.",
    "AIR-05": "Yoast > Settings > Site representation > Other profiles (adds sameAs).",
  };

  function runRules(facts) {
    let out = [];
    for (const [, fn] of RULES) out = out.concat(fn(facts));
    return out;
  }

  // Start at 100. Critical -15 (max 45), warning -5 (max 30), tip -1 (max 10). Same as rules.py score().
  function score(findings) {
    const c = findings.filter((x) => x.severity === CRITICAL).length;
    const w = findings.filter((x) => x.severity === WARNING).length;
    const t = findings.filter((x) => x.severity === TIP).length;
    return Math.max(0, 100 - Math.min(45, 15 * c) - Math.min(30, 5 * w) - Math.min(10, t));
  }

  const SEVERITY_ORDER = { critical: 0, warning: 1, tip: 2, info: 3 };

  function audit(data) {
    const facts = buildFacts(data);
    let findings = runRules(facts);
    const wp = data.platform === "wordpress" || data.platform === "woocommerce";
    findings = findings.map((x) => Object.assign({}, x, {
      fix_platform: data.platform === "shopify" ? x.fix_shopify : wp ? FIX_WORDPRESS[x.rule] || "" : "",
    }));
    findings.sort((a, b) => SEVERITY_ORDER[a.severity] - SEVERITY_ORDER[b.severity] || a.rule.localeCompare(b.rule));
    const categories = {};
    for (const [prefix, name] of Object.entries(CATEGORIES)) {
      const mine = findings.filter((x) => x.rule.startsWith(prefix + "-"));
      categories[name] = { score: score(mine), issues: mine.filter((x) => x.severity !== INFO).length };
    }
    const ran = new Set(RULES.map(([id]) => id));
    const failed = new Set(findings.filter((x) => x.severity !== INFO).map((x) => x.rule));
    return {
      rule_version: RULE_VERSION,
      score: score(findings),
      grade: grade(score(findings)),
      categories,
      findings,
      counts: {
        critical: findings.filter((x) => x.severity === CRITICAL).length,
        warning: findings.filter((x) => x.severity === WARNING).length,
        tip: findings.filter((x) => x.severity === TIP).length,
        passed: [...ran].filter((id) => !failed.has(id)).length,
        total: ran.size,
      },
      facts,
    };
  }

  function grade(s) {
    return s >= 90 ? "Excellent" : s >= 75 ? "Good" : s >= 55 ? "Needs work" : "Poor";
  }

  const api = {
    RULE_VERSION, CATEGORIES, AI_SEARCH_BOTS, AI_TRAINING_BOTS, AI_BOT_INFO,
    ruleIds: () => RULES.map(([id]) => id),
    buildFacts, runRules, score, audit, grade, offers, offerPrice,
  };
  root.CWRules = api;
  if (typeof module !== "undefined" && module.exports) {
    if (!root.CWRobots) root.CWRobots = require("./robots.js");
    module.exports = api;
  }
})(typeof globalThis !== "undefined" ? globalThis : this);
