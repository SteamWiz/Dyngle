import codecs
from contextlib import contextmanager, nullcontext
from dataclasses import dataclass
from enum import Enum
from functools import cached_property
import io
import locale
import os
import re
import selectors
import shlex
import signal
import subprocess
import sys
import tempfile

from dyngle.error import DyngleError
from dyngle.model.context import Context
from dyngle.model.expression import template_structure
from dyngle.model.interface import Interface
from dyngle.model.template import Template
from dyngle.model.util import yamlify


class OperationAccess(str, Enum):
    """Access levels for operations"""

    PUBLIC = "public"
    PRIVATE = "private"


class Operation:
    """A named operation defined in configuration. Can be called from a Dyngle
    command (i.e. `dyngle run`) or as a sub-operation."""

    local_constants = {}

    def __init__(self, toolset, definition: dict | list, key: str):
        """
        definition: Either a dict containing steps and local
        expressions/constants, or a list containing only steps
        """
        self.key = key
        self.toolset = toolset
        if isinstance(definition, list):
            steps_def = definition
            local_declarations = Context()
            self.description = None
            self.return_key = None
            self.interface_schema = None
            access_str = OperationAccess.PUBLIC.value
            self._definition = {}
        elif isinstance(definition, dict):
            steps_def = definition.get("steps") or []
            local_declarations = toolset.parse_declarations(definition)
            self.description = definition.get("description")
            self.return_key = definition.get("returns")
            self.interface_schema = definition.get("accepts")
            access_str = definition.get("access", OperationAccess.PUBLIC.value)
            self._definition = definition

        # Validate and set access level
        try:
            self.access = OperationAccess(access_str)
        except ValueError:
            valid_values = ", ".join([f"'{a.value}'" for a in OperationAccess])
            raise DyngleError(
                f"Invalid access value '{access_str}' for operation '{key}'. "
                f"Must be one of: {valid_values}"
            )

        self.declarations = toolset.global_declarations | local_declarations
        self.sequence = Sequence(toolset, self.declarations, steps_def)

        # Create interface instance if schema is defined
        if self.interface_schema:
            self.interface = Interface(self.interface_schema)
        else:
            self.interface = None

    def validate_and_set_defaults(self, inputs: dict):
        """Validate input data against interface schema if present.

        Uses custom Interface class to validate and apply defaults.
        """
        if self.interface:
            try:
                # Validate input data and apply defaults (mutates data in place)
                temp = dict(inputs)
                self.interface.process(temp)
                inputs.data.update(temp)

            except DyngleError as e:
                raise DyngleError(
                    f"Input validation failed for operation '{self.key}': {str(e)}"
                )

    def run(self, payload: Context, display="steps", show_stdout=None):
        """Perform the operations.

        Args:

        - payload: A Context (dict-like) object containing all the inputs to the operation

        - display: (Optional) Whether to display CommandStep templates to stderr before each step

        - show_stdout: (Optional) Whether to display stdout from CommandSteps themselves
        """

        # Validate input data and apply defaults (mutates data in place)
        self.validate_and_set_defaults(payload)

        # Determine stdout behavior: show if no return key (script-like)
        if show_stdout is None:
            show_stdout = self.return_key is None

        variables = Context()
        self.sequence.run(payload, variables, display=display, show_stdout=show_stdout)

        # Return the specified value if return_key is set
        if self.return_key:
            context = payload | self.declarations | variables

            # Check if return_key is a simple identifier or a structure
            if isinstance(self.return_key, str):
                # Simple identifier - old behavior
                return context.resolve(self.return_key)
            elif isinstance(self.return_key, (dict, list)):
                # Template structure - new behavior
                return template_structure(self.return_key)(context)
            else:
                raise DyngleError(
                    f"returns: must be a string identifier or "
                    f"dict/list structure, got "
                    f"{type(self.return_key).__name__}"
                )
        return None


class Sequence:
    """We allow for the possibility that a sequence of steps might run at other
    levels than the operation itself, for example in a conditional block."""

    def __init__(self, toolset, declarations: Context, steps_def: list):
        self.steps = [Step.parse_def(toolset, declarations, d) for d in steps_def]

    def run(
        self, inputs: Context, variables: Context, display="steps", show_stdout=True
    ):
        # We keep inputs and variables separate because variables is mutable,
        # and they have different spots in name precedence.

        for step in self.steps:
            step.run(inputs, variables, display=display, show_stdout=show_stdout)


class Step:
    @staticmethod
    def parse_def(toolset, constants: Context, definition: dict | str):
        for step_type in [CommandStep, SubOperationStep, PromptStep, ConditionalStep]:
            if step_type.fits(definition):
                return step_type(toolset, constants, definition)
        raise DyngleError(f"Unknown step definition\n{definition}")


# Ideally these would be subclasses in a ClassFamily (or use an ABC)


class CommandStep:
    """Executes a system command with optional input/output operators.

    Supports the following operators:
    - `->` (input): Passes a value from the namespace to stdin
    - `=>` (output): Captures stdout to live data

    The step creates a namespace by merging:
    1. Operation's constants (declared constants/expressions) - lowest precedence
    2. Shared live data (mutable across operations) - middle precedence
    3. Current args - highest precedence

    Template resolution happens in this namespace, but output assignments
    go directly to the shared live data to persist across operations.
    """

    PATTERN = re.compile(r"^\s*(?:([\w.-]+)\s+->\s+)?(.+?)(?:\s+=>\s+([\w.-]+))?\s*$")

    @classmethod
    def fits(cls, definition: dict | str):
        return isinstance(definition, str) or (
            isinstance(definition, dict) and "command" in definition
        )

    def __init__(self, toolset, declarations: Context, definition: str | dict):
        self.declarations = declarations
        if isinstance(definition, dict):
            command_str = definition["command"]
            self.ignore_errors = definition.get("ignore-errors", False)
        else:
            command_str = definition
            self.ignore_errors = False
        self.markup = command_str
        if match := self.PATTERN.match(command_str):
            self.payload_context_path, self.command_template, self.result_key = (
                match.groups()
            )
        else:
            raise DyngleError(f"Invalid step markup {{markup}}")

    def display_step(self):
        """Display the step definition."""
        print(self.markup, file=sys.stderr)

    def run(
        self, inputs: Context, variables: Context, display="steps", show_stdout=True
    ):
        if display == "steps":
            self.display_step()

        context = inputs | self.declarations | variables

        rendered_command = Template(self.command_template).render_list(context)

        # None means the step has no send operator (->), as opposed to one
        # whose value happens to be empty
        payload = (
            yamlify(context.resolve(self.payload_context_path))
            if self.payload_context_path
            else None
        )

        # If show_stdout=True and no output capture, don't set stdout
        # to allow subprocess.run to use default behavior (shows output)

        capture_stdout = bool(self.result_key)
        show_stdout = (not capture_stdout) and show_stdout

        returncode, result = run_subprocess(
            rendered_command, payload, show_stdout, capture_stdout
        )

        if returncode != 0 and not self.ignore_errors:
            raise DyngleError(f"Step failed with code {returncode}: {self.markup}")
        if self.result_key:
            variables[self.result_key] = result.rstrip()


class SubOperationStep:
    """Calls another operation as a sub-step.

    Sub-operations are isolated by default - they do not automatically
    inherit parent's live data (=> assignments). Data must be explicitly
    passed using send: and received using receive:.

    Supports optional send: and receive: attributes:
    - send: passes a dict from context as the sub-operation's data context
      (the dict's keys/values become available to the sub-operation).
      The resolved value must be a dict.
    - receive: captures the sub-operation's return value and stores it in
      the parent's data context (stores None if sub has no return: key)
    """

    @classmethod
    def fits(cls, definition: dict | str):
        return isinstance(definition, dict) and "sub" in definition

    def __init__(self, toolset, declarations: Context, definition: dict):
        self.toolset = toolset
        self.declarations = declarations
        self.operation_key = definition["sub"]
        self.payload_key = definition.get("send")
        self.result_key = definition.get("receive")

    def run(
        self, inputs: Context, variables: Context, display="steps", show_stdout=True
    ):
        context = inputs | self.declarations | variables

        suboperation = self.toolset.operations.get(self.operation_key)
        if not suboperation:
            raise DyngleError(f"Unknown operation {self.operation_key}")

        # Prepare the data context for the sub-operation
        if self.payload_key:
            # Check if payload_key is a simple identifier or a structure
            if isinstance(self.payload_key, str):
                # Simple identifier - old behavior
                payload = context.resolve(self.payload_key)
            elif isinstance(self.payload_key, (dict, list)):
                # Template structure - new behavior
                payload = template_structure(self.payload_key)(context)
            else:
                raise DyngleError(
                    f"send: must be a string identifier or dict/list "
                    f"structure, got {type(self.payload_key).__name__}"
                )

            # Validate the result is a dict
            if not isinstance(payload, dict):
                raise DyngleError(
                    f"send: must resolve to a dict, got {type(payload).__name__}"
                )
            # Create new isolated context with the dict's keys and values
            sub_inputs = Context(payload)
        else:
            # No send - sub-operation gets empty context (isolated)
            sub_inputs = Context()

        # Run the sub-operation, inheriting stdout behavior from parent
        result = suboperation.run(sub_inputs, display=display, show_stdout=show_stdout)

        # Store the return value in parent's data if receive is specified
        if self.result_key:
            variables[self.result_key] = result


class PromptStep:
    """Prompts the user for input using WizLib's UI handler.

    Supports:
    - prompt: Message to display (supports template substitution)
    - receive: (optional) Variable name to store any user input

    Uses WizLib's UI handler which accesses the TTY directly via readchar,
    allowing prompts to work even when stdin is redirected for operation
    data input.
    """

    @classmethod
    def fits(cls, definition: dict | str):
        return isinstance(definition, dict) and "prompt" in definition

    def __init__(self, toolset, declarations: Context, definition: dict):
        self.toolset = toolset
        self.declarations = declarations
        self.prompt_template = definition["prompt"]
        self.result_key = definition.get("receive")

    def run(
        self, inputs: Context, variables: Context, display="steps", show_stdout=True
    ):
        context = inputs | self.declarations | variables

        # Render the prompt message with template substitution
        prompt_message = Template(self.prompt_template).render(context)

        # Get input from user via WizLib's UI handler
        user_input = self.toolset.app.ui.get_text(prompt_message)

        # Store the input if receive key is specified
        if self.result_key:
            variables[self.result_key] = user_input


class ConditionalStep:
    """Executes steps conditionally based on a boolean expression.

    Supports:
    - if: Reference to a value in context to evaluate as boolean
    - then: List of steps to execute when condition is true
    - else: (optional) List of steps to execute when condition is false

    The condition is evaluated using Python's truthiness rules.
    Variables created in then/else blocks persist to subsequent steps.
    """

    @classmethod
    def fits(cls, definition: dict | str):
        return isinstance(definition, dict) and "if" in definition

    def __init__(self, toolset, declarations: Context, definition: dict):
        self.toolset = toolset
        self.declarations = declarations
        self.condition_key = definition["if"]

        # Parse then and else blocks as sequences
        then_steps = definition.get("then", [])
        else_steps = definition.get("else", [])

        self.then_sequence = Sequence(toolset, declarations, then_steps)
        self.else_sequence = Sequence(toolset, declarations, else_steps)

    def run(
        self, inputs: Context, variables: Context, display="steps", show_stdout=True
    ):
        context = inputs | self.declarations | variables

        # Resolve the condition value
        condition_value = context.resolve(self.condition_key)

        # Evaluate as boolean using Python truthiness
        if condition_value:
            self.then_sequence.run(
                inputs, variables, display=display, show_stdout=show_stdout
            )
        else:
            self.else_sequence.run(
                inputs, variables, display=display, show_stdout=show_stdout
            )


# Like subprocess.run, but ensures output always goes through patches and such


def run_subprocess(
    command: list,
    input: str | None = None,
    show_stdout: bool = True,
    capture_stdout: bool = False,
):
    """Run a command. input is the text for its stdin, or None when the step
    has no send operator (->); an empty string is sent as empty input."""
    if capture_stdout:
        return _run_subprocess_to_file(command, input, show_stdout)

    # With no input given and stdout going to the user, the command shares
    # Dyngle's own stdin, so interactive commands get what the user types.
    # When stdout is suppressed (e.g. under the MCP server, whose protocol
    # runs over Dyngle's stdin) the command gets a closed pipe instead.
    # When Dyngle runs in a terminal, such a command is attached to it
    # outright, so programs that need a real terminal work.
    inherit_stdin = show_stdout and input is None
    if inherit_stdin and _attached_to_terminal():
        return _run_subprocess_on_terminal(command)
    with _deferred_interrupts() if inherit_stdin else nullcontext():
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stdin=None if inherit_stdin else subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
        )
        try:
            return _relay(proc, input, show_stdout)
        finally:
            proc.stdout.close()
            proc.stderr.close()
            if proc.stdin and not proc.stdin.closed:  # pragma: nocover
                proc.stdin.close()


def _attached_to_terminal() -> bool:
    """Whether Dyngle's own stdin and stdout are both a terminal.

    The file descriptors are checked because they are what a command
    inherits: when YAML is piped in, sys.stdin is reopened on the terminal
    but descriptor 0 is still the pipe. sys.stdout is checked as well, so a
    replaced stream (e.g. a StringIO in tests) or a closed one counts as not
    a terminal."""
    try:
        return os.isatty(0) and os.isatty(1) and sys.stdout.isatty()
    except (AttributeError, ValueError, OSError):
        return False


def _run_subprocess_on_terminal(command: list):
    """Run a command attached to Dyngle's terminal: it inherits stdin, stdout
    and stderr, so programs that need a real terminal (full-screen editors,
    tmux, prompts that turn off echo) work. Its output isn't relayed, so no
    trailing newline is added."""
    sys.stdout.flush()
    sys.stderr.flush()
    with _deferred_interrupts():
        proc = subprocess.Popen(command)
        proc.wait()
    return proc.returncode, ""


@contextmanager
def _deferred_interrupts():
    """While a command shares Dyngle's terminal, Ctrl-C and Ctrl-\\ are for
    the command, not Dyngle: Dyngle keeps waiting for it to exit. (An
    interactive shell ignores them; other commands exit and the step fails
    as usual.) A no-op handler is used rather than SIG_IGN because exec
    resets handled signals to their default in the child, whereas ignored
    signals would stay ignored there."""
    saved = {}
    try:
        for name in ("SIGINT", "SIGQUIT"):  # No SIGQUIT on Windows
            signum = getattr(signal, name, None)
            if signum is None:  # pragma: nocover
                continue
            saved[signum] = signal.signal(signum, _ignore_signal)
    except ValueError:  # pragma: nocover - only the main thread can do this
        pass
    try:
        yield
    finally:
        for signum, handler in saved.items():
            signal.signal(signum, handler)


def _ignore_signal(signum, frame):
    pass


def _relay(proc, input, show_stdout):
    """Send input (if stdin is a pipe), then relay stdout and stderr live, as
    data arrives, so output from interactive commands appears before they
    wait for more input."""
    if proc.stdin:
        if input:
            proc.stdin.write(input.encode("utf-8"))
        proc.stdin.close()

    decoders = {
        "stdout": _decoder("utf-8", "replace"),
        # As a text-mode pipe did before: locale encoding, strict errors
        "stderr": _decoder(locale.getpreferredencoding(False), "strict"),
    }
    sel = selectors.DefaultSelector()
    sel.register(proc.stdout, selectors.EVENT_READ, data="stdout")
    sel.register(proc.stderr, selectors.EVENT_READ, data="stderr")

    while sel.get_map():
        for key, _ in sel.select():
            chunk = os.read(key.fd, 4096)
            text = decoders[key.data].decode(chunk, final=not chunk)
            if not chunk:  # EOF on this stream
                sel.unregister(key.fileobj)
            if key.data == "stderr":
                stream = sys.stderr
            elif show_stdout:
                stream = sys.stdout
            else:
                continue
            if text:
                stream.write(text)
                stream.flush()

    sel.close()
    proc.wait()
    if show_stdout:
        # Same trailing newline as the former print(output)
        sys.stdout.write("\n")
        sys.stdout.flush()
    return proc.returncode, ""


def _decoder(encoding: str, errors: str):
    """Incremental decoder with universal newlines, matching what a text-mode
    pipe would give but without its read-ahead buffering."""
    return io.IncrementalNewlineDecoder(
        codecs.getincrementaldecoder(encoding)(errors=errors), translate=True
    )


def _run_subprocess_to_file(
    command: list, input: str | None = None, show_stdout=True
):
    """Run a command whose stdout is being captured.

    The child's stdout goes to a temporary file rather than a pipe. Some
    programs (notably Node.js-based CLIs) write to a pipe asynchronously and
    exit before the write completes, which truncates the output; writes to a
    regular file complete synchronously, so the full output is kept. stderr
    still streams live to our stderr.
    """
    with tempfile.TemporaryFile(mode="w+b") as out_file:
        proc = subprocess.Popen(
            command,
            stdout=out_file,
            stdin=subprocess.PIPE,
            stderr=subprocess.PIPE,
            bufsize=0,
            text=True,
        )
        try:
            if input:
                proc.stdin.write(input)
            proc.stdin.close()

            # Only stderr is a pipe here, so read it directly until EOF
            while char := proc.stderr.read(1):
                sys.stderr.write(char)
                sys.stderr.flush()

            proc.wait()
        finally:
            proc.stderr.close()
            if not proc.stdin.closed:  # pragma: nocover
                proc.stdin.close()

        out_file.seek(0)
        # Universal newlines, matching the text-mode pipe in the other path
        reader = io.TextIOWrapper(out_file, encoding="utf-8", errors="replace")
        output = reader.read()
        reader.detach()

    if show_stdout:
        print(output)
    return proc.returncode, output
