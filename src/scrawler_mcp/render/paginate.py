"""Choose A4 page breaks from measured handwriting and figure geometry."""

from collections.abc import Sequence

from scrawler_mcp.domain.document import Block, Document, Page
from scrawler_mcp.domain.ink import InkCache
from scrawler_mcp.domain.layout import (
    MIN_DENSITY,
    MIN_SIZE_FACTOR,
    LayoutScale,
    PaginationPlan,
)
from scrawler_mcp.render.layout import (
    BASE_SCALE,
    PAGE_H,
    FitError,
    PageLayout,
    layout,
    validate_margin,
)

AUTO_MIN_SIZE_FACTOR = 0.84


def _sizes(minimum):
    yield 1.0, 1.0
    yield 1.0, 0.83
    sizes = {
        minimum,
        *(step / 100 for step in range(76, 100) if step / 100 > minimum),
    }
    for size in sorted(sizes - {1.0}, reverse=True):
        density = 0.83 - (0.83 - MIN_DENSITY) * (1 - size) / (
            1 - MIN_SIZE_FACTOR
        )
        yield size, round(density, 4)


def _cut_penalty(previous, following):
    if following.role == "continuation":
        return 0.06
    if previous.task and following.task == previous.task:
        return 0.015
    return 0.0


def _place_block(pages, seeds, index: int, block: Block) -> None:
    for seed, page in zip(seeds, pages, strict=True):
        try:
            page.block(index, block)
        except FitError as exc:
            message = f"seed {seed}, block {block.id}: {exc}"
            raise FitError(message) from exc


def _plan(blocks, cuts, cache, seeds, margin, size, density, page_count):
    # Each layer holds the cheapest path to each possible endpoint after
    # writing that number of pages, with its preceding page's endpoint.
    layers = [{0: (0.0, None)}]
    limit = page_count if page_count is not None else len(cuts) - 1
    legal_ends = set(cuts[1:])
    page_height = PAGE_H - 2 * margin
    failure = "No fitting break between the source blocks."
    for number in range(1, limit + 1):
        previous = layers[-1]
        current = {}
        max_end = (
            cuts[-1 - (page_count - number)]
            if page_count is not None
            else cuts[-1]
        )
        for start, (cost, _) in previous.items():
            if start == len(blocks):
                continue
            pages = [
                PageLayout(
                    cache, number, seed, margin, BASE_SCALE * size, density
                )
                for seed in seeds
            ]
            for index in range(start, max_end):
                block = blocks[index]
                try:
                    _place_block(pages, seeds, index - start, block)
                except FitError as exc:
                    failure = f"Page {number}, {exc}"
                    break
                end = index + 1
                if end not in legal_ends or (
                    page_count == number and end != len(blocks)
                ):
                    continue
                # Squared empty space favors pages of comparable height. A
                # modest break penalty protects natural prose and task boundaries.
                empty_space = 0.0
                for page in pages:
                    bottom = max(
                        page.bottom,
                        max((box[3] for box in page.diagrams), default=0.0),
                    )
                    empty_space += (
                        (PAGE_H - margin - bottom) / page_height
                    ) ** 2
                penalty = (
                    _cut_penalty(block, blocks[end])
                    if end < len(blocks)
                    else 0.0
                )
                score = cost + empty_space / len(seeds) + penalty
                if end not in current or score < current[end][0]:
                    current[end] = score, start
        layers.append(current)
        if len(blocks) in current:
            pages = []
            end = len(blocks)
            for layer in reversed(layers[1:]):
                start = layer[end][1]
                pages.append(blocks[start:end])
                end = start
            return list(reversed(pages)), None
        if not current:
            break
    return None, failure


def paginate(
    blocks: Sequence[Block],
    cache: InkCache,
    seed: int,
    margin: float,
    *,
    page_count: int | None = None,
    check_seeds: int = 0,
    min_size_factor: float | None = None,
) -> PaginationPlan:
    """Return ordered pages and one common scale/density for the requested seeds."""
    validate_margin(margin)
    if not isinstance(check_seeds, int) or check_seeds < 0:
        raise ValueError("Check seed count must be a non-negative integer.")
    if page_count is not None and (
        not isinstance(page_count, int) or page_count < 1
    ):
        raise ValueError("Page count must be a positive integer.")
    blocks = list(blocks)
    if not blocks:
        raise ValueError("No blocks to paginate.")
    if min_size_factor is None:
        min_size_factor = (
            AUTO_MIN_SIZE_FACTOR if page_count is None else MIN_SIZE_FACTOR
        )
    if not MIN_SIZE_FACTOR <= min_size_factor <= 1:
        raise ValueError(f"Minimum size factor must be {MIN_SIZE_FACTOR}–1.")

    # A standalone task number stays with the following content.
    cuts = [
        i
        for i, block in enumerate(blocks[:-1], 1)
        if len(block.rows) != 1 or not block.starts_number
    ]
    cuts = [0, *cuts, len(blocks)]
    if page_count is not None and page_count >= len(cuts):
        raise FitError(
            f"Cannot fit exactly {page_count} A4 pages. The source has at most "
            f"{len(cuts) - 1} groups that can start a page."
        )

    seeds = range(seed, seed + check_seeds + 1)
    failure = "No available page size."
    for size, density in _sizes(min_size_factor):
        pages, failure = _plan(
            blocks, cuts, cache, seeds, margin, size, density, page_count
        )
        if pages is not None:
            document = Document[Page](
                pages=tuple(
                    Page(id=f"{i:02}", blocks=tuple(page))
                    for i, page in enumerate(pages, 1)
                )
            )
            scale = LayoutScale(size, density)
            for trial_seed in seeds:
                layout(document, cache, trial_seed, margin, fixed=scale)
            return PaginationPlan(document, scale)

    target = f"exactly {page_count}" if page_count is not None else "automatic"
    raise FitError(
        f"Cannot fit {target} A4 pages at size factor {min_size_factor:g} or higher. {failure}"
    )
