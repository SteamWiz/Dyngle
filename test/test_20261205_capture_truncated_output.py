import sys

from wizlib.config_handler import ConfigHandler

from dyngle import DyngleApp
from dyngle.model.operation import run_subprocess

from test import DyngleTestCase


PAYLOAD_SIZE = 500_000

# Mimics a Node.js CLI: stdout is non-blocking, a large payload is written,
# anything the destination can't take immediately is abandoned, and the
# process exits at once without flushing. Into a pipe this loses everything
# past the pipe buffer (~64 KB); into a regular file every write completes.
NON_FLUSHING_WRITER = f"""
import os
os.set_blocking(1, False)
data = b'x' * {PAYLOAD_SIZE}
written = 0
while written < len(data):
    try:
        written += os.write(1, data[written:])
    except BlockingIOError:
        break
os._exit(0)
"""


class TestCaptureTruncatedOutput(DyngleTestCase):

    def test_run_subprocess_captures_full_payload(self):
        with self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess(
                [sys.executable, "-c", NON_FLUSHING_WRITER],
                show_stdout=False,
                capture_stdout=True,
            )
        self.assertEqual(code, 0)
        self.assertEqual(len(output), PAYLOAD_SIZE)
        self.assertEqual(o.getvalue(), "")

    def test_assigned_step_captures_full_payload(self):
        a = DyngleApp()
        a.config = ConfigHandler.setup(
            {
                "dyngle": {
                    "operations": {
                        "big": {
                            "constants": {
                                "py": sys.executable,
                                "code": NON_FLUSHING_WRITER,
                            },
                            "returns": "out",
                            "steps": ["{{py}} -c {{code}} => out"],
                        }
                    }
                }
            }
        )
        with self.patchout() as o, self.patcherr() as e, self.patch_stream(""):
            a.parse_run("run", "big")
        self.assertEqual(o.getvalue().strip(), "x" * PAYLOAD_SIZE)

    def test_capture_keeps_stderr_streaming_and_input(self):
        script = (
            "import sys; data = sys.stdin.read(); "
            "sys.stderr.write('err-line'); sys.stdout.write(data.upper())"
        )
        with self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess(
                [sys.executable, "-c", script],
                input="hello\r\nworld",
                show_stdout=False,
                capture_stdout=True,
            )
        self.assertEqual(code, 0)
        self.assertEqual(output, "HELLO\nWORLD")
        self.assertIn("err-line", e.getvalue())

    def test_capture_with_show_stdout_prints(self):
        with self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess(
                [sys.executable, "-c", "print('shown')"],
                show_stdout=True,
                capture_stdout=True,
            )
        self.assertEqual(output, "shown\n")
        self.assertIn("shown", o.getvalue())

    def test_non_capture_path_still_prints(self):
        with self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess(
                [sys.executable, "-c", "print('streamed')"],
                show_stdout=True,
                capture_stdout=False,
            )
        self.assertEqual(code, 0)
        self.assertEqual(output, "")
        self.assertIn("streamed", o.getvalue())

    def test_non_capture_path_passes_input(self):
        script = "import sys; print(sys.stdin.read().upper())"
        with self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess(
                [sys.executable, "-c", script],
                input="payload",
                show_stdout=True,
                capture_stdout=False,
            )
        self.assertEqual(code, 0)
        self.assertIn("PAYLOAD", o.getvalue())
