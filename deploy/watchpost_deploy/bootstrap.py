"""Install what the roles in the host descriptor need (ADR-0018, ADR-0021).

Read-only assessment first. Then downloads and checksum checks as the deploying user, then
privileged steps through the root helper, then the assessment again. A plan file in the deploy
state directory records finished steps, so a failed run resumes where it stopped.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path

from . import extra_sources, packages
from .apply import EXIT_FAILED, EXIT_LOCKED, EXIT_OK, EXIT_REFUSED, LockError, append_history, deploy_lock
from .descriptor import Descriptor
from .host import Host
from .runner import PrintRunner, RootRunner, RunnerError, Step

PLAN_FILE = "bootstrap-plan.json"


@dataclass(frozen=True)
class Need:
    dependency: packages.Dependency
    cls: str  # essential or optional
    present: bool
    package: str


@dataclass(frozen=True)
class Assessment:
    family: str
    distribution: str
    needs: tuple[Need, ...]

    @property
    def missing(self) -> list[Need]:
        return [n for n in self.needs if not n.present]

    def missing_essential(self) -> list[Need]:
        return [n for n in self.missing if n.cls == "essential"]


class Unsupported(RuntimeError):
    pass


def assess(desc: Descriptor, host: Host) -> Assessment:
    release = host.os_release()
    fam, dist = packages.family(release), packages.distribution(release)
    if fam is None or dist is None:
        raise Unsupported(f"{release.get('ID', 'unknown')} {release.get('VERSION_ID', '')} is not in the "
                          f"distribution matrix ({', '.join(packages.DISTRIBUTIONS)})")
    needs = []
    for dep in packages.DEPENDENCIES:
        cls = packages.classify(dep, desc.roles)
        if cls is None:
            continue
        present = bool(host.which(dep.key)) if dep.probe == "command" else host.package_installed(dep.package(dist), fam)
        needs.append(Need(dep, cls, present, dep.package(dist)))
    return Assessment(fam, dist, tuple(needs))


def render(assessment: Assessment) -> str:
    width = max((len(n.dependency.key) for n in assessment.needs), default=0)
    lines = []
    for n in assessment.needs:
        state = "ok" if n.present else "missing"
        effect = f" ({n.dependency.optional_effect})" if n.cls == "optional" and not n.present and n.dependency.optional_effect else ""
        lines.append(f"[{state:7}] {n.dependency.key:{width}}  {n.cls}, package {n.package}{effect}")
    return "\n".join(lines)


@dataclass(frozen=True)
class Work:
    steps: tuple[Step, ...]
    downloads: tuple[extra_sources.ExtraSource, ...]


def build_steps(desc: Descriptor, host: Host, assessment: Assessment, staging: Path,
                entries=extra_sources.ENTRIES) -> Work:
    """Distribution packages in one step, then one step per verified extra-source file."""
    plain: list[str] = []
    chosen: list[extra_sources.ExtraSource] = []
    pci = host.pci_ids() if desc.extra_sources else set()
    for need in assessment.missing:
        dep = need.dependency
        found = extra_sources.applicable(entries, dep.key, assessment.distribution, pci) if desc.extra_sources else []
        if found and dep.extra_source:
            chosen.append(found[0])
        else:
            plain.append(need.package)
    steps = []
    if plain:
        steps.append(Step(f"install packages {', '.join(sorted(set(plain)))}", "install-packages",
                          tuple(sorted(set(plain)))))
    for entry in chosen:
        steps.append(Step(f"install {entry.package} {entry.version} from {entry.url} (sha256 {entry.sha256})",
                          "install-package-file", (str(staging / entry.filename), entry.package, entry.sha256)))
    return Work(tuple(steps), tuple(chosen))


def step_id(step: Step) -> str:
    return " ".join(step.label())


def _fingerprint(ids: list[str]) -> str:
    return hashlib.sha256("\n".join(ids).encode()).hexdigest()


def load_plan(state_dir: Path, ids: list[str]) -> set[str]:
    """Finished step ids of a previous run of the same plan; empty when there is none or it differs."""
    try:
        data = json.loads((state_dir / PLAN_FILE).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return set()
    if not isinstance(data, dict) or data.get("fingerprint") != _fingerprint(ids):
        return set()
    return {i for i in data.get("done", []) if i in ids}


def save_plan(state_dir: Path, ids: list[str], done: list[str]) -> None:
    body = json.dumps({"fingerprint": _fingerprint(ids), "steps": ids, "done": done}, indent=1)
    tmp = state_dir / (PLAN_FILE + ".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as handle:
        handle.write(body + "\n")
    os.replace(tmp, state_dir / PLAN_FILE)


def default_ask(question: str) -> bool:
    try:
        answer = input(f"{question} [y/N] ")
    except EOFError:
        return False
    return answer.strip().lower() in ("y", "yes")


def run(desc: Descriptor, host: Host, runner: RootRunner, state_dir: Path, *, install_missing: bool = False,
        non_interactive: bool = False, print_only: bool = False, ask=default_ask, fetch=extra_sources.download,
        entries=extra_sources.ENTRIES, out=print) -> int:
    try:
        assessment = assess(desc, host)
    except Unsupported as exc:
        out(f"bootstrap: {exc}")
        return EXIT_REFUSED
    out(render(assessment))
    missing = assessment.missing
    if not missing:
        out("bootstrap: nothing to install")
        return EXIT_OK

    if not desc.manage_packages and not install_missing:
        listing = ", ".join(f"{n.package} ({n.cls})" for n in missing)
        if non_interactive or print_only or not ask(f"manage_packages is false. Install {listing}?"):
            out(f"bootstrap: not installing: {listing}" + ("; pass --install-missing" if non_interactive else ""))
            return EXIT_REFUSED if assessment.missing_essential() else EXIT_OK

    staging = state_dir / "downloads"
    work = build_steps(desc, host, assessment, staging, entries)
    if print_only:
        for step in work.steps:
            runner.run(step)
        return EXIT_OK

    out("bootstrap: privileged steps:")
    for step in work.steps:
        out(f"  {step.description}")
    try:
        runner.check_access()
        with deploy_lock(state_dir):
            return _execute(desc, host, runner, state_dir, work, assessment, fetch, out)
    except LockError as exc:
        out(f"bootstrap: {exc}")
        return EXIT_LOCKED
    except RunnerError as exc:
        out(f"bootstrap: {exc}")
        return EXIT_REFUSED


def _execute(desc, host, runner, state_dir, work, assessment, fetch, out) -> int:
    ids = [step_id(s) for s in work.steps]
    done: list[str] = []
    finished = load_plan(state_dir, ids)
    if finished:
        out(f"bootstrap: resuming, {len(finished)} of {len(ids)} step(s) already done")
    ran: list[Step] = []
    try:
        for entry in work.downloads:
            out(f"bootstrap: fetching {entry.key} {entry.version} and verifying its checksum")
            extra_sources.fetch_verified(entry, state_dir / "downloads", fetch)
        for step, sid in zip(work.steps, ids):
            if sid in finished:
                done.append(sid)
                continue
            out(f"bootstrap: {step.description}")
            runner.run(step)
            ran.append(step)
            done.append(sid)
            save_plan(state_dir, ids, done)
        runner.finish()
    except (RunnerError, extra_sources.ExtraSourceError) as exc:
        save_plan(state_dir, ids, done)
        append_history(state_dir, "bootstrap", "failed", ran, str(exc))
        out(f"bootstrap: failed: {exc}")
        out("bootstrap: run it again to resume from the failed step")
        return EXIT_FAILED

    again = assess(desc, host)
    left = again.missing_essential()
    if left:
        detail = "still missing: " + ", ".join(n.dependency.key for n in left)
        append_history(state_dir, "bootstrap", "failed", ran, detail)
        out(f"bootstrap: {detail}")
        return EXIT_FAILED
    (state_dir / PLAN_FILE).unlink(missing_ok=True)
    for entry in work.downloads:
        (state_dir / "downloads" / entry.filename).unlink(missing_ok=True)
    optional = [n.dependency.key for n in again.missing]
    append_history(state_dir, "bootstrap", "ok", ran, ("optional still missing: " + ", ".join(optional)) if optional else "")
    out(f"bootstrap: done, {len(ran)} privileged step(s)")
    return EXIT_OK
