## Complete recorder graph with approved local component qualification.
## Measured primary baseline7410f415ece99125d820ae207b9d6716f20210f7 plus
## reviewed changes, frozen13/f39/Nim7e: canonical native160/pytest178,
## default3/test10/bench9, lint and shipping passed in terminal receipt
## python-approved-bc13-complete-gates-attempt-2.json. Bench9 includes
## eight launched actions and one cached ctPrint; no overall landing claim.
## Real compiler and test boundaries only; native fetch cachefalse retains
## documented immutable766 network-monitor loss rather than bypassing it.
import std/os
import repro_project_dsl
import repro_project_dsl/uv_locked_env
import repro_dsl_stdlib/foreign_env
import python_sdk_tools
import "../codetracer-trace-format-nim/build_writer_artifacts"

# The sibling checkouts of the Nim packages the trace format's ``.nimble``
# requires (``stew``, ``results``). ``ct-print`` is compiled against them and
# against nothing else: reprobuild runs every Nim compile without access to
# the host's ``~/.nimble``, so a compile that is not told where its packages
# are fails with ``cannot open file: results``. Both are pinned in
# ``repro.lock`` through the ``pinned:`` block below, so the compile reads
# fixed revisions of them.
const ctPrintNimDependencyRoots = ["../nim-stew", "../nim-results"]

package codetracer_python_recorder:
  # Tool provisioning is declared here, not left to the caller. Reprobuild
  # refuses a recipe with `uses:` and no provisioning mode ("typed tool
  # provisioning is required ... refusing implicit PATH fallback"), and CI's
  # `dev-exec repro build|test` no longer appends `--tool-provisioning=path`
  # (metacraft-github-actions ecbf182, "honor the project's provisioning
  # mode"). On Linux and macOS it is "path", the mode every CI leg already
  # ran in through that flag: the flake dev shell that `devEnv:` below
  # activates puts every declared tool on PATH.
  # The three python-recorder-*-sdk packages are the exception. Their only
  # Linux and macOS realisation is the Nix SDK of python_sdk_tools.nim, and
  # path mode never builds a tool from Nix, so the committed
  # repro-tool-provisioning.toml overrides them to "nix" on those two hosts
  # only. On Windows it is "tarball": there is no dev shell and no Nix, so
  # every declared tool, the three SDK tools of python_sdk_tools.nim
  # included, is realised from the archive its package pins instead of
  # taken from whatever the runner's PATH lists first. For
  # the ct-print edge's gcc that matters most: path mode takes the first
  # gcc.exe on PATH, which need not be a working MinGW gcc, while tarball mode
  # realises the pinned WinLibs gcc that the zstd-dev archive is built for.
  defaultToolProvisioning (when defined(windows): tarball else: path)
  uses:
    "python-recorder-python-sdk"
    "python-recorder-uv-sdk"
    "python-recorder-maturin-sdk"
    "rustc >=1.85"
    "cargo >=1.85"
    "cargo-nextest"
    "nim >=2.2 <3.0"
    "nimble"
    "git"
    "capnp"
    "zstd"
    "bash"
    "dirname"
    "grep"
    # `zstd` above is the CLI only. `buildCtPrint` compiles and links
    # ct-print against `zstd.h`/libzstd and names the C compiler and
    # `zstd-dev` on its edge on every host; a constructor called from
    # `build:` cannot provision a tool, so this package must declare every
    # selector in build_writer_artifacts.CtPrintToolSelectors, or
    # buildCtPrint refuses the package. On Windows ct-print compiles with
    # nim's gcc back-end and `zstd-dev` is a MinGW static libzstd.a; the
    # cargo-driven actions there link with MSVC and are not given gcc (see
    # nativeRefs in `build:`).
    "zstd-dev"
    when defined(linux):
      "gcc"
      "pkg-config"
      "openssl"
    elif defined(macosx):
      "clang"
      "pkg-config"
      "openssl"
    elif defined(windows):
      "gcc"
  # The siblings this repository reads by path and CI clones next to the
  # checkout, at the revision repro.lock pins for each (setup-dev-env and
  # clone-siblings refuse a sibling the lock does not pin). None is named in
  # `uses:`, because none is a tool the build provisions, so `pinned:`
  # records each one in the lock at a fixed revision instead. A sibling left
  # out here is dropped from the lock by the next refresh, and CI then has
  # no revision to clone it at. The names are the bare repository names the
  # lock's `deps` use.
  pinned:
    # Read by path (cloned through `.github/sibling-repos`): the crate's
    # cargo `path` dependencies and the Nim FFI its build.rs compiles read
    # `../codetracer-trace-format` and `../codetracer-trace-format-nim`, and
    # the ct-print edge compiles against `../codetracer-trace-format-nim`,
    # `../nim-stew` and `../nim-results` (`ctPrintNimDependencyRoots`).
    # The storage-contract conformance test in the crate's Rust suite calls
    # codetracer_ctfs::recorder_conformance from `../codetracer-trace-format`.
    "codetracer-trace-format"
    "codetracer-trace-format-nim"
    "nim-stew"
    "nim-results"
    # Cloned by launcher-integration.yml, publish-codetracer-pypi.yml and
    # launcher-recorder-e2e.yml.
    "codetracer-launcher"
    # Cloned by launcher-recorder-e2e.yml. That workflow calls codetracer's
    # reusable launcher-recorder-e2e.yml, which builds the real `ct` desktop
    # core and the native recorder next to this checkout and clones each of
    # these at the revision this lock pins; it refuses a sibling the lock
    # does not pin. Move codetracer with codetracer's `dev`, which the
    # reusable workflow is taken from, and the other five with the revisions
    # that codetracer revision's own repro.lock pins, so `ct` is built
    # against the sources it was locked with.
    "codetracer"
    "codetracer-native-recorder"
    "nim-everywhere"
    "nim-acp"
    "nim-agent-harbor"
    "nim-agents"
  library codetracerPythonRecorder
  # Path mode takes every tool from PATH, so on Linux and macOS this
  # recipe's PATH has to be this repository's flake dev shell: the shell
  # that `nix develop`, `just` and the dev shell's ZSTD_DEV_PREFIX come
  # from, and the one setup-dev-env's `dev-exec` enters only through this
  # block. Without it `repro build` ran with the runner's own PATH, which
  # holds a Rust and Nim toolchain on some self-hosted hosts and none on
  # others ("rustc requested by uses \"rustc >=1.85\" was not found in PATH
  # while --tool-provisioning=path is active"). The same shell is what
  # `repro exec` and `repro shell` enter, so outside a Nix shell `uv` and
  # `maturin` reach `just dev` only through it. Windows has no dev shell;
  # its tools come from their tarballs.
  devEnv:
    when not defined(windows):
      useFlakeDevShell()

    activity "default"

  build:
    let base = ".repro/build/python-complete-graph"
    let root = activeProviderProjectRoot()
    let sdkInputs = @["tools/python-sdk/default.nix", "flake.lock", "nix/python.nix", ".python-version", "python_sdk_tools.nim", "repro.nim"]
    var nativeRefs = @["python-recorder-python-sdk", "cargo", "rustc", "nim", "nimble", "git", "capnp", "zstd"]
    when defined(linux): nativeRefs.add(@["gcc", "pkg-config", "openssl"])
    elif defined(macosx): nativeRefs.add(@["clang", "pkg-config", "openssl"])
    # uv, maturin and maturin's sdist mode all write into an existing `--out`
    # directory without emptying it, and runtime assembly refuses a wheel
    # directory holding more than one wheel. Each producer's directory is
    # therefore an opaque output (`removeBeforeRun`): the engine removes it
    # before the action runs, so nothing an earlier run left there, such as a
    # wheel built under another platform tag, survives into this run.
    # The PEP 517 backends of both wheels -- setuptools and wheel for the pure
    # recorder, maturin for the native one -- are the `build` dependency
    # group of pyproject.toml, pinned with their hashes in uv.lock. This
    # action installs that group, and nothing else, into an environment of
    # the SDK interpreter; the wheel actions below run against that
    # environment, offline and without build isolation, so neither takes its
    # backend from the package index or from the SDK interpreter's own
    # site-packages.
    let backendEnv = uvLockedGroupEnv("python.build-backend-env", base / "build-backend/env",
      "python-recorder-uv-sdk", "python-recorder-python-sdk",
      projectFiles = ["pyproject.toml", "codetracer-python-recorder/pyproject.toml", "codetracer-pure-python-recorder/pyproject.toml"])
    let backendPython = root / backendEnv.python
    let backendIsolation = uvLockedEnvIsolation()
    let archive = base / "pure/source.tar.gz"
    let archiveManifest = base / "pure/source-manifest.json"
    let stageCall = publicCliCall("python-recorder-python-sdk", "python-recorder-python-sdk", "", "python.pure-stage", @[
      cliArgSeq("args", @["tools/python_pure_source_archive.py", "--root", root, "--archive", archive, "--manifest", archiveManifest], kind = cpkPositional)])
    let stage = buildAction("python.pure-stage", stageCall,
      inputs = sdkInputs & @["tools/python_pure_source_archive.py", "codetracer-pure-python-recorder", ".git/index"],
      outputs = @[archive, archiveManifest], declaredOutputs = @[archive, archiveManifest],
      toolIdentityRefs = @["python-recorder-python-sdk", "git"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let pureCall = publicCliCall("python-recorder-uv-sdk", "python-recorder-uv-sdk", "", "python.pure-wheel", @[
      cliArgSeq("args", @["build", archive, "--wheel", "--out-dir", base / "pure/wheels", "--python", backendPython, "--no-build-isolation", "--no-managed-python", "--offline"], kind = cpkPositional)])
    let pureWheel = buildAction("python.pure-wheel", pureCall, deps = @[stage.id, backendEnv.action.id],
      inputs = sdkInputs & @[archive, archiveManifest, backendEnv.envDir], outputs = @[base / "pure/wheels"], declaredOutputs = @[base / "pure/wheels"], removeBeforeRun = @[base / "pure/wheels"],
      scratchDirs = @[base / "pure/cache"], env = @[("UV_CACHE_DIR", root / base / "pure/cache")] & backendIsolation,
      toolIdentityRefs = @["python-recorder-uv-sdk", "python-recorder-python-sdk"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let nativeInputs = sdkInputs & @["codetracer-python-recorder/Cargo.toml", "codetracer-python-recorder/Cargo.lock", "codetracer-python-recorder/pyproject.toml", "codetracer-python-recorder/README.md", "codetracer-python-recorder/LICENSE", "codetracer-python-recorder/src", "codetracer-python-recorder/codetracer_python_recorder", "../codetracer-trace-format/Cargo.toml", "../codetracer-trace-format/Cargo.lock", "../codetracer-trace-format/*/Cargo.toml", "../codetracer-trace-format/*/build.rs", "../codetracer-trace-format/*/src", "../codetracer-trace-format-nim/src", "../codetracer-trace-format-nim/build_ffi.nims", "../codetracer-trace-format-nim/build_ffi_flags.nim", "../codetracer-trace-format-nim/codetracer_trace_format.nimble"]
    # maturin is run as `python -m maturin` from the backend environment: the
    # maturin wheel uv.lock pins carries the maturin executable, and its
    # `__main__` runs it.
    let nativeCall = inlineExecCall(@[backendPython, "-m", "maturin", "build", "--locked", "--manifest-path", "codetracer-python-recorder/Cargo.toml", "--features", "integration-test", "--interpreter", backendPython, "--out", base / "native-test/wheels"], root)
    let nativeWheel = buildAction("python.native-integration-wheel", nativeCall, deps = @[backendEnv.action.id],
      inputs = nativeInputs & @[backendEnv.envDir], outputs = @[base / "native-test/wheels"], declaredOutputs = @[base / "native-test/wheels"], removeBeforeRun = @[base / "native-test/wheels"],
      scratchDirs = @[base / "native-test/cargo"], env = @[("CARGO_TARGET_DIR", root / base / "native-test/cargo"), ("CARGO_BUILD_JOBS", "2")] & backendIsolation,
      toolIdentityRefs = nativeRefs, dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let shippingCall = inlineExecCall(@[backendPython, "-m", "maturin", "build", "--locked", "--manifest-path", "codetracer-python-recorder/Cargo.toml", "--release", "--sdist", "--interpreter", backendPython, "--out", base / "shipping/artifacts"], root)
    let shipping = buildAction("python.shipping-wheel-sdist", shippingCall, deps = @[backendEnv.action.id],
      inputs = nativeInputs & @["codetracer-python-recorder/tests", backendEnv.envDir],
      outputs = @[base / "shipping/artifacts"], declaredOutputs = @[base / "shipping/artifacts"], removeBeforeRun = @[base / "shipping/artifacts"],
      scratchDirs = @[base / "shipping/cargo"], env = @[("CARGO_TARGET_DIR", root / base / "shipping/cargo"), ("CARGO_BUILD_JOBS", "2")] & backendIsolation,
      toolIdentityRefs = nativeRefs, dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let sourceManifest = base / "source/identity.json"
    let identityCall = publicCliCall("python-recorder-python-sdk", "python-recorder-python-sdk", "", "python.source-identity", @[
      cliArgSeq("args", @["tools/python_source_identity.py", "--root", root, "--manifest", sourceManifest], kind = cpkPositional)])
    let sourceIdentity = buildAction("python.source-identity", identityCall,
      inputs = sdkInputs & @["uv.lock", "pyproject.toml", "codetracer-python-recorder/pyproject.toml", "codetracer-python-recorder/Cargo.toml", "codetracer-pure-python-recorder/pyproject.toml", "tools/python_source_identity.py"], outputs = @[sourceManifest], declaredOutputs = @[sourceManifest],
      toolIdentityRefs = @["python-recorder-python-sdk", "python-recorder-uv-sdk"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let externalCache = base / "external/cache"
    let externalManifest = base / "external/manifest.json"
    let fetchCall = publicCliCall("python-recorder-python-sdk", "python-recorder-python-sdk", "", "python.external-fetch", @[
      cliArgSeq("args", @["tools/python_external_cache_provisioning.py", "--root", root, "--cache", externalCache, "--scratch", base / "external/provisioner", "--manifest", externalManifest, "--source-manifest", sourceManifest], kind = cpkPositional)])
    let externalFetch = buildAction("python.external-fetch", fetchCall, deps = @[sourceIdentity.id],
      inputs = sdkInputs & @[sourceManifest, "tools/python_external_cache_provisioning.py", "codetracer-python-recorder/Cargo.toml", "uv.lock", "pyproject.toml", "codetracer-python-recorder/pyproject.toml", "codetracer-pure-python-recorder/pyproject.toml"],
      outputs = @[externalCache, externalManifest], declaredOutputs = @[externalCache, externalManifest],
      scratchDirs = @[base / "external/provisioner"], toolIdentityRefs = @["python-recorder-python-sdk", "python-recorder-uv-sdk"],
      dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let runtime = base / "runtime"
    let runtimeManifest = base / "runtime-manifest.json"
    let assemblyCall = publicCliCall("python-recorder-python-sdk", "python-recorder-python-sdk", "", "python.runtime-assembly", @[
      cliArgSeq("args", @["tools/python_runtime_assembly.py", "--root", root, "--runtime", runtime, "--scratch", base / "assembly", "--manifest", runtimeManifest, "--native-wheels", base / "native-test/wheels", "--pure-wheels", base / "pure/wheels", "--external-cache", externalCache, "--external-manifest", externalManifest, "--source-manifest", sourceManifest], kind = cpkPositional)])
    let runtimeAssembly = buildAction("python.runtime-assembly", assemblyCall, deps = @[externalFetch.id, nativeWheel.id, pureWheel.id],
      inputs = sdkInputs & @["tools/python_runtime_assembly.py", sourceManifest, externalCache, externalManifest, base / "native-test/wheels", base / "pure/wheels", "uv.lock", "pyproject.toml", "codetracer-python-recorder/pyproject.toml", "codetracer-python-recorder/Cargo.toml", "codetracer-pure-python-recorder/pyproject.toml"],
      outputs = @[runtime, runtimeManifest], declaredOutputs = @[runtime, runtimeManifest], scratchDirs = @[base / "assembly"],
      toolIdentityRefs = @["python-recorder-python-sdk", "python-recorder-uv-sdk"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    const nimRoot = "../codetracer-trace-format-nim"
    # Absolute and normalized, as `buildCtPrint` requires; it passes each
    # as a `--path:` and declares it an input of the compile. The provider
    # also runs this body once while it starts up, with no project root to
    # resolve them against; nothing that pass registers is kept, so it gets
    # no directories instead of relative ones the constructor would refuse.
    var ctPrintNimDependencyDirs: seq[string] = @[]
    if not providerStartupBodyActive():
      for dependencyRoot in ctPrintNimDependencyRoots:
        ctPrintNimDependencyDirs.add(normalizedPath(root / dependencyRoot))
    let decoder = buildCtPrint(nimRoot, nimDependencyDirs = ctPrintNimDependencyDirs)
    let decoderArtifact = ctPrintPath(nimRoot)
    let testInputs = nativeInputs & @[runtime, runtimeManifest, decoderArtifact, "codetracer-python-recorder/tests", "codetracer-pure-python-recorder", "tools/python-sdk/default.nix", ".git/index"]
    # CODETRACER_PYTHON_RECORDER_TEST_INSTALLED: the suites that run the
    # recorder in a child process put the source tree first on PYTHONPATH,
    # which `just test` satisfies by building the extension in place. This
    # graph never does; it installs the wheel it built into `runtime`, so it
    # asks the suites to import that wheel instead
    # (tests/python/support/recorder_env.py).
    let runtimeBaseEnv = @[("UV_PROJECT_ENVIRONMENT", root / runtime), ("PYO3_PYTHON", root / runtime / "bin/python"), ("CARGO_BUILD_JOBS", "2"), ("CODETRACER_PYTHON_RECORDER_TEST_INSTALLED", "1")]
    # Bytecode. The runtime and the source tree are inputs of every action
    # below, so no Python process may write `__pycache__` beside the modules
    # it imports. The actions that only start the interpreter (cargo tests,
    # the CLI guard, the Rust bench) forbid bytecode writes outright with
    # PYTHONDONTWRITEBYTECODE.
    #
    # The pytest actions must not: pytest's assertion rewriter caches its
    # rewritten modules only when `sys.dont_write_bytecode` is false
    # (pytest 8.4 `_pytest/assertion/rewrite.py`, `exec_module`). Without a
    # cache, every pytest process rewrites every test module and every
    # assert-rewritten plugin package (anyio, pytest-cov) in Python, from
    # scratch. The suites start recorded child pytest processes, and under
    # `--no-framework-filters` the recorder traces each step of that
    # rewriting, which took one such test from under 3 minutes to more than
    # 90. They get PYTHONPYCACHEPREFIX instead, which keeps bytecode writes
    # enabled but sends every `.pyc` to a separate tree; pytest writes its
    # rewritten `.pyc` files there too (`get_cache_dir` honours
    # `sys.pycache_prefix`). See
    # https://docs.python.org/3/using/cmdline.html#envvar-PYTHONPYCACHEPREFIX
    # The tree is a scratch directory of its action: the engine empties it
    # before each run, and nothing written or read back under it is
    # evidence, so the cache can neither leak between runs nor key one.
    let runtimeEnv = runtimeBaseEnv & @[("PYTHONDONTWRITEBYTECODE", "1")]
    let pytestPycache = base / "pytest-pycache"
    let pyBenchPycache = base / "bench/python/pycache"
    let nextestCall = publicCliCall("python-recorder-uv-sdk", "python-recorder-uv-sdk", "", "python.native-tests", @[
      cliArgSeq("args", @["run", "--no-sync", "cargo", "nextest", "run", "--manifest-path", "codetracer-python-recorder/Cargo.toml", "--workspace", "--no-default-features"], kind = cpkPositional)])
    let nativeTests = buildAction("python.native-tests", nextestCall, deps = @[runtimeAssembly.id, decoder.id],
      inputs = testInputs, scratchDirs = @[base / "native-tests/cargo", base / "native-tests/uv-cache"],
      env = runtimeEnv & @[("CARGO_TARGET_DIR", root / base / "native-tests/cargo"), ("UV_CACHE_DIR", root / base / "native-tests/uv-cache")],
      toolIdentityRefs = nativeRefs & @["python-recorder-uv-sdk", "cargo-nextest"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let pytestCall = publicCliCall("python-recorder-uv-sdk", "python-recorder-uv-sdk", "", "python.full-pytest", @[
      cliArgSeq("args", @["run", "--no-sync", "--group", "dev", "--group", "test", "--group", "web", "python", "-m", "pytest", "codetracer-python-recorder/tests/python", "codetracer-pure-python-recorder", "--basetemp", base / "pytest/tmp", "-o", "cache_dir=" & (base / "pytest/cache")], kind = cpkPositional)])
    let pytest = buildAction("python.full-pytest", pytestCall, deps = @[runtimeAssembly.id, decoder.id],
      inputs = testInputs, scratchDirs = @[base / "pytest", pytestPycache, ".repro/build/python-installed-wheel-tests"], env = runtimeBaseEnv & @[("PYTHONPYCACHEPREFIX", root / pytestPycache), ("TMPDIR", root / base / "pytest"), ("UV_CACHE_DIR", root / base / "pytest/uv-cache"), ("CODETRACER_TRACE_FILTER_PERF", "1"), ("CODETRACER_TRACE_FILTER_PERF_OUTPUT", root / base / "pytest/trace_filter_py.json")],
      toolIdentityRefs = nativeRefs & @["python-recorder-uv-sdk", "bash"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let guardCall = publicCliCall("bash", "bash", "", "python.cli-guard", @[
      cliArgSeq("args", @["codetracer-python-recorder/tests/verify-cli-convention-no-silent-skip.sh"], kind = cpkPositional)])
    let guard = buildAction("python.cli-guard", guardCall, deps = @[runtimeAssembly.id],
      inputs = testInputs & @["codetracer-python-recorder/tests/verify-cli-convention-no-silent-skip.sh"],
      env = runtimeEnv & @[("PYTHON_RECORDER_PYTHON", root / runtime / "bin/python")],
      toolIdentityRefs = @["bash", "dirname", "grep", "python-recorder-python-sdk"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let rustBenchCall = publicCliCall("python-recorder-uv-sdk", "python-recorder-uv-sdk", "", "python.rust-bench", @[
      cliArgSeq("args", @["run", "--no-sync", "cargo", "bench", "--manifest-path", "codetracer-python-recorder/Cargo.toml", "--no-default-features", "--bench", "trace_filter"], kind = cpkPositional)])
    let rustBench = buildAction("python.rust-bench", rustBenchCall, deps = @[runtimeAssembly.id],
      inputs = nativeInputs & @[runtime, runtimeManifest, "codetracer-python-recorder/benches"],
      outputs = @[base / "bench/cargo"], declaredOutputs = @[base / "bench/cargo"], scratchDirs = @[base / "bench/rust-uv-cache"],
      env = runtimeEnv & @[("CARGO_TARGET_DIR", root / base / "bench/cargo"), ("UV_CACHE_DIR", root / base / "bench/rust-uv-cache")],
      toolIdentityRefs = nativeRefs & @["python-recorder-uv-sdk"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    let pyBenchCall = publicCliCall("python-recorder-uv-sdk", "python-recorder-uv-sdk", "", "python.python-bench", @[
      cliArgSeq("args", @["run", "--no-sync", "--group", "dev", "--group", "test", "python", "-m", "pytest", "codetracer-python-recorder/tests/python/perf/test_trace_filter_perf.py", "-q", "--basetemp", base / "bench/python/tmp", "-o", "cache_dir=" & (base / "bench/python/cache")], kind = cpkPositional)])
    let pyBench = buildAction("python.python-bench", pyBenchCall, deps = @[runtimeAssembly.id, decoder.id],
      inputs = testInputs, outputs = @[base / "bench/python/trace_filter_py.json"], declaredOutputs = @[base / "bench/python/trace_filter_py.json"],
      scratchDirs = @[base / "bench/python/tmp", base / "bench/python/uv-cache", base / "bench/python/cache", pyBenchPycache], env = runtimeBaseEnv & @[("PYTHONPYCACHEPREFIX", root / pyBenchPycache), ("TMPDIR", root / base / "bench/python/tmp"), ("UV_CACHE_DIR", root / base / "bench/python/uv-cache"), ("CODETRACER_TRACE_FILTER_PERF", "1"), ("CODETRACER_TRACE_FILTER_PERF_OUTPUT", root / base / "bench/python/trace_filter_py.json")],
      toolIdentityRefs = nativeRefs & @["python-recorder-uv-sdk"], dependencyPolicy = automaticMonitorPolicy(), cacheable = false)
    discard collect("default", @[shipping, pureWheel])
    discard collect("test", @[nativeTests, pytest, guard])
    discard collect("cargo-test", @[nativeTests])
    discard collect("bench", @[rustBench, pyBench])
    # Local source, artifact ownership and full-surface controls are qualified.
    # Windows SDK/native platform, full integration and mandatory standard-seven
    # hook qualification remain required; monitored network loss is retained
    # as an explicit noncached artifact boundary, not complete network capture.
