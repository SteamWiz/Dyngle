import errno
import io
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from dyngle.model import operation
from dyngle.model.operation import run_subprocess

from test import DyngleTestCase

try:
    import pty  # noqa: F401 - only to tell whether pseudo-terminals exist
    HAVE_PTY = sys.platform != "win32"
except ImportError:  # pragma: nocover
    HAVE_PTY = False

ROOT = Path(__file__).resolve().parent.parent

# Succeeds only if the step's stdin and stdout are both terminals
BOTH_TTY = "sh -c 'test -t 0 && test -t 1'"

CONFIG = f"""
dyngle:
  constants:
    msg: given input
  operations:
    tty:
      - {BOTH_TTY}
      - echo after-tty
    fail:
      - sh -c 'exit 3'
      - echo not-reached
    send:
      - msg -> sh -c 'test ! -t 0 && cat'
    capture:
      - sh -c 'test ! -t 1 && echo captured-value' => out
      - echo got-{{{{out}}}}
    stdin-only:
      - sh -c 'test -t 0 && test ! -t 1 && echo stdin-only-ok'
    stdout-only:
      - sh -c 'test ! -t 1 && echo relayed-{{{{name}}}}'
    plain:
      - echo plain-output
"""


def dyngle_command(config: str, operation_key: str) -> list:
    return [sys.executable, "-m", "dyngle", "--config", config, "run",
            operation_key]


def read_until_eof(fd: int) -> bytes:
    """Read everything from a pty master until the other side closes."""
    chunks = []
    while True:
        try:
            chunk = os.read(fd, 4096)
        except OSError as e:  # Linux raises EIO once the slave is closed
            if e.errno == errno.EIO:
                break
            raise  # pragma: nocover
        if not chunk:  # pragma: nocover - BSD/macOS give EOF instead
            break
        chunks.append(chunk)
    return b"".join(chunks)


class CLITestCase(unittest.TestCase):

    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.config = os.path.join(self.tmp.name, "dyngle.yml")
        Path(self.config).write_text(CONFIG)

    def tearDown(self):
        self.tmp.cleanup()

    def env(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT)
        return env


@unittest.skipUnless(HAVE_PTY, "needs a pseudo-terminal")
class TestUnderTerminal(CLITestCase):
    """Dyngle itself runs with a pseudo-terminal as stdin, stdout and
    stderr, as it does when a user runs it in a terminal."""

    def run_in_pty(self, operation_key: str):
        master, slave = os.openpty()
        try:
            proc = subprocess.Popen(
                dyngle_command(self.config, operation_key),
                stdin=slave, stdout=slave, stderr=slave,
                start_new_session=True, env=self.env(), cwd=ROOT,
            )
            os.close(slave)
            slave = None
            output = read_until_eof(master)
            proc.wait(timeout=60)
        finally:
            if slave is not None:  # pragma: nocover
                os.close(slave)
            os.close(master)
        return proc.returncode, output.decode("utf-8", "replace")

    def test_step_is_attached_to_the_terminal(self):
        code, output = self.run_in_pty("tty")
        self.assertEqual(code, 0, output)
        self.assertNotIn("Step failed", output)
        # Dyngle goes on to the next step afterwards
        self.assertIn("after-tty", output)

    def test_exit_code_is_handled_as_before(self):
        code, output = self.run_in_pty("fail")
        self.assertNotEqual(code, 0)
        self.assertIn("Step failed with code 3", output)
        self.assertNotIn("not-reached", output)

    def test_input_step_gets_only_its_input(self):
        code, output = self.run_in_pty("send")
        self.assertEqual(code, 0, output)
        self.assertIn("given input", output)

    def test_capture_still_works(self):
        code, output = self.run_in_pty("capture")
        self.assertEqual(code, 0, output)
        self.assertIn("got-captured-value", output)


class TestNotUnderTerminal(CLITestCase):

    def run_piped(self, operation_key: str, **streams):
        streams.setdefault("stdin", subprocess.PIPE)
        streams.setdefault("stdout", subprocess.PIPE)
        proc = subprocess.Popen(
            dyngle_command(self.config, operation_key),
            stderr=subprocess.PIPE, env=self.env(), cwd=ROOT, **streams,
        )
        out, err = proc.communicate(input=b"" if proc.stdin else None,
                                    timeout=60)
        return proc.returncode, (out or b"").decode(), err.decode()

    def test_step_is_not_attached(self):
        code, out, err = self.run_piped("tty")
        self.assertNotEqual(code, 0)
        self.assertIn("Step failed with code 1", err)

    def test_output_still_relayed_through_pipe(self):
        code, out, err = self.run_piped("plain")
        self.assertEqual(code, 0, err)
        self.assertEqual(out, "plain-output\n\n")

    def test_capture_still_works(self):
        code, out, err = self.run_piped("capture")
        self.assertEqual(code, 0, err)
        self.assertIn("got-captured-value", out)

    @unittest.skipUnless(HAVE_PTY, "needs a pseudo-terminal")
    def test_terminal_stdin_with_piped_stdout_is_not_attached(self):
        # e.g. `dyngle run op | less`: stdin is still passed through (#2)
        # but stdout stays a pipe
        master, slave = os.openpty()
        try:
            code, out, err = self.run_piped("stdin-only", stdin=slave)
        finally:
            os.close(slave)
            os.close(master)
        self.assertEqual(code, 0, err)
        self.assertIn("stdin-only-ok", out)

    @unittest.skipUnless(HAVE_PTY, "needs a pseudo-terminal")
    def test_piped_stdin_with_terminal_stdout_is_not_attached(self):
        # e.g. `echo 'name: x' | dyngle run op` in a terminal: Dyngle reads
        # the YAML, and the step's stdout is still relayed through a pipe
        master, slave = os.openpty()
        try:
            proc = subprocess.Popen(
                dyngle_command(self.config, "stdout-only"),
                stdin=subprocess.PIPE, stdout=slave, stderr=slave,
                start_new_session=True, env=self.env(), cwd=ROOT,
            )
            os.close(slave)
            slave = None
            proc.stdin.write(b"name: piped")
            proc.stdin.close()
            output = read_until_eof(master).decode()
            proc.wait(timeout=60)
        finally:
            if slave is not None:  # pragma: nocover
                os.close(slave)
            os.close(master)
        self.assertEqual(proc.returncode, 0, output)
        self.assertIn("relayed-piped", output)


class TestAttachedToTerminal(DyngleTestCase):

    def test_replaced_stdout_is_not_a_terminal(self):
        with patch("os.isatty", return_value=True), \
                patch("sys.stdout", io.StringIO()):
            self.assertFalse(operation._attached_to_terminal())

    def test_closed_stdout_is_not_a_terminal(self):
        closed = io.StringIO()
        closed.close()
        with patch("os.isatty", return_value=True), \
                patch("sys.stdout", closed):
            self.assertFalse(operation._attached_to_terminal())

    def test_piped_stdin_is_not_a_terminal(self):
        with patch("os.isatty", side_effect=lambda fd: fd != 0):
            self.assertFalse(operation._attached_to_terminal())

    def test_terminal(self):
        class Terminal(io.StringIO):
            def isatty(self):
                return True
        with patch("os.isatty", return_value=True), \
                patch("sys.stdout", Terminal()):
            self.assertTrue(operation._attached_to_terminal())

    def test_attached_step_returns_exit_code_without_relaying(self):
        script = "import sys; sys.exit(3)"
        with patch.object(operation, "_attached_to_terminal",
                          return_value=True), \
                patch.object(operation, "_relay") as relay, \
                self.patchout() as o, self.patcherr() as e:
            code, output = run_subprocess([sys.executable, "-c", script])
        self.assertEqual((code, output), (3, ""))
        relay.assert_not_called()
        # No trailing newline is added for attached steps
        self.assertEqual(o.getvalue(), "")

    def test_attached_only_without_input_or_capture(self):
        script = "import sys; sys.stderr.write(sys.stdin.read())"
        with patch.object(operation, "_attached_to_terminal",
                          return_value=True), \
                patch.object(operation, "_run_subprocess_on_terminal") \
                as attached, self.patchout() as o, self.patcherr() as e:
            run_subprocess([sys.executable, "-c", script], "given")
            run_subprocess([sys.executable, "-c", "print(1)"],
                           capture_stdout=True)
            run_subprocess([sys.executable, "-c", "print(1)"],
                           show_stdout=False)
        attached.assert_not_called()
        self.assertIn("given", e.getvalue())
