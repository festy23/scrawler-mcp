"""Unit and official SDK STDIO tests for the local MCP server."""

import asyncio
import base64
import csv
from datetime import timedelta
from importlib.util import find_spec
import io
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sdk = find_spec("mcp")
if sdk is None or sdk.origin is None or find_spec("PIL") is None:
    raise unittest.SkipTest(
        "Install the MCP script dependencies to run these tests."
    )

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.types import ImageContent
from PIL import Image

from scrawler_mcp import mcp_server
from scrawler_mcp import runtime


PAGE = """// @page id=01 format=A4
// @block id=B01 role=setup task=12
12
Условие $x^2=1$.
// @endblock
"""


def report(page_count):
    return {
        "seed": 42,
        "pages": [{} for _ in range(page_count)],
        "recognition_warnings": [],
        "quality": {"summary": {}, "flagged": []},
    }


async def running(pid):
    """Whether a process still exists, polling briefly because a killed process needs a moment to go."""
    if sys.platform == "win32":
        tasklist = Path(os.environ["SystemRoot"]) / "System32/tasklist.exe"
        for _ in range(20):
            output = subprocess.check_output([
                str(tasklist),
                "/FI",
                f"PID eq {pid}",
                "/FO",
                "CSV",
                "/NH",
            ])
            entries = csv.reader(output.decode(errors="replace").splitlines())
            if not any(row[1:2] == [str(pid)] for row in entries):
                return False
            await asyncio.sleep(0.5)
        return True
    for _ in range(20):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except PermissionError:
            pass
        await asyncio.sleep(0.5)
    return True


class LocalToolsTest(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        patched = patch.object(mcp_server, "ROOT", self.root)
        patched.start()
        self.addCleanup(patched.stop)

    def test_generator_needs_the_model_environment_and_uv(self):
        with patch.object(mcp_server, "tool_path", lambda name: None):
            with self.assertRaisesRegex(
                RuntimeError, "Missing model/.venv, uv"
            ):
                mcp_server.generator_path()
            python = runtime.environment_python(self.root / "model/.venv")
            python.parent.mkdir(parents=True)
            python.touch()
            with self.assertRaisesRegex(RuntimeError, "Missing uv"):
                mcp_server.generator_path()
        command = mcp_server.generator_path()
        self.assertEqual(command[:3], [sys.executable, "-X", "utf8"])
        self.assertTrue(command[3].endswith("generate.py"))

    def test_source_validation_requires_exactly_one_explicit_page(self):
        self.assertEqual(mcp_server.validate_sources([PAGE]), [])
        no_header = PAGE.split("\n", 1)[1]
        invalid_figure = PAGE + "// @figure id=F1 anchor=other"
        second_page = PAGE.replace("id=01", "id=02")
        incomplete_math = PAGE.replace("x^2=1$", "x^2=1")
        errors = mcp_server.validate_sources([
            no_header,
            invalid_figure,
            PAGE + second_page,
            incomplete_math,
        ])
        self.assertEqual(len(errors), 4)
        self.assertIn("page_01.txt:1:", errors[0])
        self.assertIn("anchor", errors[1])
        self.assertIn("one @page", errors[2])
        self.assertIn("Unclosed LaTeX", errors[3])

    def test_reference_default_fallback_and_custom_path_boundary(self):
        examples = self.root / "model/examples"
        examples.mkdir(parents=True)
        (examples / "ref_hwr200.npy").touch()
        (examples / "ref_hwr200.json").write_text(
            '{"text": "Пример"}', encoding="utf-8"
        )
        self.assertEqual(mcp_server.reference_files(None)[0], "public_hwr200")

        refs = self.root / "references"
        refs.mkdir()
        (refs / "my_line.npy").touch()
        self.assertEqual(mcp_server.reference_files(None)[0], "public_hwr200")
        (refs / "my_line.txt").write_text("Мой образец", encoding="utf-8")
        self.assertEqual(mcp_server.reference_files(None)[0], "personal")
        self.assertEqual(mcp_server.reference_files("my_line")[0], "custom")
        with self.assertRaises(ValueError):
            mcp_server.reference_files("../my_line")

    def test_job_creation_is_unique_and_an_incomplete_export_cannot_pass(self):
        job = mcp_server.create_job("Проба / текст")
        other = mcp_server.create_job("Проба / текст")
        self.assertNotEqual(job, other)
        self.assertEqual(job.parent, self.root / "generations")
        work = job / "work"
        work.mkdir()
        (work / "layout-report.json").write_text(
            json.dumps(report(1)), encoding="utf-8"
        )
        with self.assertRaisesRegex(ValueError, "complete set"):
            mcp_server.finish(job, {}, 1, False)
        for job_id, filename in (
            ("../../other", "page1.png"),
            (job.name, "../reference/sample.png"),
        ):
            with self.assertRaises(ValueError):
                mcp_server.artifact_png(job_id, filename)


# Launch the actual server in a separate process with a temporary checkout and
# substitute only the generator. The transport and tool registration are real.
STDIO_FIXTURE = r"""
import json
from pathlib import Path
import sys

sys.path.insert(0, sys.argv[1])
from PIL import Image
from scrawler_mcp import mcp_server as server

server.ROOT = Path(sys.argv[2]).resolve()
server.generator_path = lambda: [sys.executable, '-X', 'utf8', 'generate.py']

async def generator(command, log, timeout):
    work = log.parent
    job = work.parent
    sources = sorted(work.glob('page_*.txt'))
    assert sources[0].read_text(encoding='utf-8').startswith('// @page')
    assert (work / 'reference/sample.txt').read_text(encoding='utf-8') == 'Пробная строка'
    assert command[:5] == [sys.executable, '-X', 'utf8', 'generate.py', '--input']
    assert [Path(path) for path in command[5:command.index('--seed')]] == sources
    options = dict(zip(command[command.index('--seed')::2], command[command.index('--seed') + 1::2]))
    margin = float(options.pop('--margin-mm'))
    assert margin == 6 and 5 <= margin <= 15, options
    assert options == {'--seed': '42', '--check-seeds': '0',
                       '--reference': str(work / 'reference/sample.npy'),
                       '--reference-text': str(work / 'reference/sample.txt')}, options
    log.write_text('Symbols the classifier does not check: α β\n1 A4 pages.\n', encoding='utf-8')
    if timeout == 1:
        raise TimeoutError
    if '--check-only' in command:
        report_name = 'layout-check.json'
    else:
        report_name = 'layout-report.json'
        output = job / 'output'
        output.mkdir()
        (output / 'pages.pdf').write_bytes(b'%PDF')
        for i in range(1, len(sources) + 1):
            (output / f'page{i}.pdf').write_bytes(b'%PDF')
            (output / f'page{i}.svg').write_text('<svg/>', encoding='utf-8')
            Image.new('RGB', (2480, 3508), 'white').save(output / f'page{i}.png')
        Image.new('RGB', (800, 2200), 'white').save(work / 'review-sheet.png')
    report = {'pages': [{} for _ in sources], 'quality': {'summary': {'weak': 1}},
              'recognition_warnings': [], 'size_factor': 0.97}
    (work / report_name).write_text(json.dumps(report), encoding='utf-8')
    return 0

server.run_generator = generator
server.server.run(transport='stdio')
"""


class StdioTest(unittest.IsolatedAsyncioTestCase):
    async def test_generator_timeout_terminates_process_tree(self):
        child_code = (
            "import subprocess, sys, time; "
            "child = subprocess.Popen([sys.executable, '-c', 'import time; time.sleep(30)']); "
            "print(child.pid, flush=True); time.sleep(30)"
        )
        with TemporaryDirectory() as temporary:
            log = Path(temporary) / "generation.log"
            with self.assertRaises(TimeoutError):
                await mcp_server.run_generator(
                    [sys.executable, "-c", child_code], log, 2
                )
            child_pid = int(log.read_text(encoding="utf-8").strip())
            self.assertFalse(await running(child_pid))

    async def test_generator_children_get_utf8_and_the_recorded_path(self):
        with TemporaryDirectory() as temporary:
            folder = Path(temporary).resolve()
            program = (
                folder / "tools" / ("node.exe" if os.name == "nt" else "node")
            )
            program.parent.mkdir()
            program.touch()
            program.chmod(0o755)
            (folder / "record.json").write_text(
                json.dumps({"tools": {"node": str(program)}}), encoding="utf-8"
            )
            log = folder / "generation.log"
            code = "import os; print(os.environ['PYTHONUTF8']); print(os.environ['PATH'].split(os.pathsep)[0])"
            with patch.object(
                runtime, "INSTALL_RECORD", folder / "record.json"
            ):
                self.assertEqual(
                    await mcp_server.run_generator(
                        [sys.executable, "-c", code], log, 60
                    ),
                    0,
                )
            utf8, first = log.read_text(encoding="utf-8").splitlines()
            self.assertEqual((utf8, first), ("1", str(program.parent)))

    async def test_stdio_handshake_validation_generation_and_image(self):
        with TemporaryDirectory() as temporary:
            model = Path(temporary) / "model/examples"
            model.mkdir(parents=True)
            (model / "ref_hwr200.npy").touch()
            (model / "ref_hwr200.json").write_text(
                '{"text": "Пробная строка"}', encoding="utf-8"
            )
            params = StdioServerParameters(
                command=sys.executable,
                args=[
                    "-c",
                    STDIO_FIXTURE,
                    str(runtime.ROOT / "src"),
                    temporary,
                ],
            )
            async with stdio_client(params) as (read, write):
                async with ClientSession(
                    read, write, read_timeout_seconds=timedelta(seconds=30)
                ) as client:
                    startup = await client.initialize()
                    self.assertIn(
                        "preserve its content, order and notation",
                        startup.instructions,
                    )
                    listing = await client.list_tools()
                    self.assertEqual(
                        {item.name for item in listing.tools},
                        {"validate_pages", "generate_pages", "inspect_image"},
                    )
                    valid = await client.call_tool(
                        "validate_pages", {"pages": [PAGE]}
                    )
                    self.assertEqual(
                        valid.structuredContent,
                        {"valid": True, "page_count": 1, "errors": []},
                    )

                    rejected = await client.call_tool(
                        "generate_pages", {"pages": ["Plain text"]}
                    )
                    self.assertTrue(rejected.isError)
                    self.assertEqual(
                        rejected.structuredContent["code"], "invalid_source"
                    )
                    checked = await client.call_tool(
                        "generate_pages", {"pages": [PAGE], "check_only": True}
                    )
                    self.assertFalse(checked.isError, checked)
                    self.assertEqual(
                        checked.structuredContent["status"], "checked"
                    )
                    self.assertTrue(
                        checked.structuredContent["report_path"].endswith(
                            "layout-check.json"
                        )
                    )

                    generated = await client.call_tool(
                        "generate_pages", {"pages": [PAGE], "title": "Проба"}
                    )
                    self.assertFalse(generated.isError, generated)
                    data = generated.structuredContent
                    self.assertEqual(data["status"], "generated")
                    self.assertEqual(data["visual_review"], "pending")
                    self.assertEqual(
                        data["reference"]["kind"], "public_hwr200"
                    )
                    self.assertEqual(
                        data["report"]["quality"]["summary"], {"weak": 1}
                    )
                    self.assertEqual(data["unchecked_symbols"], ["α", "β"])
                    self.assertTrue(
                        data["review_sheets"][0].endswith("review-sheet.png")
                    )
                    self.assertNotEqual(
                        data["job_id"], checked.structuredContent["job_id"]
                    )
                    self.assertTrue(Path(data["pages_pdf"]).is_file())

                    image = await client.call_tool(
                        "inspect_image",
                        {
                            "job_id": data["job_id"],
                            "filename": "page1.png",
                            "box": [0, 0, 400, 200],
                        },
                    )
                    self.assertFalse(image.isError, image)
                    content = image.content[1]
                    self.assertIsInstance(content, ImageContent)
                    self.assertEqual(content.mimeType, "image/png")
                    with Image.open(
                        io.BytesIO(base64.b64decode(content.data))
                    ) as rendered:
                        self.assertEqual(rendered.size, (400, 200))

                    timeout = await client.call_tool(
                        "generate_pages",
                        {"pages": [PAGE], "timeout_seconds": 1},
                    )
                    self.assertTrue(timeout.isError)
                    self.assertEqual(
                        timeout.structuredContent["code"], "timeout"
                    )
                    self.assertTrue(
                        Path(timeout.structuredContent["log_path"]).is_file()
                    )


if __name__ == "__main__":
    unittest.main()
