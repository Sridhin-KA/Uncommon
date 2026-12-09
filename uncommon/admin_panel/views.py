"""
UNCOMMON Admin Panel Views

Sections
    1. Imports, constants and decorators
    2. Auth (login / logout / finance password)
    3. Dashboard
    4. Financial and GST reports
    5. Categories
    6. Products
    7. Customers
    8. Orders (+ status emails)
    9. Feedback
   10. Purchasing (suppliers, POs, goods receipts, vendor bills, payments)
"""
from django.urls import reverse
import csv
from customer.views import get_razorpay_client
import re
import json
import logging
import secrets
from collections import defaultdict
from datetime import datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from functools import wraps
from django.views.decorators.http import require_http_methods
import requests
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import check_password
from django.core.mail import EmailMultiAlternatives, send_mail
from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Count, F, Prefetch, Q, Sum
from django.db.models.deletion import ProtectedError
from django.http import HttpResponse, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.utils import timezone
from django.views.decorators.http import require_POST
from django.db.models import Avg, Count
from customer.views import get_logged_in_customer
from customer.models import *  # noqa: F401,F403  (Customer, Order, OrderItem, Payment, Feedback, ...)
from .models import *  # noqa: F401,F403  (Admin, Category, Product, Supplier, PurchaseOrder, ...)
from customer.services.brevo import _send_brevo_email
from django.core.files.base import ContentFile
from .security import (
    FINANCE_UNLOCK_SECONDS,
    check_and_record_failure,
    decrypt_bytes,
    encrypt_bytes,
    encrypt_field,
    finance_required as erp_finance_required,
    log_admin_action,
    role_required,
    verify_totp_or_backup,
)
from .services_erp import (
    build_utf8_csv,
    fetch_shiprocket_order_details,
    normalize_shiprocket_bucket,
    push_order_to_shiprocket_adhoc,
    r2,
    track_shiprocket_awb,
    reverse_gst_on_mrp,
)
logger = logging.getLogger(__name__)


# =============================================================================
# 1. CONSTANTS AND DECORATORS
# =============================================================================

ZERO = Decimal("0.00")
CENT = Decimal("0.01")

# Optional settings.py values
BUSINESS_STATE = getattr(settings, "BUSINESS_STATE", "Karnataka")

# Official 36 active Indian GST State & Union Territory codes (28 States + 8 UTs)
GST_STATE_CODES = {
    "Jammu and Kashmir": "01",
    "Himachal Pradesh": "02",
    "Punjab": "03",
    "Chandigarh": "04",
    "Uttarakhand": "05",
    "Haryana": "06",
    "Delhi": "07",
    "Rajasthan": "08",
    "Uttar Pradesh": "09",
    "Bihar": "10",
    "Sikkim": "11",
    "Arunachal Pradesh": "12",
    "Nagaland": "13",
    "Manipur": "14",
    "Mizoram": "15",
    "Tripura": "16",
    "Meghalaya": "17",
    "Assam": "18",
    "West Bengal": "19",
    "Jharkhand": "20",
    "Odisha": "21",
    "Chhattisgarh": "22",
    "Madhya Pradesh": "23",
    "Gujarat": "24",
    "Dadra and Nagar Haveli and Daman and Diu": "26",
    "Maharashtra": "27",
    "Karnataka": "29",
    "Goa": "30",
    "Lakshadweep": "31",
    "Kerala": "32",
    "Tamil Nadu": "33",
    "Puducherry": "34",
    "Andaman and Nicobar Islands": "35",
    "Telangana": "36",
    "Andhra Pradesh": "37",
    "Ladakh": "38",
}
PRICES_INCLUDE_GST = getattr(settings, "GST_PRICES_INCLUDE_TAX", True)
B2CL_LIMIT = Decimal(str(getattr(settings, "GST_B2CL_THRESHOLD", 100000)))  # confirm with your accountant
CANCELLED = {"CANCELLED", "RETURNED", "RTO", "REFUNDED"}  # paid orders in these statuses get a credit note

FINANCE_ACCESS_SECONDS = 15 * 60

ORDER_STATUSES = ["PENDING", "CONFIRMED", "SHIPPED", "DELIVERED", "CANCELLED"]

ORDER_STATUS_EMAILS = {
    "PENDING": (
        "Your order is pending.",
        "We have received your order and it is awaiting confirmation.",
    ),
    "CONFIRMED": (
        "Your order has been confirmed!",
        "Great news! Your order has been confirmed and is being prepared.",
    ),
    "SHIPPED": (
        "Your order has been shipped!",
        "Your order is on its way. We will keep you updated.",
    ),
    "DELIVERED": (
        "Your order has been delivered!",
        "Your order has been marked as delivered. We hope you love your purchase!",
    ),
    "CANCELLED": (
        "Your order has been cancelled.",
        "Your order has been cancelled. Please contact us if you need assistance.",
    ),
}


def is_ajax(request):
    return request.headers.get("x-requested-with") == "XMLHttpRequest"


def admin_required(view):
    """Require an active RBAC admin session (legacy IDs and profile emails supported)."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        from .security import _resolve_admin
        profile = _resolve_admin(request)
        if profile is None:
            if request.session.get("admin"):
                request.session.flush()
            return redirect("home")
        request.admin_profile = profile
        request.admin_user = profile
        return view(request, *args, **kwargs)
    return wrapped


def has_finance_access(request):
    """True when an admin is logged in and the finance password was verified recently."""
    if not request.session.get("admin"):
        return False
    try:
        until = float(request.session.get("finance_access_until") or 0)
    except (TypeError, ValueError):
        until = 0
    return bool(until) and timezone.now().timestamp() < until


def finance_required(view):
    """Require an admin session AND a recently verified finance password."""
    @wraps(view)
    def wrapped(request, *args, **kwargs):
        if not request.session.get("admin"):
            if is_ajax(request):
                return JsonResponse({"success": False, "message": "Admin login required."}, status=401)
            messages.error(request, "Please log in as admin.")
            return redirect("home")

        if not has_finance_access(request):
            request.session.pop("finance_access_until", None)
            if is_ajax(request):
                return JsonResponse(
                    {"success": False, "message": "Finance password verification required."}, status=403
                )
            messages.error(request, "Finance access expired. Verify your finance password again.")
            return redirect("admin_index")

        return view(request, *args, **kwargs)
    return wrapped


# Old name kept so any existing import or urls.py reference keeps working.
finance_password_required = finance_required


def _paginate(request, queryset, per_page):
    return Paginator(queryset, per_page).get_page(request.GET.get("page"))


# =============================================================================
# 2. AUTH
# =============================================================================

def home(request):
    return render(request, "admin_panel/auth_page.html")


def login(request):
    if request.method != "POST":
        return render(request, "admin_panel/auth_page.html")

    email = request.POST.get("email", "").strip()
    password = request.POST.get("password", "")

    # Save guest bag and intended destination before the session is flushed.
    guest_bag = request.session.get("bag", {})
    next_page = request.session.get("next_after_login", "customer_home")

    # 1. RBAC admin profile (hashed password)
    profile = AdminProfile.objects.filter(email__iexact=email, is_active=True).first()
    if profile and check_password(password, profile.password_hash):
        request.session.flush()
        request.session["admin"] = profile.email
        return redirect("admin_index")

    # 2. Legacy admin account (compatibility; migrate to AdminProfile hashes).
    admin = Admin.objects.filter(email__iexact=email).first()
    if admin and secrets.compare_digest(str(admin.password), str(password)):
        request.session.flush()
        request.session["admin"] = admin.id
        return redirect("admin_index")

    # 2. Customer
    customer = Customer.objects.filter(email=email).first()
    if customer and customer.password == password:
        request.session.flush()
        request.session["customer_id"] = customer.id
        request.session["bag"] = guest_bag
        return redirect("checkout" if next_page == "checkout" else "customer_home")

    # 3. Invalid credentials
    return render(request, "admin_panel/auth_page.html", {"error": "Invalid email or password"})


@require_http_methods(["GET", "POST"])
def admin_login(request):

    # Already authenticated
    if request.session.get("admin"):
        return redirect("admin_index")

    if request.method == "POST":

        email = request.POST.get("email", "").strip()
        password = request.POST.get("password", "")

        profile = AdminProfile.objects.filter(email__iexact=email, is_active=True).first()
        if profile and check_password(password, profile.password_hash):
            request.session.cycle_key()
            request.session["admin"] = profile.email
            return redirect("admin_index")

        admin = Admin.objects.filter(email__iexact=email).first()
        if admin and secrets.compare_digest(str(admin.password), str(password)):
            request.session.cycle_key()
            request.session["admin"] = admin.id
            return redirect("admin_index")

        return render(
            request,
            "admin_panel/admin_login.html",
            {
                "error": "Invalid administrator email or password."
            }
        )

    return render(
        request,
        "admin_panel/admin_login.html"
    )

def customer_login(request):
    if request.method != "POST":
        return render(request, "admin_panel/auth_page.html")

    email = request.POST.get("email", "").strip()
    password = request.POST.get("password", "")

    # Preserve guest bag and intended destination
    guest_bag = request.session.get("bag", {})
    next_page = request.session.get("next_after_login", "customer_home")

    customer = Customer.objects.filter(email=email).first()

    if customer and customer.password == password:
        request.session.flush()

        request.session["customer_id"] = customer.id
        request.session["bag"] = guest_bag

        return redirect(
            "checkout" if next_page == "checkout" else "customer_home"
        )

    return render(
        request,
        "admin_panel/auth_page.html",
        {"error": "Invalid email or password"}
    )

def admin_logout(request):
    try:
        _resolve_admin_profile(request)
        log_admin_action(request, "LOGOUT", "/logout")
    except Exception:
        pass
    for key in ("admin", "customer_id", "finance_access_until"):
        request.session.pop(key, None)
    return redirect("admin_login")


@require_POST
def verify_finance_password(request):
    """Grant 15 minutes of finance access after the correct password is entered."""
    if not request.session.get("admin"):
        return JsonResponse({"success": False, "message": "Admin login required."}, status=401)

    try:
        if "application/json" in (request.content_type or ""):
            body = json.loads(request.body.decode("utf-8") or "{}")
            entered = str(body.get("password", ""))
        else:
            entered = request.POST.get("password", "")
    except (json.JSONDecodeError, UnicodeDecodeError, AttributeError):
        return JsonResponse({"success": False, "message": "Invalid request data."}, status=400)

    correct = getattr(settings, "FINANCE_ACCESS_PASSWORD", "")
    if not correct:
        return JsonResponse({"success": False, "message": "Finance password is not configured."}, status=503)

    # Compare as bytes so non-ASCII passwords cannot raise TypeError.
    if not entered or not secrets.compare_digest(entered.encode("utf-8"), str(correct).encode("utf-8")):
        return JsonResponse({"success": False, "message": "Incorrect password."}, status=403)

    request.session["finance_access_until"] = timezone.now().timestamp() + FINANCE_ACCESS_SECONDS
    try:
        _resolve_admin_profile(request)
        log_admin_action(request, "UNLOCK", "Finance Desks unlocked via finance password (15:00)")
    except Exception:
        pass
    return JsonResponse({
        "success": True,
        "ttl_seconds": FINANCE_ACCESS_SECONDS,
        "message": "Finance access unlocked for 15 minutes.",
    })


# =============================================================================
# 3. DASHBOARD
# =============================================================================

@admin_required
def admin_index(request):
    context = {
        "admin": request.admin_user,
        "total_products": Product.objects.count(),
        "total_categories": Category.objects.count(),
        "total_customers": Customer.objects.count(),
        "total_orders": Order.objects.count(),
        "active_orders": Order.objects.exclude(status__in=["DELIVERED", "CANCELLED"]).count(),
        "total_feedback": 0,
        "recent_products": Product.objects.select_related("category").order_by("-id")[:5],
        "recent_orders": Order.objects.select_related("customer").order_by("-created_at")[:5],
        "recent_order_items": (
            OrderItem.objects
            .select_related("product", "product__category", "order", "order__customer")
            .order_by("-id")[:10]
        ),
    }

    # Purchasing and vendor-finance aggregates are restricted to OWNER/FINANCE_ADMIN.
    # Staff and auditors receive the common operational dashboard only.
    from .security import _resolve_admin
    profile = _resolve_admin(request)
    if profile and profile.role in {"OWNER", "FINANCE_ADMIN"}:
        context.update(purchasing_dashboard_context())
    else:
        context.update({
            "suppliers": [],
            "purchase_orders": [],
            "goods_receipts": [],
            "vendor_bills": [],
            "vendor_payments": [],
        })
    context["admin_profile"] = profile
    context["admin_role"] = profile.role if profile else ""

    return render(request, "admin_panel/index.html", context)

# =============================================================================
# 4. FINANCIAL AND GST REPORTS
# =============================================================================

def _admin_or_401(request):
    """None when the admin session is valid (AdminProfile email or legacy Admin PK), otherwise 401."""
    from .security import _resolve_admin
    profile = _resolve_admin(request)
    if profile is not None:
        return None
    if request.session.get("admin"):
        request.session.flush()
    return JsonResponse({"detail": "Authentication required."}, status=401)


def _first_field(model, names):
    have = {f.name for f in model._meta.concrete_fields}
    return next((n for n in names if n in have), None)


def _ctx():
    """Which optional columns your database actually has. A missing column means 'not recorded'."""
    return {
        "cost": _first_field(Product, ("cost_price", "purchase_price", "unit_cost", "buying_price")),
        "rate": _first_field(Product, ("gst_rate", "gst_percent", "gst_percentage", "tax_rate")),
        "hsn": _first_field(Product, ("hsn_code", "hsn")),
        "state_order": _first_field(Order, ("shipping_state", "delivery_state", "state")),
        "state_customer": _first_field(Customer, ("state", "shipping_state")),
        "gstin": _first_field(Customer, ("gstin", "gst_number", "gst_no")),
    }


def _local_date(dt):
    return (timezone.localtime(dt) if timezone.is_aware(dt) else dt).date()


def _paid_orders(start_dt, end_dt):
    """Orders created in [start_dt, end_dt) that have at least one Payment with status PAID."""
    return (
        Order.objects
        .filter(created_at__gte=start_dt, created_at__lt=end_dt, payments__status="PAID")
        .distinct()
        .select_related("customer")
        .prefetch_related(Prefetch("items", queryset=OrderItem.objects.select_related("product")), "payments")
        .order_by("created_at")
    )


def _state(order, ctx):
    """Resolve delivery state from Order, shipping_address snapshot, or CustomerAddress."""
    value = getattr(order, ctx["state_order"], "") if ctx["state_order"] else ""
    if not value:
        parsed = _state_from_shipping_address(getattr(order, "shipping_address", ""))
        if parsed != "Unknown":
            value = parsed
    if not value and order.customer_id:
        addr = order.customer.saved_addresses.order_by("-is_default", "-created_at").first()
        if addr and addr.state:
            parsed = _state_from_shipping_address(addr.state)
            value = parsed if parsed != "Unknown" else addr.state.strip()
    if not value and ctx["state_customer"] and order.customer:
        value = getattr(order.customer, ctx["state_customer"], "")
    return (value or "").strip()


def _state_with_code(state_name):
    """Format an Indian state/UT name with its 2-digit official GST state code."""
    if not state_name:
        return "Unknown"
    code = GST_STATE_CODES.get(state_name, "")
    return f"{code}-{state_name}" if code else state_name


def _line(order, item, ctx):
    """One order line with its tax. tax is None when the product has no recorded GST rate."""
    amount = Decimal(item.price) * item.quantity
    rate = getattr(item.product, ctx["rate"], None) if ctx["rate"] else None
    out = {
        "amount": amount, "rate": None, "taxable": amount, "tax": None, "split": None,
        "hsn": (getattr(item.product, ctx["hsn"], "") or "") if ctx["hsn"] else "",
    }
    if rate is None:
        return out

    r = Decimal(str(rate))
    r = r / 100 if r > 1 else r
    if PRICES_INCLUDE_GST:
        taxable = amount / (1 + r)
        tax = amount - taxable
    else:
        taxable, tax = amount, amount * r

    state = _state(order, ctx)
    if state:
        intra = state.lower() == BUSINESS_STATE.strip().lower()
        split = (
            {"cgst": tax / 2, "sgst": tax / 2, "igst": ZERO} if intra
            else {"cgst": ZERO, "sgst": ZERO, "igst": tax}
        )
    else:
        split = {"cgst": ZERO, "sgst": ZERO, "igst": ZERO, "unsplit": tax}

    out.update(rate=r, taxable=taxable, tax=tax, split=split)
    return out


def _f(x):
    return round(float(x), 2)


def _extract_shiprocket_freight(order):
    """Extract freight charge from ShiprocketShipment.response_data if present."""
    try:
        sh = order.shipment
    except Exception:
        return ZERO
    if not sh or not sh.response_data:
        return ZERO
    data = sh.response_data
    if isinstance(data, str):
        try:
            data = json.loads(data)
        except Exception:
            return ZERO
    if not isinstance(data, dict):
        return ZERO

    # Check common top-level and nested Shiprocket freight keys
    candidates = [data]
    for sub_key in ("data", "response", "shipment", "awb_data"):
        sub = data.get(sub_key)
        if isinstance(sub, dict):
            candidates.append(sub)
            if isinstance(sub.get("data"), dict):
                candidates.append(sub["data"])

    for obj in candidates:
        for key in ("freight_charge", "freight_charges", "shipping_charges", "rate", "total_charges", "applied_weight_amount"):
            val = obj.get(key)
            if val not in (None, "", 0, "0", "0.00"):
                try:
                    d = Decimal(str(val))
                    if d > 0:
                        return money(d)
                except (InvalidOperation, ValueError, TypeError):
                    continue
    return ZERO


def admin_finance_weekly(request):
    """
    Weekly finance data for the Financial Desk (last 52 weeks).
    Separates Gross Sales (incl. GST), Output GST, and Net Revenue (ex-GST),
    auto-computes Razorpay 2.36% fees + ITC, extracts Shiprocket freight if stored,
    and pulls VendorBill purchase GST (ITC) per week.
    """
    denied = _admin_or_401(request)
    if denied:
        return denied

    tz = timezone.get_current_timezone()
    today = timezone.localdate()
    this_monday = today - timedelta(days=today.weekday())
    first_monday = this_monday - timedelta(weeks=51)
    start_dt = timezone.make_aware(datetime.combine(first_monday, time.min), tz)
    end_dt = timezone.make_aware(datetime.combine(this_monday + timedelta(weeks=1), time.min), tz)

    keys = [
        "orders", "grossInclGst", "outputGst", "gross", "checkoutAddons",
        "discounts", "returns", "rtoOrders", "rtoRev", "cogs",
        "shipping", "packaging", "fees", "ads", "rtoCost", "fixed",
        "codOrders", "s5", "s18", "intra",
        "itcG", "itcS", "itcF", "itcA", "itcO",
    ]
    buckets = {}
    for offset in range(52):
        ws = first_monday + timedelta(weeks=offset)
        buckets[ws.isoformat()] = {"start": ws.isoformat(), **{k: 0.0 for k in keys}}

    ctx = _ctx()
    paid_qs = (
        _paid_orders(start_dt, end_dt)
        .select_related("customer", "shipment")
    )
    for order in paid_qs:
        d = _local_date(order.created_at)
        bucket = buckets.get((d - timedelta(days=d.weekday())).isoformat())
        if bucket is None:
            continue

        items = list(order.items.all())
        lines = [_line(order, it, ctx) for it in items]
        item_sales = sum((l["amount"] for l in lines), ZERO)
        taxable_sum = sum((l["taxable"] for l in lines), ZERO)
        tax_sum = sum((l["tax"] for l in lines if l["tax"] is not None), ZERO)
        gross_total = order.total_amount or item_sales
        cancelled = (order.status or "").upper() in CANCELLED

        bucket["orders"] += 1
        bucket["grossInclGst"] += _f(gross_total)
        bucket["outputGst"] += _f(tax_sum)
        bucket["gross"] += _f(taxable_sum)
        bucket["checkoutAddons"] += _f(max((order.total_amount or ZERO) - item_sales, ZERO))

        if (order.payment_method or "").upper() == "COD":
            bucket["codOrders"] += 1

        # Razorpay 2.36% (2% + 18% GST) on prepaid orders
        if (order.payment_method or "").upper() == "PREPAID":
            rzp_fee = money(gross_total * Decimal("0.0236"))
            bucket["fees"] += _f(rzp_fee)
            bucket["itcF"] += _f(rzp_fee - (rzp_fee / Decimal("1.18")))

        # Shiprocket freight from stored Shiprocket response_data (if available)
        freight = _extract_shiprocket_freight(order)
        if freight > 0:
            bucket["shipping"] += _f(freight)
            bucket["itcS"] += _f(freight - (freight / Decimal("1.18")))

        # Check RTO status on shipment
        is_rto = False
        try:
            if order.shipment and (order.shipment.status or "").upper() == "RTO":
                is_rto = True
        except Exception:
            pass

        if is_rto:
            bucket["rtoOrders"] += 1
            bucket["rtoRev"] += _f(taxable_sum)
            if freight > 0:
                bucket["rtoCost"] += _f(freight)
            continue

        if cancelled:
            bucket["returns"] += _f(taxable_sum)
            continue

        for l, it in zip(lines, items):
            if ctx["cost"]:
                cost = getattr(it.product, ctx["cost"], None)
                if cost is not None:
                    bucket["cogs"] += _f(Decimal(str(cost)) * it.quantity)
            if l["rate"] is not None:
                bucket["s5" if l["rate"] == Decimal("0.05") else "s18"] += _f(l["taxable"])
                if l["split"] and (l["split"]["cgst"] or l["split"]["sgst"]):
                    bucket["intra"] += _f(l["taxable"])

    # Pull posted VendorBill GST into weekly purchase ITC (itcG)
    if "VendorBill" in globals():
        bills = VendorBill.objects.filter(
            invoice_date__gte=first_monday,
            invoice_date__lt=this_monday + timedelta(weeks=1),
            status__in=("posted", "partial", "paid"),
        )
        for bill in bills:
            bd = bill.invoice_date
            if not bd:
                continue
            b_mon = (bd - timedelta(days=bd.weekday())).isoformat()
            if b_mon in buckets:
                bill_gst = (bill.cgst_amount or ZERO) + (bill.sgst_amount or ZERO) + (bill.igst_amount or ZERO)
                buckets[b_mon]["itcG"] += _f(bill_gst)

    # Pull database-backed OperatingExpense rows into weekly P&L & ITC
    if "OperatingExpense" in globals():
        try:
            opex_qs = OperatingExpense.objects.filter(
                is_voided=False,
                expense_date__gte=first_monday,
                expense_date__lt=this_monday + timedelta(weeks=1),
            )
            for exp in opex_qs:
                e_mon = (exp.expense_date - timedelta(days=exp.expense_date.weekday())).isoformat()
                if e_mon not in buckets:
                    continue
                b = buckets[e_mon]
                cat = exp.category
                amt = exp.amount or ZERO
                gst = exp.gst_amount or ZERO
                base = exp.base_amount
                if cat == "ads":
                    b["ads"] += _f(base)
                    b["itcA"] += _f(gst)
                elif cat == "shipping":
                    b["shipping"] += _f(amt)
                    b["itcS"] += _f(gst)
                elif cat == "packaging":
                    b["packaging"] += _f(base)
                    b["itcO"] += _f(gst)
                elif cat == "cogs":
                    b["cogs"] += _f(base)
                    b["itcG"] += _f(gst)
                else:
                    b["fixed"] += _f(base)
                    b["itcO"] += _f(gst)
        except Exception:
            # Table not migrated yet — skip gracefully until migrate is run
            pass

    # Sync Desk 13 CouponRedemption discounts into Desk 01 weekly P&L
    try:
        red_qs = CouponRedemption.objects.filter(
            created_at__date__gte=first_monday,
            created_at__date__lt=this_monday + timedelta(weeks=1),
        )
        for red in red_qs:
            r_date = _local_date(red.created_at)
            r_mon = (r_date - timedelta(days=r_date.weekday())).isoformat()
            if r_mon in buckets:
                buckets[r_mon]["discounts"] += _f(red.discount_amount)
    except Exception:
        pass

    # Working Capital & Efficiency Ratios (#13 Inventory Turnover, #16 DIO, #17 DPO)
    period_days = max(1, (this_monday + timedelta(weeks=1) - first_monday).days)
    period_cogs = sum((Decimal(str(b["cogs"])) for b in buckets.values()), ZERO)
    annualized_cogs = (period_cogs * Decimal("365") / Decimal(str(period_days))).quantize(CENT) if period_cogs > 0 else ZERO

    inv_val = ZERO
    try:
        for pr in Product.objects.filter(is_archived=False).only("stock", "cost_price"):
            if pr.stock and pr.cost_price:
                inv_val += Decimal(str(pr.stock)) * pr.cost_price
    except Exception:
        inv_val = ZERO

    ap_val = ZERO
    try:
        ap_val = VendorBill.objects.filter(amount_due__gt=0).aggregate(v=Sum("amount_due"))["v"] or ZERO
    except Exception:
        ap_val = ZERO

    inv_turnover = round(float(annualized_cogs / inv_val), 2) if (inv_val > 0 and annualized_cogs > 0) else None
    dio_days = round(365.0 / inv_turnover, 1) if inv_turnover and inv_turnover > 0 else None
    ap_turnover = round(float(annualized_cogs / ap_val), 2) if (ap_val > 0 and annualized_cogs > 0) else None
    dpo_days = round(365.0 / ap_turnover, 1) if ap_turnover and ap_turnover > 0 else None

    return JsonResponse({
        "weeks": list(buckets.values()),
        "working_capital_ratios": {
            "inventory_value": _f(inv_val),
            "accounts_payable": _f(ap_val),
            "annualized_cogs": _f(annualized_cogs),
            "inventory_turnover": inv_turnover,
            "dio_days": dio_days,
            "dpo_days": dpo_days,
        },
        "recorded_fields": {
            "order_total": "Order.total_amount (Gross incl. GST)",
            "item_sales": "sum(OrderItem.price * OrderItem.quantity), split into Net Revenue (ex-GST) + Output GST",
            "successful_payment_filter": "Payment.status == PAID",
            "checkout_addons": "Derived from order total minus item subtotal",
            "product_cost": ctx["cost"],
            "sales_gst_rates": ctx["rate"],
            "delivery_state": ctx["state_order"] or ctx["state_customer"],
            "razorpay_gateway_fee": "Auto-calculated at 2.36% (2% + 18% GST) on PAID Prepaid orders",
            "refunds_returns": "Paid orders with status " + "/".join(sorted(CANCELLED)),
            "shipping": "Extracted from ShiprocketShipment.response_data when present (or manual entry in Financial Desk)",
            "input_tax_credit": "Razorpay GST + Shiprocket GST + Posted VendorBill GST",
            "advertising_spend": "Manual entry in Financial Desk",
            "fixed_expenses": "Manual entry in Financial Desk",
        },
        "notes": [
            "Gross sales shows customer checkout total (incl. GST); Output GST is stripped to arrive at Net Revenue (ex-GST).",
            "Razorpay fees are auto-calculated at 2.36% (base 2% + 18% GST ITC) on PAID Prepaid orders.",
            "Toggle 'With GST ITC (Regular)' vs 'Cash Basis (No ITC)' in Financial Desk to compare accounting vs cash profit.",
        ],
    })


# ---- Tax report -------------------------------------------------------------

TAX_TABLES = ("b2b", "b2cl", "b2cs", "cdn", "hsn")


def _month_range(period, span):
    y, m = (int(x) for x in period.split("-"))
    if not 1 <= m <= 12 or span < 1:
        raise ValueError("Invalid period.")
    end_m = m + span
    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime(y, m, 1), tz)
    end = timezone.make_aware(datetime(y + (end_m - 1) // 12, (end_m - 1) % 12 + 1, 1), tz)
    return start, end


def _resolve_period(request):
    """Returns (period, span, start, end). Raises ValueError on bad input."""
    period = request.GET.get("period") or timezone.localdate().strftime("%Y-%m")
    span = int(request.GET.get("span", 1))
    start, end = _month_range(period, span)
    return period, span, start, end


def _tax_data(start_dt, end_dt, period, span):
    ctx = _ctx()
    totals = {k: ZERO for k in ("taxable5", "taxable18", "taxableOther", "cgst", "sgst", "igst", "unsplit")}
    invoices = []
    b2cs = defaultdict(lambda: [ZERO, ZERO])
    hsn = defaultdict(lambda: [ZERO, ZERO])
    cdn = []
    no_rate = no_hsn = no_state = bad_gstin = 0
    own_state = BUSINESS_STATE.strip().lower()

    def add(sign, l):
        r = l["rate"]
        key = "taxable5" if r == Decimal("0.05") else "taxable18" if r == Decimal("0.18") else "taxableOther"
        totals[key] += sign * l["taxable"]
        for k, v in l["split"].items():
            totals[k] += sign * v

    for order in _paid_orders(start_dt, end_dt):
        inv = f"ORD-{order.id}"
        day = _local_date(order.created_at).isoformat()
        lines = [_line(order, it, ctx) for it in order.items.all()]
        state = _state(order, ctx)
        gstin = (getattr(order.customer, ctx["gstin"], "") or "").strip() if ctx["gstin"] and order.customer else ""
        rated = [l for l in lines if l["rate"] is not None]

        no_rate += len(lines) - len(rated)
        no_hsn += sum(1 for l in lines if not l["hsn"])
        if not state:
            no_state += 1
        if gstin and len(gstin) != 15:
            bad_gstin += 1
        if not rated:
            continue

        taxable = sum((l["taxable"] for l in rated), ZERO)
        tax = sum((l["tax"] for l in rated), ZERO)
        for l in rated:
            add(1, l)
            h = hsn[(l["hsn"] or "missing", l["rate"])]
            h[0] += l["taxable"]
            h[1] += l["tax"]

        if gstin:
            invoices.append(("b2b", dict(inv=inv, gstin=gstin, date=day, taxable=_f(taxable), tax=_f(tax))))
        elif state and state.lower() != own_state and taxable + tax > B2CL_LIMIT:
            invoices.append(("b2cl", dict(inv=inv, state=state, date=day, value=_f(taxable + tax),
                                          taxable=_f(taxable), tax=_f(tax))))
        else:
            for l in rated:
                b = b2cs[(_state_with_code(state) if state else "Unknown", l["rate"])]
                b[0] += l["taxable"]
                b[1] += l["tax"]

        if (order.status or "").upper() in CANCELLED:
            cdn.append(dict(ref=f"CN-{order.id}", date=day, taxable=-_f(taxable), tax=-_f(tax)))
            for l in rated:
                add(-1, l)
                h = hsn[(l["hsn"] or "missing", l["rate"])]
                h[0] -= l["taxable"]
                h[1] -= l["tax"]

    # Posted supplier bills are surfaced as recorded purchase GST. This is NOT
    # automatically eligible input tax credit; eligibility needs invoice-level review.
    purchase_tax = {"cgst": ZERO, "sgst": ZERO, "igst": ZERO, "total": ZERO, "bills": 0}
    if "VendorBill" in globals():
        bill_rows = VendorBill.objects.filter(
            invoice_date__gte=start_dt.date(),
            invoice_date__lt=end_dt.date(),
            status__in=("posted", "partial", "paid"),
        ).aggregate(
            cgst=Sum("cgst_amount"),
            sgst=Sum("sgst_amount"),
            igst=Sum("igst_amount"),
        )
        purchase_tax["cgst"] = bill_rows["cgst"] or ZERO
        purchase_tax["sgst"] = bill_rows["sgst"] or ZERO
        purchase_tax["igst"] = bill_rows["igst"] or ZERO
        purchase_tax["total"] = purchase_tax["cgst"] + purchase_tax["sgst"] + purchase_tax["igst"]
        purchase_tax["bills"] = VendorBill.objects.filter(
            invoice_date__gte=start_dt.date(),
            invoice_date__lt=end_dt.date(),
            status__in=("posted", "partial", "paid"),
        ).count()

    output_total = totals["cgst"] + totals["sgst"] + totals["igst"] + totals["unsplit"]
    net_gst_payable = max(ZERO, output_total - purchase_tax["total"])
    outward_taxable_total = totals["taxable5"] + totals["taxable18"] + totals["taxableOther"]

    return {
        "period": period, "span": span,
        "business_state": _state_with_code(BUSINESS_STATE),
        "totals": {k: _f(v) for k, v in totals.items()},
        "purchase_tax": {k: (_f(v) if isinstance(v, Decimal) else v) for k, v in purchase_tax.items()},
        "gstr3b": {
            "outward_taxable": _f(outward_taxable_total),
            "outward_igst": _f(totals["igst"]),
            "outward_cgst": _f(totals["cgst"]),
            "outward_sgst": _f(totals["sgst"]),
            "itc_igst": _f(purchase_tax["igst"]),
            "itc_cgst": _f(purchase_tax["cgst"]),
            "itc_sgst": _f(purchase_tax["sgst"]),
            "net_payable": _f(net_gst_payable),
        },
        "products_hsn": [
            {
                "id": p.id,
                "name": p.product_name,
                "hsn": p.hsn_code or "",
                "gst_rate": float(p.gst_rate) if p.gst_rate is not None else 0.0,
            }
            for p in Product.objects.filter(is_archived=False).order_by("product_name")[:100]
        ],
        "b2b": [r for t, r in invoices if t == "b2b"],
        "b2cl": [r for t, r in invoices if t == "b2cl"],
        "b2cs": [dict(state=k[0], rate=float(k[1]), taxable=_f(v[0]), tax=_f(v[1])) for k, v in b2cs.items()],
        "cdn": cdn,
        "hsn": [dict(hsn=k[0], rate=float(k[1]), taxable=_f(v[0]), tax=_f(v[1])) for k, v in hsn.items()],
        "credit": {"goods": 0, "shipping": 0, "fees": 0, "ads": 0, "other": 0},
        "checks": [
            {"label": "Order lines whose product has no GST rate recorded", "count": no_rate},
            {"label": "Order lines with no HSN code recorded", "count": no_hsn},
            {"label": "Paid orders with no delivery state recorded", "count": no_state},
            {"label": "Business buyers with an invalid GSTIN", "count": bad_gstin},
        ],
        "recorded_fields": {
            "paid_orders": "Orders with a Payment whose status is PAID",
            "gst_rate_field": ctx["rate"],
            "hsn_field": ctx["hsn"],
            "delivery_state_field": ctx["state_order"] or ctx["state_customer"],
            "buyer_gstin_field": ctx["gstin"],
            "credit_notes": "Paid orders with status " + "/".join(sorted(CANCELLED)),
            "input_tax_credit": None,
        },
        "notes": [
            "Only products with a recorded GST rate are taxed. Nothing is estimated.",
            "Tax credit from supplier invoices is not recorded yet, so it shows as zero.",
        ],
    }


def admin_tax_gst(request):
    """JSON for the Tax Report: /api/admin/finance/gst/?period=2026-10&span=1"""
    denied = _admin_or_401(request)
    if denied:
        return denied
    try:
        period, span, start, end = _resolve_period(request)
    except ValueError:
        return JsonResponse({"detail": "Invalid period or span."}, status=400)
    return JsonResponse(_tax_data(start, end, period, span))


def admin_tax_csv(request, table):
    """One GSTR-1 table as CSV for your accountant: b2b, b2cl, b2cs, cdn or hsn."""
    denied = _admin_or_401(request)
    if denied:
        return denied
    if table not in TAX_TABLES:
        return HttpResponse("Unknown table", status=404)
    try:
        period, span, start, end = _resolve_period(request)
    except ValueError:
        return HttpResponse("Invalid period or span.", status=400)

    rows = _tax_data(start, end, period, span)[table]
    res = HttpResponse(content_type="text/csv")
    res["Content-Disposition"] = f'attachment; filename="gst-{table}-{period}.csv"'
    out = csv.writer(res)
    cols = list(rows[0].keys()) if rows else ["no entries"]
    out.writerow(cols)
    for r in rows:
        out.writerow([r[c] for c in cols])
    return res


def admin_ledger_csv(request, fy):
    """Every invoice line and credit note for a financial year, e.g. /finance/ledger/2026-27.csv"""
    denied = _admin_or_401(request)
    if denied:
        return denied
    try:
        y = int(fy[:4])
    except ValueError:
        return HttpResponse("Invalid financial year.", status=400)

    tz = timezone.get_current_timezone()
    start = timezone.make_aware(datetime(y, 4, 1), tz)
    end = timezone.make_aware(datetime(y + 1, 4, 1), tz)
    ctx = _ctx()

    res = HttpResponse(content_type="text/csv")
    res["Content-Disposition"] = f'attachment; filename="uncommon-tax-ledger-{fy}.csv"'
    out = csv.writer(res)
    out.writerow(["date", "type", "reference", "state", "hsn", "gst_rate", "taxable",
                  "cgst", "sgst", "igst", "unsplit_tax", "note"])

    for order in _paid_orders(start, end):
        day = _local_date(order.created_at).isoformat()
        state = _state(order, ctx)
        cancelled = (order.status or "").upper() in CANCELLED
        entries = [("SALE", 1), ("CREDIT_NOTE", -1)] if cancelled else [("SALE", 1)]

        for it in order.items.all():
            l = _line(order, it, ctx)
            sp = l["split"] or {}
            for kind, sign in entries:
                out.writerow([
                    day, kind, f"ORD-{order.id}", state, l["hsn"],
                    "" if l["rate"] is None else float(l["rate"]),
                    _f(sign * l["taxable"]),
                    _f(sign * sp.get("cgst", ZERO)),
                    _f(sign * sp.get("sgst", ZERO)),
                    _f(sign * sp.get("igst", ZERO)),
                    _f(sign * sp.get("unsplit", ZERO)),
                    "" if l["rate"] is not None else "No GST rate recorded for this product",
                ])
    return res


# =============================================================================
# 5. CATEGORIES
# =============================================================================

SECTIONS = ["HIM", "HER", "RARE"]


@admin_required
def view_categories(request):
    categories = Category.objects.all().order_by("-id")

    search = request.GET.get("search", "").strip()
    if search:
        categories = categories.filter(category_name__icontains=search)

    section = request.GET.get("section", "").strip()
    if section in SECTIONS:
        categories = categories.filter(section=section)

    return render(request, "admin_panel/categories.html", {
        "admin": request.admin_user,
        "page_obj": _paginate(request, categories, 10),
        "search": search,
        "section": section,
    })


@require_POST
@admin_required
def add_category(request):
    section = request.POST.get("section")
    category_name = request.POST.get("category_name")
    description = request.POST.get("description")

    if not section or not category_name:
        messages.error(request, "Section and category name are required.")
        return redirect("view_categories")

    Category.objects.create(section=section, category_name=category_name, description=description)
    messages.success(request, f'"{category_name}" category added successfully.')
    return redirect("view_categories")


@require_POST
@admin_required
def edit_category(request, id):
    category = get_object_or_404(Category, id=id)

    section = request.POST.get("section")
    category_name = request.POST.get("category_name")
    description = request.POST.get("description")

    if not section or not category_name:
        messages.error(request, "Section and category name are required.")
        return redirect("view_categories")

    category.section = section
    category.category_name = category_name
    category.description = description
    category.save()

    messages.success(request, f'"{category_name}" category updated successfully.')
    return redirect("view_categories")


@require_POST
@admin_required
def delete_category(request, id):
    category = get_object_or_404(Category, id=id)
    category_name = category.category_name

    try:
        category.delete()
        messages.success(request, f'"{category_name}" deleted successfully.')
    except ProtectedError:
        messages.error(request, f'Cannot delete "{category_name}" because products are using this category.')

    return redirect("view_categories")


# =============================================================================
# 6. PRODUCTS
# =============================================================================

IMAGE_FIELDS = ("image", "image2", "image3", "image4")



def _clean_product_form(request):
    """Validate product data, financial fields and shipping dimensions."""

    post = request.POST

    category_id = post.get("category", "").strip()
    product_name = post.get("product_name", "").strip()
    overview = post.get("overview", "").strip()
    description = post.get("description", "").strip()

    price_input = post.get("price", "").strip()
    stock_input = post.get("stock", "").strip()

    cost_input = post.get("cost_price", "").strip()
    gst_input = post.get("gst_rate", "").strip()
    hsn_code = post.get("hsn_code", "").strip()

    weight_input = post.get("weight", "").strip()
    length_input = post.get("length", "").strip()
    breadth_input = post.get("breadth", "").strip()
    height_input = post.get("height", "").strip()

    if not category_id or not product_name:
        raise ValueError("Category and product name are required.")

    if len(product_name) > 150:
        raise ValueError("Product name must be 150 characters or fewer.")

    if len(overview) > 1000:
        raise ValueError("Overview must be 1000 characters or fewer.")

    if len(hsn_code) > 20:
        raise ValueError("HSN code must be 20 characters or fewer.")

    if not price_input or not stock_input:
        raise ValueError("Product price and stock are required.")

    try:
        category = Category.objects.get(id=category_id)
    except (Category.DoesNotExist, ValueError, TypeError):
        raise ValueError("Selected category does not exist.")

    try:
        price = Decimal(price_input)
        stock = int(stock_input)
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Please enter valid price and stock values.")

    if (
        not price.is_finite()
        or price < 0
        or price > Decimal("99999999.99")
        or price.as_tuple().exponent < -2
        or stock < 0
    ):
        raise ValueError("Please enter valid price and stock values.")

    # Cost price
    cost_price = None

    if cost_input:
        try:
            cost_price = Decimal(cost_input)
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Please enter a valid cost price.")

        if (
            not cost_price.is_finite()
            or cost_price < 0
            or cost_price > Decimal("99999999.99")
            or cost_price.as_tuple().exponent < -2
        ):
            raise ValueError(
                "Cost price must be non-negative and have at most 2 decimal places."
            )

    # GST rate
    gst_rate = None

    if gst_input:
        try:
            gst_rate = Decimal(gst_input)
        except (InvalidOperation, ValueError, TypeError):
            raise ValueError("Please enter a valid GST rate.")

        if (
            not gst_rate.is_finite()
            or gst_rate < 0
            or gst_rate > 100
            or gst_rate.as_tuple().exponent < -2
        ):
            raise ValueError(
                "GST rate must be between 0 and 100 with at most 2 decimal places."
            )

    # Shiprocket shipping dimensions
    try:
        weight = Decimal(weight_input)
        length = Decimal(length_input)
        breadth = Decimal(breadth_input)
        height = Decimal(height_input)

    except (InvalidOperation, ValueError, TypeError):
        raise ValueError("Please enter valid shipping dimensions.")

    if (
        not weight.is_finite()
        or weight <= 0
        or weight > Decimal("99999.999")
        or weight.as_tuple().exponent < -3
    ):
        raise ValueError(
            "Weight must be greater than zero and have at most 3 decimal places."
        )

    dimensions = {
        "Length": length,
        "Breadth": breadth,
        "Height": height,
    }

    for field, value in dimensions.items():

        if (
            not value.is_finite()
            or value <= Decimal("0.50")
            or value > Decimal("999999.99")
            or value.as_tuple().exponent < -2
        ):
            raise ValueError(
                f"{field} must be greater than 0.5 CM "
                "and have at most 2 decimal places."
            )

    return {
        "category": category,
        "product_name": product_name,
        "overview": overview,
        "description": description,
        "price": price,
        "cost_price": cost_price,
        "gst_rate": gst_rate,
        "hsn_code": hsn_code,
        "stock": stock,

        # Shipping details
        "weight": weight,
        "length": length,
        "breadth": breadth,
        "height": height,

        "is_rare": post.get("is_rare") == "on",
        "is_limited": post.get("is_limited") == "on",
    }


def _can_view_costs(request) -> bool:
    prof = getattr(request, "admin_profile", None) or _resolve_admin_profile(request)
    return bool(prof and prof.role in ("OWNER", "FINANCE_ADMIN"))


@admin_required
def view_products(request):
    from django.db.models import Q

    categories = Category.objects.all().order_by(
        "section", "category_name"
    )

    channel = request.GET.get("channel", "B2C").upper()

    if channel not in ["B2B", "B2C"]:
        channel = "B2C"

    # Exclude archived products from active product list
    products = (
        Product.objects
        .filter(is_archived=False)
        .select_related("category")
        .order_by("-id")
    )

    # B2B / B2C separation
    if channel == "B2B":
        products = products.filter(
            category__category_name__iexact="Purchase Entries"
        )
    else:
        products = products.exclude(
            category__category_name__iexact="Purchase Entries"
        )

    # Search
    search = request.GET.get("search", "").strip()

    if search:
        products = products.filter(
            Q(product_name__icontains=search)
            | Q(overview__icontains=search)
            | Q(description__icontains=search)
        )

    # Section filter
    section = request.GET.get("section", "").strip()

    if section in SECTIONS:
        products = products.filter(
            category__section=section
        )

    # Category filter
    category_id = request.GET.get("category", "").strip()

    if category_id:
        products = products.filter(
            category_id=category_id
        )

    # Categories available for inventory filtering
    filter_categories = categories.exclude(
        category_name__iexact="Purchase Entries"
    )

    return render(
        request,
        "admin_panel/products.html",
        {
            "admin": request.admin_user,
            "is_founder": _can_view_costs(request),
            "page_obj": _paginate(request, products, 5),
            "categories": categories,
            "filter_categories": filter_categories,
            "search": search,
            "section": section,
            "category_id": category_id,
            "channel": channel,

            "low_stock_count": products.filter(
                stock__gt=0,
                stock__lte=5
            ).count(),

            "out_of_stock_count": products.filter(
                stock=0
            ).count(),
        }
    )
@require_POST
@admin_required
def move_product_to_inventory(request, id):

    product = get_object_or_404(
        Product,
        id=id,
        category__category_name__iexact="Purchase Entries"
    )

    category_id = request.POST.get("category")

    if not category_id:
        messages.error(request, "Please select an inventory category.")
        return redirect(f"{reverse('view_products')}?channel=B2B")

    category = get_object_or_404(
        Category.objects.exclude(
            category_name__iexact="Purchase Entries"
        ),
        id=category_id
    )

    product.category = category
    product.save(update_fields=["category"])

    messages.success(
        request,
        f'"{product.product_name}" moved to your inventory successfully.'
    )

    _notify_subscribers(request, product)

    return redirect(f"{reverse('view_products')}?channel=B2C")

def _notify_subscribers(request, product):
    """Email collection subscribers and matching upcoming-release subscribers."""
    if product.stock <= 0:
        messages.info(request, "The product has no stock yet, so subscriber emails were not sent.")
        return

    interests = ["New product launch", "Any upcoming release"]
    if product.is_rare:
        interests.append("The Hundred — next rare release")
    if product.is_limited:
        interests.append("Limited-edition product")

    matching_sections = {product.category.section}
    if product.is_rare or product.is_limited or product.category.section == "RARE":
        matching_sections.add("RARE")

    # One email per address, even when they joined both the collection and release lists.
    first_by_email = {}
    for subscription in CollectionNotificationSubscription.objects.filter(
        section__in=matching_sections
    ).order_by("id"):
        first_by_email.setdefault(
            subscription.email.lower(),
            (subscription.name, subscription.email, subscription.get_section_display()),
        )
    for sub in UpcomingReservation.objects.filter(interest__in=interests).order_by("id"):
        first_by_email.setdefault(
            sub.email.lower(),
            (sub.name, sub.email, sub.interest or "Upcoming release"),
        )

    subject = f"UNCOMMEN | New Release: {product.product_name}"
    sent = failed = 0

    for name, email, interest in first_by_email.values():
        body = f"""
Hello {name or 'Customer'},

Good news! A new product matching your interests is now available.

Product: {product.product_name}
Price: ₹{product.price}
Your interest: {interest}

Explore the product: https://www.uncommen.in/product/{product.pk}/

Thank you for your interest.

UNCOMMEN — The House
        """.strip()
        try:
            send_mail(
                subject=subject,
                message=body,
                from_email=settings.DEFAULT_FROM_EMAIL,
                recipient_list=[email],
                fail_silently=False,
            )
            sent += 1
        except Exception:
            logger.exception("New-product email failed for %s", email)
            failed += 1

    if sent:
        messages.success(request, f"Availability notification sent to {sent} subscriber(s).")
    if failed:
        messages.warning(request, f"{failed} notification email(s) could not be sent.")
    if not sent and not failed:
        messages.info(request, "No subscribers matched this product.")


@require_POST
@admin_required
def add_product(request):
    try:
        data = _clean_product_form(request)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("view_products")

    # The primary image is required; the other three are optional.
    images = {field: request.FILES.get(field) for field in IMAGE_FIELDS}
    if not images["image"]:
        messages.error(request, "The main product image is required.")
        return redirect("view_products")

    if not _can_view_costs(request):
        data["cost_price"] = None
        data["packaging_cost"] = ZERO
        data["est_shiprocket_cost"] = ZERO

    product = Product.objects.create(**data, **images)
    messages.success(request, f'"{product.product_name}" added successfully.')

    _notify_subscribers(request, product)
    return redirect("view_products")


@require_POST
@admin_required
def edit_product(request, id):
    product = get_object_or_404(Product, id=id)
    original_category_id = product.category_id

    is_b2b = (
        product.category.category_name.strip().lower()
        == "purchase entries"
    )

    try:
        data = _clean_product_form(request)

        # B2B products must remain in Purchase Entries
        # until the separate Move action is used.
        if is_b2b:
            data.pop("category", None)

        else:
            selected_category = data.get("category")

            if (
                selected_category
                and selected_category.category_name.strip().lower()
                == "purchase entries"
            ):
                raise ValueError(
                    "Use the B2B Purchase Entries section "
                    "to manage purchase products."
                )

    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect(
            f"{reverse('view_products')}?channel={'B2B' if is_b2b else 'B2C'}"
        )

    if not _can_view_costs(request):
        for restricted in ("cost_price", "packaging_cost", "est_shiprocket_cost"):
            data.pop(restricted, None)

    for field, value in data.items():
        setattr(product, field, value)

    # Preserve existing images unless replacement files are uploaded.
    for field in IMAGE_FIELDS:
        uploaded = request.FILES.get(field)

        if uploaded:
            setattr(product, field, uploaded)

    product.save()

    messages.success(
        request,
        f'"{product.product_name}" updated successfully.'
    )

    if product.category_id != original_category_id:
        _notify_subscribers(request, product)

    return redirect(
        f"{reverse('view_products')}?channel={'B2B' if is_b2b else 'B2C'}"
    )

@require_POST
@admin_required
def delete_product(request, id):
    product = get_object_or_404(Product, id=id)

    name = product.product_name

    product.is_archived = True
    product.save(update_fields=["is_archived"])

    messages.success(
        request,
        f'"{name}" archived successfully.'
    )

    return redirect("view_products")
# =============================================================================
# 7. CUSTOMERS
# =============================================================================

@admin_required
def view_customers(request):
    customers = Customer.objects.all().order_by("-id")

    search = request.GET.get("search", "").strip()
    if search:
        customers = customers.filter(
            Q(name__icontains=search)
            | Q(email__icontains=search)
            | Q(username__icontains=search)
            | Q(phone__icontains=search)
        )

    return render(request, "admin_panel/customers.html", {
        "admin": request.admin_user,
        "page_obj": _paginate(request, customers, 10),
        "search": search,
        "total_customers": Customer.objects.count(),
    })


@require_POST
@admin_required
def edit_customer(request, id):
    customer = get_object_or_404(Customer, id=id)

    name = request.POST.get("name", "").strip()
    email = request.POST.get("email", "").strip()
    phone = request.POST.get("phone", "").strip()
    username = request.POST.get("username", "").strip()

    if not name or not email or not username:
        messages.error(request, "Name, email and username are required.")
        return redirect("view_customers")

    if Customer.objects.filter(email=email).exclude(id=id).exists():
        messages.error(request, "This email is already registered.")
        return redirect("view_customers")

    if Customer.objects.filter(username=username).exclude(id=id).exists():
        messages.error(request, "This username is already taken.")
        return redirect("view_customers")

    customer.name = name
    customer.email = email
    customer.phone = phone
    customer.username = username
    customer.save()

    messages.success(request, f'"{customer.name}" updated successfully.')
    return redirect("view_customers")


@require_POST
@admin_required
def delete_customer(request, id):
    customer = get_object_or_404(Customer, id=id)
    name = customer.name
    customer.delete()
    messages.success(request, f'"{name}" deleted successfully.')
    return redirect("view_customers")


# =============================================================================
# 8. ORDERS
# =============================================================================

@admin_required
def view_orders(request):
    orders = (
        Order.objects
        .select_related("customer")
        .prefetch_related("items__product")
        .order_by("-created_at")
    )

    search = request.GET.get("search", "").strip()
    if search:
        orders = orders.filter(
            Q(order_number__icontains=search)
            | Q(customer__name__icontains=search)
            | Q(customer__email__icontains=search)
        )

    status = request.GET.get("status", "").strip()
    if status in ORDER_STATUSES:
        orders = orders.filter(status=status)

    # One query for all the status counters.
    counts = {row["status"]: row["n"] for row in Order.objects.values("status").annotate(n=Count("id"))}

    page_obj = _paginate(request, orders, 10)

    order_items_data = {
        str(order.id): [
            {
                "product": item.product.product_name,
                "quantity": item.quantity,
                "price": float(item.price),
                "total": float(item.price * item.quantity),
            }
            for item in order.items.all()
        ]
        for order in page_obj
    }

    return render(request, "admin_panel/orders.html", {
        "admin": request.admin_user,
        "page_obj": page_obj,
        "search": search,
        "status": status,
        "total_orders": sum(counts.values()),
        "pending_orders": counts.get("PENDING", 0),
        "confirmed_orders": counts.get("CONFIRMED", 0),
        "shipped_orders": counts.get("SHIPPED", 0),
        "delivered_orders": counts.get("DELIVERED", 0),
        "cancelled_orders": counts.get("CANCELLED", 0),
        "order_items_json": json.dumps(order_items_data),
    })


# def _send_brevo_email(to_email, subject, text):
#     """Send a plain-text email through the Brevo HTTPS API. Raises on any failure."""
#     api_key = settings.BREVO_API_KEY
#     sender_email = settings.BREVO_SENDER_EMAIL
#     if not api_key or not sender_email:
#         raise ValueError("Brevo API key or sender email is not configured.")

#     response = requests.post(
#         "https://api.brevo.com/v3/smtp/email",
#         headers={
#             "accept": "application/json",
#             "api-key": api_key,
#             "content-type": "application/json",
#         },
#         json={
#             "sender": {"name": "UNCOMMON Team", "email": sender_email},
#             "to": [{"email": to_email}],
#             "subject": subject,
#             "textContent": text,
#         },
#         timeout=15,
#     )
#     response.raise_for_status()


import logging

from django.contrib import messages
from django.contrib.auth.hashers import check_password
from django.db import transaction
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST
from customer.shiprocket_service import (
    create_shiprocket_order,
    cancel_shiprocket_order,
)
from customer.models import ShiprocketShipment
logger = logging.getLogger(__name__)

from decimal import Decimal, ROUND_HALF_UP
from django.db import transaction


def refund_paid_prepaid_order(order):
    payment = (
        Payment.objects
        .filter(
            order=order,
            status="PAID",
            razorpay_payment_id__isnull=False,
        )
        .exclude(razorpay_payment_id="")
        .order_by("-id")
        .first()
    )

    if not payment:
        return False, "No successful Razorpay payment was found."

    if payment.refund_status == "PROCESSED":
        return True, "Refund has already been processed."

    if payment.refund_status == "PENDING":
        return False, (
            "A refund is already pending. Check Razorpay before retrying."
        )

    amount_paise = int(
        (Decimal(str(payment.amount)) * Decimal("100"))
        .quantize(Decimal("1"), rounding=ROUND_HALF_UP)
    )

    if amount_paise <= 0:
        return False, "The payment amount is invalid for a refund."

    # Mark pending before calling Razorpay to reduce duplicate requests.
    with transaction.atomic():
        payment = Payment.objects.select_for_update().get(pk=payment.pk)

        if payment.refund_status in {"PENDING", "PROCESSED"}:
            return False, (
                "A refund is already pending or processed. "
                "Check Razorpay before retrying."
            )

        payment.refund_status = "PENDING"
        payment.save(update_fields=["refund_status"])

    try:
        client = get_razorpay_client()
        refund = client.payment.refund(
            payment.razorpay_payment_id,
            {
                "amount": amount_paise,
                "notes": {
                    "order_number": str(order.order_number),
                    "reason": "Admin cancelled order",
                },
            },
        )
    except Exception:
        # Keep PENDING: the request may have reached Razorpay even if
        # our server did not receive its response. Check Razorpay first.
        logger.exception(
            "Razorpay refund result uncertain for order %s",
            order.order_number,
        )
        return False, (
            "Razorpay returned no clear result. Check its dashboard "
            "before retrying."
        )

    payment.refresh_from_db()
    payment.razorpay_refund_id = refund.get("id")

    refund_api_status = (refund.get("status") or "").lower()

    if refund_api_status == "processed":
        payment.refund_status = "PROCESSED"
        message = "Razorpay refund processed."
    elif refund_api_status == "failed":
        payment.refund_status = "FAILED"
        message = "Razorpay refund failed. The order was not cancelled."
    else:
        payment.refund_status = "PENDING"
        message = "Razorpay accepted the refund request; it is pending."

    payment.save(update_fields=["razorpay_refund_id", "refund_status"])

    return refund_api_status != "failed", message

@require_POST
@admin_required
def update_order_status(request, id):
    """
    UNCOMMEN Admin Order Status Workflow

    COD:
      - Stock deducted when admin confirms.
      - Payment remains COD_PENDING.
      - Stock restored when a confirmed COD order is cancelled.

    PREPAID:
      - Can only be confirmed after payment is PAID.
      - Stock is deducted by finalize_captured_payment().
      - Paid prepaid orders are refunded before cancellation.

    SHIPROCKET:
      - Shiprocket order created after confirmation.
      - Existing Shiprocket shipment cancelled when admin cancels.
      - Shipped and Delivered are controlled by tracking.
    """

    new_status = request.POST.get("status", "").strip()

    if new_status not in ORDER_STATUSES:
        messages.error(request, "Invalid order status.")
        return redirect("view_orders")

    should_create_shipment = False
    should_cancel_shipment = False

    try:
        # ==========================================
        # STEP 1: FETCH ORDER
        # ==========================================

        order = (
            Order.objects
            .select_related("customer")
            .get(id=id)
        )

        if new_status == order.status:
            messages.info(
                request,
                "The order already has this status."
            )
            return redirect("view_orders")

        # Shipping milestones must come from Shiprocket.
        if new_status in {"SHIPPED", "DELIVERED"}:
            messages.error(
                request,
                "Shipped and Delivered statuses are updated through Shiprocket tracking."
            )
            return redirect("view_orders")

        # Prevent normal cancellation after shipping.
        if (
            new_status == "CANCELLED"
            and order.status in {"SHIPPED", "DELIVERED"}
        ):
            messages.error(
                request,
                "This order has already been shipped or delivered. "
                "Use the return/cancellation process instead."
            )
            return redirect("view_orders")

        # ==========================================
        # STEP 2: PREPARE SHIPROCKET CANCELLATION
        # ==========================================

        if new_status == "CANCELLED":
            should_cancel_shipment = True

        # ==========================================
        # STEP 3: SHIPROCKET CANCELLATION
        # ==========================================

        # Call the external API outside transaction.atomic().
        # This avoids holding database locks during network requests.

        if should_cancel_shipment:
            order.refresh_from_db()

            # Check whether a Shiprocket shipment exists.
            try:
                shipment = order.shipment
            except ShiprocketShipment.DoesNotExist:
                shipment = None

            if shipment and shipment.shiprocket_order_id:
                cancellation_success = cancel_shiprocket_order(order)

                if not cancellation_success:
                    messages.error(
                        request,
                        "Shiprocket cancellation failed. "
                        "The UNCOMMEN order was not cancelled. "
                        "Please check the Shiprocket dashboard and shipment error."
                    )
                    return redirect("view_orders")

        # ==========================================
        # STEP 3B: RAZORPAY REFUND
        # ==========================================

        if (
            new_status == "CANCELLED"
            and order.payment_method == "PREPAID"
            and order.payment_status == "PAID"
        ):
            refund_success, refund_message = (
                refund_paid_prepaid_order(order)
            )

            if not refund_success:
                messages.error(
                    request,
                    f"Order was not cancelled. {refund_message}"
                )
                return redirect("view_orders")

            messages.info(request, refund_message)

        # ==========================================
        # STEP 4: UPDATE ORDER IN DATABASE
        # ==========================================

        with transaction.atomic():
            order = (
                Order.objects
                .select_for_update()
                .select_related("customer")
                .get(id=id)
            )

            # Recheck status in case another admin changed it.
            if order.status == new_status:
                messages.info(
                    request,
                    "The order status was already updated."
                )
                return redirect("view_orders")

            if order.status in {"SHIPPED", "DELIVERED"}:
                messages.error(
                    request,
                    "This order has already been shipped or delivered."
                )
                return redirect("view_orders")

            # ======================================
            # CONFIRM ORDER
            # ======================================

            if new_status == "CONFIRMED":

                if order.payment_method == "PREPAID":
                    if order.payment_status != "PAID":
                        messages.error(
                            request,
                            "Prepaid order cannot be confirmed until Razorpay payment is verified."
                        )
                        return redirect("view_orders")

                elif order.payment_method == "COD":
                    if order.payment_status not in {
                        "COD_PENDING",
                        "PENDING",
                    }:
                        messages.error(
                            request,
                            "This COD order is not in a confirmable payment state."
                        )
                        return redirect("view_orders")

                    # Get order items.
                    items = list(
                        order.items
                        .select_related("product")
                        .order_by("product_id")
                    )

                    if not items:
                        messages.error(
                            request,
                            "Cannot confirm an order without products."
                        )
                        return redirect("view_orders")

                    product_ids = [
                        item.product_id
                        for item in items
                    ]

                    # Lock products in stable order.
                    locked_products = {
                        product.id: product
                        for product in (
                            Product.objects
                            .select_for_update()
                            .filter(id__in=product_ids)
                            .order_by("id")
                        )
                    }

                    # Aggregate quantities.
                    required_quantities = {}

                    for item in items:
                        required_quantities[item.product_id] = (
                            required_quantities.get(
                                item.product_id, 0
                            ) + item.quantity
                        )

                    # Validate stock.
                    insufficient = []

                    for product_id, required_qty in (
                        required_quantities.items()
                    ):
                        product = locked_products.get(product_id)

                        if product is None:
                            insufficient.append(
                                f"Product #{product_id} unavailable"
                            )
                            continue

                        if product.stock < required_qty:
                            insufficient.append(
                                f"{product.product_name}: "
                                f"only {product.stock} available, "
                                f"{required_qty} ordered"
                            )

                    if insufficient:
                        messages.error(
                            request,
                            "Cannot confirm COD order. Insufficient stock: "
                            + "; ".join(insufficient)
                        )
                        return redirect("view_orders")

                    # Deduct stock once.
                    for product_id, required_qty in (
                        required_quantities.items()
                    ):
                        product = locked_products[product_id]
                        product.stock -= required_qty
                        product.save(update_fields=["stock"])

                    order.payment_status = "COD_PENDING"

                should_create_shipment = True

            # ======================================
            # CANCEL ORDER
            # ======================================

            if new_status == "CANCELLED":

                # Restore stock for any confirmed order.
                # Stock was already deducted for both COD and prepaid.
                if order.status == "CONFIRMED":
                    items = list(
                        order.items
                        .select_related("product")
                        .order_by("product_id")
                    )

                    # Aggregate quantities if a product appears
                    # in multiple order items.
                    restore_quantities = {}

                    for item in items:
                        restore_quantities[item.product_id] = (
                            restore_quantities.get(item.product_id, 0)
                            + item.quantity
                        )

                    # Lock products in a stable order.
                    locked_products = {
                        product.id: product
                        for product in (
                            Product.objects
                            .select_for_update()
                            .filter(id__in=restore_quantities.keys())
                            .order_by("id")
                        )
                    }

                    # Restore stock.
                    for product_id, quantity in restore_quantities.items():
                        product = locked_products.get(product_id)

                        if product:
                            product.stock += quantity
                            product.save(update_fields=["stock"])

            # ======================================
            # SAVE ORDER
            # ======================================

            order.status = new_status

            update_fields = [
                "status",
                "updated_at",
            ]

            if (
                new_status == "CONFIRMED"
                and order.payment_method == "COD"
            ):
                update_fields.append("payment_status")

            order.save(update_fields=update_fields)

            # Cross-desk sync: Desk 10 (EditionSerial) on CONFIRMED & Desk 11 (ReturnRequest) on CANCELLED
            try:
                if new_status == "CONFIRMED":
                    _sync_edition_serials_for_order(order)
                elif new_status == "CANCELLED":
                    _sync_return_and_release_editions(order, reason="Cancelled via Admin Orders")
            except Exception:
                logger.warning("Cross-desk Edition/Return sync skipped for order %s", order.order_number)

    except Order.DoesNotExist:
        messages.error(
            request,
            "Order not found."
        )
        return redirect("view_orders")

    except Exception:
        logger.exception(
            "Failed to update order status for order id %s",
            id
        )
        messages.error(
            request,
            "Unable to update order status. Check server logs."
        )
        return redirect("view_orders")

    # ==========================================
    # STEP 5: CREATE SHIPROCKET ORDER
    # ==========================================

    if should_create_shipment:
        try:
            order.refresh_from_db()

            success = create_shiprocket_order(order)

            if success:
                messages.success(
                    request,
                    "Order confirmed and Shiprocket order created successfully."
                )
            else:
                messages.warning(
                    request,
                    "Order confirmed, but Shiprocket order creation failed. "
                    "Check shipment error details."
                )

        except Exception:
            logger.exception(
                "Shiprocket creation failed for order %s",
                order.order_number
            )
            messages.warning(
                request,
                "Order confirmed, but Shiprocket integration failed."
            )

    # ==========================================
    # STEP 6: CUSTOMER EMAIL
    # ==========================================

    customer_email = order.customer.email

    if not customer_email:
        messages.warning(
            request,
            "Order status updated, but customer has no email address."
        )
        return redirect("view_orders")

    subject_text, message_text = ORDER_STATUS_EMAILS[new_status]

    payment_note = (
        "\nPayment Method: Cash on Delivery"
        "\nPayment Status: Pay on delivery"
        if order.payment_method == "COD"
        else "\nPayment Method: Prepaid"
        "\nPayment Status: Paid"
    )

    body = f"""
Hello {getattr(order.customer, 'name', '') or 'Customer'},

{message_text}

Order Number: {order.order_number}
Order Total: ₹{order.total_amount}
Current Status: {order.get_status_display()}
{payment_note}

Thank you for choosing UNCOMMEN.

Regards,
UNCOMMEN Team
    """.strip()

    try:
        _send_brevo_email(
            customer_email,
            f"UNCOMMEN | {subject_text}",
            body
        )

        messages.success(
            request,
            f"Order status updated. Email submitted to Brevo for {customer_email}."
        )

    except Exception:
        logger.exception(
            "Failed to send order status email through Brevo"
        )
        messages.warning(
            request,
            "Order status updated, but the email could not be sent."
        )

    return redirect("view_orders")

@admin_required
def test_email(request):
    try:
        sent = send_mail(
            subject="Render Email Test",
            message="Testing email from Django on Render.",
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[settings.EMAIL_HOST_USER],
            fail_silently=False,
        )
        return JsonResponse({"sent": sent})
    except Exception as exc:
        logger.exception("Email test failed")
        return JsonResponse({"error": type(exc).__name__, "message": str(exc)}, status=500)


# =============================================================================
# 9. FEEDBACK
# =============================================================================

@admin_required
def admin_feedback(request):
    
    if not request.session.get("admin"):
        return redirect("admin_login")

    feedbacks = Feedback.objects.select_related(
        "customer",
        "product"
    ).order_by("-created_at")

    stats = Feedback.objects.aggregate(
        total=Count("id"),
        average=Avg("rating"),
    )

    five_star_count = Feedback.objects.filter(
        rating=5
    ).count()

    return render(
        request,
        "admin_panel/feedback_list.html",
        {
            "feedbacks": feedbacks,
            "total_feedback": stats["total"] or 0,
            "average_rating": round(stats["average"] or 0, 1),
            "five_star_count": five_star_count,
        }
    )


@require_POST
def add_feedback(request, order_number, product_id):
    customer = get_logged_in_customer(request)
    if not customer:
        messages.error(request, "Please log in to submit feedback.")
        return redirect("login")

    # The order must belong to this customer and be delivered.
    order = get_object_or_404(Order, order_number=order_number, customer=customer, status="DELIVERED")
    product = get_object_or_404(Product, pk=product_id)

    if not order.items.filter(product=product).exists():
        messages.error(request, "This product does not belong to this order.")
        return redirect("my_orders")

    comment = request.POST.get("comment", "").strip()
    try:
        rating = int(request.POST.get("rating", ""))
    except (TypeError, ValueError):
        rating = 0

    if rating not in range(1, 6):
        messages.error(request, "Please select a rating from 1 to 5.")
        return redirect("my_orders")
    if not comment:
        messages.error(request, "Please enter a feedback comment.")
        return redirect("my_orders")
    if len(comment) > 1000:
        messages.error(request, "Feedback must be 1000 characters or fewer.")
        return redirect("my_orders")

    _, created = Feedback.objects.get_or_create(
        customer=customer,
        product=product,
        order_number=order.order_number,
        defaults={"rating": rating, "comment": comment},
    )

    if created:
        messages.success(request, "Thank you! Your feedback has been submitted.")
    else:
        messages.info(request, "You have already submitted feedback for this product and order.")
    return redirect("my_orders")


@require_POST
def delete_feedback(request, feedback_id):
    customer = get_logged_in_customer(request)
    if not customer:
        messages.error(request, "Please log in first.")
        return redirect("login")

    get_object_or_404(Feedback, pk=feedback_id, customer=customer).delete()
    messages.success(request, "Your feedback has been deleted.")
    return redirect("my_orders")


# =============================================================================
# 10. PURCHASING
# =============================================================================

def money(value):
    return Decimal(str(value or "0")).quantize(CENT, rounding=ROUND_HALF_UP)


def dec(value, label, default="0"):
    """Parse a Decimal from form input, raising ValueError with a friendly message."""
    try:
        result = Decimal(str(value if value not in (None, "") else default))
    except (InvalidOperation, TypeError, ValueError):
        raise ValueError(f"Enter a valid {label}.")
    if not result.is_finite():
        raise ValueError(f"Enter a valid {label}.")
    return result


def _temp_number(prefix):
    """Unique placeholder number, replaced by _finish_number once the row has an id."""
    return f"{prefix}-{timezone.localdate():%Y%m%d}-{secrets.token_hex(5).upper()}"


def _finish_number(obj, prefix, field):
    """Final, human-friendly number such as UNPO-20261108-00042."""
    setattr(obj, field, f"{prefix}-{timezone.localdate():%Y%m%d}-{obj.pk:05d}")
    obj.save(update_fields=[field])


def _active_supplier(request):
    try:
        supplier = Supplier.objects.filter(pk=request.POST.get("supplier"), is_active=True).first()
    except (TypeError, ValueError):
        supplier = None
    if supplier is None:
        raise ValueError("Please select a valid supplier.")
    return supplier


def _product_category():
    category, _ = Category.objects.get_or_create(
        section="RARE",
        category_name="Purchase Entries",
        defaults={"description": "Products created through purchasing"},
    )
    return category


def _snapshot_supplier(supplier, order):
    """Copy the supplier's addresses onto the PO so later supplier edits don't change old orders."""
    order.billing_address = supplier.billing_address or ""
    order.shipping_address = supplier.shipping_address or supplier.billing_address or ""
    order.shipping_city = supplier.shipping_city or supplier.billing_city or ""
    order.shipping_state = supplier.shipping_state or supplier.billing_state or ""
    order.shipping_postal_code = supplier.shipping_postal_code or supplier.billing_postal_code or ""


def _refresh_po_payment_status(order):
    """Recalculate a purchase order's payment status from its vendor bills."""
    bills = VendorBill.objects.filter(purchase_order_id=order.pk).exclude(status=VendorBill.Status.CANCELLED)

    if bills.exists() and not bills.exclude(status=VendorBill.Status.PAID).exists():
        status = PurchaseOrder.PaymentStatus.PAID
    elif bills.filter(amount_paid__gt=0).exists():
        status = PurchaseOrder.PaymentStatus.PARTIAL
    else:
        status = PurchaseOrder.PaymentStatus.UNPAID

    order.payment_status = status
    order.save(update_fields=["payment_status", "updated_at"])


def purchasing_dashboard_context():
    """
    Extra context for the purchasing modals (suppliers, receipts, bills, payments, JSON payloads).
    Merge it into a view's context with: context.update(purchasing_dashboard_context())
    """
    open_po_lines = (
        PurchaseOrderLine.objects
        .filter(purchase_order__status__in=["draft", "submitted", "approved", "sent", "partial"])
        .order_by("purchase_order_id", "id")
        .values(
            "id",
            "purchase_order_id",
            "product__product_name",
            "quantity",
            "received_quantity",
        )
        .iterator(chunk_size=500)
    )

    return {
        "suppliers": Supplier.objects.order_by("company_name"),
        "purchase_orders": (
            PurchaseOrder.objects.select_related("supplier")
            .prefetch_related("lines__product")
            .order_by("-created_at")[:100]
        ),
        "goods_receipts": (
            GoodsReceipt.objects.select_related("supplier", "purchase_order").order_by("-created_at")[:50]
        ),
        "vendor_bills": (
            VendorBill.objects.select_related("supplier", "purchase_order").order_by("-created_at")[:50]
        ),
        "vendor_payments": VendorPayment.objects.select_related("supplier").order_by("-created_at")[:50],
        "procurement_products": [
            {"id": product_id, "name": name}
            for product_id, name in (
                Product.objects.order_by("product_name")
                .values_list("pk", "product_name")
            )
        ],
        "procurement_categories": [
            {"id": category_id, "name": name, "section": section}
            for category_id, name, section in (
                Category.objects.order_by("category_name")
                .values_list("pk", "category_name", "section")
            )
        ],
        "procurement_po_lines": [
            {
                "id": line["id"],
                "po_id": line["purchase_order_id"],
                "product": line["product__product_name"],
                "ordered": str(line["quantity"]),
                "received": str(line["received_quantity"]),
                "remaining": str(line["quantity"] - line["received_quantity"]),
            }
            for line in open_po_lines
        ],
        "procurement_bills": [
            {
                "id": bill["id"],
                "supplier_id": bill["supplier_id"],
                "number": bill["bill_number"],
                "invoice": bill["supplier_invoice_number"],
                "due": str(bill["amount_due"]),
            }
            for bill in (
                VendorBill.objects.exclude(status="cancelled")
                .order_by("-id")
                .values(
                    "id",
                    "supplier_id",
                    "bill_number",
                    "supplier_invoice_number",
                    "amount_due",
                )[:200]
            )
        ],
    }


# ---- Purchase order list ----------------------------------------------------

@admin_required
@finance_required
def purchases(request):
    purchase_orders = PurchaseOrder.objects.select_related("supplier").order_by("-created_at")
    Status = PurchaseOrder.Status

    return render(request, "admin_panel/purchases.html", {
        "admin": request.admin_user,
        "purchase_orders": purchase_orders,
        "purchase_status_choices": Status.choices,
        "total_orders": purchase_orders.count(),
        "pending_orders": purchase_orders.filter(
            status__in=[Status.SUBMITTED, Status.APPROVED, Status.SENT, Status.PARTIAL]
        ).count(),
        "received_orders": purchase_orders.filter(status=Status.RECEIVED).count(),
        "cancelled_orders": purchase_orders.filter(status=Status.CANCELLED).count(),
        "total_amount": purchase_orders.aggregate(total=Sum("grand_total"))["total"] or ZERO,
    })


# ---- Suppliers ---------------------------------------------------------------

SUPPLIER_TEXT_FIELDS = (
    "contact_person", "email", "phone", "alternate_phone", "website",
    "gstin", "pan_number", "tax_registration_type",
    "billing_address", "billing_city", "billing_state", "billing_state_code",
    "billing_postal_code", "billing_country",
    "shipping_address", "shipping_city", "shipping_state", "shipping_postal_code", "shipping_country",
    "bank_name", "bank_account_name", "bank_account_number", "bank_ifsc", "bank_branch",
    "notes",
)
SUPPLIER_UPPERCASE = {"gstin", "pan_number", "bank_ifsc"}
SUPPLIER_DEFAULTS = {
    "tax_registration_type": "registered",
    "billing_country": "India",
    "shipping_country": "India",
}


def _supplier_data(post, partial=False):
    """
    Cleaned supplier fields from a form post.
    partial=True (used for updates) only includes fields that were actually submitted.
    """
    data = {}
    for field in SUPPLIER_TEXT_FIELDS:
        if partial and field not in post:
            continue
        value = post.get(field, "").strip() or SUPPLIER_DEFAULTS.get(field, "")
        data[field] = value.upper() if field in SUPPLIER_UPPERCASE else value

    if not partial or "payment_terms_days" in post:
        data["payment_terms_days"] = int(dec(post.get("payment_terms_days"), "payment terms", "30"))
    if not partial or "credit_limit" in post:
        data["credit_limit"] = money(dec(post.get("credit_limit"), "credit limit"))
    if not partial or "opening_balance" in post:
        data["opening_balance"] = money(dec(post.get("opening_balance"), "opening balance"))
    return data


@require_POST
@finance_required
def supplier_create(request):
    try:
        with transaction.atomic():
            company = request.POST.get("company_name", "").strip()
            if not company:
                raise ValueError("Supplier company name is required.")

            code = (
                request.POST.get("supplier_code", "").strip()
                or f"SUP-{timezone.localdate():%y%m%d}-{secrets.token_hex(2).upper()}"
            )
            if Supplier.objects.filter(supplier_code=code).exists():
                raise ValueError("Supplier code already exists.")

            sup_data = _supplier_data(request.POST)
            if sup_data.get("bank_account_number"):
                try:
                    sup_data["bank_account_number"] = encrypt_field(sup_data["bank_account_number"])[:50]
                except Exception:
                    pass
            Supplier.objects.create(
                supplier_code=code,
                company_name=company,
                **sup_data,
            )
        messages.success(request, "Supplier saved successfully.")

    except (ValueError, InvalidOperation) as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Supplier creation failed")
        messages.error(request, "Could not save supplier. Check the server log.")

    return redirect("admin_index")


@require_POST
@finance_required
def supplier_update(request, supplier_id):
    supplier = get_object_or_404(Supplier, pk=supplier_id)

    try:
        company = request.POST.get("company_name", "").strip()
        if not company:
            raise ValueError("Supplier company name is required.")

        supplier.company_name = company
        for field, value in _supplier_data(request.POST, partial=True).items():
            setattr(supplier, field, value)
        supplier.save()
        messages.success(request, "Supplier updated successfully.")

    except (ValueError, InvalidOperation) as exc:
        messages.error(request, str(exc))

    return redirect("admin_index")


@require_POST
@finance_required
def supplier_toggle(request, supplier_id):
    supplier = get_object_or_404(Supplier, pk=supplier_id)
    supplier.is_active = not supplier.is_active
    supplier.save(update_fields=["is_active", "updated_at"])

    messages.success(
        request,
        f"{supplier.company_name} {'activated' if supplier.is_active else 'deactivated'}.",
    )
    return redirect("admin_index")


# ---- Purchase orders ----------------------------------------------------------

@require_POST
@finance_required
@transaction.atomic
def create_purchase_order(request):
    """Quick create: an empty PO for the chosen supplier, with the supplier's addresses snapshotted."""
    try:
        supplier = _active_supplier(request)
    except ValueError as exc:
        messages.error(request, str(exc))
        return redirect("purchases")

    order = PurchaseOrder(
        po_number=_temp_number("TEMPPO"),
        supplier=supplier,
        order_date=timezone.localdate(),
    )
    _snapshot_supplier(supplier, order)
    order.save()
    _finish_number(order, "UNPO", "po_number")

    messages.success(request, f"Purchase Order {order.po_number} created successfully.")
    return redirect("purchases")


@require_POST
@finance_required
def purchase_order_create(request):
    """Full create: PO header, product lines (existing or new products) and calculated totals."""
    try:
        with transaction.atomic():
            supplier = _active_supplier(request)

            status = request.POST.get("status", PurchaseOrder.Status.DRAFT)
            if status not in PurchaseOrder.Status.values:
                raise ValueError("Invalid purchase order status.")

            discount_type = request.POST.get("discount_type", "fixed")
            if discount_type not in ("fixed", "percent"):
                raise ValueError("Invalid order discount type.")

            discount_value = dec(request.POST.get("discount_value"), "order discount")
            shipping = dec(request.POST.get("shipping_cost"), "shipping cost")
            other = dec(request.POST.get("other_charges"), "other charges")
            adjustment = dec(request.POST.get("adjustment_amount"), "adjustment")

            if min(shipping, other, discount_value) < 0:
                raise ValueError("Discount, shipping and other charges cannot be negative.")
            if discount_type == "percent" and discount_value > 100:
                raise ValueError("Order discount cannot exceed 100%.")

            post = request.POST
            order = PurchaseOrder(
                po_number=_temp_number("TEMPPO"),
                supplier=supplier,
                order_date=post.get("order_date") or timezone.localdate(),
                expected_delivery_date=post.get("expected_delivery_date") or None,
                validity_date=post.get("validity_date") or None,
                status=status,
                reference_number=post.get("reference_number", "").strip(),
                destination_warehouse=post.get("destination_warehouse", "").strip(),
                delivery_method=post.get("delivery_method", "").strip(),
                place_of_supply=post.get("place_of_supply", "").strip(),
                is_interstate=post.get("is_interstate") == "true",
                prices_include_tax=post.get("prices_include_tax") == "true",
                currency=post.get("currency", "INR").strip().upper()[:3] or "INR",
                discount_type=discount_type,
                discount_value=discount_value,
                shipping_cost=shipping,
                other_charges=other,
                adjustment_amount=adjustment,
                terms_and_conditions=post.get("terms_and_conditions", "").strip(),
                internal_notes=post.get("internal_notes", "").strip(),
                supplier_notes=post.get("supplier_notes", "").strip(),
                created_by=str(request.session.get("admin")),
            )
            _snapshot_supplier(supplier, order)
            order.save()
            _finish_number(order, "UNPO", "po_number")

            product_ids = post.getlist("product_id[]")
            new_names = post.getlist("new_product_name[]")
            new_category_ids = post.getlist("new_product_category_id[]")
            quantities = post.getlist("quantity[]")
            prices = post.getlist("unit_price[]")
            discounts = post.getlist("discount_percent[]")
            gst_rates = post.getlist("gst_rate[]")
            descriptions = post.getlist("description[]")

            if not quantities or not (
                len(product_ids) == len(new_names) == len(new_category_ids)
                == len(quantities) == len(prices) == len(discounts) == len(gst_rates)
            ):
                raise ValueError("Purchase order line data is incomplete.")

            if len(descriptions) != len(quantities):
                descriptions = [""] * len(quantities)

            subtotal = line_discounts = taxable = cgst = sgst = igst = ZERO
            saved = 0
            category = None
            interstate = order.is_interstate

            for pid, new_name, new_cat_id, q_raw, p_raw, d_raw, g_raw, desc in zip(
                product_ids, new_names, new_category_ids, quantities, prices, discounts, gst_rates, descriptions
            ):
                if not pid and not new_name.strip():
                    continue

                # Existing product, or create a new one.
                if pid:
                    product = get_object_or_404(Product, pk=pid)
                else:
                    if new_cat_id:
                        category = get_object_or_404(Category, pk=new_cat_id)
                    elif category is None:
                        category = _product_category()
                    product = Product.objects.create(
                        category=category,
                        product_name=new_name.strip(),
                        price=money(dec(p_raw, "unit price")),
                        stock=0,
                        description=desc.strip() or "Created through purchasing",
                    )

                qty = dec(q_raw, "quantity")
                price = dec(p_raw, "unit price")
                disc = dec(d_raw, "line discount")
                gst = dec(g_raw, "GST rate")

                if qty <= 0 or price < 0 or not 0 <= disc <= 100 or not 0 <= gst <= 100:
                    raise ValueError(
                        f"Invalid quantity, price, discount or GST for {product.product_name}."
                    )

                # Line maths. When prices include tax, strip the tax out first so the
                # subtotal, discount and taxable value are all on the same (net) basis.
                base = qty * price
                if order.prices_include_tax and gst:
                    base = base / (1 + gst / 100)
                line_disc = base * disc / 100
                taxbase = base - line_disc
                line_tax = taxbase * gst / 100

                PurchaseOrderLine.objects.create(
                    purchase_order=order,
                    product=product,
                    description=desc.strip() or product.product_name,
                    quantity=qty,
                    unit_price=price,
                    discount_percent=disc,
                    gst_rate=gst,
                    cgst_rate=ZERO if interstate else gst / 2,
                    sgst_rate=ZERO if interstate else gst / 2,
                    igst_rate=gst if interstate else ZERO,
                )

                subtotal += base
                line_discounts += line_disc
                taxable += taxbase
                if interstate:
                    igst += line_tax
                else:
                    cgst += line_tax / 2
                    sgst += line_tax / 2
                saved += 1

            if not saved:
                raise ValueError("Add at least one product line.")

            order_discount = (
                taxable * discount_value / 100 if discount_type == "percent" else min(taxable, discount_value)
            )
            ratio = (taxable - order_discount) / taxable if taxable else ZERO

            order.subtotal = money(subtotal)
            order.discount_amount = money(line_discounts + order_discount)
            order.taxable_amount = money(taxable - order_discount)
            order.cgst_amount = money(cgst * ratio)
            order.sgst_amount = money(sgst * ratio)
            order.igst_amount = money(igst * ratio)
            order.total_tax = money(order.cgst_amount + order.sgst_amount + order.igst_amount)
            order.grand_total = money(order.taxable_amount + order.total_tax + shipping + other + adjustment)
            order.save()

        messages.success(request, f"Purchase order {order.po_number} created.")

    except (ValueError, InvalidOperation) as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Purchase order creation failed")
        messages.error(request, "Could not create purchase order. Check your model fields and server log.")

    return redirect("admin_index")


def _change_po_status(request, po_id, redirect_to):
    """Shared status-change logic for purchase orders."""
    new_status = request.POST.get("status", "").strip()
    if new_status not in PurchaseOrder.Status.values:
        messages.error(request, "Invalid purchase order status.")
        return redirect(redirect_to)

    with transaction.atomic():
        order = get_object_or_404(PurchaseOrder.objects.select_for_update(), pk=po_id)

        if order.status == new_status:
            messages.info(request, f"{order.po_number} already has this status.")
            return redirect(redirect_to)

        if (
            new_status == PurchaseOrder.Status.RECEIVED
            and order.lines.filter(received_quantity__lt=F("quantity")).exists()
        ):
            messages.error(
                request,
                "Record all received quantities through Goods Receipt "
                "before marking this PO fully received.",
            )
            return redirect(redirect_to)

        order.status = new_status
        if new_status == PurchaseOrder.Status.APPROVED:
            order.approved_by = str(request.session.get("admin", "Admin"))
            order.approved_at = timezone.now()
        elif new_status == PurchaseOrder.Status.SENT:
            order.sent_at = timezone.now()
        elif new_status == PurchaseOrder.Status.CANCELLED:
            order.cancelled_at = timezone.now()
            order.cancellation_reason = request.POST.get("cancellation_reason", "").strip()
        order.save()

    messages.success(request, f"{order.po_number} updated to {order.get_status_display()}.")
    return redirect(redirect_to)


@require_POST
@finance_required
def update_purchase_status(request, po_id):
    """Status change from the Purchases page."""
    return _change_po_status(request, po_id, "purchases")


@require_POST
@finance_required
def purchase_order_status_update(request, po_id):
    """Status change from the dashboard modals."""
    return _change_po_status(request, po_id, "admin_index")


# ---- Goods receipts -----------------------------------------------------------

@require_POST
@finance_required
def goods_receipt_create(request):
    try:
        with transaction.atomic():
            order = get_object_or_404(
                PurchaseOrder.objects.select_for_update().select_related("supplier"),
                pk=request.POST.get("purchase_order"),
            )

            if order.status in (PurchaseOrder.Status.CANCELLED, PurchaseOrder.Status.CLOSED):
                raise ValueError("Cannot receive goods for a cancelled or closed purchase order.")

            post = request.POST
            line_ids = post.getlist("po_line_id[]")
            receiveds = post.getlist("quantity_received[]")
            accepteds = post.getlist("quantity_accepted[]")
            rejecteds = post.getlist("quantity_rejected[]")

            if not line_ids or not (len(line_ids) == len(receiveds) == len(accepteds) == len(rejecteds)):
                raise ValueError("Receipt line data is incomplete.")

            receipt = GoodsReceipt.objects.create(
                receipt_number=_temp_number("TEMPGR"),
                purchase_order=order,
                supplier=order.supplier,
                receipt_date=post.get("receipt_date") or timezone.localdate(),
                supplier_delivery_note=post.get("supplier_delivery_note", "").strip(),
                carrier_name=post.get("carrier_name", "").strip(),
                tracking_number=post.get("tracking_number", "").strip(),
                warehouse=post.get("warehouse", "").strip() or order.destination_warehouse,
                status=GoodsReceipt.Status.RECEIVED,
                received_by=str(request.session.get("admin")),
                inspection_notes=post.get("inspection_notes", "").strip(),
                internal_notes=post.get("internal_notes", "").strip(),
            )
            _finish_number(receipt, "UNGR", "receipt_number")

            received_any = False

            for line_id, r_raw, a_raw, rej_raw in zip(line_ids, receiveds, accepteds, rejecteds):
                line = get_object_or_404(
                    PurchaseOrderLine.objects.select_for_update().select_related("product"),
                    pk=line_id,
                    purchase_order=order,
                )

                r = dec(r_raw, "received quantity")
                a = dec(a_raw, "accepted quantity")
                rej = dec(rej_raw, "rejected quantity")

                if r == 0 and a == 0 and rej == 0:
                    continue
                if r <= 0 or a < 0 or rej < 0 or a + rej != r:
                    raise ValueError("Received quantity must equal accepted plus rejected quantity.")
                if line.received_quantity + r > line.quantity:
                    raise ValueError(
                        f"Received quantity exceeds remaining PO quantity for {line.product.product_name}."
                    )

                GoodsReceiptLine.objects.create(
                    receipt=receipt,
                    purchase_order_line=line,
                    quantity_received=r,
                    quantity_accepted=a,
                    quantity_rejected=rej,
                    rejection_reason=post.get(f"rejection_reason_{line_id}", "").strip(),
                )

                line.received_quantity += r
                line.save(update_fields=["received_quantity"])

                # Accepted goods go into stock (stock is a whole-number field).
                if a:
                    if a != a.to_integral_value():
                        raise ValueError(
                            f"Accepted quantity for {line.product.product_name} must be a whole number."
                        )
                    Product.objects.filter(pk=line.product_id).update(stock=F("stock") + int(a))

                received_any = True

            if not received_any:
                raise ValueError("Enter at least one received quantity.")

            lines = list(order.lines.all())
            if all(l.received_quantity >= l.quantity for l in lines):
                order.status = PurchaseOrder.Status.RECEIVED
            elif any(l.received_quantity > 0 for l in lines):
                order.status = PurchaseOrder.Status.PARTIAL
            order.save(update_fields=["status", "updated_at"])

        messages.success(request, f"Goods receipt {receipt.receipt_number} saved.")

    except (ValueError, InvalidOperation) as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Goods receipt creation failed")
        messages.error(request, "Could not save goods receipt. Check the server log.")

    return redirect("admin_index")


# ---- Vendor bills ---------------------------------------------------------------

@require_POST
@finance_required
def vendor_bill_create(request):
    try:
        with transaction.atomic():
            post = request.POST
            supplier = _active_supplier(request)

            po_id = post.get("purchase_order") or None
            order = get_object_or_404(PurchaseOrder, pk=po_id, supplier=supplier) if po_id else None

            invoice_no = post.get("supplier_invoice_number", "").strip()
            if not invoice_no:
                raise ValueError("Supplier invoice number is required.")
            if VendorBill.objects.filter(supplier=supplier, supplier_invoice_number=invoice_no).exists():
                raise ValueError("This supplier invoice number already exists.")

            bill = VendorBill.objects.create(
                bill_number=_temp_number("TEMPBILL"),
                supplier=supplier,
                purchase_order=order,
                supplier_invoice_number=invoice_no,
                invoice_date=post.get("invoice_date") or timezone.localdate(),
                accounting_date=post.get("accounting_date") or timezone.localdate(),
                due_date=post.get("due_date") or None,
                status=VendorBill.Status.POSTED,
                currency=post.get("currency", "INR").strip().upper()[:3] or "INR",
                other_charges=money(dec(post.get("other_charges"), "other charges")),
                notes=post.get("notes", "").strip(),
                attachment=request.FILES.get("attachment"),
                created_by=str(request.session.get("admin")),
            )
            _finish_number(bill, "UNBILL", "bill_number")

            products = post.getlist("bill_product_id[]")
            quantities = post.getlist("bill_quantity[]")
            prices = post.getlist("bill_unit_price[]")
            discounts = post.getlist("bill_discount[]")
            cgsts = post.getlist("bill_cgst[]")
            sgsts = post.getlist("bill_sgst[]")
            igsts = post.getlist("bill_igst[]")
            po_lines = post.getlist("bill_po_line_id[]")

            arrays = [products, quantities, prices, discounts, cgsts, sgsts, igsts]
            if not products or len({len(x) for x in arrays}) != 1:
                raise ValueError("Vendor bill line data is incomplete.")

            subtotal = discount_total = taxable = cgst_total = sgst_total = igst_total = ZERO

            for i, (pid, qv, pv, dv, cv, sv, iv) in enumerate(zip(*arrays)):
                product = get_object_or_404(Product, pk=pid)

                qty = dec(qv, "bill quantity")
                price = dec(pv, "bill unit price")
                disc = dec(dv, "line discount")
                c = dec(cv, "CGST")
                s = dec(sv, "SGST")
                ig = dec(iv, "IGST")

                if qty <= 0 or price < 0 or min(disc, c, s, ig) < 0:
                    raise ValueError("Bill quantities and amounts must be valid.")

                line_sub = qty * price
                line_taxable = max(ZERO, line_sub - disc)
                line_total = line_taxable + c + s + ig

                po_line = None
                if i < len(po_lines) and po_lines[i]:
                    lookup = {"pk": po_lines[i], "product": product}
                    if order:
                        lookup["purchase_order"] = order
                    po_line = get_object_or_404(PurchaseOrderLine.objects.select_related("purchase_order"), **lookup)

                    if po_line.purchase_order.supplier_id != supplier.pk:
                        raise ValueError("Selected PO line does not belong to this supplier.")

                VendorBillLine.objects.create(
                    bill=bill,
                    product=product,
                    purchase_order_line=po_line,
                    description=product.product_name,
                    quantity=qty,
                    unit_price=price,
                    discount_amount=disc,
                    taxable_amount=line_taxable,
                    cgst_amount=c,
                    sgst_amount=s,
                    igst_amount=ig,
                    line_total=line_total,
                )

                subtotal += line_sub
                discount_total += disc
                taxable += line_taxable
                cgst_total += c
                sgst_total += s
                igst_total += ig

                if po_line:
                    po_line.billed_quantity += qty
                    po_line.save(update_fields=["billed_quantity"])

            bill.subtotal = money(subtotal)
            bill.discount_amount = money(discount_total)
            bill.taxable_amount = money(taxable)
            bill.cgst_amount = money(cgst_total)
            bill.sgst_amount = money(sgst_total)
            bill.igst_amount = money(igst_total)
            bill.grand_total = money(taxable + cgst_total + sgst_total + igst_total + bill.other_charges)
            bill.amount_paid = ZERO
            bill.amount_due = bill.grand_total
            bill.save()

            if order:
                _refresh_po_payment_status(order)

        messages.success(request, f"Vendor bill {bill.bill_number} posted.")

    except (ValueError, InvalidOperation) as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Vendor bill creation failed")
        messages.error(request, "Could not save vendor bill. Check the server log.")

    return redirect("admin_index")


# ---- Vendor payments --------------------------------------------------------------

@require_POST
@finance_required
def vendor_payment_create(request):
    try:
        with transaction.atomic():
            post = request.POST
            supplier = _active_supplier(request)

            amount = money(dec(post.get("amount"), "payment amount"))
            if amount <= 0:
                raise ValueError("Payment amount must be greater than zero.")

            method = post.get("method", VendorPayment.Method.BANK)
            if method not in VendorPayment.Method.values:
                raise ValueError("Invalid payment method.")

            bill_ids = post.getlist("bill_id[]")
            alloc_raw = post.getlist("allocation_amount[]")
            if len(bill_ids) != len(alloc_raw):
                raise ValueError("Payment allocation data is incomplete.")

            allocations = []
            for bid, raw in zip(bill_ids, alloc_raw):
                if not bid:
                    continue

                bill = get_object_or_404(
                    VendorBill.objects.select_for_update(), pk=bid, supplier=supplier
                )
                alloc = money(dec(raw, "allocation amount"))
                if alloc <= 0:
                    continue

                if bill.status == VendorBill.Status.CANCELLED or alloc > bill.amount_due:
                    raise ValueError(f"Allocation exceeds the outstanding amount for {bill.bill_number}.")

                allocations.append((bill, alloc))

            if sum((a for _, a in allocations), ZERO) > amount:
                raise ValueError("Allocated amount cannot exceed payment amount.")

            payment = VendorPayment.objects.create(
                payment_number=_temp_number("TEMPPAY"),
                supplier=supplier,
                payment_date=post.get("payment_date") or timezone.localdate(),
                amount=amount,
                method=method,
                status=VendorPayment.Status.POSTED,
                transaction_reference=post.get("transaction_reference", "").strip(),
                bank_name=post.get("bank_name", "").strip(),
                cheque_number=post.get("cheque_number", "").strip(),
                notes=post.get("notes", "").strip(),
                created_by=str(request.session.get("admin")),
            )
            _finish_number(payment, "UNPAY", "payment_number")

            for bill, alloc in allocations:
                VendorPaymentAllocation.objects.create(payment=payment, bill=bill, amount_allocated=alloc)

                bill.amount_paid = money(bill.amount_paid + alloc)
                bill.amount_due = max(ZERO, money(bill.grand_total - bill.amount_paid))
                bill.status = VendorBill.Status.PAID if bill.amount_due == 0 else VendorBill.Status.PARTIAL
                bill.save(update_fields=["amount_paid", "amount_due", "status", "updated_at"])

                if bill.purchase_order_id:
                    _refresh_po_payment_status(bill.purchase_order)

        messages.success(request, f"Payment {payment.payment_number} recorded.")

    except (ValueError, InvalidOperation) as exc:
        messages.error(request, str(exc))
    except Exception:
        logger.exception("Vendor payment creation failed")
        messages.error(request, "Could not record vendor payment. Check the server log.")

    return redirect("admin_index")
# ERP Desk API section — add to the existing views.py with its model/import definitions\n
# =============================================================================
# 11. ERP DESK APIs — separate datasets for each dashboard
# =============================================================================
from django.views.decorators.http import require_GET


@require_POST
def admin_hsn_apply(request):
    """Apply an auto-fetched official HSN code and GST rate directly to a Product."""
    denied = _admin_or_401(request)
    if denied:
        return denied
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        product = get_object_or_404(Product, pk=body.get("product_id"))
        hsn = str(body.get("hsn_code", "")).strip()
        rate = Decimal(str(body.get("gst_rate", "18")))
        if not hsn or len(hsn) < 4:
            return JsonResponse({"success": False, "message": "Valid 4 or 6-digit HSN required."}, status=400)
        product.hsn_code = hsn
        product.gst_rate = rate
        product.save(update_fields=["hsn_code", "gst_rate"])
        return JsonResponse({
            "success": True,
            "product": product.product_name,
            "hsn_code": hsn,
            "gst_rate": float(rate),
        })
    except Exception as exc:
        return JsonResponse({"success": False, "message": str(exc)}, status=400)


@require_GET
def admin_desk_settlement(request):
    """Unified B2C (Razorpay + COD) and B2B (Manufacturer VendorBills + MSME 45d) Settlement Desk."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    # --- B2C: Razorpay & COD ---
    qs = Payment.objects.select_related("order", "order__customer").order_by("-created_at")
    paid = qs.filter(status__iexact="PAID")
    pending = qs.filter(status__in=["CREATED", "PENDING"])
    failed = qs.filter(status__iexact="FAILED")

    total_paid = paid.aggregate(v=Sum("amount"))["v"] or ZERO
    total_pending = pending.aggregate(v=Sum("amount"))["v"] or ZERO
    rzp_fee_rate = Decimal("0.0236")
    rzp_fee_est = money(total_paid * rzp_fee_rate)
    rzp_itc_est = money(rzp_fee_est - (rzp_fee_est / Decimal("1.18")))
    net_bank_est = money(total_paid - rzp_fee_est)

    cod_pending_qs = Order.objects.filter(payment_method__iexact="COD").exclude(status__in=CANCELLED)
    cod_pending_amt = cod_pending_qs.aggregate(v=Sum("total_amount"))["v"] or ZERO

    b2c_rows = []
    for p in qs[:100]:
        fee = money(p.amount * rzp_fee_rate) if (p.status or "").upper() == "PAID" else ZERO
        try:
            inv = p.order.tax_invoice
            inv_url = inv.pdf.url if inv and inv.pdf else ""
        except Exception:
            inv_url = ""
        b2c_rows.append({
            "payment_id": p.razorpay_payment_id or "",
            "razorpay_order_id": p.razorpay_order_id,
            "order": p.order.order_number,
            "customer": getattr(p.order.customer, "name", "") if p.order.customer else "",
            "date": timezone.localtime(p.created_at).strftime("%d %b %Y"),
            "amount": _f(p.amount),
            "fee_est": _f(fee),
            "net_payout_est": _f(p.amount - fee),
            "status": p.status,
            "refund_status": p.refund_status,
            "invoice_url": inv_url,
        })

    # --- B2B: Manufacturer Payables (VendorBill) ---
    today = timezone.localdate()
    bills_qs = VendorBill.objects.select_related("supplier").exclude(status="cancelled").order_by("-invoice_date", "-id")
    b2b_billed = bills_qs.aggregate(v=Sum("grand_total"))["v"] or ZERO
    b2b_paid = bills_qs.aggregate(v=Sum("amount_paid"))["v"] or ZERO
    b2b_due = bills_qs.aggregate(v=Sum("amount_due"))["v"] or ZERO
    b2b_itc = sum(((b.cgst_amount or ZERO) + (b.sgst_amount or ZERO) + (b.igst_amount or ZERO) for b in bills_qs), ZERO)

    b2b_rows = []
    msme_overdue = 0
    vault_files = []
    for b in bills_qs[:100]:
        days_open = (today - b.invoice_date).days if b.invoice_date else 0
        is_overdue_45 = b.amount_due > 0 and days_open > 45
        if is_overdue_45:
            msme_overdue += 1
        gst_sum = (b.cgst_amount or ZERO) + (b.sgst_amount or ZERO) + (b.igst_amount or ZERO)
        att_url = b.attachment.url if b.attachment else ""
        b2b_rows.append({
            "id": b.id,
            "bill_number": b.bill_number,
            "supplier": b.supplier.company_name,
            "gstin": b.supplier.gstin or "—",
            "invoice_no": b.supplier_invoice_number,
            "invoice_date": b.invoice_date.isoformat() if b.invoice_date else "",
            "due_date": b.due_date.isoformat() if b.due_date else "",
            "days_open": days_open,
            "msme_alert": is_overdue_45,
            "taxable": _f(b.taxable_amount),
            "gst_total": _f(gst_sum),
            "grand_total": _f(b.grand_total),
            "amount_paid": _f(b.amount_paid),
            "amount_due": _f(b.amount_due),
            "status": b.get_status_display(),
            "attachment_url": att_url,
        })
        if att_url:
            vault_files.append({
                "type": "B2B Vendor Bill",
                "ref": f"{b.bill_number} ({b.supplier.company_name})",
                "date": b.invoice_date.isoformat() if b.invoice_date else "",
                "amount": _f(b.grand_total),
                "url": att_url,
            })

    for inv in TaxInvoice.objects.select_related("order").exclude(pdf="").order_by("-created_at")[:50]:
        vault_files.append({
            "type": "B2C Tax Invoice",
            "ref": f"{inv.invoice_number} ({inv.order.order_number})",
            "date": timezone.localtime(inv.created_at).strftime("%Y-%m-%d"),
            "amount": _f(inv.order.total_amount),
            "url": inv.pdf.url,
        })

    return JsonResponse({
        "metrics": {
            "captured_amount": _f(total_paid),
            "captured_count": paid.count(),
            "razorpay_fee_est": _f(rzp_fee_est),
            "razorpay_itc_est": _f(rzp_itc_est),
            "net_bank_est": _f(net_bank_est),
            "pending_amount": _f(total_pending),
            "pending_count": pending.count(),
            "failed_count": failed.count(),
            "cod_pending_amount": _f(cod_pending_amt),
            "cod_pending_count": cod_pending_qs.count(),
        },
        "b2b_metrics": {
            "total_billed": _f(b2b_billed),
            "total_paid": _f(b2b_paid),
            "total_due": _f(b2b_due),
            "total_gst_itc": _f(b2b_itc),
            "msme_overdue_count": msme_overdue,
        },
        "payments": b2c_rows,
        "b2b_bills": b2b_rows,
        "vault_files": vault_files,
        "message": "B2C Razorpay fees are calculated at 2.36% (2% + 18% GST). B2B payables pull live from VendorBill records with MSME Section 43B(h) 45-day ageing.",
    })


# Indian state/UT names used to recover the delivery state from the current
# Order.shipping_address text snapshot. Longest names are checked first.
_INDIA_STATE_ALIASES = {
    "Andaman and Nicobar Islands": ("andaman and nicobar islands", "andaman & nicobar islands"),
    "Andhra Pradesh": ("andhra pradesh", "andhra"),
    "Arunachal Pradesh": ("arunachal pradesh",),
    "Assam": ("assam",),
    "Bihar": ("bihar",),
    "Chandigarh": ("chandigarh",),
    "Chhattisgarh": ("chhattisgarh", "chattisgarh"),
    "Dadra and Nagar Haveli and Daman and Diu": (
        "dadra and nagar haveli and daman and diu", "dadra and nagar haveli", "daman and diu"
    ),
    "Delhi": ("delhi", "new delhi"),
    "Goa": ("goa",),
    "Gujarat": ("gujarat",),
    "Haryana": ("haryana",),
    "Himachal Pradesh": ("himachal pradesh",),
    "Jammu and Kashmir": ("jammu and kashmir", "jammu & kashmir"),
    "Jharkhand": ("jharkhand",),
    "Karnataka": ("karnataka",),
    "Kerala": ("kerala",),
    "Ladakh": ("ladakh",),
    "Lakshadweep": ("lakshadweep",),
    "Madhya Pradesh": ("madhya pradesh",),
    "Maharashtra": ("maharashtra",),
    "Manipur": ("manipur",),
    "Meghalaya": ("meghalaya",),
    "Mizoram": ("mizoram",),
    "Nagaland": ("nagaland",),
    "Odisha": ("odisha", "orissa"),
    "Puducherry": ("puducherry", "pondicherry"),
    "Punjab": ("punjab",),
    "Rajasthan": ("rajasthan",),
    "Sikkim": ("sikkim",),
    "Tamil Nadu": ("tamil nadu",),
    "Telangana": ("telangana",),
    "Tripura": ("tripura",),
    "Uttar Pradesh": ("uttar pradesh",),
    "Uttarakhand": ("uttarakhand", "uttaranchal"),
    "West Bengal": ("west bengal",),
}


def _state_from_shipping_address(address):
    """Best-effort state extraction from the saved shipping-address snapshot."""
    value = " ".join(str(address or "").lower().replace("&", " and ").split())
    if not value:
        return "Unknown"
    candidates = sorted(
        ((alias, state) for state, aliases in _INDIA_STATE_ALIASES.items() for alias in aliases),
        key=lambda item: len(item[0]), reverse=True,
    )
    for alias, state in candidates:
        if re.search(r"(?<![a-z])" + re.escape(alias) + r"(?![a-z])", value):
            return state
    return "Unknown"


@require_GET
def admin_desk_rto(request):
    """List every RTO shipment and rank states by cancelled/returned COD orders."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    shipments = ShiprocketShipment.objects.select_related("order", "order__customer").order_by("-updated_at")
    rto_shipments = shipments.filter(status__iexact="RTO")
    delivered = shipments.filter(status__iexact="DELIVERED")
    cancelled = Order.objects.filter(status__iexact="CANCELLED")

    # COD orders may remain COD_PENDING; Payment.status=PAID is not required.
    cod_orders = Order.objects.filter(payment_method__iexact="COD").order_by("-created_at")
    rto_order_ids = set(rto_shipments.values_list("order_id", flat=True))
    state_totals = defaultdict(lambda: {
        "state": "", "cod_orders": 0, "cancelled_cod": 0,
        "rto_cod": 0, "affected_cod": 0, "affected_value": ZERO,
    })
    unknown_state_orders = 0

    for order in cod_orders.iterator():
        state = _state_from_shipping_address(order.shipping_address)
        if state == "Unknown":
            unknown_state_orders += 1
        row = state_totals[state]
        row["state"] = state
        row["cod_orders"] += 1
        is_cancelled = (order.status or "").upper() == "CANCELLED"
        is_rto = order.id in rto_order_ids
        if is_cancelled:
            row["cancelled_cod"] += 1
        if is_rto:
            row["rto_cod"] += 1
        if is_cancelled or is_rto:
            row["affected_cod"] += 1
            row["affected_value"] += order.total_amount or ZERO

    state_rows = []
    for row in state_totals.values():
        row["affected_rate"] = round(row["affected_cod"] / row["cod_orders"] * 100, 2) if row["cod_orders"] else 0
        row["affected_value"] = _f(row["affected_value"])
        state_rows.append(row)
    state_rows.sort(key=lambda row: (-row["affected_cod"], -row["cod_orders"], row["state"]))

    # No [:100] limit: return the complete RTO shipment list.
    rto_rows = []
    for sh in rto_shipments:
        order = sh.order
        rto_rows.append({
            "order": order.order_number,
            "customer": getattr(order.customer, "name", "") if order.customer else "",
            "state": _state_from_shipping_address(order.shipping_address),
            "shipment_status": sh.status,
            "label": sh.current_status_label or sh.get_status_display(),
            "awb": sh.awb_code or "",
            "updated": timezone.localtime(sh.updated_at).strftime("%d %b %Y"),
            "tracking_url": sh.tracking_url or "",
            "amount": _f(order.total_amount or ZERO),
            "payment_method": getattr(order, "payment_method", "") or "",
        })

    total_shipments = shipments.count()
    top_state = state_rows[0] if state_rows else None
    return JsonResponse({
        "metrics": {
            "shipments": total_shipments,
            "rto_count": rto_shipments.count(),
            "delivered_count": delivered.count(),
            "cancelled_orders": cancelled.count(),
            "rto_rate": round(rto_shipments.count() / total_shipments * 100, 2) if total_shipments else 0,
            "rto_order_value": _f(sum(
                (
                    amount or ZERO
                    for amount in Order.objects.filter(
                        id__in=rto_order_ids
                    ).values_list("total_amount", flat=True)
                ),
                ZERO,
            )),
            "cod_orders": cod_orders.count(),
            "cancelled_or_rto_cod": sum(row["affected_cod"] for row in state_rows),
            "unknown_state_orders": unknown_state_orders,
            "top_affected_cod_state": top_state["state"] if top_state else "—",
            "top_affected_cod_count": top_state["affected_cod"] if top_state else 0,
        },
        "state_wise_cod": state_rows,
        "rto_shipments": rto_rows,
        "refunds_recorded": False,
        "state_source": "State is extracted from the saved Order.shipping_address snapshot; unmatched addresses are grouped as Unknown.",
        "message": "State ranking counts COD orders that are cancelled or have an RTO Shiprocket shipment. The RTO list includes every shipment currently marked RTO.",
    })

@require_GET
def admin_desk_sales(request):
    """Sales & Break-even ROAS: aligns Net Revenue (ex-GST) and pulls OperatingExpense for live Actual ROAS."""
    denied = _admin_or_401(request)
    if denied:
        return denied
    ctx = _ctx()
    orders = Order.objects.prefetch_related("items__product").order_by("-created_at")
    paid_ids = list(orders.filter(payments__status__iexact="PAID").values_list("id", flat=True).distinct())
    sales_orders = orders.filter(id__in=paid_ids).exclude(status__in=CANCELLED).distinct()

    gross_sales = ZERO
    net_revenue = ZERO
    item_cost = ZERO
    rzp_fees_est = ZERO
    ship_from_sr = ZERO
    count = 0
    monthly = defaultdict(lambda: {"orders": 0, "gross": ZERO, "net": ZERO, "cost": ZERO, "ads": ZERO})

    for order in sales_orders:
        count += 1
        key = timezone.localtime(order.created_at).strftime("%Y-%m")
        lines = [_line(order, it, ctx) for it in order.items.all()]
        order_gross = order.total_amount or ZERO
        order_net = sum((l["taxable"] for l in lines), ZERO) or order_gross
        gross_sales += order_gross
        net_revenue += order_net
        if (order.payment_method or "").upper() == "PREPAID":
            rzp_fees_est += money(order_gross * Decimal("0.0236"))
        ship_from_sr += _extract_shiprocket_freight(order)

        monthly[key]["orders"] += 1
        monthly[key]["gross"] += order_gross
        monthly[key]["net"] += order_net
        for item in order.items.all():
            if ctx["cost"]:
                cost = getattr(item.product, ctx["cost"], None)
                if cost is not None:
                    c = Decimal(str(cost)) * item.quantity
                    item_cost += c
                    monthly[key]["cost"] += c

    # Pull OperatingExpense (Ads, Shipping, Packaging, Extra COGS, Fixed) from PostgreSQL
    ad_spend = ZERO
    opex_shipping = ZERO
    opex_packaging = ZERO
    opex_fixed = ZERO
    opex_cogs = ZERO
    if "OperatingExpense" in globals():
        try:
            for exp in OperatingExpense.objects.filter(is_voided=False):
                mkey = exp.expense_date.strftime("%Y-%m")
                if exp.category == "ads":
                    ad_spend += exp.amount or ZERO
                    monthly[mkey]["ads"] += exp.amount or ZERO
                elif exp.category == "shipping":
                    opex_shipping += exp.base_amount
                elif exp.category == "packaging":
                    opex_packaging += exp.base_amount
                elif exp.category == "cogs":
                    opex_cogs += exp.base_amount
                else:
                    opex_fixed += exp.base_amount
        except Exception:
            pass

    total_cogs = item_cost + opex_cogs
    total_shipping = (ship_from_sr / Decimal("1.18")) + opex_shipping
    rzp_base = rzp_fees_est / Decimal("1.18")
    coupon_discount_total = ZERO
    try:
        for red in CouponRedemption.objects.all():
            coupon_discount_total += red.discount_amount or ZERO
            mkey = timezone.localtime(red.created_at).strftime("%Y-%m")
            monthly[mkey]["discounts"] = monthly[mkey].get("discounts", ZERO) + (red.discount_amount or ZERO)
    except Exception:
        pass
    net_revenue = max(ZERO, net_revenue - coupon_discount_total)
    gross_profit = net_revenue - total_cogs
    contribution = gross_profit - total_shipping - opex_packaging - rzp_base
    net_profit = contribution - ad_spend - opex_fixed

    be_roas = round(float(gross_sales / contribution), 2) if contribution > 0 else None
    actual_roas = round(float(net_revenue / ad_spend), 2) if ad_spend > 0 else None
    mer = round(float(gross_sales / ad_spend), 2) if ad_spend > 0 else None

    rows = [{
        "period": k,
        "orders": x["orders"],
        "gross": _f(x["gross"]),
        "revenue": _f(x["net"]),
        "cogs": _f(x["cost"]),
        "ads": _f(x["ads"]),
        "roas": round(float(x["net"] / x["ads"]), 2) if x["ads"] > 0 else None,
        "gross_profit": _f(x["net"] - x["cost"]),
    } for k, x in sorted(monthly.items())]

    if actual_roas is not None and be_roas is not None:
        verdict = "PROFITABLE" if actual_roas >= be_roas else "BELOW BREAK-EVEN"
        msg = (
            f"Live Actual ROAS is {actual_roas}x (Blended MER {mer}x) vs Break-even ROAS {be_roas}x — Status: {verdict}. "
            f"Net Revenue ₹{_f(net_revenue)} · Ad Spend ₹{_f(ad_spend)} · Net Profit ₹{_f(net_profit)}."
        )
    elif be_roas is not None:
        msg = (
            f"Break-even ROAS is {be_roas}x on Contribution ₹{_f(contribution)}. "
            f"Log Advertising spend in Desk 09 (Operating Expenses) to unlock live Actual ROAS."
        )
    else:
        msg = "Record product COGS and expenses in Desk 09 to compute Break-even & Actual ROAS."

    return JsonResponse({
        "metrics": {
            "paid_orders": count,
            "gross_sales": _f(gross_sales),
            "net_revenue": _f(net_revenue),
            "recorded_cogs": _f(total_cogs),
            "gross_profit_before_unrecorded_expenses": _f(gross_profit),
            "contribution_margin": _f(contribution),
            "ad_spend": _f(ad_spend),
            "net_profit": _f(net_profit),
            "average_order_value": _f(gross_sales / count) if count else 0,
        },
        "monthly": rows,
        "ad_spend": _f(ad_spend) if ad_spend > 0 else None,
        "roas": actual_roas,
        "mer": mer,
        "break_even_roas": be_roas,
        "cost_field": ctx["cost"],
        "message": msg,
    })


@require_GET
def admin_desk_stock(request):
    denied = _admin_or_401(request)
    if denied:
        return denied
    products = Product.objects.filter(is_archived=False).select_related("category").order_by("product_name")
    total_units = products.aggregate(v=Sum("stock"))["v"] or 0
    inventory_cost = ZERO
    cost_field = _ctx()["cost"]
    if cost_field:
        for p in products.only("stock", cost_field):
            cost = getattr(p, cost_field, None)
            if cost is not None:
                inventory_cost += Decimal(str(cost)) * p.stock
    receipts = GoodsReceipt.objects.select_related("supplier", "purchase_order").prefetch_related("lines__purchase_order_line__product").order_by("-receipt_date", "-id")
    batch_rows = []
    for receipt in receipts[:100]:
        for line in receipt.lines.all():
            pol = line.purchase_order_line
            batch_rows.append({
                "receipt": receipt.receipt_number,
                "date": receipt.receipt_date.isoformat(),
                "supplier": receipt.supplier.company_name,
                "product": pol.product.product_name,
                "batch": line.batch_number or "Not recorded",
                "received": _f(line.quantity_received),
                "accepted": _f(line.quantity_accepted),
                "rejected": _f(line.quantity_rejected),
                "unit_cost": _f(pol.unit_price),
                "batch_cost": _f(pol.unit_price * line.quantity_accepted),
            })
    product_rows = [{
        "product": p.product_name,
        "category": p.category.category_name if p.category else "Uncategorized",
        "stock": p.stock,
        "unit_cost": _f(getattr(p, cost_field)) if cost_field and getattr(p, cost_field, None) is not None else None,
        "stock_value": _f(Decimal(str(getattr(p, cost_field))) * p.stock) if cost_field and getattr(p, cost_field, None) is not None else None,
    } for p in products[:200]]
    return JsonResponse({
        "metrics": {
            "products": products.count(),
            "units_on_hand": total_units,
            "inventory_cost_value": _f(inventory_cost) if cost_field else None,
            "low_stock": products.filter(stock__gt=0, stock__lte=5).count(),
            "out_of_stock": products.filter(stock=0).count(),
            "goods_receipts": receipts.count(),
        },
        "cost_field": cost_field,
        "products": product_rows,
        "batches": batch_rows,
        "message": "Batch profitability is limited to goods-receipt quantities and PO unit prices. Batch-level sales allocation and full landed-cost allocation are not recorded.",
    })

# =============================================================================
# 12. SHIPROCKET DESK (06) & TITAN GRIEVANCE DESK (07)
# =============================================================================
import imaplib
import smtplib
import email as py_email
from email.header import decode_header
from email.message import EmailMessage
from email.utils import parsedate_to_datetime, parseaddr


@require_GET
def admin_desk_shiprocket(request):
    """Desk 06: Live Shiprocket Fulfillment Desk synced directly with Shiprocket API."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    status_filter = (request.GET.get("filter") or "all").lower()
    orders_qs = (
        Order.objects
        .select_related("customer", "shipment")
        .prefetch_related("items__product")
        .order_by("-created_at")[:150]
    )

    counts = {"all": 0, "verify_cod": 0, "in_shiprocket": 0, "transit": 0, "delivered": 0, "rto": 0}
    total_freight = ZERO
    freight_count = 0
    rows = []

    for order in orders_qs:
        try:
            sh = order.shipment
        except Exception:
            sh = None

        sh_status = (sh.status if sh else "NOT_CREATED") or "NOT_CREATED"
        awb = (sh.awb_code if sh else "") or ""
        courier = (sh.courier_name if sh else "") or ""
        sr_order_id = (sh.shiprocket_order_id if sh else "") or ""
        tracking_url = (sh.tracking_url if sh else "") or ""
        error_msg = (sh.error_message if sh else "") or ""

        # Compute packed weight & chargeable 0.5kg slab from order items
        dead_w = Decimal("0.000")
        vol_w = Decimal("0.000")
        for it in order.items.all():
            pr = it.product
            qty = int(it.quantity or 1)
            w = Decimal(str(getattr(pr, "weight", "0.500") or "0.500"))
            l = Decimal(str(getattr(pr, "length", "20.00") or "20.00"))
            b = Decimal(str(getattr(pr, "breadth", "15.00") or "15.00"))
            h = Decimal(str(getattr(pr, "height", "10.00") or "10.00"))
            dead_w += w * qty
            vol_w += ((l * b * h) / Decimal("5000")) * qty
        chg_w = max(dead_w, vol_w, Decimal("0.500"))
        import math
        slab_kg = math.ceil(float(chg_w) * 2.0) / 2.0
        packed_specs = f"{float(dead_w):.3f}kg · {slab_kg:.1f}kg slab"

        pay_method = (order.payment_method or "PREPAID").upper()
        ord_status = (order.status or "PENDING").upper()

        # Normalize bucket matching Desk 06 workflow
        if ord_status == "CANCELLED":
            bucket = "rto"
            status_badge = "CANCELLED (FAKE COD)" if pay_method == "COD" else "CANCELLED"
            badge_tone = "danger"
        elif pay_method == "COD" and ord_status == "PENDING":
            bucket = "verify_cod"
            status_badge = "BLOCKED (VERIFY COD)"
            badge_tone = "warn"
        elif sh_status in {"RTO", "FAILED"} or bool(error_msg):
            bucket = "rto"
            status_badge = "FAILED / RTO"
            badge_tone = "danger"
        elif sh_status == "DELIVERED" or ord_status == "DELIVERED":
            bucket = "delivered"
            status_badge = "DELIVERED"
            badge_tone = "forest"
        elif awb:
            bucket = "transit"
            status_badge = (sh.current_status_label or sh_status.replace("_", " ")).upper()
            badge_tone = "forest"
        else:
            bucket = "in_shiprocket"
            status_badge = "IN SHIPROCKET (CHOOSE COURIER)"
            badge_tone = "forest"

        freight = _extract_shiprocket_freight(order)
        if freight > 0:
            total_freight += freight
            freight_count += 1

        counts["all"] += 1
        counts[bucket] += 1

        if status_filter != "all" and status_filter != bucket:
            if not (status_filter == "pending" and bucket in ("verify_cod", "in_shiprocket")) and not (status_filter == "failed" and bucket == "rto"):
                continue

        rows.append({
            "order_id": order.id,
            "order_number": order.order_number,
            "order_status": ord_status,
            "payment_method": pay_method,
            "customer": getattr(order.customer, "name", "") if order.customer else "",
            "state": _state_from_shipping_address(order.shipping_address),
            "amount": _f(order.total_amount or ZERO),
            "shiprocket_order_id": sr_order_id,
            "awb": awb,
            "courier": courier or "Not chosen yet",
            "packed_specs": packed_specs,
            "bucket": bucket,
            "status_badge": status_badge,
            "badge_tone": badge_tone,
            "freight": _f(freight),
            "tracking_url": tracking_url,
            "error_message": error_msg,
            "created_at": timezone.localtime(order.created_at).strftime("%d %b %Y"),
        })

    avg_freight = _f(total_freight / freight_count) if freight_count else 0.0
    return JsonResponse({
        "counts": counts,
        "metrics": {
            "total_orders": counts["all"],
            "verify_cod": counts["verify_cod"],
            "in_shiprocket": counts["in_shiprocket"],
            "in_transit": counts["transit"],
            "delivered": counts["delivered"],
            "failed_or_rto": counts["rto"],
            "total_freight": _f(total_freight),
            "avg_freight": avg_freight,
        },
        "shipments": rows,
        "message": "Live Shiprocket Desk · Prepaid orders push to New Orders; COD stays blocked until verified. Pick courier in Shiprocket, then click Sync Chosen Courier / Sync Live AWB.",
    })


@require_POST
def admin_shiprocket_retry(request):
    """Trigger create_shiprocket_order(order) directly from Desk 06."""
    denied = _admin_or_401(request)
    if denied:
        return denied
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        order = get_object_or_404(Order, pk=body.get("order_id"))
        if (order.status or "").upper() != "CONFIRMED":
            return JsonResponse({"success": False, "message": "Only CONFIRMED orders can be pushed to Shiprocket."}, status=400)
        ok = create_shiprocket_order(order)
        if ok:
            return JsonResponse({"success": True, "message": f"Shiprocket order created for {order.order_number}."})
        err = ""
        try:
            err = order.shipment.error_message or ""
        except Exception:
            pass
        return JsonResponse({"success": False, "message": err or "Shiprocket returned an error. Check shipment logs."}, status=400)
    except Exception as exc:
        logger.exception("Shiprocket retry failed")
        return JsonResponse({"success": False, "message": str(exc)}, status=500)


# ---- Titan Mail Grievance Desk (07) -----------------------------------------

def _titan_config():
    return {
        "imap_host": getattr(settings, "TITAN_IMAP_HOST", "imap.secureserver.net"),
        "imap_port": int(getattr(settings, "TITAN_IMAP_PORT", 993)),
        "smtp_host": getattr(settings, "TITAN_SMTP_HOST", "smtpout.secureserver.net"),
        "smtp_port": int(getattr(settings, "TITAN_SMTP_PORT", 465)),
        "user": getattr(settings, "TITAN_EMAIL_USER", "").strip(),
        "password": getattr(settings, "TITAN_EMAIL_PASSWORD", "").strip(),
    }


def _decode_mime_header(value):
    if not value:
        return ""
    parts = []
    for chunk, enc in decode_header(value):
        if isinstance(chunk, bytes):
            parts.append(chunk.decode(enc or "utf-8", errors="replace"))
        else:
            parts.append(str(chunk))
    return "".join(parts).strip()


def _extract_email_body(msg):
    body = ""
    if msg.is_multipart():
        for part in msg.walk():
            ctype = part.get_content_type()
            disp = str(part.get("Content-Disposition") or "")
            if ctype == "text/plain" and "attachment" not in disp.lower():
                payload = part.get_payload(decode=True)
                if payload:
                    body = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                    break
        if not body:
            for part in msg.walk():
                if part.get_content_type() == "text/html":
                    payload = part.get_payload(decode=True)
                    if payload:
                        html = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
                        body = re.sub(r"<[^>]+>", " ", html)
                        break
    else:
        payload = msg.get_payload(decode=True)
        if payload:
            body = payload.decode(msg.get_content_charset() or "utf-8", errors="replace")
    return " ".join(body.split())[:1500]


def _classify_grievance(subject, body):
    """Auto-sort grievance email into category and priority rank (0=Urgent, 1=High, 2=Normal)."""
    text = f"{subject} {body}".lower()
    urgent_rules = [
        ("Refund / Chargeback", ("refund", "money back", "chargeback", "debited", "fraud", "scam", "deducted")),
        ("Damaged / Defective", ("damaged", "broken", "torn", "defective", "scratch", "stain", "spoiled")),
        ("Wrong / Missing Item", ("wrong item", "wrong product", "missing", "empty box", "incomplete")),
        ("Legal / Escalation", ("consumer court", "legal", "lawyer", "police", "complaint", "grievance", "nch")),
    ]
    for cat, words in urgent_rules:
        if any(w in text for w in words):
            return cat, "URGENT", 0

    high_rules = [
        ("Delivery / Delay / NDR", ("delay", "not delivered", "where is my order", "stuck", "late", "rto", "courier", "tracking", "awb")),
        ("Cancel / Return / Exchange", ("cancel", "return", "exchange", "replace", "replacement")),
    ]
    for cat, words in high_rules:
        if any(w in text for w in words):
            return cat, "HIGH", 1

    return "General Support", "NORMAL", 2


@require_GET
def admin_desk_grievance(request):
    """Desk 07: Fetch & auto-sort grievance emails from Titan Mail (IMAP SSL) with 48h SLA tracking."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    cfg = _titan_config()
    if not cfg["user"] or not cfg["password"]:
        return JsonResponse({
            "configured": False,
            "mailbox": cfg["user"] or "Not configured",
            "metrics": {"total": 0, "unanswered": 0, "urgent": 0, "sla_breach_48h": 0},
            "emails": [],
            "message": (
                "Titan Mail credentials not found. Add TITAN_EMAIL_USER (e.g. contact@uncommen.in) "
                "and TITAN_EMAIL_PASSWORD to settings.py or your Render environment variables."
            ),
        })

    category_filter = (request.GET.get("priority") or "all").upper()
    emails_out = []
    now = timezone.now()

    try:
        mail = imaplib.IMAP4_SSL(cfg["imap_host"], cfg["imap_port"], timeout=15)
        mail.login(cfg["user"], cfg["password"])
        mail.select("INBOX")
        typ, data = mail.uid("search", None, "ALL")
        uids = (data[0].split() if typ == "OK" and data and data[0] else [])[-40:]
        uids.reverse()

        for uid_bytes in uids:
            uid = uid_bytes.decode("ascii", errors="ignore")
            ftyp, fdata = mail.uid("fetch", uid_bytes, "(FLAGS RFC822)")
            if ftyp != "OK" or not fdata:
                continue

            raw_flags = ""
            raw_msg = None
            for item in fdata:
                if isinstance(item, tuple):
                    raw_flags = item[0].decode("utf-8", errors="ignore")
                    raw_msg = item[1]
                    break
            if not raw_msg:
                continue

            msg = py_email.message_from_bytes(raw_msg)
            subject = _decode_mime_header(msg.get("Subject")) or "(No Subject)"
            from_raw = _decode_mime_header(msg.get("From"))
            sender_name, sender_email = parseaddr(from_raw)
            msg_id = (msg.get("Message-ID") or "").strip()
            body = _extract_email_body(msg)

            answered = "\Answered" in raw_flags
            seen = "\Seen" in raw_flags

            age_hours = 0.0
            date_str = msg.get("Date") or ""
            display_date = date_str[:22]
            try:
                dt = parsedate_to_datetime(date_str)
                if dt.tzinfo is None:
                    dt = timezone.make_aware(dt, timezone.get_current_timezone())
                age_hours = round((now - dt).total_seconds() / 3600.0, 1)
                display_date = timezone.localtime(dt).strftime("%d %b %Y, %H:%M")
            except Exception:
                pass

            category, priority, rank = _classify_grievance(subject, body)
            sla_48h_breach = (not answered) and age_hours > 48.0

            # Auto-detect Order Number in subject or body
            order_match = re.search(r"\b(?:UNC|ORD)[-_A-Z0-9]{3,20}\b", f"{subject} {body}", re.I)
            detected_order = order_match.group(0).upper() if order_match else ""

            emails_out.append({
                "uid": uid,
                "message_id": msg_id,
                "from_name": sender_name or sender_email,
                "from_email": sender_email,
                "subject": subject,
                "snippet": body[:220] + ("…" if len(body) > 220 else ""),
                "body": body,
                "date": display_date,
                "age_hours": age_hours,
                "category": category,
                "priority": priority,
                "rank": rank,
                "answered": answered,
                "seen": seen,
                "sla_48h_breach": sla_48h_breach,
                "detected_order": detected_order,
            })

        mail.logout()
    except Exception as exc:
        logger.exception("Titan Mail IMAP fetch failed")
        return JsonResponse({
            "configured": True,
            "mailbox": cfg["user"],
            "metrics": {"total": 0, "unanswered": 0, "urgent": 0, "sla_breach_48h": 0},
            "emails": [],
            "message": f"Could not connect to Titan Mail ({cfg['imap_host']}): {exc}",
        }, status=502)

    # Sort: Unanswered first, then Urgent -> High -> Normal, then oldest SLA first
    emails_out.sort(key=lambda e: (1 if e["answered"] else 0, e["rank"], -e["age_hours"]))

    unanswered_cnt = sum(1 for e in emails_out if not e["answered"])
    urgent_cnt = sum(1 for e in emails_out if e["priority"] == "URGENT" and not e["answered"])
    sla_cnt = sum(1 for e in emails_out if e["sla_48h_breach"])

    filtered = emails_out
    if category_filter == "UNANSWERED":
        filtered = [e for e in emails_out if not e["answered"]]
    elif category_filter in {"URGENT", "HIGH", "NORMAL"}:
        filtered = [e for e in emails_out if e["priority"] == category_filter]
    elif category_filter == "SLA":
        filtered = [e for e in emails_out if e["sla_48h_breach"]]

    return JsonResponse({
        "configured": True,
        "mailbox": cfg["user"],
        "metrics": {
            "total": len(emails_out),
            "unanswered": unanswered_cnt,
            "urgent": urgent_cnt,
            "sla_breach_48h": sla_cnt,
        },
        "emails": filtered,
        "message": f"Connected to Titan Mail ({cfg['user']}). Auto-sorted by Unanswered → Urgent → High → 48h Indian E-Commerce SLA.",
    })


@require_POST
def admin_grievance_reply(request):
    """Send a fast threaded grievance reply via Titan SMTP SSL and mark IMAP email as Answered."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    cfg = _titan_config()
    if not cfg["user"] or not cfg["password"]:
        return JsonResponse({"success": False, "message": "Titan Mail is not configured in settings.py."}, status=400)

    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        to_email = str(body.get("to_email") or "").strip()
        subject = str(body.get("subject") or "").strip()
        reply_text = str(body.get("reply_text") or "").strip()
        uid = str(body.get("uid") or "").strip()
        in_reply_to = str(body.get("message_id") or "").strip()

        if not to_email or not reply_text:
            return JsonResponse({"success": False, "message": "Recipient email and reply message are required."}, status=400)

        if not subject.lower().startswith("re:"):
            subject = f"Re: {subject or 'UNCOMMEN Grievance Support'}"

        em = EmailMessage()
        em["From"] = f"UNCOMMEN Grievance Desk <{cfg['user']}>"
        em["To"] = to_email
        em["Subject"] = subject
        if in_reply_to:
            em["In-Reply-To"] = in_reply_to
            em["References"] = in_reply_to
        em.set_content(reply_text)

        # Try configured port (465 SSL or 587 STARTTLS), with automatic fallback
        sent_ok = False
        last_err = None
        attempts = (
            [(cfg["smtp_port"], cfg["smtp_port"] == 465), (587, False)]
            if cfg["smtp_port"] == 465
            else [(cfg["smtp_port"], False), (465, True)]
        )
        for port, use_ssl in attempts:
            try:
                if use_ssl:
                    with smtplib.SMTP_SSL(cfg["smtp_host"], port, timeout=20) as smtp:
                        smtp.login(cfg["user"], cfg["password"])
                        smtp.send_message(em)
                else:
                    with smtplib.SMTP(cfg["smtp_host"], port, timeout=20) as smtp:
                        smtp.ehlo()
                        smtp.starttls()
                        smtp.ehlo()
                        smtp.login(cfg["user"], cfg["password"])
                        smtp.send_message(em)
                sent_ok = True
                break
            except Exception as exc:
                last_err = exc
        if not sent_ok:
            raise last_err

        # Mark original email as Answered in Titan IMAP so it leaves the pending queue
        if uid:
            try:
                mail = imaplib.IMAP4_SSL(cfg["imap_host"], cfg["imap_port"], timeout=10)
                mail.login(cfg["user"], cfg["password"])
                mail.select("INBOX")
                mail.uid("store", uid.encode("ascii"), "+FLAGS", r"(\Answered \Seen)")
                mail.logout()
            except Exception:
                logger.warning("Reply sent via Titan SMTP, but could not set IMAP Answered flag for UID %s", uid)

        return JsonResponse({"success": True, "message": f"Reply sent via Titan Mail to {to_email}."})
    except Exception as exc:
        logger.exception("Titan Mail reply failed")
        return JsonResponse({"success": False, "message": f"Failed to send reply: {exc}"}, status=500)


# =============================================================================
# 13. WAITLIST DESK (08) & OPERATING EXPENSES / AD SPEND DESK (09)
# =============================================================================

@require_GET
def admin_desk_waitlist(request):
    """Desk 08: collection notification subscribers, with section filters and KPIs."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    section_filter = (request.GET.get("section") or "all").strip().upper()
    search = (request.GET.get("q") or "").strip()

    all_qs = CollectionNotificationSubscription.objects.all().order_by("-created_at")
    now = timezone.now()
    last_7d = all_qs.filter(created_at__gte=now - timedelta(days=7)).count()
    unique_emails = all_qs.values("email").distinct().count()
    section_counts = list(
        all_qs.values("section").annotate(count=Count("id")).order_by("section")
    )

    qs = all_qs
    if section_filter != "ALL":
        qs = qs.filter(section=section_filter)
    if search:
        qs = qs.filter(
            Q(name__icontains=search)
            | Q(email__icontains=search)
            | Q(section__icontains=search)
        )

    rows = [{
        "id": r.id,
        "name": r.name,
        "email": r.email,
        "section": r.section,
        "section_label": r.get_section_display(),
        "created_at": timezone.localtime(r.created_at).strftime("%d %b %Y, %H:%M"),
    } for r in qs[:250]]

    return JsonResponse({
        "metrics": {
            "total": all_qs.count(),
            "unique_emails": unique_emails,
            "last_7d": last_7d,
            "him_count": all_qs.filter(section=CollectionNotificationSubscription.Section.HIM).count(),
            "her_count": all_qs.filter(section=CollectionNotificationSubscription.Section.HER).count(),
            "hundred_count": all_qs.filter(section=CollectionNotificationSubscription.Section.RARE).count(),
        },
        "sections": section_counts,
        "subscriptions": rows,
        "message": "Collection notification subscriptions · filter by Him, Her, or The Hundred and export the list.",
    })


@require_GET
def admin_waitlist_csv(request):
    """Export collection notification subscriptions as CSV."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    section_filter = (request.GET.get("section") or "all").strip().upper()
    qs = CollectionNotificationSubscription.objects.all().order_by("-created_at")
    if section_filter != "ALL":
        qs = qs.filter(section=section_filter)

    res = HttpResponse(content_type="text/csv")
    res["Content-Disposition"] = 'attachment; filename="uncommen-waitlist.csv"'
    out = csv.writer(res)
    out.writerow(["ID", "Name", "Email", "Collection", "Signed Up"])
    for r in qs:
        out.writerow([
            r.id,
            r.name,
            r.email,
            r.get_section_display(),
            timezone.localtime(r.created_at).strftime("%Y-%m-%d %H:%M"),
        ])
    return res


@require_GET
def admin_desk_expenses(request):
    """Desk 09: PostgreSQL OperatingExpense ledger feeding Financial Desk (01) and Live ROAS (05)."""
    denied = _admin_or_401(request)
    if denied:
        return denied

    cat_filter = (request.GET.get("category") or "all").lower()
    try:
        all_qs = OperatingExpense.objects.filter(is_voided=False).order_by("-expense_date", "-id")
        total_amt = all_qs.aggregate(v=Sum("amount"))["v"] or ZERO
        total_gst = all_qs.aggregate(v=Sum("gst_amount"))["v"] or ZERO
        ads_amt = all_qs.filter(category="ads").aggregate(v=Sum("amount"))["v"] or ZERO
        ship_amt = all_qs.filter(category="shipping").aggregate(v=Sum("amount"))["v"] or ZERO
        pack_amt = all_qs.filter(category="packaging").aggregate(v=Sum("amount"))["v"] or ZERO
        fixed_amt = all_qs.filter(category__in=["fixed", "other"]).aggregate(v=Sum("amount"))["v"] or ZERO

        # Compute live Actual ROAS against PAID non-cancelled Net Revenue
        ctx = _ctx()
        paid_orders = Order.objects.filter(payments__status__iexact="PAID").exclude(status__in=CANCELLED).distinct().prefetch_related("items__product")
        net_rev = ZERO
        for o in paid_orders:
            lines = [_line(o, it, ctx) for it in o.items.all()]
            net_rev += sum((l["taxable"] for l in lines), ZERO) or (o.total_amount or ZERO)
        actual_roas = round(float(net_rev / ads_amt), 2) if ads_amt > 0 else None

        qs = all_qs if cat_filter == "all" else all_qs.filter(category=cat_filter)
        rows = [{
            "id": e.id,
            "date": e.expense_date.isoformat(),
            "category": e.category,
            "category_label": e.get_category_display(),
            "title": e.title,
            "vendor": e.vendor or "—",
            "amount": _f(e.amount),
            "gst_rate": float(e.gst_rate or 0),
            "gst_amount": _f(e.gst_amount),
            "base_amount": _f(e.base_amount),
            "reference": e.reference or "—",
            "notes": e.notes or "",
        } for e in qs[:200]]

        return JsonResponse({
            "migrated": True,
            "metrics": {
                "total_spend": _f(total_amt),
                "ad_spend": _f(ads_amt),
                "shipping_spend": _f(ship_amt),
                "packaging_spend": _f(pack_amt),
                "fixed_spend": _f(fixed_amt),
                "total_gst_itc": _f(total_gst),
                "actual_roas": actual_roas,
                "net_revenue": _f(net_rev),
            },
            "expenses": rows,
            "message": "PostgreSQL OperatingExpense ledger. Every entry automatically updates Financial Desk (01) P&L and Sales Desk (05) Actual ROAS.",
        })
    except Exception as exc:
        return JsonResponse({
            "migrated": False,
            "metrics": {"total_spend": 0, "ad_spend": 0, "shipping_spend": 0, "packaging_spend": 0, "fixed_spend": 0, "total_gst_itc": 0, "actual_roas": None, "net_revenue": 0},
            "expenses": [],
            "message": f"Run 'python manage.py makemigrations admin_panel && python manage.py migrate' to create the OperatingExpense table. ({exc})",
        })


@require_POST
def admin_expense_create(request):
    """Save a new OperatingExpense to PostgreSQL."""
    denied = _admin_or_401(request)
    if denied:
        return denied
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        cat = str(body.get("category") or "ads").strip().lower()
        if cat not in OperatingExpense.Category.values:
            return JsonResponse({"success": False, "message": "Invalid expense category."}, status=400)
        title = str(body.get("title") or "").strip()
        if not title:
            return JsonResponse({"success": False, "message": "Expense title is required."}, status=400)
        amt = money(dec(body.get("amount"), "amount"))
        if amt <= 0:
            return JsonResponse({"success": False, "message": "Amount must be greater than zero."}, status=400)
        gst_rate = dec(body.get("gst_rate", "0"), "GST rate", "0")
        exp_date = body.get("expense_date") or timezone.localdate()

        exp = OperatingExpense.objects.create(
            expense_date=exp_date,
            category=cat,
            title=title,
            vendor=str(body.get("vendor") or "").strip(),
            amount=amt,
            gst_rate=gst_rate,
            includes_gst=bool(body.get("includes_gst", True)),
            reference=str(body.get("reference") or "").strip(),
            notes=str(body.get("notes") or "").strip(),
            created_by=str(request.session.get("admin") or ""),
        )
        return JsonResponse({
            "success": True,
            "id": exp.id,
            "message": f"Saved ₹{_f(exp.amount)} ({exp.get_category_display()}) to database. Financial P&L & ROAS updated.",
        })
    except Exception as exc:
        return JsonResponse({"success": False, "message": str(exc)}, status=400)


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
@erp_finance_required
def admin_expense_delete(request):
    """Void an OperatingExpense row (append-only ledger; never hard-deleted)."""
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        exp = get_object_or_404(OperatingExpense, pk=body.get("id"))
        reason = (body.get("reason") or "Voided via expense action").strip()
        exp.is_voided = True
        exp.voided_by = request.admin_profile.email
        exp.voided_at = timezone.now()
        exp.void_reason = reason[:255]
        exp.save(update_fields=["is_voided", "voided_by", "voided_at", "void_reason"])
        log_admin_action(request, "VOID", f"OperatingExpense #{exp.id} ({reason})")
        return JsonResponse({"success": True, "message": f"Expense #{exp.id} voided in ledger."})
    except Exception as exc:
        return JsonResponse({"success": False, "message": str(exc)}, status=400)

# =============================================================================
# 14. ERP SECURITY, RBAC, TOTP 2FA, B2B VAULT & DPDP VIEWS (Merged into views.py)
# =============================================================================



def _resolve_admin_profile(request):
    """Resolve (or auto-provision) AdminProfile from session (supports both email string and legacy Admin id)."""
    from django.contrib.auth.hashers import make_password
    ident = request.session.get("admin")
    if not ident:
        return None
    if isinstance(ident, int) or (isinstance(ident, str) and ident.isdigit()):
        leg = Admin.objects.filter(pk=int(ident)).first()
        if leg:
            prof, _ = AdminProfile.objects.get_or_create(
                email=leg.email,
                defaults={
                    "full_name": leg.email.split("@")[0].replace(".", " ").title(),
                    "password_hash": make_password(leg.password),
                    "role": "OPS_STAFF",
                    "is_active": True,
                },
            )
            if prof.is_active:
                request.admin_profile = prof
                return prof
            return None
    prof = AdminProfile.objects.filter(email=str(ident), is_active=True).first()
    request.admin_profile = prof
    return prof


@require_POST
def verify_finance_totp(request):
    admin = _resolve_admin_profile(request)
    if not admin:
        return JsonResponse({"success": False, "message": "Admin session required."}, status=401)
    if admin.role not in ("OWNER", "FINANCE_ADMIN"):
        log_admin_action(request, "403_FORBIDDEN", "verify_finance_totp", status_code=403)
        return JsonResponse({"success": False, "message": "Role not permitted."}, status=403)
    if admin.finance_locked_until and timezone.now() < admin.finance_locked_until:
        return JsonResponse({"success": False, "message": "Finance unlock temporarily locked for 15 minutes."}, status=429)

    body = {}
    if "application/json" in (request.content_type or ""):
        try:
            body = json.loads(request.body.decode("utf-8") or "{}")
        except Exception:
            body = {}
    code = str(request.POST.get("code") or body.get("code") or request.POST.get("password") or body.get("password") or "").strip()

    verified = False
    mode = "TOTP"
    if admin.totp_enabled and admin.totp_secret:
        verified = verify_totp_or_backup(admin, code)
    if not verified:
        correct_pw = str(getattr(settings, "FINANCE_ACCESS_PASSWORD", "") or "")
        if correct_pw and code and secrets.compare_digest(code.encode("utf-8"), correct_pw.encode("utf-8")):
            verified = True
            mode = "FINANCE_PASSWORD"

    if verified:
        admin.finance_failed_attempts = 0
        admin.finance_locked_until = None
        admin.save(update_fields=["finance_failed_attempts", "finance_locked_until"])
        request.session["finance_access_until"] = timezone.now().timestamp() + FINANCE_UNLOCK_SECONDS
        log_admin_action(request, "UNLOCK", f"Finance Desks unlocked via {mode} (15:00)")
        return JsonResponse({"success": True, "ttl_seconds": FINANCE_UNLOCK_SECONDS, "mode": mode})

    locked, msg = check_and_record_failure(admin, is_finance=True)
    log_admin_action(request, "TOTP_FAIL", msg, status_code=403)
    return JsonResponse({"success": False, "locked": locked, "message": msg}, status=403)


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
def lock_finance_now(request):
    request.session["finance_access_until"] = 0
    log_admin_action(request, "LOCK", "Finance Desks manually locked")
    return JsonResponse({"success": True, "unlocked": False, "remaining_seconds": 0})


@require_GET
@role_required("OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY")
def finance_lock_status(request):
    until_ts = float(request.session.get("finance_access_until", 0))
    remaining = max(0, int(until_ts - timezone.now().timestamp()))
    return JsonResponse({
        "success": True,
        "role": request.admin_profile.role,
        "unlocked": remaining > 0,
        "remaining_seconds": remaining,
    })


@require_POST
@role_required("OWNER")
def update_staff_role(request, staff_id):
    data = json.loads(request.body.decode("utf-8"))
    staff = get_object_or_404(AdminProfile, pk=staff_id)
    if staff.email == request.admin_profile.email:
        return JsonResponse({"success": False, "message": "OWNER cannot demote their own active account."}, status=400)
    new_role = data.get("role", staff.role)
    valid_roles = {r[0] for r in AdminProfile.ROLE_CHOICES}
    if new_role not in valid_roles:
        return JsonResponse({"success": False, "message": "Invalid role."}, status=400)
    staff.role = new_role
    if "is_active" in data:
        staff.is_active = bool(data["is_active"])
    staff.save(update_fields=["role", "is_active"])
    log_admin_action(request, "ROLE_CHANGE", f"{staff.email} -> role={staff.role}, active={staff.is_active}")
    return JsonResponse({"success": True, "email": staff.email, "role": staff.role, "is_active": staff.is_active})


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
@erp_finance_required
def expense_void(request):
    data = json.loads(request.body.decode("utf-8"))
    exp = get_object_or_404(OperatingExpense, pk=data.get("id"))
    reason = (data.get("reason") or "Correction / Duplicate").strip()
    exp.is_voided = True
    exp.voided_by = request.admin_profile.email
    exp.voided_at = timezone.now()
    exp.void_reason = reason[:255]
    exp.save(update_fields=["is_voided", "voided_by", "voided_at", "void_reason"])
    log_admin_action(request, "VOID", f"OperatingExpense #{exp.id} ({reason})")
    return JsonResponse({"success": True, "message": f"Expense #{exp.id} voided."})


@require_POST
@role_required("OWNER", "OPS_STAFF")
def approve_cod_and_push_shiprocket(request, order_id=None):
    if order_id is None:
        body = json.loads(request.body.decode("utf-8") or "{}")
        order_id = body.get("order_id")
    order = get_object_or_404(Order, pk=order_id)
    if (order.payment_method or "").upper() != "COD":
        return JsonResponse({"success": False, "message": "Order is not COD."}, status=400)

    try:
        sr_res = push_order_to_shiprocket_adhoc(order)
    except Exception as exc:
        logger.exception("Shiprocket adhoc push failed for %s", order.order_number)
        return JsonResponse({"success": False, "message": f"Shiprocket push failed: {exc}"}, status=502)

    with transaction.atomic():
        ShiprocketShipment.objects.update_or_create(
            order=order,
            defaults={
                "shiprocket_order_id": str(sr_res.get("order_id") or ""),
                "shipment_id": str(sr_res.get("shipment_id") or ""),
                "status": "CREATED",
                "current_status_label": "IN SHIPROCKET (CHOOSE COURIER)",
                "response_data": sr_res,
                "error_message": "",
            },
        )
        order.status = "CONFIRMED"
        order.save(update_fields=["status"])
        _sync_edition_serials_for_order(order)
        log_admin_action(request, "SHIPROCKET_PUSH", f"Verified COD {order.order_number} -> Shiprocket New Orders")
    return JsonResponse({"success": True, "shiprocket": sr_res, "message": f"COD {order.order_number} verified & pushed to Shiprocket New Orders."})


@require_POST
@role_required("OWNER", "OPS_STAFF")
def cancel_fake_cod(request, order_id=None):
    if order_id is None:
        body = json.loads(request.body.decode("utf-8") or "{}")
        order_id = body.get("order_id")
    order = get_object_or_404(Order, pk=order_id)
    with transaction.atomic():
        if (order.status or "").upper() == "CONFIRMED":
            for it in order.items.all():
                if it.product_id and it.quantity:
                    Product.objects.filter(pk=it.product_id).update(stock=F("stock") + it.quantity)
        order.status = "CANCELLED"
        order.save(update_fields=["status"])
        _sync_return_and_release_editions(order, reason="Fake / Unverified COD cancelled")
    log_admin_action(request, "COD_CANCEL", f"Cancelled fake COD {order.order_number}")
    return JsonResponse({"success": True, "message": f"Cancelled COD {order.order_number}."})


@require_POST
@role_required("OWNER", "OPS_STAFF")
def sync_shiprocket_awb(request):
    """Sync chosen courier & AWB from Shiprocket order, or pull live tracking status for an existing AWB."""
    body = json.loads(request.body.decode("utf-8") or "{}")
    order = get_object_or_404(Order.objects.select_related("shipment"), pk=body.get("order_id"))
    sh = getattr(order, "shipment", None)
    if not sh:
        return JsonResponse({"success": False, "message": "No Shiprocket shipment exists for this order yet."}, status=400)

    try:
        if not sh.awb_code:
            if not sh.shiprocket_order_id:
                return JsonResponse({"success": False, "message": "Order has no Shiprocket Order ID yet."}, status=400)
            info = fetch_shiprocket_order_details(sh.shiprocket_order_id)
            awb = info.get("awb_code") or ""
            courier = info.get("courier_name") or ""
            if not awb:
                return JsonResponse({"success": False, "message": "No courier/AWB assigned in Shiprocket yet. Open Shiprocket and pick a courier first."}, status=400)
            sh.awb_code = awb
            if courier:
                sh.courier_name = courier
            if info.get("shipment_id"):
                sh.shipment_id = info["shipment_id"]
            sh.status = "PICKUP_PENDING"
            sh.current_status_label = "IN TRANSIT"
            sh.response_data = info.get("raw") or sh.response_data
            sh.save()
            if order.status == "CONFIRMED":
                order.status = "SHIPPED"
                order.save(update_fields=["status"])
            log_admin_action(request, "SHIPROCKET_SYNC_COURIER", f"{order.order_number} -> {courier} ({awb})")
            return JsonResponse({"success": True, "awb": awb, "courier": courier, "message": f"Synced {courier} · AWB {awb}."})

        track = track_shiprocket_awb(sh.awb_code)
        cur = (track.get("current_status") or "").strip()
        cur_up = cur.upper()
        if "DELIVERED" in cur_up and "UNDELIVERED" not in cur_up:
            sh.status = "DELIVERED"
            order.status = "DELIVERED"
            order.save(update_fields=["status"])
        elif "RTO" in cur_up:
            sh.status = "RTO"
        elif "OUT FOR DELIVERY" in cur_up:
            sh.status = "OUT_FOR_DELIVERY"
        elif cur_up:
            sh.status = "IN_TRANSIT"
            if order.status == "CONFIRMED":
                order.status = "SHIPPED"
                order.save(update_fields=["status"])

        sh.current_status_label = cur or sh.current_status_label
        if track.get("courier_name"):
            sh.courier_name = track["courier_name"]
        if track.get("edd"):
            sh.estimated_delivery_date = str(track["edd"])
        if track.get("tracking_url"):
            sh.tracking_url = track["tracking_url"]
        if track.get("activities"):
            sh.tracking_history = track["activities"]
        sh.response_data = track.get("raw") or sh.response_data
        sh.save()
        log_admin_action(request, "SHIPROCKET_SYNC_AWB", f"{order.order_number} ({sh.awb_code}) -> {sh.status}")
        return JsonResponse({"success": True, "status": sh.status, "label": sh.current_status_label, "message": f"Synced AWB {sh.awb_code}: {sh.current_status_label or sh.status}."})
    except Exception as exc:
        logger.exception("Shiprocket live sync failed for %s", order.order_number)
        return JsonResponse({"success": False, "message": f"Shiprocket sync error: {exc}"}, status=502)


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
@erp_finance_required
def upload_encrypted_b2b_pdf(request):
    pdf = request.FILES.get("attachment")
    if not pdf:
        return JsonResponse({"success": False, "message": "PDF file required."}, status=400)
    raw_bytes = pdf.read()
    enc_bytes, sha256_hex = encrypt_bytes(raw_bytes)
    enc_name = pdf.name if pdf.name.endswith(".enc") else f"{pdf.name}.enc"
    folder = (request.POST.get("folder") or "Leather_Suppliers").strip()

    record = EncryptedB2BInvoiceFile.objects.create(
        provider=request.POST.get("provider") or "Google Drive (Encrypted)",
        folder_name=folder,
        original_filename=pdf.name,
        encrypted_filename=enc_name,
        supplier_name=request.POST.get("supplier_name") or "Supplier",
        bill_number=request.POST.get("bill_number") or "",
        invoice_number=request.POST.get("invoice_number") or "",
        amount=r2(request.POST.get("amount", 0)),
        gst_total=r2(request.POST.get("gst_total", 0)),
        sha256_checksum=sha256_hex,
        uploaded_by=request.admin_profile.email,
    )
    record.encrypted_file.save(enc_name, ContentFile(enc_bytes), save=True)
    sup_id = request.POST.get("supplier_id")
    inv_no = (request.POST.get("invoice_number") or "").strip()
    if sup_id and inv_no:
        sup = Supplier.objects.filter(pk=sup_id).first()
        if sup and not VendorBill.objects.filter(supplier=sup, supplier_invoice_number=inv_no).exists():
            tot = r2(request.POST.get("amount", 0))
            gst_t = r2(request.POST.get("gst_total", 0))
            vb = VendorBill.objects.create(
                bill_number=_temp_number("TEMPBILL"),
                supplier=sup,
                supplier_invoice_number=inv_no,
                invoice_date=timezone.localdate(),
                accounting_date=timezone.localdate(),
                status=VendorBill.Status.POSTED,
                subtotal=max(ZERO, tot - gst_t),
                taxable_amount=max(ZERO, tot - gst_t),
                igst_amount=gst_t,
                grand_total=tot,
                amount_due=tot,
                created_by=request.admin_profile.email,
            )
            _finish_number(vb, "UNBILL", "bill_number")
            record.bill_number = vb.bill_number
            record.supplier_name = sup.company_name
            record.save(update_fields=["bill_number", "supplier_name"])
    log_admin_action(request, "UPLOAD_ENCRYPTED_PDF", f"{enc_name} -> /{folder}/ (SHA256:{sha256_hex[:12]})")
    return JsonResponse({"success": True, "id": record.id, "encrypted_filename": enc_name, "sha256": sha256_hex, "bill_number": record.bill_number})


@require_GET
@role_required("OWNER", "FINANCE_ADMIN")
@erp_finance_required
def decrypt_b2b_pdf(request, file_id):
    rec = get_object_or_404(EncryptedB2BInvoiceFile, pk=file_id)
    with rec.encrypted_file.open("rb") as f:
        plain_pdf = decrypt_bytes(f.read())
    log_admin_action(request, "DECRYPT_VIEW", f"Decrypted {rec.encrypted_filename}")
    resp = HttpResponse(plain_pdf, content_type="application/pdf")
    resp["Content-Disposition"] = f'inline; filename="{rec.original_filename}"'
    return resp


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
def dpdp_erase_customer(request, customer_id):
    data = json.loads(request.body.decode("utf-8"))
    channel = data.get("consent_channel")
    ref = (data.get("consent_reference") or "").strip()
    valid_channels = {c[0] for c in CustomerErasureRecord.CONSENT_CHANNELS}
    if channel not in valid_channels or not ref:
        return JsonResponse({"success": False, "message": "Valid consent channel and reference required."}, status=400)

    customer = get_object_or_404(Customer, pk=customer_id)
    with transaction.atomic():
        customer.name = f"Erased Customer #{customer.id}"
        customer.email = f"erased_{customer.id}@dpdp.redacted"
        customer.username = f"erased_{customer.id}"
        customer.phone = "—"
        customer.save(update_fields=["name", "email", "username", "phone"])

        rec = CustomerErasureRecord.objects.create(
            customer_id=customer.id,
            consent_channel=channel,
            consent_reference=ref,
            erased_by=f"{request.admin_profile.email} ({request.admin_profile.role})",
        )
        log_admin_action(request, "DPDP_ERASE_CUSTOMER", f"Customer #{customer.id} ({channel} · {ref})")
    return JsonResponse({"success": True, "erasure_id": rec.id, "message": f"Customer #{customer.id} PII erased."})


@require_GET
@role_required("OWNER")
def audit_log_list(request):
    logs = list(AdminAuditLog.objects.values("timestamp", "actor_email", "actor_role", "action", "target", "ip_address", "status_code")[:200])
    return JsonResponse({"success": True, "logs": logs})


@require_GET
@role_required("OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY")
def admin_desk_editions(request):
    serials = list(EditionSerial.objects.values(
        "id", "serial_code", "product_name", "order_number", "owner_name", "certificate_status", "status"
    )[:100])
    return JsonResponse({"success": True, "serials": serials})


@require_GET
@role_required("OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY")
def admin_desk_returns(request):
    """Desk 11: Returns, QC & Razorpay Refund Desk with live payment/refund linkage."""
    ret_qs = ReturnRequest.objects.all().order_by("-created_at")[:100]
    order_nums = [r.order_number for r in ret_qs if r.order_number]
    pay_map = {}
    for p in Payment.objects.select_related("order").filter(order__order_number__in=order_nums).order_by("-id"):
        pay_map.setdefault(p.order.order_number, p)

    rows = []
    for r in ret_qs:
        p = pay_map.get(r.order_number)
        rows.append({
            "id": r.id,
            "order_number": r.order_number,
            "customer_name": r.customer_name,
            "item_name": r.item_name,
            "refund_amount": _f(r.refund_amount),
            "gst_rate": float(r.gst_rate or 18),
            "reason": r.reason,
            "qc_status": r.qc_status,
            "refund_status": p.refund_status if (p and p.refund_status != "NONE") else r.refund_status,
            "credit_note_number": r.credit_note_number or "—",
            "razorpay_payment_id": p.razorpay_payment_id if p else "",
            "razorpay_refund_id": p.razorpay_refund_id if p else "",
            "payment_status": p.status if p else "—",
            "can_refund": bool(p and p.status == "PAID" and p.refund_status in ("NONE", "FAILED")),
            "created_at": timezone.localtime(r.created_at).strftime("%d %b %Y, %H:%M"),
        })

    rzp_payments = []
    for p in Payment.objects.select_related("order", "order__customer").exclude(refund_status="NONE").order_by("-updated_at")[:50]:
        rzp_payments.append({
            "order_number": p.order.order_number,
            "customer": getattr(p.order.customer, "name", "") if p.order.customer else "",
            "amount": _f(p.amount),
            "razorpay_payment_id": p.razorpay_payment_id or "—",
            "razorpay_refund_id": p.razorpay_refund_id or "—",
            "refund_status": p.refund_status,
            "updated_at": timezone.localtime(p.updated_at).strftime("%d %b %Y, %H:%M"),
        })

    return JsonResponse({
        "success": True,
        "can_refund": request.admin_profile.role in ("OWNER", "FINANCE_ADMIN"),
        "returns": rows,
        "razorpay_refunds": rzp_payments,
    })


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
def admin_returns_sync_razorpay(request):
    """Pull live refund statuses from Razorpay API and sync Payment & ReturnRequest records."""
    try:
        client = get_razorpay_client()
        rzp_resp = client.refund.all({"count": 50})
        items = rzp_resp.get("items") or []
        synced = 0
        for rf in items:
            pid = rf.get("payment_id") or ""
            rf_id = rf.get("id") or ""
            rf_status = (rf.get("status") or "").upper()
            mapped = "PROCESSED" if rf_status == "PROCESSED" else ("FAILED" if rf_status == "FAILED" else "PENDING")
            pay = Payment.objects.select_related("order", "order__customer").filter(razorpay_payment_id=pid).first()
            if pay:
                pay.razorpay_refund_id = rf_id
                pay.refund_status = mapped
                pay.save(update_fields=["razorpay_refund_id", "refund_status", "updated_at"])
                ReturnRequest.objects.update_or_create(
                    order_number=pay.order.order_number,
                    defaults={
                        "customer_name": getattr(pay.order.customer, "name", "") or "Customer",
                        "item_name": f"Order {pay.order.order_number}",
                        "refund_amount": money(Decimal(str(rf.get("amount") or 0)) / Decimal("100")),
                        "reason": (rf.get("notes") or {}).get("reason", "Razorpay Refund"),
                        "qc_status": "Synced from Razorpay",
                        "refund_status": mapped,
                        "credit_note_number": f"CN-{pay.order.id}",
                    },
                )
                synced += 1
        log_admin_action(request, "RAZORPAY_REFUND_SYNC", f"Synced {synced} refunds from Razorpay API")
        return JsonResponse({"success": True, "synced": synced, "total_fetched": len(items), "message": f"Synced {synced} Razorpay refund(s) into Desk 11."})
    except Exception as exc:
        logger.exception("Razorpay refund sync failed")
        return JsonResponse({"success": False, "message": f"Razorpay sync error: {exc}"}, status=502)


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
def admin_return_issue_refund(request):
    """Trigger live Razorpay refund for a ReturnRequest directly from Desk 11."""
    body = json.loads(request.body.decode("utf-8") or "{}")
    ret = get_object_or_404(ReturnRequest, pk=body.get("id"))
    order = Order.objects.filter(order_number=ret.order_number).first()
    if not order:
        return JsonResponse({"success": False, "message": "Matching order not found."}, status=404)
    ok, msg = refund_paid_prepaid_order(order)
    if ok:
        ret.refund_status = "PROCESSED"
        ret.qc_status = "Approved & Refunded"
        if not ret.credit_note_number:
            ret.credit_note_number = f"CN-{order.id}"
        ret.save(update_fields=["refund_status", "qc_status", "credit_note_number"])
        log_admin_action(request, "RAZORPAY_REFUND_ISSUED", f"{order.order_number} · ₹{ret.refund_amount}")
        return JsonResponse({"success": True, "message": msg})
    return JsonResponse({"success": False, "message": msg}, status=400)


@require_GET
@role_required("OWNER", "FINANCE_ADMIN", "VIEW_ONLY")
@erp_finance_required
def b2b_vault_list(request):
    """List AES-256-GCM encrypted B2B vendor invoice PDFs by folder."""
    folder = (request.GET.get("folder") or "all").strip()
    qs = EncryptedB2BInvoiceFile.objects.all().order_by("-uploaded_at")
    all_folders = list(qs.values("folder_name").annotate(count=Count("id")).order_by("folder_name"))
    if folder and folder.lower() != "all":
        qs = qs.filter(folder_name=folder)
    files = [{
        "id": f.id,
        "folder_name": f.folder_name,
        "encrypted_filename": f.encrypted_filename,
        "original_filename": f.original_filename,
        "supplier_name": f.supplier_name,
        "bill_number": f.bill_number or "—",
        "invoice_number": f.invoice_number or "—",
        "amount": _f(f.amount),
        "gst_total": _f(f.gst_total),
        "sha256": f.sha256_checksum[:12],
        "uploaded_at": timezone.localtime(f.uploaded_at).strftime("%d %b %Y"),
    } for f in qs[:100]]
    return JsonResponse({"success": True, "files": files, "folders": all_folders, "total": EncryptedB2BInvoiceFile.objects.count()})


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
@erp_finance_required
def b2b_quick_receipt(request):
    """Quick Goods Receipt from B2B Purchasing Desk Tab 4: atomically increments Product.stock & logs audit."""
    body = json.loads(request.body.decode("utf-8") or "{}")
    prod = get_object_or_404(Product, pk=body.get("product_id"))
    qty = int(body.get("accepted_qty") or 0)
    if qty <= 0:
        return JsonResponse({"success": False, "message": "Accepted quantity must be greater than zero."}, status=400)
    Product.objects.filter(pk=prod.pk).update(stock=F("stock") + qty)
    prod.refresh_from_db()
    log_admin_action(request, "B2B_GOODS_RECEIPT", f"+{qty} units -> {prod.product_name} (Stock now {prod.stock})")
    return JsonResponse({"success": True, "stock": prod.stock, "message": f"Added +{qty} units to {prod.product_name} (Stock: {prod.stock})."})


@require_GET
@role_required("OWNER")
def admin_staff_list(request):
    staff = list(AdminProfile.objects.values("id", "email", "full_name", "role", "is_active", "totp_enabled").order_by("id"))
    return JsonResponse({"success": True, "staff": staff})


# =============================================================================
# 15. CROSS-DESK WORKFLOW SYNC HELPERS & DESK 13 (COUPONS & DISCOUNTS)
# =============================================================================

def _sync_edition_serials_for_order(order):
    """Allocate/create 1-of-100 EditionSerial (Desk 10) for rare/limited items on order confirmation."""
    buyer = getattr(order.customer, "name", "") or getattr(order.customer, "email", "") or "Customer"
    for item in order.items.select_related("product").all():
        prod = item.product
        if not (getattr(prod, "is_rare", False) or getattr(prod, "is_limited", False)):
            continue
        existing = EditionSerial.objects.filter(order_number=order.order_number, product_name=prod.product_name).count()
        need = max(0, int(item.quantity or 1) - existing)
        for _ in range(need):
            avail = EditionSerial.objects.filter(product_name=prod.product_name, status="AVAILABLE").order_by("id").first()
            if avail:
                avail.order_number = order.order_number
                avail.owner_name = buyer
                avail.status = "ALLOCATED"
                avail.certificate_status = "Issued"
                avail.save(update_fields=["order_number", "owner_name", "status", "certificate_status", "updated_at"])
            else:
                next_no = EditionSerial.objects.filter(product_name=prod.product_name).count() + 1
                code = f"{prod.id:02d}-{next_no:03d}/100"
                EditionSerial.objects.get_or_create(
                    serial_code=code,
                    defaults={
                        "product_name": prod.product_name,
                        "order_number": order.order_number,
                        "owner_name": buyer,
                        "certificate_status": "Issued",
                        "status": "ALLOCATED",
                    },
                )


def _sync_return_and_release_editions(order, reason: str = "Cancelled"):
    """Release Desk 10 serials and record Desk 11 ReturnRequest + Credit Note ref for Desk 02."""
    EditionSerial.objects.filter(order_number=order.order_number).update(
        status="RETURNED", certificate_status="Revoked"
    )
    if (order.payment_status or "").upper() == "PAID" and not ReturnRequest.objects.filter(order_number=order.order_number).exists():
        first_item = order.items.select_related("product").first()
        ReturnRequest.objects.create(
            order_number=order.order_number,
            customer_name=getattr(order.customer, "name", "") or "Customer",
            item_name=first_item.product.product_name if first_item else f"Order {order.order_number}",
            refund_amount=order.total_amount or ZERO,
            gst_rate=getattr(first_item.product, "gst_rate", Decimal("18.00")) if first_item and first_item.product.gst_rate is not None else Decimal("18.00"),
            reason=reason,
            qc_status="Auto-Cancelled",
            refund_status="Initiated" if order.payment_method == "PREPAID" else "N/A (COD)",
            credit_note_number=f"CN-{order.id}",
        )


@require_GET
@role_required("OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY")

def _eligible_past_buyer_customers():
    """Return distinct Customer queryset for customers with >= 1 non-cancelled paid/confirmed/shipped/delivered order."""
    purchased_ids = (
        Order.objects.filter(
            Q(status__in=["CONFIRMED", "SHIPPED", "DELIVERED"]) | Q(payment_status="PAID")
        )
        .exclude(status="CANCELLED")
        .values_list("customer_id", flat=True)
        .distinct()
    )
    return Customer.objects.filter(id__in=purchased_ids).order_by("id")


def _is_valid_broadcast_email(email: str) -> bool:
    em = (email or "").strip().lower()
    if not em or "@" not in em or "." not in em.split("@", 1)[-1]:
        return False
    blocked_markers = (".invalid", "erased@", "deleted@", "anonymized@", "dpdp_erased")
    return not any(m in em for m in blocked_markers)


def _broadcast_coupon_to_past_buyers(coupon: Coupon) -> dict:
    """Send an individual luxury-formatted coupon email to each previously purchased customer."""
    customers = list(_eligible_past_buyer_customers())
    seen_emails = set()
    recipients = []
    for cust in customers:
        em = (cust.email or "").strip()
        em_low = em.lower()
        if not _is_valid_broadcast_email(em) or em_low in seen_emails:
            continue
        seen_emails.add(em_low)
        recipients.append((cust.name or "Valued Patron", em))

    if not recipients:
        return {"total_recipients": 0, "sent": 0, "failed": 0}

    if coupon.discount_type == Coupon.DiscountType.PERCENT:
        offer_line = f"{coupon.discount_value.normalize():f}% OFF"
        if coupon.max_discount_amount:
            offer_line += f" (up to ₹{coupon.max_discount_amount:,.0f})"
    else:
        offer_line = f"₹{coupon.discount_value:,.0f} FLAT OFF"

    min_order_line = (
        f"Valid on orders above ₹{coupon.min_order_amount:,.0f}."
        if coupon.min_order_amount and coupon.min_order_amount > ZERO
        else "Valid on all orders with no minimum spend."
    )
    expiry_line = (
        f"Expires on {timezone.localtime(coupon.valid_until).strftime('%d %b %Y')}."
        if coupon.valid_until
        else "Limited-time house privilege."
    )
    campaign_note = (coupon.description or "").strip()
    from_email = getattr(settings, "DEFAULT_FROM_EMAIL", None) or "noreply@uncommen.in"
    site_url = getattr(settings, "SITE_URL", "https://uncommen.in").rstrip("/")

    sent = 0
    failed = 0
    for name, email in recipients:
        subject = f"UNCOMMEN Private Offer: {offer_line} with code {coupon.code}"
        text_body = (
            f"Dear {name},\n\n"
            f"Thank you for being a valued UNCOMMEN patron. As a gesture of appreciation for your previous order, "
            f"here is your exclusive privilege code:\n\n"
            f"    COUPON CODE: {coupon.code}\n"
            f"    OFFER: {offer_line}\n"
            f"    {min_order_line}\n"
            f"    {expiry_line}\n"
            + (f"    Note: {campaign_note}\n" if campaign_note else "")
            + f"\nApply code {coupon.code} at checkout on {site_url}.\n\n"
            f"Warm regards,\nUNCOMMEN — The House\n"
        )
        html_body = f"""
        <div style="font-family:Georgia,serif;background:#F6F2E9;color:#231F1A;padding:32px 20px;">
          <div style="max-width:520px;margin:0 auto;background:#FCFBF8;border:1px solid #DFD7C6;border-radius:16px;padding:28px;">
            <div style="font-family:monospace;font-size:11px;letter-spacing:0.18em;color:#6F6350;text-transform:uppercase;">UNCOMMEN · PRIVATE CLIENT PRIVILEGE</div>
            <h2 style="margin:10px 0 12px;font-size:22px;font-weight:600;color:#213327;">An Exclusive Offer for You</h2>
            <p style="font-family:Arial,sans-serif;font-size:14px;line-height:1.6;color:#453E35;">Dear {name},<br>Thank you for your previous purchase with UNCOMMEN. Enjoy <strong>{offer_line}</strong> on your next order with the code below:</p>
            <div style="margin:20px 0;padding:16px;text-align:center;background:#EFEBE1;border:1px dashed #213327;border-radius:12px;">
              <div style="font-family:monospace;font-size:11px;letter-spacing:0.14em;color:#6F6350;">CHECKOUT CODE</div>
              <div style="font-family:monospace;font-size:26px;font-weight:700;letter-spacing:0.16em;color:#213327;margin-top:4px;">{coupon.code}</div>
              <div style="font-family:Arial,sans-serif;font-size:13px;color:#3E362B;margin-top:6px;">{offer_line}</div>
            </div>
            <p style="font-family:Arial,sans-serif;font-size:12px;line-height:1.6;color:#6F6350;margin:0 0 18px;">
              {min_order_line}<br>{expiry_line}{('<br>' + campaign_note) if campaign_note else ''}
            </p>
            <a href="{site_url}" style="display:inline-block;background:#213327;color:#F6F2E9;text-decoration:none;font-family:monospace;font-size:12px;letter-spacing:0.12em;padding:12px 20px;border-radius:999px;">SHOP UNCOMMEN ↗</a>
          </div>
        </div>
        """
        try:
            msg = EmailMultiAlternatives(
                subject=subject,
                body=text_body,
                from_email=from_email,
                to=[email],
            )
            msg.attach_alternative(html_body, "text/html")
            msg.send(fail_silently=False)
            sent += 1
        except Exception:
            logger.exception("Coupon broadcast email failed for %s (%s)", email, coupon.code)
            failed += 1

    return {"total_recipients": len(recipients), "sent": sent, "failed": failed}


def admin_desk_coupons(request):
    """Desk 13: Live Coupon & Discount Desk synced to Desk 01 P&L, Desk 05 ROAS & Desk 12 Audit Log."""
    admin = getattr(request, "admin_profile", None) or _resolve_admin_profile(request)
    can_write = bool(admin and admin.role in ("OWNER", "FINANCE_ADMIN"))
    try:
        eligible_past_buyers = sum(
            1 for c in _eligible_past_buyer_customers().only("email")
            if _is_valid_broadcast_email(c.email)
        )
    except Exception:
        eligible_past_buyers = 0
    try:
        period = (request.GET.get("period") or "monthly").strip().lower()
        days_map = {"weekly": 7, "monthly": 30, "quarterly": 90}
        days = days_map.get(period, 30)
        since = timezone.now() - timedelta(days=days)

        coupons_qs = Coupon.objects.all().order_by("-is_active", "-created_at")
        redemptions_qs = CouponRedemption.objects.select_related("coupon").filter(
            created_at__gte=since
        ).order_by("-created_at")

        active_count = coupons_qs.filter(is_active=True).count()
        total_redemptions = redemptions_qs.count()
        total_discount = redemptions_qs.aggregate(v=Sum("discount_amount"))["v"] or ZERO
        avg_discount = (total_discount / total_redemptions).quantize(CENT) if total_redemptions else ZERO

        now = timezone.now()
        coupons = []
        for c in coupons_qs[:200]:
            expired = bool(c.valid_until and now > c.valid_until)
            exhausted = bool(c.usage_limit is not None and c.used_count >= c.usage_limit)
            status = "EXPIRED" if expired else ("EXHAUSTED" if exhausted else ("ACTIVE" if c.is_active else "PAUSED"))
            coupons.append({
                "id": c.id,
                "code": c.code,
                "description": c.description or "—",
                "discount_type": c.discount_type,
                "discount_value": _f(c.discount_value),
                "min_order_amount": _f(c.min_order_amount),
                "max_discount_amount": _f(c.max_discount_amount) if c.max_discount_amount is not None else None,
                "used_count": c.used_count,
                "usage_limit": c.usage_limit,
                "valid_until": c.valid_until.strftime("%d %b %Y") if c.valid_until else "No Expiry",
                "is_active": c.is_active,
                "status": status,
            })

        redemptions = [{
            "id": r.id,
            "code": r.coupon.code,
            "order_number": r.order_number,
            "customer": r.customer_label or "—",
            "discount_amount": _f(r.discount_amount),
            "order_total": _f(r.order_total),
            "created_at": timezone.localtime(r.created_at).strftime("%d %b %Y, %H:%M"),
        } for r in redemptions_qs[:100]]

        return JsonResponse({
            "success": True,
            "period": period if period in days_map else "monthly",
            "can_write": can_write,
            "metrics": {
                "active_coupons": active_count,
                "total_redemptions": total_redemptions,
                "total_discount_given": _f(total_discount),
                "avg_discount_per_order": _f(avg_discount),
                "eligible_past_buyers": eligible_past_buyers,
            },
            "coupons": coupons,
            "redemptions": redemptions,
        })
    except Exception as exc:
        return JsonResponse({
            "success": False,
            "can_write": can_write,
            "metrics": {
                "active_coupons": 0,
                "total_redemptions": 0,
                "total_discount_given": 0,
                "avg_discount_per_order": 0,
                "eligible_past_buyers": eligible_past_buyers,
            },
            "coupons": [],
            "redemptions": [],
            "message": f"Run makemigrations & migrate for Coupon tables. ({exc})",
        })


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
def admin_coupon_create(request):
    try:
        body = json.loads(request.body.decode("utf-8") or "{}")
        code = str(body.get("code") or "").strip().upper()
        if not code or len(code) < 3:
            return JsonResponse({"success": False, "message": "Coupon code must be at least 3 characters."}, status=400)
        if Coupon.objects.filter(code=code).exists():
            return JsonResponse({"success": False, "message": f"Coupon code '{code}' already exists."}, status=400)

        dtype = str(body.get("discount_type") or "PERCENT").strip().upper()
        if dtype not in (Coupon.DiscountType.PERCENT, Coupon.DiscountType.FLAT):
            return JsonResponse({"success": False, "message": "Discount type must be PERCENT or FLAT."}, status=400)

        dval = money(dec(body.get("discount_value"), "discount value"))
        if dval <= 0:
            return JsonResponse({"success": False, "message": "Discount value must be greater than zero."}, status=400)
        if dtype == Coupon.DiscountType.PERCENT and dval > Decimal("100.00"):
            return JsonResponse({"success": False, "message": "Percentage discount cannot exceed 100%."}, status=400)

        min_order = max(ZERO, money(dec(body.get("min_order_amount") or "0", "minimum order", "0")))
        max_cap_raw = str(body.get("max_discount_amount") or "").strip()
        max_cap = max(ZERO, money(dec(max_cap_raw, "max discount cap"))) if max_cap_raw else None

        limit_raw = str(body.get("usage_limit") or "").strip()
        usage_limit = int(limit_raw) if limit_raw else None
        if usage_limit is not None and usage_limit <= 0:
            return JsonResponse({"success": False, "message": "Usage limit must be positive."}, status=400)

        valid_until = None
        expiry_raw = str(body.get("valid_until") or "").strip()
        if expiry_raw:
            dt = datetime.strptime(expiry_raw[:10], "%Y-%m-%d")
            valid_until = timezone.make_aware(datetime.combine(dt.date(), time(23, 59, 59)))

        coupon = Coupon.objects.create(
            code=code,
            description=str(body.get("description") or "").strip()[:220],
            discount_type=dtype,
            discount_value=dval,
            min_order_amount=min_order,
            max_discount_amount=max_cap,
            usage_limit=usage_limit,
            valid_until=valid_until,
            is_active=True,
            created_by=request.admin_profile.email,
        )
        log_admin_action(request, "COUPON_CREATE", f"Coupon#{coupon.code} ({dtype} {dval})")

        raw_send = body.get("send_to_customers", True)
        send_to_customers = str(raw_send).strip().lower() not in ("false", "0", "no", "off")
        email_delivery = {"total_recipients": 0, "sent": 0, "failed": 0, "requested": send_to_customers}
        if send_to_customers:
            delivery = _broadcast_coupon_to_past_buyers(coupon)
            email_delivery.update(delivery)
            log_admin_action(
                request,
                "COUPON_EMAIL_BROADCAST",
                f"Coupon#{coupon.code} emailed to {delivery['sent']}/{delivery['total_recipients']} past buyers (failed={delivery['failed']})",
            )
            if delivery["total_recipients"] == 0:
                msg_text = f"Coupon {coupon.code} created. No previously purchased customers with valid emails found yet."
            elif delivery["failed"] == 0:
                msg_text = f"Coupon {coupon.code} created & emailed to {delivery['sent']} previously purchased customer(s)."
            else:
                msg_text = f"Coupon {coupon.code} created. Emailed {delivery['sent']}/{delivery['total_recipients']} past buyers ({delivery['failed']} failed — check SMTP settings)."
        else:
            msg_text = f"Coupon {coupon.code} created and activated (email broadcast skipped)."

        return JsonResponse({
            "success": True,
            "id": coupon.id,
            "code": coupon.code,
            "email_delivery": email_delivery,
            "message": msg_text,
        })
    except Exception as exc:
        return JsonResponse({"success": False, "message": str(exc)}, status=400)


@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
def admin_coupon_toggle(request):
    body = json.loads(request.body.decode("utf-8") or "{}")
    coupon = Coupon.objects.filter(pk=body.get("id")).first()
    if not coupon:
        return JsonResponse({"success": False, "message": "Coupon not found."}, status=404)
    coupon.is_active = not coupon.is_active
    coupon.save(update_fields=["is_active"])
    state = "ACTIVE" if coupon.is_active else "PAUSED"
    log_admin_action(request, "COUPON_TOGGLE", f"Coupon#{coupon.code} -> {state}")
    return JsonResponse({"success": True, "is_active": coupon.is_active, "message": f"Coupon {coupon.code} is now {state}."})

@require_POST
@role_required("OWNER", "FINANCE_ADMIN")
def admin_coupon_broadcast(request):
    """Send an existing active coupon to all previously purchased customers via email."""
    body = json.loads(request.body.decode("utf-8") or "{}")
    coupon = Coupon.objects.filter(pk=body.get("id")).first()
    if not coupon:
        return JsonResponse({"success": False, "message": "Coupon not found."}, status=404)
    if not coupon.is_active:
        return JsonResponse({"success": False, "message": f"Activate {coupon.code} before emailing customers."}, status=400)
    delivery = _broadcast_coupon_to_past_buyers(coupon)
    log_admin_action(
        request,
        "COUPON_EMAIL_BROADCAST",
        f"Coupon#{coupon.code} manual broadcast to {delivery['sent']}/{delivery['total_recipients']} past buyers (failed={delivery['failed']})",
    )
    if delivery["total_recipients"] == 0:
        msg = f"No previously purchased customers with valid emails found for {coupon.code}."
    elif delivery["failed"] == 0:
        msg = f"Sent {coupon.code} to {delivery['sent']} previously purchased customer(s)."
    else:
        msg = f"Sent {coupon.code} to {delivery['sent']}/{delivery['total_recipients']} past buyers ({delivery['failed']} failed)."
    return JsonResponse({"success": True, "email_delivery": delivery, "message": msg})
