{
  description = "Development environment for CodeTracer recorders (pure-python and rust-backed)";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.11";
    pre-commit-hooks.url = "github:cachix/git-hooks.nix";

    # The crate names these crates by Cargo path
    # (`../../codetracer-trace-format/...`), so in a Nix sandbox they have to
    # arrive as an input. Source only: the package places it at that relative
    # path itself (see `recorderSrc` below) and nothing here uses its flake
    # outputs, so its toolchain inputs stay out of this lock.
    codetracer-trace-format = {
      url = "github:metacraft-labs/codetracer-trace-format/agents";
      flake = false;
    };

    # The CTFS trace writer's static archive (`packages.trace-writer-ffi`),
    # which `codetracer_trace_writer_nim` links. Deliberately does NOT follow
    # our nixpkgs: its Nim comes from its own toolchains input, and that
    # repository's archive is built and tested against that package set.
    codetracer-trace-format-nim.url = "github:metacraft-labs/codetracer-trace-format-nim/agents";

    # Only for the release workflow's linux-aarch64 wheel, cross-built on x86_64:
    # a Rust toolchain with the aarch64-unknown-linux-gnu std (devShells
    # .release-cross-aarch64). The default shell keeps nixpkgs' rustc.
    fenix = {
      url = "github:nix-community/fenix";
      inputs.nixpkgs.follows = "nixpkgs";
    };
  };

  outputs =
    {
      self,
      nixpkgs,
      pre-commit-hooks,
      codetracer-trace-format,
      codetracer-trace-format-nim,
      fenix,
    }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forEachSystem = nixpkgs.lib.genAttrs systems;

      # THE Python version, read from ./.python-version — see nix/python.nix
      # for why the single source is a plain file rather than a nix attribute
      # (uv and env.ps1 read it too, and neither can read nix).
      #
      # This repo produces the ABI-locked artefact, so it OWNS the version.
      # Downstream reads `lib.python.*` below instead of passing an
      # interpreter in; a consumer that asserts a version at the producer is
      # exactly the inversion that let codetracer's dev shell build a 3.13
      # venv against a cpython-312 extension.
      python = import ./nix/python.nix { inherit (nixpkgs) lib; };

      # Helper function to build the recorder packages for a given Python interpreter.
      # Consumers can call this with their own nixpkgs and Python version to ensure
      # ABI compatibility.
      #
      # Prefer `mkCodetracerPackagesDefault pkgs` (below) unless you are
      # deliberately building for an interpreter other than the declared one:
      # it takes the version from `.python-version` so the caller cannot pick
      # one that disagrees with the extension this repo ships.
      mkCodetracerPackages =
        pkgs: python:
        let
          # Read versions from pyproject.toml files
          purePythonProjectToml = builtins.fromTOML (
            builtins.readFile ./codetracer-pure-python-recorder/pyproject.toml
          );
          rustBackedProjectToml = builtins.fromTOML (
            builtins.readFile ./codetracer-python-recorder/pyproject.toml
          );

          # The layout the crate's Cargo.toml assumes, reproduced as one source
          # tree: the crate two levels down, and the trace-format workspace at
          # `../../codetracer-trace-format` from it. `importCargoLock` vendors
          # registry crates only, so path dependencies must really be on disk.
          # The whole trace-format tree is needed, not only the crates the
          # recorder uses, because Cargo loads that workspace's root manifest for
          # its path dependencies and that manifest requires every member.
          recorderSrcName = "codetracer-python-recorder-src";
          recorderSrc = pkgs.runCommandLocal recorderSrcName { } ''
            mkdir -p $out/codetracer-python-recorder
            cp -r ${./codetracer-python-recorder} $out/codetracer-python-recorder/codetracer-python-recorder
            cp -r ${codetracer-trace-format} $out/codetracer-trace-format
          '';
        in
        {
          # Pure Python recorder package
          codetracer-pure-python-recorder = python.pkgs.buildPythonPackage {
            pname = "codetracer-pure-python-recorder";
            version = purePythonProjectToml.project.version;
            pyproject = true;

            src = ./codetracer-pure-python-recorder;

            build-system = with python.pkgs; [
              setuptools
            ];

            pythonImportsCheck = [ "codetracer_pure_python_recorder" ];

            meta = {
              description = "Pure-Python prototype recorder producing CodeTracer traces";
              license = pkgs.lib.licenses.mit;
            };
          };

          # Rust-backed recorder package
          codetracer-python-recorder = python.pkgs.buildPythonPackage {
            pname = "codetracer-python-recorder";
            version = rustBackedProjectToml.project.version;
            pyproject = true;

            src = recorderSrc;
            sourceRoot = "${recorderSrcName}/codetracer-python-recorder/codetracer-python-recorder";

            # Link the writer the Nim repository's own package built, so no Nim
            # toolchain or nimble network access is needed in the sandbox
            # (codetracer_trace_writer_nim/build.rs). Resolved from the HOST
            # platform of `pkgs` because `lib.mkCodetracerPackages` and the
            # overlay receive the consumer's package set, not one this flake
            # instantiated. Lazily: a consumer that takes only the pure-Python
            # recorder never forces this attribute.
            CODETRACER_TRACE_WRITER_NIM_PREBUILT =
              codetracer-trace-format-nim.packages.${pkgs.stdenv.hostPlatform.system}.trace-writer-ffi;

            # pyproject.toml declares black as a runtime dependency (the
            # recorder's autoformat pass), and nixpkgs' pythonRuntimeDepsCheck
            # refuses a package that does not provide what it declares.
            dependencies = [ python.pkgs.black ];

            cargoDeps = pkgs.rustPlatform.importCargoLock {
              lockFile = ./codetracer-python-recorder/Cargo.lock;
            };

            nativeBuildInputs = with pkgs; [
              rustPlatform.cargoSetupHook
              rustPlatform.maturinBuildHook
              capnproto
              pkg-config
            ];

            pythonImportsCheck = [ "codetracer_python_recorder" ];

            meta = {
              description = "Low-level Rust-backed Python module for CodeTracer recording (PyO3)";
              license = pkgs.lib.licenses.mit;
            };
          };
        };

    in
    {
      # The declared interpreter, for consumers. `lib` outputs are
      # system-independent, so a downstream flake reads these without
      # instantiating a package set:
      #
      #   inputs."codetracer-python-recorder".lib.python.version     "3.12"
      #   inputs."codetracer-python-recorder".lib.python.abiTag      "cpython-312"
      #   inputs."codetracer-python-recorder".lib.python.packageFor  pkgs -> drv
      #
      # codetracer/nix/python.nix consumes exactly this, which is what lets
      # that repo state no Python version of its own.
      lib.python = python;

      # Expose the helper function for advanced users who want to build for custom Python versions
      lib.mkCodetracerPackages = mkCodetracerPackages;

      # The same helper with the declared interpreter already supplied. This is
      # the one downstream should call: it cannot be given a version that
      # disagrees with the extension this repo ships.
      lib.mkCodetracerPackagesDefault = pkgs: mkCodetracerPackages pkgs (python.packageFor pkgs);

      packages = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };

          # Default packages use the DECLARED interpreter (./.python-version),
          # not `pkgs.python3`.
          #
          # `pkgs.python3` follows nixpkgs' default, which is 3.13 on the
          # current pin and will be 3.14 on some later one — at which point
          # `nix build .#codetracer-python-recorder` would silently start
          # building for an interpreter OUTSIDE this package's own
          # `requires-python = ">=3.12,<3.14"`. A default that moves when
          # nixpkgs moves is not a default this repo chose.
          defaultPackages = mkCodetracerPackages pkgs (python.packageFor pkgs);

          # Also provide version-specific packages for users who need them.
          # These are the multi-version support matrix, a different claim from
          # "the version we build against": one of them must be the declared
          # one, and codetracer's scripts/test-python-version-alignment.sh
          # checks that it is.
          python312Packages = mkCodetracerPackages pkgs pkgs.python312;
          python313Packages = mkCodetracerPackages pkgs pkgs.python313;

        in
        {
          # Default packages (the interpreter declared in ./.python-version)
          inherit (defaultPackages) codetracer-pure-python-recorder codetracer-python-recorder;
          default = defaultPackages.codetracer-python-recorder;

          # Version-specific packages
          codetracer-python-recorder-python312 = python312Packages.codetracer-python-recorder;
          codetracer-python-recorder-python313 = python313Packages.codetracer-python-recorder;
          codetracer-pure-python-recorder-python312 = python312Packages.codetracer-pure-python-recorder;
          codetracer-pure-python-recorder-python313 = python313Packages.codetracer-pure-python-recorder;
        }
      );

      # Overlay for easy integration into other flakes.
      #
      # This one is deliberately NOT switched to the declared interpreter, and
      # it is
      # the one output that `.python-version` does not govern: an overlay
      # exists to put the recorder into the CONSUMER's default interpreter, and
      # overriding `python312` here would leave `python3` — the attribute the
      # consumer actually writes — without the package, which is not an
      # overlay. Nor can it assert the two agree: nixpkgs' default `python3` is
      # 3.13 on current pins, so an assert would break the overlay for every
      # user today rather than catch anything.
      #
      # BOUNDARY, stated rather than papered over: a consumer of this overlay
      # gets the recorder built for ITS `python3`, which may not be the version
      # this repo publishes wheels for. That is a supported thing to want (it
      # is why the overlay takes `final.python3`) — but it means the overlay is
      # outside the single source. Consumers that need the ABI this repo ships
      # should use `lib.mkCodetracerPackagesDefault pkgs` instead, which cannot
      # pick a different one. codetracer does exactly that.
      overlays.default =
        final: prev:
        let
          packages = mkCodetracerPackages final final.python3;
        in
        {
          python3 = prev.python3.override {
            packageOverrides = pyFinal: pyPrev: {
              codetracer-python-recorder = packages.codetracer-python-recorder;
              codetracer-pure-python-recorder = packages.codetracer-pure-python-recorder;
            };
          };
          python3Packages = final.python3.pkgs;
        };

      checks = forEachSystem (system: {
        pre-commit-check = pre-commit-hooks.lib.${system}.run {
          src = ./.;
          hooks = {
            lint = {
              enable = true;
              name = "Lint";
              entry = "just lint";
              language = "system";
              pass_filenames = false;
            };
          };
        };
      });

      devShells = forEachSystem (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
          preCommit = self.checks.${system}.pre-commit-check;
          declaredPython = python.packageFor pkgs;
          # The locked build SDK (tools/python-sdk) whose identity the Repro graph
          # (python_sdk_tools.nim) records; tests read it from RECORDER_TEST_BUILD_SDK.
          recorderBuildSdk = import ./tools/python-sdk/default.nix { inherit system; };
          pureRecorderPkg = (mkCodetracerPackages pkgs declaredPython).codetracer-pure-python-recorder;
          # The committed `.pre-commit-config.yaml` is what the pre-commit hook
          # runs, with the flake's pre-commit: the flake provides the tools, the
          # committed config provides the rules. git-hooks.nix's own installer
          # refuses to replace a committed config and then installs nothing.
          installGitHooks = ''
            bash ${./scripts/install-git-hooks.sh} ${pkgs.lib.getExe preCommit.config.package} || exit $?
          '';
          # The hooks are installed into
          # `git rev-parse --show-toplevel` of the directory the shell is entered
          # from, so `nix develop /path/to/this-repo` run inside another checkout
          # would plant this repository's hooks there. `ownRepoOnly` runs a snippet
          # only when that toplevel is this repository, recognised by a `flake.nix`
          # identical to the one this shell was evaluated from; anything it cannot
          # establish counts as another repository, so it fails safe.
          # tests/test_dev_shell_writes_nothing_elsewhere.sh
          ownRepoOnly = script: ''
            _own_repo_root="$(${pkgs.git}/bin/git rev-parse --show-toplevel 2>/dev/null || true)"
            if [ -n "$_own_repo_root" ] && [ -f "$_own_repo_root/flake.nix" ] \
              && [ "$(${pkgs.coreutils}/bin/sha256sum "$_own_repo_root/flake.nix" | ${pkgs.coreutils}/bin/cut -d' ' -f1)" \
                = "${builtins.hashFile "sha256" ./flake.nix}" ]; then
            ${script}
            # A clone where git-hooks.nix's own installer once ran keeps its RELATIVE
            # core.hooksPath `.git/hooks`, in the config every worktree shares. A linked
            # worktree cannot resolve it (there `.git` is a file), so git silently runs
            # no hooks there. Point it at the common hooks directory instead.
            if [ "$(${pkgs.git}/bin/git config --local --get core.hooksPath 2>/dev/null)" = .git/hooks ]; then
              ${pkgs.git}/bin/git config --local core.hooksPath "$(${pkgs.git}/bin/git rev-parse --path-format=absolute --git-common-dir)/hooks"
            fi
            # `pre-commit install` (and git-hooks.nix's installer, where it once ran)
            # moves each Reprobuild hook dispatcher aside to `<hook>.legacy` and puts
            # its shim in the slot, so the managed hook (for pre-push, the publication
            # gate) runs only by accident. Put the dispatcher back and chain the shim as
            # `<hook>.repro-local`, which the dispatcher runs: the layout
            # `repro hooks ensure --vcs` produces.
            _hooks="$(${pkgs.git}/bin/git rev-parse --path-format=absolute --git-path hooks 2>/dev/null || true)"
            for _legacy in "$_hooks"/*.legacy; do
              [ -f "$_legacy" ] && grep -q 'reprobuild hook dispatcher' "$_legacy" || continue
              _slot="''${_legacy%.legacy}"
              if [ -f "$_slot" ] && grep -q 'reprobuild hook dispatcher' "$_slot"; then
                rm -f "$_legacy"
              elif [ ! -e "$_slot" ] || grep -Eq '^# File generated by (pre-commit|prek)' "$_slot"; then
                if [ -f "$_slot.repro-local" ] && ! grep -Eq '^# File generated by (pre-commit|prek)' "$_slot.repro-local"; then
                  echo "git-hooks: $_slot.repro-local is your own hook; run 'repro hooks ensure --vcs' to reconcile." >&2
                  continue
                fi
                if [ -e "$_slot" ]; then mv -f "$_slot" "$_slot.repro-local"; fi
                mv -f "$_legacy" "$_slot"
              else
                echo "git-hooks: $_slot is not a pre-commit shim; run 'repro hooks ensure --vcs' to reconcile." >&2
              fi
            done
            unset _hooks _legacy _slot
            fi
            unset _own_repo_root
          '';
        in
        {
          # Minimal shell for running the pure-Python recorder in downstream
          # projects (e.g. CodeTracer flow tests on macOS without a full nix
          # dev shell). Provides the DECLARED interpreter (./.python-version)
          # plus the recorder pre-installed. It used to name python312 three
          # times; those were three more places the version could drift from
          # the extension this repo ships.
          python-recorder = pkgs.mkShell {
            packages = [
              (declaredPython.withPackages (_: [ pureRecorderPkg ]))
            ];
            shellHook = ''
              export CODETRACER_PYTHON_CMD="${declaredPython}/bin/python3"
              export CODETRACER_PYTHON_VERSION="${python.version}"
              export CODETRACER_PYTHON_ABI_TAG="${python.abiTag}"
              export CODETRACER_PYTHON_RECORDER_PATH="${./codetracer-pure-python-recorder/src/trace.py}"
            '';
          };

          default = pkgs.mkShell {
            RECORDER_TEST_BUILD_SDK = "${recorderBuildSdk}";

            # A prefix holding both zstd.h and libzstd, for reprobuild's path
            # mode. That mode resolves programs from PATH, and a library has
            # no program there, so reprobuild reads the prefix of the C
            # library `zstd-dev` (declared in repro.nim for the ct-print edge)
            # from this variable and checks include/zstd.h and lib/libzstd*
            # under it. nixpkgs splits zstd into a `dev` output (the header)
            # and an `out` output (the library), so the prefix joins the two.
            # It is the same nixpkgs zstd as the one below, so the header
            # matches the library this shell's compiler links.
            ZSTD_DEV_PREFIX = pkgs.symlinkJoin {
              name = "zstd-dev-prefix";
              paths = [
                pkgs.zstd.dev
                pkgs.zstd.out
              ];
            };
            packages = [
              # The declared interpreter FIRST, so a bare `python3` in this
              # shell is the one ./.python-version names. It used to be
              # python310 — the first entry of the matrix below — which meant
              # `python3 --version` in this shell answered 3.10 while
              # everything the repo builds targets 3.12.
              declaredPython
            ]
            ++ (with pkgs; [
              bashInteractive

              # The multi-version SUPPORT MATRIX. A different claim from "the
              # version we build against": these are the interpreters `just
              # test-all` / `uv sync -p` can be pointed at. `declaredPython` is
              # one of them, and codetracer's
              # scripts/test-python-version-alignment.sh checks that it is.
              python310
              python311
              python312
              python313
              just
              git-lfs

              # Linters and type checkers for Python code
              ruff
              black
              mypy

              # Rust toolchain for the Rust-backed Python module
              cargo
              rustc
              rustfmt
              clippy
              rust-analyzer
              cargo-nextest
              llvmPackages_latest.llvm

              # Build tooling for Python extensions
              maturin
              uv
              pkg-config

              # Nim toolchain for the codetracer_trace_writer_nim
              # build.rs (compiles the Nim FFI sources from the
              # codetracer-trace-format-nim sibling repo to a static
              # library that the Rust crate links).
              nim
              nimble

              # CapNProto
              capnproto

              # zstd headers + libs -- nim's codetracer_trace_writer
              # imports zstd_seekable_bindings.nim which #include
              # <zstd.h> via nim's C backend; without zstd.dev on the
              # PATH the `nim c` of ct-print fails with 'zstd.h: No
              # such file or directory'.
              zstd
              zstd.dev

              # Benchmark visualisation
              gnuplot

              # Nix formatter
              nixfmt-rfc-style
            ])
            # `prek` replaces the legacy `pre-commit` workflow (workspace
            # prek-migration directive 2026-05).
            # The tools the committed .pre-commit-config.yaml runs as `language: system`
            # hooks: the flake provides the tools, the committed config the rules.
            ++ [
              pkgs.prek
              pkgs.git
              pkgs.editorconfig-checker
              pkgs.opentofu
              pkgs.nodePackages.prettier
            ]
            # cargo-llvm-cov is a coverage-only tool that is marked broken on
            # aarch64-darwin in the pinned nixpkgs. Including it unconditionally
            # made the whole devShell fail to evaluate under `direnv`/`nix
            # develop` on macOS (the shell silently fell back to the host
            # environment — no uv/maturin/python3.13). Gate it to non-darwin so a
            # plain `direnv exec` yields a working build/record/test shell on
            # macOS; Linux CI keeps coverage.
            ++ pkgs.lib.optionals (!pkgs.stdenv.isDarwin) [ pkgs.cargo-llvm-cov ]
            ++ preCommit.enabledPackages;

            shellHook = ''
              # When having more than one python version in the shell this variable breaks `maturin build`
              # because it always leads to having SOABI be the one from the highest version
              unset PYTHONPATH

              # Publish the declared interpreter so scripts in this shell never
              # have to resolve `python3` from PATH or restate a version. Same
              # names codetracer's dev shell exports, so a script that reads
              # them works in either.
              export CODETRACER_PYTHON_VERSION="${python.version}"
              export CODETRACER_PYTHON_ABI_TAG="${python.abiTag}"
              export CODETRACER_PYTHON_CMD="${declaredPython}/bin/python3"

              # `cargo <subcommand>` looks for `cargo-<subcommand>` in
              # `$CARGO_HOME/bin` BEFORE it searches PATH. On any machine with
              # rustup -- including the self-hosted macOS runner -- that
              # directory holds rustup's proxies, so `cargo fmt` / `cargo
              # clippy` run rustup's proxies instead of the rustfmt and clippy
              # above and fail with "'cargo-fmt' is not installed for the
              # toolchain" (or run a different release than this rustc).
              #
              # The shell therefore gets its own CARGO_HOME with no `bin/`, so
              # subcommand lookup falls through to PATH. `registry/` and `git/`
              # are symlinks to the real CARGO_HOME, and so are its config and
              # credentials when present: the download cache is shared, and
              # only the proxy directory is left behind.
              _ct_real_cargo_home="''${CARGO_HOME:-$HOME/.cargo}"
              _ct_cargo_home="''${XDG_CACHE_HOME:-$HOME/.cache}/codetracer-python-recorder/cargo-home"
              if [ "$_ct_real_cargo_home" != "$_ct_cargo_home" ]; then
                mkdir -p "$_ct_cargo_home" \
                  "$_ct_real_cargo_home/registry" "$_ct_real_cargo_home/git"
                # Re-pointed on every entry, so a changed CARGO_HOME is followed
                # rather than left sharing the previous one's cache. Only a link
                # is ever replaced; a real file placed here is left alone.
                for _ct_entry in registry git config.toml credentials.toml; do
                  if [ -e "$_ct_real_cargo_home/$_ct_entry" ] &&
                    { [ -L "$_ct_cargo_home/$_ct_entry" ] ||
                      [ ! -e "$_ct_cargo_home/$_ct_entry" ]; }; then
                    ln -sfn "$_ct_real_cargo_home/$_ct_entry" "$_ct_cargo_home/$_ct_entry"
                  fi
                done
                export CARGO_HOME="$_ct_cargo_home"
              fi
              unset _ct_real_cargo_home _ct_cargo_home _ct_entry

              ${ownRepoOnly installGitHooks}
            '';
          };
        }
        # The default shell with a Rust that also has the aarch64 std, first on
        # PATH, for the release workflow's linux-aarch64 leg: `maturin build
        # --zig --target aarch64-unknown-linux-gnu` on an x86_64 runner. The
        # trace-format build script compiles its Nim archive for that target.
        // nixpkgs.lib.optionalAttrs (system == "x86_64-linux") {
          release-cross-aarch64 =
            let
              fenixPkgs = fenix.packages.${system};
              crossRust = fenixPkgs.combine [
                fenixPkgs.stable.cargo
                fenixPkgs.stable.rustc
                fenixPkgs.targets.aarch64-unknown-linux-gnu.stable.rust-std
              ];
            in
            self.devShells.${system}.default.overrideAttrs (old: {
              nativeBuildInputs = [ crossRust ] ++ (old.nativeBuildInputs or [ ]);
            });
        }
      );
    };
}
