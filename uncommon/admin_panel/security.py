'''
UNCOMMEN Admin Security Layer
- PBKDF2 password verification
- Server-side RBAC decorators (@role_required, @finance_required)
- 15-minute TOTP 2FA Finance Unlock + manual Lock + 5-attempt 15-min lockout
- AES-256-GCM field & PDF encryption + HMAC-SHA256 blind index
- Append-only AdminAuditLog helper
'''
import base64
import hashlib
import hmac
import os
import secrets
from datetime import timedelta
from functools import wraps

import pyotp
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from django.conf import settings
from django.contrib.auth.hashers import check_password, make_password
from django.http import JsonResponse
from django.utils import timezone

FINANCE_UNLOCK_SECONDS = 15 * 60
MAX_FAILED_ATTEMPTS = 5
LOCKOUT_MINUTES = 15


def _get_aes_key() -> bytes:
    raw = os.environ.get("FIELD_ENCRYPTION_KEY_V1") or getattr(settings, "FIELD_ENCRYPTION_KEY_V1", "")
    if not raw:
        raise RuntimeError("FIELD_ENCRYPTION_KEY_V1 must be set in environment variables.")
    key = base64.urlsafe_b64decode(raw.encode("utf-8"))
    if len(key) != 32:
        raise ValueError("FIELD_ENCRYPTION_KEY_V1 must decode to exactly 32 bytes for AES-256-GCM.")
    return key


def encrypt_field(plaintext: str) -> str:
    if not plaintext:
        return ""
    aesgcm = AESGCM(_get_aes_key())
    nonce = os.urandom(12)
    ct = aesgcm.encrypt(nonce, plaintext.encode("utf-8"), None)
    token = base64.urlsafe_b64encode(nonce + ct).decode("ascii")
    return f"v1:gcm:{token}"


def decrypt_field(ciphertext: str) -> str:
    if not ciphertext or not ciphertext.startswith("v1:gcm:"):
        return ciphertext or ""
    raw = base64.urlsafe_b64decode(ciphertext.split("v1:gcm:", 1)[1].encode("ascii"))
    nonce, ct = raw[:12], raw[12:]
    return AESGCM(_get_aes_key()).decrypt(nonce, ct, None).decode("utf-8")


def encrypt_bytes(data: bytes) -> tuple[bytes, str]:
    aesgcm = AESGCM(_get_aes_key())
    nonce = os.urandom(12)
    encrypted = b"UNCM1" + nonce + aesgcm.encrypt(nonce, data, None)
    digest = hashlib.sha256(encrypted).hexdigest()
    return encrypted, digest


def decrypt_bytes(encrypted: bytes) -> bytes:
    if not encrypted.startswith(b"UNCM1"):
        raise ValueError("Invalid encrypted PDF header.")
    nonce = encrypted[5:17]
    ct = encrypted[17:]
    return AESGCM(_get_aes_key()).decrypt(nonce, ct, None)


def blind_index(value: str) -> str:
    secret = (os.environ.get("BLIND_INDEX_KEY") or getattr(settings, "SECRET_KEY", "")).encode("utf-8")
    normalized = (value or "").strip().upper().encode("utf-8")
    return hmac.new(secret, normalized, hashlib.sha256).hexdigest()


def verify_totp_or_backup(admin_profile, code: str) -> bool:
    cleaned = (code or "").strip().upper()
    if not cleaned:
        return False
    if admin_profile.totp_secret and cleaned.isdigit() and len(cleaned) == 6:
        totp = pyotp.TOTP(decrypt_field(admin_profile.totp_secret))
        if totp.verify(cleaned, valid_window=1):
            return True
    for rec in admin_profile.recovery_codes.filter(is_used=False):
        if check_password(cleaned, rec.code_hash):
            rec.is_used = True
            rec.used_at = timezone.now()
            rec.save(update_fields=["is_used", "used_at"])
            return True
    return False


def generate_backup_codes(admin_profile, count: int = 8) -> list[str]:
    from .models import AdminRecoveryCode
    admin_profile.recovery_codes.all().delete()
    plain_codes = []
    for _ in range(count):
        raw = f"UNC-{secrets.token_hex(2).upper()}"
        plain_codes.append(raw)
        AdminRecoveryCode.objects.create(admin=admin_profile, code_hash=make_password(raw))
    return plain_codes


def get_client_ip(request) -> str:
    xff = request.META.get("HTTP_X_FORWARDED_FOR")
    return xff.split(",")[0].strip() if xff else (request.META.get("REMOTE_ADDR") or "0.0.0.0")


def log_admin_action(request, action: str, target: str, status_code: int = 200):
    from .models import AdminAuditLog
    admin = getattr(request, "admin_profile", None)
    AdminAuditLog.objects.create(
        actor_email=admin.email if admin else (request.session.get("admin") or "anonymous"),
        actor_role=admin.role if admin else "UNKNOWN",
        action=action,
        target=target[:255],
        ip_address=get_client_ip(request),
        status_code=status_code,
    )


def _resolve_admin(request):
    from .models import Admin as LegacyAdmin, AdminProfile
    ident = request.session.get("admin")
    if not ident:
        return None
    admin = None
    if isinstance(ident, int) or (isinstance(ident, str) and ident.isdigit()):
        leg = LegacyAdmin.objects.filter(pk=int(ident)).first()
        if leg:
            admin, _ = AdminProfile.objects.get_or_create(
                email=leg.email,
                defaults={
                    "full_name": leg.email.split("@")[0].replace(".", " ").title(),
                    "password_hash": make_password(leg.password),
                    "role": "OPS_STAFF",
                    "is_active": True,
                },
            )
            if not admin.is_active:
                admin = None
    if admin is None:
        admin = AdminProfile.objects.filter(email=str(ident), is_active=True).first()
    request.admin_profile = admin
    return admin


def role_required(*allowed_roles):
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            admin = _resolve_admin(request)
            if not admin:
                return JsonResponse({"success": False, "error": "Authentication required"}, status=401)
            if allowed_roles and admin.role not in allowed_roles:
                log_admin_action(request, "403_FORBIDDEN", f"{request.method} {request.path}", status_code=403)
                return JsonResponse(
                    {"success": False, "error": "Role not permitted", "required": list(allowed_roles), "your_role": admin.role},
                    status=403,
                )
            return view_func(request, *args, **kwargs)
        return _wrapped
    return decorator


def finance_required(view_func):
    @wraps(view_func)
    def _wrapped(request, *args, **kwargs):
        admin = getattr(request, "admin_profile", None) or _resolve_admin(request)
        if not admin:
            return JsonResponse({"success": False, "error": "Authentication required"}, status=401)
        until_ts = request.session.get("finance_access_until", 0)
        if timezone.now().timestamp() > float(until_ts):
            log_admin_action(request, "403_FINANCE_LOCKED", f"{request.method} {request.path}", status_code=403)
            return JsonResponse({"success": False, "error": "Finance 15-minute TOTP unlock required"}, status=403)
        return view_func(request, *args, **kwargs)
    return _wrapped



# URL-level authorization for legacy admin views. View-level decorators remain
# useful as defense in depth; this layer closes gaps on older endpoints.
ROUTE_ROLE_POLICY = {
    # Dashboard entry points
    "admin_index": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},
    "admin_index_root": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},

    # Desk 01 — P&L / financial reporting (read-only data endpoints)
    "admin_finance_weekly": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},
    "admin_ledger_csv": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},

    # Desk 02 — GST / tax. HSN application is a finance write operation.
    "admin_tax_gst": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},
    "admin_tax_csv": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},
    "admin_hsn_apply": {"OWNER", "FINANCE_ADMIN"},

    # Desk 03 — settlements
    "admin_desk_settlement": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},

    # Desk 04 — RTO / returns analysis. OPS may inspect, not mutate this desk.
    "admin_desk_rto": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},

    # Desk 05 — sales / ROAS
    "admin_desk_sales": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},
    # Shared stock data source used by the catalogue / inventory workspace.
    "admin_desk_stock": {"OWNER", "OPS_STAFF", "VIEW_ONLY"},

    # Desk 06 — Shiprocket. Finance and auditors have read-only visibility.
    "admin_desk_shiprocket": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},
    "admin_shiprocket_retry": {"OWNER", "OPS_STAFF"},
    "confirm_cod_push_sr": {"OWNER", "OPS_STAFF"},
    "approve_cod_and_push_shiprocket": {"OWNER", "OPS_STAFF"},
    "cancel_fake_cod_sr": {"OWNER", "OPS_STAFF"},
    "cancel_fake_cod": {"OWNER", "OPS_STAFF"},
    "sync_shiprocket_awb": {"OWNER", "OPS_STAFF"},

    # Desk 07 — grievance and privacy. OPS can reply; erasure is restricted.
    "admin_desk_grievance": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},
    "admin_grievance_reply": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF"},
    "dpdp_erase_customer": {"OWNER", "FINANCE_ADMIN"},
    "dpdp_erase_customer_api": {"OWNER", "FINANCE_ADMIN"},

    # Desk 08 — waitlist. Export is a read operation; VIEW_ONLY is GET-only.
    "admin_desk_waitlist": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},
    "admin_waitlist_csv": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},

    # Desk 09 — expenses. Create / void is restricted to finance roles.
    "admin_desk_expenses": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},
    "admin_expense_create": {"OWNER", "FINANCE_ADMIN"},
    "admin_expense_delete": {"OWNER", "FINANCE_ADMIN"},
    "expense_void": {"OWNER", "FINANCE_ADMIN"},

    # Desk 10 — edition register (read-only in the currently uploaded backend)
    "admin_desk_editions": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},

    # Desk 11 — returns queue (read-only in the currently uploaded backend)
    "admin_desk_returns": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},
    "admin_returns_sync_razorpay": {"OWNER", "FINANCE_ADMIN"},
    "admin_return_issue_refund": {"OWNER", "FINANCE_ADMIN"},

    # Desk 12 — security / staff roles / append-only audit; OWNER only.
    "audit_log_list": {"OWNER"},

    # Desk 13 — coupons & discounts (Finance/Owner write; Staff/Audit read-only)
    "admin_desk_coupons": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},
    "admin_coupon_create": {"OWNER", "FINANCE_ADMIN"},
    "admin_coupon_toggle": {"OWNER", "FINANCE_ADMIN"},
    "admin_coupon_broadcast": {"OWNER", "FINANCE_ADMIN"},
    "admin_staff_list": {"OWNER"},
    "update_staff_role": {"OWNER"},

    # Finance access controls and TOTP management
    "verify_finance_totp": {"OWNER", "FINANCE_ADMIN"},
    "lock_finance_now": {"OWNER", "FINANCE_ADMIN"},
    "finance_lock_status": {"OWNER", "FINANCE_ADMIN", "OPS_STAFF", "VIEW_ONLY"},
    "verify_finance_password": {"OWNER", "FINANCE_ADMIN"},

    # B2B purchasing and encrypted vault
    "purchases": {"OWNER", "FINANCE_ADMIN"},
    "view_purchases": {"OWNER", "FINANCE_ADMIN"},
    "create_purchase_order": {"OWNER", "FINANCE_ADMIN"},
    "supplier_create": {"OWNER", "FINANCE_ADMIN"},
    "supplier_update": {"OWNER", "FINANCE_ADMIN"},
    "supplier_toggle": {"OWNER", "FINANCE_ADMIN"},
    "purchase_order_create": {"OWNER", "FINANCE_ADMIN"},
    "purchase_order_status_update": {"OWNER", "FINANCE_ADMIN"},
    "update_purchase_status": {"OWNER", "FINANCE_ADMIN"},
    "goods_receipt_create": {"OWNER", "FINANCE_ADMIN"},
    "vendor_bill_create": {"OWNER", "FINANCE_ADMIN"},
    "vendor_payment_create": {"OWNER", "FINANCE_ADMIN"},
    "b2b_vault_list": {"OWNER", "FINANCE_ADMIN", "VIEW_ONLY"},
    "b2b_quick_receipt": {"OWNER", "FINANCE_ADMIN"},
    "upload_encrypted_b2b_pdf": {"OWNER", "FINANCE_ADMIN"},
    "decrypt_b2b_pdf": {"OWNER", "FINANCE_ADMIN"},

    # Core catalogue / customer / order operations
    "view_products": {"OWNER", "OPS_STAFF", "VIEW_ONLY"},
    "add_product": {"OWNER", "OPS_STAFF"},
    "move_product_to_inventory": {"OWNER", "OPS_STAFF"},
    "edit_product": {"OWNER", "OPS_STAFF"},
    "delete_product": {"OWNER"},
    "view_categories": {"OWNER", "OPS_STAFF", "VIEW_ONLY"},
    "add_category": {"OWNER", "OPS_STAFF"},
    "edit_category": {"OWNER", "OPS_STAFF"},
    "delete_category": {"OWNER"},
    "view_customers": {"OWNER", "OPS_STAFF", "VIEW_ONLY"},
    "edit_customer": {"OWNER", "OPS_STAFF"},
    "delete_customer": {"OWNER"},
    "view_orders": {"OWNER", "OPS_STAFF", "VIEW_ONLY"},
    "update_order_status": {"OWNER", "OPS_STAFF"},
    "admin_feedback": {"OWNER", "OPS_STAFF", "VIEW_ONLY"},
    "delete_feedback": {"OWNER"},
    "test_email": {"OWNER"},
}


# These endpoints are data reads. Restricting the method centrally prevents a
# future view implementation from accidentally turning a read-only role into a
# write-capable one without an explicit policy change.
ROLE_READ_ONLY_ROUTES = {
    "FINANCE_ADMIN": {
        "admin_desk_rto", "admin_desk_shiprocket", "admin_desk_waitlist",
        "admin_waitlist_csv", "admin_desk_editions", "admin_desk_returns",
    },
    "OPS_STAFF": {"admin_desk_rto", "admin_desk_coupons"},
    "VIEW_ONLY": {
        "admin_finance_weekly", "admin_ledger_csv", "admin_tax_gst",
        "admin_tax_csv", "admin_desk_settlement", "admin_desk_rto",
        "admin_desk_sales", "admin_desk_shiprocket", "admin_desk_grievance",
        "admin_desk_waitlist", "admin_waitlist_csv", "admin_desk_expenses",
        "admin_desk_editions", "admin_desk_returns", "admin_desk_coupons", "admin_desk_stock",
        "view_products", "view_categories", "view_customers", "view_orders",
        "admin_feedback",
    },
}


def route_access_required(route_name):
    """Enforce route and HTTP-method permissions; unknown routes fail closed."""
    def decorator(view_func):
        @wraps(view_func)
        def wrapped(request, *args, **kwargs):
            admin = _resolve_admin(request)
            if not admin:
                return JsonResponse({"success": False, "error": "Authentication required"}, status=401)
            allowed = ROUTE_ROLE_POLICY.get(route_name, {"OWNER"})
            denied = admin.role not in allowed
            safe_method = request.method in {"GET", "HEAD"}
            if admin.role == "VIEW_ONLY" and not safe_method:
                denied = True
            if route_name in ROLE_READ_ONLY_ROUTES.get(admin.role, set()) and not safe_method:
                denied = True
            if denied:
                log_admin_action(request, "403_FORBIDDEN",
                                 f"{request.method} {route_name} {request.path}",
                                 status_code=403)
                return JsonResponse({"success": False, "error": "Role not permitted",
                                     "route": route_name, "your_role": admin.role}, status=403)
            return view_func(request, *args, **kwargs)
        return wrapped
    return decorator


def check_and_record_failure(admin_profile, is_finance: bool = False) -> tuple[bool, str]:
    now = timezone.now()
    if is_finance:
        admin_profile.finance_failed_attempts += 1
        if admin_profile.finance_failed_attempts >= MAX_FAILED_ATTEMPTS:
            admin_profile.finance_locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
            admin_profile.save(update_fields=["finance_failed_attempts", "finance_locked_until"])
            return True, "Too many failed TOTP attempts. Finance unlock locked for 15 minutes."
        admin_profile.save(update_fields=["finance_failed_attempts"])
        return False, f"Invalid TOTP code ({admin_profile.finance_failed_attempts}/{MAX_FAILED_ATTEMPTS})."

    admin_profile.failed_login_attempts += 1
    if admin_profile.failed_login_attempts >= MAX_FAILED_ATTEMPTS:
        admin_profile.locked_until = now + timedelta(minutes=LOCKOUT_MINUTES)
        admin_profile.save(update_fields=["failed_login_attempts", "locked_until"])
        return True, "Account locked for 15 minutes after 5 failed login attempts."
    admin_profile.save(update_fields=["failed_login_attempts"])
    return False, f"Invalid credentials ({admin_profile.failed_login_attempts}/{MAX_FAILED_ATTEMPTS})."