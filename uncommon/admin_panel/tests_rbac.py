'''
Run: python manage.py test admin_panel.tests_rbac
'''
import base64
import os
from decimal import Decimal

import pyotp
from django.contrib.auth.hashers import make_password
from django.core.exceptions import PermissionDenied
from django.test import TestCase, RequestFactory
from django.http import HttpResponse
from django.contrib.sessions.backends.db import SessionStore

from .models import AdminAuditLog, AdminProfile, Coupon, OperatingExpense
from .security import blind_index, decrypt_field, encrypt_field, verify_totp_or_backup, route_access_required
from .services_erp import reverse_gst_on_mrp


class UncommenSecurityAndErpTests(TestCase):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        os.environ["FIELD_ENCRYPTION_KEY_V1"] = base64.urlsafe_b64encode(os.urandom(32)).decode()
        os.environ["BLIND_INDEX_KEY"] = "test-blind-index-secret"

    def test_aes256_gcm_roundtrip_and_blind_index(self):
        pan = "AAACJ1234F"
        ct1 = encrypt_field(pan)
        ct2 = encrypt_field(pan)
        self.assertNotEqual(ct1, ct2)
        self.assertEqual(decrypt_field(ct1), pan)
        self.assertEqual(blind_index(pan), blind_index(" aaacj1234f "))

    def test_totp_verification(self):
        secret = pyotp.random_base32()
        admin = AdminProfile.objects.create(
            email="founder@uncommen.in",
            password_hash=make_password("StrongPass!2026"),
            role="OWNER",
            totp_secret=encrypt_field(secret),
            totp_enabled=True,
        )
        code = pyotp.TOTP(secret).now()
        self.assertTrue(verify_totp_or_backup(admin, code))
        self.assertFalse(verify_totp_or_backup(admin, "000000"))

    def test_audit_log_is_append_only(self):
        log = AdminAuditLog.objects.create(
            actor_email="founder@uncommen.in",
            actor_role="OWNER",
            action="UNLOCK",
            target="Finance Desks",
        )
        with self.assertRaises(PermissionDenied):
            log.delete()
        with self.assertRaises(PermissionDenied):
            AdminAuditLog.objects.all().delete()
        with self.assertRaises(PermissionDenied):
            AdminAuditLog.objects.filter(pk=log.pk).update(action="TAMPERED")

    def test_operating_expense_is_void_only(self):
        exp = OperatingExpense.objects.create(category="ads", title="Meta Ads", amount=Decimal("1180.00"))
        with self.assertRaises(PermissionDenied):
            exp.delete()
        with self.assertRaises(PermissionDenied):
            OperatingExpense.objects.all().delete()

    def test_reverse_gst_on_mrp_exact_paise(self):
        inter = reverse_gst_on_mrp(Decimal("500.00"), Decimal("18"), "Jammu and Kashmir")
        self.assertEqual(inter["base_taxable"], Decimal("423.73"))
        self.assertEqual(inter["igst"], Decimal("76.27"))
        self.assertEqual(inter["cgst"], Decimal("0.00"))

        intra = reverse_gst_on_mrp(Decimal("500.00"), Decimal("18"), "Karnataka")
        self.assertEqual(intra["base_taxable"], Decimal("423.73"))
        self.assertEqual(intra["cgst"] + intra["sgst"], Decimal("76.27"))
        self.assertEqual(intra["igst"], Decimal("0.00"))


    def _request_for_role(self, role, method="get"):
        profile = AdminProfile.objects.create(
            email=f"{role.lower()}@example.test",
            password_hash=make_password("TestPass!2026"),
            role=role,
            is_active=True,
        )
        request = getattr(RequestFactory(), method)("/admin/test/")
        request.session = SessionStore()
        request.session["admin"] = profile.email
        request.session.save()
        return request

    def test_staff_cannot_read_financial_desk(self):
        request = self._request_for_role("OPS_STAFF")
        response = route_access_required("admin_finance_weekly")(lambda r: None)(request)
        self.assertEqual(response.status_code, 403)

    def test_finance_can_read_financial_desk(self):
        request = self._request_for_role("FINANCE_ADMIN")
        response = route_access_required("admin_finance_weekly")(lambda r: HttpResponse("ok"))(request)
        self.assertEqual(response.status_code, 200)

    def test_view_only_cannot_post_even_to_allowed_read_route(self):
        request = self._request_for_role("VIEW_ONLY", method="post")
        response = route_access_required("admin_desk_rto")(lambda r: HttpResponse("ok"))(request)
        self.assertEqual(response.status_code, 403)

    def test_view_only_can_get_rto_desk(self):
        request = self._request_for_role("VIEW_ONLY")
        response = route_access_required("admin_desk_rto")(lambda r: HttpResponse("ok"))(request)
        self.assertEqual(response.status_code, 200)

    def test_finance_cannot_read_owner_audit_log(self):
        request = self._request_for_role("FINANCE_ADMIN")
        response = route_access_required("audit_log_list")(lambda r: HttpResponse("ok"))(request)
        self.assertEqual(response.status_code, 403)

    def test_coupon_discount_math_and_rbac(self):
        c = Coupon.objects.create(
            code="rare15",
            discount_type=Coupon.DiscountType.PERCENT,
            discount_value=Decimal("15.00"),
            min_order_amount=Decimal("2000.00"),
            max_discount_amount=Decimal("600.00"),
        )
        self.assertEqual(c.code, "RARE15")
        self.assertEqual(c.compute_discount(Decimal("1500.00")), Decimal("0.00"))
        self.assertEqual(c.compute_discount(Decimal("3000.00")), Decimal("450.00"))
        self.assertEqual(c.compute_discount(Decimal("10000.00")), Decimal("600.00"))

        staff_post = self._request_for_role("OPS_STAFF", method="post")
        resp = route_access_required("admin_coupon_create")(lambda r: HttpResponse("ok"))(staff_post)
        self.assertEqual(resp.status_code, 403)

        fin_post = self._request_for_role("FINANCE_ADMIN", method="post")
        resp2 = route_access_required("admin_coupon_create")(lambda r: HttpResponse("ok"))(fin_post)
        self.assertEqual(resp2.status_code, 200)


    def test_coupon_create_emails_only_previously_purchased_customers(self):
        from django.core import mail
        from customer.models import Customer, Order

        buyer = Customer.objects.create(
            name="Past Buyer",
            email="buyer@example.com",
            phone="9999999991",
            username="pastbuyer",
            password="x",
        )
        cancelled_user = Customer.objects.create(
            name="Cancelled Buyer",
            email="cancelled@example.com",
            phone="9999999992",
            username="cancelledbuyer",
            password="x",
        )
        Customer.objects.create(
            name="Window Shopper",
            email="shopper@example.com",
            phone="9999999993",
            username="windowshopper",
            password="x",
        )
        Order.objects.create(
            customer=buyer,
            order_number="UN-TEST-001",
            total_amount=Decimal("2500.00"),
            status="DELIVERED",
            payment_status="PAID",
            shipping_address="Kochi",
        )
        Order.objects.create(
            customer=cancelled_user,
            order_number="UN-TEST-002",
            total_amount=Decimal("1800.00"),
            status="CANCELLED",
            payment_status="PENDING",
            shipping_address="Kochi",
        )
        mail.outbox.clear()
        self._login_as("OWNER")
        resp = self.client.post(
            "/admin_panel/api/admin/coupons/create/",
            data='{"code":"VIP20","discount_type":"PERCENT","discount_value":"20","send_to_customers":true}',
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200)
        data = resp.json()
        self.assertTrue(data["success"])
        self.assertEqual(data["email_delivery"]["sent"], 1)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ["buyer@example.com"])
        self.assertIn("VIP20", mail.outbox[0].subject)