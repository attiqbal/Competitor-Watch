function score(checks) {
  const points = { pass: 1, warn: 0.5, fail: 0 };
  const total = checks.reduce((s, c) => s + points[c.status], 0);
  return Math.round((total / checks.length) * 100);
}

function show(result) {
  document.getElementById("url").textContent = result.url;
  const list = document.getElementById("results");
  list.innerHTML = "";
  const order = { fail: 0, warn: 1, pass: 2 };
  result.checks.sort((a, b) => order[a.status] - order[b.status]);
  for (const c of result.checks) {
    const li = document.createElement("li");
    li.className = c.status;
    const b = document.createElement("b");
    b.textContent = c.label;
    const p = document.createElement("div");
    p.textContent = c.detail;
    li.append(b, p);
    list.append(li);
  }
  const s = score(result.checks);
  const el = document.getElementById("score");
  el.textContent = `${s}/100`;
  el.className = "score " + (s >= 80 ? "good" : s >= 55 ? "ok" : "bad");
  const cta = document.getElementById("cta");
  cta.href = `${APP_URL}/?url=${encodeURIComponent(result.host)}&utm_source=extension`;
}

async function run() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab || !/^https?:/.test(tab.url || "")) {
    document.getElementById("results").innerHTML = "<li class='muted'>Open a website page, then click the icon again.</li>";
    return;
  }
  try {
    const [{ result }] = await chrome.scripting.executeScript({ target: { tabId: tab.id }, func: auditPage });
    show(result);
  } catch (e) {
    document.getElementById("results").innerHTML = "<li class='muted'>This page can't be checked (Chrome blocks extensions here).</li>";
  }
}

run();
