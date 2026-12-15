"""Single source of truth for customer facing trust and policy content."""

import re

LEGAL_PAGES_CONTENT = {
    "about": {
        "slug": "about",
        "title": "About Uncommen",
        "lead": "Exclusivity Preserved. Restocks Forbidden.",
        "sections": [
            {
                "heading": "The Luxury of Being One in 100 Out of Millions",
                "paragraphs": [
                    "In an era governed by ubiquitous mass production, true individuality has become the ultimate luxury. Millions move through life enveloped in uniformity—wearing identical silhouettes, carrying repeated products, and surrounding themselves with choices dictated by the masses.",
                    "We forged Uncommen for the discerning few who refuse to conform.",
                    "Uncommen stands as a manifesto against the ordinary: dedicated to those who embody what is singular, rare, and un-repeatable.",
                ],
            },
            {
                "heading": "Journeys Across India for the Unobtainable",
                "paragraphs": [
                    "To bring this vision to life, our specialized sourcing team travels to remote corners, heritage ateliers, and hidden artisanal hubs across India. They seek out master craftsmen and rare design methodologies that cannot be replicated by modern factories.",
                    "We curate these exceptional, obscure creations under an unyielding mandate: a maximum of 100 individually numbered pieces are ever brought into existence.",
                ],
            },
            {
                "heading": "Our Absolute Promise",
                "paragraphs": [
                    "When you acquire a piece from us, that specific edition number is indelibly reserved for you. Once claimed, it transcends ordinary retail and enters the realm of the permanent vault.",
                    "While a product category or physical item type may eventually return to our store in a new form, a design once vaulted will NEVER be restocked or reproduced.",
                    "No reprints. No duplicates. No exceptions.",
                    "Some things in life—once gone—cannot be bought, regardless of price. By capping our releases so strictly, we guarantee that your acquisition remains a personal archetype, exclusively aligned with your journey.",
                    "We do not merely sell products; we are cultivating an elite community of connoisseurs who value true rarity, deep heritage, and unrepeatable sophistication.",
                ],
            },
            {
                "heading": "The Uncommen Ethos",
                "paragraphs": [],
                "bullets": [
                    "<strong>The Century Limit:</strong> Every design or artefact we unveil is strictly capped at precisely 100 iterations globally.",
                    "<strong>Exclusive Ownership:</strong> The moment your order is sealed, your unique serial number is permanently locked to your identity.",
                    "<strong>Vaulted in Perpetuity:</strong> Once the 100th piece of a design is claimed, it is archived forever—preserving your exclusivity for a lifetime.",
                ],
            },
        ],
    },
    "contact": {
        "slug": "contact",
        "title": "Contact Us",
        "lead": "We Are Here to Assist You",
        "intro_paragraphs": [
            "At Uncommen, we value seamless service as much as we value exclusivity. Whether you have an inquiry regarding your reserved edition, order status, or bespoke sourcing, our dedicated team is at your service.",
            "We are always open to Suggestions.",
        ],
        "sections": [
            {
                "heading": "Get in Touch",
                "paragraphs": [
                    '<strong>General Inquiries &amp; Support:</strong> <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a>',
                    '<strong>Direct Line / Escalations:</strong> <a href="tel:+917051259897">+91 7051259897 (Direct line to the Founder)</a>',
                ],
            },
            {
                "heading": "Business Details",
                "paragraphs": [
                    "<strong>Legal Name:</strong> Arzen Energy (brand: UNCOMMEN)",
                    "<strong>Address:</strong> Flat No. 18201, Prestige Lakeside Apartment, Varthur, Bengaluru, Karnataka – 560087",
                    "<strong>GSTIN:</strong> 29ACOFA9728M1ZG",
                ],
            },
            {
                "heading": "Grievance Redressal",
                "paragraphs": [
                    "We take pride in our commitment to quality and transparency. If you experience any issues with your order, authentication, or service that require immediate resolution, please feel free to reach out to us directly.",
                    '<strong>Grievance Email:</strong> <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a> (Please include your Order ID and Serial Number for priority handling)',
                    "<strong>Grievance Officer:</strong> Astitav Sharma",
                    '<strong>Grievance Officer Contact:</strong> <a href="tel:+917051259897">+91 7051259897</a>',
                    "Our team typically responds within 24–48 business hours.",
                ],
            },
        ],
    },
    "privacy-policy": {
        "slug": "privacy-policy",
        "show_dpdp_form": True,
        "title": "Privacy Policy",
        "lead": "Uncommen (\"we,\" \"us,\" or \"our\"), a sole proprietorship based in Bengaluru, Karnataka, is committed to safeguarding your privacy and personal data. This Privacy Policy outlines how we collect, use, process, and protect your information when you visit our website or purchase our limited-edition creations.",
        "sections": [
            {
                "heading": "1. Information We Collect",
                "paragraphs": [
                    "To fulfill your orders and deliver an exceptional experience, we collect personal information you provide directly to us, including:",
                    "<strong>Contact &amp; Identity Information:</strong> Full name, phone number, email address, and delivery address.",
                    "<strong>Order &amp; Serial Details:</strong> Purchases made, reserved edition/serial numbers assigned to your identity, and transaction history.",
                    "<strong>Payment Processing Data:</strong> Financial transactions are processed securely through our authorized payment partner, Razorpay. We do not store or process your credit/debit card details, UPI PINs, or net banking credentials on our servers.",
                ],
            },
            {
                "heading": "2. How We Use Your Information",
                "paragraphs": ["We utilize your personal information exclusively for operational and service excellence:"],
                "bullets": [
                    "Processing, dispatching, and delivering your reserved limited-edition items.",
                    "Verifying and maintaining your unique serial number allocation.",
                    "Communicating order updates, delivery statuses, and customer support responses.",
                    "Complying with legal, tax, and regulatory obligations within India.",
                ],
            },
            {
                "heading": "3. Data Sharing &amp; Security",
                "paragraphs": [
                    "We value your trust and never sell, rent, or trade your personal data to third parties. Your information is shared only with trusted third-party service providers (such as logistics partners and our payment gateway, Razorpay) strictly to complete your orders. We enforce stringent technical and organizational measures to safeguard your data against unauthorized access, loss, or disclosure.",
                ],
            },
            {
                "heading": "4. Your Rights &amp; Grievances",
                "paragraphs": [
                    'You have the right to request access to, correction of, or deletion of your personal data stored with us. For any privacy concerns, data inquiries, or grievances, please contact us at <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a> or reach us directly at <a href="tel:+917051259897">+91 7051259897</a>.',
                ],
            },
        ],
    },
    "terms": {
        "slug": "terms",
        "title": "Terms of Service",
        "lead": "Welcome to Uncommen. By accessing our website, browsing our collections, or purchasing our products, you agree to be bound by the following Terms of Service. Please read them carefully before making a purchase.",
        "sections": [
            {
                "heading": "1. Business Identity &amp; Exclusivity Promise",
                "paragraphs": ["Uncommen is a sole proprietorship registered in Bengaluru, Karnataka, India. All products listed on our platform are strictly capped at 100 individually numbered pieces worldwide. Once a specific design reaches its 100-piece allocation, it is permanently vaulted and will never be reproduced or restocked. Operated by Arzen Energy (GSTIN: 29ACOFA9728M1ZG), Flat No. 18201, Prestige Lakeside Apartment, Varthur, Bengaluru, Karnataka – 560087."],
            },
            {
                "heading": "2. Pricing &amp; Payments",
                "paragraphs": ["All prices listed on our platform are in Indian Rupees (INR) and are inclusive of applicable taxes unless stated otherwise. Payments can be made via Cash on Delivery (COD), Credit/Debit Cards, Net Banking, and UPI. Transactions are securely processed through our integrated payment gateway, Razorpay. We reserve the right to accept, decline, or cancel any order in the event of pricing discrepancies, technical errors, or inventory limitations."],
            },
            {
                "heading": "3. Order Cancellations",
                "paragraphs": ["You may cancel your order free of charge at any time before dispatch. Once an item has been dispatched from our facility and handed over to our courier partners, the order cannot be cancelled mid-transit and must follow our standard Return Policy upon delivery."],
            },
            {
                "heading": "4. Intellectual Property &amp; Designs",
                "paragraphs": ["All content, product designs, artwork, graphics, logos, and copy on this website are the exclusive intellectual property of Uncommen. Reproduction, copying, or imitation of our vaulted designs or branding without written consent is strictly prohibited."],
            },
            {
                "heading": "5. Limitation of Liability &amp; Governing Law",
                "paragraphs": ["Uncommen shall not be liable for any indirect, incidental, or consequential damages resulting from the use of our services or products. These terms are governed by and construed in accordance with the laws of India, and any legal disputes shall be subject to the exclusive jurisdiction of the courts in Bengaluru, Karnataka."],
            },
        ],
    },
    "refund-policy": {
        "slug": "refund-policy",
        "title": "Refund & Return Policy",
        "lead": "At Uncommen, we place our patrons above everything else. While our creations are rare and strictly limited to 100 pieces, our commitment to your satisfaction is infinite. We stand proudly behind the quality of our craftsmanship and offer a customer-first approach to returns and refunds.",
        "sections": [
            {
                "heading": "1. Return &amp; Refund Eligibility",
                "paragraphs": ["Because we value you more than the product itself, we gladly accept returns and process refunds under the following conditions:"],
                "bullets": [
                    "You are unsatisfied with the product, or you receive a damaged, defective, or incorrect item.",
                    "The product must be returned in its original condition, unworn/unused, with all original tags, authentication cards, packaging, and assigned serial number tags intact.",
                ],
            },
            {
                "heading": "2. 2-Day Reporting Window",
                "paragraphs": [
                    "To initiate a return or report a damaged/defective product, you must contact us within 2 business days of receiving your package.",
                    'How to Report: Email us at <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a> or message/call us at <a href="tel:+917051259897">+91 7051259897</a> with your Order ID, details of the issue, and photos/videos of the item or defect.',
                ],
            },
            {
                "heading": "3. Return Process &amp; Refund Timeline",
                "paragraphs": [
                    "Once your return request is verified and approved, we will arrange a reverse pickup from your delivery address.",
                    "Upon receiving and inspecting the returned item at our Bengaluru warehouse, we will initiate your refund.",
                    "<strong>Prepaid Orders:</strong> Refunds will be credited back to your original payment method via Razorpay within 5 to 7 business days.",
                    "<strong>Cash on Delivery (COD) Orders:</strong> Refunds will be transferred directly to your provided bank account/UPI ID within 5 to 7 business days following inspection.",
                ],
            },
            {
                "heading": "4. Order Cancellations",
                "paragraphs": ['If you wish to cancel an order, you can do so anytime before dispatch for a full refund. Simply reach out to our team immediately at <a href="tel:+917051259897">+91 7051259897</a> or <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a>'],
            },
        ],
    },
    "shipping-policy": {
        "slug": "shipping-policy",
        "title": "Shipping & Delivery Policy",
        "lead": "We believe that acquiring a rare, 1-of-100 creation should be a seamless and luxurious experience from start to finish. To ensure you can focus entirely on enjoying your piece, Uncommen absorbs all delivery expenses—we take on the full headache of shipping charges so you never have to pay a single extra rupee for delivery across India.",
        "sections": [
            {
                "heading": "1. Craftsmanship &amp; Dispatch Timelines",
                "paragraphs": [
                    "Every item at Uncommen is custom-made and individually handcrafted by skilled artisans across India. Because true art requires patience and dedication:",
                    "<strong>Standard Dispatch:</strong> Orders are typically processed and dispatched within 2 to 4 business days.",
                    "In rare instances where intricate handcrafting requires additional attention, dispatch may take slightly longer. We will keep you updated every step of the way.",
                ],
            },
            {
                "heading": "2. Estimated Delivery Timeframes",
                "paragraphs": ["Once dispatched from our Bengaluru facility, the estimated delivery timeframe across India is 5 to 7 business days, depending on your location and regional logistics networks."],
            },
            {
                "heading": "3. Order Tracking",
                "paragraphs": ["As soon as your order is handed over to our trusted courier partners, you will receive a confirmation message containing your tracking link and shipment details so you can follow your package’s journey in real time."],
            },
            {
                "heading": "4. Delivery Inquiries",
                "paragraphs": ['For any questions regarding shipping statuses, delivery delays, or special address requests, reach out to our team at <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a> or call us directly on <a href="tel:+917051259897">+91 7051259897</a>.'],
            },
        ],
    },
}

for _slug, _page in LEGAL_PAGES_CONTENT.items():
    if _slug not in {"about", "contact", "privacy-policy", "terms", "refund-policy", "shipping-policy"}:
        continue
    _page["meta_title"] = _page["title"]
    if _slug == "about":
        _description_source = _page["sections"][0]["paragraphs"][0]
    elif _page.get("intro_paragraphs"):
        _description_source = _page["intro_paragraphs"][0]
    else:
        _description_source = _page["lead"]
    _page["meta_description"] = re.split(r"(?<=[.!?])\s+", _description_source, maxsplit=1)[0]

_LEGAL_SEO_METADATA = {
    "about": {
        "meta_title": "About UNCOMMEN",
    },
    "contact": {
        "meta_title": "Contact UNCOMMEN",
        "meta_description": "Reach UNCOMMEN at Contact@uncommen.in for questions about your reserved edition, order status or bespoke sourcing.",
    },
    "privacy-policy": {
        "meta_title": "Privacy Policy | UNCOMMEN",
    },
    "terms": {
        "meta_title": "Terms of Service | UNCOMMEN",
        "meta_description": "Terms of Service for UNCOMMEN: payments via COD, cards, net banking and UPI, free cancellation before dispatch, and our 100-piece edition cap.",
    },
    "refund-policy": {
        "meta_title": "Refund & Return Policy | UNCOMMEN",
        "meta_description": "Contact us within 2 business days of receiving your package to report or return an item. Refunds are issued within 5 to 7 business days after inspection.",
    },
    "shipping-policy": {
        "meta_title": "Shipping & Delivery Policy | UNCOMMEN",
    },
}
for _slug, _metadata in _LEGAL_SEO_METADATA.items():
    LEGAL_PAGES_CONTENT[_slug].update(_metadata)

# Template-safe aliases for keys whose public route slugs contain hyphens.
LEGAL_PAGES_CONTENT["privacy_policy"] = LEGAL_PAGES_CONTENT["privacy-policy"]
LEGAL_PAGES_CONTENT["refund_policy"] = LEGAL_PAGES_CONTENT["refund-policy"]
LEGAL_PAGES_CONTENT["shipping_policy"] = LEGAL_PAGES_CONTENT["shipping-policy"]
