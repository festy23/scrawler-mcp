"""Translate checked PDF items into the existing marked Scrawler source."""

from dataclasses import dataclass, field
import json
import re
import textwrap

from scrawler_mcp.render.layout import PAGE_W
from scrawler_mcp.source import TAG, UNAMBIGUOUS_TASK_NUMBER, is_legacy_marker

PARAGRAPH_CHARS = 380
CAPTION = re.compile(
    r"^(?:рис(?:унок)?\.?|fig(?:ure)?\.?|схема|график)\s+\d", re.IGNORECASE
)


@dataclass
class Section:
    id: str
    role: str
    items: list = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    task: str = ""
    figure: dict | None = None


def _intersect(a, b, axis):
    return max(0, min(a[axis + 2], b[axis + 2]) - max(a[axis], b[axis]))


def _near_caption(figure, item):
    if item["kind"] != "text" or not CAPTION.match(item["text"]):
        return False
    a, b = figure["bbox"], item["bbox"]
    return -2 <= b[1] - a[3] <= 24 and _intersect(a, b, 0) > 0


def _lines(item):
    value = item["text"]
    if item.get("literal"):
        value = value.replace("$", r"\$")
    for line in value.splitlines():
        if "$" not in line and len(line) > PARAGRAPH_CHARS:
            yield from textwrap.wrap(
                line,
                PARAGRAPH_CHARS,
                break_long_words=False,
                break_on_hyphens=False,
            )
        else:
            yield line


def _sections(page, counter):
    sections = []

    def new(role, **kwargs):
        section = Section(f"B{next(counter):04}", role, **kwargs)
        sections.append(section)
        return section

    for item in page["items"]:
        section = sections[-1] if sections else None
        if item["kind"] == "figure":
            new("figure", figure=item)
            continue
        if (
            section
            and section.role == "figure"
            and _near_caption(section.figure, item)
        ):
            section.items.append(item)
            section.lines.extend(_lines(item))
            continue

        same_block = bool(
            section
            and section.items
            and item.get("block") is not None
            and section.items[-1].get("block") == item["block"]
            and section.role != "figure"
        )
        for line in _lines(item):
            starts_task = bool(UNAMBIGUOUS_TASK_NUMBER.fullmatch(line))
            follows_number = bool(
                section and section.task and len(section.lines) == 1
            )
            follows_math = bool(
                section
                and section.lines
                and re.fullmatch(r"\$[^$]+\$[.,;:!?]?", section.lines[-1])
                and TAG.fullmatch(line)
            )
            if starts_task:
                section = new("setup", task=line)
            elif not follows_number and not follows_math:
                if not same_block or section is None:
                    section = new("calculation")
                elif (
                    sum(map(len, section.lines)) + len(line) > PARAGRAPH_CHARS
                ):
                    section = new("continuation")
            if not section.items or section.items[-1] is not item:
                section.items.append(item)
            section.lines.append(line)
            same_block = True
    return sections


def _side_for(figure, section, page_width):
    a = figure["bbox"]
    if a[2] <= page_width * 0.49:
        side = "left"
    elif a[0] >= page_width * 0.51:
        side = "right"
    else:
        return None
    for item in section.items:
        b = item["bbox"]
        beside = (b[0] >= a[2] - 3) if side == "left" else (b[2] <= a[0] + 3)
        if beside and _intersect(a, b, 1) >= (b[3] - b[1]) * 0.35:
            return side
    return None


def _attach_figures(sections, page_width, margin):
    working_width = PAGE_W - 2 * margin
    figures = []
    standalone = set()
    for index, section in enumerate(sections):
        if section.role != "figure":
            continue
        figure = section.figure
        x0, y0, x1, y1 = figure["bbox"]
        ratio = (y1 - y0) / (x1 - x0)
        # Measure a reservation from the source proportions plus clearance for manual drawing.
        width_pct = min(45, max(24, (x1 - x0) * 112 / page_width))
        side_height = max(28, working_width * width_pct / 100 * ratio + 5)
        side = None
        anchor = section
        if not section.lines and side_height <= 128:
            for candidate in (
                sections[max(0, index - 1) : index]
                + sections[index + 1 : index + 2]
            ):
                if candidate.role == "figure" or candidate.figure is not None:
                    continue
                side = _side_for(figure, candidate, page_width)
                if side:
                    anchor = candidate
                    anchor.figure = figure
                    standalone.add(section.id)
                    break
        if side:
            height = side_height
        else:
            natural_width = working_width * min(
                1, max(0.35, (x1 - x0) * 1.12 / page_width)
            )
            height = min(190, max(32, natural_width * ratio + 7))
            side = "full"
            width_pct = 100
        figures.append({
            "id": f"F{section.id[1:]}",
            "anchor": anchor.id,
            "after": "task_number" if anchor.task else "block_start",
            "side": side,
            "width_pct": round(width_pct, 2),
            "height_mm": round(height, 2),
            "source_item": figure.get("id"),
            "source_file": figure.get("file"),
            "source_bbox": figure["bbox"],
        })
    return [
        section for section in sections if section.id not in standalone
    ], figures


def build_flow(pages, margin):
    """Return sections and figure records for a single logical content stream."""
    from itertools import count

    sections, figures = [], []
    counter = count(1)
    for page in pages:
        page_sections = _sections(page, counter)
        page_sections, page_figures = _attach_figures(
            page_sections, page["width"], margin
        )
        sections.extend(page_sections)
        figures.extend(page_figures)
    if not sections:
        raise ValueError("The PDF contains no transcribed text or figures.")
    return sections, figures


def markup(page_number, sections, figures):
    lines = [f"// @page id={page_number:02} format=A4"]
    by_anchor = {figure["anchor"]: figure for figure in figures}
    for section in sections:
        if section.id in by_anchor:
            figure = by_anchor[section.id]
            attrs = ("id", "anchor", "after", "side", "width_pct", "height_mm")
            lines.append(
                "// @figure "
                + " ".join(f"{key}={figure[key]}" for key in attrs)
            )
        task = f" task={section.task}" if section.task else ""
        lines.append(f"// @block id={section.id} role={section.role}{task}")
        for line in section.lines:
            stripped = line.strip()
            if stripped.startswith("//") or is_legacy_marker(stripped):
                line = "// @line " + json.dumps(line, ensure_ascii=False)
            lines.append(line)
        lines.extend(("// @endblock", ""))
    return "\n".join(lines)
