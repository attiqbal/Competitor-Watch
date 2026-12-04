/*
 * robots.txt parser following Google's rules (RFC 9309):
 * - the most specific matching user-agent group wins (groups with the same name are merged),
 * - within that group the longest matching path wins, and Allow wins a tie,
 * - "*" matches any run of characters and "$" anchors the end.
 */
(function (root) {
  "use strict";

  function parse(text) {
    const groups = []; // { agents: [], rules: [{allow, path}] }
    const sitemaps = [];
    let current = null;
    let lastWasAgent = false;
    for (const rawLine of String(text || "").split(/\r?\n/)) {
      const line = rawLine.replace(/#.*$/, "").trim();
      if (!line) continue;
      const m = line.match(/^([A-Za-z-]+)\s*:\s*(.*)$/);
      if (!m) continue;
      const key = m[1].toLowerCase();
      const value = m[2].trim();
      if (key === "user-agent") {
        if (!current || !lastWasAgent) { current = { agents: [], rules: [] }; groups.push(current); }
        current.agents.push(value.toLowerCase());
        lastWasAgent = true;
      } else if (key === "allow" || key === "disallow") {
        lastWasAgent = false;
        if (!current) continue;
        if (key === "disallow" && value === "") continue; // "Disallow:" with nothing means allow all
        current.rules.push({ allow: key === "allow", path: value });
      } else if (key === "sitemap") {
        sitemaps.push(value);
      } else {
        lastWasAgent = false;
      }
    }
    return { groups, sitemaps };
  }

  function rulesFor(parsed, agent) {
    const ua = agent.toLowerCase();
    let best = null;
    let bestLen = -1;
    for (const g of parsed.groups) {
      for (const a of g.agents) {
        if (a !== "*" && ua.startsWith(a) && a.length > bestLen) { best = a; bestLen = a.length; }
        if (a !== "*" && a === ua && a.length >= bestLen) { best = a; bestLen = a.length; }
      }
    }
    const name = best || "*";
    const rules = [];
    for (const g of parsed.groups) if (g.agents.includes(name)) rules.push(...g.rules);
    return { matched: best ? best : (rules.length || parsed.groups.some((g) => g.agents.includes("*")) ? "*" : null), rules };
  }

  function patternToRegex(path) {
    let src = "";
    const anchored = path.endsWith("$");
    const body = anchored ? path.slice(0, -1) : path;
    for (const ch of body) src += ch === "*" ? ".*" : ch.replace(/[.+?^${}()|[\]\\]/g, "\\$&");
    return new RegExp("^" + src + (anchored ? "$" : ""));
  }

  function normalisePath(url) {
    try {
      const u = new URL(url);
      return decodeURIComponentSafe(u.pathname) + u.search;
    } catch (e) {
      return url;
    }
  }

  function decodeURIComponentSafe(s) {
    try { return decodeURIComponent(s); } catch (e) { return s; }
  }

  // true when `agent` may fetch `url`.
  function canFetch(parsed, agent, url) {
    const path = normalisePath(url);
    const { rules } = rulesFor(parsed, agent);
    let verdict = true;
    let bestLen = -1;
    for (const r of rules) {
      const p = decodeURIComponentSafe(r.path);
      if (!p) continue;
      if (patternToRegex(p).test(path)) {
        const len = p.length;
        if (len > bestLen || (len === bestLen && r.allow)) { bestLen = len; verdict = r.allow; }
      }
    }
    if (path === "/robots.txt") return true;
    return verdict;
  }

  const api = { parse, canFetch, rulesFor };
  root.CWRobots = api;
  if (typeof module !== "undefined" && module.exports) module.exports = api;
})(typeof globalThis !== "undefined" ? globalThis : this);
