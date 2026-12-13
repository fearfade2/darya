"""Small procedurally drawn pixel room. All state is local; no image API."""

import math
import random
from PIL import Image, ImageDraw


def render(
    hour,
    minute,
    *,
    lamp=True,
    cat=True,
    rain=False,
    snow=False,
    storm=False,
    plant=True,
    music=False,
    projects=0,
    skills=0,
):
    rng = random.Random(222)
    W, H = 384, 240
    im = Image.new("RGB", (W, H), "#382443")
    d = ImageDraw.Draw(im)

    def color(c):
        return "#" + c if isinstance(c, str) else c

    def box(x, y, a, b, c):
        d.rectangle((x, y, a, b), fill=color(c))

    def dot(x, y, c):
        d.point((x, y), fill=color(c))

    def line(x, y, a, b, c):
        d.line((x, y, a, b), fill=color(c))

    def oval(x, y, a, b, c):
        d.ellipse((x, y, a, b), fill=color(c))

    def poly(pts, c):
        d.polygon(pts, fill=color(c))

    def panel(x, y, a, b, c, edge="231932", rim="d3816a"):
        box(x, y, a, b, edge)
        box(x + 2, y + 2, a - 2, b - 2, c)
        if rim:
            line(x + 2, y + 2, a - 2, y + 2, rim)

    def mix(a, b, t):
        return tuple(
            round(int(a[i : i + 2], 16) * (1 - t) + int(b[i : i + 2], 16) * t)
            for i in [0, 2, 4]
        )

    def grad(x, y, a, b, start, end):
        for j in range(y, b + 1):
            line(x, j, a, j, mix(start, end, (j - y) / (b - y)))

    ink = "241932"
    wood = "8f4658"
    peach = "ffa870"
    cream = "ffe4a3"
    night = hour < 6 or hour >= 20
    dusk = hour in (6, 7, 17, 18, 19)
    amber = lamp or not night
    grad(
        0, 0, 383, 183, "51304e" if amber else "292044", "a2535c" if amber else "473458"
    )
    for x in range(0, W, 13):
        for y in range(9, 176, 15):
            yy = y + (x // 13 % 2) * 6
            line(x, yy - 2, x, yy + 1, "8d455d" if amber else "463054")
            line(x - 1, yy, x + 1, yy, "8d455d" if amber else "463054")
    box(0, 172, 383, 184, ink)
    box(0, 174, 383, 179, "743450")
    grad(0, 185, 383, 239, "54263e", "a45158" if amber else "593751")
    for y in [185, 194, 206, 222, 239]:
        line(0, y, 383, y, "48233d")
        line(0, y + 1, 383, y + 1, "ae5a59" if amber else "72435c")
    for x in range(-150, 500, 40):
        line(192 + (x - 192) * 0.55, 185, x, 240, "4b243e")
    # Window recess and panorama
    panel(103, 14, 282, 149, "552847", rim="b06667")
    panel(108, 20, 277, 142, "2c1f3a", rim="874058")
    grad(
        113,
        25,
        272,
        130,
        *(
            ("181e52", "836cac")
            if night
            else ("50458a", "ff9965")
            if dusk
            else ("529dd1", "ffe3ab")
        ),
    )
    if storm or rain or snow:
        grad(
            113,
            25,
            272,
            130,
            *(
                ("201e46", "735893")
                if storm or night
                else ("64799a", "e6deea")
                if snow
                else ("514c79", "b68899")
            ),
        )
        sky = random.Random(517)
        for _ in range(17):
            x, y = sky.randint(113, 235), sky.randint(26, 53)
            shade = sky.choice(
                ["454769", "3d375c"] if storm or night else ["8583a5", "9c99b4"]
            )
            box(x, y + 5, x + 34, y + 9, shade)
            box(x + 6, y + 2, x + 29, y + 5, shade)
            box(x + 12, y, x + 24, y + 2, shade)
        if storm:
            poly(
                [
                    (224, 32),
                    (210, 54),
                    (217, 54),
                    (205, 76),
                    (229, 49),
                    (221, 49),
                    (233, 32),
                ],
                "ffedbb",
            )
    elif night:
        for i in range(62):
            x, y = rng.randint(115, 270), rng.randint(26, 86)
            dot(x, y, rng.choice(["ffffff", "bc8dce", "94d7ef"]))
            if i % 10 == 0:
                line(x, y - 2, x, y + 2, cream)
                line(x - 1, y, x + 1, y, cream)
        oval(212, 35, 233, 56, cream)
        oval(218, 32, 236, 51, "31295e")
    else:
        oval(211, 43, 235, 67, "ffefa2")
        for _ in range(14):
            x = rng.randint(115, 248)
            y = rng.randint(31, 83)
            box(x, y, x + 20, y + 1, "ffccba" if dusk else "ffeacc")
            box(x + 4, y - 2, x + 14, y, "ffccba" if dusk else "ffeacc")
    for i, c in enumerate(
        ["735085" if night or dusk else "938aab", "463965", "282649"]
    ):
        x = 113
        while x < 272:
            w = min(272 - x, rng.randint(8, 19))
            h = rng.randint(66, 95) + i * 12
            if x + w > 272:
                break
            box(x, h, x + w, 130, c)
            if w > 10 and rng.random() < 0.65:
                box(x + 3, h - 4, x + 7, h, c)
                line(x + 4, h - 11, x + 4, h, c)
                dot(x + 4, h - 12, "ff7666")
            for wx in range(x + 2, x + w - 1, 4):
                for wy in range(h + 3, 129, 6):
                    if rng.random() < 0.5:
                        box(
                            wx,
                            wy,
                            wx + 1,
                            wy + 2,
                            rng.choice(["fbb466", "ffc879", "99d3de", "a480b5"])
                            if night or dusk
                            else "beafbe",
                        )
            x += w + 1
    if snow:
        flakes = random.Random(196)
        for i in range(116):
            x, y = flakes.randint(116, 268), flakes.randint(28, 125)
            if i % 7 == 0:
                line(x - 1, y, x + 1, y, "fff8e6")
                line(x, y - 1, x, y + 1, "fff8e6")
            else:
                dot(x, y, "e3f5ff")
        box(113, 127, 272, 130, "c7def2")
    if rain or storm:
        for _ in range(208 if storm else 126):
            x = rng.randint(115, 270)
            y = rng.randint(26, 125)
            line(x, y, x - 1, y + rng.randint(2, 5), "96a0d4")
    for x in [113, 189, 268]:
        box(x, 22, x + 5, 136, "35203c")
        line(x + 5, 25, x + 5, 131, "b16369")
    box(111, 62, 273, 66, "3b2242")
    line(111, 67, 273, 67, "e1886b")
    panel(97, 133, 288, 143, "763849", rim="ffb96a")
    # Folded curtains
    for direction, x in [(1, 93), (-1, 293)]:
        for i, c in enumerate(
            ["592146", "9c3458", "d85861", "fb795f", "bd4060", "812959"]
        ):
            base = x + direction * i * 5
            v = direction * i * 2
            poly(
                [
                    (base, 13),
                    (base + direction * 8, 13),
                    (base + direction * 4 - v, 93),
                    (base + direction * 8, 135),
                    (base, 140),
                    (base - v, 93),
                ],
                c,
            )
        box(min(x, x + 15 * direction), 91, max(x, x + 15 * direction), 95, "ffc56f")
    box(87, 10, 296, 14, ink)
    line(89, 11, 294, 11, peach)
    # A sagging wire with a warm string of lamps
    prev = (1, 3)
    for x in range(0, W, 4):
        y = round(4 + 20 * abs(math.sin(x * math.pi / 128)))
        line(*prev, x, y, ink)
        prev = (x, y)
        if x % 16 == 8:
            line(x, y, x, y + 4, ink)
            oval(x - 3, y + 3, x + 3, y + 9, "de7252" if lamp else "784654")
            oval(x - 1, y + 4, x + 1, y + 7, "fff5ab" if lamp else "b9807b")

    def pot(x, y, size=1):
        for k in range(9):
            dx = int(14 * math.cos(k * 2.6) * size)
            dy = rng.randint(8, 21) * size
            line(x, y - 2, x + dx, y - dy, "294654")
            poly(
                [
                    (x + dx, y - dy - 5),
                    (x + dx + 5, y - dy),
                    (x + dx + 2, y - dy + 6),
                    (x + dx - 4, y - dy + 1),
                ],
                rng.choice(["2d625b", "589368", "419084", "90bd79"]),
            )
            line(x + dx, y - dy, x + dx + 2, y - dy - 2, "b6d685")
        poly([(x - 9, y), (x + 9, y), (x + 6, y + 12), (x - 6, y + 12)], ink)
        box(x - 6, y + 1, x + 6, y + 10, "c75554")
        box(x - 8, y, x + 8, y + 3, peach)
        box(x - 5, y + 5, x - 3, y + 9, "f69b59")

    def book(x, y, h, c):
        box(x, y - h, x + 5, y, ink)
        box(x + 1, y - h + 1, x + 4, y - 1, c)
        line(x + 1, y - h + 4, x + 4, y - h + 4, cream)

    # Record collection, plants, clock
    panel(-6, 35, 79, 156, "492441", rim="df735d")
    for y in [67, 101, 135]:
        for x in range(2, 71, 6):
            if y == 101 and x < 40:
                continue
            book(
                x,
                y,
                rng.randint(14, 26),
                rng.choice(
                    ["c35d62", "497178", "bc8858", "775570", "dd825c", "3d5968"]
                ),
            )
        panel(-4, y, 82, y + 6, wood, rim=peach)
    if plant:
        pot(20, 88)
    panel(308, 40, 362, 99, "ffd291", rim=cream)
    grad(313, 46, 357, 92, "544478", "ff9371")
    oval(323, 52, 342, 71, "ffe183")
    poly(
        [(313, 76), (325, 64), (334, 76), (349, 60), (357, 72), (357, 92), (313, 92)],
        "574168",
    )
    poly([(313, 88), (343, 69), (357, 83), (357, 92), (313, 92)], "342442")
    oval(46, 111, 76, 141, ink)
    oval(48, 113, 74, 139, "db895f")
    oval(50, 115, 72, 137, "ffe8b3")
    for a, l in [((hour + minute / 60) / 12, 6), (minute / 60, 9)]:
        line(
            61,
            126,
            61 + round(math.sin(a * 6.28) * l),
            126 - round(math.cos(a * 6.28) * l),
            ink,
        )
    if plant:
        pot(258, 120)
    # Rug
    oval(59, 195, 322, 235, ink)
    oval(62, 196, 319, 233, "a64259")
    for inset, c in [(4, "eb8968"), (8, "632845"), (11, "e07961"), (14, "913750")]:
        oval(62 + inset * 2, 196 + inset, 319 - inset * 2, 233 - inset, c)
    for x in range(92, 295, 18):
        poly([(x - 4, 215), (x, 212), (x + 4, 215), (x, 218)], "ffc279")
    # Cabinet, record player and the day's collection
    panel(295, 146, 391, 197, "78364e")
    for x in [301, 342]:
        panel(x, 153, x + 36, 190, "4a2946", rim="a25859")
        for j in range(5):
            book(
                x + 3 + 6 * j,
                188,
                23 + j % 2 * 4,
                "7a7280" if j >= skills else "e6ad58",
            )
    panel(289, 139, 388, 149, wood, rim=peach)
    panel(308, 125, 373, 139, "562f51", rim="ffaa73")
    oval(315, 121, 356, 131, ink)
    oval(329, 124, 342, 128, "e25764")
    line(365, 126, 353, 132, cream)
    dot(365, 134, "ff695e")
    if music:
        for x, y in [(331, 111), (350, 105), (363, 115)]:
            oval(x - 3, y, x + 1, y + 3, "ffe3a3")
            line(x + 1, y + 2, x + 1, y - 6, cream)
            line(x + 1, y - 6, x + 5, y - 4, cream)
    # Desk, monitor and adjustable lamp
    for x in (100, 259):
        panel(x, 160, x + 13, 200, "793d51")
    panel(92, 153, 280, 165, wood, rim=peach)
    panel(173, 129, 186, 149, "694156")
    panel(159, 148, 201, 152, "916079")
    panel(138, 92, 221, 140, "201931", rim="985266")
    grad(143, 97, 216, 135, "221938", "3e315d")
    box(144, 98, 215, 101, "675283")
    for i, c in enumerate(["ec847a", "ffcf76", "8ae4bd"]):
        dot(147 + 4 * i, 99, c)
    for i in range(6):
        x = 149 + (i % 3) * 4
        y = 106 + 4 * i
        line(x, y, x + 12, y, "f79296")
        line(x + 15, y, x + rng.randint(25, 41), y, "a7dfca")
    for i in range(5):
        box(
            147 + i * 13, 132, 157 + i * 13, 133, "ffbf74" if i < projects else "5d4c73"
        )
    line(197, 126, 198, 127, "ffffff")
    panel(145, 150, 206, 155, "625071", rim="c59bb5")
    for x in range(148, 205, 4):
        dot(x, 153, "efbfb2")
    box(110, 149, 129, 152, ink)
    line(119, 149, 109, 128, ink)
    line(120, 149, 110, 128, peach)
    line(109, 128, 125, 111, ink)
    line(110, 128, 126, 111, "ffbe78")
    if lamp:
        for y in range(124, 151):
            for x in range(116, 139):
                if (x + y) % 3 == 0 and abs(x - 128) < (y - 106) // 2:
                    dot(x, y, "f6a05a")
    poly([(121, 112), (130, 112), (140, 124), (115, 124)], "d44b51")
    box(116, 123, 139, 125, cream if lamp else "994450")
    oval(242, 141, 253, 149, cream)
    oval(243, 142, 250, 147, wood)
    box(230, 138, 244, 152, "f9c993")
    box(232, 139, 242, 141, "693c48")
    for j in range(11):
        dot(235 + round(1.7 * math.sin(j)), 135 - j, "ffe0b6")
    # Soft armchair
    panel(171, 170, 231, 197, "5b304d")
    box(195, 193, 205, 211, ink)
    box(177, 211, 223, 214, ink)
    oval(173, 148, 228, 184, ink)
    oval(175, 150, 226, 183, "b54a62")
    box(174, 167, 228, 192, ink)
    box(177, 163, 225, 190, "b54a62")
    line(180, 161, 188, 155, "ff9572")
    for x in [186, 200, 214]:
        oval(x, 167, x + 2, 169, "79334e")
    for x in [176, 219]:
        box(x, 213, x + 5, 216, ink)
    # Quilted sofa and a cat
    panel(-8, 144, 74, 202, "91455c")
    oval(11, 145, 85, 184, "ec9c87")
    oval(12, 150, 83, 188, "bd6687")
    panel(-6, 177, 106, 210, "844360", rim="ffa376")
    box(3, 180, 102, 192, "d77079")
    for x in range(4, 100, 12):
        line(x, 181, x + 6, 191, "ffc582")
        line(x + 6, 191, x + 12, 181, "ffc582")
    if cat:
        oval(37, 156, 91, 178, ink)
        oval(39, 157, 89, 175, "f38b4e")
        for x in [65, 72, 79]:
            line(x, 158, x + 2, 164, "a14747")
        for x in (30, 49):
            poly([(x, 163), (x + 2, 149), (x + 11, 160)], ink)
            poly([(x + 2, 162), (x + 3, 153), (x + 9, 160)], "f68d52")
        oval(28, 156, 60, 178, "f59b56")
        oval(35, 167, 54, 177, "ffdaa0")
        for x in (36, 49):
            line(x, 166, x + 4, 166, ink)
            dot(x, 165, ink)
        dot(44, 169, "9a444e")
        oval(52, 171, 83, 177, "ffb260")
        oval(75, 171, 85, 177, "ffdd9c")
    if plant:
        pot(362, 199, 2)
    if night and not lamp:
        im = Image.blend(im, Image.new("RGB", im.size, "#161139"), 0.37)
    return im.resize((1536, 960), Image.Resampling.NEAREST)
