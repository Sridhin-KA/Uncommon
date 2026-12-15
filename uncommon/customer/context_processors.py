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
import json
import os
from django.conf import settings
from .legal_content import LEGAL_PAGES_CONTENT


SHARED_STORE_MENU_VIEWS = {
    "bag_view",
    "checkout",
    "my_orders",
    "order_detail",
    "order_success",
    "wishlist_view",
    "customer_profile",
    "edit_customer_profile",
    "about_page",
    "contact_page",
    "privacy_policy",
    "terms_page",
    "refund_policy",
    "shipping_policy",
    "faq_page",
}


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
    raw_socials = {
        "instagram": getattr(settings, "SOCIAL_INSTAGRAM_URL", "").strip(),
        "linkedin": getattr(settings, "SOCIAL_LINKEDIN_URL", "").strip(),
        "x": getattr(settings, "SOCIAL_X_URL", "").strip(),
    }
    active_socials = {name: url for name, url in raw_socials.items() if url}
    social_same_as = list(active_socials.values())
    context = {
        "site_url": settings.SITE_URL.rstrip("/"),
        "legal_pages": LEGAL_PAGES_CONTENT,
        "active_socials": active_socials,
        "social_same_as": social_same_as,
        "social_same_as_json": json.dumps(social_same_as),
    }
    resolver_match = getattr(request, "resolver_match", None)
    if not resolver_match or resolver_match.url_name not in SHARED_STORE_MENU_VIEWS:
        return context

    from django.db.models import Count, Q
    from admin_panel.models import Product

    products = (
        Product.objects
        .filter(stock__gt=0, is_archived=False)
        .exclude(category__category_name__iexact="Purchase Entries")
    )
    context.update(products.aggregate(
        him_count=Count("pk", filter=Q(category__section="HIM")),
        her_count=Count("pk", filter=Q(category__section="HER")),
        rare_count=Count("pk", filter=Q(is_rare=True) | Q(is_limited=True)),
    ))
    return context
