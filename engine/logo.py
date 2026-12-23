"""The logo, an H that fills like a tank: its level is how close the PC is to its limits."""
import functools
import math
import struct
import zlib

BACK = ((0x23, 0x27, 0x2F), (0x0F, 0x11, 0x15))
EMPTY = (0x46, 0x48, 0x4E)
FOAM = 0.55  # how far towards white the water's edge is
# The shape, in parts of the side: two posts and the bar between them.
POSTS, BAR = ((0.20, 0.41), (0.59, 0.80)), (0.41, 0.59)
TOP, BOTTOM, CORNER = 0.20, 0.80, 0.23
SMALL, GROWN = 48, 1.32  # at this many pixels or fewer the letter takes more of the square
SAMPLES = 3  # per pixel and direction, to soften the edges


def _mix(a, b, part):
    return tuple(x + (y - x) * part for x, y in zip(a, b))


def _is_inside(x, y):
    """Whether it falls in the rounded square."""
    dx, dy = max(CORNER - x, x - 1 + CORNER, 0), max(CORNER - y, y - 1 + CORNER, 0)
    return dx * dx + dy * dy <= CORNER * CORNER


def _color(x, y, surface, light, dark, zoom):
    if not _is_inside(x, y):
        return None
    back = _mix(*BACK, y)
    x, y = 0.5 + (x - 0.5) / zoom, 0.5 + (y - 0.5) / zoom
    is_post = TOP <= y <= BOTTOM and any(left <= x <= right for left, right in POSTS)
    if not is_post and not (POSTS[0][0] <= x <= POSTS[1][1] and BAR[0] <= y <= BAR[1]):
        return back
    edge = surface + 0.035 * math.sin((x - 0.2) * 2 * math.pi / 0.6)
    if y < edge:
        return EMPTY
    return _mix(light, (255, 255, 255), FOAM) if y < edge + 0.035 else _mix(light, dark, (y - TOP) / (BOTTOM - TOP))


@functools.lru_cache(maxsize=64)
def png(size, level, light, dark):
    """A PNG image of that size. level goes from 0, empty, to 1, full; light and dark are the water's (r, g, b)."""
    surface = BOTTOM - 0.05 - (BOTTOM - TOP - 0.1) * min(1, max(0, level))
    zoom = GROWN if size <= SMALL else 1
    rows = bytearray()
    for row in range(size):
        rows.append(0)
        for column in range(size):
            found = [color for i in range(SAMPLES) for j in range(SAMPLES)
                     if (color := _color((column + (i + 0.5) / SAMPLES) / size, (row + (j + 0.5) / SAMPLES) / size,
                                         surface, light, dark, zoom))]
            for channel in zip(*found) if found else ((0,),) * 3:
                rows.append(round(sum(channel) / len(channel)))
            rows.append(round(255 * len(found) / SAMPLES ** 2))

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", size, size, 8, 6, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(bytes(rows))) + chunk(b"IEND", b""))
