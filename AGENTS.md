# Coding Agent Context

This project uses `uv` for dependency management and enforces strict linting, formatting, and type-checking standards. All Coding Agents MUST follow these instructions after generating or modifying code to ensure compatibility with the project's CI/CD pipelines.

## Post-Generation Checklist

From the repository root (where this `AGENTS.md` file lives), run the following commands inside the `v3/` directory:

1.  **Code Formatting**: Format the code using `ruff`.
    ```bash
    uv run ruff format .
    ```

2.  **Linting**: Run `ruff` check to identify and fix potential issues.
    ```bash
    uv run ruff check --fix .
    ```

3.  **Type Checking**: Verify type safety with `mypy`.
    ```bash
    uv run mypy --ignore-missing-imports .
    ```

4.  **Regression Tests**: Run the test suite.
    ```bash
    uv run python -m unittest discover -s tests -p 'test_*.py'
    ```

5.  **EZT Template Linting**: Validate templates under `v3/server/templates` from the repository root.
    ```bash
    uvx ezt-lint==0.1.0 check v3/server/templates --base-format html --follow-includes --strict
    ```

## Development Standards

- **Language**: All code, documentation, and comments MUST be written in **English**.
- **Dependencies**: Use `uv` for all dependency management tasks (e.g., `uv sync`, `uv run`).
- **CI Alignment**: These steps align with `.github/workflows/ci.yml`.

Ensure all checks pass before considering a task complete.
