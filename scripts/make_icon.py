"""Draw assets/apply10.ico: a blue rounded square with a white check mark. Uses only the standard library."""
from __future__ import annotations

import math
import struct
import zlib
from pathlib import Path

BLUE = (11, 92, 173)
WHITE = (255, 255, 255)
SIZES = (16, 24, 32, 48, 64, 128, 256)
SAMPLES = 4  # Per axis, for smooth edges.


def _in_rounded_square(x: float, y: float, radius: float) -> bool:
    cx = min(max(x, radius), 1 - radius)
    cy = min(max(y, radius), 1 - radius)
    return (x - cx) ** 2 + (y - cy) ** 2 <= radius**2


def _near_segment(x: float, y: float, a: tuple[float, float], b: tuple[float, float], width: float) -> bool:
    (ax, ay), (bx, by) = a, b
    dx, dy = bx - ax, by - ay
    t = max(0.0, min(1.0, ((x - ax) * dx + (y - ay) * dy) / (dx * dx + dy * dy)))
    return math.hypot(x - (ax + t * dx), y - (ay + t * dy)) <= width / 2


def _on_check(x: float, y: float) -> bool:
    corner = (0.42, 0.70)
    return _near_segment(x, y, (0.24, 0.50), corner, 0.13) or _near_segment(x, y, corner, (0.77, 0.30), 0.13)


def render(size: int) -> bytes:
    rows = []
    for py in range(size):
        row = bytearray([0])  # PNG filter type for this row.
        for px in range(size):
            shape = check = 0
            for sy in range(SAMPLES):
                for sx in range(SAMPLES):
                    x = (px + (sx + 0.5) / SAMPLES) / size
                    y = (py + (sy + 0.5) / SAMPLES) / size
                    if _in_rounded_square(x, y, 0.2):
                        shape += 1
                        check += _on_check(x, y)
            total = SAMPLES * SAMPLES
            mix = check / shape if shape else 0
            color = [round(b + (w - b) * mix) for b, w in zip(BLUE, WHITE)]
            row += bytes(color + [round(255 * shape / total)])
        rows.append(bytes(row))
    return _png(size, b"".join(rows))


def _png(size: int, raw: bytes) -> bytes:
    def chunk(kind: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)
    return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header) + chunk(b"IDAT", zlib.compress(raw, 9)) + chunk(b"IEND", b"")


def build_ico(sizes: tuple[int, ...] = SIZES) -> bytes:
    images = [render(size) for size in sizes]
    directory = struct.pack("<HHH", 0, 1, len(images))
    offset = 6 + 16 * len(images)
    entries = b""
    for size, image in zip(sizes, images):
        side = 0 if size >= 256 else size  # 0 means 256 in the ICO format.
        entries += struct.pack("<BBBBHHII", side, side, 0, 0, 1, 32, len(image), offset)
        offset += len(image)
    return directory + entries + b"".join(images)


if __name__ == "__main__":
    out = Path(__file__).resolve().parent.parent / "assets" / "apply10.ico"
    out.parent.mkdir(exist_ok=True)
    out.write_bytes(build_ico())
    print(f"Wrote {out}")
