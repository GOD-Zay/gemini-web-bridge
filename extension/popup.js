const enabledToggle = document.getElementById("enabledToggle");
const serverBadge = document.getElementById("serverBadge");
const tabBadge = document.getElementById("tabBadge");
const serverUrlInput = document.getElementById("serverUrl");
const tokenInput = document.getElementById("token");
const saveBtn = document.getElementById("saveBtn");
const openGeminiBtn = document.getElementById("openGeminiBtn");
const refreshBtn = document.getElementById("refreshBtn");
const taskList = document.getElementById("taskList");

async function loadStatus() {
  const res = await chrome.runtime.sendMessage({ type: "GET_STATUS" });
  if (!res?.ok) return;

  enabledToggle.checked = Boolean(res.settings.enabled);
  serverUrlInput.value = res.settings.serverUrl || "http://127.0.0.1:18765";
  tokenInput.value = res.settings.token || "";

  if (res.serverOnline) {
    serverBadge.textContent = "在线";
    serverBadge.className = "badge ok";
  } else {
    serverBadge.textContent = "离线（请启动 bridge_server.py）";
    serverBadge.className = "badge err";
  }

  if (res.health?.worker_online) {
    tabBadge.textContent = `已连接 (${res.geminiTabCount} 个标签页)`;
    tabBadge.className = "badge ok";
  } else if (res.geminiTabCount > 0) {
    tabBadge.textContent = `已打开但未就绪 (${res.geminiTabCount})`;
    tabBadge.className = "badge warn";
  } else {
    tabBadge.textContent = "未打开";
    tabBadge.className = "badge err";
  }

  taskList.innerHTML = "";
  const tasks = res.recentTasks || [];
  if (tasks.length === 0) {
    taskList.innerHTML = '<li class="muted">暂无任务记录</li>';
    return;
  }

  for (const t of tasks) {
    const li = document.createElement("li");
    const name = document.createElement("span");
    name.className = "truncate";
    name.textContent = `${t.title} (${t.id.slice(0, 6)})`;

    const st = document.createElement("span");
    st.className = "badge " + (t.status === "completed" ? "ok" : t.status === "failed" ? "err" : "warn");
    st.textContent = t.status;

    li.appendChild(name);
    li.appendChild(st);
    taskList.appendChild(li);
  }
}

async function saveSettings() {
  await chrome.runtime.sendMessage({
    type: "UPDATE_SETTINGS",
    enabled: enabledToggle.checked,
    serverUrl: serverUrlInput.value,
    token: tokenInput.value
  });
  saveBtn.textContent = "已保存";
  setTimeout(() => {
    saveBtn.textContent = "保存配置";
  }, 1000);
  await loadStatus();
}

enabledToggle.addEventListener("change", saveSettings);
saveBtn.addEventListener("click", saveSettings);
refreshBtn.addEventListener("click", loadStatus);
openGeminiBtn.addEventListener("click", async () => {
  await chrome.runtime.sendMessage({ type: "OPEN_GEMINI" });
});

loadStatus();
