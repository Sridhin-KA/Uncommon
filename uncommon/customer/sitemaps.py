from django.contrib.sitemaps import Sitemap
from django.urls import reverse

from admin_panel.models import Product


class StaticViewSitemap(Sitemap):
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


class SectionSitemap(Sitemap):
    protocol = "https"
    changefreq = "weekly"
    priority = 0.9

    def items(self):
        return ["HIM", "HER", "RARE"]

    def location(self, section):
        return reverse("section_products", args=[section])


class ProductSitemap(Sitemap):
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
        return reverse("product_detail", args=[obj.pk])

    def lastmod(self, obj):
        return obj.created_at
