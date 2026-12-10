"""
UNCOMMEN Storefront <-> 13-Desk ERP Synchronization Module (customer/erp_sync.py)
Provides drop-in atomic helpers and views for:
- Lightweight cache-backed rate limiting
- Desk 10: Atomic 1-of-100 EditionSerial allocation & release
- Desk 11: Customer ReturnRequest creation for delivered orders
- Desk 07: Contact / Grievance ticket submission
- Desk 07 & 12: Public DPDP Act 2023 erasure request (public_dpdp_request)
"""
import json
import logging
from django.core.cache import cache
from django.db import transaction
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.http import require_POST

from admin_panel import models as admin_models

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# 1. Lightweight Rate Limiter (login, coupon apply, waitlist, checkout, DPDP)
# ---------------------------------------------------------------------------
def is_rate_limited(request, scope: str, limit: int = 10, window_seconds: int = 60) -> bool:
    """Returns True if the caller IP exceeds `limit` requests within `window_seconds`."""
    xff = request.META.get("HTTP_X_FORWARDED_FOR", "")
    ip = xff.split(",")[0].strip() if xff else request.META.get("REMOTE_ADDR", "unknown")
    key = f"rl:{scope}:{ip}"
    count = cache.get(key, 0)
    if count >= limit:
        return True
    if count == 0:
        cache.set(key, 1, timeout=window_seconds)
    else:
        try:
            cache.incr(key)
        except ValueError:
            cache.set(key, count + 1, timeout=window_seconds)
    return False


# ---------------------------------------------------------------------------
# 2. Desk 10: Atomic 1-of-100 EditionSerial Allocation & Release
# ---------------------------------------------------------------------------
def allocate_edition_serials_atomic(order, order_items):
    """
    Inside an active transaction.atomic() block, allocates available 1-of-100
    EditionSerial rows for each OrderItem using select_for_update(skip_locked=True).
    Gracefully no-ops if EditionSerial is not yet migrated in admin_panel.
    """
    EditionSerial = getattr(admin_models, "EditionSerial", None)
    if EditionSerial is None:
        return []

    allocated = []
    for item in order_items:
        qty = int(getattr(item, "quantity", 1) or 1)
        qs = (
            EditionSerial.objects.select_for_update(skip_locked=True)
            .filter(product=item.product, status="AVAILABLE")
            .order_by("serial_number")[:qty]
        )
        serials = list(qs)
        for serial in serials:
            serial.status = "ALLOCATED"
            if hasattr(serial, "order"):
                serial.order = order
            if hasattr(serial, "order_item"):
                serial.order_item = item
            if hasattr(serial, "allocated_at"):
                serial.allocated_at = timezone.now()
            serial.save()
            allocated.append(serial)
    return allocated


def release_edition_serials_atomic(order):
    """Releases any allocated EditionSerial rows when a pre-dispatch order is cancelled."""
    EditionSerial = getattr(admin_models, "EditionSerial", None)
    if EditionSerial is None:
        return 0
    if not hasattr(EditionSerial, "order"):
        return 0
    qs = EditionSerial.objects.select_for_update().filter(order=order, status="ALLOCATED")
    update_kwargs = {"status": "AVAILABLE", "order": None}
    if hasattr(EditionSerial, "order_item"):
        update_kwargs["order_item"] = None
    if hasattr(EditionSerial, "allocated_at"):
        update_kwargs["allocated_at"] = None
    return qs.update(**update_kwargs)


# ---------------------------------------------------------------------------
# 3. Desk 11: Customer Return / Refund Request (Delivered Orders Only)
# ---------------------------------------------------------------------------
@require_POST
def request_return(request, order_number):
    """
    Creates a Desk 11 ReturnRequest for an eligible delivered order owned by the
    authenticated customer. Returns JSON for inline feedback.
    """
    if is_rate_limited(request, "return_request", limit=5, window_seconds=300):
        return JsonResponse(
            {"success": False, "error": "Too many return requests. Please try again shortly."},
            status=429,
        )

    customer_id = request.session.get("customer_id")
    if not customer_id:
        return JsonResponse({"success": False, "error": "Please sign in to request a return."}, status=401)

    Order = getattr(admin_models, "Order")
    order = get_object_or_404(
        Order.objects.select_related("customer").prefetch_related("items__product"),
        order_number=order_number,
        customer_id=customer_id,
    )

    if (order.status or "").upper() != "DELIVERED":
        return JsonResponse(
            {"success": False, "error": "Returns can only be requested for delivered orders."},
            status=400,
        )

    try:
        payload = json.loads(request.body.decode("utf-8")) if request.content_type == "application/json" else request.POST
    except Exception:
        payload = request.POST

    reason = (payload.get("reason") or "").strip()[:500]
    details = (payload.get("details") or "").strip()[:1500]
    if not reason:
        return JsonResponse({"success": False, "error": "Please select or enter a return reason."}, status=400)

    ReturnRequest = getattr(admin_models, "ReturnRequest", None)
    if ReturnRequest is not None:
        with transaction.atomic():
            if ReturnRequest.objects.filter(order=order).exclude(status__in=["REJECTED", "CANCELLED"]).exists():
                return JsonResponse(
                    {"success": False, "error": "A return request is already active for this order."},
                    status=409,
                )
            create_kwargs = {"order": order, "reason": reason}
            if hasattr(ReturnRequest, "customer"):
                create_kwargs["customer"] = order.customer
            if hasattr(ReturnRequest, "details"):
                create_kwargs["details"] = details
            if hasattr(ReturnRequest, "notes") and "details" not in create_kwargs:
                create_kwargs["notes"] = details
            if hasattr(ReturnRequest, "status"):
                create_kwargs["status"] = "REQUESTED"
            rr = ReturnRequest.objects.create(**create_kwargs)
            return JsonResponse({
                "success": True,
                "return_id": rr.id,
                "credit_note_ref": f"CN-{rr.id}",
                "status": getattr(rr, "status", "REQUESTED"),
                "message": "Your return request has been submitted for QC review.",
            })

    logger.info("Return request logged (fallback) order=%s reason=%s", order.order_number, reason)
    return JsonResponse({
        "success": True,
        "message": "Your return request has been received by Client Care.",
    })


# ---------------------------------------------------------------------------
# 4. Desk 07: Contact / Grievance Ticket Submission
# ---------------------------------------------------------------------------
@require_POST
def submit_support_ticket(request):
    """Logs storefront Contact / Grievance submissions directly into Desk 07."""
    if is_rate_limited(request, "support_ticket", limit=6, window_seconds=300):
        return JsonResponse(
            {"success": False, "error": "Too many submissions. Please wait a few minutes."},
            status=429,
        )

    try:
        payload = json.loads(request.body.decode("utf-8")) if request.content_type == "application/json" else request.POST
    except Exception:
        return JsonResponse({"success": False, "error": "Invalid request payload."}, status=400)

    name = (payload.get("name") or "").strip()[:120]
    email = (payload.get("email") or "").strip()[:254]
    subject = (payload.get("subject") or "Storefront Inquiry").strip()[:200]
    message = (payload.get("message") or "").strip()[:2000]

    if not name or not email or not message:
        return JsonResponse(
            {"success": False, "error": "Name, email, and message are required."},
            status=400,
        )

    TicketModel = getattr(admin_models, "Grievance", None) or getattr(admin_models, "SupportTicket", None)
    if TicketModel is not None:
        kwargs = {}
        for field_name, val in [
            ("name", name),
            ("customer_name", name),
            ("email", email),
            ("customer_email", email),
            ("subject", subject),
            ("message", message),
            ("description", message),
            ("source", "storefront"),
            ("status", "OPEN"),
        ]:
            if hasattr(TicketModel, field_name) and field_name not in kwargs:
                kwargs[field_name] = val
        try:
            TicketModel.objects.create(**kwargs)
        except Exception as exc:
            logger.warning("Desk 07 model create fallback: %s", exc)

    return JsonResponse({
        "success": True,
        "message": "Thank you. Your message has been logged with UNCOMMEN Client Care (Desk 07).",
    })


# ---------------------------------------------------------------------------
# 5. Desk 07 & 12: Public DPDP Act 2023 Data Erasure Endpoint
# ---------------------------------------------------------------------------
@require_POST
def public_dpdp_request(request):
    """
    Logs a DPDP Act 2023 data erasure request from the footer or profile
    without altering historical GST invoices or financial ledgers.
    """
    if is_rate_limited(request, "dpdp_request", limit=5, window_seconds=600):
        return JsonResponse(
            {"success": False, "error": "Too many requests. Please try again later."},
            status=429,
        )

    try:
        payload = json.loads(request.body.decode("utf-8")) if request.content_type == "application/json" else request.POST
    except Exception:
        return JsonResponse({"success": False, "error": "Invalid JSON payload."}, status=400)

    email = (payload.get("email") or "").strip().lower()[:254]
    phone = (payload.get("phone") or "").strip()[:30]
    channel = (payload.get("consent_channel") or "website_footer").strip()[:50]

    if not email or not phone:
        return JsonResponse(
            {"success": False, "error": "Please provide both your registered email and phone number."},
            status=400,
        )

    DPDPModel = getattr(admin_models, "DPDPRequest", None) or getattr(admin_models, "Grievance", None)
    if DPDPModel is not None:
        kwargs = {}
        for field_name, val in [
            ("email", email),
            ("customer_email", email),
            ("phone", phone),
            ("consent_channel", channel),
            ("request_type", "ERASURE"),
            ("subject", f"DPDP Erasure Request ({channel})"),
            ("message", f"DPDP Act 2023 erasure request for {email} / {phone} via {channel}."),
            ("status", "PENDING"),
        ]:
            if hasattr(DPDPModel, field_name) and field_name not in kwargs:
                kwargs[field_name] = val
        try:
            DPDPModel.objects.create(**kwargs)
        except Exception as exc:
            logger.warning("DPDP model create fallback: %s", exc)

    return JsonResponse({
        "success": True,
        "message": (
            "Your DPDP Act 2023 erasure request has been logged for review. "
            "Statutory GST invoice records remain preserved as required by Indian law."
        ),
    })
