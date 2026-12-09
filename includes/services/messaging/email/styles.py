"""Centralized brand styling and theme tokens for email templates."""

from dataclasses import dataclass
from configs.app import app_settings
from configs.email import email_settings


@dataclass(frozen=True)
class EmailTheme:
    """Design tokens matching the application design system."""

    # Brand Colors
    primary_navy: str = "#163A5F"     # Main headings, primary buttons, logo
    primary_navy_dark: str = "#102942"
    accent_gold: str = "#D49A3D"      # "heard." gold, highlights, badges, borders
    accent_gold_light: str = "#FFF8ED"
    soft_blue: str = "#EBF3FA"        # Feather / wave pastel highlights
    soft_blue_border: str = "#D0E2F2"

    # Layout & Surface Colors
    body_bg: str = "#FAF8F3"          # Soft warm cream background
    card_bg: str = "#FFFFFF"          # Clean white container
    border_color: str = "#EDEAE4"     # Card border

    # Typography Colors
    text_primary: str = "#243342"     # Charcoal body text
    text_secondary: str = "#5C6F84"   # Slate supporting text
    text_muted: str = "#8E9FA5"       # Subdued footer text

    # Typography
    font_family: str = (
        "-apple-system, BlinkMacSystemFont, Segoe UI, Roboto, Helvetica, Arial, sans-serif"
    )

    # Dynamic brand details from AppSettings
    brand_name: str = email_settings.brand_name
    brand_tagline: str = app_settings.tagline
    support_email: str = app_settings.support_email


# Global default email theme instance
email_theme = EmailTheme()
