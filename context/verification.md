# Running the checks

How to run this repository's checks, and what they need. The methods a change passes, with their ids and when each is
owed, are in `blizzard-context:/verification/blizzard.md`; the command methods here are detailed in
`blizzard-context:/verification/blizzard/commands/mock.md`.

| Check                        | Command                        | mise task          |
| ---------------------------- | ------------------------------ | ------------------ |
| Lint                         | `uv run ruff check .`          | `lint`             |
| Format                       | `uv run ruff format --check .` |                    |
| Types                        | `uv run pyright`               | `typecheck`        |
| Tests                        | `uv run pytest`                | `test`             |
| Process-reference prose lint | `vale --output=line .`         | `process-ref-lint` |

Run `uv sync` (`mise run install`) first. `mise run format` applies the formatting. `mise run gate`
(`./scripts/ci-gate.sh`) runs them all, leaving out the tests that need a Winter Fleet checkout.
`mise run check:build` (`./scripts/check-build.sh`) runs all but the tests, and prints the command that fixes each
failure.

The toolchain is uv, ruff, pyright and pytest, per `blizzard-context:/standards/python.md` (`bzh:python-toolchain`).
Pyright runs strict over every Python file in the repo, and `# type: ignore` is rejected (`bzh:strict-types`).

## Tests

`uv run pytest` needs a sibling `blizzard` checkout: the wire-parity guard (`tests/test_wire_parity.py`) compares the
hub mirrors against that repo's committed OpenAPI and fact-kind constants; `tests/test_real_runner_against_mock_hub.py`
runs the real runner against the mock hub. Both **fail** rather than skip when they cannot resolve the checkout — parity
never checked is not a green. A winter feature environment supplies the sibling by construction; elsewhere, point
`$BLIZZARD_SOURCE` and `$BLIZZARD_RUNNER_BIN` at the checkout and its runner binary.

It also needs a workspace that vendors the Python CLI: the `needs_blizzard` tests that start services **fail** without
one. [Acceptance proof](#acceptance-proof) says which workspace they use and how to name another.

## Process-reference prose lint

`vale --output=line .` (`styles/Blizzard/ProcessReference.yml` against `.vale.ini`'s `[*.md]` and
`[{src,tests}/**/*.py]` sections) fails on a repo or hub tracker number, an issue or PR number, a review-finding id, a
bare decision or finding id, a phase, or a lettered-change token in a comment, docstring, or `.md` file — state the fact
the token stood for, or delete it. The rule is `blizzard-context:/standards/comments.md` (`bzh:comment-locality`).

## Acceptance proof

`tests/test_acceptance_loop_e2e.py` (pytest marker `e2e`) is the fleet's standing end-to-end proof: a scripted prompt,
run through the mock harness in a fixture-workspace environment, lands a commit that the mock forge merges to bare
`main` — **with no blizzard code involved at all**. It wires every component over its real seam: the forge over HTTP,
the harness over its façade CLI, git over real `file://` pushes and merges.

```shell
uv run pytest -m e2e
```

It skips unless `$BLIZZARD_MOCK_WINTER_SOURCE` names a local workspace that vendors the Python CLI. The `needs_blizzard`
tests that start services need the same source, with the `winter-service-process-compose` extension installed, and
default to the workspace this checkout sits in. In a workspace on the Winter Workspace CLI, name one laid out as the
`parity` job of `.github/workflows/gate.yml` does.

## CI

A PR gate (`.github/workflows/pr.yml`, on pull requests into `master` and `release/**`) and a push-to-master gate
(`.github/workflows/push.yml`) both run the reusable `gate.yml`: `quality` (`ruff format --check`, lint, typecheck),
`test` (`mise run test -- -m "not needs_blizzard"`), `process-ref-lint`, and a separate `parity` job
(`mise run test -- -m needs_blizzard`). Parity checks out blizzard at a resolved commit: a same-named `v*` tag, the PR
head's matching branch if it exists, otherwise the target line (`master` or `release/X.Y`), and `master` on a master
push. The resolver logs the selected ref and commit. `.github/workflows/nightly.yml` calls the same gate on a schedule
with an explicit blizzard `master` ref. The check names are `gate / ruff + pyright`,
`gate / pytest (sans needs_blizzard)`, `gate / process-reference lint`, and `gate / wire parity (needs_blizzard)`, and
all four are required on `master`. A pull request into `master` from a `hotfix/` branch of this repository is the
operator's lint-only lane: the gate's `lint-only` input skips `test` and `parity`, which still report their check names,
skipped.
