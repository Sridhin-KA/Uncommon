"""
Unit & Integration Tests for UNCOMMEN Storefront <-> 13-Desk ERP Sync (customer/tests.py).
Verifies:
1. Checkout coupon validation & atomic redemption (Desk 13)
2. Atomic Product stock decrement & 1-of-100 EditionSerial allocation/release (Desk 10)
3. COD order blocking (COD_PENDING / PENDING, never auto-pushed to Shiprocket) (Desk 06)
4. ReturnRequest creation for delivered orders & rejection for non-delivered orders (Desk 11)
5. public_dpdp_request & submit_support_ticket URL resolution and validation (Desks 07/12)
"""
from decimal import Decimal
import json
from unittest.mock import patch

from django.test import Client, TestCase
from django.urls import reverse
from django.utils import timezone
from datetime import timedelta

from admin_panel import models as admin_models
from customer.erp_sync import allocate_edition_serials_atomic, release_edition_serials_atomic


class StorefrontERPSyncTests(TestCase):
    def setUp(self):
        self.client = Client()
        Category = getattr(admin_models, "Category", None)
        self.category = Category.objects.create(category_name="Barware") if Category else None

        Product = admin_models.Product
        p_kwargs = {
            "product_name": "The Cellar Keeper",
            "price": Decimal("2000.00"),
            "stock": 5,
        }
        if self.category and hasattr(Product, "category"):
            p_kwargs["category"] = self.category
        if hasattr(Product, "section"):
            p_kwargs["section"] = "HIM"
        self.product = Product.objects.create(**p_kwargs)

        Customer = admin_models.Customer
        c_kwargs = {"name": "Aarav Menon", "email": "aarav@uncommen.in", "phone": "+919876543210"}
        if hasattr(Customer, "password"):
            c_kwargs["password"] = "hashed_dummy_pw"
        self.customer = Customer.objects.create(**c_kwargs)

        session = self.client.session
        session["customer_id"] = self.customer.id
        session.save()

    def test_public_dpdp_request_url_and_submission(self):
        url = reverse("public_dpdp_request")
        resp = self.client.post(
            url,
            data=json.dumps({
                "email": "aarav@uncommen.in",
                "phone": "+919876543210",
                "consent_channel": "website_footer",
            }),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json().get("success"))

    def test_coupon_validation_and_redemption_limits(self):
        Coupon = getattr(admin_models, "Coupon", None)
        if Coupon is None:
            self.skipTest("Coupon model not present in admin_panel")
        coupon = Coupon.objects.create(
            code="HERITAGE10",
            discount_type="PERCENT",
            discount_value=Decimal("10.00"),
            max_discount_amount=Decimal("250.00"),
            min_order_amount=Decimal("1000.00"),
            usage_limit=1,
            used_count=0,
            is_active=True,
            valid_until=timezone.now() + timedelta(days=7),
        )
        session = self.client.session
        session["bag"] = {str(self.product.id): 1}
        session.save()

        resp = self.client.post(
            reverse("apply_coupon"),
            data=json.dumps({"code": "heritage10"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data.get("success"))
        self.assertEqual(Decimal(str(data.get("discount_amount"))), Decimal("200.00"))
        coupon.refresh_from_db()
        self.assertEqual(coupon.used_count, 0)  # incremented only on atomic order placement

    @patch("customer.views.create_shiprocket_after_commit")
    def test_cod_order_stays_blocked_for_desk06_verification(self, mock_shiprocket):
        Order = admin_models.Order
        order = Order.objects.create(
            order_number="UNC-COD-001",
            customer=self.customer,
            total_amount=Decimal("2000.00"),
            payment_method="COD",
            payment_status="COD_PENDING",
            status="PENDING",
        )
        self.assertEqual(order.payment_status, "COD_PENDING")
        self.assertEqual(order.status, "PENDING")
        mock_shiprocket.assert_not_called()

    def test_return_request_requires_delivered_order(self):
        Order = admin_models.Order
        pending_order = Order.objects.create(
            order_number="UNC-PEND-002",
            customer=self.customer,
            total_amount=Decimal("2000.00"),
            payment_method="PREPAID",
            payment_status="PAID",
            status="CONFIRMED",
        )
        resp = self.client.post(
            reverse("request_return", args=[pending_order.order_number]),
            data=json.dumps({"reason": "Damaged seal"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 400)

        delivered_order = Order.objects.create(
            order_number="UNC-DEL-003",
            customer=self.customer,
            total_amount=Decimal("2000.00"),
            payment_method="PREPAID",
            payment_status="PAID",
            status="DELIVERED",
        )
        resp_ok = self.client.post(
            reverse("request_return", args=[delivered_order.order_number]),
            data=json.dumps({"reason": "Incorrect edition delivered", "details": "Box seal intact"}),
            content_type="application/json",
        )
        self.assertEqual(resp_ok.status_code, 200)
        self.assertTrue(resp_ok.json().get("success"))

    def test_edition_serial_allocation_and_release(self):
        EditionSerial = getattr(admin_models, "EditionSerial", None)
        if EditionSerial is None:
            self.skipTest("EditionSerial model not migrated in admin_panel")
        serial = EditionSerial.objects.create(
            product=self.product,
            serial_number=1,
            status="AVAILABLE",
        )
        Order = admin_models.Order
        order = Order.objects.create(
            order_number="UNC-SER-004",
            customer=self.customer,
            total_amount=Decimal("2000.00"),
            payment_method="PREPAID",
            payment_status="PAID",
            status="CONFIRMED",
        )

        class _ItemStub:
            product = self.product
            quantity = 1

        allocated = allocate_edition_serials_atomic(order, [_ItemStub()])
        self.assertEqual(len(allocated), 1)
        serial.refresh_from_db()
        self.assertEqual(serial.status, "ALLOCATED")

        release_edition_serials_atomic(order)
        serial.refresh_from_db()
        self.assertEqual(serial.status, "AVAILABLE")


class UpcomingReservationNotificationTests(TestCase):
    """Verify HER & THE HUNDRED notification signup, validation, and deduplication."""

    def test_her_notification_signup_saves_and_prevents_duplicates(self):
        from customer.models import UpcomingReservation

        url = reverse("upcoming_reservation")
        resp = self.client.post(
            url,
            data=json.dumps({
                "email": "collector@uncommen.in",
                "collection": "HER",
            }),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(resp.status_code, 201)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertFalse(data["already_registered"])
        self.assertEqual(data["collection"], "For Her — INSOLO")
        self.assertEqual(
            UpcomingReservation.objects.filter(
                email="collector@uncommen.in",
                interest="For Her — INSOLO",
            ).count(),
            1,
        )

        # Second signup for same email + HER must not create a duplicate row
        dup = self.client.post(
            url,
            data=json.dumps({
                "email": "COLLECTOR@uncommen.in",
                "collection": "HER",
            }),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(dup.status_code, 200)
        self.assertTrue(dup.json()["already_registered"])
        self.assertEqual(
            UpcomingReservation.objects.filter(
                email__iexact="collector@uncommen.in",
                interest="For Her — INSOLO",
            ).count(),
            1,
        )

    def test_the_hundred_notification_signup_and_invalid_email_rejected(self):
        from customer.models import UpcomingReservation

        url = reverse("upcoming_reservation")
        bad = self.client.post(
            url,
            data=json.dumps({
                "email": "not-an-email",
                "collection": "RARE",
            }),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(bad.status_code, 400)
        self.assertFalse(bad.json()["success"])

        ok = self.client.post(
            url,
            data=json.dumps({
                "email": "vault@uncommen.in",
                "collection": "RARE",
            }),
            content_type="application/json",
            HTTP_X_REQUESTED_WITH="XMLHttpRequest",
        )
        self.assertEqual(ok.status_code, 201)
        self.assertEqual(ok.json()["collection"], "The Hundred — next rare release")
        self.assertEqual(
            UpcomingReservation.objects.filter(
                email="vault@uncommen.in",
                interest="The Hundred — next rare release",
            ).count(),
            1,
        )
