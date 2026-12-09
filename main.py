from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from fastapi import FastAPI
from fastapi.openapi.utils import get_openapi

from library.router import router as library_router
from library.catalog import router as reference_router
from workspace.router import router as workspace_router
from feedback.router import router as feedback_router
from feedback.middleware import FeedbackBodyLimitMiddleware
from cases.routers import cases_router
from configs.app import app_settings
from includes.utils.database import db_adapter
from messaging.routers import messaging_router
from rag.router import router as rag_router
from system.routers import system_router
from users.routers import users_router


@asynccontextmanager
async def lifespan(app: FastAPI) -> AsyncGenerator[None, None]:
    # Application startup
    yield
    await db_adapter.close()


app = FastAPI(
    title=app_settings.name,
    version=app_settings.version,
    description=(
        f"{app_settings.description}\n\n"
        "**Report flow:** an authenticated survivor records consent, saves a text-first draft "
        "with optional evidence, and submits it. Organization staff can then read the incoming "
        "queue and report detail, assign an eligible lawyer, and inspect an internal assessment. "
        "Assessment is an opt-in pilot; it is not an automatic legal decision. Uploaded evidence "
        "file contents are not analyzed by the current assessment worker.\n\n"
        "**Authentication:** call `POST /auth/signin` with JSON, copy its `access_token`, "
        "then use the Swagger **Authorize** button to supply that bearer token. Public signup "
        "creates a survivor account. Organization staff can email role-bound invitations with `POST /staff/invitations`; recipients use the single-use invitation acceptance endpoints to create or activate their staff/lawyer access. Operator provisioning remains available for bootstrap."
    ),
    lifespan=lifespan,
)


def documented_openapi():
    """Show the existing JWT dependency as bearer auth in Swagger's Authorize dialog."""
    if app.openapi_schema is None:
        schema = get_openapi(title=app.title, version=app.version,
            description=app.description, routes=app.routes)
        # Runtime validation still uses the existing OAuth2PasswordBearer dependency.
        # /auth/signin accepts JSON, not the OAuth password-grant form Swagger expects.
        schemes = schema.get("components", {}).get("securitySchemes", {})
        if "OAuth2PasswordBearer" in schemes:
            schemes["OAuth2PasswordBearer"] = {
                "type": "http", "scheme": "bearer", "bearerFormat": "JWT",
                "description": "Paste the access_token returned by POST /auth/signin.",
            }
        app.openapi_schema = schema
    return app.openapi_schema


app.openapi = documented_openapi

app.add_middleware(FeedbackBodyLimitMiddleware)
app.include_router(library_router)
app.include_router(reference_router)
app.include_router(feedback_router)
app.include_router(workspace_router)
app.include_router(users_router)
app.include_router(cases_router)
app.include_router(system_router)
app.include_router(messaging_router)
app.include_router(rag_router)





@app.get("/health", tags=["Health"])
async def health_check() -> dict[str, str]:
    return {"status": "ok"}

from resources.router import router as resources_router
app.include_router(resources_router)
from resources.middleware import ResourceBodyLimitMiddleware
app.add_middleware(ResourceBodyLimitMiddleware)
