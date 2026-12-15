import json
import re
from html.parser import HTMLParser
from urllib.robotparser import RobotFileParser

from django.test import TestCase
from django.urls import reverse
from django.contrib.sites.models import Site

from .faq_content import FAQS
from .sitemaps import StaticViewSitemap


class FAQHTMLParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.h1_count = 0
        self.in_legal_card = False
        self.tag_to_capture = None
        self.capture_parts = []
        self.current_question = None
        self.rendered_pairs = []

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "h1":
            self.h1_count += 1
        if tag == "article" and "legal-card" in attributes.get("class", "").split():
            self.in_legal_card = True
        if self.in_legal_card and tag == "h2":
            self.tag_to_capture = "question"
            self.capture_parts = []
        elif self.in_legal_card and tag == "p" and self.current_question is not None:
            self.tag_to_capture = "answer"
            self.capture_parts = []

    def handle_endtag(self, tag):
        if self.in_legal_card and tag == "h2" and self.tag_to_capture == "question":
            self.current_question = "".join(self.capture_parts).strip()
            self.tag_to_capture = None
        elif self.in_legal_card and tag == "p" and self.tag_to_capture == "answer":
            answer = "".join(self.capture_parts).strip()
            self.rendered_pairs.append((self.current_question, answer))
            self.current_question = None
            self.tag_to_capture = None
        elif tag == "article" and self.in_legal_card:
            self.in_legal_card = False

    def handle_data(self, data):
        if self.tag_to_capture:
            self.capture_parts.append(data)


class FAQPageTests(TestCase):
    @classmethod
    def setUpTestData(cls):
        Site.objects.update_or_create(
            pk=2,
            defaults={"domain": "preview.example", "name": "QA"},
        )

    def test_faq_page_content_metadata_and_structured_data(self):
        response = self.client.get(reverse("faq_page"))

        self.assertEqual(response.status_code, 200)
        html = response.content.decode()
        parser = FAQHTMLParser()
        parser.feed(html)

        self.assertEqual(parser.h1_count, 1)
        self.assertEqual(parser.rendered_pairs, [
            (faq["question"], faq["answer"])
            for faq in FAQS
        ])
        self.assertEqual(len(parser.rendered_pairs), len(FAQS))
        self.assertIn('<link rel="canonical" href="https://uncommen.in/faq/">', html)
        self.assertIn('<meta name="robots" content="index,follow">', html)
        self.assertIn(
            f'<meta name="description" content="{FAQS[0]["answer"]}">',
            html,
        )
        self.assertContains(response, f'href="{reverse("faq_page")}">FAQs</a>')
        self.assertIn("faq_page", StaticViewSitemap().items())
        sitemap_response = self.client.get(reverse("django.contrib.sitemaps.views.sitemap"))
        self.assertEqual(sitemap_response.status_code, 200)
        self.assertContains(sitemap_response, "https://uncommen.in/faq/")

        json_ld = re.findall(
            r'<script type="application/ld\+json">(.*?)</script>',
            html,
            re.DOTALL,
        )
        self.assertEqual(len(json_ld), 1)
        graph = json.loads(json_ld[0])["@graph"]
        faq_nodes = [node for node in graph if node.get("@type") == "FAQPage"]
        self.assertEqual(len(faq_nodes), 1)
        structured_pairs = [
            (
                item["name"],
                item["acceptedAnswer"]["text"],
            )
            for item in faq_nodes[0]["mainEntity"]
        ]
        self.assertEqual(structured_pairs, parser.rendered_pairs)
        self.assertEqual(len(structured_pairs), len(parser.rendered_pairs))
        self.assertTrue(any(node.get("@type") == "BreadcrumbList" for node in graph))

    def test_faq_is_allowed_in_robots_for_default_and_answer_agents(self):
        response = self.client.get(reverse("robots_txt"))
        self.assertEqual(response.status_code, 200)
        parser = RobotFileParser("https://uncommen.in/robots.txt")
        parser.parse(response.content.decode().splitlines())
        url = "https://uncommen.in/faq/"
        for agent in (
            "OtherBot",
            "OAI-SearchBot",
            "ChatGPT-User",
            "Claude-SearchBot",
            "Claude-User",
            "PerplexityBot",
        ):
            self.assertTrue(parser.can_fetch(agent, url), agent)
        for agent in ("GPTBot", "ClaudeBot", "Google-Extended", "Applebot-Extended"):
            self.assertFalse(parser.can_fetch(agent, url), agent)
