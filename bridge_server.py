#!/usr/bin/env python3
"""
Gemini Web Local Bridge Server (零依赖纯 Python 标准库)

功能：
1. 接收本地 Agent / CLI 提交的纯文本任务（POST /api/tasks）
2. 供本地 Chrome 扩展轮询领取任务（GET /api/next）
3. 接收扩展回传的 Gemini 网页端生成结果（POST /api/tasks/<id>/result）并自动落盘为 Markdown 文件
4. 提供任务状态查询（GET /api/tasks/<id>）、列表（GET /api/tasks）与健康检查（GET /api/health）
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import threading
import time
import uuid
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlparse

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 18765
BASE_DIR = Path(__file__).resolve().parent
DEFAULT_OUTPUT_DIR = BASE_DIR / "outputs"


def now_iso() -> str:
    return dt.datetime.now().astimezone().isoformat(timespec="seconds")


def sanitize_filename(name: str, max_len: int = 48) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name).strip(" ._")
    if not cleaned:
        return "task"
    return cleaned[:max_len]


class BridgeState:
    """线程安全的任务队列与结果落盘管理器。"""

    def __init__(self, output_dir: Path, token: str = "") -> None:
        self.output_dir = output_dir
        self.output_dir.mkdir(parents=True, exist_ok=True)
        self.token = token
        self.lock = threading.RLock()
        self.tasks: dict[str, dict[str, Any]] = {}
        self.task_order: list[str] = []
        self.worker_info: dict[str, Any] = {
            "last_seen": 0.0,
            "last_seen_iso": None,
            "tab_url": None,
            "page_ready": False,
            "status": "offline",
        }

    def check_auth(self, headers: Any) -> bool:
        if not self.token:
            return True
        provided = headers.get("X-Bridge-Token", "")
        return provided == self.token

    def record_heartbeat(self, payload: dict[str, Any]) -> None:
        with self.lock:
            now = time.time()
            self.worker_info["last_seen"] = now
            self.worker_info["last_seen_iso"] = now_iso()
            if "tab_url" in payload:
                self.worker_info["tab_url"] = payload.get("tab_url")
            if "page_ready" in payload:
                self.worker_info["page_ready"] = bool(payload.get("page_ready"))
            if "status" in payload:
                self.worker_info["status"] = str(payload.get("status"))
            else:
                self.worker_info["status"] = "online"

    def get_health(self) -> dict[str, Any]:
        with self.lock:
            now = time.time()
            last_seen = self.worker_info["last_seen"]
            worker_online = (now - last_seen) < 15.0 if last_seen > 0 else False
            counts = {"pending": 0, "running": 0, "completed": 0, "failed": 0}
            for task in self.tasks.values():
                st = task["status"]
                if st in counts:
                    counts[st] += 1
            return {
                "ok": True,
                "server_time": now_iso(),
                "worker_online": worker_online,
                "worker": {
                    **self.worker_info,
                    "online": worker_online,
                },
                "tasks": counts,
                "output_dir": str(self.output_dir),
            }

    def create_task(self, data: dict[str, Any]) -> dict[str, Any]:
        prompt = str(data.get("prompt", "")).strip()
        if not prompt:
            raise ValueError("prompt 不能为空")

        task_id = uuid.uuid4().hex[:12]
        title = str(data.get("title", "")).strip() or "gemini_task"
        new_chat = bool(data.get("new_chat", True))
        timeout_sec = int(data.get("timeout", 600))
        stable_ms = int(data.get("stable_ms", 4000))
        custom_output = str(data.get("output_path", "")).strip()
        with_frontmatter = bool(data.get("with_frontmatter", False))

        if custom_output:
            out_path = Path(custom_output).expanduser()
            if not out_path.is_absolute():
                out_path = (self.output_dir / out_path).resolve()
        else:
            ts = dt.datetime.now().strftime("%Y%m%d_%H%M%S")
            slug = sanitize_filename(title)
            out_path = (self.output_dir / f"{ts}_{slug}_{task_id}.md").resolve()

        task = {
            "id": task_id,
            "title": title,
            "prompt": prompt,
            "new_chat": new_chat,
            "timeout": timeout_sec,
            "stable_ms": stable_ms,
            "with_frontmatter": with_frontmatter,
            "status": "pending",
            "created_at": now_iso(),
            "started_at": None,
            "finished_at": None,
            "output_path": str(out_path),
            "result_text": None,
            "error": None,
            "meta": data.get("meta") or {},
        }

        with self.lock:
            self.tasks[task_id] = task
            self.task_order.append(task_id)

        print(f"[{now_iso()}] [NEW] task={task_id} title={title!r} chars={len(prompt)}", flush=True)
        return self._public_task(task, include_result=False)

    def claim_next_task(self, worker_meta: dict[str, Any] | None = None) -> dict[str, Any] | None:
        with self.lock:
            if worker_meta:
                self.record_heartbeat(worker_meta)

            # 若已有正在执行的任务，避免并发抢占同一个网页标签页
            for tid in self.task_order:
                if self.tasks[tid]["status"] == "running":
                    return None

            for tid in self.task_order:
                task = self.tasks[tid]
                if task["status"] == "pending":
                    task["status"] = "running"
                    task["started_at"] = now_iso()
                    print(f"[{now_iso()}] [CLAIM] task={tid} title={task['title']!r}", flush=True)
                    return {
                        "id": task["id"],
                        "title": task["title"],
                        "prompt": task["prompt"],
                        "new_chat": task["new_chat"],
                        "timeout": task["timeout"],
                        "stable_ms": task["stable_ms"],
                    }
            return None

    def complete_task(self, task_id: str, payload: dict[str, Any]) -> dict[str, Any]:
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                raise KeyError(f"任务不存在: {task_id}")

            ok = bool(payload.get("ok", True))
            task["finished_at"] = now_iso()

            if ok:
                result_text = str(payload.get("result", "")).strip()
                if not result_text:
                    task["status"] = "failed"
                    task["error"] = "扩展返回了空结果"
                else:
                    task["status"] = "completed"
                    task["result_text"] = result_text
                    task["error"] = None
                    self._write_output(task, payload.get("url"))
                    print(
                        f"[{now_iso()}] [DONE] task={task_id} chars={len(result_text)} -> {task['output_path']}",
                        flush=True,
                    )
            else:
                task["status"] = "failed"
                task["error"] = str(payload.get("error") or "未知错误")
                print(f"[{now_iso()}] [FAIL] task={task_id} error={task['error']}", flush=True)

            return self._public_task(task, include_result=False)

    def _write_output(self, task: dict[str, Any], source_url: str | None) -> None:
        out_path = Path(task["output_path"])
        out_path.parent.mkdir(parents=True, exist_ok=True)

        body = task["result_text"] or ""
        if task["with_frontmatter"]:
            header = (
                "---\n"
                f"task_id: {task['id']}\n"
                f"title: {json.dumps(task['title'], ensure_ascii=False)}\n"
                f"created_at: {task['created_at']}\n"
                f"finished_at: {task['finished_at']}\n"
                f"source_url: {source_url or 'https://gemini.google.com/app'}\n"
                "---\n\n"
            )
            content = header + body + "\n"
        else:
            content = body + "\n"

        out_path.write_text(content, encoding="utf-8")

        meta_path = out_path.with_suffix(out_path.suffix + ".meta.json")
        meta_doc = {
            "id": task["id"],
            "title": task["title"],
            "created_at": task["created_at"],
            "started_at": task["started_at"],
            "finished_at": task["finished_at"],
            "source_url": source_url,
            "prompt_chars": len(task["prompt"]),
            "result_chars": len(body),
            "output_path": str(out_path),
        }
        meta_path.write_text(json.dumps(meta_doc, ensure_ascii=False, indent=2), encoding="utf-8")

    def get_task(self, task_id: str, include_result: bool = True) -> dict[str, Any] | None:
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                return None
            return self._public_task(task, include_result=include_result)

    def list_tasks(self, limit: int = 20) -> list[dict[str, Any]]:
        with self.lock:
            recent_ids = list(reversed(self.task_order[-limit:]))
            return [self._public_task(self.tasks[tid], include_result=False) for tid in recent_ids]

    def cancel_task(self, task_id: str) -> dict[str, Any] | None:
        with self.lock:
            task = self.tasks.get(task_id)
            if not task:
                return None
            if task["status"] in ("pending", "running"):
                task["status"] = "failed"
                task["error"] = "任务已手动取消"
                task["finished_at"] = now_iso()
            return self._public_task(task, include_result=False)

    @staticmethod
    def _public_task(task: dict[str, Any], include_result: bool) -> dict[str, Any]:
        data = {
            "id": task["id"],
            "title": task["title"],
            "status": task["status"],
            "new_chat": task["new_chat"],
            "created_at": task["created_at"],
            "started_at": task["started_at"],
            "finished_at": task["finished_at"],
            "output_path": task["output_path"],
            "error": task["error"],
            "prompt_chars": len(task["prompt"]),
            "result_chars": len(task["result_text"]) if task["result_text"] else 0,
        }
        if include_result:
            data["result_text"] = task["result_text"]
        return data


def make_handler(state: BridgeState) -> type[BaseHTTPRequestHandler]:
    class BridgeHandler(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def log_message(self, format: str, *args: Any) -> None:
            # 保持控制台清爽，仅打印关键业务日志
            return

        def _send_json(self, code: int, payload: Any) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Bridge-Token")
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length", "0") or "0")
            if length <= 0:
                return {}
            body = self.rfile.read(length)
            return json.loads(body.decode("utf-8"))

        def do_OPTIONS(self) -> None:
            self.send_response(HTTPStatus.NO_CONTENT)
            self.send_header("Access-Control-Allow-Origin", "*")
            self.send_header("Access-Control-Allow-Methods", "GET, POST, DELETE, OPTIONS")
            self.send_header("Access-Control-Allow-Headers", "Content-Type, X-Bridge-Token")
            self.send_header("Content-Length", "0")
            self.end_headers()

        def do_GET(self) -> None:
            if not state.check_auth(self.headers):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Unauthorized"})
                return

            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"
            query = parse_qs(parsed.query)

            if path in ("/", "/api/health"):
                self._send_json(HTTPStatus.OK, state.get_health())
                return

            if path == "/api/tasks":
                limit = int(query.get("limit", ["20"])[0])
                self._send_json(HTTPStatus.OK, {"ok": True, "tasks": state.list_tasks(limit=limit)})
                return

            if path == "/api/next":
                worker_meta = {
                    "tab_url": query.get("tab_url", [None])[0],
                    "page_ready": query.get("page_ready", ["true"])[0].lower() == "true",
                    "status": query.get("status", ["idle"])[0],
                }
                task = state.claim_next_task(worker_meta)
                self._send_json(HTTPStatus.OK, {"ok": True, "task": task})
                return

            m = re.fullmatch(r"/api/tasks/([a-fA-F0-9]+)", path)
            if m:
                task_id = m.group(1)
                include_result = query.get("include_result", ["1"])[0] != "0"
                task = state.get_task(task_id, include_result=include_result)
                if not task:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Task not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "task": task})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

        def do_POST(self) -> None:
            if not state.check_auth(self.headers):
                self._send_json(HTTPStatus.UNAUTHORIZED, {"ok": False, "error": "Unauthorized"})
                return

            parsed = urlparse(self.path)
            path = parsed.path.rstrip("/") or "/"

            try:
                data = self._read_json()
            except Exception as exc:
                self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": f"JSON 解析失败: {exc}"})
                return

            if path == "/api/heartbeat":
                state.record_heartbeat(data)
                self._send_json(HTTPStatus.OK, {"ok": True})
                return

            if path == "/api/tasks":
                try:
                    task = state.create_task(data)
                except ValueError as exc:
                    self._send_json(HTTPStatus.BAD_REQUEST, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.CREATED, {"ok": True, "task": task})
                return

            m = re.fullmatch(r"/api/tasks/([a-fA-F0-9]+)/result", path)
            if m:
                task_id = m.group(1)
                try:
                    task = state.complete_task(task_id, data)
                except KeyError as exc:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": str(exc)})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "task": task})
                return

            m = re.fullmatch(r"/api/tasks/([a-fA-F0-9]+)/cancel", path)
            if m:
                task_id = m.group(1)
                task = state.cancel_task(task_id)
                if not task:
                    self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Task not found"})
                    return
                self._send_json(HTTPStatus.OK, {"ok": True, "task": task})
                return

            self._send_json(HTTPStatus.NOT_FOUND, {"ok": False, "error": "Not found"})

    return BridgeHandler


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Gemini Web 本地桥接服务")
    parser.add_argument("--host", default=os.environ.get("BRIDGE_HOST", DEFAULT_HOST), help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=int(os.environ.get("BRIDGE_PORT", DEFAULT_PORT)), help="监听端口（默认 18765）")
    parser.add_argument("--output-dir", default=os.environ.get("BRIDGE_OUTPUT_DIR", str(DEFAULT_OUTPUT_DIR)), help="结果落盘目录")
    parser.add_argument("--token", default=os.environ.get("BRIDGE_TOKEN", ""), help="可选本地鉴权 Token")
    return parser.parse_args()


def main() -> None:
    args = parse_args()
    output_dir = Path(args.output_dir).expanduser().resolve()
    state = BridgeState(output_dir=output_dir, token=args.token)
    server = ThreadingHTTPServer((args.host, args.port), make_handler(state))

    print("=" * 60, flush=True)
    print("  Gemini Web Local Bridge Server 已启动", flush=True)
    print(f"  监听地址 : http://{args.host}:{args.port}", flush=True)
    print(f"  落盘目录 : {output_dir}", flush=True)
    print(f"  Token校验: {'已开启' if args.token else '未开启（仅限本机 127.0.0.1）'}", flush=True)
    print("=" * 60, flush=True)

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n正在关闭桥接服务...", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
