# Contributing to `untried`

Thanks for your interest in contributing to `untried`. Bug reports, documentation fixes,
tests and code are all welcome, and you don't need to know the whole codebase to help.

## Ways to contribute

- **Report a bug or suggest a feature** by opening an
  [issue](https://github.com/Ojasvi-Poonia/untried/issues/new/choose). The templates ask for
  what's needed to reproduce a problem.
- **Pick up an existing issue.** Ones labelled `good first issue` are a gentle start, and
  `help wanted` marks larger pieces of work.
- **Improve the docs or examples.** Small fixes like typos and unclear wording are welcome
  as direct pull requests.

For a new feature or a larger change, please open an issue first so we can agree on the
approach before you spend time on it.

## Development setup

Requires Python 3.11+ and [`uv`](https://docs.astral.sh/uv/).

```bash
git clone https://github.com/Ojasvi-Poonia/untried.git
cd untried
uv sync
```

Run the full check suite locally before opening a pull request:

```bash
uv run ruff check src tests examples scripts
uv run ruff format --check src tests examples scripts
uv run mypy --strict src tests
uv run pytest
```

## Project layout

```text
src/untried/
  models.py        Immutable dataclasses and JSON schema serialization
  config.py        .untried.toml and [tool.untried] loader
  safety.py        Sensitive name/value classifier and redaction
  _runtime.py      In-process os.environ, os.getenv, and pydantic-settings hooks
  plugin.py        Pytest plugin for phase tracking, node ID normalization, and failure classification
  _pytest_exec.py  Subprocess wrapper installing hooks before pytest collects modules
  watch.py         Step 1 (Watch) runner and static module-to-test importer graph
  compare.py       Step 2 (Compare) AST domain analyzer
  network.py       Python-level IPv4/IPv6 socket guard
  runner.py        Step 3 (Try) planner, baseline flakiness check, and isolated subprocess runner
  report.py        Terminal text / JSON formatters and CI exit codes
  cli.py           Command-line interface (untried run, untried report)
examples/sample_app/  Planted sample project verified by tests/test_sample_app.py
scripts/eval_oss.py   Reproducible evaluation against 5 pinned open-source Python projects
```

## Making a change

- Write a failing test first for any behavior change or bug fix.
- Keep runtime dependencies minimal (`pytest` only unless there is a strong reason discussed in an issue first).
- Keep all code strictly typed (`mypy --strict src tests`) and formatted with `ruff`.
- Never log or write raw sensitive environment variable values to disk; pass values through `untried.safety.sanitize_value` in memory first.
- Never commit secrets, credentials or personal data, including in test fixtures.

## Opening a pull request

1. Fork the repository and create a branch from `main`.
2. Keep the pull request focused on one change, and link the issue it addresses.
3. Run the checks above and make sure they pass.
4. Fill in the pull request template: what changed, why, and how you tested it.

Reviews are about the code, and questions are welcome at any point. If a review asks for
changes, push them to the same branch.

## Finding something to work on

Check the [issue tracker](https://github.com/Ojasvi-Poonia/untried/issues) for issues labeled `good first issue` or `help wanted`, or read [docs/findings.md](docs/findings.md) for concrete gaps uncovered during real-world testing.

## Reporting a security issue

Please don't open a public issue for a vulnerability. Report it privately as described in
[SECURITY.md](SECURITY.md).

## Conduct

Be respectful and constructive in issues, pull requests and reviews. Harassment or
personal attacks aren't tolerated.

## License

By contributing, you agree that your contributions are licensed under the
[Apache License 2.0](LICENSE).
