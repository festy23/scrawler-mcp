"""Local PDF → checked transcription → marked TXT per A4 sheet → Scrawler."""

import argparse
from contextlib import contextmanager
from datetime import datetime
from hashlib import file_digest
from itertools import count
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys

from pydantic import ValidationError

from scrawler_mcp import runtime
from scrawler_mcp.pdf.job import PdfJob, PdfOptions, PdfReference, PdfRun
from scrawler_mcp.render.cache import load_cache
from scrawler_mcp.render.paginate import paginate
from scrawler_mcp.pdf.content import prepare_content
from scrawler_mcp.pdf.extract import extract_pdf
from scrawler_mcp.pdf.markup import build_flow, markup
from scrawler_mcp.source import parse_marked_page, parse_sources

ROOT = runtime.ROOT
MODEL = ROOT / "model"
PYTHON = runtime.environment_python(MODEL / ".venv")


def _read(path):
    return json.loads(path.read_text(encoding="utf-8-sig"))


def _write(path, content):
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(content, encoding="utf-8")
    temporary.replace(path)


def _json(path, value):
    _write(path, json.dumps(value, ensure_ascii=False, indent=2) + "\n")


def _digest(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _new_job(pdf: Path) -> Path:
    name = (
        re.sub(r"[^\w-]+", "_", pdf.stem, flags=re.UNICODE).strip("_")[:65]
        or "document"
    )
    base = ROOT / "generations" / f"{datetime.now():%Y-%m-%d}_pdf_{name}"
    suffixes = count(2)
    job = base
    while True:
        try:
            job.mkdir()
        except FileExistsError:
            job = base.with_name(f"{base.name}_{next(suffixes)}")
            continue
        work = job / "work"
        work.mkdir()
        return work


@contextmanager
def _lock(work):
    # An OS-held lock also releases if the process is interrupted or terminated.
    with (work / ".pdf-job.lock").open("a+b") as lock:
        if os.name == "nt":
            import msvcrt

            lock.seek(0)
            try:
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as error:
                raise ValueError(
                    f"Another conversion is using {work}."
                ) from error
        else:
            import fcntl

            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except OSError as error:
                raise ValueError(
                    f"Another conversion is using {work}."
                ) from error
        yield


def _snapshot_reference(work, args, job: PdfJob):
    directory = work / "pdf-reference"
    paths = (directory / "sample.npy", directory / "sample.txt")
    if not args.reference and all(path.is_file() for path in paths):
        return paths
    directory.mkdir(exist_ok=True)
    if args.reference:
        original = (args.reference, args.reference_text)
    else:
        original = (
            ROOT / "references/my_line.npy",
            ROOT / "references/my_line.txt",
        )
    if not all(path.is_file() for path in original):
        raise ValueError(
            "Handwriting reference is missing. Supply both --reference and --reference-text."
        )
    for source, target in zip(original, paths):
        if source.resolve() != target.resolve():
            shutil.copyfile(source, target)
    job.reference = [
        PdfReference(original=str(source.resolve()), sha256=_digest(target))
        for source, target in zip(original, paths)
    ]
    return paths


def _run(module, interpreter, arguments, cwd):
    # Same child environment as generate.py: UTF-8 Python and the programs recorded by the installer.
    environment = dict(os.environ, PYTHONUTF8="1", PATH=runtime.search_path())
    subprocess.run(
        [str(interpreter), "-m", module, *map(str, arguments)],
        cwd=cwd,
        check=True,
        env=environment,
    )


def _publish_sources(work, page_specs, figures):
    texts = {
        f"page_{number:02}.txt": markup(number, sections, figures)
        for number, sections in enumerate(page_specs, 1)
    }
    previous = [
        path
        for path in work.glob("page_*.txt")
        if path.is_file()
        and re.fullmatch(r"page_\d+\.txt", path.name)
        and (
            path.name not in texts
            or path.read_text(encoding="utf-8-sig") != texts[path.name]
        )
    ]
    if previous:
        history = work / "pdf-page-history"
        history.mkdir(exist_ok=True)
        archive = history / datetime.now().strftime("%Y%m%d-%H%M%S-%f")
        archive.mkdir()
        for path in previous:
            path.replace(archive / path.name)
    files = []
    for name, value in texts.items():
        path = work / name
        _write(path, value)
        files.append(path)
    return files


def _process(work, args, overrides: PdfOptions):
    output = work.parent / "output"
    if output.exists():
        raise FileExistsError(
            f"Output already exists at {output}. Start a new job to preserve it."
        )
    manifest = work / "pdf-job.json"
    src = work / "source.pdf"
    if args.input:
        shutil.copyfile(args.input, src)
        job = PdfJob(
            input=str(args.input.resolve()), source_sha256=_digest(src)
        )
    else:
        saved = _read(manifest)
        if saved["version"] != 1 or _digest(src) != saved["source_sha256"]:
            raise ValueError(
                "The PDF job format or the stored source.pdf changed. Start a new job."
            )
        job = PdfJob.model_validate(saved)
    options = job.options.merge(overrides)
    job.options = options
    job.runs.append(
        PdfRun(arguments=sys.argv[1:], prepare_only=args.prepare_only)
    )
    _write(manifest, job.manifest_json())

    extract_path = work / "pdf-extracted.json"
    extract_options = {"ocr": options.ocr, "ocr_lang": options.ocr_lang}
    fresh = (
        not extract_path.exists() or job.extraction_options != extract_options
    )
    if fresh:
        extracted = extract_pdf(
            src,
            work,
            ocr={"off": "never"}.get(options.ocr, options.ocr),
            ocr_lang=options.ocr_lang,
        )
        _json(extract_path, extracted)
        job.extraction_options = extract_options
        _write(manifest, job.manifest_json())
    else:
        extracted = _read(extract_path)
    applied_review = work / "pdf-review-applied.json"
    review_file = args.review_file
    if review_file is None and not fresh and applied_review.exists():
        review_file = applied_review
    content = prepare_content(extracted, work, review_file)
    _json(work / "pdf-content.json", content)
    if content["review_required"]:
        print(f"Review required: {work / 'pdf-review.json'}", flush=True)
        return 3
    if review_file and review_file.resolve() != applied_review.resolve():
        shutil.copyfile(review_file, applied_review)

    reference, reference_text = _snapshot_reference(work, args, job)
    _write(manifest, job.manifest_json())
    margin = options.margin_mm
    sections, figures = build_flow(content["pages"], margin)
    draft = work / "pdf-flow.scrawler"
    text = markup(1, sections, figures)
    draft_page = parse_marked_page(text, draft)
    _write(draft, text)
    # The worker exits together with this process and honours SCRAWLER_DISABLE_MKLDNN, as in generate.py.
    _run(
        "scrawler_mcp.render.ink_worker",
        PYTHON,
        [
            "--launcher-pid",
            os.getpid(),
            draft,
            "--ref",
            reference,
            "--ref-text",
            reference_text,
        ],
        MODEL,
    )

    cache = load_cache(work / "ink-cache.json")
    seed = options.seed
    checked = options.check_seeds
    plan = paginate(
        draft_page.blocks,
        cache,
        seed,
        margin,
        page_count=options.pages or None,
        check_seeds=checked,
        min_size_factor=options.min_size_factor,
    )
    pages = [page.blocks for page in plan.document.pages]
    by_id = {section.id: section for section in sections}
    page_specs = [[by_id[block.id] for block in page] for page in pages]
    sources = _publish_sources(work, page_specs, figures)
    if parse_sources(sources) != plan.document:
        raise ValueError(
            "Per-page TXT serialization changed the checked content."
        )
    page_numbers = {
        block.id: index
        for index, page in enumerate(pages, 1)
        for block in page
    }
    _json(
        work / "pdf-pagination.json",
        {
            "requested_pages": options.pages or None,
            "size_factor": plan.scale.size_factor,
            "density": plan.scale.density,
            "sources": [path.name for path in sources],
            "pages": [
                [
                    {
                        "id": block.id,
                        "source_items": [
                            x["id"] for x in by_id[block.id].items
                        ],
                    }
                    for block in page
                ]
                for page in pages
            ],
            "figures": [
                {**figure, "output_page": page_numbers[figure["anchor"]]}
                for figure in figures
            ],
        },
    )
    export_args = [
        *sources,
        "--seed",
        seed,
        "--margin-mm",
        margin,
        "--check-seeds",
        checked,
        "--size-factor",
        plan.scale.size_factor,
        "--density",
        plan.scale.density,
    ]
    if args.prepare_only:
        export_args.append("--check-only")
    _run("scrawler_mcp.render.export", sys.executable, export_args, ROOT)
    print(f"Per-page TXT: {work}", flush=True)
    if not args.prepare_only:
        print(f"PDF: {output / 'pages.pdf'}", flush=True)
    return 0


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    start = cli.add_mutually_exclusive_group(required=True)
    start.add_argument("--input", type=Path)
    start.add_argument("--resume", type=Path)
    cli.add_argument("--pages", type=int)
    cli.add_argument("--min-size-factor", type=float)
    cli.add_argument("--ocr", choices=("auto", "always", "off"))
    cli.add_argument("--ocr-lang")
    cli.add_argument("--review-file", type=Path)
    cli.add_argument("--seed", type=int)
    cli.add_argument("--margin-mm", type=float)
    cli.add_argument("--check-seeds", type=int)
    cli.add_argument("--reference", type=Path)
    cli.add_argument("--reference-text", type=Path)
    cli.add_argument("--prepare-only", action="store_true")
    args = cli.parse_args()
    if (args.reference is None) != (args.reference_text is None):
        cli.error(
            "--reference and --reference-text must be supplied together."
        )
    try:
        overrides = PdfOptions.model_validate({
            key: value
            for key, value in vars(args).items()
            if key in PdfOptions.model_fields and value is not None
        })
    except ValidationError as exc:
        error = exc.errors()[0]
        flag = str(error["loc"][0]).replace("_", "-")
        cli.error(f"--{flag}: {error['msg']}")
    try:
        if args.input:
            if not args.input.is_file() or args.input.suffix.lower() != ".pdf":
                raise ValueError("Pass an existing .pdf file as --input.")
            work = _new_job(args.input)
        else:
            work = args.resume.resolve() / "work"
            if not (work / "pdf-job.json").is_file():
                raise ValueError(
                    "--resume must name a job directory containing work/pdf-job.json."
                )
        print(f"Job: {work.parent}", flush=True)
        with _lock(work):
            return _process(work, args, overrides)
    except (
        OSError,
        ValueError,
        RuntimeError,
        subprocess.CalledProcessError,
    ) as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())
