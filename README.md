# Gemini Web Local Bridge

极简单站点本地桥接方案：将 AI Agent（如 Antigravity）或本地 CLI 中耗费额度的**纯文本重活**（长文起草、深度调研、初步分析、资料整理等）自动派发给你本地 Chrome 浏览器中**已登录的 Gemini 网页端**（`https://gemini.google.com`），并将生成的 Markdown 结果自动落盘返回给 Agent。

## 核心特点

- **零依赖**：服务端与派发脚本全部基于 Python 3 标准库，无需 `pip install`；Chrome 扩展为纯原生 MV3，无需 `npm install` 或打包构建。
- **单站点严格隔离**：扩展仅在 `https://gemini.google.com/*` 下生效，本地服务仅监听 `127.0.0.1:18765`，不干扰其他网站，也不需要重启 Chrome 或开启 `--remote-debugging-port`。
- **复用已登录态**：直接利用你日常 Chrome 中已经登录好的 Gemini 网页标签页。
- **自动 Markdown 提取与落盘**：自动将 Gemini 网页回复的标题、列表、表格、代码块转换为 Markdown 写入 `outputs/` 目录，并附带 `.meta.json` 元数据。
- **随时可控**：扩展弹窗支持一键开关“自动接单”、查看本地服务与标签页连接状态、查看最近任务。

## 架构简图

```text
Antigravity Agent / CLI (dispatch.py)
        │  1. POST /api/tasks（提交长 Prompt）
        │  4. 轮询完成并读取落盘路径 outputs/*.md
        ▼
本地桥接服务 (bridge_server.py, 127.0.0.1:18765)
        ▲  2. GET /api/next（Chrome 扩展轮询领单）
        │  3. POST /api/tasks/<id>/result（回传 Markdown 结果并落盘）
        ▼
Chrome MV3 扩展 (extension/, 仅作用于 gemini.google.com)
        │  自动填入输入框 → 发送 → 等待流式输出稳定 → 提取 Markdown
        ▼
本地 Chrome 中已登录的 Gemini 网页端
```

## 环境要求

- Windows / macOS / Linux
- Python 3.10+
- Chrome / Edge 等 Chromium 内核浏览器（已登录 [Gemini 网页端](https://gemini.google.com/app)）

## 三步快速上手

### 1. 加载 Chrome 扩展

1. 打开 Chrome，地址栏输入 `chrome://extensions/` 并回车。
2. 打开右上角的 **开发者模式**。
3. 点击左上角 **加载已解压的扩展程序**，选择本项目的 `extension` 目录。
4. 在 Chrome 中打开并登录 `https://gemini.google.com/app`（保持该标签页开启即可）。

### 2. 启动本地桥接服务

双击运行 `start_bridge.bat`，或在终端执行：

```powershell
python bridge_server.py
```

如需开启本地鉴权 Token（可选），可通过环境变量或命令行参数指定（示例值请替换为你自己的密钥）：

```powershell
python bridge_server.py --token "***"
```

然后在 Chrome 扩展弹窗的“可选鉴权 Token”中填入相同的值并保存。

### 3. 派发任务并获取落盘结果

检查桥接服务与 Gemini 标签页是否已连通：

```powershell
python dispatch.py --health
```

直接派发纯文本任务：

```powershell
python dispatch.py --title "行业调研" --prompt "请帮我系统调研 2026 年本地 AI Agent 桥接方案的主流实现方式，按优缺点输出 Markdown 对比表。"
```

从本地文件读取超长 Prompt 并指定落盘路径：

```powershell
python dispatch.py --title "长文起草" --prompt-file ./brief.md --output ./outputs/draft.md --print-result
```

常用参数说明：

| 参数 | 说明 | 默认值 |
| --- | --- | --- |
| `--title` | 任务标题（用于生成可读文件名） | `gemini_task` |
| `--prompt` | 直接传入 Prompt 文本 | - |
| `--prompt-file` | 从文件读取长 Prompt（传 `-` 表示从标准输入读取） | - |
| `--output` | 自定义输出 `.md` 文件路径 | `outputs/<时间戳>_<标题>_<id>.md` |
| `--keep-chat` | 复用当前对话上下文（默认每次开启新对话） | 关闭 |
| `--with-frontmatter` | 在输出 `.md` 顶部附加 YAML 元信息 | 关闭 |
| `--timeout` | 最长等待秒数 | `600` |
| `--stable-ms` | 回复文本静止多久判定为生成结束（毫秒） | `4000` |
| `--print-result` | 完成后在终端打印完整 Markdown 内容 | 关闭 |
| `--json` | 以 JSON 格式输出最终任务信息（方便 Agent 解析） | 关闭 |

## 配合 Antigravity 使用方式

当你希望我（Antigravity）把耗额度的纯文本重活交给本地 Gemini 网页端处理时，只需启动 `bridge_server.py` 并保持 Chrome 中的 Gemini 标签页打开，然后直接告诉我：

> “把这个长文起草 / 深度调研任务通过 `gemini-web-bridge` 派发给本地 Gemini 网页端，拿到落盘文件后再基于它继续精修。”

我会自动把长 Prompt 写入临时文件，调用 `dispatch.py --prompt-file ...`，等结果自动落盘到 `outputs/` 后直接读取文件继续后续工作。

## 自动化自测

无需打开浏览器，可直接运行端到端自测脚本验证服务端、任务队列、落盘与 CLI 全链路：

```powershell
python test_bridge.py
```

## 常见问题

- **提示“未检测到 Chrome 中的 Gemini 标签页心跳”**：请确认 Chrome 中已打开 `https://gemini.google.com/app`，且扩展弹窗中的“自动接单”开关处于开启状态；刷新一次 Gemini 页面即可建立心跳。
- **页面长时间未响应或需要登录**：本扩展不会绕过任何登录或人机验证，如页面弹出登录/验证提示，请手动在 Chrome 中完成后重新派发任务。
- **输出长文时提前截断**：可适当调大 `--stable-ms`（例如 `--stable-ms 6000`）以应对网络波动导致的流式输出短暂停顿。
