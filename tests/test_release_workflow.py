"""What the release workflow may publish, from where, and with what.

A file on PyPI can never be replaced, and the two publish jobs can mint the OIDC
token Trusted Publishing accepts, so these rules are checked against the
workflow file itself (.github/workflows/recorder-release.yml). Each rule is also
run on a copy of the workflow that breaks it, so a checker that stopped seeing
anything fails as well. The rules are the release review's: who may mint the
token, where those jobs run, that their actions are pinned by commit, that they
build nothing, that every job and every build leg names a machine used for one job
only, which branch a release comes from, the release files, and the
check against the CodeTracer release the recorder ships with.
"""

from __future__ import annotations

import copy
import re
import sys
import zipfile
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from check_release_wheels import wheel_problems  # noqa: E402
from check_wheel_binaries import LEGS, elf_machine, loader_symbols, macos_problems, minimum_macos, wheel_binary_problems  # noqa: E402

WORKFLOW = yaml.safe_load((REPO / ".github/workflows/recorder-release.yml").read_text(encoding="utf-8"))
PUBLISH_JOBS = {"publish-testpypi", "publish-pypi"}
TAG = "startsWith(github.ref, 'refs/tags/')"
PINNED = re.compile(r"^[^@\s]+@[0-9a-f]{40}$")
# What a publish job may run: an allowlist, so a new action or command there is a
# change this test makes someone look at. The actions by name (the pin is checked
# separately); the commands line by line.
PUBLISH_ACTIONS = {
    "publish-testpypi": {"actions/checkout", "actions/setup-python", "actions/download-artifact", "pypa/gh-action-pypi-publish"},
    "publish-pypi": {
        "actions/checkout", "actions/setup-python", "actions/download-artifact",
        "actions/attest-build-provenance", "pypa/gh-action-pypi-publish",
    },
}
PUBLISH_COMMAND_LINES = [
    re.compile(r'tag=""'),
    re.compile(r'if \[\[ \$GITHUB_REF == refs/tags/\* \]\]; then tag="--tag \$\{GITHUB_REF#refs/tags/\}"; fi'),
    re.compile(r'python3 scripts/check_release_wheels\.py --wheel-dir dist( \$tag| --tag "\$\{GITHUB_REF#refs/tags/\}")'),
    re.compile(r'python3 scripts/release_manifest\.py check --wheel-dir dist --manifest-dir manifests'),
]
# The step that reads the libraries in the macOS and Linux wheels, exactly: a
# changed command (`|| true`) could pass without having checked anything.
LIBRARY_CHECK_IF = "matrix.name != 'windows-amd64'"
LIBRARY_CHECK_RUN = (
    'case "$RUNNER_OS" in\n'
    "  Linux) py=(nix develop --command python3) ;;\n"
    "  *) py=(python3) ;;\n"
    "esac\n"
    '"${py[@]}" scripts/check_wheel_binaries.py --leg "${{ matrix.name }}" --wheel-dir codetracer-python-recorder/dist\n'
)
ENVIRONMENTS = {"publish-testpypi": "testpypi", "publish-pypi": "pypi-production"}
# What makes a runner a machine used for one job only. Of our own runners, only
# such guests carry this label; the operating system and the CPU alone
# do not ask for one.
ONE_JOB_LABELS = {"ephemeral"}
# GitHub's hosted runner, a new virtual machine per job, that these two build
# legs may name and no other leg or job (the exception documented in the
# workflow). A fixed version, never `-latest`.
HOSTED_LABELS = {"macos-26"}
HOSTED_LEGS = {"macos-aarch64", "macos-x86_64"}


def mints_token(permissions: object) -> bool:
    if isinstance(permissions, dict):
        return permissions.get("id-token") == "write"
    return permissions == "write-all"


def used_for_one_job(runs_on: object, hosted: bool = False) -> bool:
    """Whether *runs_on* names such a machine in plain labels: an expression or a
    runner group does not say here which machine it is."""
    labels = [runs_on] if isinstance(runs_on, str) else runs_on
    if not isinstance(labels, list) or not all(isinstance(label, str) for label in labels):
        return False
    if "self-hosted" in labels:
        return bool(ONE_JOB_LABELS & set(labels))
    return hosted and len(labels) == 1 and labels[0] in HOSTED_LABELS


def build_legs(build: dict) -> tuple[list[dict], list[str]]:
    """The legs of the build matrix, and what keeps this file from seeing them all."""
    strategy = build.get("strategy")
    matrix = strategy.get("matrix") if isinstance(strategy, dict) else strategy
    if not isinstance(matrix, dict):
        return [], ["build: the matrix is not written out in the workflow"]
    problems = []
    others = sorted(str(key) for key in matrix if key != "include")
    if others:
        problems.append(f"build: the matrix holds {', '.join(others)} beside include, which makes legs of its own")
    include = matrix.get("include")
    if not isinstance(include, list) or not all(isinstance(leg, dict) for leg in include):
        return [], problems + ["build: the matrix's include is not written out in the workflow"]
    names = [str(leg.get("name")) for leg in include]
    for name in sorted({name for name in names if names.count(name) > 1}):
        problems.append(f"build: more than one leg is named {name}")
    return include, problems


def machine_problems(jobs: dict) -> list[str]:
    """The jobs and build legs that do not name a machine used for one job only."""
    problems = []
    for name, job in jobs.items():
        if "uses" in job:
            problems.append(f"{name}: calls another workflow, whose machines this file cannot see")
        elif name != "build":
            if not used_for_one_job(job.get("runs-on")):
                problems.append(f"{name}: not on a machine used for one job only")
        elif job.get("runs-on") != "${{ matrix.os }}":
            problems.append("build: does not run on the machine its leg names")
    legs, matrix_problems = build_legs(jobs.get("build", {}))
    for leg in legs:
        if not used_for_one_job(leg.get("os"), hosted=leg.get("name") in HOSTED_LEGS):
            problems.append(f"build: {leg.get('name')} not on a machine used for one job only")
    return problems + matrix_problems


def runs(job: dict) -> list[str]:
    return [str(step.get("run", "")) for step in job.get("steps") or []]


def uses(job: dict) -> list[str]:
    return [str(step["uses"]) for step in job.get("steps") or [] if "uses" in step]


def library_check_problems(build: dict) -> list[str]:
    """What lets a leg but Windows, which runs its own wheels, upload wheels whose
    libraries were not read."""
    steps = build.get("steps") or []
    places = [i for i, step in enumerate(steps) if "check_wheel_binaries.py" in str(step.get("run", ""))]
    if len(places) != 1:
        return ["build: the libraries in the wheels are not checked by exactly one step"]
    place, step = places[0], steps[places[0]]
    problems = []
    if step.get("if") != LIBRARY_CHECK_IF:
        problems.append("build: the check of the libraries can be skipped on a leg it covers")
    if "continue-on-error" in step or "continue-on-error" in build:
        problems.append("build: the check of the libraries can fail without failing the leg")
    if step.get("run") != LIBRARY_CHECK_RUN or step.get("shell") != "bash" or {"env", "working-directory"} & set(step):
        problems.append("build: the check of the libraries does not run exactly its command")
    builds = [
        i for i, s in enumerate(steps)
        if "maturin build" in str(s.get("run", "")) or str(s.get("uses", "")).startswith("PyO3/maturin-action@")
    ]
    uploads = [i for i, s in enumerate(steps) if str(s.get("uses", "")).startswith("actions/upload-artifact@")]
    if not builds or place < max(builds):
        problems.append("build: the check of the libraries does not come after the build")
    if not uploads or place > min(uploads):
        problems.append("build: the check of the libraries does not come before the upload")
    return problems


def release_problems(workflow: dict) -> list[str]:
    problems: list[str] = []
    jobs = workflow["jobs"]
    # The default for every job: read only. Without the key the repository's
    # default applies, which this file cannot see.
    if workflow.get("permissions") != {"contents": "read"}:
        problems.append("workflow: the default permissions are not `contents: read`")
    minting = {name for name, job in jobs.items() if mints_token(job.get("permissions"))}
    if minting != PUBLISH_JOBS:
        problems.append(f"the jobs that can mint the token are {sorted(minting)}, not the two publish jobs")
    for name in sorted(PUBLISH_JOBS & set(jobs)):
        job = jobs[name]
        condition = str(job.get("if", ""))
        if TAG not in condition:
            problems.append(f"{name}: does not run for a tag push")
        for action in uses(job):
            if not PINNED.match(action.split(" #")[0]):
                problems.append(f"{name}: action {action} is not pinned by commit")
            if action.split("@")[0] not in PUBLISH_ACTIONS[name]:
                problems.append(f"{name}: action {action.split('@')[0]} is not one a publish job may use")
        for command in runs(job):
            for line in command.splitlines():
                if line.strip() and not any(rule.fullmatch(line.strip()) for rule in PUBLISH_COMMAND_LINES):
                    problems.append(f"{name}: runs a command a publish job may not run ({line.strip()})")
        environment = job.get("environment") or {}
        if (environment.get("name") if isinstance(environment, dict) else environment) != ENVIRONMENTS[name]:
            problems.append(f"{name}: not in the environment {ENVIRONMENTS[name]}")
        if not any(a.startswith("actions/download-artifact@") for a in uses(job)):
            problems.append(f"{name}: does not take the build's artefacts")
        if not any("check_release_wheels.py" in command for command in runs(job)):
            problems.append(f"{name}: does not check the files it publishes")
    pypi = jobs.get("publish-pypi", {})
    if str(pypi.get("if", "")).strip() != TAG:
        problems.append("publish-pypi: runs for something other than a tag push")
    if pypi.get("needs") != "publish-testpypi":
        problems.append("publish-pypi: does not wait for publish-testpypi")
    publish_step = [s for s in pypi.get("steps") or [] if str(s.get("uses", "")).startswith("pypa/gh-action-pypi-publish@")]
    if not publish_step or publish_step[0].get("with", {}).get("attestations") is not True:
        problems.append("publish-pypi: attestations are not on")
    testpypi_if = str(jobs.get("publish-testpypi", {}).get("if", ""))
    # Outside a tag push, publish-testpypi must need a dispatch, the opt-in and stable.
    outside_tag = testpypi_if.replace(TAG, "", 1)
    if outside_tag.strip(" |()") and not all(
        part in outside_tag for part in ("github.event_name == 'workflow_dispatch'", "inputs.publish_testpypi", "github.ref == 'refs/heads/stable'")
    ):
        problems.append("publish-testpypi: a dispatch from another branch than stable can publish")
    needs = jobs.get("publish-testpypi", {}).get("needs") or []
    for required in ("check-wheels", "released-codetracer"):
        if required not in needs:
            problems.append(f"publish-testpypi: does not wait for {required}")
    # Every checkout leaves no credential behind for later steps.
    for name, job in jobs.items():
        for step in job.get("steps") or []:
            if str(step.get("uses", "")).startswith("actions/checkout@") and (step.get("with") or {}).get("persist-credentials") is not False:
                problems.append(f"{name}: a checkout keeps its credentials")
    # The check against the CodeTracer release the recorder ships with.
    released = jobs.get("released-codetracer", {})
    if released.get("permissions") != {"contents": "read"} or "environment" in released:
        problems.append("released-codetracer: more than read-only, or in an environment")
    first = (released.get("steps") or [{}])[0]
    if "CODETRACER_RELEASE" not in str(first.get("run", "")):
        problems.append("released-codetracer: does not start by requiring CODETRACER_RELEASE")
    for command in runs(released):
        if "docker run" in command and not re.search(r"ubuntu@sha256:[0-9a-f]{64}", command):
            problems.append("released-codetracer: a container image not named by digest")
    if not any("codetracer_python_recorder==0.3.0 --hash=sha256:" in command for command in runs(released)):
        problems.append("released-codetracer: the 0.3.0 negative control is not installed by hash")
    # No sdist, anywhere.
    for name, job in jobs.items():
        text = yaml.safe_dump(job)
        if "--sdist" in text or "build-sdist" in text:
            problems.append(f"{name}: builds an sdist")
    # The platforms of 0.3.0, with the two cross legs.
    legs = {leg.get("name"): leg for leg in build_legs(jobs.get("build", {}))[0]}
    arm = legs.get("linux-aarch64", {})
    if "x64" not in arm.get("os", []) or "--target aarch64-unknown-linux-gnu" not in arm.get("publish-args", ""):
        problems.append("build: linux-aarch64 is not cross-built on x64")
    if legs.get("macos-x86_64", {}).get("target") != "x86_64":
        problems.append("build: no macOS x86_64 leg")
    # No job names the CI token App's secrets: the siblings are public and cloned
    # anonymously.
    for name, job in jobs.items():
        if "CI_TOKEN_PROVIDER_" in yaml.safe_dump(job):
            problems.append(f"{name}: names a CI_TOKEN_PROVIDER_ secret")
    # The jobs that build read the caches and upload nothing to them: no cache
    # upload token where the code under test runs.
    for name in ("verify", "build"):
        if "ATTIC_TOKEN" in yaml.safe_dump(jobs.get(name, {})):
            problems.append(f"{name}: names ATTIC_TOKEN")
    # maturin is a pinned release on every leg (the macOS legs through the action).
    for step in jobs.get("build", {}).get("steps") or []:
        if str(step.get("uses", "")).startswith("PyO3/maturin-action@") and not re.fullmatch(
            r"v\d+\.\d+\.\d+", str((step.get("with") or {}).get("maturin-version", ""))
        ):
            problems.append("build: maturin-action runs an unpinned maturin")
    # Every action from outside the organisation, in every job, is pinned by commit.
    for name, job in jobs.items():
        for action in uses(job):
            if not action.startswith("metacraft-labs/") and not PINNED.match(action.split(" #")[0]):
                problems.append(f"{name}: third-party action {action} is not pinned by commit")
    # Every job, and every leg of the build, names a machine used for one job only.
    problems += machine_problems(jobs)
    problems += library_check_problems(jobs.get("build", {}))
    if set(legs) != set(LEGS) | {"windows-amd64"}:
        problems.append("build: a leg is missing, or is one the check of the libraries does not know")
    # Each build leg records a manifest, and both publish jobs compare against it.
    build_runs = runs(jobs.get("build", {}))
    if not any("release_manifest.py write" in command for command in build_runs):
        problems.append("build: no SHA256 manifest is recorded")
    for name in sorted(PUBLISH_JOBS & set(jobs)):
        if not any("release_manifest.py check" in command for command in runs(jobs[name])):
            problems.append(f"{name}: does not compare the files with the build's manifests")
    # capnp: never an unpinned package-manager install.
    for command in build_runs:
        if "brew install capnp" in command or ("choco install" in command and "capnproto" in command and "--version=" not in command):
            problems.append("build: capnp is installed unpinned")
    # A tag on a commit that is not on stable is refused before anything is built.
    if not any("merge-base --is-ancestor" in command and "stable" in command for command in runs(jobs.get("verify", {}))):
        problems.append("verify: does not check that the tagged commit is on stable")
    return problems


def test_release_workflow_follows_the_rules() -> None:
    assert release_problems(WORKFLOW) == []


def _token_for_all(w: dict) -> None:
    w["permissions"]["id-token"] = "write"


def _token_for_a_build(w: dict) -> None:
    w["jobs"]["check-wheels"]["permissions"] = {"contents": "read", "id-token": "write"}


def _pypi_on_dispatch(w: dict) -> None:
    w["jobs"]["publish-pypi"]["if"] = TAG + " || github.event_name == 'workflow_dispatch'"


def _testpypi_from_any_branch(w: dict) -> None:
    w["jobs"]["publish-testpypi"]["if"] = TAG + " || (github.event_name == 'workflow_dispatch' && inputs.publish_testpypi)"


def _shared_pool(w: dict) -> None:
    w["jobs"]["publish-pypi"]["runs-on"] = ["self-hosted", "linux", "x64"]


def _floating_action(w: dict) -> None:
    w["jobs"]["publish-pypi"]["steps"][0]["uses"] = "actions/checkout@v4"


def _a_build_in_publish(w: dict) -> None:
    w["jobs"]["publish-testpypi"]["steps"].insert(1, {"run": "maturin build --release"})


def _a_cache(w: dict) -> None:
    w["jobs"]["publish-pypi"]["steps"].insert(1, {"uses": "actions/cache@" + "0" * 40})


def _no_recheck(w: dict) -> None:
    w["jobs"]["publish-pypi"]["steps"] = [s for s in w["jobs"]["publish-pypi"]["steps"] if "check_release_wheels" not in str(s.get("run", ""))]


def _attestations_off(w: dict) -> None:
    for s in w["jobs"]["publish-pypi"]["steps"]:
        if str(s.get("uses", "")).startswith("pypa/"):
            s["with"]["attestations"] = False


def _pypi_without_testpypi(w: dict) -> None:
    w["jobs"]["publish-pypi"]["needs"] = "check-wheels"


def _skip_the_released_check(w: dict) -> None:
    w["jobs"]["publish-testpypi"]["needs"] = ["check-wheels"]


def _credentials_kept(w: dict) -> None:
    w["jobs"]["verify"]["steps"][0]["with"]["persist-credentials"] = True


def _no_release_guard(w: dict) -> None:
    w["jobs"]["released-codetracer"]["steps"].pop(0)


def _floating_image(w: dict) -> None:
    for s in w["jobs"]["released-codetracer"]["steps"]:
        if "docker run" in str(s.get("run", "")):
            s["run"] = re.sub(r"ubuntu@sha256:[0-9a-f]{64}", "ubuntu:24.04", s["run"])


def _unhashed_control(w: dict) -> None:
    for s in w["jobs"]["released-codetracer"]["steps"]:
        s["run"] = str(s.get("run", "")).replace(" --hash=sha256:", " # ") if "run" in s else s.get("run")
        if s["run"] is None:
            del s["run"]


def _an_sdist(w: dict) -> None:
    w["jobs"]["build"]["strategy"]["matrix"]["include"][0]["publish-args"] += " --sdist"


def _arm_waits_for_a_runner(w: dict) -> None:
    for leg in w["jobs"]["build"]["strategy"]["matrix"]["include"]:
        if leg["name"] == "linux-aarch64":
            leg["os"] = ["self-hosted", "linux", "arm64"]


def _no_intel_mac(w: dict) -> None:
    inc = w["jobs"]["build"]["strategy"]["matrix"]["include"]
    w["jobs"]["build"]["strategy"]["matrix"]["include"] = [leg for leg in inc if leg["name"] != "macos-x86_64"]


def _other_environment(w: dict) -> None:
    w["jobs"]["publish-pypi"]["environment"]["name"] = "pypi"


def _floating_build_action(w: dict) -> None:
    for s in w["jobs"]["build"]["steps"]:
        if str(s.get("uses", "")).startswith("PyO3/maturin-action@"):
            s["uses"] = "PyO3/maturin-action@v1"


def _verify_on_shared_pool(w: dict) -> None:
    w["jobs"]["verify"]["runs-on"] = ["self-hosted", "linux", "x64"]


def _leg_on(w: dict, name: str, runs_on: object) -> None:
    for leg in w["jobs"]["build"]["strategy"]["matrix"]["include"]:
        if leg["name"] == name:
            leg["os"] = runs_on


def _linux_leg_on_shared_pool(w: dict) -> None:
    _leg_on(w, "linux-x86_64", ["self-hosted", "linux", "x64"])


def _arm_mac_leg_on_shared_pool(w: dict) -> None:
    _leg_on(w, "macos-aarch64", ["self-hosted", "macos", "arm64"])


def _intel_mac_leg_on_shared_pool(w: dict) -> None:
    _leg_on(w, "macos-x86_64", ["self-hosted", "macos", "arm64"])


def _windows_leg_on_shared_pool(w: dict) -> None:
    _leg_on(w, "windows-amd64", ["self-hosted", "windows", "x64"])


def _names_and_machines_beside_include(w: dict) -> None:
    matrix = w["jobs"]["build"]["strategy"]["matrix"]
    matrix["name"] = ["macos-aarch64"]
    matrix["os"] = [["self-hosted", "macos", "arm64"]]


def _two_legs_of_one_name(w: dict) -> None:
    include = w["jobs"]["build"]["strategy"]["matrix"]["include"]
    include.insert(0, {**next(leg for leg in include if leg["name"] == "macos-aarch64")})


def _shared_leg_before_its_namesake(w: dict) -> None:
    _two_legs_of_one_name(w)
    w["jobs"]["build"]["strategy"]["matrix"]["include"][0]["os"] = ["self-hosted", "macos", "arm64"]


def _second_build_job_on_shared_pool(w: dict) -> None:
    w["jobs"]["build-macos"] = {"runs-on": ["self-hosted", "macos", "arm64"], "steps": [{"run": "maturin build --release"}]}


def _second_build_job_on_a_hosted_mac(w: dict) -> None:
    w["jobs"]["build-macos"] = {"runs-on": "macos-26", "steps": [{"run": "maturin build --release"}]}


def _a_job_calls_another_workflow(w: dict) -> None:
    w["jobs"]["build-macos"] = {"uses": "metacraft-labs/devops-modules/.github/workflows/build.yml@" + "0" * 40}


def _windows_leg_on_a_hosted_mac(w: dict) -> None:
    _leg_on(w, "windows-amd64", "macos-26")


def _leg_on_an_expression(w: dict) -> None:
    _leg_on(w, "macos-aarch64", "${{ vars.MAC_RUNNER }}")


def _leg_on_a_runner_group(w: dict) -> None:
    _leg_on(w, "macos-aarch64", {"group": "macs", "labels": ["self-hosted", "ephemeral"]})


def _matrix_from_an_expression(w: dict) -> None:
    w["jobs"]["build"]["strategy"]["matrix"] = "${{ fromJSON(needs.verify.outputs.matrix) }}"


def _include_from_an_expression(w: dict) -> None:
    w["jobs"]["build"]["strategy"]["matrix"]["include"] = "${{ fromJSON(needs.verify.outputs.legs) }}"


def _library_check(w: dict) -> dict:
    return next(s for s in w["jobs"]["build"]["steps"] if "check_wheel_binaries.py" in str(s.get("run", "")))


def _libraries_checked_on_macos_only(w: dict) -> None:
    _library_check(w)["if"] = "startsWith(matrix.name, 'macos-')"


def _no_library_check(w: dict) -> None:
    w["jobs"]["build"]["steps"].remove(_library_check(w))


def _library_check_always_passes(w: dict) -> None:
    step = _library_check(w)
    step["run"] = step["run"].rstrip("\n") + " || true\n"


def _library_check_may_fail(w: dict) -> None:
    _library_check(w)["continue-on-error"] = True


def _build_may_fail(w: dict) -> None:
    w["jobs"]["build"]["continue-on-error"] = True


def _library_check_in_another_directory(w: dict) -> None:
    _library_check(w)["working-directory"] = "elsewhere"


def _library_check_after_the_upload(w: dict) -> None:
    step = _library_check(w)
    _no_library_check(w)
    w["jobs"]["build"]["steps"].append(step)


def _library_check_before_the_build(w: dict) -> None:
    step = _library_check(w)
    _no_library_check(w)
    w["jobs"]["build"]["steps"].insert(1, step)


def _a_leg_the_library_check_does_not_know(w: dict) -> None:
    include = w["jobs"]["build"]["strategy"]["matrix"]["include"]
    include.append({"name": "windows-arm64", "os": ["self-hosted", "windows", "arm64", "ephemeral"]})


def _windows_leg_by_a_pool_name(w: dict) -> None:
    _leg_on(w, "windows-amd64", ["self-hosted", "windows", "x64", "eph-win-x64-release"])


def _mac_leg_on_a_moving_label(w: dict) -> None:
    _leg_on(w, "macos-aarch64", "macos-latest")


def _build_ignores_its_leg(w: dict) -> None:
    w["jobs"]["build"]["runs-on"] = ["self-hosted", "macos", "arm64"]


def _no_manifest(w: dict) -> None:
    w["jobs"]["build"]["steps"] = [s for s in w["jobs"]["build"]["steps"] if "release_manifest.py write" not in str(s.get("run", ""))]


def _no_manifest_check(w: dict) -> None:
    j = w["jobs"]["publish-testpypi"]
    j["steps"] = [s for s in j["steps"] if "release_manifest.py check" not in str(s.get("run", ""))]


def _unpinned_capnp(w: dict) -> None:
    for s in w["jobs"]["build"]["steps"]:
        if "choco install" in str(s.get("run", "")):
            s["run"] = "choco install -y capnproto"


def _ci_token_in_a_build_leg(w: dict) -> None:
    w["jobs"]["build"]["steps"].insert(1, {
        "name": "Mint installation token for sibling clones",
        "id": "ci_token",
        "uses": "actions/create-github-app-token@" + "f" * 40,
        "with": {"app-id": "${{ secrets.CI_TOKEN_PROVIDER_APP_ID }}", "private-key": "${{ secrets.CI_TOKEN_PROVIDER_PRIVATE_KEY }}"},
    })


def _upload_token_in(job: dict) -> None:
    for s in job["steps"]:
        if str(s.get("uses", "")).startswith("metacraft-labs/devops-modules/.github/setup-nix@"):
            s["with"]["attic-token"] = "${{ secrets.ATTIC_TOKEN }}"


def _upload_token_in_verify(w: dict) -> None:
    _upload_token_in(w["jobs"]["verify"])


def _upload_token_in_build(w: dict) -> None:
    _upload_token_in(w["jobs"]["build"])


def _floating_maturin(w: dict) -> None:
    for s in w["jobs"]["build"]["steps"]:
        if str(s.get("uses", "")).startswith("PyO3/maturin-action@"):
            del s["with"]["maturin-version"]


def _any_branch_tag(w: dict) -> None:
    w["jobs"]["verify"]["steps"] = [s for s in w["jobs"]["verify"]["steps"] if "merge-base" not in str(s.get("run", ""))]


BREAKAGES = [
    (_token_for_all, "default permissions"),
    (_token_for_a_build, "jobs that can mint the token"),
    (_pypi_on_dispatch, "publish-pypi: runs for something other than a tag push"),
    (_testpypi_from_any_branch, "another branch than stable"),
    (_shared_pool, "publish-pypi: not on a machine used for one job only"),
    (_floating_action, "is not pinned by commit"),
    (_a_build_in_publish, "runs a command a publish job may not run"),
    (_a_cache, "is not one a publish job may use"),
    (_no_recheck, "does not check the files it publishes"),
    (_attestations_off, "attestations are not on"),
    (_pypi_without_testpypi, "does not wait for publish-testpypi"),
    (_skip_the_released_check, "does not wait for released-codetracer"),
    (_credentials_kept, "keeps its credentials"),
    (_no_release_guard, "requiring CODETRACER_RELEASE"),
    (_floating_image, "not named by digest"),
    (_unhashed_control, "not installed by hash"),
    (_an_sdist, "builds an sdist"),
    (_arm_waits_for_a_runner, "not cross-built on x64"),
    (_no_intel_mac, "no macOS x86_64 leg"),
    (_any_branch_tag, "tagged commit is on stable"),
    (_other_environment, "not in the environment pypi-production"),
    (_floating_build_action, "third-party action"),
    (_verify_on_shared_pool, "verify: not on a machine used for one job only"),
    (_linux_leg_on_shared_pool, "linux-x86_64 not on a machine used for one job only"),
    (_arm_mac_leg_on_shared_pool, "macos-aarch64 not on a machine used for one job only"),
    (_intel_mac_leg_on_shared_pool, "macos-x86_64 not on a machine used for one job only"),
    (_windows_leg_on_shared_pool, "windows-amd64 not on a machine used for one job only"),
    (_windows_leg_by_a_pool_name, "windows-amd64 not on a machine used for one job only"),
    (_mac_leg_on_a_moving_label, "macos-aarch64 not on a machine used for one job only"),
    (_build_ignores_its_leg, "does not run on the machine its leg names"),
    (_names_and_machines_beside_include, "the matrix holds name, os beside include"),
    (_two_legs_of_one_name, "more than one leg is named macos-aarch64"),
    (_shared_leg_before_its_namesake, "macos-aarch64 not on a machine used for one job only"),
    (_second_build_job_on_shared_pool, "build-macos: not on a machine used for one job only"),
    (_second_build_job_on_a_hosted_mac, "build-macos: not on a machine used for one job only"),
    (_a_job_calls_another_workflow, "build-macos: calls another workflow"),
    (_windows_leg_on_a_hosted_mac, "windows-amd64 not on a machine used for one job only"),
    (_leg_on_an_expression, "macos-aarch64 not on a machine used for one job only"),
    (_leg_on_a_runner_group, "macos-aarch64 not on a machine used for one job only"),
    (_matrix_from_an_expression, "the matrix is not written out in the workflow"),
    (_include_from_an_expression, "the matrix's include is not written out in the workflow"),
    (_libraries_checked_on_macos_only, "the check of the libraries can be skipped on a leg it covers"),
    (_no_library_check, "the libraries in the wheels are not checked by exactly one step"),
    (_library_check_always_passes, "the check of the libraries does not run exactly its command"),
    (_library_check_may_fail, "the check of the libraries can fail without failing the leg"),
    (_build_may_fail, "the check of the libraries can fail without failing the leg"),
    (_library_check_in_another_directory, "the check of the libraries does not run exactly its command"),
    (_library_check_after_the_upload, "the check of the libraries does not come before the upload"),
    (_library_check_before_the_build, "the check of the libraries does not come after the build"),
    (_a_leg_the_library_check_does_not_know, "is one the check of the libraries does not know"),
    (_no_manifest, "no SHA256 manifest is recorded"),
    (_no_manifest_check, "does not compare the files with the build's manifests"),
    (_unpinned_capnp, "capnp is installed unpinned"),
    (_ci_token_in_a_build_leg, "build: names a CI_TOKEN_PROVIDER_ secret"),
    (_upload_token_in_verify, "verify: names ATTIC_TOKEN"),
    (_upload_token_in_build, "build: names ATTIC_TOKEN"),
    (_floating_maturin, "maturin-action runs an unpinned maturin"),
]


@pytest.mark.parametrize("breakage, expected", BREAKAGES, ids=[b.__name__ for b, _ in BREAKAGES])
def test_each_rule_sees_its_own_breakage(breakage, expected) -> None:
    broken = copy.deepcopy(WORKFLOW)
    breakage(broken)
    problems = release_problems(broken)
    assert any(expected in problem for problem in problems), f"{breakage.__name__}: {problems}"


VERSION = "0.4.0"
RELEASE = [
    f"codetracer_python_recorder-{VERSION}-{py}-{py}-{platform}.whl"
    for py in ("cp312", "cp313")
    for platform in (
        "manylinux_2_17_x86_64.manylinux2014_x86_64",
        "manylinux_2_17_aarch64.manylinux2014_aarch64",
        "macosx_11_0_arm64",
        "macosx_10_12_x86_64",
        "win_amd64",
    )
]


def test_the_ten_release_wheels_are_the_release() -> None:
    assert wheel_problems(RELEASE, VERSION) == []


@pytest.mark.parametrize(
    "names",
    [
        RELEASE[1:],  # a wheel missing
        RELEASE + [f"codetracer_python_recorder-{VERSION}.tar.gz"],  # an sdist
        RELEASE + [RELEASE[0].replace("cp312", "cp311")],  # another Python
        [n.replace(VERSION, "0.3.0") for n in RELEASE],  # another version
    ],
)
def test_anything_else_is_refused(names: list[str]) -> None:
    assert wheel_problems(names, VERSION)


# Lines that Apple's tools print for the cp312 macOS wheels of 0.3.0: some load
# commands from `otool -l` of the x86_64 and the arm64 library, and some symbols
# from `nm -m` of the x86_64 one.
OTOOL_X86_64 = (
    "Load command 8\n"
    "      cmd LC_VERSION_MIN_MACOSX\n"
    "  cmdsize 16\n"
    "  version 10.12\n"
    "      sdk 14.2\n"
    "Load command 9\n"
    "      cmd LC_SOURCE_VERSION\n"
    "  cmdsize 16\n"
    "  version 0.0\n"
    "Load command 10\n"
    "          cmd LC_LOAD_DYLIB\n"
    "      cmdsize 56\n"
    "         name /usr/lib/libiconv.2.dylib (offset 24)\n"
    "   time stamp 2 Thu Jan  1 02:00:02 1970\n"
    "      current version 7.0.0\n"
    "compatibility version 7.0.0\n"
)
OTOOL_ARM64 = (
    "Load command 9\n"
    "       cmd LC_BUILD_VERSION\n"
    "   cmdsize 32\n"
    "  platform 1\n"
    "       sdk 14.5\n"
    "     minos 11.0\n"
    "    ntools 1\n"
    "      tool 3\n"
    "   version 1053.12\n"
    "Load command 10\n"
    "      cmd LC_SOURCE_VERSION\n"
    "  cmdsize 16\n"
    "  version 0.0\n"
)
NM = (
    "                 (undefined) external _PyBytes_AsString (dynamically looked up)\n"
    "0000000000066320 (__TEXT,__text) external _PyInit_codetracer_python_recorder\n"
    "                 (undefined) external __Py_NoneStruct (dynamically looked up)\n"
    "                 (undefined) external _memcpy (from libSystem)\n"
)
NM_WITHOUT_THE_NIM_ARCHIVE = NM + "                 (undefined) external _trace_writer_new (dynamically looked up)\n"


def test_the_minimum_macos_version_is_read_from_its_own_load_command() -> None:
    assert minimum_macos(OTOOL_X86_64) == (10, 12)
    assert minimum_macos(OTOOL_ARM64) == (11, 0)
    assert minimum_macos(OTOOL_X86_64.replace("LC_VERSION_MIN_MACOSX", "LC_UUID")) is None
    assert minimum_macos(OTOOL_X86_64 + OTOOL_ARM64) is None  # two processors in one file


def test_pythons_symbols_are_told_from_the_others_left_to_the_loader() -> None:
    assert loader_symbols(NM) == (["_PyBytes_AsString", "__Py_NoneStruct"], [])
    assert loader_symbols(NM_WITHOUT_THE_NIM_ARCHIVE)[1] == ["_trace_writer_new"]
    assert loader_symbols("") == ([], [])


NOTHING_SEEN = "nm shows no Python symbol left to the loader, so missing functions would not be seen"


@pytest.mark.parametrize(
    "archs, load_commands, symbols, expected",
    [
        ("x86_64\n", OTOOL_X86_64, NM, []),
        ("x86_64\n", OTOOL_X86_64.replace("10.12", "10.9"), NM, []),  # an older minimum is fine
        ("arm64\n", OTOOL_X86_64, NM, ["built for arm64, not x86_64"]),
        ("x86_64 arm64\n", OTOOL_X86_64, NM, ["built for x86_64 arm64, not x86_64"]),
        ("x86_64\n", OTOOL_ARM64, NM, ["needs macOS 11.0, its wheel's name says 10.12"]),
        ("x86_64\n", "", NM, ["no single minimum macOS version found"]),
        ("x86_64\n", OTOOL_X86_64, NM_WITHOUT_THE_NIM_ARCHIVE, ["1 functions are missing from it, such as _trace_writer_new"]),
        (
            "x86_64\n",
            OTOOL_X86_64,
            NM_WITHOUT_THE_NIM_ARCHIVE.replace("(undefined)", "(undefined [lazy bound])"),
            ["1 functions are missing from it, such as _trace_writer_new"],
        ),
        ("x86_64\n", OTOOL_X86_64, "", [NOTHING_SEEN]),
        ("x86_64\n", OTOOL_X86_64, "                 U _PyBytes_AsString\n                 U _trace_writer_new\n", [NOTHING_SEEN]),
    ],
)
def test_what_is_wrong_with_a_macos_library(archs, load_commands, symbols, expected) -> None:
    assert macos_problems(archs, load_commands, symbols, "x86_64", (10, 12)) == expected


def _elf(machine: int) -> bytes:
    return b"\x7fELF\x02\x01\x01" + bytes(9) + (3).to_bytes(2, "little") + machine.to_bytes(2, "little") + bytes(44)


@pytest.mark.parametrize(
    "leg, library, expected",
    [
        ("linux-aarch64", _elf(183), ""),
        ("linux-aarch64", _elf(62), "e_machine is 62, not 183"),
        ("linux-aarch64", b"not a library", "e_machine is None, not 183"),
        ("linux-aarch64", None, "no library in it"),
        ("linux-x86_64", _elf(62), "not a wheel of linux-x86_64"),
    ],
)
def test_what_is_wrong_with_a_linux_wheel(tmp_path, leg, library, expected) -> None:
    assert elf_machine(_elf(183)) == 183
    wheel = tmp_path / "codetracer_python_recorder-0.4.0-cp312-cp312-manylinux_2_17_aarch64.manylinux2014_aarch64.whl"
    with zipfile.ZipFile(wheel, "w") as archive:
        archive.writestr("codetracer_python_recorder/cli.py", "")
        if library is not None:
            archive.writestr("codetracer_python_recorder/codetracer_python_recorder.cpython-312-aarch64-linux-gnu.so", library)
    problems = wheel_binary_problems(wheel, leg)
    assert len(problems) == bool(expected) and expected in "".join(problems)
