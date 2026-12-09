# Justice Intake backend

FastAPI backend for survivor reports, evidence, organization intake, lawyer assignment, case messaging and human-reviewed case preparation. Requires Python 3.14 or newer and uv.

## Development

```sh
uv sync --frozen
cp .env.example .env
uv run alembic upgrade head
uv run uvicorn main:app --reload
```

Set `DB_URL` to your own PostgreSQL database before running migrations. To start a local database, run `docker compose up -d db` and use `postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/adaba_ai` in a local-only `.env`. The migration history uses PostgreSQL features. Tests use isolated SQLite databases.

Generate a random signing key with `python -c "import secrets; print(secrets.token_urlsafe(48))"` and set `AUTH_SECRET_KEY` in your local `.env`. Use a stable key from your own secrets store for all instances in a deployment.

Interactive API documentation is available at `/docs`, with the OpenAPI contract at `/openapi.json` and readiness at `/health`. Sign in through `/auth/signin` and supply the returned bearer token through Swagger's Authorize control for protected operations.

## Application structure

- `users`: authentication, invitations, lawyer profiles and role authorization.
- `cases`: reports, consent, evidence, timelines, assignments, reviews and preparation documents.
- `messaging`, `feedback`, `resources`, `library`, `workspace`: bounded application domains with their own routers and schemas.
- `triage`: asynchronous assessment jobs, validation and provider adapters.
- `includes`, `configs`, `system`: shared database/storage utilities, configuration and audit support.
- `migrations`: versioned Alembic schema migrations.
- `tests`: isolated authorization and workflow tests with fictional fixtures.

Routers validate requests and enforce authorization at the backend. Organization and assignment checks remain necessary even when the frontend grants dashboard access. Private files are returned through authenticated, membership-checked endpoints.

AI integrations implement the assessment-engine contract in `triage/engine.py`; deployment configuration selects the provider. Retrieval is constrained by approved sources and confirmed jurisdiction. Summaries and legal suggestions remain drafts for human review. Unknown jurisdiction withholds suggested violations, and uploaded evidence contents are not automatically treated as examined.

## Verification

```sh
uv run python -m unittest discover -s tests
```

Tests run without live model calls. Fictional inputs used by evaluation tools are in `tests/fixtures/triage`. Optional live checks (`python -m scripts.verify_cfa_triage`) and evaluations (`python -m scripts.evaluate_cfa --output /private/path/results.json`) require configured provider access, can consume provider budget, and may write private reference text. Keep their outputs in access-controlled local storage.

## Deployment

The Dockerfile runs migrations and starts the API. Use an environment and database you control. Configure storage and email for your deployment. AI-assisted case preparation and the optional library services use operator-supplied provider credentials and legal materials. Start a separate `python -m triage.worker` worker if you enable AI case preparation.

See [LICENSE](LICENSE) for the software license, [BRANDING.md](BRANDING.md) for the attribution and branding terms, and [the bundled font license](assets/fonts/LICENSE-Noto.txt) for Noto Sans.
