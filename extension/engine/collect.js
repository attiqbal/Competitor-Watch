/*
 * Competitor Watch – page data collector.
 *
 * Reads facts from a page (no judgements; those live in rules.js) and returns plain JSON.
 * It runs in two places:
 *   1. Injected into the open tab with chrome.scripting (rendered page, can measure speed).
 *   2. On a competitor page read in a background tab, the same way.
 * It can also run on a Document built with DOMParser (static HTML, used by tests and as a fallback).
 *
 * Nothing collected here leaves the user's computer.
 */
(function (root) {
  "use strict";

  const MAX_TEXT_SAMPLE = 20000;
  const STOP = new Set(("a an and are as at be but by for from has have i if in into is it its of on or our so " +
    "that the their them then there these they this to was we were what when which who will with you your yours " +
    "can do does not no yes all any more most other some such than too very just also about over only out up " +
    "how why where my me us he she his her new get one two use free shop buy now more add cart menu home search " +
    "log sign account view see").split(" "));

  const clean = (s) => (s || "").replace(/\s+/g, " ").trim();
  const words = (s) => clean(s).split(" ").filter((w) => /[\p{L}\p{N}]/u.test(w));

  function attr(el, name) {
    return el ? el.getAttribute(name) : null;
  }

  function metaContent(doc, key) {
    const el = doc.querySelector(`meta[name="${key}" i]`) || doc.querySelector(`meta[property="${key}" i]`);
    return el ? clean(el.getAttribute("content")) : null;
  }

  function absUrl(href, base) {
    try { return new URL(href, base).href; } catch (e) { return null; }
  }

  // Text a reader sees. On a rendered page we use innerText; on a parsed document we strip non-content tags.
  function visibleText(doc, rendered) {
    const body = doc.body;
    if (!body) return "";
    if (rendered && typeof body.innerText === "string") return body.innerText;
    const clone = body.cloneNode(true);
    clone.querySelectorAll("script,style,noscript,template,svg,iframe").forEach((n) => n.remove());
    return clone.textContent || "";
  }

  function syllables(word) {
    const w = word.toLowerCase().replace(/[^a-z]/g, "");
    if (!w) return 0;
    if (w.length <= 3) return 1;
    const m = w.replace(/(?:[^laeiouy]es|ed|[^laeiouy]e)$/, "").replace(/^y/, "").match(/[aeiouy]{1,2}/g);
    return Math.max(1, m ? m.length : 1);
  }

  function readability(text) {
    const sample = text.slice(0, MAX_TEXT_SAMPLE);
    const sentences = sample.split(/[.!?]+\s/).filter((s) => words(s).length > 2);
    const ws = words(sample).filter((w) => /[a-z]/i.test(w));
    if (ws.length < 50 || sentences.length < 3) return null;
    const syl = ws.reduce((n, w) => n + syllables(w), 0);
    const flesch = 206.835 - 1.015 * (ws.length / sentences.length) - 84.6 * (syl / ws.length);
    return { flesch: Math.round(Math.max(0, Math.min(100, flesch))), avgSentenceWords: Math.round(ws.length / sentences.length) };
  }

  function topTerms(text, n) {
    const counts = new Map();
    const ws = words(text.toLowerCase().slice(0, MAX_TEXT_SAMPLE)).map((w) => w.replace(/^[^\p{L}\p{N}]+|[^\p{L}\p{N}]+$/gu, ""));
    for (const w of ws) {
      if (w.length < 3 || STOP.has(w) || /^\d+$/.test(w)) continue;
      counts.set(w, (counts.get(w) || 0) + 1);
    }
    return [...counts.entries()].sort((a, b) => b[1] - a[1]).slice(0, n).map(([term, count]) => ({ term, count }));
  }

  // ---------- Structured data ----------

  function typesOf(node) {
    const t = node && node["@type"];
    return [].concat(t || []).map((x) => String(x).replace(/^https?:\/\/schema\.org\//, ""));
  }

  function flattenJsonLd(data, out) {
    if (!data || typeof data !== "object") return out;
    if (Array.isArray(data)) { data.forEach((d) => flattenJsonLd(d, out)); return out; }
    if (data["@type"]) out.push(data);
    if (data["@graph"]) flattenJsonLd(data["@graph"], out);
    // Nested entities that matter on their own (e.g. Product inside WebPage.mainEntity).
    for (const key of ["mainEntity", "itemListElement", "hasVariant", "about"]) {
      const v = data[key];
      if (v && typeof v === "object") {
        [].concat(v).forEach((x) => { if (x && x["@type"] && !out.includes(x)) flattenJsonLd(x, out); });
      }
    }
    return out;
  }

  function microdataItems(doc) {
    const items = [];
    doc.querySelectorAll("[itemscope][itemtype]").forEach((el) => {
      if (el.parentElement && el.parentElement.closest("[itemscope]") && el.hasAttribute("itemprop")) return; // nested property
      const type = (el.getAttribute("itemtype") || "").split(/\s+/)[0].replace(/^https?:\/\/schema\.org\//, "");
      const props = {};
      el.querySelectorAll("[itemprop]").forEach((p) => {
        const name = p.getAttribute("itemprop");
        const owner = p.parentElement && p.parentElement.closest("[itemscope]");
        let value = p.getAttribute("content") || p.getAttribute("href") || p.getAttribute("src") || clean(p.textContent).slice(0, 200);
        if (p.hasAttribute("itemscope")) value = { "@type": (p.getAttribute("itemtype") || "").replace(/^https?:\/\/schema\.org\//, "") };
        if (owner === el || (owner && owner.hasAttribute("itemprop") && owner.parentElement && owner.parentElement.closest("[itemscope]") === el)) {
          if (owner === el) props[name] = props[name] || value;
          else {
            const parentName = owner.getAttribute("itemprop");
            if (typeof props[parentName] !== "object" || !props[parentName]) props[parentName] = { "@type": "Thing" };
            if (props[parentName][name] === undefined) props[parentName][name] = value;
          }
        }
      });
      items.push({ "@type": type, ...props, "@source": "microdata" });
    });
    return items;
  }

  function pick(obj, keys) {
    const out = {};
    for (const k of keys) if (obj[k] !== undefined) out[k] = obj[k];
    return out;
  }

  // Copy of a JSON-LD node without huge strings or deep nesting (keeps messages small).
  function trimNode(v, depth) {
    if (depth > 6) return null;
    if (typeof v === "string") return v.length > 4000 ? v.slice(0, 4000) : v;
    if (Array.isArray(v)) return v.slice(0, 60).map((x) => trimNode(x, depth + 1));
    if (v && typeof v === "object") {
      const out = {};
      for (const k of Object.keys(v).slice(0, 80)) out[k] = trimNode(v[k], depth + 1);
      return out;
    }
    return v;
  }

  function first(v) {
    return Array.isArray(v) ? v[0] : v;
  }

  function summariseProduct(p) {
    const offersRaw = [].concat(p.offers || []);
    const variants = [].concat(p.hasVariant || []);
    variants.forEach((v) => offersRaw.push(...[].concat(v.offers || [])));
    const offers = offersRaw.flatMap((o) => (o && typesOf(o).includes("AggregateOffer") && o.offers ? [o, ...[].concat(o.offers)] : [o])).filter(Boolean);
    const o = offers[0] || {};
    const price = o.price ?? o.lowPrice ?? (o.priceSpecification && first(o.priceSpecification).price);
    const currency = o.priceCurrency || (o.priceSpecification && first(o.priceSpecification).priceCurrency);
    const brand = p.brand && (typeof p.brand === "string" ? p.brand : p.brand.name);
    const rating = p.aggregateRating || null;
    const anyOffer = (key) => offers.some((x) => x && x[key]) || !!p[key];
    return {
      name: clean(typeof p.name === "string" ? p.name : ""),
      hasImage: !!(p.image && [].concat(p.image).length),
      hasDescription: !!clean(typeof p.description === "string" ? p.description : "").length,
      brand: brand ? clean(String(brand)) : null,
      sku: p.sku || (variants[0] && variants[0].sku) || null,
      gtin: p.gtin || p.gtin13 || p.gtin12 || p.gtin14 || p.gtin8 || (variants[0] && (variants[0].gtin || variants[0].gtin13)) || null,
      mpn: p.mpn || null,
      offerCount: offers.length,
      price: price !== undefined && price !== null && price !== "" ? Number(price) : null,
      currency: currency || null,
      availability: o.availability ? String(o.availability).replace(/^https?:\/\/schema\.org\//, "") : null,
      hasShipping: anyOffer("shippingDetails"),
      hasReturns: anyOffer("hasMerchantReturnPolicy"),
      itemCondition: o.itemCondition ? String(o.itemCondition).replace(/^https?:\/\/schema\.org\//, "") : null,
      rating: rating ? { value: Number(rating.ratingValue) || null, count: Number(rating.reviewCount || rating.ratingCount) || null } : null,
      reviewCount: [].concat(p.review || []).length,
      descWords: words(typeof p.description === "string" ? p.description : "").length,
      source: p["@source"] || "json-ld",
    };
  }

  function structuredData(doc) {
    const blocks = [];
    const nodes = [];
    doc.querySelectorAll('script[type="application/ld+json" i]').forEach((s) => {
      const text = (s.textContent || "").trim();
      if (!text) return;
      try {
        const data = JSON.parse(text);
        const flat = flattenJsonLd(data, []);
        blocks.push({ ok: true, types: [...new Set(flat.flatMap(typesOf))] });
        nodes.push(...flat);
      } catch (e) {
        blocks.push({ ok: false, error: String(e.message || e).slice(0, 120), snippet: text.slice(0, 80) });
      }
    });
    const micro = microdataItems(doc);
    nodes.push(...micro);
    const all = (t) => nodes.filter((n) => typesOf(n).includes(t));
    const productNodes = [...all("Product"), ...all("ProductGroup")].filter((n) => !n.isVariantOf);
    const products = productNodes.map(summariseProduct);
    // Raw product objects (trimmed) so rules.js can read them exactly like the Python engine does.
    const rawProducts = productNodes.map((n) => trimNode(n, 0));
    const org = all("Organization")[0] || all("OnlineStore")[0] || all("Corporation")[0] || all("LocalBusiness")[0] || all("Store")[0];
    const article = all("Article")[0] || all("BlogPosting")[0] || all("NewsArticle")[0];
    const faq = all("FAQPage")[0];
    const crumbs = all("BreadcrumbList")[0];
    return {
      blocks,
      rawProducts,
      items: nodes.filter((n) => n["@source"] !== "microdata").slice(0, 60).map((n) => trimNode(n, 0)),
      jsonLdErrors: blocks.filter((b) => !b.ok).length,
      hasFaqSchema: all("FAQPage").length > 0 || all("QAPage").length > 0,
      types: [...new Set(nodes.flatMap(typesOf))],
      microdataTypes: [...new Set(micro.flatMap(typesOf))],
      products,
      organization: org ? {
        name: org.name || null,
        sameAs: [].concat(org.sameAs || []).slice(0, 20),
        hasLogo: !!org.logo,
        sameAs: [].concat(org.sameAs || []).length,
        hasContact: !!(org.contactPoint || org.telephone || org.email || org.address),
        hasReturns: !!org.hasMerchantReturnPolicy,
      } : null,
      article: article ? {
        headline: !!article.headline,
        author: !!article.author,
        datePublished: article.datePublished || null,
        dateModified: article.dateModified || null,
      } : null,
      faqCount: faq ? [].concat(faq.mainEntity || []).length : 0,
      breadcrumb: crumbs ? [].concat(crumbs.itemListElement || []).length : 0,
      website: all("WebSite").length > 0,
    };
  }


  const MONEY_RE = /(?:£|\$|€)\s?(\d{1,3}(?:,\d{3})*(?:\.\d{1,2})?|\d+(?:\.\d{1,2})?)/g;
  const VAGUE = new Set(["click here", "read more", "here", "more", "learn more", "this link"]);

  function pageTypeOf(url, sd, og) {
    let path = "";
    try { path = new URL(url).pathname.replace(/\/+$/, ""); } catch (e) { /* keep "" */ }
    if (path === "" || path === "/") return "home";
    if ((path + "/").includes("/products/")) return "product";
    if ((path + "/").includes("/collections/")) return "collection";
    // Beyond Shopify URLs (same as app/seo/facts.py page_type_of).
    if (sd.products.length || (og["og:type"] || "").toLowerCase() === "product" || /\/product\//i.test(path + "/")) return "product";
    if (/\/(product-category|category)\//i.test(path + "/")) return "collection";
    return "other";
  }

  function num(v) {
    const n = parseInt(String(v == null ? "" : v).replace("px", ""), 10);
    return Number.isFinite(n) ? n : null;
  }

  function parityFacts(doc, url, u, rendered, sd) {
    const head = doc.head;
    const canonicals = [];
    let canonicalInBody = false;
    doc.querySelectorAll('link[rel][href]').forEach((l) => {
      const rels = (l.getAttribute("rel") || "").toLowerCase().split(/\s+/);
      if (rels.includes("canonical")) {
        canonicals.push(absUrl(l.getAttribute("href"), url));
        if (head && !head.contains(l)) canonicalInBody = true;
      }
    });

    let blocking = 0;
    if (head) {
      head.querySelectorAll("script[src]").forEach((el) => {
        const t = (el.getAttribute("type") || "").toLowerCase();
        if (!el.hasAttribute("async") && !el.hasAttribute("defer") && t !== "module" && t !== "application/ld+json") blocking++;
      });
      head.querySelectorAll("link[rel]").forEach((el) => {
        const media = el.getAttribute("media");
        if ((el.getAttribute("rel") || "").toLowerCase().split(/\s+/).includes("stylesheet") && (media === null || media === "all" || media === "screen")) blocking++;
      });
    }

    const mixed = [];
    if (u && u.protocol === "https:") {
      doc.querySelectorAll("img[src],script[src],iframe[src],source[src]").forEach((el) => {
        const s = el.getAttribute("src");
        if (s && s.startsWith("http://")) mixed.push(s);
      });
      doc.querySelectorAll("link[href]").forEach((el) => {
        const h = el.getAttribute("href");
        if (h.startsWith("http://") && (el.getAttribute("rel") || "").toLowerCase().includes("stylesheet")) mixed.push(h);
      });
    }

    const images = [];
    doc.querySelectorAll("img").forEach((img, i) => {
      if (i >= 400) return;
      images.push({
        src: (img.getAttribute("src") || img.getAttribute("data-src") || "").slice(0, 300),
        alt: img.hasAttribute("alt") ? img.getAttribute("alt") : null,
        width: num(img.getAttribute("width")) || (rendered && img.clientWidth > 0 && img.hasAttribute("width") ? img.clientWidth : null),
        height: num(img.getAttribute("height")),
        loading: (img.getAttribute("loading") || "").toLowerCase(),
        fetchpriority: (img.getAttribute("fetchpriority") || "").toLowerCase(),
        role: (img.getAttribute("role") || "").toLowerCase(),
        index: i,
      });
    });

    const host = u ? u.host.toLowerCase() : "";
    const seen = new Set();
    const internal = [];
    let blankNoOpener = 0;
    const vague = [];
    let uncrawlable = 0;
    doc.querySelectorAll("a").forEach((a) => {
      const href = (a.getAttribute("href") || "").trim();
      if ((!href && a.hasAttribute("onclick")) || /^javascript:/i.test(href)) uncrawlable++;
    });
    doc.querySelectorAll("a[href]").forEach((a) => {
      const href = (a.getAttribute("href") || "").trim();
      if (/^(#|mailto:|tel:|javascript:)/i.test(href)) return;
      const abs = absUrl(href, url);
      if (!abs) return;
      const absolute = abs.split("#")[0];
      let p;
      try { p = new URL(absolute); } catch (e) { return; }
      const text = clean(a.textContent);
      if (p.host.toLowerCase() === host) {
        if (!seen.has(absolute)) { seen.add(absolute); if (internal.length < 400) internal.push({ href: absolute, text: text.slice(0, 80) }); }
      } else if (a.getAttribute("target") === "_blank") {
        const rel = (a.getAttribute("rel") || "").toLowerCase().split(/\s+/);
        if (!rel.includes("noopener") && !rel.includes("noreferrer")) blankNoOpener++;
      }
      if (VAGUE.has(text.toLowerCase())) vague.push(text);
    });

    const visible = [], compareAt = [];
    const priceEls = new Set([...doc.querySelectorAll('[class*="price" i]'), ...doc.querySelectorAll('[itemprop="price"]')]);
    priceEls.forEach((el) => {
      if (el.closest("script,style,template")) return;
      const cls = (typeof el.className === "string" ? el.className : "").toLowerCase();
      const t = clean(el.textContent).slice(0, 200);
      const isWas = cls.includes("compare") || cls.includes("was") || (cls.includes("regular") && !cls.includes("sale")) || /^(s|del)$/i.test(el.tagName);
      for (const m of t.matchAll(MONEY_RE)) {
        const v = parseFloat(m[1].replace(/,/g, ""));
        if (Number.isFinite(v)) (isWas ? compareAt : visible).push(v);
      }
    });

    const mainEl = doc.querySelector("main") || doc.querySelector('[role="main"]') || doc.body;
    let mainText = "";
    if (mainEl) {
      if (rendered && typeof mainEl.innerText === "string") mainText = mainEl.innerText;
      else {
        const c = mainEl.cloneNode(true);
        c.querySelectorAll("script,style,noscript,template,svg").forEach((n) => n.remove());
        mainText = c.textContent || "";
      }
    }
    mainText = clean(mainText);
    const low = mainText.toLowerCase();
    // Buy-area text for ECO-07: no dropdown options (one size sold out) and no widgets showing other
    // products (frequently bought together, related, upsells, bundles, recently viewed).
    let buyText = "";
    if (mainEl) {
      const c = mainEl.cloneNode(true);
      c.querySelectorAll("script,style,noscript,template,svg,select,option,datalist,product-recommendations,complementary-products,recently-viewed-products").forEach((n) => n.remove());
      const OTHER = /(^|[-_ ])(fbt|frequently[-_ ]?bought|bought[-_ ]?together|related|recommend\w*|upsells?|up-sells?|cross[-_ ]?sells?|bundles?|you[-_ ]?may[-_ ]?also|also[-_ ]?like|recently[-_ ]?viewed|complementary)([-_ ]|$)/i;
      c.querySelectorAll("[class],[id]").forEach((n) => {
        const label = (n.getAttribute("class") || "") + " " + (n.getAttribute("id") || "");
        if (OTHER.test(label)) n.remove();
      });
      buyText = clean(c.textContent || "");
    }

    return {
      page_type: pageTypeOf(url, sd, Object.fromEntries([...doc.querySelectorAll('meta[property^="og:" i]')].map((m) => [m.getAttribute("property").toLowerCase(), m.getAttribute("content") || ""]))),
      canonicals,
      canonical_in_body: canonicalInBody,
      title_count: [...doc.querySelectorAll("title")].filter((t) => !t.closest("svg, symbol")).length,
      blocking_head_resources: blocking,
      script_count: doc.querySelectorAll("script").length,
      mixed_content: mixed.slice(0, 50),
      images: images,
      internal_links: internal,
      external_blank_no_noopener: blankNoOpener,
      vague_anchor_texts: vague.slice(0, 50),
      uncrawlable_links: uncrawlable,
      visible_prices: visible.slice(0, 50),
      compare_at_prices: compareAt.slice(0, 50),
      main_text: mainText.slice(0, 20000),
      buy_text: buyText.slice(0, 20000),
      word_count: mainText ? mainText.split(" ").length : 0,
      reviews_visible: /\b\d+(\.\d)?\s*(out of 5|stars?)\b|\b\d+\s+reviews?\b/.test(low),
      has_faq_text: low.includes("frequently asked") || /\bfaqs?\b/.test(low),
      twitter_card: (doc.querySelector('meta[name="twitter:card" i]') || { getAttribute: () => null }).getAttribute("content"),
      ...fullAuditFacts(doc, url, u, sd),
    };
  }

  // ---- Fuller-audit facts (Dec 2026), mirroring _more_facts() in app/seo/facts.py ----
  const HIDDEN_SEL = '[hidden],[aria-hidden="true"],[role="dialog"],dialog,details';
  const HIDDEN_CLASS = /(^|[-_ ])(modal|drawer|popup|cookie|mega-?menu|dropdown)([-_ ]|$)/i;
  function hiddenCtx(el) {
    if (el.closest(HIDDEN_SEL)) return true;
    for (let p = el; p && p.nodeType === 1; p = p.parentElement) {
      const st = (p.getAttribute("style") || "").replace(/\s/g, "").toLowerCase();
      if (st.includes("display:none") || HIDDEN_CLASS.test(typeof p.className === "string" ? p.className : "")) return true;
    }
    return false;
  }
  function accName(el) {
    if (clean(el.textContent)) return true;
    if ((el.getAttribute("aria-label") || "").trim() || (el.getAttribute("title") || "").trim() || el.getAttribute("aria-labelledby")) return true;
    const img = el.querySelector("img[alt]");
    if (img && img.getAttribute("alt").trim()) return true;
    const t = el.querySelector("title");
    return !!(t && clean(t.textContent));
  }
  const ANALYTICS = {
    "Google Analytics": ["googletagmanager.com/gtag/js", "google-analytics.com/analytics.js", "gtag('config'", 'gtag("config"'],
    "Google Tag Manager": ["googletagmanager.com/gtm.js", "GTM-"],
    "Shopify analytics": ["trekkie", "monorail-edge.shopifysvc.com"],
    "Plausible": ["plausible.io/js"], "Fathom": ["cdn.usefathom.com"], "Matomo": ["matomo.js", "piwik.js"],
    "Microsoft Clarity": ["clarity.ms/tag"], "Hotjar": ["static.hotjar.com"], "Meta Pixel": ["connect.facebook.net", "fbq('init'"],
  };
  const EMAIL_RE = /\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b/g;
  const POSTCODE_RE = /\b[A-Z]{1,2}\d[A-Z\d]?\s\d[A-Z]{2}\b|\b\d{5}(?:-\d{4})?,?\s+(?:USA|United States)\b/;
  function fullAuditFacts(doc, url, u, sd) {
    const vp = doc.querySelector('meta[name="viewport" i]');
    const vpc = vp ? (vp.getAttribute("content") || "").toLowerCase().replace(/\s/g, "") : "";
    const ms = vpc.match(/maximum-scale=([\d.]+)/);
    const mr = doc.querySelector('meta[http-equiv="refresh" i]');
    const html = doc.documentElement ? doc.documentElement.outerHTML : "";
    const bodyText = clean(doc.body ? doc.body.textContent : "");
    const scriptsHtml = [...doc.querySelectorAll("script")].map((s) => (s.getAttribute("src") || "") + " " + (s.textContent || "").slice(0, 3000)).join(" ");
    const host = u ? u.host.toLowerCase().replace(/^www\./, "") : "";
    let internalNofollow = 0, linkCount = 0, unnamedLinks = 0;
    const httpInternal = [];
    doc.querySelectorAll("a[href]").forEach((a) => {
      linkCount++;
      if (!hiddenCtx(a) && !accName(a)) unnamedLinks++;
      const abs = absUrl((a.getAttribute("href") || "").trim(), url);
      let p; try { p = new URL(abs); } catch (e) { return; }
      if (p.host.toLowerCase().replace(/^www\./, "") !== host) return;
      if ((a.getAttribute("rel") || "").toLowerCase().split(/\s+/).includes("nofollow")) internalNofollow++;
      if (u && u.protocol === "https:" && p.protocol === "http:" && httpInternal.length < 10) httpInternal.push(abs);
    });
    const ids = {};
    doc.querySelectorAll("[id]").forEach((el) => { const i = el.getAttribute("id"); ids[i] = (ids[i] || 0) + 1; });
    let unlabelled = 0;
    doc.querySelectorAll("input, select, textarea").forEach((inp) => {
      const t = (inp.getAttribute("type") || "text").toLowerCase();
      if (["hidden", "submit", "button", "reset", "image"].includes(t) || hiddenCtx(inp)) return;
      const id = inp.getAttribute("id");
      const ok = (id && doc.querySelector(`label[for="${typeof CSS !== "undefined" && CSS.escape ? CSS.escape(id) : id}"]`)) || inp.closest("label") ||
        (inp.getAttribute("aria-label") || "").trim() || inp.getAttribute("aria-labelledby") || (inp.getAttribute("title") || "").trim() || (inp.getAttribute("placeholder") || "").trim();
      if (!ok) unlabelled++;
    });
    let unnamedButtons = 0;
    doc.querySelectorAll("button").forEach((b) => { if (!hiddenCtx(b) && !accName(b)) unnamedButtons++; });
    const items = (sd && sd.items) || [];
    return {
      has_doctype: !!doc.doctype,
      charset_meta: !!doc.querySelector("meta[charset]") || !!doc.querySelector('meta[http-equiv="content-type" i][content*="charset" i]'),
      meta_refresh: mr ? (mr.getAttribute("content") || "").trim() : null,
      viewport_content: vpc,
      zoom_disabled: vpc.includes("user-scalable=no") || vpc.includes("user-scalable=0") || (ms ? parseFloat(ms[1] || 0) < 2 : false),
      meta_description_count: doc.querySelectorAll('meta[name="description" i]').length,
      iframes: doc.querySelectorAll("iframe").length,
      iframes_without_title: [...doc.querySelectorAll("iframe")].filter((x) => !(x.getAttribute("title") || x.getAttribute("aria-label") || "").trim() && !hiddenCtx(x)).length,
      frames: !!doc.querySelector("frameset, frame"),
      plugins: doc.querySelectorAll("object, embed, applet").length,
      deprecated_tags: [...new Set([...doc.querySelectorAll("font, center, marquee, blink, big, strike, tt, frameset, applet")].map((e) => e.tagName.toLowerCase()))].sort(),
      body_text_bytes: new TextEncoder().encode(bodyText).length,
      dom_bytes: new TextEncoder().encode(html).length,
      link_count: linkCount,
      internal_nofollow: internalNofollow,
      http_internal_links: httpInternal,
      scripts: [...doc.querySelectorAll("script[src]")].slice(0, 80).map((s) => absUrl(s.getAttribute("src"), url)),
      stylesheets: [...doc.querySelectorAll("link[href]")].filter((l) => (l.getAttribute("rel") || "").toLowerCase().split(/\s+/).includes("stylesheet")).slice(0, 80).map((l) => absUrl(l.getAttribute("href"), url)),
      inline_emails: [...new Set(bodyText.match(EMAIL_RE) || [])].sort().slice(0, 5),
      analytics: Object.keys(ANALYTICS).filter((k) => ANALYTICS[k].some((m) => scriptsHtml.includes(m))),
      duplicate_ids: Object.keys(ids).filter((k) => ids[k] > 1).sort().slice(0, 10),
      positive_tabindex: [...doc.querySelectorAll("[tabindex]")].filter((el) => /^\+?\d+$/.test((el.getAttribute("tabindex") || "").trim()) && parseInt(el.getAttribute("tabindex"), 10) > 0).length,
      inputs_without_label: unlabelled,
      buttons_without_name: unnamedButtons,
      links_without_name: unnamedLinks,
      has_address: POSTCODE_RE.test(bodyText) || items.some((it) => it && it.address),
      json_ld_items: items,
      h1_count: [...doc.querySelectorAll("h1")].filter((h) => clean(h.textContent) && !hiddenCtx(h)).length,
    };
  }

  // ---------- Platform ----------

  function detectPlatform(doc, html) {
    const gen = (metaContent(doc, "generator") || "").toLowerCase();
    const src = html || "";
    if (/cdn\.shopify\.com|shopify\.theme|myshopify\.com/i.test(src) || gen.includes("shopify")) return "shopify";
    if (/woocommerce/i.test(src)) return "woocommerce";
    if (gen.includes("wordpress") || /\/wp-content\/|\/wp-includes\//i.test(src)) return "wordpress";
    if (gen.includes("wix") || /static\.wixstatic\.com|wix\.com/i.test(src)) return "wix";
    if (gen.includes("squarespace") || /squarespace\.com|static1\.squarespace/i.test(src)) return "squarespace";
    if (/webflow/i.test(gen) || /assets\.website-files\.com|webflow\.js/i.test(src)) return "webflow";
    if (/bigcommerce/i.test(src)) return "bigcommerce";
    if (gen.includes("magento") || /mage\/|magento/i.test(src)) return "magento";
    return null;
  }

  // ---------- Core collector ----------

  function collectFromDocument(doc, ctx) {
    ctx = ctx || {};
    const url = ctx.url || (doc.location && doc.location.href) || "";
    const u = (() => { try { return new URL(url); } catch (e) { return null; } })();
    const rendered = !!ctx.rendered;
    const html = ctx.html || (doc.documentElement ? doc.documentElement.outerHTML.slice(0, 400000) : "");

    const canonicalEl = doc.querySelector('link[rel~="canonical" i]');
    const canonicalHref = attr(canonicalEl, "href");
    const text = clean(visibleText(doc, rendered));
    const wordList = words(text);

    // Headings in document order.
    const headings = [];
    doc.querySelectorAll("h1,h2,h3,h4,h5,h6").forEach((h) => {
      headings.push({ level: Number(h.tagName[1]), text: clean(h.textContent).slice(0, 140) });
    });

    // Links.
    const linkInfo = { total: 0, internal: 0, external: 0, nofollow: 0, empty: 0, generic: [], internalUrls: [], externalHosts: [] };
    const GENERIC = /^(click here|here|read more|more|learn more|this|link|this page|go|continue|details)$/i;
    const seenInternal = new Set();
    const extHosts = new Set();
    doc.querySelectorAll("a[href]").forEach((a) => {
      const href = a.getAttribute("href") || "";
      if (/^(javascript:|mailto:|tel:|#)/i.test(href)) return;
      const abs = absUrl(href, url);
      if (!abs) return;
      linkInfo.total++;
      const label = clean(a.textContent) || clean(a.getAttribute("aria-label")) || clean((a.querySelector("img[alt]") || {}).alt || "");
      if (!label) linkInfo.empty++;
      else if (GENERIC.test(label) && linkInfo.generic.length < 10) linkInfo.generic.push(label);
      if ((a.getAttribute("rel") || "").toLowerCase().includes("nofollow")) linkInfo.nofollow++;
      let host;
      try { host = new URL(abs).hostname; } catch (e) { return; }
      const sameSite = u && host.replace(/^www\./, "") === u.hostname.replace(/^www\./, "");
      if (sameSite) {
        linkInfo.internal++;
        const clean_ = abs.split("#")[0];
        if (!seenInternal.has(clean_) && seenInternal.size < 60) { seenInternal.add(clean_); }
      } else {
        linkInfo.external++;
        extHosts.add(host);
      }
    });
    linkInfo.internalUrls = [...seenInternal];
    linkInfo.externalHosts = [...extHosts].slice(0, 30);

    // Images.
    const imgs = [];
    doc.querySelectorAll("img").forEach((img, i) => {
      if (i >= 400) return;
      const src = img.currentSrc || img.getAttribute("src") || img.getAttribute("data-src") || "";
      const w = rendered ? img.clientWidth : Number(img.getAttribute("width")) || 0;
      const h = rendered ? img.clientHeight : Number(img.getAttribute("height")) || 0;
      if (rendered && w > 0 && w < 40 && h < 40) return; // icons, tracking pixels
      if (/^data:image\/(gif|svg)/i.test(src) && !img.getAttribute("alt")) return; // placeholders
      const fmt = (src.split("?")[0].match(/\.(avif|webp|jpe?g|png|gif|svg)$/i) || [])[1];
      const query = src.split("?")[1] || "";
      imgs.push({
        src: src.slice(0, 300),
        alt: img.hasAttribute("alt") ? img.getAttribute("alt") : null,
        role: img.getAttribute("role"),
        hasDims: img.hasAttribute("width") && img.hasAttribute("height"),
        loading: img.getAttribute("loading"),
        format: fmt ? fmt.toLowerCase().replace("jpeg", "jpg") : (/format=(webp|avif)|fm=(webp|avif)/i.test(query) ? "webp" : null),
        displayW: w,
        naturalW: rendered ? img.naturalWidth || 0 : 0,
        aboveFold: rendered ? img.getBoundingClientRect().top < window.innerHeight : i < 2,
      });
    });

    // Accessibility basics that also affect SEO.
    let unnamedButtons = 0;
    doc.querySelectorAll("button, [role=button]").forEach((b) => {
      if (!clean(b.textContent) && !b.getAttribute("aria-label") && !b.getAttribute("title") && !b.querySelector("img[alt]:not([alt=''])")) unnamedButtons++;
    });
    let unlabelledInputs = 0;
    doc.querySelectorAll("input:not([type=hidden]):not([type=submit]):not([type=button]), select, textarea").forEach((inp) => {
      const id = inp.getAttribute("id");
      const labelled = inp.getAttribute("aria-label") || inp.getAttribute("aria-labelledby") || inp.closest("label") ||
        (id && doc.querySelector(`label[for="${CSS && CSS.escape ? CSS.escape(id) : id}"]`)) || inp.getAttribute("title") || inp.getAttribute("placeholder");
      if (!labelled) unlabelledInputs++;
    });

    const hreflang = [];
    doc.querySelectorAll('link[rel="alternate" i][hreflang]').forEach((l) => {
      hreflang.push({ lang: l.getAttribute("hreflang"), href: absUrl(l.getAttribute("href"), url) });
    });

    const og = {};
    doc.querySelectorAll('meta[property^="og:" i]').forEach((m) => { og[m.getAttribute("property").toLowerCase()] = clean(m.getAttribute("content")); });
    const twitter = {};
    doc.querySelectorAll('meta[name^="twitter:" i]').forEach((m) => { twitter[m.getAttribute("name").toLowerCase()] = clean(m.getAttribute("content")); });

    // Mixed content: http:// resources on an https page.
    let mixed = 0;
    if (u && u.protocol === "https:") {
      doc.querySelectorAll("img[src^='http:'],script[src^='http:'],link[rel=stylesheet][href^='http:'],iframe[src^='http:'],video[src^='http:'],audio[src^='http:']").forEach(() => mixed++);
    }

    // Render-blocking resources in <head>.
    let blockingScripts = 0, blockingStyles = 0;
    if (doc.head) {
      doc.head.querySelectorAll("script[src]").forEach((s) => {
        if (!s.hasAttribute("async") && !s.hasAttribute("defer") && (s.getAttribute("type") || "").toLowerCase() !== "module") blockingScripts++;
      });
      blockingStyles = doc.head.querySelectorAll('link[rel="stylesheet" i]:not([media="print"])').length;
    }

    // Signals that answer engines (ChatGPT, Perplexity, Google AI Overviews) like.
    const questionHeadings = headings.filter((h) => /\?$/.test(h.text) || /^(how|what|why|when|where|which|who|can|does|is|are|do|should)\b/i.test(h.text)).length;
    const lists = doc.querySelectorAll("main ul, main ol, article ul, article ol, ul li ~ li, ol li ~ li").length;
    const tables = doc.querySelectorAll("table").length;
    const timeEl = doc.querySelector("time[datetime]");
    const authorish = !!(doc.querySelector('[rel="author"], [itemprop="author"], .author, .byline, meta[name="author"]'));
    const detailsFaq = doc.querySelectorAll("details > summary").length;

    const sd = structuredData(doc);

    const productLike = !!(
      sd.products.length ||
      (u && /\/products?\//i.test(u.pathname)) ||
      (og["og:type"] || "").toLowerCase() === "product" ||
      doc.querySelector('[itemtype*="schema.org/Product" i], form[action*="/cart/add"], button[name="add"], [data-add-to-cart]')
    );


    // ---- Fields that mirror the web app's PageFacts (app/seo/facts.py), so both engines judge the same facts ----
    const pf = parityFacts(doc, url, u, rendered, sd);
    const titleEl = doc.querySelector("head title") || doc.querySelector("title");

    return {
      version: 2,
      collectedAt: new Date().toISOString(),
      url,
      origin: u ? u.origin : null,
      host: u ? u.hostname : null,
      path: u ? u.pathname : null,
      protocol: u ? u.protocol : null,
      rendered,
      platform: detectPlatform(doc, html),
      pageType: productLike ? "product" : (u && (u.pathname === "/" || u.pathname === "") ? "home" : (sd.article ? "article" : "page")),
      title: titleEl ? clean(titleEl.textContent) : null,
      titleCount: doc.querySelectorAll("head title").length,
      metaDescription: metaContent(doc, "description"),
      metaDescriptionCount: doc.querySelectorAll('meta[name="description" i]').length,
      metaRobots: [metaContent(doc, "robots"), metaContent(doc, "googlebot")].filter(Boolean).join(", ").toLowerCase() || null,
      viewport: metaContent(doc, "viewport"),
      charset: !!(doc.querySelector("meta[charset]") || doc.querySelector('meta[http-equiv="content-type" i]')),
      lang: attr(doc.documentElement, "lang"),
      canonical: canonicalHref ? { href: canonicalHref, resolved: absUrl(canonicalHref, url), count: doc.querySelectorAll('link[rel~="canonical" i]').length } : null,
      hreflang,
      og,
      twitter,
      favicon: !!doc.querySelector('link[rel~="icon" i], link[rel="shortcut icon" i], link[rel="apple-touch-icon" i]'),
      headings,
      text: {
        words: wordList.length,
        readability: readability(text),
        topTerms: topTerms(text, 12),
        htmlBytes: html.length,
      },
      links: linkInfo,
      images: imgs,
      a11y: { unnamedButtons, unlabelledInputs },
      structured: sd,
      security: { https: !!(u && u.protocol === "https:"), mixed },
      render: { blockingScripts, blockingStyles, domNodes: doc.getElementsByTagName("*").length, iframes: doc.querySelectorAll("iframe").length },
      answerSignals: {
        questionHeadings,
        lists,
        tables,
        detailsFaq,
        hasDate: !!(timeEl || (sd.article && (sd.article.dateModified || sd.article.datePublished)) || metaContent(doc, "article:modified_time")),
        hasAuthor: authorish || !!(sd.article && sd.article.author),
      },
      productLike,
      pf,
    };
  }

  // ---------- Live-page extras (only when injected into a real tab) ----------

  function perfMetrics() {
    const out = {};
    try {
      const nav = performance.getEntriesByType("navigation")[0];
      if (nav) {
        out.ttfb = Math.round(nav.responseStart - nav.startTime);
        out.domContentLoaded = Math.round(nav.domContentLoadedEventEnd - nav.startTime);
        out.load = nav.loadEventEnd ? Math.round(nav.loadEventEnd - nav.startTime) : null;
        out.htmlKB = nav.transferSize ? Math.round(nav.transferSize / 1024) : null;
        out.status = nav.responseStatus || null;
      }
      const fcp = performance.getEntriesByName("first-contentful-paint")[0];
      if (fcp) out.fcp = Math.round(fcp.startTime);
      const res = performance.getEntriesByType("resource");
      out.requests = res.length + 1;
      out.transferKB = Math.round((res.reduce((n, r) => n + (r.transferSize || 0), 0) + ((nav && nav.transferSize) || 0)) / 1024);
      out.heavyImages = res.filter((r) => r.initiatorType === "img" || /\.(jpe?g|png|gif|webp|avif)(\?|$)/i.test(r.name))
        .map((r) => ({ url: r.name.slice(0, 300), kb: Math.round((r.encodedBodySize || r.transferSize || 0) / 1024) }))
        .filter((r) => r.kb >= 250).sort((a, b) => b.kb - a.kb).slice(0, 10);
      out.thirdPartyHosts = new Set(res.map((r) => { try { return new URL(r.name).hostname; } catch (e) { return ""; } })
        .filter((h) => h && h.replace(/^www\./, "") !== location.hostname.replace(/^www\./, ""))).size;
    } catch (e) { /* older browsers */ }
    return out;
  }

  function observe(type, ms) {
    return new Promise((resolve) => {
      const entries = [];
      try {
        const po = new PerformanceObserver((list) => entries.push(...list.getEntries()));
        po.observe({ type, buffered: true });
        setTimeout(() => { try { po.disconnect(); } catch (e) {} resolve(entries); }, ms);
      } catch (e) { resolve(entries); }
    });
  }

  async function vitals() {
    const [lcp, shifts] = await Promise.all([observe("largest-contentful-paint", 120), observe("layout-shift", 120)]);
    const out = {};
    if (lcp.length) out.lcp = Math.round(lcp[lcp.length - 1].startTime);
    // CLS: largest session window (max 5s, gap < 1s).
    let cls = 0, win = 0, start = 0, prev = 0;
    for (const s of shifts) {
      if (s.hadRecentInput) continue;
      if (s.startTime - prev > 1000 || s.startTime - start > 5000) { win = 0; start = s.startTime; }
      win += s.value; prev = s.startTime;
      cls = Math.max(cls, win);
    }
    out.cls = Math.round(cls * 1000) / 1000;
    return out;
  }

  async function fetchText(url, ms) {
    const ctl = typeof AbortController !== "undefined" ? new AbortController() : null;
    const t = ctl ? setTimeout(() => ctl.abort(), ms || 6000) : null;
    try {
      const r = await fetch(url, { credentials: "omit", redirect: "follow", signal: ctl && ctl.signal, cache: "no-store" });
      const body = r.ok ? (await r.text()).slice(0, 200000) : "";
      const headers = {};
      for (const k of ["strict-transport-security", "content-security-policy", "x-content-type-options", "x-frame-options", "referrer-policy",
        "permissions-policy", "content-encoding", "cache-control", "content-type", "server", "x-powered-by"]) {
        const v = r.headers.get(k);
        if (v != null) headers[k] = v;
      }
      return { status: r.status, ok: r.ok, url: r.url, redirected: r.redirected, text: body, type: r.headers.get("content-type") || "", xRobots: r.headers.get("x-robots-tag"), headers };
    } catch (e) {
      return { status: 0, ok: false, error: String(e.message || e) };
    } finally {
      if (t) clearTimeout(t);
    }
  }

  // What Google and AI crawlers get before any JavaScript runs.
  function rawHtmlFacts(html, url) {
    if (!html || typeof DOMParser === "undefined") return null;
    const doc = new DOMParser().parseFromString(html, "text/html");
    const t = clean(visibleText(doc, false));
    const sd = structuredData(doc);
    let u = null;
    try { u = new URL(url); } catch (e) { /* ignore */ }
    const pf = parityFacts(doc, url, u, false, sd);
    return {
      words: words(t).length,
      mainWords: pf.word_count,
      scripts: pf.script_count,
      products: sd.products.length,
      visiblePrices: pf.visible_prices.length,
      ogPrice: !!metaContent(doc, "og:price:amount") || !!metaContent(doc, "product:price:amount"),
      title: clean((doc.querySelector("title") || {}).textContent || ""),
      h1: doc.querySelectorAll("h1").length,
      description: !!metaContent(doc, "description"),
      canonical: absUrl(attr(doc.querySelector('link[rel~="canonical" i]'), "href") || "", url),
      robots: (metaContent(doc, "robots") || "").toLowerCase(),
      jsonLd: doc.querySelectorAll('script[type="application/ld+json" i]').length,
      bytes: html.length,
    };
  }

  async function siteFiles(origin, pageUrl) {
    const [self, robots, llms] = await Promise.all([
      fetchText(pageUrl, 8000),
      fetchText(origin + "/robots.txt", 5000),
      fetchText(origin + "/llms.txt", 4000),
    ]);
    const isText = (r) => r.ok && !/text\/html/i.test(r.type) && !/^\s*<(!doctype|html)/i.test(r.text);
    return {
      http: { status: self.status, redirected: !!self.redirected, finalUrl: self.url || null, xRobots: self.xRobots || null, error: self.error || null,
        headers: self.headers || null, contentType: self.type || "" },
      raw: self.ok ? rawHtmlFacts(self.text, pageUrl) : null,
      robotsTxt: isText(robots) ? { found: true, text: robots.text.slice(0, 60000) } : { found: false, status: robots.status },
      llmsTxt: isText(llms) ? { found: true, bytes: llms.text.length, firstLine: clean(llms.text.split("\n")[0]).slice(0, 120) } : { found: false, status: llms.status },
    };
  }

  // Sitemap location from robots.txt or the default path; just checks it exists.
  async function sitemapCheck(origin, robotsText) {
    const fromRobots = (robotsText || "").split(/\r?\n/).map((l) => l.match(/^\s*sitemap:\s*(\S+)/i)).filter(Boolean).map((m) => m[1]);
    const url = fromRobots[0] || origin + "/sitemap.xml";
    const r = await fetchText(url, 5000);
    return { url, listedInRobots: fromRobots.length > 0, found: r.ok && /<(urlset|sitemapindex)/i.test(r.text) };
  }

  // Checks a sample of internal links for 4xx/5xx. Same-site only, a handful at a time.
  async function brokenLinks(urls, limit) {
    const sample = urls.slice(0, limit || 25);
    const broken = [];
    const statuses = {};
    const queue = sample.slice();
    async function worker() {
      while (queue.length) {
        const href = queue.shift();
        try {
          let r = await fetch(href, { method: "HEAD", credentials: "omit", redirect: "follow", cache: "no-store" });
          if (r.status === 405 || r.status === 403) r = await fetch(href, { method: "GET", credentials: "omit", redirect: "follow", cache: "no-store" });
          statuses[href] = r.status >= 400 ? r.status : (r.redirected ? 301 : r.status);
          if (r.status >= 400) broken.push({ url: href, status: r.status });
        } catch (e) { /* network/CORS: not counted */ }
      }
    }
    await Promise.all([worker(), worker(), worker(), worker()]);
    return { checked: sample.length, broken, statuses };
  }

  // Full collection for a live tab. opts: { deep: boolean } checks links and sitemap too.
  async function collectLive(opts) {
    opts = opts || {};
    const data = collectFromDocument(document, { url: location.href, rendered: true });
    const [v, files] = await Promise.all([vitals(), siteFiles(location.origin, location.href)]);
    data.perf = Object.assign(perfMetrics(), v);
    data.http = files.http;
    data.raw = files.raw;
    data.robotsTxt = files.robotsTxt;
    data.llmsTxt = files.llmsTxt;
    const extra = await Promise.all([
      sitemapCheck(location.origin, files.robotsTxt.text),
      opts.deep === false ? Promise.resolve(null) : brokenLinks(data.pf.internal_links.map((l) => l.href).filter((h) => !/\/(cart|account|checkout|login|logout|search)\b/i.test(h)), 25),
    ]);
    data.sitemap = extra[0];
    data.linkCheck = extra[1];
    return data;
  }

  const api = { collectFromDocument, collectLive, rawHtmlFacts, readability, topTerms, structuredData, detectPlatform };
  root.CWCollect = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
