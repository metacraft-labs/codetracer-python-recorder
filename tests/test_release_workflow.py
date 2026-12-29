"""What the release workflow may publish, from where, and with what.

A file on PyPI can never be replaced, and the two publish jobs can mint the OIDC
token Trusted Publishing accepts, so these rules are checked against the
workflow file itself (.github/workflows/recorder-release.yml). Each rule is also
run on a copy of the workflow that breaks it, so a checker that stopped seeing
anything fails as well. The rules are the release review's: who may mint the
token, where those jobs run, that their actions are pinned by commit, that they
build nothing, which branch a release comes from, the release files, and the
check against the CodeTracer release the recorder ships with.
"""

from __future__ import annotations

import copy
import re
import sys
from pathlib import Path

import pytest
import yaml

REPO = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO / "scripts"))

from check_release_wheels import wheel_problems  # noqa: E402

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
ENVIRONMENTS = {"publish-testpypi": "testpypi", "publish-pypi": "pypi-production"}


def mints_token(permissions: object) -> bool:
    if isinstance(permissions, dict):
        return permissions.get("id-token") == "write"
    return permissions == "write-all"


def runs(job: dict) -> list[str]:
    return [str(step.get("run", "")) for step in job.get("steps") or []]


def uses(job: dict) -> list[str]:
    return [str(step["uses"]) for step in job.get("steps") or [] if "uses" in step]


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
        if "ephemeral" not in (job.get("runs-on") or []):
            problems.append(f"{name}: not on an ephemeral runner")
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
    legs = {leg["name"]: leg for leg in jobs.get("build", {}).get("strategy", {}).get("matrix", {}).get("include", [])}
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
    # What compiles the code under test runs on ephemeral runners where one exists (Linux).
    if "ephemeral" not in (jobs.get("verify", {}).get("runs-on") or []):
        problems.append("verify: not on an ephemeral runner")
    for leg_name, leg in legs.items():
        if leg_name.startswith("linux-") and "ephemeral" not in leg.get("os", []):
            problems.append(f"build: {leg_name} not on an ephemeral runner")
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


def _linux_leg_on_shared_pool(w: dict) -> None:
    w["jobs"]["build"]["strategy"]["matrix"]["include"][0]["os"] = ["self-hosted", "linux", "x64"]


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
    (_shared_pool, "publish-pypi: not on an ephemeral runner"),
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
    (_verify_on_shared_pool, "verify: not on an ephemeral runner"),
    (_linux_leg_on_shared_pool, "linux-x86_64 not on an ephemeral runner"),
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
