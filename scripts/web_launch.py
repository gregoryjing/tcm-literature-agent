# -*- coding: utf-8 -*-
"""web_launch.py —— 一键启动：找端口、起服务、开浏览器

行为：
  1. 从 8765 起扫描已运行的本项目服务；找到就只打开浏览器，不重复启动；
  2. 没找到就找第一个空闲端口启动 api_server.py；
  3. 服务就绪后打开浏览器，并守在窗口里；Ctrl+C 一起停掉。

为什么不用固定端口：本机同时开别的服务时，8765 可能被占；
固定端口失败会让"一键启动"变成"一键报错"。
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.request
import webbrowser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PORTS = range(8765, 8786)


def health(port, timeout=0.8):
    try:
        with urllib.request.urlopen(
                f"http://127.0.0.1:{port}/api/health", timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
            return bool(data.get("ok") and data.get("app") == "zhenliu")
    except Exception:
        return False


def free(port):
    with socket.socket() as s:
        try:
            s.bind(("127.0.0.1", port))
            return True
        except OSError:
            return False


def open_browser(port):
    url = f"http://127.0.0.1:{port}"
    try:
        ok = webbrowser.open(url, new=2)
    except Exception:
        ok = False
    if not ok and hasattr(os, "startfile"):
        try:
            os.startfile(url)  # noqa: S606
            ok = True
        except Exception:
            pass
    print(f"\n  已就绪：{url}")
    if not ok:
        print("  浏览器没有自动打开，请手动访问上面的地址。")


def main():
    for port in PORTS:
        if health(port):
            print(f"  服务已在运行：http://127.0.0.1:{port}")
            open_browser(port)
            return 0

    tried = 0
    for port in PORTS:
        if not free(port):
            continue
        tried += 1
        print(f"  正在启动（端口 {port}）…")
        env = os.environ.copy()
        # 低召回兜底：只在本地模型可用时生效；可在外部显式覆盖为 0
        env.setdefault("ZHENGLIU_SEMANTIC_FALLBACK", "1")
        # 语义召回 + 上传补链：默认给 Web 进程打开；Ollama 不可用时自动跳过
        env.setdefault("ZHENGLIU_SEMANTIC_RECALL", "1")
        env.setdefault("ZHENGLIU_MODEL_INGEST", "1")
        # 无标记自由文本 / 医案：默认启用；模型不可用时由上传流程降级并提示
        env.setdefault("ZHENGLIU_FREEFORM_PARSE", "1")
        # 语义缓存由 qwen3-embedding:4b 构建，模型名须与缓存一致，否则整份索引失效
        env.setdefault("ZHENGLIU_EMBED_MODEL", "qwen3-embedding:4b")
        child = subprocess.Popen(
            [sys.executable, str(ROOT / "scripts" / "api_server.py"),
             "--port", str(port)],
            cwd=str(ROOT), env=env,
        )
        ready = False
        deadline = time.time() + 25
        while time.time() < deadline:
            if health(port):
                ready = True
                break
            if child.poll() is not None:
                break
            time.sleep(0.25)
        if not ready:
            if child.poll() is None:
                child.terminate()
                try:
                    child.wait(timeout=3)
                except subprocess.TimeoutExpired:
                    child.kill()
            print(f"  端口 {port} 启动失败，换下一个。")
            if tried >= 3:
                break
            continue
        print("  启动完成。关闭本窗口或按 Ctrl+C 即可停止服务。")
        open_browser(port)
        try:
            child.wait()
        except KeyboardInterrupt:
            print("\n  正在停止服务…")
            child.terminate()
            try:
                child.wait(timeout=5)
            except subprocess.TimeoutExpired:
                child.kill()
        return 0

    print("  没有找到可用端口（8765–8785），请先关闭占用端口的程序。")
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
