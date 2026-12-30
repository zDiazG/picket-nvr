"""Privileged steps: verbs, the runner abstraction and its implementations.

A step is a verb of the root helper plus arguments. Content the helper must install
is a `Stage`: the tool writes it to a private staging directory as the deploying
user and passes the path. Nothing here takes a shell command.
"""

from __future__ import annotations

import os
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Union


class RunnerError(RuntimeError):
    pass


@dataclass(frozen=True)
class Stage:
    name: str
    content: str


Arg = Union[str, Stage]


@dataclass(frozen=True)
class Step:
    description: str
    verb: str
    args: tuple[Arg, ...] = ()

    def label(self) -> list[str]:
        """Verb and arguments for the history and plan output; staged content is named only."""
        return [self.verb] + [f"<staged:{a.name}>" if isinstance(a, Stage) else a for a in self.args]


# The root-owned copy a sudoers rule may name. Writable by root only, so the deploying user cannot swap it.
INSTALLED_HELPER = "/usr/lib/picket/root-helper"


def sudoers_rule(helper: str, user: str | None = None) -> str:
    """The one rule unattended runs need: the helper without a password, nothing else."""
    import getpass
    return f"{user or getpass.getuser()} ALL=(root) NOPASSWD: {helper}"


class RootRunner:
    """Runs privileged steps. Subclasses decide how."""

    def run(self, step: Step) -> str:
        """Runs the step and returns what it printed."""
        raise NotImplementedError

    def check_access(self) -> None:
        """Fails at once when the steps cannot run without a prompt. No-op for runners that never prompt."""

    def finish(self) -> None:
        pass


class HelperRunner(RootRunner):
    """Calls the root helper: directly when already root, otherwise through sudo."""

    def __init__(self, helper: str, staging: Path, non_interactive: bool = False,
                 euid: int | None = None, runner=subprocess.run) -> None:
        self.helper = helper
        self.staging = Path(staging)
        self.non_interactive = non_interactive
        self.euid = os.geteuid() if euid is None else euid
        self._run = runner
        self._count = 0

    def command(self, step: Step, paths: dict[str, str]) -> list[str]:
        args = [paths[a.name] if isinstance(a, Stage) else a for a in step.args]
        prefix: list[str] = []
        if self.euid != 0:
            prefix = ["sudo", "-n"] if self.non_interactive else ["sudo"]
        return [*prefix, self.helper, step.verb, *args]

    def _hand_over(self, step: Step, paths: dict[str, str]) -> None:
        """Already root through sudo, for example `sudo picket-deploy apply`: the helper trusts files of
        the user who called sudo, as the release source is. Files this tool made belong to root, so
        give them to that user; the helper copies them into place as root either way."""
        caller = os.environ.get("SUDO_UID", "")
        if self.euid != 0 or not caller.isdigit():
            return
        own = [*paths.values(), *(a for a in step.args if isinstance(a, str) and a.startswith("/")
                                  and Path(a).is_relative_to(self.staging.parent))]
        for path in own:
            if Path(path).is_file() and not Path(path).is_symlink():
                os.chown(path, int(caller), -1, follow_symlinks=False)

    def stage(self, step: Step) -> dict[str, str]:
        paths: dict[str, str] = {}
        self.staging.mkdir(parents=True, exist_ok=True, mode=0o700)
        if self._count == 0:
            # Files a crashed or failed earlier run left behind would collide with this run's names.
            self.finish()
        for arg in step.args:
            if isinstance(arg, Stage):
                self._count += 1
                path = self.staging / f"{self._count:03d}-{arg.name}"
                fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as handle:
                    handle.write(arg.content)
                paths[arg.name] = str(path)
        return paths

    def check_access(self) -> None:
        """With --non-interactive and not root: the helper must run through sudo -n, or stop with the rule."""
        if self.euid == 0 or not self.non_interactive:
            return
        try:
            result = self._run(self.command(Step("check access", "ping"), {}), capture_output=True, text=True)
        except FileNotFoundError:
            raise RunnerError("sudo is not installed; install it and this rule "
                              f"(picket-deploy bootstrap --print-sudoers): {sudoers_rule(INSTALLED_HELPER)}") from None
        if result.returncode != 0:
            raise RunnerError("sudo -n cannot run the helper without a password; install this rule "
                              f"(picket-deploy bootstrap --print-sudoers): {sudoers_rule(INSTALLED_HELPER)}")

    def run(self, step: Step) -> str:
        paths = self.stage(step)
        try:
            self._hand_over(step, paths)
            result = self._run(self.command(step, paths), capture_output=True, text=True)
        finally:
            # The helper reads each staged file once; keep none of them past the step.
            for path in paths.values():
                Path(path).unlink(missing_ok=True)
        if result.returncode != 0:
            reason = (result.stderr or "").strip().splitlines()[-1:] or ["no message"]
            raise RunnerError(f"{step.verb} failed ({result.returncode}): {reason[0]}")
        return result.stdout or ""

    def finish(self) -> None:
        for path in self.staging.glob("*"):
            path.unlink(missing_ok=True)


class PrintRunner(RootRunner):
    """Collects a reviewable shell script. Executes and writes nothing."""

    def __init__(self, helper: str = "picket-root-helper") -> None:
        self.helper = helper
        self.lines: list[str] = []
        self._staged = 0

    def run(self, step: Step) -> str:
        self.lines.append(f"# {step.description}")
        words = [self.helper, step.verb]
        for arg in step.args:
            if isinstance(arg, Stage):
                self._staged += 1
                var = f"$stage/{self._staged:03d}-{arg.name}"
                self.lines.append(f"cat > \"{var}\" <<'PICKET_EOF'")
                self.lines.append(arg.content.rstrip("\n"))
                self.lines.append("PICKET_EOF")
                words.append(f'"{var}"')
            else:
                words.append(shlex.quote(arg))
        self.lines.append(" ".join(words))
        return ""

    def script(self) -> str:
        head = ["#!/usr/bin/env bash", "set -euo pipefail", "stage=$(mktemp -d)",
                'trap \'rm -rf "$stage"\' EXIT', 'chmod 700 "$stage"', ""]
        return "\n".join(head + self.lines) + "\n"
