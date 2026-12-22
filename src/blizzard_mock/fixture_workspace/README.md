# `blizzard_mock.fixture_workspace` — fixture-workspace scaffold

## Contract

A scaffold tool that **mints a disposable fixture workspace** for the runner-under-test to act on. It is **winter-free
by default**; given a local winter source or a workspace version it additionally mints a **real winter workspace**,
because the winter binding's acquire / release / reset-on-acquire is exactly the behavior that must be *seen* working
there:

- A directory of **bare git origin repos**, addressed as `file://` remotes (no network, no real forge in the git path),
  each with a small committed history.
- **Without either** (the default): an empty `workspace/` directory and a manifest recording no winter source. Runners
  on the built-in `basic` provider point at the origins directly.
- **With a winter source** (`--winter-source` or `$BLIZZARD_MOCK_WINTER_SOURCE`): a real winter workspace initialized
  against the origins, with a generated `.winter/config.toml` declaring them as project repos. It is a real workspace
  root: the runner drives the real `winter` CLI against *it* (`winter ws init`, env creation, reset, commit, push).
- **With a workspace version** (`--workspace-version` or `$BLIZZARD_MOCK_WORKSPACE_VERSION`): the same, for the Rust
  CLI. Nothing is cloned: `workspace/` gets the generated `.winter/config.toml` and a `.winterrc` pinning that version,
  then `winter workspace setup` runs from the `winter` launcher on `PATH`. Install the version first
  (`winter install workspace <version>`): the launcher downloads one it does not hold. It cannot be combined with a
  winter source; a flag for one beats the environment variable for the other.
- Lives under a **per-env scratch path** keyed off the feature env (`WINTER_ENV`), so two envs verifying at once never
  share a fixture.

**One git truth.** The bare origins this mints are the **same repos the mock forge fronts** (`blizzard_mock.forge`) — so
a mock harness's real commit pushes to a `file://` origin, the forge mints a PR against that same repo, and the merge is
a real merge into bare `main`. The origins directory is exposed by `blizzard-mock-fixture path --part origins` for
exactly this wiring.

**No network with a local winter.** With a winter source the framework is cloned (`git clone`) from that **source's
committed master** (a workspace whose `tools/winter-cli/` ships the CLI). With a workspace version already installed the
launcher runs its cached copy; one it does not hold it downloads. `blizzard-mock-fixture` uses only the one it is given:
a cwd inside a winter workspace does not make a fixture winter-bound. `blizzard-mock-data reset --env` takes neither as
an option; it passes the CLI that the environment's development workspace runs on.

## Scratch-path convention & layout

```
<scratch_root>/<env>/            root — the whole disposable fixture
├── origins/<repo>.git           bare git origins (the mock forge's git truth)
├── workspace/                   empty in a winter-free fixture; otherwise the REAL winter workspace root
│   ├── .winter/config.toml      (both winter modes) declares the origins as file:// project repos
│   ├── .winterrc                (workspace version) pins the Rust CLI version
│   └── tools/winter-cli/        (winter source) the winter framework (from the local source)
└── fixture.json                 provenance manifest (env, origins, repos, winter source or null, version or null)
```

Both winter modes give `workspace/` its own `.winter/config.toml` and run the CLI from inside it — from
`tools/winter-cli/` with a winter source, from the root with a workspace version — so winter's cwd-walk-up root
resolution lands on the **fixture**, never the outer workspace the mock itself runs in: the isolation the
runner-under-test needs.

Resolution precedence:

| Input             | Flag                  | Env                                | Default                           |
| ----------------- | --------------------- | ---------------------------------- | --------------------------------- |
| env               | `--env`               | `$WINTER_ENV`                      | *(required)*                      |
| scratch root      | `--scratch-root`      | `$BLIZZARD_MOCK_SCRATCH_ROOT`      | `<tmpdir>/blizzard-mock/fixtures` |
| winter source     | `--winter-source`     | `$BLIZZARD_MOCK_WINTER_SOURCE`     | *(none — winter-free fixture)*    |
| workspace version | `--workspace-version` | `$BLIZZARD_MOCK_WORKSPACE_VERSION` | *(none)*                          |

The two toy project repos minted into every fixture are defined in `seed.py` (`toy-api`, `toy-web`).

## Binary & verbs

`blizzard-mock-fixture` → `blizzard_mock.fixture_workspace.cli:main` (a click group).

| Verb                                     | Effect                                                                                                                                                                                                                                |
| ---------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `mint`                                   | Mint a fresh fixture (bare origins + seed history; with a winter source, also a local winter clone + `winter ws init`; with a workspace version, `winter workspace setup`). Refuses if one already exists. Prints the workspace root. |
| `reset`                                  | Re-mint from clean: destroy any existing fixture for the env, then mint.                                                                                                                                                              |
| `destroy`                                | Remove the fixture directory for the env.                                                                                                                                                                                             |
| `path [--part workspace\|origins\|root]` | Print a fixture path — the workspace root (default), the bare-origins dir (for the forge), or the fixture root.                                                                                                                       |

## Architecture

The domain core (`service.py`, `scratch.py`, `config.py`, `seed.py`) imports no `subprocess` / `click`: git and the
winter CLI are inverted behind the `IGit` and `IWinterCli` Protocols (`bzh:dependency-inversion`), implemented under
`internal/` and injected at the CLI composition root (`bzh:dependency-injection`). A winter adapter is constructed only
when a winter source or a workspace version is given. Unit tests substitute a fake winter CLI by type; the component
test injects the real one.

## Coordinates with

- `blizzard_mock.forge` — point the forge at `path --part origins` (shared git truth).
- `blizzard_mock.mock_data` — a named scenario fixture mints workspace git state (here) alongside forge state and store
  rows for one consistent world.
- Owns test file `tests/test_fixture_workspace_smoke.py`.
