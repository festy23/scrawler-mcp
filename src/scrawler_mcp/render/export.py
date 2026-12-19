"""Make and verify A4 PNG, SVG, individual PDFs and the combined PDF."""

import argparse
from dataclasses import asdict
import io
import json
import math
from pathlib import Path
import shutil
from tempfile import TemporaryDirectory
from xml.sax.saxutils import quoteattr

import pymupdf as fitz
from PIL import Image, ImageDraw, ImageFont

from scrawler_mcp.domain.document import Block, PageBlock
from scrawler_mcp.domain.layout import LayoutScale
from scrawler_mcp.render.cache import load_cache
from scrawler_mcp.render.layout import (
    FitError,
    PAGE_H,
    PAGE_W,
    PT_PER_MM,
    layout,
)
from scrawler_mcp.source import parse_sources, resolve_sources


def svg(page):
    paths = []
    for p in page.ink:
        if not p.ink.item.path:
            raise ValueError(f"Missing stroke path for {p.ink.text!r}")
        paths.append(
            f'<path transform="translate({p.x:.5f} {p.y:.5f}) rotate({p.angle:.5f}) scale({p.scale:.7f})" '
            f'd={quoteattr(p.ink.item.path)} stroke-width="{0.275 / p.scale:.5f}"/>'
        )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{PAGE_W:g}mm" height="{PAGE_H:g}mm" '
        f'viewBox="0 0 {PAGE_W:g} {PAGE_H:g}"><rect width="100%" height="100%" fill="white"/>'
        '<g fill="none" stroke="#181818" stroke-linecap="round" stroke-linejoin="round">'
        + "".join(paths)
        + "</g></svg>"
    )


def draw(pages, stage):
    with fitz.open() as combined:
        for n, page in enumerate(pages, 1):
            data = svg(page)
            (stage / f"page{n}.svg").write_text(data, encoding="utf-8")
            with fitz.open(stream=data.encode(), filetype="svg") as vector:
                with fitz.open(
                    stream=vector.convert_to_pdf(), filetype="pdf"
                ) as ink:
                    # Normalize the physical page size independently of SVG import.
                    with fitz.open() as separate:
                        sheet = separate.new_page(
                            width=PAGE_W * PT_PER_MM, height=PAGE_H * PT_PER_MM
                        )
                        sheet.show_pdf_page(
                            sheet.rect, ink, 0, keep_proportion=False
                        )
                        separate.save(
                            stage / f"page{n}.pdf", garbage=4, deflate=True
                        )
                        combined.insert_pdf(separate)
                        pixels = sheet.get_pixmap(dpi=300, alpha=False)
                        with Image.open(
                            io.BytesIO(pixels.tobytes("png"))
                        ) as image:
                            full_size = (
                                round(PAGE_W / 25.4 * 300),
                                round(PAGE_H / 25.4 * 300),
                            )
                            image.resize(
                                full_size, Image.Resampling.LANCZOS
                            ).save(stage / f"page{n}.png", dpi=(300, 300))
        combined.save(stage / "pages.pdf", garbage=4, deflate=True)


def verify_exports(stage, placed):
    for n, page in enumerate(placed, 1):
        with fitz.open(stage / f"page{n}.pdf") as pdf:
            assert (
                len(pdf) == 1
                and not pdf[0].get_fonts()
                and not pdf[0].get_images()
            )
        with Image.open(stage / f"page{n}.png") as image:
            assert image.size == (2480, 3508) and all(
                abs(v - 300) < 0.01 for v in image.info["dpi"]
            )
            # Every pixel fully inside a reserved figure area must be white.
            rgb = image.convert("RGB")
            for x0, y0, x1, y1 in page.diagrams:
                assert x0 <= x1 and y0 <= y1
                box = (
                    math.ceil(x0 * image.width / PAGE_W),
                    math.ceil(y0 * image.height / PAGE_H),
                    math.floor(x1 * image.width / PAGE_W),
                    math.floor(y1 * image.height / PAGE_H),
                )
                if box[2] <= box[0] or box[3] <= box[1]:
                    continue
                crop = rgb.crop(box)
                assert crop.getextrema() == (
                    (255, 255),
                    (255, 255),
                    (255, 255),
                ), f"Figure area on page {n} is not blank"
    with fitz.open(stage / "pages.pdf") as pdf:
        assert len(pdf) == len(placed)
        for page in pdf:
            assert abs(page.rect.width / PT_PER_MM - PAGE_W) < 0.02
            assert abs(page.rect.height / PT_PER_MM - PAGE_H) < 0.02


REVIEW_ZOOM = 2  # magnification of the crops on the review sheet
REVIEW_ALWAYS = (
    "Log",
    "log",
)  # fragments with these are on the sheet even when nothing was reported
REVIEW_WIDTH, REVIEW_HEIGHT = 2400, 6000  # size of one review sheet in pixels


def quality(placed):
    """What the handwriting stage reported about the fragments used on the pages.

    A formula carries "risk" when a symbol was doubtful, forced or written with a fallback stroke,
    or when two symbols still touch. A text line carries "misread" when the recogniser read it
    differently from its text, markup and look-alike letters aside.
    """
    flagged = []
    summary = {}
    for n, page in enumerate(placed, 1):
        for piece in page.ink:
            notes = piece.ink.item.review_notes()
            if notes:
                flagged.append({
                    "page": n,
                    "box_mm": [round(v, 1) for v in piece.box],
                    "text": piece.ink.text,
                    "notes": notes,
                })
                for kind in notes:
                    summary[kind] = summary.get(kind, 0) + 1
    return {"flagged": flagged, "summary": summary}


def review_sheets(stage, placed, target):
    """Enlarged crops of every flagged fragment and of the operators named in REVIEW_ALWAYS.

    One image lets a reader check the doubtful places of all pages without paging through them.
    The sheets are written next to the report in the work folder. -> the file names written.
    """
    font = ImageFont.load_default(size=26)
    rows, pages = [], {}
    for n, page in enumerate(placed, 1):
        for piece in page.ink:
            notes = piece.ink.item.review_notes()
            if not notes and not any(
                word in piece.ink.text for word in REVIEW_ALWAYS
            ):
                continue
            if n not in pages:
                pages[n] = Image.open(stage / f"page{n}.png").convert("RGB")
            image = pages[n]
            k = image.width / PAGE_W
            x0, y0, x1, y1 = piece.box
            crop = image.crop((
                max(0, int((x0 - 1.5) * k)),
                max(0, int((y0 - 1.5) * k)),
                min(image.width, int((x1 + 1.5) * k) + 1),
                min(image.height, int((y1 + 1.5) * k) + 1),
            ))
            zoom = min(REVIEW_ZOOM, (REVIEW_WIDTH - 20) / crop.width)
            crop = crop.resize(
                (
                    max(1, int(crop.width * zoom)),
                    max(1, int(crop.height * zoom)),
                ),
                Image.Resampling.LANCZOS,
            )
            label = f"p.{n}  " + "; ".join(
                (
                    f"{kind}: {value}"
                    if isinstance(value, str)
                    else f"{kind}: {' '.join(map(str, value))}"
                )
                for kind, value in notes.items()
            )
            rows.append((label, piece.ink.text, crop))
    for image in pages.values():
        image.close()
    if not rows:
        return []
    names, sheet, painter, y, number = [], None, None, 0, 0

    def save():
        nonlocal sheet
        if sheet is not None:
            name = (
                "review-sheet.png"
                if number == 1
                else f"review-sheet-{number}.png"
            )
            sheet.save(target / name)
            names.append(name)

    for label, text, crop in rows:
        height = 68 + crop.height
        if sheet is None or painter is None or y + height > REVIEW_HEIGHT:
            save()
            number += 1
            sheet, painter, y = (
                Image.new("RGB", (REVIEW_WIDTH, REVIEW_HEIGHT), "white"),
                None,
                0,
            )
            painter = ImageDraw.Draw(sheet)
        painter.text((14, y + 6), label[:150], fill=(150, 30, 30), font=font)
        painter.text((14, y + 34), text[:170], fill=(60, 60, 60), font=font)
        sheet.paste(crop, (14, y + 64))
        painter.line(
            (0, y + height - 2, REVIEW_WIDTH, y + height - 2),
            fill=(215, 215, 215),
            width=1,
        )
        y += height
    save()
    return names


def block_report(block: PageBlock) -> dict[str, object]:
    if isinstance(block, Block):
        return {
            "kind": block.kind,
            "id": block.id,
            "role": block.role,
            "task": block.task,
            "figure": asdict(block.figure) if block.figure else None,
        }
    return {
        "kind": block.kind,
        "id": "",
        "role": "",
        "task": "",
        "figure": None,
    }


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("source", type=Path, nargs="+")
    cli.add_argument("--seed", type=int, default=42)
    cli.add_argument("--margin-mm", type=float, default=6)
    cli.add_argument(
        "--check-seeds",
        type=int,
        default=0,
        help="Also check subsequent seeds without rendering.",
    )
    cli.add_argument(
        "--size-factor",
        type=float,
        help="Use the scale chosen during automatic pagination.",
    )
    cli.add_argument(
        "--density",
        type=float,
        help="Use the density chosen during automatic pagination.",
    )
    cli.add_argument("--check-only", action="store_true")
    args = cli.parse_args()
    sources = resolve_sources(args.source)
    work = sources[0].parent
    output = work.parent / "output"
    if not args.check_only and output.exists():
        raise FileExistsError(
            f"{output} already exists. Move it into work to preserve it before exporting again."
        )
    document = parse_sources(sources)
    cache = load_cache(work / "ink-cache.json")
    if (args.size_factor is None) != (args.density is None):
        raise ValueError(
            "Set both size_factor and density for fixed page layout."
        )
    fixed = (
        LayoutScale(args.size_factor, args.density)
        if args.size_factor is not None
        else None
    )
    placed, scale = layout(
        document, cache, args.seed, args.margin_mm, fixed=fixed
    )
    checked = [args.seed]
    for seed in range(args.seed + 1, args.seed + args.check_seeds + 1):
        try:
            layout(document, cache, seed, args.margin_mm, fixed=fixed)
        except FitError as exc:
            raise FitError(
                f"Geometry check failed for seed {seed}. {exc}"
            ) from exc
        checked.append(seed)
    report = {
        "seed": args.seed,
        "checked_seeds": checked,
        "margin_mm": args.margin_mm,
        "size_factor": scale,
        "density": placed[0].density if placed else None,
        "sources": [str(p.name) for p in sources],
        "recognition_warnings": [
            {"page": n, "line": x.ink.text, "read": x.ink.item.guess}
            for n, page in enumerate(placed, 1)
            for x in page.ink
            if x.ink.item.recognition_warning
        ],
        "quality": quality(placed),
        "pages": [
            {
                "diagrams_mm": page.diagrams,
                "blocks": [block_report(block) for block in source.blocks],
                "rows": page.rows,
            }
            for source, page in zip(document.pages, placed, strict=True)
        ],
    }
    report_name = (
        "layout-check.json" if args.check_only else "layout-report.json"
    )
    (work / report_name).write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    sheets = []
    if not args.check_only:
        stage = work / f"render-{args.seed}"
        stage.mkdir(exist_ok=True)
        draw(placed, stage)
        verify_exports(stage, placed)
        sheets = review_sheets(stage, placed, work)
        files = [
            "pages.pdf",
            *(
                f"page{n}.{ext}"
                for n in range(1, len(placed) + 1)
                for ext in ("png", "pdf", "svg")
            ),
        ]
        # Publish one complete directory. An interrupted copy leaves the
        # previous output untouched and a retry is still possible.
        with TemporaryDirectory(prefix=".publish-", dir=work) as temporary:
            ready = Path(temporary)
            for file in files:
                shutil.copy2(stage / file, ready / file)
            ready.rename(output)
    flagged = report["quality"]["flagged"]
    where = f" work/{sheets[0]}" if sheets else ""
    print(
        f"{len(placed)} A4 pages. Geometry checked for seeds {checked}. "
        f"Text lines read differently: {len(report['recognition_warnings'])}. "
        f"Fragments to look at{where}: {len(flagged)} {report['quality']['summary']}"
    )


if __name__ == "__main__":
    main()
