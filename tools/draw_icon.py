"""Draw the brand icon: a stack of books with a renew arrow."""

import math
import sys

import cairocffi as cairo

S = 512


def rrect(ctx, x, y, w, h, r):
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    ctx.close_path()


def hexc(h):
    h = h.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255 for i in (0, 2, 4))


def book(ctx, x, y, w, h, cover, band, pages, outline):
    # cover
    rrect(ctx, x, y, w, h, 14)
    ctx.set_source_rgb(*hexc(cover))
    ctx.fill_preserve()
    ctx.set_source_rgb(*hexc(outline))
    ctx.set_line_width(8)
    ctx.stroke()
    # page block on the right
    px = x + w - 58
    rrect(ctx, px, y + 12, 46, h - 24, 6)
    ctx.set_source_rgb(*hexc(pages))
    ctx.fill()
    ctx.set_source_rgb(*hexc("#9CA3AF"))
    ctx.set_line_width(3)
    for i in range(1, 4):
        yy = y + 12 + i * (h - 24) / 4
        ctx.move_to(px + 6, yy)
        ctx.line_to(px + 40, yy)
    ctx.stroke()
    # spine bands
    ctx.set_source_rgb(*hexc(band))
    for bx in (x + 34, x + 62):
        ctx.rectangle(bx, y + 4, 12, h - 8)
    ctx.fill()


def arrow(ctx, cx, cy, r, color, outline):
    start, end = math.radians(-40), math.radians(225)
    for width, col in ((40, outline), (26, color)):
        ctx.set_line_width(width)
        ctx.set_line_cap(cairo.LINE_CAP_ROUND)
        ctx.set_source_rgb(*hexc(col))
        ctx.arc(cx, cy, r, start, end + 0.05)
        ctx.stroke()
    # arrow head: base on the end of the arc, tip along the direction of travel
    a = end
    bx, by = cx + r * math.cos(a), cy + r * math.sin(a)
    tx, ty = -math.sin(a), math.cos(a)  # tangent for increasing angle (clockwise on screen)
    nx, ny = math.cos(a), math.sin(a)  # outward normal
    L, W = 52, 40
    pts = [
        (bx + tx * L, by + ty * L),
        (bx + nx * W, by + ny * W),
        (bx - nx * W, by - ny * W),
    ]
    ctx.move_to(*pts[0])
    for p in pts[1:]:
        ctx.line_to(*p)
    ctx.close_path()
    ctx.set_line_join(cairo.LINE_JOIN_ROUND)
    ctx.set_source_rgb(*hexc(color))
    ctx.fill_preserve()
    ctx.set_source_rgb(*hexc(outline))
    ctx.set_line_width(8)
    ctx.stroke()


def draw(path, size, outline, pages):
    surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surf)
    ctx.scale(size / S, size / S)
    book(ctx, 36, 404, 372, 80, "#1D4ED8", "#93C5FD", pages, outline)
    book(ctx, 66, 316, 342, 80, "#EA580C", "#FDBA74", pages, outline)
    book(ctx, 48, 228, 300, 80, "#0F766E", "#5EEAD4", pages, outline)
    arrow(ctx, 396, 132, 80, "#16A34A", outline)
    surf.write_to_png(path)


if __name__ == "__main__":
    out = sys.argv[1]
    draw(f"{out}/icon.png", 256, "#1F2937", "#FFF7E6")
    draw(f"{out}/icon@2x.png", 512, "#1F2937", "#FFF7E6")
    # dark mode: light outline so the shapes stay visible on dark backgrounds
    draw(f"{out}/dark_icon.png", 256, "#F3F4F6", "#FFF7E6")
    draw(f"{out}/dark_icon@2x.png", 512, "#F3F4F6", "#FFF7E6")
