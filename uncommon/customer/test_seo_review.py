import json
import re
from html.parser import HTMLParser

from django.contrib.sites.models import Site
from django.db import connection
from django.test import Client, SimpleTestCase, override_settings
from django.urls import reverse

from admin_panel.models import Category, Product


@override_settings(
    SITE_URL="https://uncommen.in",
    SECURE_PROXY_SSL_HEADER=("HTTP_X_FORWARDED_PROTO", "https"),
    ALLOWED_HOSTS=["*"],
)
class CanonicalAndProductUrlTests(SimpleTestCase):
    databases = {"default"}
    category = None
    products = ()

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.category = Category.objects.create(
            section="HIM", category_name="QA Release Products"
        )
        cls.products = (
            Product.objects.create(
                category=cls.category,
                product_name="The cellar Keeper",
                price="100.00",
                stock=3,
            ),
            Product.objects.create(
                category=cls.category,
                product_name="The cellar Keeper",
                price="100.00",
                stock=3,
            ),
        )
        Site.objects.update_or_create(
            pk=2,
            defaults={"domain": "preview.example", "name": "QA"},
        )

    @classmethod
    def tearDownClass(cls):
        ids = [product.pk for product in cls.products]
        with connection.cursor() as cursor:
            cursor.execute(
                "DELETE FROM admin_panel_product WHERE id IN (%s, %s)", ids
            )
            cursor.execute(
                "DELETE FROM admin_panel_category WHERE id = %s",
                [cls.category.pk],
            )
            cursor.execute("DELETE FROM django_site WHERE id = %s", [2])
        super().tearDownClass()

    def setUp(self):
        self.client = Client()

    def test_www_get_redirects_to_non_www_https(self):
        response = self.client.get(
            "/path/?q=1", secure=True, HTTP_HOST="www.uncommen.in"
        )
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://uncommen.in/path/?q=1")

    def test_http_get_redirects_and_forwarded_https_does_not_loop(self):
        response = self.client.get("/path/", HTTP_HOST="uncommen.in")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], "https://uncommen.in/path/")

        response = self.client.get(
            "/path/", HTTP_HOST="uncommen.in", HTTP_X_FORWARDED_PROTO="https"
        )
        self.assertEqual(response.status_code, 404)

    def test_healthz_returns_200_on_both_public_hosts(self):
        for host in ("uncommen.in", "www.uncommen.in"):
            with self.subTest(host=host):
                response = self.client.get("/healthz/", secure=True, HTTP_HOST=host)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("Location", response)

    def test_localhost_and_loopback_are_not_redirected(self):
        for host in ("localhost", "127.0.0.1"):
            with self.subTest(host=host):
                response = self.client.get("/healthz/", HTTP_HOST=host)
                self.assertEqual(response.status_code, 200)
                self.assertNotIn("Location", response)

    def test_http_posts_to_callback_endpoints_are_not_redirected(self):
        paths = (
            "/payment/webhook/",
            "/delivery/webhook/tracking/",
            "/payment/verify/",
        )
        for path in paths:
            with self.subTest(path=path):
                response = self.client.post(
                    path,
                    data="{}",
                    content_type="application/json",
                    HTTP_HOST="www.uncommen.in",
                )
                self.assertNotEqual(response.status_code, 301)
                self.assertNotIn("Location", response)

    def test_old_product_url_redirects_to_real_product_canonical(self):
        product = self.products[0]
        response = self.client.get(f"/product/{product.pk}/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], product.get_absolute_url())

    def test_wrong_slug_redirects_to_real_product_canonical(self):
        product = self.products[0]
        response = self.client.get(
            f"/product/wrong-slug-{product.pk}/", HTTP_HOST="localhost"
        )
        self.assertEqual(response.status_code, 301)
        self.assertEqual(response["Location"], product.get_absolute_url())

    def test_same_name_products_have_unique_urls_and_render(self):
        first, second = self.products
        self.assertEqual(first.url_slug, second.url_slug)
        self.assertNotEqual(first.get_absolute_url(), second.get_absolute_url())
        response = self.client.get(first.get_absolute_url(), HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, "<h1", html=False)

    def test_product_sitemap_url_matches_canonical_url(self):
        product = self.products[0]
        response = self.client.get("/sitemap.xml", secure=True, HTTP_HOST="uncommen.in")
        self.assertEqual(response.status_code, 200)
        expected = f"https://uncommen.in{product.get_absolute_url()}"
        self.assertContains(response, expected, html=False)
        self.assertEqual(reverse("product_detail", kwargs={
            "product_slug": product.url_slug,
            "product_id": product.pk,
        }), product.get_absolute_url())

    def test_home_organization_and_website_jsonld_parse(self):
        response = self.client.get("/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        scripts = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            response.content.decode(),
            re.S,
        )
        graph = next(json.loads(script) for script in scripts if '"@graph"' in script)
        organization = next(node for node in graph["@graph"] if node["@type"] == "Organization")
        website = next(node for node in graph["@graph"] if node["@type"] == "WebSite")
        self.assertEqual(organization["name"], "UNCOMMEN")
        self.assertEqual(organization["legalName"], "Arzen Energy")
        self.assertEqual(organization["url"], "https://uncommen.in/")
        self.assertEqual(
            organization["logo"]["url"],
            "https://uncommen.in/static/customer/images/uncommon-logo.png",
        )
        self.assertEqual(organization["email"], "Contact@uncommen.in")
        self.assertEqual(organization["telephone"], "+91 7051259897")
        self.assertNotIn("taxID", organization)
        self.assertNotIn("streetAddress", organization["address"])
        self.assertNotIn("postalCode", organization["address"])
        self.assertEqual(website["url"], "https://uncommen.in/")

    def test_contact_organization_jsonld_matches_visible_business_details(self):
        response = self.client.get("/contact/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        page_html = response.content.decode()
        scripts = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            page_html,
            re.S,
        )
        graph = next(json.loads(script) for script in scripts if '"@graph"' in script)
        organization = next(
            node for node in graph["@graph"] if node.get("@type") == "Organization"
        )

        class VisibleTextParser(HTMLParser):
            def __init__(self):
                super().__init__()
                self.hidden_depth = 0
                self.parts = []

            def handle_starttag(self, tag, attrs):
                if tag in {"script", "style"}:
                    self.hidden_depth += 1

            def handle_endtag(self, tag):
                if tag in {"script", "style"} and self.hidden_depth:
                    self.hidden_depth -= 1

            def handle_data(self, data):
                if not self.hidden_depth:
                    self.parts.append(data)

        text_parser = VisibleTextParser()
        text_parser.feed(page_html)
        visible_text = re.sub(r"\s+", " ", " ".join(text_parser.parts))

        self.assertEqual(organization["@id"], "https://uncommen.in/#organization")
        self.assertEqual(organization["name"], "UNCOMMEN")
        self.assertEqual(organization["legalName"], "Arzen Energy")
        self.assertEqual(organization["email"], "Contact@uncommen.in")
        self.assertEqual(organization["telephone"], "+91 7051259897")
        self.assertEqual(
            organization["address"],
            {
                "@type": "PostalAddress",
                "addressLocality": "Bengaluru",
                "addressRegion": "Karnataka",
                "addressCountry": "IN",
            },
        )
        for value in (
            organization["name"],
            organization["legalName"],
            organization["email"],
            organization["telephone"],
            organization["address"]["addressLocality"],
            organization["address"]["addressRegion"],
        ):
            self.assertIn(value, visible_text)
        self.assertIn("Grievance Officer: Astitav Sharma", visible_text)

        home_response = self.client.get("/", HTTP_HOST="localhost")
        home_scripts = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            home_response.content.decode(),
            re.S,
        )
        home_graph = next(
            json.loads(script) for script in home_scripts if '"@graph"' in script
        )
        home_organization = next(
            node for node in home_graph["@graph"] if node.get("@type") == "Organization"
        )
        self.assertNotIn("taxID", home_organization)
        self.assertNotIn("postalCode", home_organization.get("address", {}))
        self.assertNotIn("streetAddress", home_organization.get("address", {}))

    def test_privacy_page_has_dpdp_form_and_handler(self):
        response = self.client.get("/privacy-policy/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'id="dpdp-footer-form"')
        self.assertContains(response, "/api/dpdp/request/")

    def test_footer_policy_links_open_new_tabs_only_in_account_flows(self):
        response = self.client.get("/bag/", HTTP_HOST="localhost")
        self.assertEqual(response.status_code, 200)
        self.assertContains(response, 'href="/shipping-policy/" target="_blank" rel="noopener"')
        home = self.client.get("/", HTTP_HOST="localhost")
        self.assertEqual(home.status_code, 200)
        self.assertNotContains(home, 'href="/shipping-policy/" target="_blank"')
