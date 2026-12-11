# -*- coding: utf-8 -*-
"""生成 UpdateHub 的 icon.png / icon.ico（纯标准库，无 Pillow）。

画法：超采样后缩小，得到抗锯齿的圆角方块 + 白色向下箭头。

ICO 关键点：必须多尺寸，而且小尺寸要用 **BMP(DIB) 条目**。
只塞一张 64×64 的 PNG 条目时，Windows 资源管理器/任务栏拿不到 16/32 的小图，
会直接显示默认空白图标 —— 这就是"exe 图标是默认图标"的根因。
"""
import struct
import zlib
from pathlib import Path

BASE = Path(__file__).resolve().parent
BRAND = (47, 111, 237)      # #2f6fed
BRAND2 = (123, 92, 255)     # #7b5cff
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def _rounded_inside(x, y, w, r):
    """圆角矩形判定（坐标已换算到超采样网格）。"""
    if x < 0 or y < 0 or x >= w or y >= w:
        return False
    cx = min(max(x, r), w - 1 - r)
    cy = min(max(y, r), w - 1 - r)
    dx, dy = x - cx, y - cy
    return dx * dx + dy * dy <= r * r or (r <= x < w - r) or (r <= y < w - r)


def render(px):
    """返回 px*px 的 RGBA 字节流（自左上起，行优先）。"""
    ss = 4 if px <= 32 else (3 if px <= 128 else 2)
    s = px * ss
    acc = [[0.0, 0.0, 0.0, 0.0] for _ in range(px * px)]
    r_px = s * 0.22

    for y in range(s):
        for x in range(s):
            if not _rounded_inside(x, y, s, r_px):
                continue
            t = (x + y) / (2.0 * s)                    # 对角渐变
            u = x / s
            v = y / s

            # 白色向下箭头：竖杆 + 三角头 + 底座
            white = False
            if 0.455 <= u <= 0.545 and 0.20 <= v <= 0.66:
                white = True
            if 0.60 <= v <= 0.78:
                half = 0.20 * (0.78 - v) / 0.18
                if abs(u - 0.5) <= half:
                    white = True
            if 0.82 <= v <= 0.90 and 0.28 <= u <= 0.72:
                white = True

            rgb = (255, 255, 255) if white else tuple(
                int(BRAND[i] + (BRAND2[i] - BRAND[i]) * t) for i in range(3))

            k = (y // ss) * px + (x // ss)
            acc[k][0] += rgb[0]
            acc[k][1] += rgb[1]
            acc[k][2] += rgb[2]
            acc[k][3] += 255.0

    n = ss * ss
    out = bytearray()
    for k in range(px * px):
        r_, g_, b_, a_ = acc[k]
        cov = a_ / 255.0
        if cov <= 0:
            out += bytes((0, 0, 0, 0))
            continue
        out += bytes((int(r_ / cov), int(g_ / cov), int(b_ / cov), int(a_ / n)))
    return bytes(out)


def png_bytes(px, rgba):
    raw = b"".join(b"\x00" + rgba[y * px * 4:(y + 1) * px * 4] for y in range(px))

    def chunk(t, d):
        return struct.pack(">I", len(d)) + t + d + struct.pack(">I", zlib.crc32(t + d) & 0xFFFFFFFF)

    data = b"\x89PNG\r\n\x1a\n"
    data += chunk(b"IHDR", struct.pack(">IIBBBBB", px, px, 8, 6, 0, 0, 0))
    data += chunk(b"IDAT", zlib.compress(raw, 9))
    data += chunk(b"IEND", b"")
    return data


def dib_bytes(px, rgba):
    """ICO 里的 BMP 条目：BITMAPINFOHEADER(高度翻倍) + BGRA 自底向上 + AND 掩码。"""
    hdr = struct.pack("<IiiHHIIiiII", 40, px, px * 2, 1, 32, 0, px * px * 4, 0, 0, 0, 0)
    rows = []
    for y in range(px - 1, -1, -1):
        base = y * px * 4
        row = bytearray()
        for x in range(px):
            r, g, b, a = rgba[base + x * 4:base + x * 4 + 4]
            row += bytes((b, g, r, a))          # BGRA
        rows.append(bytes(row))
    mask_row = ((px + 31) // 32) * 4
    mask = b"\x00" * (mask_row * px)           # 全 0：透明由 alpha 决定
    return hdr + b"".join(rows) + mask


def write_ico(path, images):
    """images: [(px, payload_bytes)]；<=128 用 DIB，256 用 PNG（体积小）。"""
    n = len(images)
    header = struct.pack("<HHH", 0, 1, n)
    entries = b""
    blobs = b""
    offset = 6 + 16 * n
    for px, payload in images:
        dim = 0 if px >= 256 else px
        entries += struct.pack("<BBBBHHII", dim, dim, 0, 0, 1, 32, len(payload), offset)
        blobs += payload
        offset += len(payload)
    Path(path).write_bytes(header + entries + blobs)


if __name__ == "__main__":
    imgs = []
    big_rgba = None
    for px in SIZES:
        rgba = render(px)
        if px == 256:
            big_rgba = rgba
            imgs.append((px, png_bytes(px, rgba)))
        else:
            imgs.append((px, dib_bytes(px, rgba)))
    write_ico(BASE / "icon.ico", imgs)

    src = big_rgba or render(64)
    (BASE / "icon.png").write_bytes(png_bytes(256 if big_rgba else 64, src))
    print(f"icon.ico {Path(BASE / 'icon.ico').stat().st_size} B, "
          f"sizes={SIZES}, icon.png {Path(BASE / 'icon.png').stat().st_size} B")
