# ❄️ winter-fleet-mock

Stand-ins for what [Winter Fleet](https://github.com/c5xlabs/winter-fleet) talks to, which are a GitHub forge, the
coding agents and a sign-in provider, and for its own hub and runner, so each half can be tested without the other. They
let the agents building Winter Fleet put it into any state, including the rare ones that matter most, repeatably, with
no real tokens and no network. Each mock is a real service or command rather than a canned answer, and most have
**levers**, controls that make them misbehave in a named way when a test asks.

## 🚀 Getting started

With [uv](https://docs.astral.sh/uv/) and Git, from a checkout of this repository, make two throwaway repositories and
serve them from the mock GitHub:

```sh
uv sync
export BLIZZARD_MOCK_SCRATCH_ROOT="$(mktemp -d)"
uv run blizzard-mock-fixture mint --env demo
uv run blizzard-mock-forge --port 18080 \
  --repos-dir "$(uv run blizzard-mock-fixture path --env demo --part origins)"
```

In a second shell, open an issue on it, then pull a lever and see GitHub's rate limit arrive on demand:

```sh
curl --json '{"title": "Try the mock forge"}' http://127.0.0.1:18080/repos/acme/toy-api/issues
curl --json '{}' http://127.0.0.1:18080/_levers/rate_limited
curl -i http://127.0.0.1:18080/repos/acme/toy-api/issues             # 403, API rate limit exceeded
curl -X DELETE http://127.0.0.1:18080/_levers/rate_limited
```

`curl http://127.0.0.1:18080/_levers` lists every lever the forge has.

## 🎭 The mocks

| Package                                                  | Commands                                                             | Stands in for                                                                                                               |
| -------------------------------------------------------- | -------------------------------------------------------------------- | --------------------------------------------------------------------------------------------------------------------------- |
| [`forge`](src/blizzard_mock/forge/README.md)             | `blizzard-mock-forge`                                                | GitHub: issues, pull requests, checks and merges, over real Git repositories on disk                                        |
| [`harness`](src/blizzard_mock/harness/README.md)         | `mock-claude-code`, `mock-codex`, `mock-opencode`, `mock-opencode-2` | The coding agents. The prompt is the program: the mock runs the Python in it, so a test scripts exactly what the agent does |
| [`mock_hub`](src/blizzard_mock/mock_hub/README.md)       | `blizzard-mock-hub`                                                  | The hub, as a runner sees it                                                                                                |
| [`mock_runner`](src/blizzard_mock/mock_runner/README.md) | `blizzard-mock-runner`                                               | A runner, as the hub sees it: it registers, claims work and completes it                                                    |
| [`idp`](src/blizzard_mock/idp/README.md)                 | `blizzard-mock-idp`                                                  | A sign-in provider, OpenID Connect or GitHub-style, with no login page to click through                                     |

Two more commands set up what the mocks work on:

| Package                                                              | Command                 | What it makes                                                                                              |
| -------------------------------------------------------------------- | ----------------------- | ---------------------------------------------------------------------------------------------------------- |
| [`fixture_workspace`](src/blizzard_mock/fixture_workspace/README.md) | `blizzard-mock-fixture` | Throwaway Git repositories, and on request a real Winter workspace around them                             |
| [`mock_data`](src/blizzard_mock/mock_data/README.md)                 | `blizzard-mock-data`    | A development environment filled with example data: chunks in every state, runners, questions and findings |

The mock coding agents run whatever code their prompt holds, so they start only where a test has both marked the folder
and set an environment variable; the [harness README](src/blizzard_mock/harness/README.md) explains the guard.

## 🌱 Example data

In a Winter Fleet development workspace, with an environment's hub, forge and runner running, this resets the
environment and fills it with the starter world:

```sh
uv run blizzard-mock-data starter --env <name>
```

The [fixture guide](fixtures/guide.md) describes that world, and how to write and apply fixtures of your own with
`fixture check` and `fixture apply`. The [JSON Schema](fixtures/schema.json) for them is also available offline through
`uv run blizzard-mock-data fixture schema`.

## Contributing

winter-fleet-mock is built by its maintainers and the agents they run. Ideas and suggestions are very welcome.
[CONTRIBUTING.md](./CONTRIBUTING.md) says how a change lands here.

## License

Source-available under the Functional Source License 1.1 (FSL-1.1-ALv2). Each version converts to Apache License 2.0 two
years after it is made available. See [LICENSE](./LICENSE).
