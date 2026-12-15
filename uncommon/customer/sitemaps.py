from copy import copy
from urllib.parse import urlsplit

from django.conf import settings
from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from admin_panel.models import Product


class CanonicalHostSitemap(Sitemap):
    """Keep sitemap URLs on the storefront's canonical non-www host."""

    def get_urls(self, page=1, site=None, protocol=None):
        canonical_site = copy(site) if site is not None else None
        if canonical_site is not None:
            canonical_site.domain = urlsplit(settings.SITE_URL).netloc
        return super().get_urls(page=page, site=canonical_site, protocol=protocol)


class StaticViewSitemap(CanonicalHostSitemap):
    protocol = "https"
    changefreq = "weekly"
    priority = 1.0

    def items(self):
        return [
            "customer_home",
            "about_page",
            "contact_page",
            "privacy_policy",
            "terms_page",
            "refund_policy",
            "shipping_policy",
        ]

    def location(self, item):
        return reverse(item)


class SectionSitemap(CanonicalHostSitemap):
    protocol = "https"
    changefreq = "weekly"
    priority = 0.9

    def items(self):
        active_products = (
            Product.objects
            .filter(stock__gt=0, is_archived=False)
            .exclude(category__category_name__iexact="Purchase Entries")
        )
        available_sections = set(
            active_products
            .values_list("category__section", flat=True)
        )
        sections = [section for section in ("HIM", "HER") if section in available_sections]
        if active_products.filter(is_rare=True).exists() or active_products.filter(is_limited=True).exists():
            sections.append("RARE")
        return sections

    def location(self, section):
        return reverse("section_products", args=[section])


class ProductSitemap(CanonicalHostSitemap):
    protocol = "https"
    changefreq = "weekly"
    priority = 0.8

    def items(self):
        return (
            Product.objects
            .filter(is_archived=False, stock__gt=0)
            .exclude(category__category_name__iexact="Purchase Entries")
            .order_by("-created_at")
        )

    def location(self, obj):
        return obj.get_absolute_url()

    def lastmod(self, obj):
        return obj.created_at
