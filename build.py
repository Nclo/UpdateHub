# -*- coding: utf-8 -*-
"""UpdateHub 打包脚本（onedir 模式，非单文件）"""
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

BASE = Path(__file__).resolve().parent
DIST = BASE / "dist"
BUILD = BASE / "build"

# 默认数据模板：随 exe 分发，首次运行复制到 exe 旁的 data/
DEFAULT_DATA = BUILD / "default_data"


def prepare():
    # 不批量删除目录（避免触发安全策略）：只清理默认数据模板目录内的两个文件
    BUILD.mkdir(exist_ok=True)
    DEFAULT_DATA.mkdir(parents=True, exist_ok=True)
    for f in DEFAULT_DATA.glob("*.json"):
        try: f.unlink()
        except Exception: pass

    # 只放"出厂默认"清单与配置，不放运行期产生的 state/tasks/groups
    apps_path = BASE / "data" / "apps.json"
    cfg = BASE / "data" / "config.json"
    if apps_path.is_file():
        with open(apps_path, encoding="utf-8") as f:
            apps = json.load(f)
        # 剔除运行期字段，保持首次运行干净（未检查状态），同时大幅减小体积
        keep = {"id", "name", "owner_repo", "local_version", "group", "tags", "local_path", "note", "ignore_version", "install_dir"}
        clean = []
        for a in apps:
            c = {k: v for k, v in a.items() if k in keep}
            c["status"] = "unknown"
            c["latest_version"] = None
            clean.append(c)
        with open(DEFAULT_DATA / "apps.json", "w", encoding="utf-8") as f:
            json.dump(clean, f, ensure_ascii=False, indent=2)
        print(f"[prepare] default_data <- {len(clean)} apps (cleaned), {os.path.getsize(DEFAULT_DATA / 'apps.json')} bytes")
    # 出厂配置要"干净"：不能带本机的 Token/代理，下载方式给新用户默认内置下载
    if cfg.is_file():
        with open(cfg, encoding="utf-8") as f:
            c = json.load(f)
        c.update({"token": "", "proxy": "", "downloader": "builtin",
                  "auto_install": False, "cleanup_after_install": "keep"})
        c.pop("idm_enabled", None)
        with open(DEFAULT_DATA / "config.json", "w", encoding="utf-8") as f:
            json.dump(c, f, ensure_ascii=False, indent=2)
        print(f"[prepare] default_data <- config.json (sanitized)")
    # 分组清单也要随包分发，否则首次运行的详情页分组下拉是空的
    groups = BASE / "data" / "groups.json"
    if groups.is_file():
        shutil.copy2(groups, DEFAULT_DATA / "groups.json")
        print(f"[prepare] default_data <- groups.json ({len(json.load(open(groups, encoding='utf-8')))} groups)")


def build():
    sep = ";" if os.name == "nt" else ":"
    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--clean",
        "--onedir",                      # 目录模式，非单文件
        "--windowed",                    # 无控制台，纯窗口
        "--name", "UpdateHub",
        "--distpath", str(DIST),
        "--workpath", str(BUILD / "work"),
        "--specpath", str(BUILD),
        "--add-data", f"{BASE / 'web'}{sep}web",
        "--add-data", f"{DEFAULT_DATA}{sep}default_data",
        "--hidden-import", "ctypes.wintypes",
        "--hidden-import", "winreg",
    ]
    # 只在环境里真有 pywebview 时才打包原生窗口依赖；否则走 Edge 应用模式窗口
    try:
        import importlib.util
        has_pw = importlib.util.find_spec("webview") is not None
    except Exception:
        has_pw = False
    if has_pw:
        cmd += ["--hidden-import", "clr", "--collect-all", "webview", "--collect-all", "clr_loader"]
    else:
        print("[build] pywebview 未安装，窗口走 Edge 应用模式")
    ico = BASE / "icon.ico"
    if ico.is_file():
        cmd += ["--icon", str(ico)]
    cmd.append(str(BASE / "window.py"))
    print("[build] " + " ".join(cmd))
    r = subprocess.run(cmd, cwd=str(BASE))
    return r.returncode


def postprocess():
    """把 web 与默认数据同时放一份到 exe 旁，便于用户改界面；data 目录预创建。"""
    out = DIST / "UpdateHub"
    if not out.is_dir():
        print("[post] dist not found"); return
    # 复制 web 到 exe 旁（资源优先从 _MEIPASS 读，但旁边留一份方便定制）
    web_src = BASE / "web"
    if web_src.is_dir():
        shutil.copytree(web_src, out / "web", dirs_exist_ok=True)
    # 预创建 data 目录并放默认清单
    data_dir = out / "data"
    data_dir.mkdir(exist_ok=True)
    for name in ("apps.json", "config.json"):
        src = DEFAULT_DATA / name
        if src.is_file() and not (data_dir / name).exists():
            shutil.copy2(src, data_dir / name)
    # 启动脚本说明
    readme = out / "使用说明.txt"
    readme.write_text(
        "UpdateHub v0.6.1\n"
        "================\n"
        "1. 双击 UpdateHub.exe，直接弹出程序窗口（不是浏览器标签页）\n"
        "2. 三个标签页：已安装软件 / 检查更新 / 下载中心\n"
        "3. 双击卡片启动软件；📁 打开安装目录；⋯ 进详情（改分组/换图标/看资产/删本地文件）\n"
        "4. 「一键检查更新」会先读本地 exe 版本再查 GitHub，手动升级过的软件不会再误报\n"
        "5. 设置里下载目录与安装目录分开；下载方式可选内置下载（默认，无需 IDM）或 IDM\n"
        "6. 自动安装时可选择安装成功后是否删掉下载的安装包\n"
        "7. 下载中心：任务可暂停/继续、删除、重新安装，也可一键清空已完成\n"
        "8. 关闭窗口即退出程序\n"
        "9. data\\ 目录存放清单、配置、图标和日志，可备份迁移\n"
        "10. 排查问题看 data\\window.log（启动窗口）和 data\\launch.log（启动软件）\n"
        "11. 若窗口打不开（系统缺 WebView2），设置环境变量 UPDATEHUB_UI=edge 后再启动\n",
        encoding="utf-8")
    print(f"[post] done -> {out}")


if __name__ == "__main__":
    prepare()
    code = build()
    if code == 0:
        postprocess()
    print(f"[done] exit={code}")
    sys.exit(code)
