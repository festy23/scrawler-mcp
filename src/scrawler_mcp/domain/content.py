from typing import Annotated, Literal

from pydantic import ConfigDict, Field
from pydantic.dataclasses import dataclass

VALUE = ConfigDict(strict=True, extra="forbid", allow_inf_nan=False)
Identifier = Annotated[str, Field(pattern=r"^[^\s=]+$")]
Fragment = Annotated[str, Field(pattern=r"\S")]
PartKind = Literal["text", "math"]


@dataclass(frozen=True, config=VALUE)
class Part:
    kind: PartKind
    text: Fragment
    space: Annotated[float, Field(gt=0)] = 1.0
    continuation: tuple[Fragment, ...] = ()

    def __post_init__(self) -> None:
        if self.continuation and (self.kind != "math" or len(self.continuation) < 2):
            raise ValueError("Only a formula can have two or more continuation fragments")


@dataclass(frozen=True, config=VALUE)
class Row:
    parts: Annotated[tuple[Part, ...], Field(min_length=1)]
    number: bool = False
    break_before: bool = False


@dataclass(frozen=True, config=VALUE)
class Figure:
    id: Identifier
    anchor: Identifier
    after: Literal["task_number", "block_start"] = "task_number"
    side: Literal["right", "left", "full"] = "right"
    width_pct: float = Field(default_factory=lambda data: 100.0 if data.get("side") == "full" else 33.0)
    height_mm: Annotated[float, Field(gt=0)] | None = None
    min_height_mm: Annotated[float, Field(ge=0)] = 40.0

    def __post_init__(self) -> None:
        if self.side == "full":
            if self.width_pct != 100:
                raise ValueError("width_pct must be 100 for side=full")
            if self.height_mm is None and not self.min_height_mm:
                raise ValueError("a full-width figure must have a positive height")
        elif not 5 <= self.width_pct <= 80:
            raise ValueError("width_pct must be 5–80 for a side figure")
