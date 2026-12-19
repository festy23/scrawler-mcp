from collections import Counter
from collections.abc import Iterator
from typing import Annotated, Literal, Self

from pydantic import BaseModel, Field, model_validator
from pydantic.dataclasses import dataclass

from .content import VALUE, Figure, Identifier, Part, PartKind, Row

MAX_VARIANTS = 4
BlockRole = Literal["setup", "calculation", "generalization", "continuation", "figure"]


@dataclass(frozen=True, config=VALUE)
class Block:
    id: Identifier
    role: BlockRole
    rows: tuple[Row, ...] = ()
    task: str = ""
    figure: Figure | None = None
    kind: Literal["block"] = "block"

    def __post_init__(self) -> None:
        if self.role == "figure":
            if not self.figure or self.figure.side != "full" or self.figure.after != "block_start":
                raise ValueError(f"figure block {self.id!r} needs a full-width figure with after=block_start")
        elif not self.rows:
            raise ValueError(f"empty block {self.id!r}")
        if any(row.number for row in self.rows[1:]) or (self.starts_number and self.role != "setup"):
            raise ValueError("A task number must start a setup block")
        if self.figure:
            if self.figure.anchor != self.id:
                raise ValueError(f"figure {self.figure.id!r} must anchor to block {self.id!r}")
            if self.figure.after == "task_number" and not self.starts_number:
                raise ValueError(f"figure {self.figure.id!r} uses after=task_number, "
                                 f"but block {self.id!r} does not start with a task number line")

    @property
    def starts_number(self) -> bool:
        return bool(self.rows) and self.rows[0].number


@dataclass(frozen=True, config=VALUE)
class LegacyText:
    kind: Literal["body", "number"]
    rows: Annotated[tuple[Row, ...], Field(min_length=1)]
    aside: bool = False

    def __post_init__(self) -> None:
        if self.kind == "number":
            if len(self.rows) != 1 or not self.rows[0].number or self.aside:
                raise ValueError("An exercise number requires a single heading row")
        elif any(row.number for row in self.rows):
            raise ValueError("Exercise numbers need their own block")


@dataclass(frozen=True, config=VALUE)
class DiagramStart:
    height: Annotated[float, Field(ge=20, le=150)]
    kind: Literal["diagram_start"] = "diagram_start"


@dataclass(frozen=True, config=VALUE)
class DiagramEnd:
    kind: Literal["diagram_end"] = "diagram_end"


LegacyBlock = Annotated[LegacyText | DiagramStart | DiagramEnd, Field(discriminator="kind")]
PageBlock = Block | LegacyBlock


class LegacyPage(BaseModel, frozen=True, strict=True, extra="forbid"):
    blocks: Annotated[tuple[LegacyBlock, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def check_diagrams(self) -> Self:
        diagram = False
        for block in self.blocks:
            if isinstance(block, DiagramStart):
                if diagram:
                    raise ValueError("Nested diagrams are unsupported")
                diagram = True
            elif isinstance(block, DiagramEnd):
                if not diagram:
                    raise ValueError("Missing diagram opening marker")
                diagram = False
            elif diagram and (block.aside or block.kind == "number"):
                raise ValueError("Exercise number or aside inside a diagram")
        if diagram:
            raise ValueError("Unclosed diagram")
        return self


class Page(BaseModel, frozen=True, strict=True, extra="forbid"):
    id: Identifier | None = None
    blocks: Annotated[tuple[Block, ...], Field(min_length=1)]

    @model_validator(mode="after")
    def unique_ids(self) -> Self:
        blocks = set()
        figures = set()
        for block in self.blocks:
            if block.id in blocks:
                raise ValueError(f"duplicate block id {block.id!r}")
            blocks.add(block.id)
            if block.figure:
                if block.figure.id in figures:
                    raise ValueError(f"duplicate figure id {block.figure.id!r}")
                figures.add(block.figure.id)
        return self


class Document(BaseModel, frozen=True, strict=True, extra="forbid"):
    pages: Annotated[tuple[Page | LegacyPage, ...], Field(min_length=1)]

    def parts(self) -> Iterator[Part]:
        for page in self.pages:
            for block in page.blocks:
                if isinstance(block, (Block, LegacyText)):
                    for row in block.rows:
                        yield from row.parts

    def ink_requests(self) -> dict[tuple[PartKind, str], int]:
        counts: Counter[tuple[PartKind, str]] = Counter()
        for part in self.parts():
            counts[part.kind, part.text] += 1
            for alternative in part.continuation:
                counts.setdefault(("math", alternative), 0)
        return {key: min(MAX_VARIANTS, count or 1) for key, count in counts.items()}
