# -*- coding: utf-8 -*-
"""
UpdateHub 窗口版入口。

启动顺序：
  1. 内嵌 HTTP 服务（端口被占自动换空闲端口）
  2. 尝试 pywebview 原生窗口（EdgeChromium/MSEdge 内核）
  3. 失败则退到 Edge --app 模式窗口（无地址栏、无标签页）
  4. 再失败则打开默认浏览器

窗口关闭后进程退出；--windowed 打包下没有控制台，诊断写 data/window.log。
"""
import os
import sys
import time
import subprocess
import traceback


class _Null:
    def write(self, *a):
        pass

    def flush(self):
        pass

    def isatty(self):
        return False


# 必须在 import server 之前处理：windowed 模式下 stdout/stderr 为 None，print 会炸
if sys.stdout is None:
    sys.stdout = _Null()
if sys.stderr is None:
    sys.stderr = _Null()

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import server as hub       # noqa: E402


LOG = hub.DATA / "window.log"


def log(msg):
    try:
        with open(LOG, "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


# ---------- Edge 应用模式（兜底窗口） ----------
def find_edge():
    cands = [
        os.path.expandvars(r"%ProgramFiles(x86)%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%ProgramFiles%\Microsoft\Edge\Application\msedge.exe"),
        os.path.expandvars(r"%LocalAppData%\Microsoft\Edge\Application\msedge.exe"),
    ]
    for c in cands:
        if c and os.path.isfile(c):
            return c
    try:
        import winreg
        with winreg.OpenKey(
            winreg.HKEY_LOCAL_MACHINE,
            r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths\msedge.exe",
        ) as k:
            p = (winreg.QueryValue(k, None) or "").strip('"')
            if p and os.path.isfile(p):
                return p
    except Exception:
        pass
    return ""


def run_edge_window(url):
    exe = find_edge()
    if not exe:
        log("edge not found")
        return False
    cmd = [
        exe,
        f"--app={url}",
        "--no-first-run",
        "--no-default-browser-check",
        "--window-size=1340,900",
    ]
    log("edge app mode: " + " ".join(cmd))
    try:
        subprocess.Popen(cmd, close_fds=True)
    except Exception as e:
        log(f"edge launch failed: {e}")
        return False

    # Edge 常驻进程会立即接手，拿不到真实存活状态 → 用页面心跳判断窗口是否还开着
    idle_limit = int(os.environ.get("UPDATEHUB_IDLE", "300"))
    time.sleep(3)
    while True:
        time.sleep(5)
        age = time.time() - hub.last_ping()
        if age > idle_limit:
            log(f"no heartbeat for {int(age)}s, exiting")
            return True


# ---------- pywebview 原生窗口 ----------
def run_webview(url):
    try:
        import webview
    except Exception as e:
        log(f"pywebview import failed: {e}")
        return False
    try:
        webview.create_window(
            "UpdateHub - GitHub 软件管理器",
            url,
            width=1340,
            height=900,
            min_size=(1040, 660),
            text_select=True,
        )
        webview.start(debug=False)
        log("webview closed normally")
        return True
    except Exception:
        log("webview runtime failed:\n" + traceback.format_exc())
        return False


def main():
    log("=" * 50)
    log(f"start: frozen={hub.FROZEN} base={hub.BASE}")
    server, port = hub.start_server(hub.PORT)
    url = f"http://127.0.0.1:{port}"
    log(f"serving {url}")
    hub.start_background_jobs()

    mode = os.environ.get("UPDATEHUB_UI", "").lower()
    try:
        if mode == "edge":
            ok = run_edge_window(url)
        elif mode == "browser":
            import webbrowser
            webbrowser.open(url)
            ok = True
            while True:
                time.sleep(5)
                if time.time() - hub.last_ping() > 300:
                    break
        else:
            ok = run_webview(url) or run_edge_window(url)
    except KeyboardInterrupt:
        ok = True
    finally:
        hub.stop_scheduler()
        try:
            server.shutdown()
        except Exception:
            pass
    log(f"exit: mode={mode or 'auto'} ok={ok}")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
