#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
UpdateHub v0.6 - 本地 GitHub 软件更新管理器
零依赖：Python 3.8+ 标准库。
v0.2 新增：每日后台自动检查 / exe 版本读取 / IDM 一键下载安装 / GitHub 地址解析下载 / 默认安装目录 / 分组管理。
v0.3 新增：紧凑卡片六列 / 双击启动 / 删除本地文件 / 额度横幅。
v0.4 变更：检查前先刷新本地 exe 版本（修复手动升级后仍提示有更新）/ 刷新版本并入一键检查 /
          下载目录与安装目录分开 / Release 资产按平台过滤 / 图标优先取仓库 README。
"""
import os
import re
import ssl
import sys
import json
import time
import uuid
import shutil
import ctypes
import ctypes.wintypes
import threading
import subprocess
import urllib.request
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer, BaseHTTPRequestHandler
from pathlib import Path
from concurrent.futures import ThreadPoolExecutor, as_completed

# 冻结（PyInstaller）时：BASE 取 exe 所在目录，资源从 _MEIPASS 读
FROZEN = getattr(sys, "frozen", False)
if FROZEN:
    BASE = Path(sys.executable).resolve().parent          # exe 旁边：可写
    RES = Path(getattr(sys, "_MEIPASS", BASE))            # 临时解压目录：只读资源
else:
    BASE = Path(__file__).resolve().parent
    RES = BASE

DATA = BASE / "data"
WEB = RES / "web"
APPS_FILE = DATA / "apps.json"
CONFIG_FILE = DATA / "config.json"
STATE_FILE = DATA / "state.json"
TASKS_FILE = DATA / "tasks.json"
PORT = int(os.environ.get("UPDATEHUB_PORT", "8765"))
IDM = r"C:\Program Files (x86)\Internet Download Manager\IDMan.exe"
REG_PATH = r"HKCU\Software\DownloadManager"

DATA.mkdir(exist_ok=True)


def bootstrap_data():
    """冻结版首次运行：把内置默认清单/配置复制到 exe 旁的可写目录。"""
    if not FROZEN:
        return
    defaults = RES / "default_data"
    if not defaults.is_dir():
        return
    for name, target in (("apps.json", APPS_FILE), ("config.json", CONFIG_FILE),
                         ("groups.json", DATA / "groups.json")):
        src = defaults / name
        if src.is_file() and not target.exists():
            try:
                target.write_bytes(src.read_bytes())
                print(f"[init] created {target}")
            except Exception as e:
                print(f"[init] failed {target}: {e}")


bootstrap_data()

DEFAULT_CONFIG = {
    "proxy": "http://127.0.0.1:7897",
    "token": "",
    "theme": "light",
    "concurrency": 4,
    "daily_enabled": True,
    "daily_time": "09:00",
    "download_dir": r"D:\Program Files\UpdateHub Downloads",   # 下载保存位置
    "install_dir": r"D:\Program Files\UpdateHub Apps",         # zip 解压 / 便携包落地位置
    "downloader": "builtin",          # builtin=内置下载，idm=Internet Download Manager
    "auto_install": False,
    "cleanup_after_install": "keep",  # keep=保留安装包，delete=安装成功后删除
}

_lock = threading.Lock()
_scheduler_stop = threading.Event()
_tasks_lock = threading.RLock()      # 任务表的读-改-写必须整段加锁，否则并发下载会互相覆盖状态
_install_lock = threading.Lock()     # 安装串行：解压/重索引要改 apps.json，并发会丢更新
_idm_lock = threading.Lock()         # IDM 注册表开关不能并发切
_ctrl_lock = threading.Lock()
_ctrl = {}                           # task_id -> {"pause": Event, "cancel": Event}
_last_ping = [time.time()]


def last_ping():
    """前端最近一次心跳时间，窗口版据此判断界面是否还开着。"""
    return _last_ping[0]


# GitHub 额度状态：给界面底部横幅用
_LAST_LIMIT = {"limited": False, "reset_at": "", "remaining": None, "updated": ""}


def set_rate_limit(limited, reset_at="", remaining=None):
    _LAST_LIMIT.update(limited=bool(limited), reset_at=reset_at or "",
                       remaining=remaining,
                       updated=time.strftime("%Y-%m-%d %H:%M:%S"))


def get_rate_limit():
    out = dict(_LAST_LIMIT)
    out["token_set"] = bool(load_config().get("token"))
    return out


def stop_scheduler():
    _scheduler_stop.set()


# ---------- 存储 ----------
def load_json(path, default):
    try:
        if path.exists():
            with open(path, "r", encoding="utf-8") as f:
                return json.load(f)
    except Exception as e:
        print(f"[warn] load {path.name}: {e}")
    return default


def save_json(path, obj):
    with _lock:
        tmp = path.with_suffix(path.suffix + ".tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(obj, f, ensure_ascii=False, indent=2)
        os.replace(tmp, path)


def load_apps():
    """读清单，并给旧数据里的 assets 补 match 字段（早期版本没存）。"""
    apps = load_json(APPS_FILE, [])
    for a in apps:
        for x in (a.get("assets") or []):
            if "match" not in x:
                try:
                    x["match"] = asset_matches_device(x.get("name") or "")
                except Exception:
                    x["match"] = True
    return apps
def save_apps(a): save_json(APPS_FILE, a)


def load_config():
    c = load_json(CONFIG_FILE, {})
    m = dict(DEFAULT_CONFIG)
    # 旧版只有一个 default_install_dir（其实当下载目录在用），迁移成 download_dir + install_dir
    old = (c.get("default_install_dir") or "").strip()
    if old and not c.get("download_dir"):
        m["download_dir"] = old
    for k, v in c.items():
        if k in ("default_install_dir", "idm_enabled"):
            continue
        if k in DEFAULT_CONFIG:
            m[k] = v
    # 旧的布尔开关 idm_enabled → 新的 downloader 枚举；老配置保持原有行为，新装默认内置下载
    if not c.get("downloader") and "idm_enabled" in c:
        m["downloader"] = "idm" if c.get("idm_enabled") else "builtin"
    if m.get("downloader") not in ("builtin", "idm"):
        m["downloader"] = "builtin"
    return m


def save_config(c): save_json(CONFIG_FILE, c)


def _usable_path(p):
    r"""配置里的盘不存在时（换机器/没 D 盘）自动落到 %LOCALAPPDATA%\UpdateHub 下。"""
    drive = os.path.splitdrive(p)[0]
    if drive and not os.path.exists(drive + os.sep):
        base = os.path.join(os.environ.get("LOCALAPPDATA") or os.path.expanduser("~"),
                            "UpdateHub")
        return os.path.join(base, os.path.basename(p.rstrip("\\/")) or "Downloads")
    return p


def cfg_download_dir(cfg=None):
    c = cfg or load_config()
    return _usable_path((c.get("download_dir") or DEFAULT_CONFIG["download_dir"]).strip())


def cfg_install_dir(cfg=None):
    c = cfg or load_config()
    return _usable_path((c.get("install_dir") or DEFAULT_CONFIG["install_dir"]).strip())


def migrate_config():
    """把旧配置的 default_install_dir 落盘成 download_dir / install_dir。"""
    raw = load_json(CONFIG_FILE, None)
    if not isinstance(raw, dict):
        return
    if raw.get("download_dir") and raw.get("install_dir") and raw.get("downloader"):
        return
    save_config(load_config())
    print("[init] config migrated to download_dir/install_dir")


try:
    migrate_config()
except Exception as _e:      # 迁移失败不影响启动
    print(f"[init] migrate config failed: {_e}")
def load_state(): return load_json(STATE_FILE, {"last_daily": "", "last_check": ""})
def save_state(s): save_json(STATE_FILE, s)
def load_tasks(): return load_json(TASKS_FILE, [])


def save_tasks(t): save_json(TASKS_FILE, t)


def _tasks_tx(fn):
    """原子地读-改-写任务表。fn(tasks) 里直接改列表即可。"""
    with _tasks_lock:
        tasks = load_tasks()
        fn(tasks)
        save_tasks(tasks)
        return tasks


def task_ctrl(task_id):
    with _ctrl_lock:
        c = _ctrl.get(task_id)
        if c is None:
            c = {"pause": threading.Event(), "cancel": threading.Event()}
            _ctrl[task_id] = c
        return c


def task_ctrl_drop(task_id):
    with _ctrl_lock:
        _ctrl.pop(task_id, None)


class Cancelled(Exception):
    pass


def load_groups():
    """分组列表 = 保存的列表 + 清单里出现过的分组（去重），永远不空。"""
    out = [g for g in load_json(DATA / "groups.json", []) if g]
    for a in load_apps():
        g = (a.get("group") or "未分组").strip() or "未分组"
        if g not in out:
            out.append(g)
    if "未分组" not in out:
        out.append("未分组")
    return out


# ---------- 版本 ----------
def parse_version(s):
    if not s: return None
    m = re.search(r"(\d+(?:\.\d+){1,3})", str(s))
    if not m: return None
    parts = [int(x) for x in m.group(1).split(".")]
    while len(parts) < 4: parts.append(0)
    return tuple(parts[:4])


def is_newer(remote, local):
    rv, lv = parse_version(remote), parse_version(local)
    if not rv or not lv: return None
    return rv > lv


def decide_status(app):
    """按当前 local_version / latest_tag / ignore_version 算状态。

    单独抽出来，避免"改了 local_version 但 status 还留着旧的 outdated"
    （v0.3 的 bug：手动升级后刷新版本，卡片仍显示有更新）。
    """
    ignored = app.get("ignore_version") or ""
    tag = app.get("latest_tag") or app.get("latest_version") or ""
    if ignored and parse_version(ignored) and parse_version(ignored) == parse_version(tag):
        return "ignored"
    if not tag:
        return "unknown"
    cmp = is_newer(tag, app.get("local_version") or "")
    return "outdated" if cmp is True else ("up_to_date" if cmp is False else "unknown")


# ---------- exe 版本读取（ctypes，零依赖） ----------
def read_exe_version(path):
    """用 Windows VersionInfo API 读取 exe/dll 的 FileVersion。"""
    if not path or not os.path.isfile(path):
        return ""
    try:
        ver = ctypes.windll.version
        n = ver.GetFileVersionInfoSizeW(path, None)
        if not n:
            return ""
        buf = ctypes.create_string_buffer(n)
        if not ver.GetFileVersionInfoW(path, 0, n, buf):
            return ""
        r = ctypes.c_uint()
        lp = ctypes.c_void_p()
        if ver.VerQueryValueW(buf, "\\StringFileInfo\\040904b0\\FileVersion", ctypes.byref(lp), ctypes.byref(r)):
            v = ctypes.wstring_at(lp.value).strip()
            if v: return v
        # 遍历 Translation
        lp2 = ctypes.c_void_p(); r2 = ctypes.c_uint()
        if ver.VerQueryValueW(buf, "\\VarFileInfo\\Translation", ctypes.byref(lp2), ctypes.byref(r2)):
            langs = []
            raw = ctypes.string_at(lp2.value, r2.value)
            for i in range(0, len(raw) - 3, 4):
                a, b = raw[i] | (raw[i+1] << 8), raw[i+2] | (raw[i+3] << 8)
                langs.append(f"{a:04x}{b:04x}")
            for lg in langs:
                key = f"\\StringFileInfo\\{lg}\\FileVersion"
                p = ctypes.c_void_p(); sz = ctypes.c_uint()
                if ver.VerQueryValueW(buf, key, ctypes.byref(p), ctypes.byref(sz)):
                    v = ctypes.wstring_at(p.value).strip()
                    if v: return v
    except Exception as e:
        print(f"[warn] read version {path}: {e}")
    return ""


def find_main_exe(app):
    """在 local_path 下找主程序 exe。"""
    p = app.get("local_path", "")
    if not p or not os.path.isdir(p):
        return ""
    name = (app.get("name") or "").lower()
    # 顶层 exe 优先
    candidates = []
    try:
        for f in os.listdir(p):
            if f.lower().endswith(".exe"):
                full = os.path.join(p, f)
                try: size = os.path.getsize(full)
                except Exception: size = 0
                candidates.append((full, size, f.lower()))
    except Exception:
        return ""
    if not candidates: return ""
    # 名字匹配优先
    for full, size, fn in candidates:
        base = fn.replace(".exe", "").replace(" ", "").replace("-", "").replace("_", "")
        if name and (name.replace(" ", "")[:8] in base or base[:8] in name.replace(" ", "")):
            return full
    # 否则取体积最大
    return max(candidates, key=lambda x: x[1])[0]


# ---------- 一键启动 ----------
_BAD_EXE = ("unins", "uninstall", "setup", "install", "update", "updater",
            "crash", "report", "helper", "vc_redist", "dxsetup", "elevate")


def find_launch_exe(app, max_depth=3):
    """定位可启动的主程序：顶层优先，其次向下最多 max_depth 层。

    会排除卸载/安装/更新/崩溃上报类 exe。解压后的便携包常见 App/bin/App.exe 结构。
    """
    p = app.get("local_path", "")
    if not p or not os.path.isdir(p):
        return ""
    name = (app.get("name") or "").lower().replace(" ", "").replace("-", "").replace("_", "")
    root = os.path.abspath(p)
    cands = []
    for dirpath, dirnames, filenames in os.walk(root):
        depth = dirpath[len(root):].count(os.sep)
        if depth >= max_depth:
            dirnames[:] = []
        for f in filenames:
            if not f.lower().endswith(".exe"):
                continue
            low = f.lower()
            if any(k in low for k in _BAD_EXE):
                continue
            full = os.path.join(dirpath, f)
            try:
                size = os.path.getsize(full)
            except Exception:
                size = 0
            if size < 20 * 1024:          # 小于 20KB 基本都是壳/引导程序
                continue
            stem = low[:-4].replace(" ", "").replace("-", "").replace("_", "")
            hit = 1 if (name and (stem in name or name in stem)) else 0
            cands.append((hit, depth, size, full))
    if not cands:
        return ""
    # 名字匹配 > 层级浅 > 体积大
    cands.sort(key=lambda x: (-x[0], x[1], -x[2]))
    return cands[0][3]


# ---------- 装完之后去哪找新程序 ----------
def _name_keys(app):
    """软件名归一化成几个可用于比对 exe 文件名的键。"""
    n = (app.get("name") or "").lower().strip()
    keys = {n, n.replace(" ", ""), n.replace("-", ""), n.replace("_", ""),
            n.replace(" ", "").replace("-", "")}
    return {k for k in keys if len(k) >= 3}


def _walk_exes(root, max_depth=2):
    """列出 root 下的 exe（跳过卸载/安装/更新类），返回 (路径, 小写名, 深度, 大小, mtime)。"""
    out = []
    try:
        base = os.path.abspath(root)
        for dirpath, dirnames, filenames in os.walk(base):
            depth = dirpath[len(base):].count(os.sep)
            if depth >= max_depth:
                dirnames[:] = []
            for f in filenames:
                low = f.lower()
                if not low.endswith(".exe"):
                    continue
                if any(k in low for k in _BAD_EXE):
                    continue
                full = os.path.join(dirpath, f)
                try:
                    st = os.stat(full)
                except Exception:
                    continue
                if st.st_size < 20 * 1024:
                    continue
                out.append((full, low, depth, st.st_size, st.st_mtime))
    except Exception:
        pass
    return out


def app_search_roots(app, cfg=None):
    """安装器可能落地的候选目录：[(路径, 是否必须文件名匹配)]。

    NSIS/Inno/MSI 常自己决定装到哪（很多是 %LOCALAPPDATA%\\Programs\\xxx），
    不能只在旧 local_path 里找，否则升级完还读到旧版本。
    """
    name = safe_dirname((app or {}).get("name"))
    seen, roots = set(), []

    def add(p, strict):
        if not p:
            return
        p = os.path.abspath(p)
        if p.lower() in seen or not os.path.isdir(p):
            return
        seen.add(p.lower())
        roots.append((p, strict))

    la = os.environ.get("LOCALAPPDATA") or ""
    pf = os.environ.get("ProgramFiles") or r"C:\Program Files"
    pf86 = os.environ.get("ProgramFiles(x86)") or r"C:\Program Files (x86)"
    # 明确属于本软件的目录：不用强制名字匹配
    add((app.get("local_path") or "").strip(), False)
    add(install_target(app, cfg), False)
    add(os.path.join(pf, name), False)
    add(os.path.join(pf86, name), False)
    add(os.path.join(la, "Programs", name), False)
    add(os.path.join(la, name), False)
    add(os.path.join(cfg_install_dir(cfg), name), False)
    # 公共目录：只扫"子目录名跟软件名对得上"的，避免把别的软件认成它，也避免扫全盘
    add(os.path.join(la, "Programs"), True)
    add(cfg_install_dir(cfg), True)
    add(pf, True)
    add(pf86, True)
    return roots


def _shared_root_exes(root, keys, max_depth=2):
    """在公共目录下只进"名字对得上"的子目录找 exe。"""
    out = []
    try:
        for d in os.listdir(root):
            p = os.path.join(root, d)
            if not os.path.isdir(p):
                continue
            dn = d.lower().replace(" ", "").replace("-", "").replace("_", "")
            if not any(k and (k in dn or dn in k) for k in keys):
                continue
            out += _walk_exes(p, max_depth)
    except Exception:
        pass
    return out


def search_installed_exe(app, cfg=None, since=0.0):
    """在候选目录里找"装好的主程序"，返回 (exe, version)。

    采用条件：版本比现有 local_version 新，或者在 since 之后被写入过（刚装完）。
    都没有就返回空，避免把版本读回旧的。
    """
    cur = parse_version(app.get("local_version") or "")
    keys = _name_keys(app)
    best = None
    for root, strict in app_search_roots(app, cfg):
        found = _shared_root_exes(root, keys) if strict else _walk_exes(root, 2)
        for full, low, depth, size, mt in found:
            stem = low[:-4].replace(" ", "").replace("-", "").replace("_", "")
            hit = 1 if any(k and (k in stem or stem in k) for k in keys) else 0
            v = read_exe_version(full)
            if not v:
                continue
            vt = parse_version(v) or ()
            newer = 1 if (vt and (cur is None or vt > cur)) else 0
            fresh = 1 if (since and mt >= since - 180) else 0
            if not newer and not fresh:
                continue
            score = (newer, hit, fresh, vt, mt)
            if best is None or score > best[0]:
                best = (score, full, v)
    if not best:
        return "", ""
    return best[1], best[2]


def child_env():
    """给子进程一份干净环境。

    PyInstaller 会把 _internal（内含 python311.dll、VCRUNTIME140.dll 等）塞进 PATH，
    子进程继承后可能加载到错误的 DLL 而"启动即死"（exit 5/0 且无窗口）。
    这里把打包目录和 _PYI* 变量清掉，让子进程用系统自己的运行时。
    """
    env = dict(os.environ)
    for k in list(env):
        ku = k.upper()
        if ku.startswith("_PYI") or ku in ("_MEIPASS2", "PYTHONHOME", "PYTHONPATH"):
            env.pop(k, None)
    bad = set()
    for d in (RES, BASE / "_internal", Path(sys.executable).resolve().parent, BASE):
        try:
            bad.add(os.path.normcase(os.path.normpath(str(d))))
        except Exception:
            pass
    kept = []
    for part in env.get("PATH", "").split(os.pathsep):
        if not part:
            continue
        try:
            if os.path.normcase(os.path.normpath(part)) in bad:
                continue
        except Exception:
            pass
        kept.append(part)
    env["PATH"] = os.pathsep.join(kept)
    return env


def _llog(msg):
    """启动诊断日志（windowed 下 print 不可见）。"""
    try:
        with open(DATA / "launch.log", "a", encoding="utf-8") as f:
            f.write(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}\n")
    except Exception:
        pass


def shell_execute(exe):
    """ShellExecuteW 打开程序，等价于资源管理器里双击。返回 >32 视为成功。"""
    try:
        from ctypes import wintypes
        # ShellExecute 在部分线程需要 OLE 初始化，失败不影响主流程
        try:
            ctypes.WinDLL("ole32").CoInitialize(None)
        except Exception:
            pass
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.ShellExecuteW.argtypes = [
            wintypes.HWND, wintypes.LPCWSTR, wintypes.LPCWSTR,
            wintypes.LPCWSTR, wintypes.LPCWSTR, ctypes.c_int]
        shell32.ShellExecuteW.restype = ctypes.c_void_p
        r = shell32.ShellExecuteW(None, "open", exe, None,
                                  os.path.dirname(exe), 1)  # SW_SHOWNORMAL
        rc = int(r) if r else 0
        err = ctypes.get_last_error()
        _llog(f"ShellExecute {exe} -> rc={rc} last_error={err}")
        return rc
    except Exception as e:
        _llog(f"ShellExecute {exe} exception: {e}")
        return 0


def open_dir(path):
    """在资源管理器里打开目录（不存在就先创建）。返回 (ok, path_or_msg)。"""
    raw = str(path or "").strip().strip('"')
    if not raw:
        return False, "没有配置路径"
    p = os.path.expandvars(os.path.expanduser(raw))
    try:
        os.makedirs(p, exist_ok=True)
    except Exception as e:
        return False, f"目录不存在且无法创建：{e}"
    try:
        subprocess.Popen(["explorer.exe", os.path.normpath(p)],
                         close_fds=True, env=child_env())
        return True, p
    except Exception as e:
        return False, f"{type(e).__name__}: {e}"


class _PROCESSENTRY32(ctypes.Structure):
    _fields_ = [
        ("dwSize", ctypes.wintypes.DWORD),
        ("cntUsage", ctypes.wintypes.DWORD),
        ("th32ProcessID", ctypes.wintypes.DWORD),
        ("th32DefaultHeapID", ctypes.POINTER(ctypes.c_ulong)),
        ("th32ModuleID", ctypes.wintypes.DWORD),
        ("cntThreads", ctypes.wintypes.DWORD),
        ("th32ParentProcessID", ctypes.wintypes.DWORD),
        ("pcPriClassBase", ctypes.wintypes.LONG),
        ("dwFlags", ctypes.wintypes.DWORD),
        ("szExeFile", ctypes.c_wchar * 260),
    ]


def find_pids(exe_name):
    """用 Toolhelp 快照按进程名找 PID。"""
    pids = []
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateToolhelp32Snapshot.argtypes = [ctypes.wintypes.DWORD, ctypes.wintypes.DWORD]
        k32.CreateToolhelp32Snapshot.restype = ctypes.c_void_p
        k32.Process32FirstW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32)]
        k32.Process32FirstW.restype = ctypes.wintypes.BOOL
        k32.Process32NextW.argtypes = [ctypes.c_void_p, ctypes.POINTER(_PROCESSENTRY32)]
        k32.Process32NextW.restype = ctypes.wintypes.BOOL
        k32.CloseHandle.argtypes = [ctypes.c_void_p]

        snap = k32.CreateToolhelp32Snapshot(0x00000002, 0)   # TH32CS_SNAPPROCESS
        if not snap or snap == ctypes.c_void_p(-1).value:
            return pids
        entry = _PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(_PROCESSENTRY32)
        name = exe_name.lower()
        ok = k32.Process32FirstW(snap, ctypes.byref(entry))
        while ok:
            if (entry.szExeFile or "").lower() == name:
                pids.append(int(entry.th32ProcessID))
            ok = k32.Process32NextW(snap, ctypes.byref(entry))
        k32.CloseHandle(snap)
    except Exception as e:
        print(f"[warn] find_pids: {e}")
    return pids


def launch_app(app):
    """启动软件主程序，返回 (ok, msg, exe)。

    优先 ShellExecute（同双击，继承资源管理器权限）；失败再退回 CreateProcess。
    """
    exe = app.get("exe_path") or ""
    if not (exe and os.path.isfile(exe)):
        exe = find_launch_exe(app)
    if not exe or not os.path.isfile(exe):
        return False, "找不到可启动的 exe，请在详情里手动指定程序路径", ""

    pname = os.path.basename(exe)
    cwd = os.path.dirname(exe)
    before = set(find_pids(pname))
    env = child_env()
    _llog(f"launch exe={exe} pids_before={sorted(before)}")
    _llog(f"  PATH={env.get('PATH','')[:220]}")

    # 1) 干净环境 CreateProcess（可控、能校验）
    try:
        flags = 0x00000008 if os.name == "nt" else 0   # DETACHED_PROCESS
        proc = subprocess.Popen([exe], cwd=cwd, close_fds=True,
                                creationflags=flags, env=env)
        _llog(f"  Popen pid={proc.pid}")
    except Exception as e:
        _llog(f"  Popen failed: {type(e).__name__}: {e}")

    time.sleep(1.2)
    after = find_pids(pname)
    new = [p for p in after if p not in before]
    _llog(f"  pids_after={after} new={new}")
    if new:
        return True, f"已启动 (PID {new[0]})", exe
    if after:
        return True, "已在运行", exe

    # 2) 退回 ShellExecute（同双击）
    rc = shell_execute(exe)
    time.sleep(1.2)
    after = find_pids(pname)
    new = [p for p in after if p not in before]
    _llog(f"  after ShellExecute({rc}) pids={after} new={new}")
    if new:
        return True, f"已启动 (PID {new[0]})", exe
    if after:
        return True, "已在运行", exe
    return False, f"没有检测到 {pname} 进程（可能被安全软件拦截，或程序需要管理员权限）", exe


# ---------- 删除本地文件（走回收站） ----------
class _SHFILEOPSTRUCTW(ctypes.Structure):
    _fields_ = [
        ("hwnd", ctypes.c_void_p),
        ("wFunc", ctypes.wintypes.UINT),
        ("pFrom", ctypes.wintypes.LPCWSTR),
        ("pTo", ctypes.wintypes.LPCWSTR),
        ("fFlags", ctypes.wintypes.WORD),
        ("fAnyOperationsAborted", ctypes.wintypes.BOOL),
        ("hNameMappings", ctypes.c_void_p),
        ("lpszProgressTitle", ctypes.wintypes.LPCWSTR),
    ]


def recycle_path(path):
    """把目录移到回收站（可恢复），返回 (ok, code)。"""
    try:
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)
        shell32.SHFileOperationW.argtypes = [ctypes.POINTER(_SHFILEOPSTRUCTW)]
        shell32.SHFileOperationW.restype = ctypes.c_int
        # FO_DELETE=3 / FOF_ALLOWUNDO=0x40 / FOF_NOCONFIRMATION=0x10 / FOF_SILENT=0x04 / FOF_NOERRORUI=0x400
        op = _SHFILEOPSTRUCTW()
        op.wFunc = 3
        op.pFrom = os.path.abspath(path) + "\0\0"
        op.fFlags = 0x40 | 0x10 | 0x04 | 0x400
        rc = shell32.SHFileOperationW(ctypes.byref(op))
        return (rc == 0 and not op.fAnyOperationsAborted), rc
    except Exception as e:
        print(f"[warn] recycle {path}: {e}")
        return False, -1


_PROTECTED = (
    r"c:\windows", r"c:\program files", r"c:\program files (x86)", r"c:\users",
    r"c:\programdata",
)


def safe_to_delete(p):
    """删前护栏：拒绝驱动器根、系统目录、个人目录根、UpdateHub 自己。"""
    if not p:
        return False, "没有本地路径"
    ap = os.path.abspath(p)
    if not os.path.isdir(ap):
        return False, "目录不存在（可能已手动删除）"
    low = ap.lower().rstrip("\\")
    drive, rest = os.path.splitdrive(low)
    if len([x for x in rest.split(os.sep) if x]) < 2:
        return False, "拒绝删除驱动器根目录或一级目录"
    if low in _PROTECTED:
        return False, "这是系统关键目录，拒绝删除"
    for base in (os.path.expandvars(r"%USERPROFILE%"),
                 os.path.expandvars(r"%USERPROFILE%\Desktop"),
                 os.path.expandvars(r"%USERPROFILE%\Documents"),
                 os.path.expandvars(r"%USERPROFILE%\Downloads")):
        if base and low == os.path.abspath(base).lower().rstrip("\\"):
            return False, "这是受保护的目录（个人目录），拒绝删除"
    # 保护 UpdateHub 自身：它自己、它所在目录、它的任何上级目录、以及任何含 UpdateHub.exe 的目录
    own = {os.path.abspath(str(BASE)).lower().rstrip("\\"),
           os.path.abspath(os.path.dirname(sys.executable)).lower().rstrip("\\")}
    for o in own:
        if low == o or o.startswith(low + os.sep):
            return False, "这是 UpdateHub 自身所在目录（或其上级），拒绝删除"
    try:
        if os.path.isfile(os.path.join(p, "UpdateHub.exe")):
            return False, "这个目录里有 UpdateHub 程序本身，拒绝删除"
    except Exception:
        pass
    return True, ""


def refresh_versions(apps):
    """刷新本地版本并重算状态（内部用；界面已并入一键检查）。

    关键点：exe_path 只写 find_launch_exe 找到的 GUI 主程序，
    不能写 find_main_exe —— 那可能选中 xxx-cli.exe，导致后续"启动"启到命令行工具。
    """
    refresh_local_versions(apps)
    for a in apps:
        if a.get("latest_version"):
            a["status"] = decide_status(a)
    save_apps(apps)
    try:
        extract_all_icons(apps)
    except Exception as e:
        print(f"[warn] extract icons: {e}")
    return apps


def refresh_local_versions(apps):
    """就地刷新 local_version / exe_path，返回变动数量。

    读 GUI 主程序的版本；找不到 GUI 主程序时退回任意 exe 读版本，但不写 exe_path。
    local_path 失效（目录被删/安装器换了位置）时，再到常见安装目录里认一次。
    """
    changed = 0
    cfg = None
    for a in apps:
        lp = (a.get("local_path") or "").strip()
        gui = find_launch_exe(a) if (lp and os.path.isdir(lp)) else ""
        exe = gui or (find_main_exe(a) if (lp and os.path.isdir(lp)) else "")
        if not exe:
            # 记录里的目录不对（或安装器装到别处了）：按软件名去常见位置找
            if cfg is None:
                cfg = load_config()
            found, v2 = search_installed_exe(a, cfg)
            if found:
                a["local_path"] = os.path.dirname(found)
                a["exe_path"] = found
                if v2 and v2 != (a.get("local_version") or ""):
                    a["local_version"] = v2
                    a["version_source"] = "exe"
                    changed += 1
            continue
        if gui:
            a["exe_path"] = gui
        v = read_exe_version(exe)
        if v and v != (a.get("local_version") or ""):
            a["local_version"] = v
            a["version_source"] = "exe"
            changed += 1
        # 磁盘上这个还是旧的，但"看起来有更新"→ 可能安装器把新版装到别处了
        # （NSIS/Inno 常自己选 %LOCALAPPDATA%\Programs\xxx），去常见目录再认一次
        tag = a.get("latest_tag") or a.get("latest_version") or ""
        if tag and is_newer(tag, a.get("local_version") or "") is True:
            if cfg is None:
                cfg = load_config()
            alt, av = search_installed_exe(a, cfg)
            if alt and parse_version(av or "") and parse_version(av) > (parse_version(a.get("local_version") or "") or ()):
                a["local_path"] = os.path.dirname(alt)
                a["exe_path"] = alt
                a["local_version"] = av
                a["version_source"] = "exe"
                changed += 1
    return changed


# ---------- 图标提取（ctypes + 手写 PNG，零依赖） ----------
ICON_DIR = DATA / "icons"


class _ICONINFO(ctypes.Structure):
    _fields_ = [
        ("fIcon", ctypes.wintypes.BOOL),
        ("xHotspot", ctypes.wintypes.DWORD),
        ("yHotspot", ctypes.wintypes.DWORD),
        ("hbmMask", ctypes.c_void_p),
        ("hbmColor", ctypes.c_void_p),
    ]


class _BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [
        ("biSize", ctypes.wintypes.DWORD), ("biWidth", ctypes.wintypes.LONG),
        ("biHeight", ctypes.wintypes.LONG), ("biPlanes", ctypes.wintypes.WORD),
        ("biBitCount", ctypes.wintypes.WORD), ("biCompression", ctypes.wintypes.DWORD),
        ("biSizeImage", ctypes.wintypes.DWORD), ("biXPelsPerMeter", ctypes.wintypes.LONG),
        ("biYPelsPerMeter", ctypes.wintypes.LONG), ("biClrUsed", ctypes.wintypes.DWORD),
        ("biClrImportant", ctypes.wintypes.DWORD),
    ]


class _BITMAPINFO(ctypes.Structure):
    _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", ctypes.wintypes.DWORD * 3)]


def _write_png(path, w, h, rows):
    import zlib, struct
    raw = b"".join(b"\x00" + r for r in rows)

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    data = b"\x89PNG\r\n\x1a\n"
    data += chunk(b"IHDR", struct.pack(">IIBBBBB", w, h, 8, 6, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress(raw, 9))
    data += chunk(b"IEND", b"")
    with open(path, "wb") as f:
        f.write(data)


def extract_icon_png(exe_path, out_path, size=64):
    """从 exe 提取图标存为 PNG。成功返回 True。

    注意：必须在 64 位下显式声明 argtypes/restype，否则 HDC/HBITMAP 句柄
    会被截成 32 位，导致 DrawIconEx 写入非法地址（access violation）。
    """
    try:
        from ctypes import wintypes
        user32 = ctypes.WinDLL("user32", use_last_error=True)
        gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
        shell32 = ctypes.WinDLL("shell32", use_last_error=True)

        shell32.ExtractIconExW.argtypes = [
            wintypes.LPCWSTR, ctypes.c_int,
            ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(ctypes.c_void_p),
            wintypes.UINT]
        shell32.ExtractIconExW.restype = wintypes.UINT

        user32.GetIconInfo.argtypes = [ctypes.c_void_p, ctypes.POINTER(_ICONINFO)]
        user32.GetIconInfo.restype = wintypes.BOOL
        user32.DrawIconEx.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_int, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_int, wintypes.UINT, ctypes.c_void_p, wintypes.UINT]
        user32.DrawIconEx.restype = wintypes.BOOL
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        user32.DestroyIcon.restype = wintypes.BOOL

        gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
        gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
        gdi32.CreateDIBSection.argtypes = [
            ctypes.c_void_p, ctypes.POINTER(_BITMAPINFO), wintypes.UINT,
            ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p, wintypes.DWORD]
        gdi32.CreateDIBSection.restype = ctypes.c_void_p
        gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        gdi32.SelectObject.restype = ctypes.c_void_p
        gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
        gdi32.DeleteObject.restype = wintypes.BOOL
        gdi32.DeleteDC.argtypes = [ctypes.c_void_p]
        gdi32.DeleteDC.restype = wintypes.BOOL

        large = ctypes.c_void_p()
        small = ctypes.c_void_p()
        n = shell32.ExtractIconExW(ctypes.c_wchar_p(exe_path), 0,
                                   ctypes.byref(large), ctypes.byref(small), 1)
        if n <= 0:
            return False
        hicon = large.value or small.value
        if not hicon:
            return False

        info = _ICONINFO()
        if not user32.GetIconInfo(ctypes.c_void_p(hicon), ctypes.byref(info)):
            if large.value: user32.DestroyIcon(ctypes.c_void_p(large.value))
            if small.value: user32.DestroyIcon(ctypes.c_void_p(small.value))
            return False

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = size
        bmi.bmiHeader.biHeight = -size          # 负数：自上而下
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0

        ppv = ctypes.c_void_p()
        hdc = gdi32.CreateCompatibleDC(None)
        hbm = gdi32.CreateDIBSection(hdc, ctypes.byref(bmi), 0,
                                     ctypes.byref(ppv), None, 0)
        old = None
        if hdc and hbm and ppv.value:
            old = gdi32.SelectObject(hdc, hbm)
            ctypes.memset(ppv, 0, size * size * 4)
            # DI_NORMAL = 0x0003，正确做 alpha 混合
            user32.DrawIconEx(hdc, 0, 0, ctypes.c_void_p(hicon), size, size, 0, None, 0x0003)
            gdi32.SelectObject(hdc, old)

        if info.hbmColor: gdi32.DeleteObject(ctypes.c_void_p(info.hbmColor))
        if info.hbmMask: gdi32.DeleteObject(ctypes.c_void_p(info.hbmMask))
        if large.value: user32.DestroyIcon(ctypes.c_void_p(large.value))
        if small.value: user32.DestroyIcon(ctypes.c_void_p(small.value))

        if not ppv.value:
            if hbm: gdi32.DeleteObject(hbm)
            if hdc: gdi32.DeleteDC(hdc)
            return False

        data = ctypes.string_at(ppv.value, size * size * 4)
        gdi32.DeleteObject(hbm)
        gdi32.DeleteDC(hdc)

        # BGRA -> RGBA
        has_alpha = any(data[i] != 0 for i in range(3, len(data), 4))
        rows = []
        for y in range(size):
            row = bytearray()
            for x in range(size):
                o = (y * size + x) * 4
                b, g, r, a = data[o], data[o + 1], data[o + 2], data[o + 3]
                if not has_alpha:
                    # 无 alpha 通道的老图标：全透明像素直接丢弃，其余不透明
                    a = 0 if (r == 0 and g == 0 and b == 0) else 255
                row += bytes((r, g, b, a))
            rows.append(bytes(row))
        _write_png(out_path, size, size, rows)
        return True
    except Exception as e:
        print(f"[warn] extract icon {exe_path}: {e}")
        return False


def icon_file(aid):
    """返回该软件当前的图标文件（任意扩展名），没有则 None。"""
    if not aid:
        return None
    try:
        for p in sorted(ICON_DIR.glob(f"{aid}.*")):
            if p.suffix.lower() in (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg"):
                return p
    except Exception:
        pass
    return None


def clear_icons(aid):
    try:
        for p in ICON_DIR.glob(f"{aid}.*"):
            p.unlink(missing_ok=True)
    except Exception:
        pass


ICON_MIME = {
    ".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
    ".webp": "image/webp", ".gif": "image/gif", ".svg": "image/svg+xml",
}


def image_ext(data):
    """按文件头判断图片格式，返回扩展名。不是图片返回空。"""
    if not data:
        return ""
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        return ".png"
    if data.startswith(b"\xff\xd8\xff"):
        return ".jpg"
    if data[:6] in (b"GIF87a", b"GIF89a"):
        return ".gif"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return ".webp"
    head = data[:400].lstrip()
    if head.startswith(b"<svg") or (head.startswith(b"<?xml") and b"<svg" in data[:2000]):
        return ".svg"
    return ""


def image_size(data, ext):
    """不依赖 Pillow 读图片宽高（PNG/JPEG/GIF/SVG）。失败返回 (0,0)。"""
    try:
        if ext == ".png" and len(data) >= 24:
            return (int.from_bytes(data[16:20], "big"), int.from_bytes(data[20:24], "big"))
        if ext == ".gif" and len(data) >= 10:
            return (int.from_bytes(data[6:8], "little"), int.from_bytes(data[8:10], "little"))
        if ext == ".jpg":
            i = 2
            while i < len(data) - 9:
                if data[i] != 0xFF:
                    i += 1; continue
                marker = data[i + 1]
                if marker in (0xC0, 0xC1, 0xC2, 0xC3, 0xC5, 0xC6, 0xC7,
                              0xC9, 0xCA, 0xCB, 0xCD, 0xCE, 0xCF):
                    h = int.from_bytes(data[i + 5:i + 7], "big")
                    w = int.from_bytes(data[i + 7:i + 9], "big")
                    return (w, h)
                if marker in (0xD8, 0xD9) or 0xD0 <= marker <= 0xD7:
                    i += 2; continue
                seg = int.from_bytes(data[i + 2:i + 4], "big")
                i += 2 + seg
            return (0, 0)
        if ext == ".svg":
            txt = data[:3000].decode("utf-8", "ignore")
            m = re.search(r'viewBox\s*=\s*["\']\s*[-\d.]+[\s,]+[-\d.]+[\s,]+([\d.]+)[\s,]+([\d.]+)', txt, re.I)
            if m:
                return (int(float(m.group(1))), int(float(m.group(2))))
            w = re.search(r'\bwidth\s*=\s*["\']([\d.]+)', txt, re.I)
            h = re.search(r'\bheight\s*=\s*["\']([\d.]+)', txt, re.I)
            if w and h:
                return (int(float(w.group(1))), int(float(h.group(1))))
    except Exception:
        pass
    return (0, 0)


def extract_all_icons(apps, force=False):
    """兜底图标：从本地 exe 提取。已有图标（含 README 图）不覆盖。"""
    ICON_DIR.mkdir(exist_ok=True)
    done = 0
    for a in apps:
        aid = a.get("id")
        if not aid:
            continue
        if a.get("icon_custom"):
            a["has_icon"] = True      # 用户自定义图标，不覆盖
            done += 1
            continue
        cur = icon_file(aid)
        if cur and not force:
            a["has_icon"] = True
            continue
        exe = a.get("exe_path") or find_launch_exe(a)
        if exe and os.path.isfile(exe):
            a["exe_path"] = exe
        if exe and os.path.isfile(exe) and extract_icon_png(exe, str(ICON_DIR / f"{aid}.png")):
            a["has_icon"] = True
            a["icon_source"] = "exe"
            done += 1
        else:
            a["has_icon"] = bool(cur)
    save_apps(apps)
    print(f"[icons] exe fallback {done}/{len(apps)}")
    return done


# ---------- 图标：优先从仓库 README 取 ----------
# README 里大量是徽章/统计图，直接把第一个 img 当图标会拿到 shields.io 的小方块，
# 所以先按关键词排除，再用长宽比判断"像不像 logo"。
_ICON_BAD_WORDS = (
    "badge", "shields.io", "badgen", "travis", "circleci", "codecov", "coveralls",
    "snyk", "deepsource", "appveyor", "workflow", "actions/", "star-history",
    "contributors", "profile-counter", "visitor", "hits.", "opencollective",
    "readthedocs", "discord", "twitter", "x.com", "telegram", "weibo", "zhihu",
    "screenshot", "screenshots", "demo.gif", "preview.", "banner", "cover.",
    "logo-wide", "hero",
)


def readme_images(repo, config, timeout=25):
    """取 README 里的图片 URL 列表（已按"像不像 logo"排好序）。

    GitHub 的 html 媒体类型不会把相对路径改成绝对地址，
    所以 ./src/icons/icon.png 这种要自己拼到 raw.githubusercontent.com/<repo>/HEAD/ 下。
    """
    try:
        html = gh_text(f"https://api.github.com/repos/{repo}/readme", config,
                       accept="application/vnd.github.html+json", timeout=timeout)
    except Exception as e:
        print(f"[icon] readme {repo}: {e}")
        return []
    import posixpath
    raw_base = f"https://raw.githubusercontent.com/{repo}/HEAD/"
    urls, seen = [], set()
    for m in re.finditer(r"<img\b[^>]*>", html or "", re.I):
        tag = m.group(0)
        src = re.search(r'\bsrc\s*=\s*["\']([^"\']+)["\']', tag, re.I)
        if not src:
            continue
        u = src.group(1).replace("&amp;", "&").strip()
        if u.startswith("//"):
            u = "https:" + u
        if not u.lower().startswith(("http://", "https://")):
            if u.startswith("data:"):
                continue
            path = u.split("?")[0].split("#")[0].lstrip("/")
            if path.startswith("./"):
                path = path[2:]
            path = posixpath.normpath(path)
            if not path or path.startswith(".."):
                continue
            u = raw_base + path
        low = u.lower()
        if any(k in low for k in _ICON_BAD_WORDS):
            continue
        if not any(low.split("?")[0].endswith(ext) for ext in
                   (".png", ".jpg", ".jpeg", ".webp", ".gif", ".svg")):
            continue
        # github blob 链接换成 raw，才能直接下到图片
        u = re.sub(r"^https://github\.com/([^/]+)/([^/]+)/blob/", r"https://raw.githubusercontent.com/\1/\2/", u)
        if u in seen:
            continue
        seen.add(u)
        urls.append(u)
        if len(urls) >= 8:
            break
    return urls


def fetch_image(url, config, timeout=20, limit=3 * 1024 * 1024):
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "UpdateHub/0.6",
                                                  "Accept": "image/*,*/*"})
        with make_opener(config.get("proxy", "")).open(req, timeout=timeout) as resp:
            data = resp.read(limit + 1)
        if len(data) > limit:
            return None
        return data
    except Exception as e:
        print(f"[icon] download {url[:70]}: {e}")
        return None


def looks_like_logo(data, relaxed=False):
    """长宽比接近正方 + 边长 >= 40px，才当作 logo。过滤横幅和截图。

    relaxed=True 放宽比例，用于"方形图一个都找不到"时的兜底。
    """
    ext = image_ext(data)
    if not ext:
        return None
    w, h = image_size(data, ext)
    if not w or not h:
        # 尺寸读不出来（少见），纯 SVG 才收
        return (ext, 0, 0) if ext == ".svg" else None
    if w < 40 or h < 40:
        return None
    ratio = w / h
    lo, hi = (0.55, 1.9) if relaxed else (0.72, 1.42)
    if ratio < lo or ratio > hi:
        return None
    return (ext, w, h)


def fetch_icon_from_readme(app, config):
    """从仓库 README 抓一张图当图标，成功返回 True。

    先把候选图全下下来，方形图优先；一个方形图都没有才用宽图，
    避免 README 顶部的横幅大图被当成图标。
    """
    repo = (app.get("owner_repo") or "").strip()
    if "/" not in repo:
        return False
    strict_hits, loose_hits = [], []
    for url in readme_images(repo, config):
        data = fetch_image(url, config)
        if not data:
            continue
        info = looks_like_logo(data)
        if info:
            strict_hits.append((info, data, url))
            continue
        info2 = looks_like_logo(data, relaxed=True)
        if info2:
            loose_hits.append((info2, data, url))
    cands = strict_hits or loose_hits
    if not cands:
        return False
    (ext, w, h), data, url = cands[0]
    ICON_DIR.mkdir(exist_ok=True)
    clear_icons(app["id"])
    (ICON_DIR / f"{app['id']}{ext}").write_bytes(data)
    app["has_icon"] = True
    app["icon_source"] = "readme"
    print(f"[icon] readme hit {app['id']} {w}x{h}{ext} {url[:60]}")
    return True


def ensure_icons(apps, prefer_readme=True, force=False):
    """确保每个软件都有图标：README 优先，失败退回 exe 提取。

    只在"需要取图"时才打 GitHub：缺图标，或旧清单（没有 icon_source）且配了 Token。
    匿名额度只有 60 次/小时，不能每个软件每次启动都去抓一轮。
    """
    cfg = load_config()
    has_token = bool(cfg.get("token"))
    ICON_DIR.mkdir(exist_ok=True)
    for a in apps:
        aid = a.get("id")
        if not aid:
            continue
        if a.get("icon_custom"):
            a["has_icon"] = True
            continue
        cur = icon_file(aid)
        legacy = bool(cur) and not a.get("icon_source")
        want_readme = bool(a.get("owner_repo")) and prefer_readme and (
            force or not cur or (legacy and has_token and not a.get("icon_tried")))
        if want_readme and fetch_icon_from_readme(a, cfg):
            time.sleep(0.2)
            continue
        if want_readme:
            a["icon_tried"] = True
            time.sleep(0.2)
        if cur:
            a["has_icon"] = True
            if not a.get("icon_source"):
                a["icon_source"] = "exe"      # 来源未知的老图标，按 exe 记，避免反复尝试
            continue
        exe = a.get("exe_path") or find_launch_exe(a)
        if exe and os.path.isfile(exe):
            a["exe_path"] = exe
            if extract_icon_png(exe, str(ICON_DIR / f"{aid}.png")):
                a["has_icon"] = True
                a["icon_source"] = "exe"
                continue
        a["has_icon"] = False
    save_apps(apps)
    return sum(1 for a in apps if a.get("has_icon"))


# ---------- GitHub ----------
def make_opener(proxy):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    handler = urllib.request.ProxyHandler({"http": proxy, "https": proxy}) if proxy \
        else urllib.request.ProxyHandler({})
    return urllib.request.build_opener(handler, urllib.request.HTTPSHandler(context=ctx))


def gh_get(url, config, timeout=20):
    headers = {
        "User-Agent": "UpdateHub/0.3",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }
    if config.get("token"):
        headers["Authorization"] = f"Bearer {config['token']}"
    req = urllib.request.Request(url, headers=headers)
    with make_opener(config.get("proxy", "")).open(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def gh_text(url, config, accept="application/vnd.github.html+json", timeout=25):
    headers = {"User-Agent": "UpdateHub/0.6", "Accept": accept,
               "X-GitHub-Api-Version": "2022-11-28"}
    if config.get("token"):
        headers["Authorization"] = f"Bearer {config['token']}"
    req = urllib.request.Request(url, headers=headers)
    with make_opener(config.get("proxy", "")).open(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def parse_repo(text):
    """从 GitHub URL / owner/repo 中提取 owner/repo。"""
    if not text: return ""
    s = str(text).strip()
    if "github.com/" in s:
        s = s.split("github.com/", 1)[1]
        parts = s.strip("/").split("/")
        if len(parts) >= 2:
            return f"{parts[0]}/{parts[1].replace('.git','')}"
    if re.fullmatch(r"[\w.-]+/[\w.-]+", s):
        return s
    return ""


# 明显不是 Windows 平台的资产关键词（详情页默认不显示这些）
_OTHER_PLATFORM = (
    "macos", "mac-os", "darwin", "osx", "apple", "linux", "ubuntu", "fedora",
    "android", "freebsd", "dmg", ".pkg", ".deb", ".rpm", "appimage", ".apk",
    "arm64", "aarch64", "armv7", "universal2",
)


# 不是给人装的附件：校验和、签名、调试符号
_NOT_FOR_DEVICE = (
    "sha256sums", "checksums", "sha512sums", ".sha256", ".md5", ".asc", ".sig",
    ".zsync", "symbols", ".pdb", "signing-key",
    ".yml", ".blockmap", "sourcemap",      # electron-builder 的元数据/源码映射
)


def asset_matches_device(name):
    """资产名是否可能是本机（Windows x64）能装的。

    没有平台标记的文件（photo-craft-1.2.zip 这种）算匹配 —— 宁多勿少，
    只把明确的 mac/linux/arm 以及校验和/签名/符号包剔出去。
    """
    n = (name or "").lower()
    if not n:
        return False
    for k in _OTHER_PLATFORM:
        if k in n:
            return False
    for k in _NOT_FOR_DEVICE:
        if k in n:
            return False
    # 单独的 mac 标记要按词边界判断：Orca-1.4.304-mac.zip 这种不在 _OTHER_PLATFORM 里
    if re.search(r"(^|[^a-z0-9])mac([^a-z0-9]|$)", n):
        return False
    if re.search(r"(^|[^a-z0-9])(win|windows)([^a-z0-9]|$)", n):
        return True
    # 单独的 arm 标记要按词边界判断，否则 "charmap" 会被误杀
    if re.search(r"(^|[^a-z0-9])arm(64|v7|v8)?([^a-z0-9]|$)", n):
        return False
    return True


def pick_asset(assets, prefer="auto"):
    """挑 Windows 资产。优先便携 zip（下来解压即用），无 zip 才回退安装包。

    打分分两层：先看包形态（form），再看平台/架构契合度（plat）。
    这样即使 exe 带 x64 标记，也会让位给不带标记的 zip。
    """
    if not assets:
        return None

    def form_score(n):
        if "source" in n or n.endswith(".tar.gz") or n.endswith(".tar.xz"):
            return -10
        if any(k in n for k in ("sha256", "checksums", "sha512", ".sig", ".asc", ".md5")):
            return -20
        if n.endswith(".zip"):
            return 10                                   # 便携包，最高优先
        if n.endswith(".7z") or n.endswith(".rar"):
            return 8
        if n.endswith(".exe"):
            # setup / installer / 中文安装包 之类是安装器，降级
            if any(k in n for k in ("setup", "install", "安装", "_x86_", "web-setup", "webinstall")):
                return 2
            return 4                                    # 免安装单文件 exe
        if n.endswith(".msi"):
            return 1
        return 0

    def plat_score(n):
        s = 0
        if "win" in n or "windows" in n: s += 10
        if "x64" in n or "amd64" in n or "64bit" in n or "x86_64" in n: s += 8
        if "arm64" in n or "aarch64" in n: s -= 4
        if re.search(r"(^|[^a-z0-9])x86([^0-9_]|$)", n) and "x64" not in n: s -= 6
        if "portable" in n or "免安装" in n: s += 5
        if "debug" in n or "symbol" in n: s -= 12
        return s

    def score(a):
        n = (a.get("name") or "").lower()
        # 明确非 Windows 的直接沉底，避免下回一个 mac/linux 包
        pen = 0 if a.get("match", asset_matches_device(n)) else -40
        return (pen, form_score(n), plat_score(n), a.get("downloads") or 0)

    ranked = sorted(assets, key=score, reverse=True)
    if not ranked:
        return None
    top = ranked[0]
    if score(top)[1] <= 0:
        return None
    return top


def get_release(repo, config):
    data = gh_get(f"https://api.github.com/repos/{repo}/releases/latest", config)
    assets = []
    for a in (data.get("assets") or []):
        name = a.get("name") or ""
        assets.append({
            "name": name, "size": a.get("size"),
            "url": a.get("browser_download_url"), "downloads": a.get("download_count"),
            "match": asset_matches_device(name),
        })
    return {
        "tag": data.get("tag_name") or "",
        "name": data.get("name") or "",
        "url": data.get("html_url") or "",
        "published_at": data.get("published_at") or "",
        "assets": assets,
    }


def check_one(app, config, timeout=20):
    result = dict(app)
    result["last_check"] = time.strftime("%Y-%m-%d %H:%M:%S")
    repo = (app.get("owner_repo") or "").strip().strip("/")
    if not repo or "/" not in repo:
        result.update(status="no_repo", error="未绑定仓库", latest_version=None)
        return result
    try:
        rel = get_release(repo, config)
        tag = rel["tag"]
        result.update(
            latest_tag=tag, latest_version=tag, release_url=rel["url"],
            release_name=rel["name"], published_at=rel["published_at"],
            assets=rel["assets"], error="",
        )
        result["status"] = decide_status(result)
    except urllib.error.HTTPError as e:
        if e.code == 404: msg = "仓库无 Release 或地址错误"
        elif e.code in (403, 429):
            reset = e.headers.get("X-RateLimit-Reset")
            if reset:
                try:
                    import datetime
                    dt = datetime.datetime.fromtimestamp(int(reset))
                    msg = f"API 限流，{dt.strftime('%H:%M:%S')} 恢复（或配置 Token）"
                except Exception: msg = "API 限流（配置 Token）"
            else: msg = "API 限流（配置 Token）"
        else: msg = f"HTTP {e.code}"
        result.update(status="error", error=msg, latest_version=None)
    except Exception as e:
        result.update(status="error", error=str(e)[:200], latest_version=None)
    return result


def check_many(apps, config, only_ids=None):
    targets = [a for a in apps if not only_ids or a.get("id") in only_ids]
    if not targets: return apps, {"checked": 0}
    # 先刷新本地 exe 版本：手动升级过的软件必须按磁盘上的真实版本比较，
    # 否则会一直报"有更新"（v0.3 bug）。
    refreshed = refresh_local_versions(apps)
    # 先查剩余额度，避免限流时发出一堆注定失败的请求
    if not config.get("token"):
        try:
            rl = gh_get("https://api.github.com/rate_limit", config, timeout=10)
            core = rl.get("resources", {}).get("core", {})
            remain = int(core.get("remaining", 60))
            if remain <= 0:
                import datetime
                reset = core.get("reset", 0)
                dt = datetime.datetime.fromtimestamp(reset) if reset else None
                msg = f"GitHub API 额度用尽，{dt.strftime('%H:%M:%S')} 恢复" if dt else "GitHub API 额度用尽"
                print(f"[rate-limit] {msg}")
                set_rate_limit(True, dt.strftime("%Y-%m-%d %H:%M") if dt else "", 0)
                out = []
                for a in apps:
                    if a.get("id") in {t["id"] for t in targets}:
                        a = dict(a); a.update(status="error", error=msg, last_check=time.strftime("%Y-%m-%d %H:%M:%S"))
                    out.append(a)
                save_apps(out)
                return out, {"checked": 0, "rate_limited": True, "message": msg,
                             "refreshed": refreshed}
            set_rate_limit(False, "", remain)
            if remain < len(targets):
                print(f"[rate-limit] only {remain} requests left for {len(targets)} targets")
        except Exception as e:
            print(f"[rate-limit] precheck failed: {e}")
    else:
        set_rate_limit(False, "", None)
    workers = max(1, min(8, int(config.get("concurrency", 4))))
    updated = {}
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(check_one, a, config): a["id"] for a in targets}
        for fut in as_completed(futures):
            aid = futures[fut]
            try: updated[aid] = fut.result()
            except Exception as e: updated[aid] = {"id": aid, "status": "error", "error": str(e)[:200]}
    out = [updated.get(a["id"], a) for a in apps]
    if any("rate limit" in (r.get("error") or "").lower() for r in updated.values()):
        set_rate_limit(True)
    save_apps(out)
    st = load_state(); st["last_check"] = time.strftime("%Y-%m-%d %H:%M:%S"); save_state(st)
    return out, {"checked": len(targets), "refreshed": refreshed}


# ---------- 下载：内置 / IDM ----------
def get_reg(name, default=None):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH) as k:
            v, _ = winreg.QueryValueEx(k, name)
            return v
    except Exception:
        return default


def set_reg(name, value):
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, REG_PATH, 0, winreg.KEY_SET_VALUE) as k:
            winreg.SetValueEx(name, 0, winreg.REG_DWORD, value)
    except Exception as e:
        print(f"[warn] set reg: {e}")


def _task_patch(task_id, **kw):
    """就地更新一条任务并落盘（进度类字段靠它推给前端）。整段加锁，避免并发覆盖。"""
    if not task_id:
        return
    try:
        def _apply(tasks):
            for t in tasks:
                if t.get("id") == task_id:
                    t.update(kw)
                    return
        _tasks_tx(_apply)
    except Exception as e:
        print(f"[warn] task patch: {e}")


def human_size(n):
    try:
        n = float(n or 0)
    except Exception:
        return ""
    if n < 1024:
        return f"{int(n)} B"
    for unit in ("KB", "MB", "GB"):
        n /= 1024.0
        if n < 1024 or unit == "GB":
            return f"{n:.1f} {unit}"
    return f"{n:.1f} GB"


def idm_download(url, dest_dir, filename):
    """走 IDM 后台下载。临时关闭开始下载弹窗，完成后恢复。

    并发投递多条时注册表开关会互相打架（一条恢复成 1，后面那条就弹窗卡住），
    所以整段串行。
    """
    if not os.path.isfile(IDM):
        return False, "IDM 未安装"
    os.makedirs(dest_dir, exist_ok=True)
    with _idm_lock:
        return _idm_add(url, dest_dir, filename)


def _idm_add(url, dest_dir, filename):
    old = get_reg("StartDlgShowing", None)
    if old is not None and int(old) != 0:
        set_reg("StartDlgShowing", 0)
    try:
        # 用 subprocess 直接调用，不经过 shell，参数不会被改写
        subprocess.Popen([IDM, "/n", "/d", url, "/p", dest_dir, "/f", filename],
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, shell=False)
        time.sleep(1.0)
        return True, "已加入 IDM 下载队列"
    except Exception as e:
        return False, str(e)
    finally:
        if old is not None and int(old) != 0:
            set_reg("StartDlgShowing", int(old))


def watch_download(task_id, dest, filename, app_id=None, auto_install=False):
    try:
        _watch_idm(task_id, dest, filename, app_id, auto_install)
    finally:
        task_ctrl_drop(task_id)


def _watch_idm(task_id, dest, filename, app_id=None, auto_install=False):
    """IDM 拿不到进度，只能轮询文件大小是否稳定来判断完成。IDM 模式不支持暂停。"""
    target = os.path.join(dest, filename)
    ctrl = task_ctrl(task_id)
    deadline = time.time() + 30 * 60
    last_size = -1
    stable = 0
    _task_patch(task_id, stage="IDM 下载中", engine="idm")
    while time.time() < deadline and not _scheduler_stop.is_set():
        time.sleep(2)
        if ctrl["cancel"].is_set():
            _task_patch(task_id, status="cancelled", stage="已取消", speed=0)
            return
        try:
            size = os.path.getsize(target) if os.path.isfile(target) else 0
        except Exception:
            size = 0
        if size and size != last_size:
            _task_patch(task_id, size=size, message=human_size(size), stage="IDM 下载中")
        if size > 0 and size == last_size:
            stable += 1
            if stable >= 4:  # 8 秒大小不变视为完成
                _task_patch(task_id, status="done", size=size, stage="下载完成",
                            percent=100, file=target,
                            finished_at=time.strftime("%Y-%m-%d %H:%M:%S"))
                if auto_install:
                    _run_install(target, app_id, task_id)
                return
        else:
            stable = 0
        last_size = size
    _task_patch(task_id, status="timeout", stage="下载超时")


def _run_install(path, app_id, task_id):
    """安装串行执行：解压与重索引都要写 apps.json，并发会互相覆盖丢更新。"""
    with _install_lock:
        do_install(path, app_id, task_id)


def builtin_download(task_id, url, dest_dir, filename, cfg, app_id=None, auto_install=False):
    """内置下载：本程序自己流式下载，边下边报进度。支持暂停 / 继续 / 取消。"""
    final = os.path.join(dest_dir, filename)
    part = final + ".part"
    ctrl = task_ctrl(task_id)
    total = 0
    got = 0
    paused = False
    try:
        os.makedirs(dest_dir, exist_ok=True)
        _task_patch(task_id, stage="连接中", engine="builtin")
        req = urllib.request.Request(url, headers={"User-Agent": "UpdateHub/0.6",
                                                  "Accept": "*/*"})
        with make_opener(cfg.get("proxy", "")).open(req, timeout=60) as resp:
            try:
                total = int(resp.headers.get("Content-Length") or 0)
            except Exception:
                total = 0
            _task_patch(task_id, total=total, stage="下载中",
                        message="0 B" + (f" / {human_size(total)}" if total else ""))
            last_save = 0.0
            win_bytes = 0
            win_t = time.time()
            speed = 0
            with open(part, "wb") as f:
                while True:
                    if _scheduler_stop.is_set():
                        raise RuntimeError("程序正在退出")
                    if ctrl["cancel"].is_set():
                        raise Cancelled()
                    if ctrl["pause"].is_set():
                        if not paused:
                            paused = True
                            _task_patch(task_id, status="paused", stage="已暂停", speed=0)
                        time.sleep(0.25)
                        continue
                    if paused:
                        paused = False
                        _task_patch(task_id, status="downloading", stage="下载中")
                    chunk = resp.read(65536)
                    if not chunk:
                        break
                    f.write(chunk)
                    got += len(chunk)
                    win_bytes += len(chunk)
                    now = time.time()
                    if now - win_t >= 1.0:
                        speed = int(win_bytes / max(1e-6, now - win_t))
                        win_bytes, win_t = 0, now
                    if now - last_save >= 0.5:
                        last_save = now
                        _task_patch(task_id, size=got, speed=speed, stage="下载中",
                                    percent=(round(got * 100.0 / total, 1) if total else None),
                                    message=human_size(got) + (f" / {human_size(total)}" if total else ""))
        if not os.path.isfile(part) or os.path.getsize(part) == 0:
            raise RuntimeError("服务器没有返回数据（可能是 404 或需要登录）")
        os.replace(part, final)
        _task_patch(task_id, status="done", size=os.path.getsize(final), percent=100,
                    speed=0, stage="下载完成", message=human_size(os.path.getsize(final)),
                    file=final, finished_at=time.strftime("%Y-%m-%d %H:%M:%S"))
        if auto_install:
            _run_install(final, app_id, task_id)
    except Cancelled:
        try:
            if os.path.isfile(part):
                os.remove(part)
        except Exception:
            pass
        _task_patch(task_id, status="cancelled", stage="已取消", speed=0)
    except Exception as e:
        try:
            if os.path.isfile(part):
                os.remove(part)
        except Exception:
            pass
        _task_patch(task_id, status="error", stage="下载失败", speed=0, percent=None,
                    error=f"{type(e).__name__}: {e}"[:300])
        print(f"[dl] builtin failed: {e}")
    finally:
        task_ctrl_drop(task_id)


def safe_dirname(name):
    s = re.sub(r'[\\/:*?"<>|]', "_", str(name or "").strip()) or "app"
    return s.strip(". ")


def _zip_extract_flat(zip_path, dest, on_progress=None):
    """解压 zip；只有一个顶层目录时去掉这层，内容直接落到 dest。

    on_progress(done, total) 用于把解压进度报给界面。
    """
    import zipfile
    with zipfile.ZipFile(zip_path) as z:
        infos = [i for i in z.infolist() if not i.is_dir()]
        names = [i.filename for i in infos if i.filename.strip("/")]
        tops = {n.split("/")[0] for n in names}
        single = len(tops) == 1 and all("/" in n for n in names)
        total = len(infos) or 1
        bad = []
        for k, info in enumerate(infos, 1):
            try:
                z.extract(info, dest)
            except Exception as e:
                # 单个文件冲突（同名的目录/占用）不该让整包安装失败
                bad.append(f"{info.filename}: {e}")
            if on_progress and (k % 10 == 0 or k == total):
                on_progress(k, total)
        if single:
            root = tops.pop() + "/"
            inner = os.path.join(dest, root.rstrip("/"))
            if os.path.isdir(inner):
                for item in os.listdir(inner):
                    src = os.path.join(inner, item)
                    tgt = os.path.join(dest, item)
                    if os.path.isdir(tgt):
                        shutil.rmtree(tgt, ignore_errors=True)
                    elif os.path.exists(tgt):
                        os.remove(tgt)
                    shutil.move(src, tgt)
                shutil.rmtree(inner, ignore_errors=True)
        return bad


def install_target(app, cfg=None):
    """安装/解压落地目录：优先软件自己的 local_path，否则 安装目录/软件名。"""
    lp = (app.get("local_path") or "").strip()
    if lp:
        return lp
    return os.path.join(cfg_install_dir(cfg), safe_dirname((app or {}).get("name")))


def _wait_proc(proc, task_id, limit=1800):
    """等安装程序退出，期间持续报告已等待时间。"""
    t0 = time.time()
    while True:
        if proc.poll() is not None:
            return proc.returncode
        if time.time() - t0 > limit:
            return None
        _task_patch(task_id, stage=f"安装程序运行中（已等待 {int(time.time() - t0)} 秒）",
                    install_percent=None)
        time.sleep(2)


def _reindex_after_install(app_id, since_ts=0.0, dest=None):
    """装完之后重新登记 exe / 版本 / 图标 / 状态，返回一行说明写进日志。

    dest 给定时按解压目录找（zip/7z）；否则按"安装器可能落地的目录"找（exe/msi）。
    """
    apps = load_apps()
    app = next((a for a in apps if a.get("id") == app_id), None)
    if app is None:
        return "app not found"
    cfg = load_config()
    if dest:
        app["local_path"] = dest
    exe, v = "", ""
    if not dest:
        exe, v = search_installed_exe(app, cfg, since=since_ts)
    if not exe:
        exe = find_launch_exe(app) or find_main_exe(app)
        v = read_exe_version(exe) if exe else ""
    if exe:
        if not dest:
            app["local_path"] = os.path.dirname(exe)
        app["exe_path"] = exe
        if v:
            app["local_version"] = v
            app["version_source"] = "exe"
        if not app.get("icon_custom") and not icon_file(app_id):
            ICON_DIR.mkdir(exist_ok=True)
            if extract_icon_png(exe, str(ICON_DIR / f"{app_id}.png")):
                app["has_icon"] = True
                app["icon_source"] = "exe"
    if app.get("latest_version") or app.get("latest_tag"):
        app["status"] = decide_status(app)
    save_apps(apps)
    return (f"reindex exe={exe or '-'} ver={v or '-'} "
            f"path={app.get('local_path') or '-'} status={app.get('status') or '-'}")


def do_install(path, app_id, task_id):
    """下载完成后安装：zip/7z 解压到安装位置，exe/msi 走静默安装。全程报进度。"""
    ext = os.path.splitext(path)[1].lower()
    log = []
    t_start = time.time()
    _task_patch(task_id, status="installing", stage="准备安装", install_percent=0)
    try:
        if ext == ".msi":
            cmd = ["msiexec", "/i", path, "/qn", "/norestart"]
            log.append(" ".join(cmd))
            _task_patch(task_id, stage="调用 msiexec 静默安装")
            proc = subprocess.Popen(cmd, shell=False)
            code = _wait_proc(proc, task_id)
            log.append(f"exit={code}")
        elif ext == ".exe":
            # 多数 NSIS/Inno 安装包支持 /S 或 /VERYSILENT
            _task_patch(task_id, stage="调用安装程序（静默）")
            proc = subprocess.Popen([path, "/VERYSILENT", "/NORESTART", "/S"], shell=False)
            log.append(path + " /VERYSILENT /NORESTART /S")
            code = _wait_proc(proc, task_id)
            log.append(f"exit={code}")
        elif ext in (".zip", ".7z", ".rar"):
            cfg = load_config()
            apps = load_apps()
            app = next((a for a in apps if a.get("id") == app_id), None)
            dest = install_target(app or {"name": app_id}, cfg)
            os.makedirs(dest, exist_ok=True)
            _task_patch(task_id, stage="解压中", install_percent=0, install_target=dest)
            if ext == ".zip":
                bad = _zip_extract_flat(path, dest, on_progress=lambda d, t: _task_patch(
                    task_id, stage=f"解压 {d}/{t} 个文件",
                    install_percent=round(d * 100.0 / max(1, t), 1)))
                if bad:
                    log.append(f"跳过 {len(bad)} 个冲突文件（例：{bad[0][:80]}）")
            else:
                exe7z = r"C://Program Files//7-Zip//7z.exe"
                if not os.path.isfile(exe7z):
                    raise RuntimeError("需要 7-Zip 解压 " + ext)
                _task_patch(task_id, stage="7z 解压中", install_percent=None)
                subprocess.run([exe7z, "x", path, f"-o{dest}", "-y"],
                               shell=False, capture_output=True)
            log.append(f"extract -> {dest}")
            _task_patch(task_id, stage="重新索引程序与版本", install_percent=100)
            try:
                log.append(_reindex_after_install(app_id, t_start, dest=dest))
            except Exception as e:
                log.append(f"reindex failed: {e}")
        else:
            raise RuntimeError("不支持的安装包类型：" + ext)
        # exe/msi 是安装器自己决定落地目录的，装完必须再到常见目录里认一次
        if ext in (".exe", ".msi"):
            _task_patch(task_id, stage="重新索引程序与版本", install_percent=100)
            try:
                log.append(_reindex_after_install(app_id, t_start))
            except Exception as e:
                log.append(f"reindex failed: {e}")
        # 安装包清理策略：只装成功才删，失败要留着给人手动重试
        deleted = False
        try:
            if (load_config().get("cleanup_after_install") or "keep") == "delete" \
                    and os.path.isfile(path):
                sz = os.path.getsize(path)
                os.remove(path)
                deleted = True
                log.append(f"已删除安装包 {os.path.basename(path)} ({human_size(sz)})")
                _task_patch(task_id, package_deleted=True)
        except Exception as e:
            log.append(f"删除安装包失败：{e}")
        _task_patch(task_id, status="installed", stage="安装完成" + ("，安装包已删除" if deleted else ""),
                    install_percent=100, install_log=" | ".join(log),
                    installed_at=time.strftime("%Y-%m-%d %H:%M:%S"))
    except Exception as e:
        _task_patch(task_id, status="install_failed", stage="安装失败",
                    install_log=(" | ".join(log) + " || " + str(e))[:800],
                    error=str(e)[:300])
        print(f"[install] failed: {e}")


def queue_download(url, filename, dest_dir, app_id=None, auto_install=False):
    """按设置选下载器：内置下载（默认）或 IDM。IDM 不可用时自动回落内置。"""
    cfg = load_config()
    engine = (cfg.get("downloader") or "builtin").lower()
    if engine == "idm" and not os.path.isfile(IDM):
        print("[dl] IDM 未安装，回落内置下载")
        engine = "builtin"
    task = {
        "id": uuid.uuid4().hex[:10], "url": url, "filename": filename,
        "dest": dest_dir, "app_id": app_id, "status": "downloading",
        "engine": engine, "stage": "排队中", "size": 0, "total": 0,
        "percent": 0, "speed": 0, "message": "",
        "created_at": time.strftime("%Y-%m-%d %H:%M:%S"),
    }
    _tasks_tx(lambda ts: ts.insert(0, task))
    task_ctrl(task["id"])                      # 先建控制位，暂停/取消才不会丢
    do_auto = bool(auto_install and cfg.get("auto_install", False))

    if engine == "idm":
        ok, msg = idm_download(url, dest_dir, filename)
        if ok:
            threading.Thread(target=watch_download,
                             args=(task["id"], dest_dir, filename, app_id, do_auto),
                             daemon=True).start()
            return {"ok": True, "task": task, "message": msg}
        task["engine"] = "builtin"
        _task_patch(task["id"], engine="builtin", stage="IDM 不可用，改用内置下载")
        print(f"[dl] idm failed ({msg}), fallback to builtin")
        threading.Thread(target=builtin_download,
                         args=(task["id"], url, dest_dir, filename, cfg, app_id, do_auto),
                         daemon=True).start()
        return {"ok": True, "task": task, "message": f"IDM 不可用（{msg}），已改用内置下载"}

    threading.Thread(target=builtin_download,
                     args=(task["id"], url, dest_dir, filename, cfg, app_id, do_auto),
                     daemon=True).start()
    return {"ok": True, "task": task, "message": "已开始内置下载"}


def requeue_task(task):
    """按已保存的任务信息重新下载（安装包被删掉后"重新下载"用）。"""
    return queue_download(task.get("url") or "", task.get("filename") or "",
                          task.get("dest") or cfg_download_dir(),
                          task.get("app_id") or "", True)


# ---------- 每日定时检查 ----------
def daily_worker():
    print("[scheduler] daily worker started")
    while not _scheduler_stop.wait(60):
        try:
            cfg = load_config()
            if not cfg.get("daily_enabled", True): continue
            if time.strftime("%H:%M") != cfg.get("daily_time", "09:00"): continue
            today = time.strftime("%Y-%m-%d")
            st = load_state()
            if st.get("last_daily") == today: continue
            st["last_daily"] = today; save_state(st)
            print("[scheduler] running daily check")
            check_many(load_apps(), cfg)
        except Exception as e:
            print(f"[scheduler] error: {e}")


# ---------- HTTP ----------
class Handler(BaseHTTPRequestHandler):
    server_version = "UpdateHub/0.6"

    def log_message(self, fmt, *args):
        print(f"[{self.log_date_time_string()}] {fmt % args}")

    def _send(self, code, body, ctype="application/json; charset=utf-8"):
        if isinstance(body, (dict, list)):
            body = json.dumps(body, ensure_ascii=False).encode("utf-8")
        elif isinstance(body, str):
            body = body.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_body(self):
        n = int(self.headers.get("Content-Length", "0"))
        if not n: return {}
        try: return json.loads(self.rfile.read(n).decode("utf-8"))
        except Exception: return {}

    def do_GET(self):
        path = self.path.split("?")[0]
        if path == "/": self._serve(WEB / "index.html", "text/html; charset=utf-8")
        elif path == "/app.js": self._serve(WEB / "app.js", "application/javascript; charset=utf-8")
        elif path == "/style.css": self._serve(WEB / "style.css", "text/css; charset=utf-8")
        elif path == "/api/apps": self._send(200, {"apps": load_apps(), "state": load_state()})
        elif path == "/api/config":
            c = load_config(); out = dict(c)
            out["token"] = ("****" + c["token"][-4:]) if c.get("token") else ""
            out["token_set"] = bool(c.get("token"))
            self._send(200, out)
        elif path == "/api/tasks": self._send(200, {"tasks": load_tasks()})
        elif path == "/api/groups":
            # 用 load_groups()：保存列表 + 清单里出现过的分组，避免 groups.json 缺失时下拉框是空的
            self._send(200, {"groups": load_groups()})
        elif path == "/api/export": self._send(200, {"apps": load_apps(), "exported_at": time.strftime("%Y-%m-%d %H:%M:%S")})
        elif path == "/api/health": self._send(200, {"ok": True, "version": "0.6.1"})
        elif path == "/api/ping":
            _last_ping[0] = time.time()
            self._send(200, {"ok": True})
        elif path == "/api/rate-limit": self._send(200, get_rate_limit())
        elif path.startswith("/api/icon/"):
            # /api/icon/<id>  —— 不关心扩展名，README 图标可能是 jpg/svg
            aid = os.path.basename(path[len("/api/icon/"):]).split(".")[0]
            f = icon_file(aid)
            if not f or not f.is_file():
                self._send(404, {"error": "no icon"}); return
            self._serve(f, ICON_MIME.get(f.suffix.lower(), "image/png"))
        elif path.startswith("/api/icons/"):
            name = os.path.basename(path[len("/api/icons/"):])
            f = ICON_DIR / name
            if not f.is_file() or f.suffix.lower() not in ICON_MIME:
                self._send(404, {"error": "not found"}); return
            self._serve(f, ICON_MIME.get(f.suffix.lower(), "image/png"))
        else: self._send(404, {"error": "not found"})

    def _serve(self, p, ctype):
        try:
            with open(p, "rb") as f: body = f.read()
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store, must-revalidate")
            self.end_headers(); self.wfile.write(body)
        except Exception as e:
            self._send(404, {"error": str(e)})

    def do_POST(self):
        path = self.path.split("?")[0]
        body = self._read_body()
        cfg = load_config()
        if path == "/api/apps":
            apps = load_apps(); app = dict(body.get("app") or {})
            app.setdefault("id", uuid.uuid4().hex[:10])
            app.setdefault("status", "unknown"); app.setdefault("group", "未分组")
            app.setdefault("tags", []); app.setdefault("local_version", "")
            app.setdefault("owner_repo", ""); app.setdefault("local_path", "")
            apps.append(app); save_apps(apps); self._send(200, {"ok": True, "app": app})
        elif path == "/api/task-pause":
            tid = str(body.get("id") or "")
            t = next((x for x in load_tasks() if x.get("id") == tid), None)
            if not t:
                self._send(404, {"ok": False, "message": "任务不存在"}); return
            if (t.get("engine") or "builtin") == "idm":
                self._send(200, {"ok": False, "message": "IDM 下载不支持暂停，可以删除后用内置下载重下"}); return
            if t.get("status") != "downloading":
                self._send(200, {"ok": False, "message": "当前状态不能暂停"}); return
            task_ctrl(tid)["pause"].set()
            _task_patch(tid, stage="正在暂停")
            self._send(200, {"ok": True, "message": "已暂停"})
        elif path == "/api/task-resume":
            tid = str(body.get("id") or "")
            t = next((x for x in load_tasks() if x.get("id") == tid), None)
            if not t:
                self._send(404, {"ok": False, "message": "任务不存在"}); return
            if (t.get("engine") or "builtin") == "idm":
                self._send(200, {"ok": False, "message": "IDM 下载不支持暂停/继续"}); return
            ctrl = task_ctrl(tid)
            ctrl["pause"].clear()
            if t.get("status") == "paused":
                _task_patch(tid, status="downloading", stage="继续下载")
            self._send(200, {"ok": True, "message": "已继续"})
        elif path == "/api/task-cancel":
            """删除一条任务：下载中就先取消（未完成的 .part 会被清掉），已完成只删记录。"""
            tid = str(body.get("id") or "")
            t = next((x for x in load_tasks() if x.get("id") == tid), None)
            if t and t.get("status") in ("downloading", "paused"):
                task_ctrl(tid)["cancel"].set()

            def _rm(ts):
                ts[:] = [x for x in ts if x.get("id") != tid]
            _tasks_tx(_rm)
            self._send(200, {"ok": True, "message": "已删除记录"})
        elif path == "/api/tasks-clear":
            keep = {"downloading", "installing", "paused"}
            before = len(load_tasks())

            def _clr(ts):
                ts[:] = [x for x in ts if x.get("status") in keep]
            _tasks_tx(_clr)
            left = len(load_tasks())
            self._send(200, {"ok": True, "removed": before - left, "tasks": load_tasks(),
                             "message": f"清空 {before - left} 条，进行中的保留"})
        elif path == "/api/task-install":
            """重新安装：安装包还在就直接再装一次，已被删掉就重新下载。"""
            tid = str(body.get("id") or "")
            t = next((x for x in load_tasks() if x.get("id") == tid), None)
            if not t:
                self._send(404, {"ok": False, "message": "任务不存在"}); return
            if t.get("status") in ("downloading", "installing", "paused"):
                self._send(200, {"ok": False, "message": "这个任务还在进行中"}); return
            f = t.get("file") or os.path.join(t.get("dest") or "", t.get("filename") or "")
            if f and os.path.isfile(f):
                _task_patch(tid, status="installing", stage="重新安装", install_percent=0,
                            package_deleted=False)
                threading.Thread(target=_run_install,
                                 args=(f, t.get("app_id") or "", tid), daemon=True).start()
                self._send(200, {"ok": True, "message": "已开始重新安装"})
            else:
                def _rm(ts):
                    ts[:] = [x for x in ts if x.get("id") != tid]
                _tasks_tx(_rm)
                r = requeue_task(t)
                r["message"] = "安装包已不在，已重新加入下载"
                self._send(200, r)
        elif path == "/api/check":
            apps, stat = check_many(load_apps(), cfg, body.get("ids") or None)
            self._send(200, {"ok": True, "apps": apps, **stat})
        elif path == "/api/config":
            incoming = dict(body.get("config") or {})
            if not incoming.get("token") or str(incoming["token"]).startswith("****"):
                incoming.pop("token", None)
            c = load_config(); c.update(incoming); save_config(c)
            out = dict(c)
            out["token"] = ("****" + c["token"][-4:]) if c.get("token") else ""
            out["token_set"] = bool(c.get("token"))
            self._send(200, {"ok": True, "config": out})
        elif path == "/api/import":
            incoming = body.get("apps") or []; apps = load_apps()
            existing = {a["id"] for a in apps}; added = 0
            for item in incoming:
                item = dict(item)
                if not item.get("id") or item["id"] in existing: item["id"] = uuid.uuid4().hex[:10]
                apps.append(item); added += 1
            save_apps(apps); self._send(200, {"ok": True, "added": added, "apps": apps})
        elif path == "/api/resolve":
            url = str(body.get("url") or "").strip()
            repo = parse_repo(url)
            if not repo:
                self._send(400, {"ok": False, "error": "无法识别 GitHub 地址"}); return
            try:
                rel = get_release(repo, cfg)
                asset = pick_asset(rel["assets"])
                self._send(200, {"ok": True, "repo": repo, "release": rel, "asset": asset})
            except Exception as e:
                self._send(200, {"ok": False, "repo": repo, "error": str(e)[:200]})
        elif path == "/api/download":
            url = str(body.get("url") or "").strip()
            filename = str(body.get("filename") or "").strip()
            dest = str(body.get("dest") or cfg_download_dir(cfg) or "").strip()
            app_id = body.get("app_id") or ""
            auto_install = bool(body.get("auto_install", False))
            if not url or not filename or not dest:
                self._send(400, {"ok": False, "error": "缺少 url/filename/dest"}); return
            r = queue_download(url, filename, dest, app_id, auto_install)
            r["install_dir"] = install_target(
                next((a for a in load_apps() if a.get("id") == app_id), {"name": filename}), cfg)
            self._send(200, r)
        elif path == "/api/download-release":
            """一键：从软件的最新 release 选资产并交给 IDM（存到下载目录）。"""
            app_id = body.get("app_id") or ""
            apps = load_apps(); app = next((a for a in apps if a.get("id") == app_id), None)
            if not app: self._send(404, {"ok": False, "error": "软件不存在"}); return
            repo = app.get("owner_repo", "")
            try:
                rel = get_release(repo, cfg)
                asset = pick_asset(rel["assets"])
                if not asset: self._send(200, {"ok": False, "error": "没有可下载的 Windows 资产", "release": rel}); return
                dest = cfg_download_dir(cfg)
                r = queue_download(asset["url"], asset["name"], dest, app_id,
                                   body.get("auto_install", cfg.get("auto_install", False)))
                r["asset"] = asset; r["release"] = rel
                r["install_dir"] = install_target(app, cfg)
                self._send(200, r)
            except Exception as e:
                self._send(200, {"ok": False, "error": str(e)[:200]})
        elif path == "/api/open-dir":
            which = str(body.get("which") or "").strip()
            raw = str(body.get("path") or "").strip()
            if not raw:
                raw = cfg_download_dir(cfg) if which == "download" else cfg_install_dir(cfg)
            ok, msg = open_dir(raw)
            self._send(200 if ok else 400, {"ok": ok, "path": msg if ok else "",
                                            "message": "" if ok else msg})
        elif path == "/api/icon-fetch":
            """强制从仓库 README 重抓图标，失败则退回 exe 提取。"""
            app_id = body.get("app_id") or ""
            apps = load_apps()
            app = next((a for a in apps if a.get("id") == app_id), None)
            if not app: self._send(404, {"ok": False, "message": "软件不存在"}); return
            ok = False
            if app.get("owner_repo"):
                ok = fetch_icon_from_readme(app, cfg)
            if not ok:
                exe = app.get("exe_path") or find_launch_exe(app)
                if exe and os.path.isfile(exe):
                    ICON_DIR.mkdir(exist_ok=True)
                    clear_icons(app_id)
                    if extract_icon_png(exe, str(ICON_DIR / f"{app_id}.png")):
                        app["has_icon"] = True
                        app["icon_source"] = "exe"
                        ok = True
            save_apps(apps)
            src = app.get("icon_source") or ""
            msg = {"readme": "已从仓库 README 获取图标",
                   "exe": "README 没找到合适的图，已改用程序图标"}.get(src, "没有取到图标")
            self._send(200, {"ok": ok, "source": src, "message": msg})
        elif path == "/api/launch":
            app_id = body.get("app_id") or ""
            apps = load_apps()
            app = next((a for a in apps if a.get("id") == app_id), None)
            if not app:
                self._send(404, {"ok": False, "error": "软件不存在"}); return
            ok, msg, exe = launch_app(app)
            if ok and exe and exe != app.get("exe_path"):
                for a in apps:
                    if a.get("id") == app_id:
                        a["exe_path"] = exe
                save_apps(apps)
            self._send(200 if ok else 400, {"ok": ok, "message": msg, "exe": exe})
        elif path == "/api/open-folder":
            app_id = body.get("app_id") or ""
            apps = load_apps()
            app = next((a for a in apps if a.get("id") == app_id), None)
            if not app:
                self._send(404, {"ok": False, "message": "软件不存在"}); return
            p = (app.get("local_path") or "").strip()
            exe_dir = ""
            if app.get("exe_path") and os.path.isfile(app["exe_path"]):
                exe_dir = os.path.dirname(app["exe_path"])
            target = p if (p and os.path.isdir(p)) else exe_dir
            if not target or not os.path.isdir(target):
                self._send(200, {"ok": False, "message": "本地路径不存在，可能已被移动或卸载"}); return
            try:
                subprocess.Popen(["explorer.exe", os.path.normpath(target)],
                                 close_fds=True, env=child_env())
                self._send(200, {"ok": True, "path": target})
            except Exception as e:
                self._send(200, {"ok": False, "message": f"{type(e).__name__}: {e}"})
        elif path == "/api/delete-local":
            app_id = body.get("app_id") or ""
            if not body.get("confirm"):
                self._send(400, {"ok": False, "message": "需要二次确认"}); return
            apps = load_apps()
            app = next((a for a in apps if a.get("id") == app_id), None)
            if not app:
                self._send(404, {"ok": False, "message": "软件不存在"}); return
            target = (app.get("local_path") or "").strip()
            ok, why = safe_to_delete(target)
            if not ok:
                self._send(200, {"ok": False, "message": why}); return
            done, rc = recycle_path(target)
            if not done:
                self._send(200, {"ok": False, "message": f"删除失败（系统返回 {rc}），文件未改动"}); return
            # 从清单移除并清理图标
            apps = [a for a in apps if a.get("id") != app_id]
            save_apps(apps)
            try:
                clear_icons(app_id)
            except Exception:
                pass
            self._send(200, {"ok": True, "deleted": target,
                             "message": "已移入回收站，可从回收站恢复"})
        elif path == "/api/app-icon":
            import base64
            app_id = body.get("app_id") or ""
            b64 = (body.get("data") or "").split(",", 1)[-1]
            if not app_id or not b64:
                self._send(400, {"ok": False, "message": "缺少参数"}); return
            try:
                raw = base64.b64decode(b64, validate=False)
            except Exception as e:
                self._send(400, {"ok": False, "message": f"图片解码失败：{e}"}); return
            if not raw.startswith(b"\x89PNG\r\n\x1a\n"):
                self._send(400, {"ok": False, "message": "只接受 PNG（前端已统一转成 PNG）"}); return
            if len(raw) > 512 * 1024:
                self._send(400, {"ok": False, "message": "图片太大（>512KB）"}); return
            ICON_DIR.mkdir(exist_ok=True)
            clear_icons(app_id)
            (ICON_DIR / f"{app_id}.png").write_bytes(raw)
            apps = load_apps()
            for a in apps:
                if a.get("id") == app_id:
                    a["icon_custom"] = True
                    a["has_icon"] = True
                    a["icon_source"] = "upload"
            save_apps(apps)
            self._send(200, {"ok": True, "message": "图标已更新"})
        elif path == "/api/reset":
            apps = load_apps()
            for a in apps: a.update(status="unknown", latest_version=None, latest_tag=None, error="")
            save_apps(apps); self._send(200, {"ok": True, "apps": apps})
        else: self._send(404, {"error": "not found"})

    def do_PUT(self):
        path = self.path.split("?")[0]; body = self._read_body()
        if path.startswith("/api/apps/"):
            aid = path[len("/api/apps/"):]; apps = load_apps()
            for i, a in enumerate(apps):
                if a.get("id") == aid:
                    apps[i].update(body.get("app") or {}); save_apps(apps)
                    self._send(200, {"ok": True, "app": apps[i]}); return
            self._send(404, {"error": "app not found"})
        elif path == "/api/groups":
            groups = load_json(DATA / "groups.json", [])
            groups = body.get("groups") or []
            save_json(DATA / "groups.json", groups)
            self._send(200, {"ok": True, "groups": groups})
        else: self._send(404, {"error": "not found"})

    def do_DELETE(self):
        path = self.path.split("?")[0]
        if path.startswith("/api/apps/"):
            aid = path[len("/api/apps/"):]
            apps = [a for a in load_apps() if a.get("id") != aid]
            save_apps(apps)
            try:
                clear_icons(aid)
            except Exception:
                pass
            self._send(200, {"ok": True, "remaining": len(apps)})
        else: self._send(404, {"error": "not found"})


def start_server(port=None, host="127.0.0.1"):
    """建服务并在后台线程跑起来。返回 (server, 实际端口)。

    port 被占用时自动退到系统随机空闲端口，保证窗口版一定能起来。
    """
    want = port or PORT
    try:
        srv = ThreadingHTTPServer((host, want), Handler)
    except OSError:
        srv = ThreadingHTTPServer((host, 0), Handler)
    actual = srv.server_address[1]
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, actual


def refresh_rate_limit_remote():
    """启动时查一次真实额度，让底部横幅一打开就是准的。"""
    cfg = load_config()
    if cfg.get("token"):
        set_rate_limit(False, "", None)
        return
    try:
        rl = gh_get("https://api.github.com/rate_limit", cfg, timeout=10)
        core = rl.get("resources", {}).get("core", {})
        remain = int(core.get("remaining", 0))
        reset = core.get("reset", 0)
        dt = None
        if reset:
            import datetime
            dt = datetime.datetime.fromtimestamp(reset)
        set_rate_limit(remain <= 0, dt.strftime("%Y-%m-%d %H:%M") if dt else "", remain)
        print(f"[rate-limit] startup: remaining={remain}")
    except Exception as e:
        print(f"[rate-limit] startup check failed: {e}")


def start_background_jobs():
    cfg = load_config()
    if cfg.get("daily_enabled", True):
        threading.Thread(target=daily_worker, daemon=True).start()

    def _boot():
        try:
            time.sleep(0.4)
            refresh_rate_limit_remote()
            ensure_icons(load_apps())
        except Exception as e:
            print(f"[warn] boot job: {e}")
    threading.Thread(target=_boot, daemon=True).start()


def main():
    cfg = load_config()
    print("=" * 58)
    print("  UpdateHub v0.4  -  GitHub Software Update Manager")
    print("=" * 58)
    print(f"  Data dir : {DATA}")
    print(f"  Apps     : {len(load_apps())}")
    print(f"  Daily    : {'ON' if cfg.get('daily_enabled') else 'OFF'} at {cfg.get('daily_time')}")
    print(f"  Download : {cfg_download_dir(cfg)}")
    print(f"  Install  : {cfg_install_dir(cfg)}")
    print("=" * 58)

    server, port = start_server(PORT)
    url = f"http://127.0.0.1:{port}"
    print(f"  URL      : {url}")
    print("  Ctrl+C / close this window to stop.")
    print("=" * 58)

    start_background_jobs()

    # 源码/控制台模式：自动打开浏览器
    def _open():
        time.sleep(1.0)
        try:
            import webbrowser
            webbrowser.open(url)
        except Exception as e:
            print(f"[warn] open browser: {e}")
    threading.Thread(target=_open, daemon=True).start()

    try:
        while True:
            time.sleep(3600)
    except KeyboardInterrupt:
        print("\nStopped.")
    finally:
        _scheduler_stop.set()
        server.shutdown()


if __name__ == "__main__": main()
