"""Pure-Python offline ISO/IEC 18004 QR Code SVG generator for SlotNow tokens.

Zero external packages or network calls required. Supports Byte mode across
Versions 1..10 (Error Correction Level M and L fallback), canonical SlotNow
token payloads, HMAC-SHA256 signed verification URLs, and query parsing.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from functools import lru_cache
from urllib.parse import parse_qs, quote_plus, urlparse


# GF(256) exponential and log tables with primitive polynomial 0x11D (285).
_GF_EXP = [0] * 512
_GF_LOG = [0] * 256


def _init_gf_tables() -> None:
    val = 1
    for i in range(255):
        _GF_EXP[i] = val
        _GF_LOG[val] = i
        val <<= 1
        if val & 0x100:
            val ^= 0x11D
    for i in range(255, 512):
        _GF_EXP[i] = _GF_EXP[i - 255]


_init_gf_tables()


def _gf_mul(a: int, b: int) -> int:
    if a == 0 or b == 0:
        return 0
    return _GF_EXP[_GF_LOG[a] + _GF_LOG[b]]


def _rs_generator_poly(degree: int) -> list[int]:
    poly = [1]
    for i in range(degree):
        root = _GF_EXP[i]
        nxt = [0] * (len(poly) + 1)
        for j, coef in enumerate(poly):
            nxt[j] ^= coef
            nxt[j + 1] ^= _gf_mul(coef, root)
        poly = nxt
    return poly


def _rs_compute_ec(data: list[int], ec_count: int) -> list[int]:
    gen = _rs_generator_poly(ec_count)
    buf = list(data) + [0] * ec_count
    for i in range(len(data)):
        coef = buf[i]
        if coef != 0:
            for j in range(1, len(gen)):
                buf[i + j] ^= _gf_mul(gen[j], coef)
    return buf[len(data) :]


# (version, ec_level_name, ec_format_bits, total_codewords, ec_per_block, blocks: list[tuple[count, data_cw]])
# Covers byte payloads up to 213 bytes (V1..V10-M) and 271 bytes (V10-L).
_VERSION_SPECS = [
    (1, "M", 0b00, 26, 10, [(1, 16)]),
    (2, "M", 0b00, 44, 16, [(1, 28)]),
    (3, "M", 0b00, 70, 26, [(1, 44)]),
    (4, "M", 0b00, 100, 18, [(2, 32)]),
    (5, "M", 0b00, 134, 24, [(2, 43)]),
    (6, "M", 0b00, 172, 16, [(4, 27)]),
    (7, "M", 0b00, 196, 18, [(4, 31)]),
    (8, "M", 0b00, 242, 22, [(2, 38), (2, 39)]),
    (9, "M", 0b00, 292, 22, [(3, 36), (2, 37)]),
    (10, "M", 0b00, 346, 26, [(4, 43), (1, 44)]),
    (10, "L", 0b01, 346, 18, [(2, 68), (2, 69)]),
]

_ALIGNMENT_CENTERS = {
    1: [],
    2: [6, 18],
    3: [6, 22],
    4: [6, 26],
    5: [6, 30],
    6: [6, 34],
    7: [6, 22, 38],
    8: [6, 24, 42],
    9: [6, 26, 46],
    10: [6, 28, 50],
}

_MASK_FNS = (
    lambda r, c: (r + c) % 2 == 0,
    lambda r, c: r % 2 == 0,
    lambda r, c: c % 3 == 0,
    lambda r, c: (r + c) % 3 == 0,
    lambda r, c: ((r // 2) + (c // 3)) % 2 == 0,
    lambda r, c: ((r * c) % 2) + ((r * c) % 3) == 0,
    lambda r, c: (((r * c) % 2) + ((r * c) % 3)) % 2 == 0,
    lambda r, c: (((r + c) % 2) + ((r * c) % 3)) % 2 == 0,
)


def _format_info_bits(ec_format_bits: int, mask_id: int) -> int:
    data = ((ec_format_bits & 0x03) << 3) | (mask_id & 0x07)
    rem = data << 10
    gen = 0b10100110111
    for shift in range(4, -1, -1):
        if rem & (1 << (shift + 10)):
            rem ^= gen << shift
    raw = (data << 10) | rem
    return raw ^ 0b101010000010010


def _version_info_bits(version: int) -> int:
    """18-bit BCH(18,6) version info required by ISO/IEC 18004 for versions >= 7."""
    rem = (version & 0x3F) << 12
    gen = 0b1111100100101
    for shift in range(5, -1, -1):
        if rem & (1 << (shift + 12)):
            rem ^= gen << shift
    return ((version & 0x3F) << 12) | rem


def _select_spec(payload_len: int):
    for spec in _VERSION_SPECS:
        ver, _ec, _bits, _total, _ec_per, blocks = spec
        data_capacity = sum(cnt * cw for cnt, cw in blocks)
        # V1..V9 use 4-bit mode + 8-bit count + 4-bit terminator (~2 bytes).
        # V10+ uses 4-bit mode + 16-bit count + 4-bit terminator (~3 bytes).
        overhead = 3 if ver >= 10 else 2
        if payload_len + overhead <= data_capacity:
            return spec
    raise ValueError(f"QR payload too long ({payload_len} bytes; max 271)")


def _encode_data_codewords(payload: bytes, data_capacity: int, version: int) -> list[int]:
    bits: list[int] = []

    def push_bits(value: int, width: int) -> None:
        for shift in range(width - 1, -1, -1):
            bits.append((value >> shift) & 1)

    push_bits(0b0100, 4)  # Byte mode indicator
    char_count_bits = 16 if version >= 10 else 8
    push_bits(len(payload), char_count_bits)
    for byte_val in payload:
        push_bits(byte_val, 8)

    max_bits = data_capacity * 8
    terminator_len = min(4, max_bits - len(bits))
    bits.extend([0] * terminator_len)
    while len(bits) % 8 != 0:
        bits.append(0)

    codewords = []
    for idx in range(0, len(bits), 8):
        byte_val = 0
        for b in bits[idx : idx + 8]:
            byte_val = (byte_val << 1) | b
        codewords.append(byte_val)

    pad_bytes = (0xEC, 0x11)
    pad_idx = 0
    while len(codewords) < data_capacity:
        codewords.append(pad_bytes[pad_idx % 2])
        pad_idx += 1
    return codewords


def _build_interleaved_stream(payload: bytes):
    version, _ec_name, ec_format_bits, _total_cw, ec_per_block, blocks = _select_spec(len(payload))
    data_capacity = sum(cnt * cw for cnt, cw in blocks)
    data_cw = _encode_data_codewords(payload, data_capacity, version)

    data_blocks: list[list[int]] = []
    ec_blocks: list[list[int]] = []
    offset = 0
    for count, cw_count in blocks:
        for _ in range(count):
            blk = data_cw[offset : offset + cw_count]
            offset += cw_count
            data_blocks.append(blk)
            ec_blocks.append(_rs_compute_ec(blk, ec_per_block))

    stream: list[int] = []
    max_data_len = max(len(b) for b in data_blocks)
    for idx in range(max_data_len):
        for blk in data_blocks:
            if idx < len(blk):
                stream.append(blk[idx])
    for idx in range(ec_per_block):
        for ec_blk in ec_blocks:
            stream.append(ec_blk[idx])
    return version, ec_format_bits, stream


def _place_finder_and_separators(matrix: list[list[int]], fixed: list[list[bool]], top: int, left: int, size: int) -> None:
    for dr in range(-1, 8):
        for dc in range(-1, 8):
            r, c = top + dr, left + dc
            if not (0 <= r < size and 0 <= c < size):
                continue
            fixed[r][c] = True
            if 0 <= dr <= 6 and 0 <= dc <= 6:
                is_dark = (
                    dr in (0, 6)
                    or dc in (0, 6)
                    or (2 <= dr <= 4 and 2 <= dc <= 4)
                )
                matrix[r][c] = 1 if is_dark else 0
            else:
                matrix[r][c] = 0


def _place_alignment_pattern(matrix: list[list[int]], fixed: list[list[bool]], center_r: int, center_c: int) -> None:
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            if fixed[center_r + dr][center_c + dc]:
                return
    for dr in range(-2, 3):
        for dc in range(-2, 3):
            r, c = center_r + dr, center_c + dc
            fixed[r][c] = True
            matrix[r][c] = 1 if (abs(dr) == 2 or abs(dc) == 2 or (dr == 0 and dc == 0)) else 0


def _place_version_info(matrix: list[list[int]], fixed: list[list[bool]], size: int, version: int) -> None:
    """Place the two 6x3 version information blocks required for versions >= 7."""
    if version < 7:
        return
    bits = _version_info_bits(version)
    for i in range(18):
        bit = (bits >> i) & 1
        a = i // 3
        b = size - 11 + (i % 3)
        matrix[a][b] = bit
        fixed[a][b] = True
        matrix[b][a] = bit
        fixed[b][a] = True


def _reserve_and_draw_format(matrix: list[list[int]], fixed: list[list[bool]], size: int, fmt_bits: int, reserve_only: bool) -> None:
    coords_a = [
        (8, 0), (8, 1), (8, 2), (8, 3), (8, 4), (8, 5), (8, 7), (8, 8),
        (7, 8), (5, 8), (4, 8), (3, 8), (2, 8), (1, 8), (0, 8),
    ]
    coords_b = (
        [(size - 1 - i, 8) for i in range(7)]
        + [(8, size - 8 + i) for i in range(8)]
    )
    for idx in range(15):
        bit = (fmt_bits >> (14 - idx)) & 1
        r1, c1 = coords_a[idx]
        r2, c2 = coords_b[idx]
        if reserve_only:
            fixed[r1][c1] = True
            fixed[r2][c2] = True
        else:
            matrix[r1][c1] = bit
            matrix[r2][c2] = bit


def _penalty_score(matrix: list[list[int]]) -> int:
    size = len(matrix)
    score = 0

    for is_col in (False, True):
        for a in range(size):
            run_color = -1
            run_len = 0
            for b in range(size):
                val = matrix[b][a] if is_col else matrix[a][b]
                if val == run_color:
                    run_len += 1
                else:
                    if run_len >= 5:
                        score += 3 + (run_len - 5)
                    run_color = val
                    run_len = 1
            if run_len >= 5:
                score += 3 + (run_len - 5)

    for r in range(size - 1):
        for c in range(size - 1):
            v = matrix[r][c]
            if v == matrix[r][c + 1] == matrix[r + 1][c] == matrix[r + 1][c + 1]:
                score += 3

    pat_a = [1, 0, 1, 1, 1, 0, 1, 0, 0, 0, 0]
    pat_b = [0, 0, 0, 0, 1, 0, 1, 1, 1, 0, 1]
    for r in range(size):
        row_vals = matrix[r]
        col_vals = [matrix[k][r] for k in range(size)]
        for c in range(size - 10):
            if row_vals[c : c + 11] == pat_a or row_vals[c : c + 11] == pat_b:
                score += 40
            if col_vals[c : c + 11] == pat_a or col_vals[c : c + 11] == pat_b:
                score += 40

    dark = sum(sum(row) for row in matrix)
    total = size * size
    pct = (dark * 100) / total
    prev_mult = int(pct // 5) * 5
    next_mult = prev_mult + 5
    score += min(abs(prev_mult - 50) // 5, abs(next_mult - 50) // 5) * 10
    return score


def build_qr_matrix(text: str) -> list[list[int]]:
    payload = text.encode("utf-8")
    version, ec_format_bits, stream = _build_interleaved_stream(payload)
    size = 17 + 4 * version

    base = [[0] * size for _ in range(size)]
    fixed = [[False] * size for _ in range(size)]

    _place_finder_and_separators(base, fixed, 0, 0, size)
    _place_finder_and_separators(base, fixed, 0, size - 7, size)
    _place_finder_and_separators(base, fixed, size - 7, 0, size)

    # Alignment patterns (placed before timing patterns so middle-edge patterns at row/col 6 are not skipped)
    centers = _ALIGNMENT_CENTERS.get(version, [])
    for cr in centers:
        for cc in centers:
            _place_alignment_pattern(base, fixed, cr, cc)

    # Timing patterns
    for idx in range(8, size - 8):
        bit = 1 if idx % 2 == 0 else 0
        if not fixed[6][idx]:
            base[6][idx] = bit
            fixed[6][idx] = True
        if not fixed[idx][6]:
            base[idx][6] = bit
            fixed[idx][6] = True

    # Dark module, format info, and version info (V7+)
    base[size - 8][8] = 1
    fixed[size - 8][8] = True
    _reserve_and_draw_format(base, fixed, size, 0, reserve_only=True)
    _place_version_info(base, fixed, size, version)

    # Place data + EC bits in zig-zag order
    bit_idx = 0
    total_bits = len(stream) * 8
    upward = True
    col = size - 1
    while col > 0:
        if col == 6:
            col -= 1
        row_range = range(size - 1, -1, -1) if upward else range(size)
        for row in row_range:
            for c in (col, col - 1):
                if not fixed[row][c]:
                    if bit_idx < total_bits:
                        byte_val = stream[bit_idx >> 3]
                        bit = (byte_val >> (7 - (bit_idx & 7))) & 1
                        base[row][c] = bit
                        bit_idx += 1
                    else:
                        base[row][c] = 0
        upward = not upward
        col -= 2

    best_matrix = None
    best_score = 10**9
    for mask_id, mask_fn in enumerate(_MASK_FNS):
        candidate = [row[:] for row in base]
        for r in range(size):
            for c in range(size):
                if not fixed[r][c] and mask_fn(r, c):
                    candidate[r][c] ^= 1
        fmt_bits = _format_info_bits(ec_format_bits, mask_id)
        _reserve_and_draw_format(candidate, fixed, size, fmt_bits, reserve_only=False)
        score = _penalty_score(candidate)
        if score < best_score:
            best_score = score
            best_matrix = candidate

    assert best_matrix is not None
    return best_matrix


def is_local_url(url: str) -> bool:
    """Return True if a URL points to localhost or loopback interfaces."""
    raw = (url or "").strip().lower()
    if not raw:
        return True
    try:
        parsed = urlparse(raw if "://" in raw else f"http://{raw}")
        host = (parsed.hostname or "").lower()
    except ValueError:
        return True
    if not host:
        return True
    return host in ("localhost", "127.0.0.1", "0.0.0.0", "::1") or host.endswith(".local")


def compute_qr_signature(
    booking_ref: str,
    center_id: int | str,
    qr_token: str,
    secret_key: str,
) -> str:
    """Compute a compact, URL-safe HMAC-SHA256 verification digest."""
    key_bytes = (secret_key or "slotnow-dev-key").encode("utf-8")
    msg = f"{(booking_ref or '').strip().upper()}|{str(center_id or '').strip()}|{(qr_token or '').strip()}".encode("utf-8")
    return hmac.new(key_bytes, msg, hashlib.sha256).hexdigest()[:12]


def build_signed_pass_key(
    booking_ref: str,
    center_id: int | str,
    qr_token: str,
    secret_key: str,
) -> str:
    """Return '<qr_token>.<hmac12>' verification token for mobile QR URLs."""
    tok = (qr_token or "").strip()
    if not tok:
        return ""
    sig = compute_qr_signature(booking_ref, center_id, tok, secret_key)
    return f"{tok}.{sig}"


def verify_signed_pass_key(
    provided_key: str,
    booking_ref: str,
    center_id: int | str,
    stored_qr_token: str,
    secret_key: str,
) -> bool:
    """Validate that provided verification parameter k matches both stored qr_token and HMAC signature."""
    raw = (provided_key or "").strip()
    expected_tok = (stored_qr_token or "").strip()
    if not raw or not expected_tok or "." not in raw:
        return False
    tok_part, sig_part = raw.rsplit(".", 1)
    if not hmac.compare_digest(tok_part, expected_tok):
        return False
    expected_sig = compute_qr_signature(booking_ref, center_id, expected_tok, secret_key)
    return hmac.compare_digest(sig_part.lower(), expected_sig.lower())


def build_token_qr_payload(booking_ref: str, token_number: str, center_id: int | str) -> str:
    """Builds a compact, customer-safe deterministic QR payload for a SlotNow pass."""
    ref_clean = (booking_ref or "").strip().upper()
    tok_clean = (token_number or "").strip().upper()
    cid_clean = str(center_id or "").strip()
    return f"SLOTNOW|REF:{ref_clean}|TOKEN:{tok_clean}|CID:{cid_clean}"


def build_mobile_qr_url(
    booking_ref: str,
    token_number: str,
    center_id: int | str,
    base_url: str = "",
    qr_token: str = "",
    secret_key: str = "",
) -> str:
    """Build a mobile-camera-scannable /pass/verify HTTPS URL with signed verification token."""
    ref_clean = quote_plus((booking_ref or "").strip().upper())
    tok_clean = quote_plus((token_number or "").strip().upper())
    cid_clean = quote_plus(str(center_id or "").strip())
    k_val = build_signed_pass_key(booking_ref, center_id, qr_token, secret_key) if (qr_token and secret_key) else ""
    k_param = f"&k={quote_plus(k_val)}" if k_val else ""

    path_full = f"/pass/verify?ref={ref_clean}&token={tok_clean}&cid={cid_clean}{k_param}"
    path_signed = f"/pass/verify?ref={ref_clean}&cid={cid_clean}{k_param}"
    path_short = f"/pass/verify?ref={ref_clean}{k_param}"

    base = (base_url or "").strip().rstrip("/")
    for p in (path_full, path_signed, path_short):
        candidate = f"{base}{p}" if base else p
        if len(candidate.encode("utf-8")) <= 268:
            return candidate
    return f"{base}/pass/verify?ref={ref_clean}" if base else f"/pass/verify?ref={ref_clean}"


def extract_qr_url_params(raw_input: str) -> dict[str, str]:
    """Extract ref, token, cid, and signed key k from a scanned QR URL or payload."""
    text = (raw_input or "").strip()
    out = {"ref": "", "token": "", "cid": "", "k": ""}
    if not text:
        return out
    if "://" in text or "/pass/verify" in text or "ref=" in text.lower() or "k=" in text.lower():
        try:
            parsed = urlparse(text if "://" in text or text.startswith("/") else f"/{text.lstrip('/')}")
            qs = parse_qs(parsed.query)
            out["ref"] = (qs.get("ref") or qs.get("r") or [""])[0].strip().upper()
            out["token"] = (qs.get("token") or qs.get("t") or [""])[0].strip().upper()
            out["cid"] = (qs.get("cid") or qs.get("c") or [""])[0].strip()
            out["k"] = (qs.get("k") or [""])[0].strip()
            return out
        except (ValueError, TypeError):
            pass
    ref_match = re.search(r"REF:([A-Za-z0-9-]+)", text, re.IGNORECASE)
    tok_match = re.search(r"TOKEN:([A-Za-z0-9-]+)", text, re.IGNORECASE)
    cid_match = re.search(r"CID:(\d+)", text, re.IGNORECASE)
    if ref_match:
        out["ref"] = ref_match.group(1).strip().upper()
    if tok_match:
        out["token"] = tok_match.group(1).strip().upper()
    if cid_match:
        out["cid"] = cid_match.group(1).strip()
    return out


def parse_token_lookup_query(raw_input: str) -> tuple[str, int | None]:
    """Parses mobile QR URLs, raw QR text, booking references, or token numbers into (lookup_code, optional_center_id)."""
    text = (raw_input or "").strip()
    if not text:
        return "", None

    params = extract_qr_url_params(text)
    cid = int(params["cid"]) if params["cid"].isdigit() else None
    if params["ref"]:
        return params["ref"], cid
    if params["token"]:
        return params["token"], cid
    return text.upper(), None


@lru_cache(maxsize=512)
def render_qr_svg(
    text: str,
    size_px: int = 128,
    fg_color: str = "#111113",
    bg_color: str = "#FFFFFF",
    quiet_zone: int = 4,
) -> str:
    """Renders a high-contrast ISO-compliant SVG QR matrix with 4-module quiet zone."""
    matrix = build_qr_matrix(text)
    n = len(matrix)
    vb = n + quiet_zone * 2
    paths: list[str] = []
    for r, row in enumerate(matrix):
        c = 0
        while c < n:
            if row[c]:
                start = c
                while c < n and row[c]:
                    c += 1
                width = c - start
                paths.append(f"M{start + quiet_zone} {r + quiet_zone}h{width}v1h-{width}z")
            else:
                c += 1
    d_attr = "".join(paths)
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {vb} {vb}" '
        f'width="{size_px}" height="{size_px}" role="img" aria-label="Token QR Code" '
        f'shape-rendering="crispEdges" style="display:block;max-width:100%;height:auto;background:{bg_color};border-radius:8px;">'
        f'<rect width="{vb}" height="{vb}" fill="{bg_color}"/>'
        f'<path d="{d_attr}" fill="{fg_color}"/>'
        f"</svg>"
    )


def attach_token_qr(
    item: dict,
    size_px: int = 112,
    fg_color: str = "#111113",
    base_url: str = "",
    secret_key: str = "",
) -> dict:
    """Attaches customer-safe qr_payload, mobile signed qr_verify_url, and scannable qr_svg onto an appointment/pass dict."""
    booking_ref = item.get("booking_ref") or f"APT-{item.get('id', '')}"
    token_number = item.get("token_number") or booking_ref
    center_id = item.get("center_id") or ""
    qr_token = item.get("qr_token") or ""
    payload = build_token_qr_payload(booking_ref, token_number, center_id)
    verify_url = build_mobile_qr_url(
        booking_ref,
        token_number,
        center_id,
        base_url=base_url,
        qr_token=qr_token,
        secret_key=secret_key,
    )
    item["qr_payload"] = payload
    item["qr_verify_url"] = verify_url
    item["qr_svg"] = render_qr_svg(verify_url, size_px=size_px, fg_color=fg_color)
    return item
