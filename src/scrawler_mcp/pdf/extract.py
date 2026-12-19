"""Extract reviewable text and figure locations from local PDFs."""

import csv
import io
import os
import re
import shutil
import subprocess
import unicodedata
from collections import defaultdict
from pathlib import Path
from statistics import median

import pymupdf as pdf
from PIL import Image, ImageChops, ImageDraw, ImageStat


MATH_FONT = re.compile(r"math|symbol|cm(?:mi|sy|ex)\d|msam|msbm|stix", re.I)
MATH_MARK = re.compile(r"[=<>≤≥≈≠+−±×÷∕∑∏∫√∂^_⁰-⁹₀-₉]")
FORMULA_STRUCTURE = re.compile(r"[∑∏∫√∮⎛-⎟⎡-⎦⎧-⎭]")


def _bounds(rect):
    return [round(value, 3) for value in rect]


def _relative(path, work):
    return path.relative_to(work).as_posix()


def save_review_crop(work, page, item, name):
    """Save a crop from the source preview using a safe caller-supplied ID."""
    if not re.fullmatch(r"[\w-]+", name):
        raise ValueError(f"Invalid review crop name: {name}")
    work = Path(work)
    target = work / "pdf-assets" / f"{name}.png"
    with Image.open(work / page["preview"]) as preview:
        _crop(preview, page, item.get("review_bbox", item["bbox"]), 8).save(
            target
        )
    return _relative(target, work)


def _crop(image, page, bounds, padding=0):
    x0, y0, x1, y1 = bounds
    sx, sy = image.width / page["width"], image.height / page["height"]
    return image.crop((
        max(0, int((x0 - padding) * sx)),
        max(0, int((y0 - padding) * sy)),
        min(image.width, int((x1 + padding) * sx + 1)),
        min(image.height, int((y1 + padding) * sy + 1)),
    ))


def _needs_review(item, reason):
    reasons = item.setdefault("review_reasons", [])
    if reason not in reasons:
        reasons.append(reason)


def _bad_unicode(text):
    return any(
        c in "\ufffd\x00" or unicodedata.category(c) == "Co" for c in text
    )


def _covers(rect, other, fraction=0.9):
    return (
        other.get_area() > 0
        and (rect & other).get_area() >= fraction * other.get_area()
    )


def _overlap_x(a, b):
    return min(a.x1, b.x1) - max(a.x0, b.x0)


def _padded(rect, padding):
    return rect + (-padding, -padding, padding, padding)


def _native_text(page):
    flags = (
        pdf.TEXTFLAGS_DICT
        & ~pdf.TEXT_PRESERVE_IMAGES
        & ~pdf.TEXT_CID_FOR_UNKNOWN_UNICODE
    )
    transform = page.rotation_matrix
    result = []
    for block_number, block in enumerate(
        page.get_text("dict", flags=flags)["blocks"], 1
    ):
        for line_number, line in enumerate(block.get("lines", []), 1):
            spans = []
            for span in line["spans"]:
                spans.append({
                    "text": span["text"],
                    "bbox": _bounds(pdf.Rect(span["bbox"]) * transform),
                    "font": span["font"],
                    "size": round(span["size"], 3),
                    "flags": span["flags"],
                    "origin": _bounds(pdf.Point(span["origin"]) * transform),
                })
            text = "".join(span["text"] for span in spans).strip()
            rect = (pdf.Rect(line["bbox"]) * transform) & page.rect
            if not text or rect.is_empty:
                continue
            item = {
                "kind": "text",
                "text": text,
                "bbox": _bounds(rect),
                "source": "pdf",
                "block": block_number,
                "line": line_number,
                "spans": spans,
            }
            if _bad_unicode(text):
                _needs_review(
                    item,
                    "PDF text contains an unmapped glyph. Read the source crop.",
                )
            a, b = (
                pdf.Point(0, 0) * transform,
                pdf.Point(line["dir"]) * transform,
            )
            if abs(b.y - a.y) > 0.2 or b.x < a.x:
                _needs_review(
                    item,
                    "Text direction differs from ordinary horizontal reading order.",
                )
            math_font = any(MATH_FONT.search(span["font"]) for span in spans)
            visible_spans = [span for span in spans if span["text"].strip()]
            baselines = [span["origin"][1] for span in visible_spans]
            shifted = any(
                span["flags"] & pdf.TEXT_FONT_SUPERSCRIPT
                for span in visible_spans
            ) or max(baselines) - min(baselines) > max(
                1.4, median(s["size"] for s in visible_spans) * 0.16
            )
            if shifted:
                _needs_review(
                    item,
                    "Raised or lowered spans may encode a script, limit, or another layout-dependent symbol.",
                )
            if math_font or FORMULA_STRUCTURE.search(text):
                _needs_review(
                    item,
                    "A mathematical font or operator may require transcription from the visual formula.",
                )
            if not any(
                prev["text"] == text
                and _covers(pdf.Rect(prev["bbox"]), rect, 0.95)
                for prev in result
            ):
                result.append(item)
    return result


def _tesseract():
    binary = shutil.which("tesseract")
    if binary:
        return binary
    for envvar, relative in (
        ("ProgramFiles", "Tesseract-OCR"),
        ("ProgramFiles(x86)", "Tesseract-OCR"),
        ("LOCALAPPDATA", "Programs/Tesseract-OCR"),
    ):
        if os.environ.get(envvar):
            candidate = Path(os.environ[envvar]) / relative / "tesseract.exe"
            if candidate.is_file():
                return str(candidate)
    return None


def _ocr_lines(page, image_path, lang):
    binary = _tesseract()
    if not binary:
        return (
            [],
            "Local Tesseract was not found. Supply a text layer or transcribe this page from the preview.",
        )
    try:
        process = subprocess.run(
            [
                binary,
                str(image_path),
                "stdout",
                "-l",
                lang,
                "--psm",
                "3",
                "tsv",
            ],
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=90,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return [], f"Local OCR could not finish: {exc}."
    if process.returncode:
        detail = " ".join(process.stderr.split())[:350]
        return (
            [],
            f"Local OCR failed for language '{lang}': {detail or process.returncode}.",
        )
    words = defaultdict(list)
    with Image.open(image_path) as image:
        sx, sy = page.rect.width / image.width, page.rect.height / image.height
    fields = {
        "level",
        "block_num",
        "par_num",
        "line_num",
        "left",
        "top",
        "width",
        "height",
        "conf",
        "text",
    }
    reader = csv.DictReader(
        io.StringIO(process.stdout), delimiter="\t", quoting=csv.QUOTE_NONE
    )
    if not fields.issubset(reader.fieldnames or []):
        return [], "Local OCR returned no usable TSV results."
    try:
        for row in reader:
            if row["level"] != "5" or not str(row["text"] or "").strip():
                continue
            x, y, width, height = (
                int(row[key]) for key in ("left", "top", "width", "height")
            )
            rect = (
                pdf.Rect(x * sx, y * sy, (x + width) * sx, (y + height) * sy)
                & page.rect
            )
            if rect.is_empty:
                continue
            words[row["block_num"], row["par_num"], row["line_num"]].append({
                "text": row["text"],
                "bbox": _bounds(rect),
                "confidence": float(row["conf"]),
            })
    except (ValueError, TypeError, KeyError):
        return (
            [],
            "Local OCR returned malformed word positions or confidence scores.",
        )
    result = []
    blocks = {}
    for (block, para, line), group in words.items():
        rect = pdf.Rect(group[0]["bbox"])
        for word in group[1:]:
            rect |= pdf.Rect(word["bbox"])
        confidence = min(word["confidence"] for word in group)
        text = " ".join(word["text"] for word in group)
        item = {
            "kind": "text",
            "text": text,
            "bbox": _bounds(rect),
            "source": "ocr",
            "block": blocks.setdefault((block, para), len(blocks) + 1),
            "line": int(line),
            "confidence": round(confidence, 2),
            "words": group,
        }
        if confidence < 80 or _bad_unicode(text):
            _needs_review(
                item,
                f"OCR has uncertain words (minimum confidence {confidence:.0f}%).",
            )
        if MATH_MARK.search(text) or FORMULA_STRUCTURE.search(text):
            _needs_review(
                item,
                "OCR cannot reliably preserve formula structure. Read the visual formula.",
            )
        result.append(item)
    return result, None


def _axis_line(segment):
    if segment[0] != "l":
        return False
    a, b = segment[1:]
    return abs(a.x - b.x) < 0.5 or abs(a.y - b.y) < 0.5


def _plain_rectangle(path, rect):
    segments = path["items"]
    if len(segments) == 1 and segments[0][0] == "re":
        return True
    if len(segments) == 1 and segments[0][0] == "qu":
        quad = segments[0][1]
        return quad.is_rectangular and abs(quad.ul.y - quad.ur.y) < 0.5
    if len(segments) not in (3, 4) or not all(
        _axis_line(seg) for seg in segments
    ):
        return False
    if len(segments) == 3 and not (
        path.get("closePath") or path["type"] in ("f", "fs")
    ):
        return False
    ends = {
        (round(point.x, 1), round(point.y, 1))
        for seg in segments
        for point in seg[1:]
    }
    corners = {
        (round(x, 1), round(y, 1))
        for x in (rect.x0, rect.x1)
        for y in (rect.y0, rect.y1)
    }
    return ends == corners and all(
        a[2] == b[1] for a, b in zip(segments, segments[1:])
    )


def _fraction_rule(rect, items):
    if rect.height > 2.5 or not 4 <= rect.width <= 160:
        return False
    before, after = [], []
    for item in items:
        text_rect = pdf.Rect(item["bbox"])
        if (
            _overlap_x(rect, text_rect)
            < min(rect.width, text_rect.width) * 0.65
        ):
            continue
        if text_rect.width > rect.width * 1.6 or len(item["text"]) > 40:
            continue
        center = (text_rect.y0 + text_rect.y1) / 2
        if center < rect.y0 and -3 < rect.y0 - text_rect.y1 < 9:
            before.append(item)
        if center > rect.y1 and -3 < text_rect.y0 - rect.y1 < 9:
            after.append(item)
    if not before or not after:
        return False
    candidate = rect
    for item in before + after:
        candidate |= pdf.Rect(item["bbox"])
    for item in before + after:
        _needs_review(
            item, "Neighboring text spans straddle a possible fraction rule."
        )
        item["review_bbox"] = _bounds(
            pdf.Rect(item.get("review_bbox", item["bbox"])) | candidate
        )
    return True


def _expand_math_crops(items):
    for item in items:
        if not FORMULA_STRUCTURE.search(item["text"]):
            continue
        rect = pdf.Rect(item["bbox"])
        candidate = rect
        for other in items:
            fragment = pdf.Rect(other["bbox"])
            if other is item or fragment.width > 40 or len(other["text"]) > 14:
                continue
            gap = max(rect.y0 - fragment.y1, fragment.y0 - rect.y1)
            if (
                -min(rect.height, fragment.height) * 0.6 <= gap <= 9
                and _overlap_x(rect, fragment) > -6
            ):
                _needs_review(
                    other,
                    "This nearby fragment may belong to a displayed formula.",
                )
                candidate = candidate | fragment
        item["review_bbox"] = _bounds(
            pdf.Rect(item.get("review_bbox", item["bbox"])) | candidate
        )


def _connected_rects(entries, gap):
    """Group neighboring visual primitives while leaving distant figures apart."""
    groups = []
    for rect, kind in sorted(entries, key=lambda entry: entry[0].x0):
        expanded = _padded(rect, gap)
        connected = [
            idx
            for idx, (bounds, _) in enumerate(groups)
            if expanded.intersects(bounds)
        ]
        parts = [(rect, kind)]
        for idx in reversed(connected):
            bounds, neighbors = groups.pop(idx)
            rect |= bounds
            parts.extend(neighbors)
        groups.append((rect, parts))
    return groups


def _bar_groups(fills, page_area):
    fills = [
        r
        for r in fills
        if r.width >= 5 and r.height >= 10 and r.get_area() < page_area * 0.1
    ]
    groups = []
    for rect in sorted(fills, key=lambda rect: rect.x0):
        for group in groups:
            first, last = group[0], group[-1]
            if (
                abs(rect.y1 - first.y1) <= 2.5
                and 0.55 < rect.width / first.width < 1.8
                and -1.0 <= rect.x0 - last.x1 < first.width * 3
            ):
                group.append(rect)
                break
        else:
            groups.append([rect])
    result = []
    for group in groups:
        heights = [bar.height for bar in group]
        if len(group) >= 3 and max(heights) - min(heights) >= 6:
            rect = pdf.Rect(group[0])
            for bar in group[1:]:
                rect |= bar
            result.append((rect, "bars"))
    return result


def _vector_figures(page, texts):
    axes, decorations, fills, entries = [], [], [], []
    for path in page.get_drawings():
        rect = pdf.Rect(path["rect"])
        if path["items"] and all(seg[0] == "re" for seg in path["items"]):
            rectangles = [seg[1] for seg in path["items"]]
        elif _plain_rectangle(path, rect):
            rectangles = [rect]
        else:
            rectangles = []
        if rectangles:
            for r in rectangles:
                visual = (r * page.rotation_matrix) & page.rect
                if not visual.is_empty and not _fraction_rule(visual, texts):
                    decorations.append(visual)
                    if "f" in path["type"]:
                        fills.append(visual)
            continue
        if path["items"] and all(
            seg[0] in ("re", "qu") for seg in path["items"]
        ):
            continue
        stroke = max((path.get("width") or 0) / 2, 0.35)
        rect = rect * page.rotation_matrix
        rect = _padded(rect, stroke) & page.rect
        if rect.is_empty or max(rect.width, rect.height) < 4:
            continue
        if _fraction_rule(rect, texts):
            continue
        if all(_axis_line(seg) for seg in path["items"]):
            axes.append(rect)
        else:
            entries.append((rect, "curve"))
    # Ignore an ordinary underline, separator, or border. Connected axes can
    # establish the region for a line or bar plot.
    for rect in axes:
        if (
            rect.width > page.rect.width * 0.85
            or rect.height > page.rect.height * 0.85
        ):
            continue
        entries.append((rect, "axis"))
    entries += _bar_groups(fills, page.rect.get_area())
    result = []
    for rect, parts in _connected_rects(entries, 5):
        curves = [r for r, kind in parts if kind == "curve"]
        if (
            len(curves) >= 5
            and rect.width >= 30
            and rect.height < 30
            and max(max(r.width, r.height) for r in curves) < 24
        ):
            result.append((rect, "outline"))
            continue
        if min(rect.width, rect.height) < 14:
            continue
        if curves or any(kind == "bars" for _, kind in parts):
            result.append((rect, "vector"))
            continue
        tall = [
            r for r, _ in parts if r.height > 14 and r.height > r.width * 3
        ]
        wide = [r for r, _ in parts if r.width > 14 and r.width > r.height * 3]
        enclosed_bars = [
            r
            for r in decorations
            if _covers(_padded(rect, 3), r)
            and r.width >= 6
            and r.height >= 9
            and r.get_area() < rect.get_area() * 0.4
        ]
        # Orthogonal paths alone can also be tables or formatting. Keep the
        # candidate available for review when no data marks establish a chart.
        if (tall and wide) or (
            len(parts) == 1 and min(rect.width, rect.height) >= 25
        ):
            result.append((
                rect,
                "vector" if len(enclosed_bars) >= 2 else "orthogonal",
            ))
    rectangles = [
        r
        for r in decorations
        if not any(
            kind == "vector" and _covers(bounds, r) for bounds, kind in result
        )
    ]
    return result, rectangles


def _raster_regions(page):
    result = []
    flat = {}
    for image in page.get_image_info(xrefs=True):
        rect = (pdf.Rect(image["bbox"]) * page.rotation_matrix) & page.rect
        if rect.is_empty:
            continue
        xref = image["xref"]
        if xref and xref not in flat:
            flat[xref] = False
            info = page.parent.extract_image(xref)
            if info and info.get("image"):
                try:
                    with Image.open(io.BytesIO(info["image"])) as source:
                        source.thumbnail((80, 80))
                        flat[xref] = (
                            max(ImageStat.Stat(source.convert("RGB")).stddev)
                            < 4
                        )
                except OSError:
                    pass
        if not flat.get(xref):
            result.append(rect)
    return result


def _raster_figures(image, page_data, regions):
    result = []
    for rect in regions:
        if min(rect.width, rect.height) < 9:
            continue
        patch = _crop(image, page_data, rect)
        if max(ImageStat.Stat(patch.convert("RGB")).stddev) < 5:
            continue
        gray = patch.convert("L")
        gray.thumbnail((180, 190))
        rows = [
            sum(gray.crop((0, y, gray.width, y + 1)).histogram()[:150])
            for y in range(gray.height)
        ]
        hits = [
            gray.width * 0.09 < amount < gray.width * 0.8 for amount in rows
        ]
        bands = sum(
            hit and (y == 0 or not hits[y - 1]) for y, hit in enumerate(hits)
        )
        has_text_bands = rect.width >= page_data["width"] * 0.45 and bands >= 5
        result.append((
            rect,
            "raster-with-possible-text" if has_text_bands else "raster",
        ))
    return result


def _scan_residual(image, page_data, texts):
    # OCR boxes cover recognized words. Residual marks may be figures or
    # missed text. Coarse tiles provide review crops without guessing which.
    gray = image.convert("L")
    gray.thumbnail((480, 600))
    sx, sy = gray.width / page_data["width"], gray.height / page_data["height"]
    draw = ImageDraw.Draw(gray)
    for item in texts:
        x0, y0, x1, y1 = _padded(pdf.Rect(item["bbox"]), 2)
        draw.rectangle(
            (int(x0 * sx), int(y0 * sy), int(x1 * sx), int(y1 * sy)), fill=255
        )
    entries = []
    tile = 10
    for y in range(tile, gray.height - tile * 2, tile):
        for x in range(tile, gray.width - tile * 2, tile):
            hist = gray.crop((x, y, x + tile, y + tile)).histogram()
            if sum(hist[:162]) >= tile * tile * 0.075:
                entries.append((
                    pdf.Rect(x / sx, y / sy, (x + tile) / sx, (y + tile) / sy),
                    "scan-residual",
                ))
    return [
        (rect, "scan-residual")
        for rect, parts in _connected_rects(entries, 5)
        if len(parts) >= 3
    ]


def _looks_blank(image):
    gray = image.convert("L")
    gray.thumbnail((120, 180))
    background = Image.new("L", gray.size, gray.getpixel((0, 0)))
    # Uniform fills are page decoration. Faint or tiny rendered content gets
    # a preview for review when no extraction item accounts for it.
    return ImageChops.difference(gray, background).getextrema()[1] < 9


def _reading_order(items, page_data):
    def geometric(item):
        x, y = item["bbox"][:2]
        return y, x

    texts = [item for item in items if item["kind"] == "text"]
    width = page_data["width"]
    # Test candidate gutters around the middle of the page. A heading can
    # span the gutter above the parallel columns.
    for fraction in (0.5, 0.4, 0.6):
        gutter = width * fraction
        left = [i for i in texts if i["bbox"][2] < gutter - 5]
        right = [i for i in texts if i["bbox"][0] > gutter + 5]
        if min(len(left), len(right)) < 2:
            continue
        top = max(
            min(i["bbox"][1] for i in left), min(i["bbox"][1] for i in right)
        )
        bottom = min(
            max(i["bbox"][3] for i in left), max(i["bbox"][3] for i in right)
        )
        if bottom - top <= 13:
            continue
        middle = [
            i for i in items if i["bbox"][3] > top and i["bbox"][1] < bottom
        ]
        if any(i["bbox"][0] < gutter < i["bbox"][2] for i in middle):
            continue
        before = [i for i in items if i["bbox"][3] <= top]
        after = [i for i in items if i["bbox"][1] >= bottom]
        _needs_review(
            page_data,
            "Parallel text columns or table cells were detected. Verify the reading order.",
        )
        return (
            sorted(before, key=geometric)
            + sorted(
                (i for i in middle if i["bbox"][2] <= gutter), key=geometric
            )
            + sorted(
                (i for i in middle if i["bbox"][2] > gutter), key=geometric
            )
            + sorted(after, key=geometric)
        )
    return sorted(items, key=geometric)


def extract_pdf(path, work, *, ocr="auto", ocr_lang="rus+eng"):
    """Return page and line metadata and write previews and source crops in work."""
    if ocr not in {"auto", "never", "always"}:
        raise ValueError("OCR mode must be auto, never, or always.")
    if not re.fullmatch(r"[\w.+-]+", ocr_lang) or ocr_lang.startswith("-"):
        raise ValueError(
            "OCR language must be a Tesseract language code or codes joined with '+'."
        )
    path, work = Path(path), Path(work)
    assets = work / "pdf-assets"
    assets.mkdir(parents=True, exist_ok=True)
    pages = []
    with pdf.open(path) as document:
        if (
            not document.is_pdf
            or document.needs_pass
            or not document.page_count
        ):
            raise ValueError(
                f"A readable, unlocked PDF with at least one page is required: {path}"
            )
        for page in document:
            number = page.number + 1
            prefix = f"page-{number:03d}"
            preview = assets / f"{prefix}.png"
            dpi = max(
                18,
                min(
                    144,
                    int(4096 * 72 / max(page.rect.width, page.rect.height)),
                ),
            )
            page.get_pixmap(dpi=dpi, alpha=False).save(str(preview))
            page_data = {
                "page": number,
                "width": page.rect.width,
                "height": page.rect.height,
                "preview": _relative(preview, work),
                "crop": _relative(preview, work),
            }
            texts = _native_text(page)
            raster = _raster_regions(page)
            area = page.rect.get_area()
            scan = (
                any(rect.get_area() >= area * 0.52 for rect in raster)
                or sum(rect.get_area() for rect in raster) >= area * 0.72
            )
            if ocr == "always" or (ocr == "auto" and (scan or not texts)):
                with Image.open(preview) as image:
                    has_visual_content = not _looks_blank(image)
                if has_visual_content and (
                    ocr == "always" or raster or not texts
                ):
                    ocr_image = assets / f"{prefix}-ocr.png"
                    dpi = max(
                        24,
                        min(
                            260,
                            int(
                                5200
                                * 72
                                / max(page.rect.width, page.rect.height)
                            ),
                        ),
                    )
                    page.get_pixmap(dpi=dpi, alpha=False).save(str(ocr_image))
                    recognized, error = _ocr_lines(page, ocr_image, ocr_lang)
                    if error and (ocr == "always" or scan or not texts):
                        _needs_review(page_data, error)
                    for item in recognized:
                        rect = pdf.Rect(item["bbox"])
                        if any(
                            _covers(_padded(pdf.Rect(t["bbox"]), 3), rect, 0.6)
                            and not _bad_unicode(t["text"])
                            for t in texts
                        ):
                            continue
                        item["block"] += max(
                            (
                                t["block"]
                                for t in texts
                                if t["source"] == "pdf"
                            ),
                            default=0,
                        )
                        texts.append(item)
            if scan:
                _needs_review(
                    page_data,
                    "A page-sized raster can contain text and figures. Verify OCR completeness and figure locations against the preview.",
                )
            vectors, decorations = _vector_figures(page, texts)
            with Image.open(preview) as image:
                regions = vectors + (
                    _scan_residual(image, page_data, texts)
                    if scan and texts
                    else []
                )
                if not scan:
                    regions.extend(_raster_figures(image, page_data, raster))
                figures = []
                for rect, parts in _connected_rects(regions, 4):
                    kinds = sorted({kind for _, kind in parts})
                    filename = (
                        assets / f"{prefix}-figure-{len(figures) + 1:02d}.png"
                    )
                    _crop(image, page_data, rect, 3).save(filename)
                    figure = {
                        "kind": "figure",
                        "bbox": _bounds(rect),
                        "file": _relative(filename, work),
                        "crop": _relative(filename, work),
                        "source": "+".join(kinds),
                    }
                    if "scan-residual" in kinds or kinds == ["orthogonal"]:
                        _needs_review(
                            figure,
                            "This region may contain a figure, table, decoration, or text missed by extraction.",
                        )
                    figures.append(figure)
                if not texts and not figures:
                    page_data["blank"] = _looks_blank(image)
                    if not page_data["blank"]:
                        _needs_review(
                            page_data,
                            "The page has visible marks but no usable text or figure regions were extracted.",
                        )
                if not texts and figures:
                    _needs_review(
                        page_data,
                        "Verify that this figure-only extraction captures all source content.",
                    )
                page_data["ignored_rectangles"] = [
                    _bounds(rect) for rect in decorations
                ]
                page_data["items"] = _reading_order(texts + figures, page_data)
                for index, item in enumerate(page_data["items"], 1):
                    if item.get("review_reasons") and "crop" not in item:
                        crop = assets / f"{prefix}-item-{index:03d}.png"
                        _crop(
                            image,
                            page_data,
                            item.get("review_bbox", item["bbox"]),
                            8,
                        ).save(crop)
                        item["crop"] = _relative(crop, work)
            pages.append(page_data)
    warnings = []
    for page in pages:
        warnings.extend(
            f"Page {page['page']}: {reason}"
            for reason in page.get("review_reasons", [])
        )
        for index, item in enumerate(page["items"], 1):
            warnings.extend(
                f"Page {page['page']}, item {index}: {reason}"
                for reason in item.get("review_reasons", [])
            )
    return {
        "pages": pages,
        "warnings": warnings,
        "review_required": bool(warnings),
    }
