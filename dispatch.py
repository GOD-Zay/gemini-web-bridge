#!/usr/bin/env python3
"""
Gemini Web 任务派发 CLI（供 Antigravity Agent 或用户命令行直接调用）

示例：
  python dispatch.py --title "竞品分析" --prompt "请帮我写一份关于……的深度分析"
  python dispatch.py --title "长文起草" --prompt-file ./brief.md --output ./draft.md
  python dispatch.py --health
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

DEFAULT_SERVER = os.environ.get("BRIDGE_URL", "http://127.0.0.1:18765").rstrip("/")
DEFAULT_TOKEN = os.environ.get("BRIDGE_TOKEN", "")


def http_json(
    method: str,
    url: str,
    payload: dict[str, Any] | None = None,
    token: str = "",
    timeout: int = 30,
) -> dict[str, Any]:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Bridge-Token"] = token
    data = None
    if payload is not None:
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers["Content-Type"] = "application/json; charset=utf-8"

    req = urllib.request.Request(url, data=data, headers=headers, method=method)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except urllib.error.HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        raise RuntimeError(f"HTTP {exc.code}: {body}") from exc
    except urllib.error.URLError as exc:
        raise RuntimeError(f"无法连接本地桥接服务 ({url})，请先启动 bridge_server.py：{exc.reason}") from exc


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="将纯文本重活派发给本地 Chrome 中已登录的 Gemini 网页端")
    parser.add_argument("--server", default=DEFAULT_SERVER, help="桥接服务地址（默认 http://127.0.0.1:18765）")
    parser.add_argument("--token", default=DEFAULT_TOKEN, help="可选本地鉴权 Token")
    parser.add_argument("--health", action="store_true", help="仅检查桥接服务与 Chrome 扩展连接状态")
    parser.add_argument("--prompt", help="直接传入 Prompt 文本")
    parser.add_argument("--prompt-file", help="从本地文件读取 Prompt（推荐用于长文本），传 '-' 表示从 stdin 读取")
    parser.add_argument("--title", default="gemini_task", help="任务标题（用于生成可读的输出文件名）")
    parser.add_argument("--output", default="", help="自定义落盘文件路径（默认保存到 outputs/ 目录）")
    parser.add_argument("--keep-chat", action="store_true", help="复用当前 Gemini 对话（默认开启新对话）")
    parser.add_argument("--with-frontmatter", action="store_true", help="在输出 Markdown 顶部写入 YAML 元信息")
    parser.add_argument("--timeout", type=int, default=600, help="等待结果超时秒数（默认 600 秒）")
    parser.add_argument("--stable-ms", type=int, default=4000, help="页面文本稳定判定毫秒数（默认 4000）")
    parser.add_argument("--poll-interval", type=float, default=2.0, help="轮询任务状态间隔秒数（默认 2.0）")
    parser.add_argument("--print-result", action="store_true", help="完成后将完整结果输出到 stdout")
    parser.add_argument("--json", action="store_true", help="以 JSON 格式输出最终任务信息")
    return parser.parse_args()


def load_prompt(args: argparse.Namespace) -> str:
    if args.prompt_file:
        if args.prompt_file == "-":
            return sys.stdin.read().strip()
        p = Path(args.prompt_file).expanduser().resolve()
        if not p.exists():
            raise FileNotFoundError(f"Prompt 文件不存在: {p}")
        return p.read_text(encoding="utf-8").strip()
    if args.prompt:
        return args.prompt.strip()
    raise ValueError("请提供 --prompt 或 --prompt-file")


def main() -> int:
    args = parse_args()
    server = args.server.rstrip("/")

    if args.health:
        info = http_json("GET", f"{server}/api/health", token=args.token)
        print(json.dumps(info, ensure_ascii=False, indent=2))
        return 0 if info.get("worker_online") else 2

    try:
        prompt = load_prompt(args)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    # 先检查服务和扩展状态
    try:
        health = http_json("GET", f"{server}/api/health", token=args.token)
    except Exception as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1

    if not health.get("worker_online"):
        print(
            "[WARN] 本地桥接服务在线，但尚未检测到 Chrome 中的 Gemini 标签页心跳。\n"
            "       请确保已在 Chrome 中打开 https://gemini.google.com/app 且已启用本扩展。",
            file=sys.stderr,
        )

    payload = {
        "title": args.title,
        "prompt": prompt,
        "new_chat": not args.keep_chat,
        "timeout": args.timeout,
        "stable_ms": args.stable_ms,
        "output_path": args.output,
        "with_frontmatter": args.with_frontmatter,
    }

    created = http_json("POST", f"{server}/api/tasks", payload=payload, token=args.token)
    task = created["task"]
    task_id = task["id"]
    print(f"[DISPATCH] 已提交任务 {task_id}（标题: {task['title']}，输入 {len(prompt)} 字符），等待 Gemini 网页端返回...", file=sys.stderr)

    deadline = time.time() + args.timeout
    last_status = task["status"]

    while time.time() < deadline:
        res = http_json("GET", f"{server}/api/tasks/{task_id}?include_result=0", token=args.token)
        cur = res["task"]
        st = cur["status"]

        if st != last_status:
            print(f"[STATUS] task={task_id} -> {st}", file=sys.stderr)
            last_status = st

        if st == "completed":
            if args.json:
                print(json.dumps(cur, ensure_ascii=False, indent=2))
            else:
                print(f"[DONE] 结果已落盘: {cur['output_path']}（{cur['result_chars']} 字符）")
                if args.print_result:
                    print("\n" + "=" * 60 + "\n")
                    print(Path(cur["output_path"]).read_text(encoding="utf-8"))
            return 0

        if st == "failed":
            if args.json:
                print(json.dumps(cur, ensure_ascii=False, indent=2))
            else:
                print(f"[FAILED] 任务失败: {cur.get('error')}", file=sys.stderr)
            return 1

        time.sleep(args.poll_interval)

    # 超时后通知服务端取消
    try:
        http_json("POST", f"{server}/api/tasks/{task_id}/cancel", payload={}, token=args.token)
    except Exception:
        pass
    print(f"[TIMEOUT] 等待任务 {task_id} 超过 {args.timeout} 秒，已取消。", file=sys.stderr)
    return 124


if __name__ == "__main__":
    raise SystemExit(main())
