// Gemini Web Local Bridge - Content Script (仅运行于 https://gemini.google.com/*)

(() => {
  if (window.__geminiLocalBridgeLoaded) return;
  window.__geminiLocalBridgeLoaded = true;

  const POLL_INTERVAL_MS = 2500;
  let isBusy = false;

  const sleep = (ms) => new Promise((resolve) => setTimeout(resolve, ms));

  function isVisible(el) {
    if (!el) return false;
    const rect = el.getBoundingClientRect();
    const style = window.getComputedStyle(el);
    return rect.width > 0 && rect.height > 0 && style.visibility !== "hidden" && style.display !== "none";
  }

  function findInputBox() {
    const selectors = [
      'rich-textarea .ql-editor[contenteditable="true"]',
      'div.ql-editor[contenteditable="true"]',
      'div[contenteditable="true"][role="textbox"]',
      'rich-textarea [contenteditable="true"]',
      'textarea[aria-label]'
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el && isVisible(el)) return el;
    }
    return null;
  }

  function findSendButton() {
    const selectors = [
      'button.send-button',
      'button[aria-label*="Send"]',
      'button[aria-label*="发送"]',
      'button[mattooltip*="Send"]',
      'button[mattooltip*="发送"]',
      'button[data-test-id="send-button"]'
    ];
    for (const sel of selectors) {
      const btn = document.querySelector(sel);
      if (btn && isVisible(btn) && !btn.disabled && btn.getAttribute("aria-disabled") !== "true") {
        return btn;
      }
    }
    return null;
  }

  function findNewChatButton() {
    const selectors = [
      '[data-test-id="new-chat-button"]',
      'a[aria-label*="New chat"]',
      'button[aria-label*="New chat"]',
      'a[aria-label*="发起新对话"]',
      'button[aria-label*="发起新对话"]',
      'a[aria-label*="新对话"]',
      'button[aria-label*="新对话"]'
    ];
    for (const sel of selectors) {
      const el = document.querySelector(sel);
      if (el && isVisible(el)) return el;
    }
    return null;
  }

  function getResponseElements() {
    const primary = Array.from(document.querySelectorAll("model-response"));
    if (primary.length > 0) return primary;
    const fallback = Array.from(document.querySelectorAll("message-content, .model-response-text"));
    return fallback;
  }

  function isGenerating() {
    const stopSelectors = [
      'button[aria-label*="Stop"]',
      'button[aria-label*="停止"]',
      'button.stop-button',
      'mat-icon[fonticon="stop"]',
      'mat-icon[data-mat-icon-name="stop"]'
    ];
    for (const sel of stopSelectors) {
      const el = document.querySelector(sel);
      if (el && isVisible(el)) return true;
    }
    const busyEl = document.querySelector('model-response:last-of-type [aria-busy="true"]');
    if (busyEl && isVisible(busyEl)) return true;
    return false;
  }

  // 将 Gemini 的回复 DOM 尽量无损地转为 Markdown 文本
  function domToMarkdown(root) {
    const container =
      root.querySelector(".markdown") ||
      root.querySelector("message-content") ||
      root.querySelector(".model-response-text") ||
      root;

    function walk(node, listDepth = 0) {
      if (!node) return "";
      if (node.nodeType === Node.TEXT_NODE) {
        return node.textContent || "";
      }
      if (node.nodeType !== Node.ELEMENT_NODE) return "";

      const tag = node.tagName.toLowerCase();
      if (tag === "script" || tag === "style" || tag === "button" || tag === "mat-icon") {
        return "";
      }

      if (tag === "br") return "\n";
      if (tag === "hr") return "\n---\n\n";

      // 代码块处理
      if (tag === "pre") {
        const codeEl = node.querySelector("code") || node;
        let lang = "";
        const cls = codeEl.className || "";
        const m = cls.match(/language-([a-zA-Z0-9_+-]+)/);
        if (m) lang = m[1];
        const codeText = (codeEl.innerText || codeEl.textContent || "").replace(/\n$/, "");
        return `\n\`\`\`${lang}\n${codeText}\n\`\`\`\n\n`;
      }

      if (tag === "code") {
        return `\`${node.textContent || ""}\``;
      }

      const childrenText = () => Array.from(node.childNodes).map((c) => walk(c, listDepth)).join("");

      if (/^h[1-6]$/.test(tag)) {
        const level = Number(tag[1]);
        return `\n${"#".repeat(level)} ${childrenText().trim()}\n\n`;
      }
      if (tag === "p") {
        const t = childrenText().trim();
        return t ? `${t}\n\n` : "";
      }
      if (tag === "strong" || tag === "b") {
        const t = childrenText().trim();
        return t ? `**${t}**` : "";
      }
      if (tag === "em" || tag === "i") {
        const t = childrenText().trim();
        return t ? `*${t}*` : "";
      }
      if (tag === "a") {
        const href = node.getAttribute("href") || "";
        const text = childrenText().trim() || href;
        return href ? `[${text}](${href})` : text;
      }
      if (tag === "blockquote") {
        const lines = childrenText().trim().split("\n").map((l) => `> ${l}`);
        return `\n${lines.join("\n")}\n\n`;
      }
      if (tag === "ul" || tag === "ol") {
        const items = Array.from(node.children).filter((c) => c.tagName.toLowerCase() === "li");
        const indent = "  ".repeat(listDepth);
        const lines = items.map((li, idx) => {
          const prefix = tag === "ol" ? `${idx + 1}. ` : "- ";
          const content = Array.from(li.childNodes).map((c) => walk(c, listDepth + 1)).join("").trim();
          return `${indent}${prefix}${content}`;
        });
        return `\n${lines.join("\n")}\n\n`;
      }
      if (tag === "table") {
        const rows = Array.from(node.querySelectorAll("tr"));
        if (rows.length === 0) return "";
        const matrix = rows.map((tr) =>
          Array.from(tr.querySelectorAll("th, td")).map((cell) =>
            (cell.innerText || cell.textContent || "").replace(/\s+/g, " ").trim().replace(/\|/g, "\\|")
          )
        );
        const header = `| ${matrix[0].join(" | ")} |`;
        const sep = `| ${matrix[0].map(() => "---").join(" | ")} |`;
        const body = matrix.slice(1).map((r) => `| ${r.join(" | ")} |`).join("\n");
        return `\n${header}\n${sep}${body ? "\n" + body : ""}\n\n`;
      }

      return childrenText();
    }

    const md = walk(container)
      .replace(/\n{3,}/g, "\n\n")
      .trim();

    if (md.length > 0) return md;
    return (container.innerText || container.textContent || "").trim();
  }

  // 右下角极简状态浮窗（仅在执行桥接任务时显示）
  function setBadge(text, visible = true) {
    let el = document.getElementById("__gemini_bridge_badge");
    if (!visible) {
      if (el) el.remove();
      return;
    }
    if (!el) {
      el = document.createElement("div");
      el.id = "__gemini_bridge_badge";
      Object.assign(el.style, {
        position: "fixed",
        right: "16px",
        bottom: "16px",
        zIndex: "999999",
        background: "#111827",
        color: "#f9fafb",
        padding: "8px 12px",
        borderRadius: "8px",
        fontSize: "12px",
        fontFamily: "system-ui, -apple-system, sans-serif",
        boxShadow: "0 4px 14px rgba(0,0,0,0.25)",
        border: "1px solid #374151",
        pointerEvents: "none"
      });
      document.body.appendChild(el);
    }
    el.textContent = `Gemini Bridge: ${text}`;
  }

  async function fillInput(inputEl, text) {
    inputEl.focus();
    if (inputEl.tagName.toLowerCase() === "textarea") {
      inputEl.value = text;
      inputEl.dispatchEvent(new Event("input", { bubbles: true }));
      return;
    }

    // 清空现有内容
    const selection = window.getSelection();
    const range = document.createRange();
    range.selectNodeContents(inputEl);
    selection.removeAllRanges();
    selection.addRange(range);
    document.execCommand("delete", false, null);

    // 优先使用 execCommand('insertText')，完美兼容 Quill/Angular 的状态同步
    const inserted = document.execCommand("insertText", false, text);
    if (!inserted || (inputEl.innerText || "").trim().length === 0) {
      inputEl.innerHTML = "";
      const lines = text.split("\n");
      for (const line of lines) {
        const p = document.createElement("p");
        p.textContent = line || "\u200B";
        inputEl.appendChild(p);
      }
      inputEl.dispatchEvent(new InputEvent("input", { bubbles: true, inputType: "insertText", data: text }));
    }
  }

  async function runTask(task) {
    isBusy = true;
    setBadge(`执行任务 ${task.title || task.id}...`, true);

    try {
      // 1. 如要求开启新对话且当前已有历史回答，点击新对话按钮
      if (task.new_chat && getResponseElements().length > 0) {
        const newChatBtn = findNewChatButton();
        if (newChatBtn) {
          newChatBtn.click();
          await sleep(1200);
        }
      }

      // 2. 等待输入框就绪
      let inputEl = null;
      for (let i = 0; i < 15; i++) {
        inputEl = findInputBox();
        if (inputEl) break;
        await sleep(500);
      }
      if (!inputEl) {
        throw new Error("未找到 Gemini 输入框，请确认已在 Chrome 中登录 Gemini 网页端且页面加载完成");
      }

      const beforeCount = getResponseElements().length;
      const beforeLastText = beforeCount > 0 ? domToMarkdown(getResponseElements()[beforeCount - 1]) : "";

      // 3. 写入 Prompt 并发送
      await fillInput(inputEl, task.prompt);
      await sleep(500);

      let sendBtn = findSendButton();
      if (!sendBtn) {
        await sleep(500);
        sendBtn = findSendButton();
      }

      if (sendBtn) {
        sendBtn.click();
      } else {
        inputEl.dispatchEvent(
          new KeyboardEvent("keydown", { key: "Enter", code: "Enter", keyCode: 13, which: 13, bubbles: true })
        );
      }

      setBadge(`已发送，等待 Gemini 生成 (${task.id})...`, true);

      // 4. 等待新回答出现并稳定结束
      const timeoutMs = (Number(task.timeout) || 600) * 1000;
      const stableMs = Math.max(2000, Number(task.stable_ms) || 4000);
      const startTime = Date.now();

      let lastText = "";
      let lastChangeAt = Date.now();
      let seenNewResponse = false;

      while (Date.now() - startTime < timeoutMs) {
        await sleep(800);

        const responses = getResponseElements();
        const generating = isGenerating();

        if (responses.length > beforeCount) {
          seenNewResponse = true;
        }

        if (responses.length > 0) {
          const latestEl = responses[responses.length - 1];
          const currentText = domToMarkdown(latestEl);

          if (!seenNewResponse && currentText && currentText !== beforeLastText) {
            seenNewResponse = true;
          }

          if (seenNewResponse) {
            if (currentText !== lastText) {
              lastText = currentText;
              lastChangeAt = Date.now();
              setBadge(`生成中 (${currentText.length} 字)...`, true);
            } else if (!generating && currentText.length > 0 && Date.now() - lastChangeAt >= stableMs) {
              // 文本已稳定且无停止按钮，判定生成完成
              await chrome.runtime.sendMessage({
                type: "REPORT_RESULT",
                taskId: task.id,
                ok: true,
                result: currentText,
                url: window.location.href
              });
              setBadge(`完成 (${currentText.length} 字)`, true);
              await sleep(1500);
              return;
            }
          }
        }
      }

      throw new Error(`等待 Gemini 生成超时（${Math.round(timeoutMs / 1000)} 秒）`);
    } catch (err) {
      await chrome.runtime.sendMessage({
        type: "REPORT_RESULT",
        taskId: task.id,
        ok: false,
        error: String(err?.message || err),
        url: window.location.href
      });
    } finally {
      isBusy = false;
      setBadge("", false);
    }
  }

  async function pollLoop() {
    try {
      const pageReady = Boolean(findInputBox());
      const resp = await chrome.runtime.sendMessage({
        type: "HEARTBEAT_AND_POLL",
        url: window.location.href,
        pageReady,
        status: isBusy ? "busy" : "idle"
      });

      if (!isBusy && resp?.ok && resp?.task) {
        await runTask(resp.task);
      }
    } catch {
      // 扩展重新加载或页面切换时忽略瞬时错误
    } finally {
      setTimeout(pollLoop, POLL_INTERVAL_MS);
    }
  }

  setTimeout(pollLoop, 1200);
})();
