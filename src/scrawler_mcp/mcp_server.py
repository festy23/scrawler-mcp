"""Local STDIO MCP entry point for the Scrawler A4 generator."""

import asyncio
from datetime import date
import io
import json
import os
from pathlib import Path
import re
import shutil
import signal
import subprocess
import sys
from typing import Annotated, TypedDict
from uuid import uuid4

from anyio import CancelScope
from mcp.server.fastmcp import FastMCP, Image
from mcp.types import (
    CallToolResult,
    ImageContent,
    TextContent,
    ToolAnnotations,
)
from PIL import Image as PillowImage
from pydantic import Field

from scrawler_mcp.runtime import (
    ROOT,
    TOOLS,
    environment_python,
    search_path,
    tool_path,
)
from scrawler_mcp.source import parse_marked_page


MAX_PAGES = 30
JOB_ID = re.compile(r"\d{4}-\d{2}-\d{2}_mcp_[\w-]{1,40}_[a-f0-9]{12}")
REFERENCE_NAME = re.compile(r"[\w-]{1,80}")
PAGE_PNG = re.compile(r"page[1-9][0-9]*\.png")
REVIEW_PNG = re.compile(r"review-sheet(?:-([1-9][0-9]*))?\.png")
CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\ud800-\udfff]")
GENERATION_LOCK = asyncio.Lock()

PageText = Annotated[str, Field(min_length=1, max_length=100_000)]
Pages = Annotated[
    list[PageText],
    Field(
        min_length=1,
        max_length=MAX_PAGES,
        description="One fully marked A4 TXT source per array item, in page order.",
    ),
]


class ValidationResult(TypedDict):
    valid: bool
    page_count: int
    errors: list[str]


INSTRUCTIONS = r"""
Scrawler renders supplied text into handwritten A4 pages. When the user supplies a solution,
preserve its content, order and notation. When asked to solve an exercise, solve and verify
it yourself before sending it to Scrawler. Include the requested steps and answers and write
complete LaTeX formulas between single $ delimiters. Use one string per page, starting
with // @page id=01 format=A4. Put all writing inside // @block id=B01
role=setup|calculation|generalization|continuation ... // @endblock, choosing one role.
For a numbered setup, include task=12 and put 12 on the first line of the block.
Use // @figure id=F01 anchor=B01 after=task_number side=right width_pct=33
height_mm=auto min_height_mm=40 as a single directive when a blank figure area is needed.
Write answers on a normal line without \boxed. Leave line placement to the generator.

Call validate_pages for source syntax diagnostics. Call generate_pages(check_only=true)
to check whether the supplied pages and successive seeds fit. A normal generate_pages
call returns the PDF, per-page paths, review sheet paths and automatic report. The default
style uses a prepared personal my_line pair when available or the public upstream HWR200
sample otherwise. Report which was used. Only use a custom sample with the writer's consent.

Open the review-sheet PNGs and then every page PNG with inspect_image. Use pixel crops when
a detail is too small to read. Compare text and formulas with the source, including signs,
limits, fractions, radicals, subscripts and superscripts. Read the quality summary and
recognition warnings. Say which images you actually inspected. The model can omit or alter
letters and make errors in formulas. If a fragment needs redrawing, follow the local
rejected.json procedure in docs/review.md. The MCP tools preserve each job folder.
""".strip()

server = FastMCP("Scrawler", instructions=INSTRUCTIONS)


def source_name(index: int) -> str:
    return f"page_{index:02d}.txt"


def validate_sources(pages: list[str]) -> list[str]:
    if sum(map(len, pages)) > 250_000:
        return ["The combined source exceeds 250,000 characters."]
    errors = []
    for index, page in enumerate(pages, 1):
        name = source_name(index)
        try:
            if CONTROL.search(page):
                raise ValueError(
                    f"{name}: source contains a control character or invalid Unicode"
                )
            parse_marked_page(page, name)
        except (ValueError, RecursionError) as exc:
            errors.append(str(exc))
    return errors


@server.tool(annotations=ToolAnnotations(readOnlyHint=True))
def validate_pages(pages: Pages) -> ValidationResult:
    """Check marked source syntax and report errors with file names and line numbers."""
    errors = validate_sources(pages)
    return {"valid": not errors, "page_count": len(pages), "errors": errors}


def reference_files(name: str | None) -> tuple[str, Path, bytes]:
    references = ROOT / "references"
    if name is not None and (
        not REFERENCE_NAME.fullmatch(name) or Path(name).is_reserved()
    ):
        raise ValueError(
            "reference_name must be a simple base name from references/ without an extension."
        )
    sample = name or "my_line"
    npy = references / f"{sample}.npy"
    txt = references / f"{sample}.txt"
    if name is not None or (npy.is_file() and txt.is_file()):
        if any(
            not path.is_file() or path.resolve().parent != references.resolve()
            for path in (npy, txt)
        ):
            raise ValueError(
                f"Expected references/{sample}.npy and references/{sample}.txt under references/."
            )
        transcription = txt.read_bytes()
        if not transcription.decode("utf-8-sig").strip():
            raise ValueError(
                f"The UTF-8 transcription references/{sample}.txt is empty."
            )
        return ("personal" if name is None else "custom"), npy, transcription

    examples = ROOT / "model" / "examples"
    npy, metadata = examples / "ref_hwr200.npy", examples / "ref_hwr200.json"
    if not npy.is_file() or not metadata.is_file():
        raise ValueError(
            "No complete references/my_line pair or upstream model/examples/ref_hwr200 sample was found."
        )
    document = json.loads(metadata.read_text(encoding="utf-8-sig"))
    text = document.get("text") if isinstance(document, dict) else None
    if not isinstance(text, str) or not text.strip():
        raise ValueError(
            "The public HWR200 sample is missing its transcription."
        )
    return "public_hwr200", npy, text.encode("utf-8")


def generator_path() -> list[str]:
    """This interpreter running generate.py, after checking what the generator needs."""
    missing = []
    if not environment_python(ROOT / "model/.venv").is_file():
        missing.append("model/.venv")
    if tool_path("uv") is None:
        missing.append("uv")
    if missing:
        raise RuntimeError(
            f"Missing {', '.join(missing)}. Follow docs/setup.md to prepare the generator."
        )
    return [sys.executable, "-X", "utf8", str(TOOLS / "generate.py")]


# The generator runs in its own process group, so that a timeout stops it together with the model and export.
PROCESS_OPTIONS = (
    {"creationflags": subprocess.CREATE_NO_WINDOW}
    if sys.platform == "win32"
    else {"start_new_session": True}
)


def generations_dir() -> Path:
    directory = ROOT / "generations"
    if directory.resolve() != directory:
        raise ValueError(
            "generations/ must be located directly inside the Scrawler checkout."
        )
    return directory


def create_job(title: str) -> Path:
    base = generations_dir()
    base.mkdir(exist_ok=True)
    label = re.sub(r"[^\w-]+", "_", title.strip()).strip("_-")[:40] or "pages"
    while True:
        job = (
            base / f"{date.today().isoformat()}_mcp_{label}_{uuid4().hex[:12]}"
        )
        try:
            job.mkdir()
            return job
        except FileExistsError:
            continue


async def stop_generation(process: asyncio.subprocess.Process) -> None:
    with CancelScope(shield=True):
        if process.returncode is None:
            if sys.platform == "win32":
                taskkill = (
                    Path(os.environ.get("SystemRoot", r"C:\Windows"))
                    / "System32/taskkill.exe"
                )
                try:
                    await asyncio.to_thread(
                        subprocess.run,
                        [str(taskkill), "/T", "/F", "/PID", str(process.pid)],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=10,
                        creationflags=subprocess.CREATE_NO_WINDOW,
                    )
                except (OSError, subprocess.TimeoutExpired):
                    pass
            else:
                # The generator leads its own process group (see PROCESS_OPTIONS).
                await asyncio.to_thread(kill_group, process.pid)
            if process.returncode is None:
                try:
                    process.kill()
                except ProcessLookupError:
                    pass
        await process.wait()


def kill_group(pid: int) -> None:
    try:
        os.killpg(pid, signal.SIGKILL)
    except OSError:
        pass


async def run_generator(
    command: list[str], log_path: Path, timeout: int
) -> int:
    environment = dict(os.environ, PYTHONUTF8="1", PATH=search_path())
    with log_path.open("wb") as log:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=ROOT,
            env=environment,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            **PROCESS_OPTIONS,
        )
        try:
            return await asyncio.wait_for(process.wait(), timeout)
        except (TimeoutError, asyncio.CancelledError):
            await stop_generation(process)
            raise


def log_summary(log_path: Path, *, include_tail: bool = False) -> dict:
    if not log_path.is_file():
        return {}
    with log_path.open("rb") as stream:
        stream.seek(max(0, log_path.stat().st_size - 16384))
        log = stream.read().decode("utf-8", errors="replace")
    lines = [
        re.sub(r"\x1b\[[0-?]*[ -/]*[@-~]", "", line).strip()
        for line in log.splitlines()
    ]
    unchecked = next(
        (
            line.split(":", 1)[1].split()
            for line in reversed(lines)
            if line.startswith("Symbols the classifier does not check:")
        ),
        [],
    )
    summary = {
        "summary": next((line for line in reversed(lines) if line), ""),
        "unchecked_symbols": unchecked,
    }
    if include_tail:
        summary["log_tail"] = "\n".join(line for line in lines if line)[-4000:]
    return summary


def result(data: dict, *, error: bool = False) -> CallToolResult:
    return CallToolResult(
        isError=error,
        structuredContent=data,
        content=[
            TextContent(type="text", text=json.dumps(data, ensure_ascii=False))
        ],
    )


def finish(
    job: Path, data: dict, count: int, check_only: bool
) -> CallToolResult:
    work, output = job / "work", job / "output"
    report_path = work / (
        "layout-check.json" if check_only else "layout-report.json"
    )
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if len(report["pages"]) != count:
        raise ValueError(f"Expected {count} pages in {report_path.name}.")
    checked = {"report_path": str(report_path), "report": report}
    if check_only:
        return result({
            **data,
            **checked,
            "status": "checked",
            "visual_review": "not_rendered",
        })
    pages_pdf = output / "pages.pdf"
    pages = [
        {
            extension: str(output / f"page{n}.{extension}")
            for extension in ("png", "svg", "pdf")
        }
        for n in range(1, count + 1)
    ]
    expected = {
        pages_pdf,
        *(Path(path) for page in pages for path in page.values()),
    }
    if (
        not output.is_dir()
        or set(output.iterdir()) != expected
        or any(
            not path.is_file() or not path.stat().st_size for path in expected
        )
    ):
        raise ValueError(
            "The output directory does not contain the complete set of A4 exports."
        )
    sheets = [
        (int(match[1] or 1), str(path))
        for path in work.iterdir()
        if (match := REVIEW_PNG.fullmatch(path.name)) and path.is_file()
    ]
    return result({
        **data,
        **checked,
        "status": "generated",
        "output_dir": str(output),
        "pages_pdf": str(pages_pdf),
        "page_files": pages,
        "review_sheets": [path for _, path in sorted(sheets)],
        "visual_review": "pending",
    })


@server.tool(annotations=ToolAnnotations(destructiveHint=False))
async def generate_pages(
    pages: Pages,
    title: Annotated[str, Field(min_length=1, max_length=120)] = "pages",
    seed: Annotated[int, Field(strict=True, ge=-(2**31), le=2**31 - 1)] = 42,
    margin_mm: Annotated[float, Field(ge=5, le=15, allow_inf_nan=False)] = 6,
    check_seeds: Annotated[int, Field(strict=True, ge=0, le=30)] = 0,
    check_only: bool = False,
    reference_name: Annotated[
        str | None,
        Field(
            description="Base name of a prepared NPY/TXT pair in references/."
        ),
    ] = None,
    timeout_seconds: Annotated[int, Field(strict=True, ge=1, le=3600)] = 600,
) -> CallToolResult:
    """Run Scrawler locally in a new job. Check layout only or export A4 PNG, SVG and PDF."""
    errors = validate_sources(pages)
    if errors:
        return result(
            {"status": "error", "code": "invalid_source", "errors": errors},
            error=True,
        )
    try:
        generator = generator_path()
        reference_kind, npy, transcription = reference_files(reference_name)
    except (RuntimeError, OSError, ValueError) as exc:
        return result(
            {"status": "error", "code": "setup_error", "message": str(exc)},
            error=True,
        )

    async with GENERATION_LOCK:
        data = {}
        try:
            job = create_job(title)
            data.update(job_id=job.name, job_dir=str(job))
            work = job / "work"
            reference = work / "reference"
            reference.mkdir(parents=True)
            paths = [work / source_name(i) for i in range(1, len(pages) + 1)]
            for path, page in zip(paths, pages):
                path.write_text(page, encoding="utf-8", newline="")
            shutil.copyfile(npy, reference / "sample.npy")
            (reference / "sample.txt").write_bytes(transcription)
            log = work / "generation.log"
            command = [
                *generator,
                "--input",
                *map(str, paths),
                "--seed",
                str(seed),
                "--margin-mm",
                str(margin_mm),
                "--check-seeds",
                str(check_seeds),
                "--reference",
                str(reference / "sample.npy"),
                "--reference-text",
                str(reference / "sample.txt"),
            ]
            if check_only:
                command.append("--check-only")
            data.update(
                source_paths=[str(path) for path in paths],
                log_path=str(log),
                reference={"kind": reference_kind, "name": npy.stem},
            )
            (work / "request.json").write_text(
                json.dumps(
                    {
                        **data,
                        "title": title,
                        "seed": seed,
                        "margin_mm": margin_mm,
                        "check_seeds": check_seeds,
                        "check_only": check_only,
                        "timeout_seconds": timeout_seconds,
                        "command": command,
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            try:
                exit_code = await run_generator(command, log, timeout_seconds)
            except TimeoutError:
                return result(
                    {
                        **data,
                        **log_summary(log, include_tail=True),
                        "status": "error",
                        "code": "timeout",
                        "message": f"Scrawler exceeded {timeout_seconds} seconds.",
                    },
                    error=True,
                )
            data.update(
                log_summary(log, include_tail=bool(exit_code)),
                exit_code=exit_code,
            )
            if exit_code:
                return result(
                    {
                        **data,
                        "status": "error",
                        "code": "generation_failed",
                        "message": "generate.py returned an error. See generation.log.",
                    },
                    error=True,
                )
            return finish(job, data, len(paths), check_only)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            return result(
                {
                    **data,
                    "status": "error",
                    "code": "job_error",
                    "message": str(exc),
                },
                error=True,
            )


def artifact_png(job_id: str, filename: str) -> Path:
    if not JOB_ID.fullmatch(job_id):
        raise ValueError("Use a job_id returned by generate_pages.")
    if PAGE_PNG.fullmatch(filename):
        folder = "output"
    elif REVIEW_PNG.fullmatch(filename):
        folder = "work"
    else:
        raise ValueError(
            "Use a generated page PNG or review-sheet PNG file name."
        )
    path = generations_dir() / job_id / folder / filename
    if path.resolve() != path or not path.is_file():
        raise ValueError("The PNG was not found in that job.")
    return path


@server.tool(
    annotations=ToolAnnotations(readOnlyHint=True), structured_output=False
)
def inspect_image(
    job_id: str,
    filename: str,
    box: Annotated[
        tuple[int, int, int, int] | None,
        Field(
            description="Pixel bounds [left, top, right, bottom] in the original PNG."
        ),
    ] = None,
    max_side: Annotated[int, Field(strict=True, ge=400, le=2400)] = 2000,
) -> list[TextContent | ImageContent]:
    """Return one generated PNG to the MCP client, optionally cropped for visual review."""
    path = artifact_png(job_id, filename)
    with PillowImage.open(path, formats=["PNG"]) as image:
        width, height = image.size
        if box is not None:
            left, top, right, bottom = box
            if not (
                0 <= left < right <= width and 0 <= top < bottom <= height
            ):
                raise ValueError(
                    f"Crop must be nonempty and fit inside {width} × {height} pixels."
                )
            image = image.crop(box)
        image.thumbnail((max_side, max_side), PillowImage.Resampling.LANCZOS)
        with io.BytesIO() as data:
            image.save(data, format="PNG")
            preview = Image(
                data=data.getvalue(), format="png"
            ).to_image_content()
    caption = f"{filename} · original {width} × {height} px · crop {list(box) if box else 'full'}"
    return [TextContent(type="text", text=caption), preview]


if __name__ == "__main__":
    server.run(transport="stdio")
