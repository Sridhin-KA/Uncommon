'''
UNCOMMEN Shared ERP Calculation & Integration Services
'''
import csv
import html
import io
import os
import re
from decimal import Decimal, ROUND_HALF_UP

import requests
from django.conf import settings

TWO_PLACES = Decimal("0.01")
SELLER_STATE = (os.environ.get("SELLER_STATE_NAME") or getattr(settings, "SELLER_STATE_NAME", "Karnataka")).strip().lower()


def r2(val) -> Decimal:
    return Decimal(str(val or 0)).quantize(TWO_PLACES, rounding=ROUND_HALF_UP)


def reverse_gst_on_mrp(gross_mrp: Decimal, gst_rate: Decimal, delivery_state: str) -> dict:
    mrp = r2(gross_mrp)
    rate = Decimal(str(gst_rate or 18))
    divisor = Decimal("1") + (rate / Decimal("100"))
    base = r2(mrp / divisor)
    gst = r2(mrp - base)
    is_intra = (delivery_state or "").strip().lower() == SELLER_STATE
    if is_intra:
        cgst = r2(gst / Decimal("2"))
        sgst = r2(gst - cgst)
        igst = Decimal("0.00")
    else:
        cgst = Decimal("0.00")
        sgst = Decimal("0.00")
        igst = gst
    return {
        "mrp": mrp,
        "gst_rate": rate,
        "base_taxable": base,
        "output_gst": gst,
        "is_intra": is_intra,
        "cgst": cgst,
        "sgst": sgst,
        "igst": igst,
    }


def strip_html_for_grievance(raw_body: str, max_len: int = 240) -> str:
    if not raw_body:
        return ""
    text = re.sub(r"(?is)<(script|style).*?>.*?</\1>", " ", raw_body)
    text = re.sub(r"(?i)<!DOCTYPE[^>]*>", " ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    text = html.unescape(text)
    text = re.sub(r"\s+", " ", text).strip()
    return text[:max_len] + ("…" if len(text) > max_len else "")


def normalize_shiprocket_bucket(raw_status: str, awb: str, pay_method: str, order_status: str) -> str:
    if pay_method == "COD" and order_status in ("PENDING", "PENDING_COD"):
        return "verify_cod"
    s = (raw_status or "").upper()
    if "RTO" in s or "CANCEL" in s or "FAIL" in s or order_status == "CANCELLED":
        return "rto"
    if "DELIVERED" in s or order_status == "DELIVERED":
        return "delivered"
    if any(k in s for k in ("TRANSIT", "PICKED", "DISPATCH", "OUT FOR DELIVERY", "OFD", "EN-ROUTE", "SHIPPED")):
        return "transit"
    if not awb:
        return "in_shiprocket"
    return "transit"


def _get_shiprocket_token() -> str:
    email = os.environ.get("SHIPROCKET_EMAIL") or getattr(settings, "SHIPROCKET_EMAIL", "")
    password = os.environ.get("SHIPROCKET_PASSWORD") or getattr(settings, "SHIPROCKET_PASSWORD", "")
    resp = requests.post(
        "https://apiv2.shiprocket.in/v1/external/auth/login",
        json={"email": email, "password": password},
        timeout=15,
    )
    resp.raise_for_status()
    return resp.json()["token"]


def push_order_to_shiprocket_adhoc(order) -> dict:
    '''Pushes order to Shiprocket New Orders ONLY (no AWB/pickup auto-booked, ₹0 deducted).'''
    token = _get_shiprocket_token()
    items_payload = []
    total_weight = Decimal("0.000")
    max_l, max_b, total_h = Decimal("20.00"), Decimal("15.00"), Decimal("10.00")

    for item in order.items.select_related("product").all():
        prod = item.product
        qty = int(item.quantity or 1)
        total_weight += Decimal(str(getattr(prod, "weight", "0.500"))) * qty
        max_l = max(max_l, Decimal(str(getattr(prod, "length", "20.00"))))
        max_b = max(max_b, Decimal(str(getattr(prod, "breadth", "15.00"))))
        total_h = max(total_h, Decimal(str(getattr(prod, "height", "10.00"))))
        items_payload.append({
            "name": prod.product_name,
            "sku": f"UNC-{prod.id}",
            "units": qty,
            "selling_price": str(item.price),
            "hsn": getattr(prod, "hsn_code", "") or "4202",
        })

    payload = {
        "order_id": order.order_number,
        "order_date": order.created_at.strftime("%Y-%m-%d %H:%M"),
        "pickup_location": getattr(settings, "SHIPROCKET_PICKUP_LOCATION", "Primary"),
        "billing_customer_name": order.customer.name,
        "billing_last_name": "",
        "billing_address": order.shipping_address,
        "billing_city": getattr(order, "shipping_city", "") or "Bengaluru",
        "billing_pincode": getattr(order, "shipping_pincode", "") or "560001",
        "billing_state": getattr(order, "shipping_state", "") or "Karnataka",
        "billing_country": "India",
        "billing_email": order.customer.email,
        "billing_phone": order.customer.phone,
        "shipping_is_billing": True,
        "order_items": items_payload,
        "payment_method": "COD" if order.payment_method == "COD" else "Prepaid",
        "sub_total": float(order.total_amount),
        "length": float(max_l),
        "breadth": float(max_b),
        "height": float(total_h),
        "weight": float(max(total_weight, Decimal("0.500"))),
    }

    resp = requests.post(
        "https://apiv2.shiprocket.in/v1/external/orders/create/adhoc",
        json=payload,
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
    )
    resp.raise_for_status()
    return resp.json()


def build_utf8_csv(rows: list[list]) -> str:
    buf = io.StringIO()
    buf.write("\ufeff")
    writer = csv.writer(buf)
    writer.writerows(rows)
    return buf.getvalue()


def fetch_shiprocket_order_details(shiprocket_order_id: str) -> dict:
    """Pull chosen courier, AWB code, status & freight from Shiprocket after admin picks courier."""
    if not shiprocket_order_id:
        return {"success": False, "message": "Missing Shiprocket order ID."}
    token = _get_shiprocket_token()
    resp = requests.get(
        f"https://apiv2.shiprocket.in/v1/external/orders/show/{shiprocket_order_id}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json() or {}
    payload = data.get("data") if isinstance(data.get("data"), dict) else data
    shipments = payload.get("shipments") or {}
    if isinstance(shipments, list):
        shipments = shipments[0] if shipments else {}
    return {
        "success": True,
        "awb_code": shipments.get("awb") or payload.get("awb_code") or "",
        "courier_name": shipments.get("courier") or payload.get("courier_name") or "",
        "shipment_id": str(shipments.get("id") or payload.get("shipment_id") or ""),
        "status": str(payload.get("status") or shipments.get("status") or ""),
        "freight": shipments.get("freight_charges") or payload.get("freight_charges") or 0,
        "raw": data,
    }


def track_shiprocket_awb(awb_code: str) -> dict:
    """Pull live tracking status, courier, EDD & tracking URL from Shiprocket by AWB."""
    if not awb_code:
        return {"success": False, "message": "Missing AWB code."}
    token = _get_shiprocket_token()
    resp = requests.get(
        f"https://apiv2.shiprocket.in/v1/external/courier/track/awb/{awb_code}",
        headers={"Authorization": f"Bearer {token}"},
        timeout=20,
    )
    resp.raise_for_status()
    data = resp.json() or {}
    td = data.get("tracking_data") or {}
    tracks = td.get("shipment_track") or []
    latest = tracks[0] if tracks else {}
    return {
        "success": True,
        "awb_code": awb_code,
        "courier_name": latest.get("courier_name") or "",
        "current_status": latest.get("current_status") or "",
        "edd": latest.get("edd") or "",
        "tracking_url": td.get("track_url") or "",
        "activities": td.get("shipment_track_activities") or [],
        "raw": data,
    }