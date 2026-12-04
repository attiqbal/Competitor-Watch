/*
 * Service worker. Audits a competitor page on request from the popup:
 * opens it in a background tab, runs the same collector as for your own page, closes the tab.
 * Results are kept in chrome.storage.session so the popup can show them after being reopened.
 */
const AUDIT_TIMEOUT_MS = 30000;

chrome.runtime.onInstalled.addListener((details) => {
  if (details.reason === "install") {
    chrome.storage.local.set({ installedAt: Date.now() });
  }
});

function waitForComplete(tabId, timeoutMs) {
  return new Promise((resolve, reject) => {
    const timer = setTimeout(() => { cleanup(); reject(new Error("The page took too long to load.")); }, timeoutMs);
    function listener(id, info) {
      if (id === tabId && info.status === "complete") { cleanup(); resolve(); }
    }
    function cleanup() { clearTimeout(timer); chrome.tabs.onUpdated.removeListener(listener); }
    chrome.tabs.onUpdated.addListener(listener);
    chrome.tabs.get(tabId).then((t) => { if (t.status === "complete") { cleanup(); resolve(); } }).catch(() => {});
  });
}

const sleep = (ms) => new Promise((r) => setTimeout(r, ms));

async function auditUrl(url, key) {
  const started = Date.now();
  await chrome.storage.session.set({ [key]: { state: "running", url, started } });
  let tab;
  try {
    tab = await chrome.tabs.create({ url, active: false });
    await waitForComplete(tab.id, AUDIT_TIMEOUT_MS);
    await sleep(1500); // let late content and the largest paint settle
    await chrome.scripting.executeScript({ target: { tabId: tab.id }, files: ["engine/collect.js"] });
    const [{ result }] = await chrome.scripting.executeScript({
      target: { tabId: tab.id },
      func: () => globalThis.CWCollect.collectLive({ deep: false }),
    });
    if (!result) throw new Error("Couldn't read the page.");
    const out = { state: "done", url, data: result, finished: Date.now(), method: "tab" };
    await chrome.storage.session.set({ [key]: out });
    return out;
  } catch (e) {
    const out = { state: "error", url, error: String((e && e.message) || e), finished: Date.now() };
    await chrome.storage.session.set({ [key]: out });
    return out;
  } finally {
    if (tab) chrome.tabs.remove(tab.id).catch(() => {});
  }
}

chrome.runtime.onMessage.addListener((msg, _sender, sendResponse) => {
  if (msg && msg.type === "auditUrl" && typeof msg.url === "string" && /^https?:\/\//.test(msg.url)) {
    auditUrl(msg.url, msg.key || "compare:" + msg.url).then(sendResponse);
    return true; // async response
  }
  return false;
});
