from typing import Annotated

from pydantic import Field
from pydantic.dataclasses import dataclass

from .content import VALUE
from .document import Document

MIN_SIZE_FACTOR = .76
MIN_DENSITY = .66


@dataclass(frozen=True, config=VALUE)
class LayoutScale:
    size_factor: Annotated[float, Field(ge=MIN_SIZE_FACTOR, le=1)]
    density: Annotated[float, Field(ge=MIN_DENSITY, le=1)]


@dataclass(frozen=True, config=VALUE)
class PaginationPlan:
    document: Document
    scale: LayoutScale
