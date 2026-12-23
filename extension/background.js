// Gemini Web Local Bridge - MV3 Background Service Worker

const DEFAULT_SETTINGS = {
  enabled: true,
  serverUrl: "http://127.0.0.1:18765",
  token: ""
};

let activeWorkerTabId = null;
let lastWorkerSeenAt = 0;
let runningTaskId = null;

async function getSettings() {
  const stored = await chrome.storage.local.get(DEFAULT_SETTINGS);
  return {
    enabled: Boolean(stored.enabled),
    serverUrl: String(stored.serverUrl || DEFAULT_SETTINGS.serverUrl).replace(/\/+$/, ""),
    token: String(stored.token || "")
  };
}

function buildHeaders(token, hasBody = false) {
  const headers = { Accept: "application/json" };
  if (hasBody) {
    headers["Content-Type"] = "application/json; charset=utf-8";
  }
  if (token) {
    headers["X-Bridge-Token"] = token;
  }
  return headers;
}

async function fetchJson(url, options = {}) {
  const controller = new AbortController();
  const timer = setTimeout(() => controller.abort(), 8000);
  try {
    const resp = await fetch(url, { ...options, signal: controller.signal });
    const text = await resp.text();
    let data = null;
    try {
      data = text ? JSON.parse(text) : {};
    } catch {
      data = { raw: text };
    }
    if (!resp.ok) {
      throw new Error(data?.error || `HTTP ${resp.status}`);
    }
    return data;
  } finally {
    clearTimeout(timer);
  }
}

chrome.tabs.onRemoved.addListener((tabId) => {
  if (tabId === activeWorkerTabId) {
    activeWorkerTabId = null;
    runningTaskId = null;
  }
});

chrome.runtime.onMessage.addListener((msg, sender, sendResponse) => {
  (async () => {
    if (!msg || !msg.type) {
      sendResponse({ ok: false, error: "Invalid message" });
      return;
    }

    if (msg.type === "HEARTBEAT_AND_POLL") {
      const settings = await getSettings();
      const tabId = sender.tab?.id ?? null;
      const now = Date.now();

      // 仅允许单个活跃的 Gemini 标签页作为 Worker，避免多标签页并发抢任务
      if (tabId !== null) {
        const workerStale = !activeWorkerTabId || (now - lastWorkerSeenAt > 12000);
        if (workerStale || activeWorkerTabId === tabId) {
          activeWorkerTabId = tabId;
          lastWorkerSeenAt = now;
        } else {
          sendResponse({ ok: true, enabled: settings.enabled, isWorker: false, task: null });
          return;
        }
      }

      if (!settings.enabled) {
        sendResponse({ ok: true, enabled: false, isWorker: true, task: null });
        return;
      }

      // 如果正在执行任务，只发心跳不领新任务
      if (msg.status === "busy" || runningTaskId) {
        try {
          await fetchJson(`${settings.serverUrl}/api/heartbeat`, {
            method: "POST",
            headers: buildHeaders(settings.token, true),
            body: JSON.stringify({
              tab_url: msg.url || "",
              page_ready: Boolean(msg.pageReady),
              status: "busy"
            })
          });
        } catch {
          // 本地服务未启动时静默忽略
        }
        sendResponse({ ok: true, enabled: true, isWorker: true, task: null });
        return;
      }

      try {
        const params = new URLSearchParams({
          tab_url: msg.url || "",
          page_ready: String(Boolean(msg.pageReady)),
          status: msg.pageReady ? "idle" : "not_ready"
        });

        // 仅在页面输入框就绪时才领取任务；否则仅发送心跳
        if (!msg.pageReady) {
          await fetchJson(`${settings.serverUrl}/api/heartbeat`, {
            method: "POST",
            headers: buildHeaders(settings.token, true),
            body: JSON.stringify({
              tab_url: msg.url || "",
              page_ready: false,
              status: "not_ready"
            })
          });
          sendResponse({ ok: true, enabled: true, isWorker: true, task: null });
          return;
        }

        const data = await fetchJson(`${settings.serverUrl}/api/next?${params.toString()}`, {
          method: "GET",
          headers: buildHeaders(settings.token, false)
        });

        if (data?.task?.id) {
          runningTaskId = data.task.id;
        }
        sendResponse({ ok: true, enabled: true, isWorker: true, task: data?.task || null });
      } catch (err) {
        sendResponse({ ok: false, enabled: true, isWorker: true, error: String(err), task: null });
      }
      return;
    }

    if (msg.type === "REPORT_RESULT") {
      const settings = await getSettings();
      const taskId = msg.taskId;
      runningTaskId = null;

      try {
        const data = await fetchJson(`${settings.serverUrl}/api/tasks/${encodeURIComponent(taskId)}/result`, {
          method: "POST",
          headers: buildHeaders(settings.token, true),
          body: JSON.stringify({
            ok: Boolean(msg.ok),
            result: msg.result || "",
            error: msg.error || "",
            url: msg.url || ""
          })
        });
        sendResponse({ ok: true, data });
      } catch (err) {
        sendResponse({ ok: false, error: String(err) });
      }
      return;
    }

    if (msg.type === "GET_STATUS") {
      const settings = await getSettings();
      const geminiTabs = await chrome.tabs.query({ url: "https://gemini.google.com/*" });
      let serverOnline = false;
      let health = null;
      let recentTasks = [];

      try {
        health = await fetchJson(`${settings.serverUrl}/api/health`, {
          method: "GET",
          headers: buildHeaders(settings.token, false)
        });
        serverOnline = Boolean(health?.ok);
        const taskRes = await fetchJson(`${settings.serverUrl}/api/tasks?limit=5`, {
          method: "GET",
          headers: buildHeaders(settings.token, false)
        });
        recentTasks = taskRes?.tasks || [];
      } catch {
        serverOnline = false;
      }

      sendResponse({
        ok: true,
        settings,
        serverOnline,
        health,
        recentTasks,
        geminiTabCount: geminiTabs.length,
        activeWorkerTabId,
        runningTaskId
      });
      return;
    }

    if (msg.type === "UPDATE_SETTINGS") {
      const next = {
        enabled: Boolean(msg.enabled),
        serverUrl: String(msg.serverUrl || DEFAULT_SETTINGS.serverUrl).trim().replace(/\/+$/, ""),
        token: String(msg.token || "").trim()
      };
      await chrome.storage.local.set(next);
      sendResponse({ ok: true, settings: next });
      return;
    }

    if (msg.type === "OPEN_GEMINI") {
      const tabs = await chrome.tabs.query({ url: "https://gemini.google.com/*" });
      if (tabs.length > 0) {
        const target = tabs[0];
        await chrome.tabs.update(target.id, { active: true });
        if (target.windowId !== undefined) {
          await chrome.windows.update(target.windowId, { focused: true });
        }
      } else {
        await chrome.tabs.create({ url: "https://gemini.google.com/app" });
      }
      sendResponse({ ok: true });
      return;
    }

    sendResponse({ ok: false, error: `Unknown message type: ${msg.type}` });
  })();

  return true; // 保持异步响应通道开启
});
