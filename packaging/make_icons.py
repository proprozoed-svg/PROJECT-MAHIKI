"""Make the Mahiki app icon with the standard library only.

    python packaging/make_icons.py OUTDIR

Writes into OUTDIR:
  mahiki.png            256 px, for Linux desktop entries
  mahiki.ico            Windows icon (PNG-compressed sizes 16, 32, 48, 256)
  Mahiki.iconset/       PNG set that macOS `iconutil -c icns` turns into Mahiki.icns

The design is a plain dark tile with a blue disc and a purple ring. It is a placeholder,
not final art. Replace the drawing here or drop in real PNG/ICO/ICNS files later.
"""
import os
import struct
import sys
import zlib

BG = (14, 17, 24)        # #0e1118, the app's dark background
DISC = (111, 176, 255)   # #6fb0ff, blue
RING = (201, 166, 255)   # #c9a6ff, purple


def render(size: int) -> bytes:
    """Return RGBA bytes for a size x size icon, 2x2 supersampled for smooth edges."""
    rows = bytearray()
    radius_tile = size * 0.22
    cx = cy = size / 2
    r_disc = size * 0.30
    r_ring_out = size * 0.40
    r_ring_in = size * 0.36
    sub = (0.25, 0.75)
    for y in range(size):
        rows.append(0)  # PNG filter byte: none
        for x in range(size):
            acc = [0.0, 0.0, 0.0, 0.0]
            for sy in sub:
                for sx in sub:
                    px = x + sx
                    py = y + sy
                    # Rounded tile: outside the tile is transparent.
                    qx = min(px, size - px)
                    qy = min(py, size - py)
                    if qx < radius_tile and qy < radius_tile:
                        if (radius_tile - qx) ** 2 + (radius_tile - qy) ** 2 > radius_tile ** 2:
                            continue
                    d = ((px - cx) ** 2 + (py - cy) ** 2) ** 0.5
                    if d <= r_disc:
                        c = DISC
                    elif r_ring_in <= d <= r_ring_out:
                        c = RING
                    else:
                        c = BG
                    acc[0] += c[0]
                    acc[1] += c[1]
                    acc[2] += c[2]
                    acc[3] += 255
            n = 4.0
            a = acc[3] / n
            if a == 0:
                rows += b"\x00\x00\x00\x00"
            else:
                rows += bytes((
                    int(acc[0] / (a / 255) / n) & 255,
                    int(acc[1] / (a / 255) / n) & 255,
                    int(acc[2] / (a / 255) / n) & 255,
                    int(a) & 255,
                ))
    return bytes(rows)


def png(size: int, raw_rows: bytes) -> bytes:
    def chunk(tag: bytes, data: bytes) -> bytes:
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0)  # 8-bit RGBA
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", header)
            + chunk(b"IDAT", zlib.compress(raw_rows, 9)) + chunk(b"IEND", b""))


def ico(images: list[tuple[int, bytes]]) -> bytes:
    """images: (size, png bytes). Vista and later read PNG-compressed entries."""
    out = bytearray(struct.pack("<HHH", 0, 1, len(images)))
    offset = 6 + 16 * len(images)
    body = bytearray()
    for size, data in images:
        w = 0 if size >= 256 else size
        out += struct.pack("<BBBBHHII", w, w, 0, 0, 1, 32, len(data), offset + len(body))
        body += data
    return bytes(out + body)


ICONSET_FILES = [
    ("icon_16x16.png", 16), ("icon_16x16@2x.png", 32),
    ("icon_32x32.png", 32), ("icon_32x32@2x.png", 64),
    ("icon_128x128.png", 128), ("icon_128x128@2x.png", 256),
    ("icon_256x256.png", 256), ("icon_256x256@2x.png", 512),
    ("icon_512x512.png", 512), ("icon_512x512@2x.png", 1024),
]


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        print(__doc__)
        return 2
    out = argv[1]
    os.makedirs(out, exist_ok=True)
    cache: dict[int, bytes] = {}

    def get(size: int) -> bytes:
        if size not in cache:
            cache[size] = png(size, render(size))
        return cache[size]

    with open(os.path.join(out, "mahiki.png"), "wb") as f:
        f.write(get(256))
    with open(os.path.join(out, "mahiki.ico"), "wb") as f:
        f.write(ico([(s, get(s)) for s in (16, 32, 48, 256)]))
    iconset = os.path.join(out, "Mahiki.iconset")
    os.makedirs(iconset, exist_ok=True)
    for name, size in ICONSET_FILES:
        with open(os.path.join(iconset, name), "wb") as f:
            f.write(get(size))
    print(f"Wrote icons to {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
