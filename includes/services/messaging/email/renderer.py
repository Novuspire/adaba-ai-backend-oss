from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Optional
from jinja2 import ChoiceLoader, Environment, FileSystemLoader, select_autoescape

from includes.services.messaging.email.styles import EmailTheme, email_theme

BASE_TEMPLATES_DIR = Path(__file__).parent / "templates"
PROJECT_ROOT = Path(__file__).resolve().parents[4]


def create_email_environment(
    custom_template_dir: Optional[Path | str] = None,
) -> Environment:
    """Creates a Jinja2 Environment with loaders for both custom feature templates and shared base templates."""
    loaders = []

    if custom_template_dir is not None:
        custom_path = Path(custom_template_dir)
        if not custom_path.is_absolute():
            custom_path = PROJECT_ROOT / custom_path
        if custom_path.exists():
            loaders.append(FileSystemLoader(str(custom_path), encoding="utf-8"))

    if BASE_TEMPLATES_DIR.exists():
        loaders.append(FileSystemLoader(str(BASE_TEMPLATES_DIR), encoding="utf-8"))
    loaders.append(FileSystemLoader(str(PROJECT_ROOT), encoding="utf-8"))

    return Environment(
        loader=ChoiceLoader(loaders),
        autoescape=select_autoescape(["html", "xml"]),
        trim_blocks=True,
        lstrip_blocks=True,
    )


def render_email(
    template_name: str,
    context: dict[str, Any],
    *,
    template_dir: Optional[Path | str] = None,
    theme: Optional[EmailTheme] = None,
) -> str:
    """Renders an HTML email template with global branding theme and context.

    Args:
        template_name: Name of the template file (e.g., 'password_reset.html').
        context: Variables to pass to the template.
        template_dir: Optional path to the feature module's template directory (e.g., 'users/templates').
        theme: Optional custom EmailTheme (defaults to centralized brand theme).

    Returns:
        Rendered HTML string.
    """
    env = create_email_environment(template_dir)
    template = env.get_template(template_name)

    full_context = {
        "theme": theme or email_theme,
        "current_year": datetime.now(timezone.utc).year,
        **context,
    }

    return template.render(full_context)
