# Contributing

Contributions are welcome when they preserve the project's evidence boundary.

1. Archive exact response bytes before transformation.
2. Record retrieval and source-availability clocks separately.
3. Make verification rebuild derived artifacts without network access.
4. Add a capability as `observed` only when the archived source proves it.
5. Never commit downloaded market data, credentials, or personal SEC contact values.

Run `ruff format .`, `ruff check .`, `mypy src/verifiable_equity_data`, and `pytest` before opening
a pull request.
