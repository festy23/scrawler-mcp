"""Source formats for handwritten worksheets.

Two input styles are supported:

* Marked-up TXT pages with ``// @page``, ``// @block``, ``// @endblock`` and
  ``// @figure`` service comments.
* The earlier compact ``pages.md`` format with ``# 28.25.1`` headings,
  ``[diagram:55mm]`` markers and ``---`` page breaks.

Service comments control layout only and are never drawn.
"""

from dataclasses import dataclass, field, replace
import json
from pathlib import Path
import re

from pydantic import TypeAdapter, ValidationError

from scrawler_mcp.domain.content import Figure, Part, Row
from scrawler_mcp.domain.document import (
    Block,
    BlockRole,
    DiagramEnd,
    DiagramStart,
    Document,
    LegacyPage,
    LegacyText,
    Page,
)

MARK = re.compile(r"\[diagram:(\d+(?:\.\d+)?)mm\]")
NUMBER = re.compile(r"#\s+([0-9]+(?:\.[0-9]+)*(?:\))?)")
PLAIN_NUMBER = re.compile(r"[0-9]+(?:\.[0-9]+)*\)?")
UNAMBIGUOUS_TASK_NUMBER = re.compile(
    r"(?:[0-9]+(?:\.[0-9]+){2,}\)?|[0-9]+(?:\.[0-9]+)*\))"
)
MATH_BREAK = re.compile(r"\\(?:qquad|quad)(?![a-zA-Z])")
COMMENT = re.compile(r"^//\s*(.*)$")
ATTR = re.compile(r"([A-Za-z_]+)=([^=]+)")
TAG = re.compile(r"\([0-9]+\)")
MARKUP_HINT = re.compile(r"\s*//\s*@")
SURROGATE = re.compile(r"[\uD800-\uDFFF]")
ROLE = TypeAdapter(BlockRole)
FIGURE = TypeAdapter(Figure)


def break_math(tex, kind):
    """Find breaks outside groups, subscripts, and paired delimiters."""
    start = depth = 0
    output = []
    for token in re.finditer(r"\\(?:[A-Za-z]+|.)|[{}()\[\]=]", tex):
        value = token.group()
        if value in ("{", "(", "["):
            depth += 1
        elif value in ("}", ")", "]"):
            depth = max(0, depth - 1)
        elif MATH_BREAK.fullmatch(value) and depth == 0 and kind == "space":
            if tex[start : token.start()].strip():
                output.append(tex[start : token.start()].strip())
            start = token.end()
        elif (
            value == "="
            and depth == 0
            and kind == "equals"
            and token.start() > start
        ):
            output.append(tex[start : token.start()].strip())
            start = token.start()
    if tex[start:].strip():
        output.append(tex[start:].strip())
    return tuple(output)


def phrases(text, limit=30):
    sentences = re.split(r"(?<=[.!?])\s+(?=[А-ЯЁA-Z])", text)
    for sentence in sentences:
        buffer = []
        for word in sentence.split():
            if buffer and len(" ".join([*buffer, word])) > limit:
                yield " ".join(buffer)
                buffer = []
            buffer.append(word)
        if buffer:
            yield " ".join(buffer)


def parse_row(line: str) -> tuple[Part, ...]:
    segments = re.split(r"(?<!\\)\$", line)
    if len(segments) % 2 == 0:
        raise ValueError(f"Unclosed LaTeX expression: {line}")
    for position in range(1, len(segments), 2):
        if not MATH_BREAK.sub("", segments[position]).strip():
            raise ValueError(f"Empty LaTeX expression: {line}")
        punctuation = re.match(r"^([.,:;!?]+)", segments[position + 1])
        if punctuation:
            segments[position] += punctuation[0]
            segments[position + 1] = segments[position + 1][
                punctuation.end() :
            ]
    parts = []
    for position, content in enumerate(segments):
        if position % 2:
            content = re.sub(
                r"\\Re\b", lambda _: r"\operatorname{Re}\,", content
            )
            if r"\boxed" in content:
                raise ValueError("Remove the answer box from the source.")
            for i, tex in enumerate(break_math(content, "space")):
                continuations = (
                    break_math(tex, "equals") if len(tex) >= 68 else ()
                )
                parts.append(
                    Part(
                        "math",
                        tex,
                        2.5 if i else 1,
                        continuations if len(continuations) > 1 else (),
                    )
                )
        else:
            for phrase in phrases(content.replace(r"\$", "$")):
                parts.append(Part("text", phrase))
    if not parts:
        raise ValueError(f"Empty row: {line}")
    return tuple(parts)


def number_text(value):
    return value.replace(".", r"\mkern2.5mu.\mkern2.5mu ")


def is_legacy_marker(line):
    return line == "---" or line.startswith(("#", "[diagram", "[aside", "[/"))


def _attributes(raw, allowed):
    values = {}
    for token in raw.split():
        match = ATTR.fullmatch(token)
        if not match:
            raise ValueError(f"expected name=value, got {token!r}")
        key, value = match.groups()
        if key not in allowed:
            raise ValueError(f"unknown option {key!r}")
        if key in values:
            raise ValueError(f"duplicate option {key!r}")
        values[key] = value
    return values


def _figure(raw: str) -> Figure:
    attrs = _attributes(
        raw,
        {
            "id",
            "anchor",
            "after",
            "side",
            "width_pct",
            "height_mm",
            "min_height_mm",
        },
    )
    for required in ("id", "anchor"):
        if required not in attrs:
            raise ValueError(f"@figure needs {required}=...")
    if attrs.get("height_mm") == "auto":
        del attrs["height_mm"]
    messages = {
        "after": "after must be task_number or block_start",
        "side": "side must be right, left, or full",
        "width_pct": "width_pct must be 100 for side=full or 5–80 for a side figure",
        "height_mm": "height_mm must be auto or a positive number",
        "min_height_mm": "min_height_mm must be a non-negative number",
    }
    try:
        return FIGURE.validate_python(attrs, strict=False)
    except ValidationError as exc:
        error = exc.errors()[0]
        if error["loc"] and error["loc"][0] in messages:
            raise ValueError(messages[str(error["loc"][0])]) from None
        raise ValueError(error["msg"].removeprefix("Value error, ")) from None


@dataclass
class _BlockDraft:
    id: str
    role: BlockRole
    task: str
    preserve_lines: bool
    where: str
    rows: list[Row] = field(default_factory=list)


@dataclass
class _PageDraft:
    id: str | None = None
    blocks: dict[str, _BlockDraft] = field(default_factory=dict)
    figures: dict[str, tuple[str, Figure]] = field(default_factory=dict)

    def finish(self) -> Page:
        anchors = {}
        for where, figure in self.figures.values():
            if figure.anchor not in self.blocks:
                raise ValueError(
                    f"{where}: figure {figure.id!r} anchor {figure.anchor!r} must name a block on the same page"
                )
            if figure.anchor in anchors:
                raise ValueError(
                    f"{where}: block {figure.anchor!r} already has a figure"
                )
            anchors[figure.anchor] = where, figure

        blocks = []
        for draft in self.blocks.values():
            where, figure = anchors.get(draft.id, (draft.where, None))
            try:
                blocks.append(
                    Block(
                        draft.id,
                        draft.role,
                        tuple(draft.rows),
                        draft.task,
                        figure,
                    )
                )
            except ValidationError as exc:
                error = exc.errors()[0]
                location = draft.where if draft.role == "figure" else where
                message = error["msg"].removeprefix("Value error, ")
                raise ValueError(f"{location}: {message}") from None
        return Page(id=self.id, blocks=tuple(blocks))


def _parse_marked(text: str, path: str | Path) -> Document[Page]:
    pages: list[_PageDraft] = []
    current: _BlockDraft | None = None
    page_ids = set()
    pending_break = False
    page_start = None

    def page() -> _PageDraft:
        if not pages:
            pages.append(_PageDraft())
        return pages[-1]

    for line_number, raw in enumerate(text.splitlines(), 1):
        where = f"{path}:{line_number}"
        line = raw.strip()
        try:
            if not line:
                if current is not None and current.rows:
                    pending_break = True
                continue
            comment = COMMENT.match(line)
            encoded_line = False
            if comment:
                body = comment[1].strip()
                if not body.startswith("@"):
                    continue  # Ordinary service comment: never drawn.
                directive = body.split(maxsplit=1)
                command = directive[0]
                rest = directive[1] if len(directive) == 2 else ""
                if command == "@line":
                    if current is None:
                        raise ValueError(
                            "@line must be declared inside a block"
                        )
                    try:
                        line = json.loads(rest)
                    except json.JSONDecodeError as exc:
                        raise ValueError(
                            f"invalid @line JSON: {exc.msg}"
                        ) from exc
                    if (
                        not isinstance(line, str)
                        or not line.strip()
                        or line.splitlines() != [line]
                        or SURROGATE.search(line)
                    ):
                        raise ValueError(
                            "@line needs a non-empty JSON string containing one line"
                        )
                    line = line.strip()
                    encoded_line = True
                elif command == "@page":
                    attrs = _attributes(rest, {"id", "format"})
                    if "id" not in attrs:
                        raise ValueError("@page needs id=...")
                    if "format" not in attrs:
                        raise ValueError("@page needs format=A4")
                    if attrs["format"] != "A4":
                        raise ValueError("only format=A4 is supported")
                    if attrs["id"] in page_ids:
                        raise ValueError(f"duplicate page id {attrs['id']!r}")
                    if current is not None:
                        raise ValueError("page marker inside a block")
                    if pages and pages[-1].id is None:
                        raise ValueError(
                            "@page must precede the first block or figure"
                        )
                    if pages and not pages[-1].blocks:
                        raise ValueError("empty page before the next @page")
                    pages.append(_PageDraft(attrs["id"]))
                    page_start = where
                    page_ids.add(attrs["id"])
                    continue
                elif command == "@block":
                    attrs = _attributes(rest, {"id", "role", "task", "lines"})
                    if current is not None:
                        raise ValueError("nested @block")
                    if "id" not in attrs:
                        raise ValueError("@block needs id=...")
                    if "role" not in attrs:
                        raise ValueError("@block needs role=...")
                    try:
                        role = ROLE.validate_python(attrs["role"])
                    except ValidationError:
                        raise ValueError(
                            f"unknown block role {attrs['role']!r}"
                        ) from None
                    line_mode = attrs.get("lines", "flow")
                    if line_mode not in ("flow", "preserve"):
                        raise ValueError("lines must be flow or preserve")
                    if attrs["id"] in page().blocks:
                        raise ValueError(f"duplicate block id {attrs['id']!r}")
                    current = _BlockDraft(
                        attrs["id"],
                        role,
                        attrs.get("task", ""),
                        line_mode == "preserve",
                        where,
                    )
                    pending_break = False
                    continue
                elif command == "@endblock":
                    if rest:
                        raise ValueError("@endblock takes no options")
                    if current is None:
                        raise ValueError("@endblock without @block")
                    if not current.rows and current.role != "figure":
                        raise ValueError(f"empty block {current.id!r}")
                    page().blocks[current.id] = current
                    current = None
                    pending_break = False
                    continue
                elif command == "@figure":
                    if current is not None:
                        raise ValueError(
                            "@figure must be declared outside a block"
                        )
                    figure = _figure(rest)
                    if figure.id in page().figures:
                        raise ValueError(f"duplicate figure id {figure.id!r}")
                    page().figures[figure.id] = (where, figure)
                    continue
                else:
                    raise ValueError(f"unknown service directive {command!r}")
            if current is None:
                raise ValueError("text outside // @block ... // @endblock")
            if not encoded_line and is_legacy_marker(line):
                raise ValueError(
                    "legacy markers cannot be mixed with @block markup"
                )
            previous = current.rows[-1] if current.rows else None
            if (
                TAG.fullmatch(line)
                and previous
                and not previous.number
                and all(part.kind == "math" for part in previous.parts)
            ):
                if current.preserve_lines:
                    current.rows.append(
                        Row((Part("math", line),), break_before=True)
                    )
                else:
                    current.rows[-1] = replace(
                        previous,
                        parts=previous.parts + (Part("math", line, 2.5),),
                    )
                pending_break = False
                continue
            if PLAIN_NUMBER.fullmatch(line):
                first_row = not current.rows
                task = current.task
                explicit = bool(task) and line.rstrip(")") == task.rstrip(")")
                inferred = (
                    not task
                    and UNAMBIGUOUS_TASK_NUMBER.fullmatch(line) is not None
                )
                starts_setup = first_row and current.role == "setup"
                if starts_setup and (explicit or inferred):
                    current.rows.append(
                        Row(
                            (Part("math", number_text(line)),),
                            number=True,
                            break_before=True,
                        )
                    )
                    pending_break = False
                    continue
                if (
                    starts_setup
                    and task
                    and UNAMBIGUOUS_TASK_NUMBER.fullmatch(line)
                ):
                    raise ValueError(
                        f"task number {line!r} does not match task={task}"
                    )
                # Numeric values in calculations retain their mathematical
                # notation and participate in ordinary row packing.
                parts = (Part("math", line),)
            else:
                parts = parse_row(line)
            start_line = (
                current.preserve_lines
                or not previous
                or pending_break
                or previous.number
            )
            current.rows.append(Row(parts, break_before=start_line))
            pending_break = False
        except ValueError as exc:
            raise ValueError(f"{where}: {exc}") from exc

    if current is not None:
        raise ValueError(f"{current.where}: unclosed block {current.id!r}")
    if not pages:
        raise ValueError(f"{path}: no pages found")
    if not pages[-1].blocks:
        where = page_start or next(iter(pages[-1].figures.values()))[0]
        raise ValueError(f"{where}: empty final page")
    return Document[Page](pages=tuple(draft.finish() for draft in pages))


def _parse_legacy(text: str, path: str | Path) -> Document[LegacyPage]:
    pages = [[]]
    rows = []
    diagram_open = aside_open = False

    def flush():
        if rows:
            pages[-1].append(
                LegacyText(
                    "body",
                    tuple(Row(parts) for parts in rows),
                    aside=aside_open,
                )
            )
            rows.clear()

    for line_number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        try:
            if not line:
                flush()
            elif line == "---":
                flush()
                if diagram_open or aside_open or not pages[-1]:
                    raise ValueError(
                        "Page break inside a block or after an empty page."
                    )
                pages.append([])
            elif line.startswith("//"):
                continue
            elif match := NUMBER.fullmatch(line):
                flush()
                if diagram_open or aside_open:
                    raise ValueError(
                        "Exercise number inside a diagram or aside."
                    )
                tex = number_text(match[1])
                pages[-1].append(
                    LegacyText(
                        "number",
                        (
                            Row(
                                (Part("math", tex),),
                                number=True,
                                break_before=True,
                            ),
                        ),
                    )
                )
            elif match := MARK.fullmatch(line):
                flush()
                height = float(match[1])
                if diagram_open or aside_open or not 20 <= height <= 150:
                    raise ValueError(
                        "Diagram height must be 20–150 mm. Nested blocks are unsupported."
                    )
                diagram_open = True
                pages[-1].append(DiagramStart(height))
            elif line == "[/diagram]":
                flush()
                if not diagram_open:
                    raise ValueError("Missing diagram opening marker.")
                diagram_open = False
                pages[-1].append(DiagramEnd())
            elif line == "[aside]":
                flush()
                if aside_open or diagram_open:
                    raise ValueError("Nested blocks are unsupported.")
                aside_open = True
            elif line == "[/aside]":
                flush()
                if not aside_open:
                    raise ValueError("Missing aside opening marker.")
                aside_open = False
            elif line.startswith(("#", "[diagram")):
                raise ValueError(
                    "Only exercise numbers and supported markers go on heading lines."
                )
            else:
                rows.append(parse_row(line))
        except ValueError as exc:
            raise ValueError(f"{path}:{line_number}: {exc}") from exc
    flush()
    if diagram_open or aside_open or not pages[-1]:
        raise ValueError("Unclosed block or empty final page.")
    return Document[LegacyPage](
        pages=tuple(LegacyPage(blocks=tuple(blocks)) for blocks in pages)
    )


def parse_file(path: str | Path) -> Document[Page | LegacyPage]:
    path = Path(path)
    text = path.read_text(encoding="utf-8-sig")
    if any(MARKUP_HINT.match(line) for line in text.splitlines()):
        return _parse_marked(text, path)
    return _parse_legacy(text, path)


def parse_marked_page(text: str, path: str | Path) -> Page:
    """Validate a single A4 source with an explicit @page header."""
    text = text.removeprefix("\ufeff")
    for number, raw in enumerate(text.splitlines(), 1):
        line = raw.strip()
        comment = COMMENT.match(line)
        if not line or (comment and not comment[1].startswith("@")):
            continue
        if comment and comment[1].split(maxsplit=1)[0] == "@page":
            break
        raise ValueError(
            f"{path}:{number}: the first directive must be @page id=... format=A4"
        )
    pages = _parse_marked(text, path).pages
    if len(pages) != 1:
        raise ValueError(f"{path}: expected one @page per source file")
    return pages[0]


def resolve_sources(paths):
    """Expand directories to sorted *.txt files and keep explicit order otherwise."""
    if isinstance(paths, (str, Path)):
        paths = [paths]
    output = []

    def key(item):
        return [
            int(token) if token.isdigit() else token.lower()
            for token in re.split(r"([0-9]+)", item.name)
        ]

    for item in paths:
        path = Path(item)
        if not path.exists():
            raise FileNotFoundError(f"Source not found: {path}")
        if path.is_dir():
            files = sorted(
                (
                    entry
                    for entry in path.iterdir()
                    if entry.is_file() and entry.suffix.lower() == ".txt"
                ),
                key=key,
            )
            if not files:
                raise ValueError(f"No .txt source files in {path}")
            output.extend(files)
        else:
            output.append(path)
    if not output:
        raise ValueError("No source files given.")
    folders = {path.resolve().parent for path in output}
    if len(folders) != 1:
        raise ValueError(
            "All source files of one task must be in the same work folder."
        )
    return output


def parse_sources(paths) -> Document[Page | LegacyPage]:
    return Document(
        pages=tuple(
            page
            for path in resolve_sources(paths)
            for page in parse_file(path).pages
        )
    )
