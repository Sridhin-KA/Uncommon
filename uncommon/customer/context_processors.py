"""
Marketing, Ads & Social Media context processor for UNCOMMEN.

Add 'customer.context_processors.marketing_context' to TEMPLATES[0]['OPTIONS']['context_processors']
in uncommon/settings.py.

When you create your live accounts, set any of these in settings.py or your .env file:
    GA4_MEASUREMENT_ID        = "G-XXXXXXXXXX"
    GOOGLE_ADS_ID             = "AW-XXXXXXXXXX"
    GOOGLE_ADS_PURCHASE_LABEL = "AbCdEfGhIjKlMnOpQrS"
    META_PIXEL_ID             = "123456789012345"
    INSTAGRAM_URL             = "https://www.instagram.com/yourhandle/"
    X_URL                     = "https://x.com/yourhandle"
    X_HANDLE                  = "@yourhandle"

Any value left blank is omitted cleanly from HTML, JSON-LD, and scripts.
"""
import os
from django.conf import settings


def _get(name: str) -> str:
    val = getattr(settings, name, None)
    if val is None or val == "":
        val = os.environ.get(name, "")
    return str(val).strip()


def marketing_context(request):
    return {
        "marketing": {
            "GA4_MEASUREMENT_ID": _get("GA4_MEASUREMENT_ID"),
            "GOOGLE_ADS_ID": _get("GOOGLE_ADS_ID"),
            "GOOGLE_ADS_PURCHASE_LABEL": _get("GOOGLE_ADS_PURCHASE_LABEL"),
            "META_PIXEL_ID": _get("META_PIXEL_ID"),
            "INSTAGRAM_URL": _get("INSTAGRAM_URL"),
            "X_URL": _get("X_URL"),
            "X_HANDLE": _get("X_HANDLE"),
        }
    }


def site_url_context(request):
    return {"site_url": settings.SITE_URL.rstrip("/")}
