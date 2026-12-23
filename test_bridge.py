#!/usr/bin/env python3
"""
端到端自测脚本：
启动临时 bridge_server（随机端口），模拟 Chrome 扩展轮询并回传 Markdown，
调用 dispatch.py 验证派发、等待、落盘（.md + .meta.json）全流程。
"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from http.server import ThreadingHTTPServer
from pathlib import Path

from bridge_server import BridgeState, make_handler


def mock_extension_worker(base_url: str, stop_event: threading.Event, token: str = "") -> None:
    headers = {"Accept": "application/json"}
    if token:
        headers["X-Bridge-Token"] = token

    while not stop_event.is_set():
        try:
            req = urllib.request.Request(
                f"{base_url}/api/next?tab_url=https://gemini.google.com/app&page_ready=true&status=idle",
                headers=headers,
                method="GET",
            )
            with urllib.request.urlopen(req, timeout=5) as resp:
                data = json.loads(resp.read().decode("utf-8"))
            task = data.get("task")
            if task:
                time.sleep(0.3)
                result_md = (
                    f"# {task['title']}（模拟结果）\n\n"
                    f"已收到 Prompt（{len(task['prompt'])} 字）：\n\n"
                    f"> {task['prompt']}\n\n"
                    "## 结论\n\n- 桥接链路工作正常\n- 结果已成功落盘\n"
                )
                post_headers = {**headers, "Content-Type": "application/json; charset=utf-8"}
                body = json.dumps(
                    {
                        "ok": True,
                        "result": result_md,
                        "url": "https://gemini.google.com/app/mock123",
                    },
                    ensure_ascii=False,
                ).encode("utf-8")
                post_req = urllib.request.Request(
                    f"{base_url}/api/tasks/{task['id']}/result",
                    data=body,
                    headers=post_headers,
                    method="POST",
                )
                with urllib.request.urlopen(post_req, timeout=5) as post_resp:
                    assert post_resp.status == 200
        except Exception:
            pass
        time.sleep(0.2)


def main() -> int:
    with tempfile.TemporaryDirectory(prefix="gemini_bridge_test_") as tmp:
        out_dir = Path(tmp) / "outputs"
        token = "test-local-token"
        state = BridgeState(output_dir=out_dir, token=token)
        server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(state))
        port = server.server_address[1]
        base_url = f"http://127.0.0.1:{port}"

        srv_thread = threading.Thread(target=server.serve_forever, daemon=True)
        srv_thread.start()

        stop_event = threading.Event()
        worker_thread = threading.Thread(
            target=mock_extension_worker, args=(base_url, stop_event, token), daemon=True
        )
        worker_thread.start()

        try:
            # 等待模拟扩展发一次心跳
            time.sleep(0.5)

            dispatch_py = Path(__file__).resolve().parent / "dispatch.py"
            # 1. 测试 --health
            h_res = subprocess.run(
                [sys.executable, str(dispatch_py), "--server", base_url, "--token", token, "--health"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            assert h_res.returncode == 0, f"health check failed: {h_res.stdout} {h_res.stderr}"
            health_json = json.loads(h_res.stdout)
            assert health_json["worker_online"] is True

            # 2. 测试任务派发与落盘
            d_res = subprocess.run(
                [
                    sys.executable,
                    str(dispatch_py),
                    "--server",
                    base_url,
                    "--token",
                    token,
                    "--title",
                    "深度调研测试",
                    "--prompt",
                    "请输出一份极简本地桥接方案验证报告",
                    "--poll-interval",
                    "0.2",
                    "--json",
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
            assert d_res.returncode == 0, f"dispatch failed: {d_res.stdout} {d_res.stderr}"
            task_info = json.loads(d_res.stdout)
            assert task_info["status"] == "completed"

            out_path = Path(task_info["output_path"])
            meta_path = out_path.with_suffix(out_path.suffix + ".meta.json")
            assert out_path.exists(), f"missing output file: {out_path}"
            assert meta_path.exists(), f"missing meta file: {meta_path}"

            content = out_path.read_text(encoding="utf-8")
            assert "桥接链路工作正常" in content

            print("[PASS] 全部端到端自测通过！")
            print(f"       落盘文件验证: {out_path.name} ({len(content)} 字符)")
            return 0
        finally:
            stop_event.set()
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    raise SystemExit(main())
