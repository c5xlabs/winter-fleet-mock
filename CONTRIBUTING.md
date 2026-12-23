# Contributing

## Read first

- [context/architecture.md](./context/architecture.md): adding or changing a mock, or a control the mocks share

## Delivery

- **Landing**: pull request. Every change to `master` arrives through one, a maintainer's included, because Winter
  Fleet's own tests run against this branch.
- **History**: merge commits, on a protected branch that refuses force pushes and deletion. Merging keeps the exact
  commits the checks passed, which Winter Fleet's checks pin. A maintainer's change may be rebased instead.
- **Required checks**: `gate / ruff + pyright`, `gate / pytest (sans needs_blizzard)`, `gate / process-reference lint`
  and `gate / wire parity (needs_blizzard)`, enforced on pull requests. No approval is required: the parity check holds
  the mocks to the application they imitate, which a second reader could not do by eye.

## Commit messages

Conventional Commits with the component as the scope, such as `mock-hub`, `mock-data`, `harness` or `forge`, or `mock`
or `blizzard-mock` for a change across them.

## Checks

A change passes the verification methods in
[winter-fleet-context's matrix](https://github.com/c5xlabs/winter-fleet-context/blob/master/verification/blizzard.md)
before it lands, and [context/verification.md](./context/verification.md) says how to run them. Those methods follow
winter-canon's [verifiability matrix](https://github.com/c5xlabs/winter-canon/blob/master/verifiability-matrix.md)
convention, which governs how a repository declares them.
