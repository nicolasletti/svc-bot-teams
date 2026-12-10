"""Desenha o avatar do cartão: círculo laranja em degradê com as iniciais.

O Teams recorta imagens de fundo e esconde texto que não cabe, então o avatar vai
pronto, em uma imagem só. As letras são traços definidos aqui para não depender de
fontes instaladas nem de bibliotecas de imagem.
"""

from __future__ import annotations

import math
import struct
import unicodedata
import zlib
from functools import cache

_SIZE = 96  # o cartão mostra com 48 px; o dobro fica nítido
_CAP_HEIGHT = 30.0  # altura das letras, em pixels
_STROKE = 6.2  # espessura do traço
_GAP = 4.0  # espaço entre as duas letras, além do traço
_TOP = (232, 93, 14)
_BOTTOM = (166, 54, 16)
_SAMPLES = 4  # suavização da borda do círculo

Path = list[tuple[float, float]]


def _arc(cx: float, cy: float, rx: float, ry: float, start: float, end: float) -> Path:
    """Arco de elipse em graus; com o eixo y para baixo, 90° é embaixo e 270° em cima."""
    steps = max(int(abs(end - start) // 10), 1)
    angles = (math.radians(start + (end - start) * i / steps) for i in range(steps + 1))
    return [(cx + rx * math.cos(a), cy + ry * math.sin(a)) for a in angles]


_P_BOWL: Path = [(0, 100), (0, 0), (34, 0), *_arc(34, 28, 28, 28, 270, 450), (0, 56)]

#: Letra -> (largura, traços). Cada letra tem 100 unidades de altura.
_LETTERS: dict[str, tuple[float, list[Path]]] = {
    "A": (72, [[(0, 100), (36, 0), (72, 100)], [(13, 67), (59, 67)]]),
    "B": (64, [
        [(0, 0), (0, 100)],
        [(0, 0), (34, 0), *_arc(34, 24, 24, 24, 270, 450), (0, 48)],
        [(0, 48), (38, 48), *_arc(38, 74, 26, 26, 270, 450), (0, 100)],
    ]),
    "C": (71, [_arc(40, 50, 40, 50, 40, 320)]),
    "D": (70, [[(0, 0), (24, 0), *_arc(24, 50, 46, 50, 270, 450), (0, 100), (0, 0)]]),
    "E": (56, [[(56, 0), (0, 0), (0, 100), (56, 100)], [(0, 50), (48, 50)]]),
    "F": (56, [[(56, 0), (0, 0), (0, 100)], [(0, 50), (47, 50)]]),
    "G": (82, [_arc(41, 50, 41, 50, 0, 320), [(82, 50), (47, 50)]]),
    "H": (66, [[(0, 0), (0, 100)], [(66, 0), (66, 100)], [(0, 50), (66, 50)]]),
    "I": (0, [[(0, 0), (0, 100)]]),
    "J": (48, [[(48, 0), (48, 72), *_arc(24, 72, 24, 28, 0, 180)]]),
    "K": (62, [[(0, 0), (0, 100)], [(59, 0), (0, 63)], [(22, 40), (62, 100)]]),
    "L": (53, [[(0, 0), (0, 100), (53, 100)]]),
    "M": (84, [[(0, 100), (0, 0), (42, 64), (84, 0), (84, 100)]]),
    "N": (68, [[(0, 100), (0, 0), (68, 100), (68, 0)]]),
    "O": (84, [_arc(42, 50, 42, 50, 0, 360)]),
    "P": (62, [_P_BOWL]),
    "Q": (86, [_arc(42, 50, 42, 50, 0, 360), [(52, 66), (86, 103)]]),
    "R": (64, [_P_BOWL, [(32, 56), (64, 100)]]),
    "S": (64, [_arc(32, 25, 29, 25, -20, -270) + _arc(32, 75, 32, 25, -90, 160)]),
    "T": (66, [[(0, 0), (66, 0)], [(33, 0), (33, 100)]]),
    "U": (66, [[(0, 0), *_arc(33, 66, 33, 34, 180, 0), (66, 0)]]),
    "V": (72, [[(0, 0), (36, 100), (72, 0)]]),
    "W": (104, [[(0, 0), (26, 100), (52, 18), (78, 100), (104, 0)]]),
    "X": (66, [[(0, 0), (66, 100)], [(66, 0), (0, 100)]]),
    "Y": (68, [[(0, 0), (34, 50), (68, 0)], [(34, 50), (34, 100)]]),
    "Z": (62, [[(0, 0), (62, 0), (0, 100), (62, 100)]]),
    "?": (56, [[*_arc(28, 26, 28, 26, 180, 420), (28, 56), (28, 70)], [(28, 99), (28, 99)]]),
}


def _segments(initials: str) -> list[tuple[float, float, float, float]]:
    """Traços das letras já em pixels, centralizados no círculo."""
    plain = unicodedata.normalize("NFKD", initials).upper()  # "É" -> "E" + acento
    letters = [_LETTERS[c] for c in plain if c in _LETTERS][:2] or [_LETTERS["?"]]
    scale = _CAP_HEIGHT / 100
    spacing = _STROKE + _GAP
    total = sum(width * scale for width, _ in letters) + spacing * (len(letters) - 1)
    x = (_SIZE - total) / 2
    y = (_SIZE - _CAP_HEIGHT) / 2
    segments = []
    for width, paths in letters:
        for path in paths:
            points = [(x + px * scale, y + py * scale) for px, py in path]
            segments += [(*a, *b) for a, b in zip(points, points[1:])]
        x += width * scale + spacing
    return segments


def _distance(px: float, py: float, ax: float, ay: float, bx: float, by: float) -> float:
    dx, dy = bx - ax, by - ay
    length = dx * dx + dy * dy
    t = max(0.0, min(1.0, ((px - ax) * dx + (py - ay) * dy) / length)) if length else 0.0
    return math.hypot(px - ax - t * dx, py - ay - t * dy)


def _circle_coverage(x: int, y: int) -> float:
    radius = _SIZE / 2
    from_center = math.hypot(x + 0.5 - radius, y + 0.5 - radius)
    if abs(from_center - radius) > 1:  # longe da borda não há o que suavizar
        return float(from_center < radius)
    inside = 0
    for i in range(_SAMPLES):
        for j in range(_SAMPLES):
            dx = x + (i + 0.5) / _SAMPLES - radius
            dy = y + (j + 0.5) / _SAMPLES - radius
            inside += dx * dx + dy * dy <= radius * radius
    return inside / _SAMPLES**2


def _chunk(kind: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))


@cache
def avatar_png(initials: str) -> bytes:
    """PNG quadrado com fundo transparente: círculo e até duas iniciais em branco."""
    segments = _segments(initials)
    xs = [v for s in segments for v in (s[0], s[2])]
    ys = [v for s in segments for v in (s[1], s[3])]
    rows = bytearray()
    for y in range(_SIZE):
        rows.append(0)  # linha sem filtro
        color = [a + (b - a) * y / (_SIZE - 1) for a, b in zip(_TOP, _BOTTOM)]
        for x in range(_SIZE):
            ink = 0.0
            near_x = min(xs) - _STROKE <= x <= max(xs) + _STROKE
            if near_x and min(ys) - _STROKE <= y <= max(ys) + _STROKE:  # só onde há letra
                nearest = min(_distance(x + 0.5, y + 0.5, *segment) for segment in segments)
                ink = max(0.0, min(1.0, _STROKE / 2 - nearest + 0.5))  # borda suave
            rows.extend(round(c + (255 - c) * ink) for c in color)
            rows.append(round(255 * _circle_coverage(x, y)))
    return (
        b"\x89PNG\r\n\x1a\n"
        + _chunk(b"IHDR", struct.pack(">IIBBBBB", _SIZE, _SIZE, 8, 6, 0, 0, 0))
        + _chunk(b"IDAT", zlib.compress(bytes(rows), 9))
        + _chunk(b"IEND", b"")
    )
