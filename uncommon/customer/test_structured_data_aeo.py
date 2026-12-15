import json
import re
from html import unescape
from urllib.robotparser import RobotFileParser

from django.test import TestCase
from django.urls import reverse

from admin_panel.models import Category, Product
from .faq_content import FAQS
from .legal_content import LEGAL_PAGES_CONTENT
from .sitemaps import SectionSitemap


class StructuredDataAEOTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.category = Category.objects.create(
            section="HIM",
            category_name="QA Collection",
            description="A collection for structured data verification.",
        )
        cls.product = Product.objects.create(
            category=cls.category,
            product_name='The "Quoted" Keeper',
            description='A real test product with a "quoted" detail.',
            price="1250.00",
            stock=3,
        )

    def json_ld_graph(self, path):
        response = self.client.get(path)
        self.assertEqual(response.status_code, 200, path)
        html = response.content.decode()
        blocks = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        self.assertTrue(blocks, f"No JSON-LD blocks on {path}")
        parsed = [json.loads(block) for block in blocks]
        return html, [node for document in parsed for node in document.get("@graph", [document])]

    def test_json_ld_parses_on_home_collection_product_and_faq(self):
        routes = (
            reverse("customer_home"),
            reverse("section_products", args=["HIM"]),
            reverse("section_products", args=["HER"]),
            reverse("section_products", args=["RARE"]),
            self.product.get_absolute_url(),
            reverse("about_page"),
            reverse("contact_page"),
            reverse("privacy_policy"),
            reverse("terms_page"),
            reverse("refund_policy"),
            reverse("shipping_policy"),
            reverse("faq_page"),
        )
        for path in routes:
            with self.subTest(path=path):
                self.json_ld_graph(path)

    def test_policy_schema_descriptions_match_visible_leads(self):
        routes = {
            "about": "about_page",
            "contact": "contact_page",
            "privacy-policy": "privacy_policy",
            "terms": "terms_page",
            "refund-policy": "refund_policy",
            "shipping-policy": "shipping_policy",
        }
        for slug, route_name in routes.items():
            with self.subTest(slug=slug):
                html, nodes = self.json_ld_graph(reverse(route_name))
                webpage = next(node for node in nodes if node.get("@type") == "WebPage")
                page_content = LEGAL_PAGES_CONTENT[slug]
                visible_lead = page_content.get("lead") or page_content["sections"][0]["paragraphs"][0]
                self.assertEqual(webpage["description"], visible_lead)
                self.assertIn(visible_lead, unescape(html))

    def test_product_schema_matches_visible_facts_and_handles_quotes(self):
        html, nodes = self.json_ld_graph(self.product.get_absolute_url())
        self.assertIn('<meta name="robots" content="index,follow">', html)
        product_node = next(node for node in nodes if node.get("@type") == "Product")
        self.assertEqual(product_node["name"], self.product.product_name)
        self.assertIn(self.product.product_name, unescape(html).replace(r"\u0022", '"'))
        self.assertEqual(product_node["offers"]["price"], 1250.0)
        self.assertEqual(
            product_node["offers"]["hasMerchantReturnPolicy"]["description"],
            "Contact us within 2 business days of receiving your package to request a return or report damage.",
        )
        self.assertNotIn("merchantReturnDays", product_node["offers"]["hasMerchantReturnPolicy"])
        self.assertEqual(
            product_node["offers"]["shippingDetails"]["deliveryTime"]["handlingTime"]["unitText"],
            "business days",
        )
        self.assertEqual(
            product_node["offers"]["shippingDetails"]["deliveryTime"]["transitTime"]["unitText"],
            "business days",
        )
        self.assertEqual(
            product_node["offers"]["availability"],
            "https://schema.org/InStock",
        )

    def test_empty_product_copy_does_not_emit_boilerplate(self):
        self.product.description = ""
        self.product.overview = ""
        self.product.save(update_fields=["description", "overview"])
        html, nodes = self.json_ld_graph(self.product.get_absolute_url())
        product_node = next(node for node in nodes if node.get("@type") == "Product")
        self.assertNotIn("description", product_node)
        self.assertNotIn("A considered addition to the UNCOMMEN collection.", html)
        self.assertNotIn("Limited-edition design from UNCOMMEN India.", html)

    def test_home_organization_keeps_approved_identity_and_social_links(self):
        html, nodes = self.json_ld_graph(reverse("customer_home"))
        organization = next(node for node in nodes if node.get("@type") == "Organization")
        self.assertEqual(organization["@id"], "https://uncommen.in/#organization")
        self.assertEqual(organization["name"], "UNCOMMEN")
        self.assertEqual(organization["legalName"], "Arzen Energy")
        self.assertEqual(organization["url"], "https://uncommen.in/")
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
        visible_links = set(re.findall(r'href="([^"]+)"', html))
        self.assertTrue(set(organization.get("sameAs", [])).issubset(visible_links))

    def test_collection_description_is_existing_visible_copy(self):
        html, nodes = self.json_ld_graph(reverse("section_products", args=["HIM"]))
        collection = next(node for node in nodes if node.get("@type") == "CollectionPage")
        self.assertEqual(
            collection["description"],
            "Curated for the modern gentleman — where quiet heritage luxury meets everyday distinction.",
        )
        self.assertIn(collection["description"], unescape(html))

    def test_empty_collections_are_noindex_and_excluded_from_sitemap(self):
        Product.objects.all().delete()
        for section in ("HIM", "HER", "RARE"):
            with self.subTest(section=section):
                response = self.client.get(reverse("section_products", args=[section]))
                self.assertEqual(response.status_code, 200)
                self.assertContains(response, '<meta name="robots" content="noindex,follow">')
        self.assertEqual(SectionSitemap().items(), [])

    def test_robots_blocks_admin_auth_and_transaction_paths(self):
        response = self.client.get(reverse("robots_txt"))
        self.assertEqual(response.status_code, 200)
        parser = RobotFileParser("https://uncommen.in/robots.txt")
        parser.parse(response.content.decode().splitlines())
        private_paths = (
            "/admin/",
            "/admin_panel/login",
            "/admin_panel/api/admin/verify-finance-totp/",
            "/accounts/login/",
            "/login/",
            "/register/",
            "/bag/",
            "/checkout/",
            "/api/admin/finance/weekly/",
        )
        for agent in ("Googlebot", "OAI-SearchBot", "Claude-SearchBot", "GPTBot"):
            for path in private_paths:
                with self.subTest(agent=agent, path=path):
                    self.assertFalse(parser.can_fetch(agent, f"https://uncommen.in{path}"))

    def test_faq_schema_uses_visible_questions_and_answers(self):
        html, nodes = self.json_ld_graph(reverse("faq_page"))
        faq_node = next(node for node in nodes if node.get("@type") == "FAQPage")
        structured_faqs = [
            (entry["name"], entry["acceptedAnswer"]["text"])
            for entry in faq_node["mainEntity"]
        ]
        self.assertEqual(
            structured_faqs,
            [(entry["question"], entry["answer"]) for entry in FAQS],
        )
        self.assertTrue(all(question in html and answer in html for question, answer in structured_faqs))

    def test_all_page_graphs_reference_one_website_and_breadcrumb(self):
        for path in (
            reverse("customer_home"),
            reverse("section_products", args=["HIM"]),
            self.product.get_absolute_url(),
            reverse("faq_page"),
        ):
            with self.subTest(path=path):
                _, nodes = self.json_ld_graph(path)
                self.assertTrue(any(node.get("@type") == "WebSite" for node in nodes))
                self.assertTrue(any(node.get("@type") == "BreadcrumbList" for node in nodes))
