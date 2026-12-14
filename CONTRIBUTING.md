# Contributing

Thanks for helping improve this kit. Issues and pull requests are welcome.

## Maintainers

The maintainers are listed in [`.github/CODEOWNERS`](.github/CODEOWNERS). Every pull request needs a
review from one of them before it can merge into `main`.

## Proposing a change

1. Open an issue first for anything larger than a small fix, so we can agree on the approach.
2. Fork the repository (or branch, if you have write access) and keep each pull request to one topic.
3. Run the tests for the patterns you touched (see below) and say in the pull request what you ran.
4. Update the pattern's README when behaviour, configuration or limits change.

## Running the tests

```bash
python -m venv .venv && .venv/bin/pip install databricks-sdk pyyaml pytest fastapi httpx
(cd patterns/01-tiered-elevation && TIERS_CONFIG=config/tiers.example.yaml ../../.venv/bin/python -m pytest -q tests)
(cd patterns/02-project-services/checks && ../../../.venv/bin/python -m pytest -q)
(cd patterns/02-project-services/terraform/modules/project-budget && terraform init -backend=false && terraform test)
```

The tests run offline. Nothing in them needs a Databricks workspace or account.

## What not to commit

This is a public repository, so treat everything you push (including history, issues and pull
requests) as public:

- No credentials, tokens or secrets. Secret scanning with push protection is on for this repository.
- No customer names, customer data, or real workspace, account or resource IDs. Use neutral
  examples, such as project `0421` and users Alice and Bob.
- No links to internal systems.

## Reporting security issues

Don't open a public issue for a vulnerability. Follow [SECURITY.md](SECURITY.md) instead.

## License

By contributing, you agree that your contributions are licensed under the [LICENSE](LICENSE.md) of
this repository.
