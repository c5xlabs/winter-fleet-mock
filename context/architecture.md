# Architecture

Everything Winter Fleet integrates with is a pluggable seam
(`blizzard-context:/architecture/system-shape/pluggable-seams.md`, `bzh:pluggable-seams`), and every seam gets a
controllable mock here. The mocks exist so that an agent building Winter Fleet can construct any state
**deterministically, cheaply, with no real tokens and no network**.

A mock is never a stub that returns a canned value. It is a real service over a real wire, with explicit **levers** that
steer it into a named misbehaviour on demand.

## Components

Each package is owned by one component (screaming architecture, `bzh:screaming-architecture`) and states its own
contract in an in-package `README.md`.

| Package                                                                 | Binary                                                               | What it is                                                                                                                                                                                  |
| ----------------------------------------------------------------------- | -------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| [`forge`](../src/blizzard_mock/forge/README.md)                         | `blizzard-mock-forge`                                                | Mock GitHub forge — the work-source and delivery seams over one vendor surface, backed by bare git repos.                                                                                   |
| [`harness`](../src/blizzard_mock/harness/README.md)                     | `mock-claude-code`, `mock-codex`, `mock-opencode`, `mock-opencode-2` | Mock coding-harness engine — *the prompt is the program*: one shared `exec()` engine behind the per-harness CLI and wire facades the real adapters are tested against.                      |
| [`fixture_workspace`](../src/blizzard_mock/fixture_workspace/README.md) | `blizzard-mock-fixture`                                              | Fixture-workspace scaffold — mints bare `file://` origins (winter-free by default; a real winter workspace on request) for the runner-under-test to drive.                                  |
| [`mock_hub`](../src/blizzard_mock/mock_hub/README.md)                   | `blizzard-mock-hub`                                                  | The subset of the hub API a runner consumes, stateful, mirrored **without importing `blizzard`** — so the real runner can be built and service-tested against it.                           |
| [`mock_runner`](../src/blizzard_mock/mock_runner/README.md)             | `blizzard-mock-runner`                                               | The counterpart for the hub. The real runner is outbound-only, so this one is a *driver*, not a server: it performs register → peek → claim → complete, and its levers distort those calls. |
| [`idp`](../src/blizzard_mock/idp/README.md)                             | `blizzard-mock-idp`                                                  | Stub OAuth identity provider — generic OIDC and GitHub-style OAuth2 at one origin, with no login UI to drive.                                                                               |
| [`mock_data`](../src/blizzard_mock/mock_data/README.md)                 | `blizzard-mock-data`                                                 | Mock-data CLI — rebuilds a feature env as the starter world (`starter`), applies fixture files, and creates and resets store state.                                                         |

Two primitives are shared rather than owned: `levers.py`, the explicit control that steers a mock into a named edge
state and may self-expire after a set number of affected requests, and `clock.py`, the injected clock
(`bzh:injected-clock`) that lets a test pin an instant and assert exact timestamps.
