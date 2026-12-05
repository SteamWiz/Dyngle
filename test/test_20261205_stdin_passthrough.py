from contextlib import contextmanager
import os
import sys

from wizlib.config_handler import ConfigHandler

from dyngle import DyngleApp
from dyngle.model.operation import run_subprocess

from test import DyngleTestCase


# Reads one line from stdin and echoes it back in upper case
READ_LINE = "import sys; print(sys.stdin.readline().strip().upper())"

# Reports everything it got on stdin, on stderr, so it works when stdout
# is suppressed
REPORT_STDIN = "import sys; sys.stderr.write(repr(sys.stdin.read()))"


@contextmanager
def dyngle_stdin(text: str):
    """Make Dyngle's own stdin (file descriptor 0) a pipe holding text, as
    if the user had typed it. Child processes that inherit stdin read it."""
    read_fd, write_fd = os.pipe()
    os.write(write_fd, text.encode())
    os.close(write_fd)
    saved = os.dup(0)
    os.dup2(read_fd, 0)
    os.close(read_fd)
    try:
        yield
    finally:
        os.dup2(saved, 0)
        os.close(saved)


def app_with(operations: dict):
    a = DyngleApp()
    a.config = ConfigHandler.setup(
        {
            "dyngle": {
                "constants": {
                    "py": sys.executable,
                    "read-line": READ_LINE,
                    "report-stdin": REPORT_STDIN,
                },
                "operations": operations,
            }
        }
    )
    return a


class TestStdinPassthrough(DyngleTestCase):

    def test_run_subprocess_inherits_stdin(self):
        with dyngle_stdin("hello from stdin\n"), self.patchout() as o, \
                self.patcherr() as e:
            code, output = run_subprocess([sys.executable, "-c", READ_LINE])
        self.assertEqual(code, 0)
        self.assertEqual(output, "")
        self.assertIn("HELLO FROM STDIN", o.getvalue())

    def test_step_reads_dyngle_stdin_then_next_step_runs(self):
        a = app_with(
            {"interactive": ["{{py}} -c {{read-line}}", "echo after"]}
        )
        with dyngle_stdin("typed line\n"), self.patchout() as o, \
                self.patcherr() as e, self.patch_stream(""):
            a.parse_run("run", "interactive")
        out = o.getvalue()
        self.assertIn("TYPED LINE", out)
        self.assertIn("after", out)
        self.assertLess(out.index("TYPED LINE"), out.index("after"))

    def test_input_step_gets_only_its_input(self):
        a = app_with(
            {
                "send": {
                    "constants": {"msg": "given input"},
                    "steps": ["msg -> {{py}} -c {{report-stdin}}"],
                }
            }
        )
        with dyngle_stdin("other data\n"), self.patchout() as o, \
                self.patcherr() as e, self.patch_stream(""):
            a.parse_run("run", "send")
        self.assertIn("'given input'", e.getvalue())
        self.assertNotIn("other data", e.getvalue())

    def test_capture_step_does_not_read_dyngle_stdin(self):
        a = app_with(
            {
                "capture": {
                    "returns": "out",
                    "steps": ["{{py}} -c {{read-line}} => out"],
                }
            }
        )
        with dyngle_stdin("other data\n"), self.patchout() as o, \
                self.patcherr() as e, self.patch_stream(""):
            a.parse_run("run", "capture")
        self.assertNotIn("OTHER DATA", o.getvalue())

    def test_suppressed_stdout_does_not_inherit_stdin(self):
        # Under the MCP server, Dyngle's stdin carries the protocol, so a
        # step whose stdout is suppressed must not read from it.
        with dyngle_stdin("protocol bytes\n"), self.patchout() as o, \
                self.patcherr() as e:
            code, output = run_subprocess(
                [sys.executable, "-c", REPORT_STDIN], show_stdout=False
            )
        self.assertEqual(code, 0)
        self.assertEqual(e.getvalue(), "''")
        self.assertEqual(o.getvalue(), "")

    def test_suppressed_stdout_is_discarded(self):
        with self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess(
                [sys.executable, "-c", "print('hidden')"], show_stdout=False
            )
        self.assertEqual(code, 0)
        self.assertEqual(o.getvalue(), "")

    def test_streamed_output_keeps_text_mode_behaviour(self):
        script = (
            "import sys; sys.stdout.buffer.write("
            "'a\\r\\nb\\u00e9'.encode() + b'\\xff'); "
            "sys.stderr.write('err')"
        )
        with self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess([sys.executable, "-c", script])
        self.assertEqual(code, 0)
        self.assertEqual(o.getvalue(), "a\nb\u00e9\ufffd\n")
        self.assertEqual(e.getvalue(), "err")
