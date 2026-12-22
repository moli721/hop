"""QR codes as SVG: byte mode, error correction level L, versions 1 to 20 (ISO/IEC 18004)."""
from __future__ import annotations

import base64
from itertools import groupby

# (error correction codewords per block, blocks, data codewords in each, blocks that hold one more)
_BLOCKS = (
    (7, 1, 19, 0),
    (10, 1, 34, 0),
    (15, 1, 55, 0),
    (20, 1, 80, 0),
    (26, 1, 108, 0),
    (18, 2, 68, 0),
    (20, 2, 78, 0),
    (24, 2, 97, 0),
    (30, 2, 116, 0),
    (18, 2, 68, 2),
    (20, 4, 81, 0),
    (24, 2, 92, 2),
    (26, 4, 107, 0),
    (30, 3, 115, 1),
    (22, 5, 87, 1),
    (24, 5, 98, 1),
    (28, 1, 107, 5),
    (30, 5, 120, 1),
    (28, 3, 113, 4),
    (28, 3, 107, 5),
)

_ALIGNMENT = (
    (),
    (6, 18),
    (6, 22),
    (6, 26),
    (6, 30),
    (6, 34),
    (6, 22, 38),
    (6, 24, 42),
    (6, 26, 46),
    (6, 28, 50),
    (6, 30, 54),
    (6, 32, 58),
    (6, 34, 62),
    (6, 26, 46, 66),
    (6, 26, 48, 70),
    (6, 26, 50, 74),
    (6, 30, 54, 78),
    (6, 30, 56, 82),
    (6, 30, 58, 86),
    (6, 34, 62, 90),
)

# Level L with mask 0, already protected by its own check bits.
_FORMAT = 0b111011111000100

# Powers of 2 in GF(256), written twice so that adding two logarithms never runs off the end.
_EXP = [1]
for _ in range(254):
    _EXP.append(_EXP[-1] << 1 ^ (0x11D if _EXP[-1] & 0x80 else 0))
_LOG = {value: power for power, value in enumerate(_EXP)}
_EXP += _EXP


def _multiply(a: int, b: int) -> int:
    return _EXP[_LOG[a] + _LOG[b]] if a and b else 0


def _error_correction(data: bytes, length: int) -> list[int]:
    """The remainder of `data` divided by the Reed-Solomon generator polynomial."""
    generator = [1]
    for power in range(length):
        shifted = [0, *(_multiply(term, _EXP[power]) for term in generator)]
        generator = [a ^ b for a, b in zip([*generator, 0], shifted)]
    remainder = [0] * length
    for byte in data:
        lead = byte ^ remainder[0]
        remainder = [a ^ _multiply(term, lead) for a, term in zip([*remainder[1:], 0], generator[1:])]
    return remainder


def _codewords(data: bytes) -> tuple[int, list[int]]:
    """Pick the smallest version that holds `data` and lay out its codewords in reading order."""
    for version, (check_length, short_blocks, size, long_blocks) in enumerate(_BLOCKS, 1):
        capacity = short_blocks * size + long_blocks * (size + 1)
        length_bytes = 1 if version <= 9 else 2
        if len(data) + length_bytes + 1 <= capacity:
            break
    else:
        raise ValueError('链接过长，无法生成二维码')

    # Four bits of mode, the length, the data and a four-bit terminator.
    bits = (0b0100 << 8 * length_bytes | len(data)) << 8 * len(data) | int.from_bytes(data, 'big')
    padded = (bits << 4).to_bytes(1 + length_bytes + len(data), 'big') + b'\xec\x11' * capacity

    blocks, start = [], 0
    for length in [size] * short_blocks + [size + 1] * long_blocks:
        blocks.append(padded[start:start + length])
        start += length
    checks = [_error_correction(block, check_length) for block in blocks]
    return version, [
        *(block[i] for i in range(size + 1) for block in blocks if i < len(block)),
        *(check[i] for i in range(check_length) for check in checks),
    ]


def _patterns(version: int) -> list[list[int | None]]:
    """The modules every code of this version has; None marks the ones left for data."""
    side = 17 + 4 * version
    grid: list[list[int | None]] = [[None] * side for _ in range(side)]

    for i in range(side):
        grid[6][i] = grid[i][6] = (i + 1) & 1
    corners = ((3, 3), (3, side - 4), (side - 4, 3))
    for row, col in corners:
        for r in range(max(0, row - 4), min(side, row + 5)):
            for c in range(max(0, col - 4), min(side, col + 5)):
                grid[r][c] = int(max(abs(r - row), abs(c - col)) not in (2, 4))
    centres = _ALIGNMENT[version - 1]
    for row in centres:
        for col in centres:
            if (row, col) in ((6, 6), (6, centres[-1]), (centres[-1], 6)):
                continue
            for r in range(row - 2, row + 3):
                for c in range(col - 2, col + 3):
                    grid[r][c] = int(max(abs(r - row), abs(c - col)) != 1)

    around_corner = [(8, i) for i in (0, 1, 2, 3, 4, 5, 7, 8)] + [(i, 8) for i in (7, 5, 4, 3, 2, 1, 0)]
    along_edges = [(side - 1 - i, 8) for i in range(7)] + [(8, side - 8 + i) for i in range(8)]
    for places in (around_corner, along_edges):
        for i, (r, c) in enumerate(places):
            grid[r][c] = _FORMAT >> i & 1
    grid[side - 8][8] = 0

    if version >= 7:
        check = version
        for _ in range(12):
            check = check << 1 ^ (0x1F25 if check >> 11 & 1 else 0)
        for i in range(18):
            r, c = i // 3, side - 11 + i % 3
            grid[r][c] = grid[c][r] = (version << 12 | check) >> i & 1
    return grid


def generate_qr_svg_data_url(text: str) -> str:
    """Encode a UTF-8 share URI into a crisp SVG QR code data URL without external dependencies."""
    version, codewords = _codewords(text.encode('utf-8'))
    grid = _patterns(version)
    side = len(grid)

    bits = (codeword >> shift & 1 for codeword in codewords for shift in range(7, -1, -1))
    upward = True
    for right in (*range(side - 1, 7, -2), 5, 3, 1):  # two columns at a time, around column 6
        for r in range(side - 1, -1, -1) if upward else range(side):
            for c in (right, right - 1):
                if grid[r][c] is None:
                    grid[r][c] = next(bits, 0) ^ (r + c + 1 & 1)
        upward = not upward

    margin = 2
    paths = []
    for y, row in enumerate(grid, margin):
        x = margin
        for dark, run in groupby(row):
            width = len(list(run))
            if dark:
                paths.append(f'M{x} {y}h{width}v1h-{width}z')
            x += width
    total = side + 2 * margin
    svg = (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {total} {total}" '
        f'width="256" height="256" shape-rendering="crispEdges">'
        f'<rect width="{total}" height="{total}" fill="#ffffff"/>'
        f'<path fill="#000000" d="{"".join(paths)}"/></svg>'
    )
    return 'data:image/svg+xml;base64,' + base64.b64encode(svg.encode('utf-8')).decode('ascii')
