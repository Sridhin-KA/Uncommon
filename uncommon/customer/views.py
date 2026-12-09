import hmac
import json
import logging
import re
from decimal import Decimal, ROUND_HALF_UP

import razorpay
from django.conf import settings
from django.contrib import messages
from django.contrib.auth.hashers import make_password
from django.core.exceptions import ValidationError
from django.core.mail import send_mail
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Avg, Count, F, Prefetch, Q
from django.http import Http404, HttpResponseBadRequest, JsonResponse
from django.shortcuts import get_object_or_404, redirect, render
from django.urls import reverse
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_POST

from admin_panel.models import Coupon, CouponRedemption, Feedback, Product, Wishlist
from customer.services.invoice import issue_and_email_invoice

from .models import (
    Customer,
    CustomerAddress,
    CustomerErasureRequest,
    CollectionNotificationSubscription,
    Order,
    OrderDailySequence,
    OrderItem,
    Payment,
    ShiprocketShipment,
    UpcomingReservation,
)
from .shiprocket_service import create_shiprocket_order, refresh_shiprocket_tracking

logger = logging.getLogger(__name__)


# ===================================================
# HELPERS
# ===================================================

def get_logged_in_customer(request):
    customer_id = request.session.get("customer_id")
    if not customer_id:
        return None
    return Customer.objects.filter(id=customer_id).first()


def get_profile_customer(request):
    return get_logged_in_customer(request)


def get_bag(request):
    """Return the cart stored in the current session."""
    return request.session.get("bag", {})


def get_razorpay_client():
    key_id = settings.RAZORPAY_KEY_ID
    key_secret = settings.RAZORPAY_KEY_SECRET

    if not key_id or not key_secret:
        raise RuntimeError("Razorpay credentials are not configured.")

    return razorpay.Client(auth=(key_id, key_secret))


def _validate_coupon_for_subtotal(code, order_subtotal, items=None, lock=False):
    """
    Validate a Desk 13 Coupon against order_subtotal.
    Returns (coupon, discount_amount, error_message).
    """
    normalized_code = (code or "").strip().upper()
    if not normalized_code:
        return None, Decimal("0.00"), "Please enter a coupon code."

    queryset = Coupon.objects.select_for_update() if lock else Coupon.objects
    coupon = queryset.filter(code__iexact=normalized_code).first()

    if not coupon or not coupon.is_active:
        return None, Decimal("0.00"), "This coupon code is invalid or inactive."

    now = timezone.now()
    if coupon.valid_from and now < coupon.valid_from:
        return None, Decimal("0.00"), "This coupon is not active yet."

    if coupon.valid_until and now > coupon.valid_until:
        return None, Decimal("0.00"), "This coupon has expired."

    if coupon.usage_limit is not None and coupon.usage_limit > 0:
        if (coupon.used_count or 0) >= coupon.usage_limit:
            return None, Decimal("0.00"), "This coupon has reached its usage limit."

    # Optional rare/limited exclusion if configured on the Coupon model
    if items and getattr(coupon, "exclude_rare", False):
        has_rare = any(
            getattr(item["product"], "is_rare", False)
            or getattr(item["product"], "is_limited", False)
            for item in items
        )
        if has_rare:
            return (
                None,
                Decimal("0.00"),
                "This coupon cannot be applied to The Hundred / limited editions.",
            )

    min_order = Decimal(str(coupon.min_order_amount or "0.00"))
    if order_subtotal < min_order:
        return (
            None,
            Decimal("0.00"),
            f"Minimum order amount of ₹{min_order:.2f} is required for this coupon.",
        )

    raw_discount = Decimal(str(coupon.compute_discount(order_subtotal) or "0.00"))
    discount = max(Decimal("0.00"), min(raw_discount, order_subtotal)).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )

    if discount <= Decimal("0.00"):
        return None, Decimal("0.00"), "This coupon is not applicable to your order."

    return coupon, discount, None


def _record_coupon_redemption_atomic(coupon_code, order, discount_amount):
    """
    Record a Desk 13 CouponRedemption and increment Coupon.used_count atomically.
    Idempotent per order_number. Call inside transaction.atomic().
    """
    normalized_code = (coupon_code or "").strip().upper()
    if not normalized_code or discount_amount <= Decimal("0.00"):
        return None

    if CouponRedemption.objects.filter(order_number=order.order_number).exists():
        return None

    coupon = (
        Coupon.objects
        .select_for_update()
        .filter(code__iexact=normalized_code)
        .first()
    )
    if not coupon:
        return None

    customer_label = (
        getattr(order.customer, "name", "")
        or getattr(order.customer, "email", "")
        or f"Customer #{order.customer_id}"
    )

    redemption = CouponRedemption.objects.create(
        coupon=coupon,
        order_number=order.order_number,
        customer_label=customer_label,
        discount_amount=discount_amount,
        order_total=order.total_amount,
    )

    Coupon.objects.filter(pk=coupon.pk).update(used_count=F("used_count") + 1)
    return redemption


def _release_coupon_redemption_atomic(order_number):
    """
    Release a CouponRedemption if an unfulfilled COD/pending order is cancelled.
    Call inside transaction.atomic().
    """
    redemption = (
        CouponRedemption.objects
        .select_for_update()
        .select_related("coupon")
        .filter(order_number=order_number)
        .first()
    )
    if not redemption:
        return

    coupon_id = redemption.coupon_id
    redemption.delete()

    if coupon_id:
        Coupon.objects.filter(pk=coupon_id, used_count__gt=0).update(
            used_count=F("used_count") - 1
        )


def _compute_bag_items_and_total(bag):
    """
    Build available bag items list and subtotal from session bag dict.
    Never exposes admin-only product cost fields.
    """
    items = []
    total = Decimal("0.00")

    for product_id, quantity in bag.items():
        try:
            product = Product.objects.select_related("category").get(
                id=int(product_id),
                is_archived=False,
            )
            quantity = int(quantity)
        except (Product.DoesNotExist, ValueError, TypeError):
            continue

        if quantity < 1 or product.stock < 1:
            continue

        line_total = (product.price * quantity).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
        total += line_total
        items.append({
            "product": product,
            "quantity": quantity,
            "line_total": line_total,
        })

    total = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)
    return items, total


# ===================================================
# AUTHENTICATION
# ===================================================

def customer_logout(request):
    request.session.pop("customer_id", None)
    request.session.pop("applied_coupon_code", None)
    messages.success(request, "You have been logged out.")
    return redirect("customer_home")


def customer_register(request):
    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        email = request.POST.get("email", "").strip().lower()
        phone = request.POST.get("phone", "").strip()
        username = request.POST.get("username", "").strip()
        password = request.POST.get("password", "")

        if not all([name, email, phone, username, password]):
            return render(request, "admin_panel/auth_page.html", {
                "error": "Please fill in all fields.",
                "name": name,
                "email": email,
                "phone": phone,
                "username": username,
            })

        if Customer.objects.filter(email__iexact=email).exists():
            return render(request, "admin_panel/auth_page.html", {
                "error": "An account with this email already exists.",
                "name": name,
                "email": email,
                "phone": phone,
                "username": username,
            })

        if Customer.objects.filter(username__iexact=username).exists():
            return render(request, "admin_panel/auth_page.html", {
                "error": "This username is already taken.",
                "name": name,
                "email": email,
                "phone": phone,
                "username": username,
            })

        if len(password) < 8:
            return render(request, "admin_panel/auth_page.html", {
                "error": "Password must contain at least 8 characters.",
                "name": name,
                "email": email,
                "phone": phone,
                "username": username,
            })

        # Hash password securely before storing
        Customer.objects.create(
            name=name,
            email=email,
            phone=phone,
            username=username,
            password=make_password(password),
        )

        messages.success(
            request,
            "Your account has been created. Please sign in.",
        )
        return redirect("user_login")

    return render(request, "admin_panel/auth_page.html")


# ===================================================
# STOREFRONT BROWSING
# ===================================================

def customer_home(request):
    products = (
        Product.objects
        .filter(stock__gt=0, is_archived=False)
        .exclude(category__category_name__iexact="Purchase Entries")
        .select_related("category")
        .order_by("-created_at")
    )

    bag = request.session.get("bag", {})
    bag_count = (
        sum(int(qty) for qty in bag.values())
        if isinstance(bag, dict)
        else 0
    )

    collection_counts = (
        Product.objects
        .filter(stock__gt=0, is_archived=False)
        .exclude(category__category_name__iexact="Purchase Entries")
        .aggregate(
            him_count=Count("pk", filter=Q(category__section="HIM")),
            her_count=Count("pk", filter=Q(category__section="HER")),
            rare_count=Count(
                "pk",
                filter=Q(is_rare=True) | Q(is_limited=True) | Q(category__section="RARE"),
            ),
        )
    )

    featured_products = []
    seen_featured = set()
    # Stream rows while selecting the first six unique cards instead of
    # materializing every in-stock product in the queryset cache.
    for product in products.iterator(chunk_size=100):
        identity = (
            product.product_name.strip().casefold(),
            product.category_id,
        )
        if identity in seen_featured:
            continue
        seen_featured.add(identity)
        featured_products.append(product)
        if len(featured_products) == 6:
            break

    context = {
        "customer": get_logged_in_customer(request),
        "featured_products": featured_products,
        "bag_count": bag_count,
        **collection_counts,
    }

    return render(request, "customer/home.html", context)


def section_products(request, section):
    section = section.upper()

    if section not in ("HIM", "HER", "RARE"):
        raise Http404("Section not found")

    customer = get_logged_in_customer(request)

    feedback_queryset = (
        Feedback.objects
        .select_related("customer")
        .order_by("-created_at")
    )

    products_queryset = (
        Product.objects
        .select_related("category")
        .prefetch_related(
            Prefetch(
                "feedbacks",
                queryset=feedback_queryset,
                to_attr="feedback_list",
            )
        )
        .annotate(
            average_rating=Avg("feedbacks__rating"),
            review_count=Count("feedbacks", distinct=True),
        )
        .filter(stock__gt=0, is_archived=False)
        .exclude(category__category_name__iexact="Purchase Entries")
    )

    if section == "RARE":
        products_queryset = products_queryset.filter(
            Q(is_rare=True) | Q(is_limited=True) | Q(category__section="RARE")
        )
        title = "The Hundred"
        subtitle = "Rare objects. Limited numbers. Never ordinary."

        purchased_rare_items = (
            OrderItem.objects
            .filter(order__status="CONFIRMED")
            .filter(Q(product__is_rare=True) | Q(product__is_limited=True))
            .exclude(product__category__category_name__iexact="Purchase Entries")
            .exclude(product__is_archived=True)
            .select_related("order", "product", "order__customer")
            .order_by("order__created_at", "pk")
        )

        purchase_customer_names = list(
            purchased_rare_items.values_list(
                "order__customer__name",
                flat=True,
            ).distinct()
        )
    else:
        products_queryset = products_queryset.filter(category__section=section)
        title = "Him" if section == "HIM" else "Her"
        subtitle = (
            "Objects selected for him."
            if section == "HIM"
            else "A different kind of UNCOMMEN."
        )
        purchased_rare_items = []
        purchase_customer_names = []

    search = request.GET.get("search", "").strip()
    if search:
        products_queryset = products_queryset.filter(
            Q(product_name__icontains=search)
            | Q(description__icontains=search)
            | Q(category__category_name__icontains=search)
        )

    products = list(products_queryset.order_by("-created_at"))

    if customer:
        product_ids = [product.pk for product in products]

        delivered_items = (
            OrderItem.objects
            .filter(
                order__customer=customer,
                order__status="DELIVERED",
                product_id__in=product_ids,
            )
            .select_related("order")
            .order_by("-order__created_at")
        )

        existing_feedback = {
            (feedback.product_id, feedback.order_number): feedback
            for feedback in Feedback.objects.filter(
                customer=customer,
                product_id__in=product_ids,
            )
        }

        review_orders_by_product = {}
        for item in delivered_items:
            order_number = item.order.order_number
            key = (item.product_id, order_number)
            review_orders_by_product.setdefault(item.product_id, [])

            if any(
                row["order_number"] == order_number
                for row in review_orders_by_product[item.product_id]
            ):
                continue

            review_orders_by_product[item.product_id].append({
                "order_number": order_number,
                "feedback": existing_feedback.get(key),
            })

        for product in products:
            product.review_orders = review_orders_by_product.get(product.pk, [])
    else:
        for product in products:
            product.review_orders = []

    for product in products:
        feedback_list = list(getattr(product, "feedback_list", []))
        product.feedback_list = feedback_list
        product.rating_breakdown = []

        for stars in range(5, 0, -1):
            count = sum(1 for review in feedback_list if review.rating == stars)
            total = product.review_count or 0
            product.rating_breakdown.append({
                "stars": stars,
                "count": count,
                "percent": round((count / total) * 100) if total else 0,
            })

    bag = request.session.get("bag", {})
    bag_count = (
        sum(int(qty) for qty in bag.values())
        if isinstance(bag, dict)
        else 0
    )

    return render(
        request,
        "customer/section_products.html",
        {
            "section": section,
            "title": title,
            "subtitle": subtitle,
            "products": products,
            "search": search,
            "customer": customer,
            "bag_count": bag_count,
            "purchased_rare_items": purchased_rare_items,
            "purchase_customer_names": purchase_customer_names,
        },
    )


@require_POST
def subscribe_collection_notifications(request):
    name = request.POST.get("name", "").strip()
    email = request.POST.get("email", "").strip().lower()
    section = request.POST.get("section", "").strip().upper()

    if not name or len(name) > 120:
        return JsonResponse({"success": False, "message": "Please enter your name."}, status=400)
    if len(email) > 254:
        return JsonResponse({"success": False, "message": "Please enter a valid email address."}, status=400)
    try:
        validate_email(email)
    except ValidationError:
        return JsonResponse({"success": False, "message": "Please enter a valid email address."}, status=400)
    if section not in CollectionNotificationSubscription.Section.values:
        return JsonResponse({"success": False, "message": "Please choose a valid collection."}, status=400)

    subscription, created = CollectionNotificationSubscription.objects.update_or_create(
        email=email,
        section=section,
        defaults={"name": name},
    )
    message = (
        f"You're on the list for {subscription.get_section_display()} new arrivals."
        if created
        else f"Your {subscription.get_section_display()} notification is already set."
    )
    return JsonResponse({"success": True, "message": message})


def product_detail(request, product_id):
    product = get_object_or_404(
        Product.objects
        .filter(is_archived=False)
        .exclude(category__category_name__iexact="Purchase Entries")
        .select_related("category")
        .prefetch_related(
            Prefetch(
                "feedbacks",
                queryset=Feedback.objects.select_related("customer").order_by(
                    "-created_at"
                ),
                to_attr="feedback_list",
            )
        )
        .annotate(
            average_rating=Avg("feedbacks__rating"),
            review_count=Count("feedbacks", distinct=True),
        ),
        pk=product_id,
    )

    section = (
        "RARE"
        if product.is_rare or product.is_limited
        else (getattr(product.category, "section", None) or "HIM")
    )

    recommendation_queryset = (
        Product.objects
        .filter(is_archived=False, stock__gt=0)
        .exclude(pk=product.pk)
        .exclude(category__category_name__iexact="Purchase Entries")
        .select_related("category")
    )
    if section == "RARE":
        recommendation_queryset = recommendation_queryset.filter(
            Q(is_rare=True) | Q(is_limited=True) | Q(category__section="RARE")
        )
    else:
        recommendation_queryset = recommendation_queryset.filter(category__section=section)

    recommended_products = list(
        recommendation_queryset
        .filter(category_id=product.category_id)
        .order_by("-created_at")[:4]
    )
    if len(recommended_products) < 4:
        recommended_products.extend(
            recommendation_queryset
            .exclude(pk__in=[item.pk for item in recommended_products])
            .order_by("-created_at")[:4 - len(recommended_products)]
        )

    customer = get_logged_in_customer(request)

    reviews = product.feedback_list
    product.rating_breakdown = []
    for stars in range(5, 0, -1):
        count = sum(1 for review in reviews if review.rating == stars)
        total = product.review_count or 0
        product.rating_breakdown.append({
            "stars": stars,
            "count": count,
            "percent": round((count / total) * 100) if total else 0,
        })

    raw_overview = (product.overview or "").strip()
    product_colour = ""
    product_overview = raw_overview

    colour_match = re.match(
        r"^\s*(?:colour|color)\s*:\s*(.*)$",
        raw_overview,
        flags=re.IGNORECASE | re.DOTALL,
    )

    if colour_match:
        details = colour_match.group(1).strip()
        if "|" in details:
            product_colour, product_overview = details.split("|", 1)
        else:
            legacy_match = re.match(
                r"^(.*?)\s+(?=crafted\s+from\b)(.*)$",
                details,
                flags=re.IGNORECASE | re.DOTALL,
            )
            if legacy_match:
                product_colour = legacy_match.group(1).strip()
                product_overview = legacy_match.group(2).strip()
            else:
                product_colour = details
                product_overview = ""

        product_colour = product_colour.strip(" |–—-:")
        product_overview = product_overview.strip()

    bag = request.session.get("bag", {})
    bag_count = (
        sum(int(qty) for qty in bag.values())
        if isinstance(bag, dict)
        else 0
    )

    return render(
        request,
        "customer/product_detail.html",
        {
            "product": product,
            "product_image_urls": [
                request.build_absolute_uri(image.url)
                for image in (
                    product.image,
                    product.image2,
                    product.image3,
                    product.image4,
                )
                if image
            ],
            "section": section,
            "customer": customer,
            "bag_count": bag_count,
            "product_colour": product_colour,
            "product_overview": product_overview,
            "recommended_products": recommended_products,
        },
    )


@require_POST
def submit_product_feedback(request, product_id):
    """
    Create or update a review for a product.
    A customer can only review a product from an order that is DELIVERED.
    """
    customer_id = request.session.get("customer_id")
    if not customer_id:
        request.session["next_after_login"] = "customer_home"
        messages.info(request, "Please sign in to leave a product review.")
        return redirect("user_login")

    customer = get_object_or_404(Customer, pk=customer_id)
    product = get_object_or_404(
        Product.objects.select_related("category"),
        pk=product_id,
    )

    section = (
        "RARE"
        if product.is_rare or product.is_limited
        else (getattr(product.category, "section", None) or "HIM")
    )

    order_number = request.POST.get("order_number", "").strip()
    comment = request.POST.get("comment", "").strip()

    try:
        rating = int(request.POST.get("rating", ""))
    except (TypeError, ValueError):
        rating = 0

    if not order_number or len(order_number) > 50:
        messages.error(request, "Please select a valid delivered order.")
        return redirect("section_products", section)

    if rating not in range(1, 6):
        messages.error(request, "Please select a rating from 1 to 5 stars.")
        return redirect("section_products", section)

    if not comment or len(comment) > 1000:
        messages.error(request, "Your review must contain 1–1000 characters.")
        return redirect("section_products", section)

    purchased_and_delivered = OrderItem.objects.filter(
        order__customer=customer,
        order__order_number=order_number,
        order__status="DELIVERED",
        product=product,
    ).exists()

    if not purchased_and_delivered:
        messages.error(
            request,
            "Only customers with a delivered purchase can review this product.",
        )
        return redirect("section_products", section)

    _, created = Feedback.objects.update_or_create(
        customer=customer,
        product=product,
        order_number=order_number,
        defaults={
            "rating": rating,
            "comment": comment,
        },
    )

    if created:
        messages.success(request, "Thank you. Your verified review has been published.")
    else:
        messages.success(request, "Your review has been updated.")

    return redirect("section_products", section)


@require_POST
def upcoming_reservation(request):
    name = request.POST.get("name", "").strip()
    email = request.POST.get("email", "").strip()
    interest = request.POST.get("interest", "").strip()
    note = request.POST.get("note", "").strip()

    allowed_interests = [
        "The Hundred — next rare release",
        "Limited-edition product",
        "New product launch",
        "Any upcoming release",
    ]

    if (
        not name
        or len(name) > 120
        or len(email) > 254
        or not email
        or interest not in allowed_interests
        or len(note) > 1000
    ):
        messages.error(request, "Please check your details and try again.")
        return redirect(reverse("customer_home") + "#hundred")

    reservation = UpcomingReservation.objects.create(
        name=name,
        email=email,
        interest=interest,
        note=note,
    )

    subject = "Your reservation request | The Hundred — UNCOMMEN"
    body = f"""
Hello {reservation.name},

Thank you for your interest in The Hundred by UNCOMMEN.

Your reservation request has been received.

Reference: UH-{reservation.pk:06d}
Interest: {reservation.interest}
Date: {reservation.created_at:%d %B %Y}

This email confirms receipt of your request only.
It does not guarantee product availability or confirm a purchase.

Our team will contact you when we have an update.

Made once. Numbered to you.
UNCOMMEN — The House
"""

    try:
        send_mail(
            subject=subject,
            message=body,
            from_email=settings.DEFAULT_FROM_EMAIL,
            recipient_list=[reservation.email],
            fail_silently=False,
        )
        messages.success(
            request,
            "Reservation request received! A confirmation email has been sent.",
        )
    except Exception:
        logger.exception("Failed to send reservation confirmation email")
        messages.warning(
            request,
            "Your request was saved, but the email could not be sent. "
            "Please try again later or contact us.",
        )

    return redirect(reverse("customer_home") + "#hundred")


# ===================================================
# BAG / ACQUISITION
# ===================================================

@require_POST
def add_to_bag(request, product_id):
    product = get_object_or_404(
        Product.objects.filter(is_archived=False).exclude(
            category__category_name__iexact="Purchase Entries"
        ),
        id=product_id,
    )

    bag = request.session.get("bag", {})
    key = str(product.id)

    try:
        current_quantity = int(bag.get(key, 0))
    except (ValueError, TypeError):
        current_quantity = 0

    if product.stock < 1:
        return JsonResponse(
            {"success": False, "message": "This product is out of stock."},
            status=400,
        )

    if current_quantity >= product.stock:
        return JsonResponse(
            {"success": False, "message": "You have added all available stock."},
            status=400,
        )

    bag[key] = current_quantity + 1
    request.session["bag"] = bag
    request.session.modified = True

    return JsonResponse({
        "success": True,
        "message": f"{product.product_name} added to your bag.",
        "bag_count": sum(int(qty) for qty in bag.values()),
    })


@require_POST
def buy_now(request, product_id):
    product = get_object_or_404(
        Product.objects.select_related("category").filter(is_archived=False).exclude(
            category__category_name__iexact="Purchase Entries"
        ),
        id=product_id,
    )

    if product.stock < 1:
        messages.error(request, "This piece is currently sold out.")
        return redirect("section_products", section=product.category.section)

    request.session["buy_now_product_id"] = product.id
    request.session.modified = True
    return redirect("checkout")


def bag_view(request):
    # Opening the regular bag cancels any pending single-piece Buy Now flow.
    request.session.pop("buy_now_product_id", None)
    customer = get_logged_in_customer(request)

    bag = request.session.get("bag", {})
    items = []
    total = Decimal("0.00")
    bag_count = 0
    cleaned_bag = {}

    for product_id, quantity in bag.items():
        try:
            product = Product.objects.select_related("category").get(
                id=int(product_id),
                is_archived=False,
            )
            quantity = int(quantity)
        except (Product.DoesNotExist, ValueError, TypeError):
            continue

        if quantity < 1 or product.stock < 1:
            continue

        quantity = min(quantity, product.stock)
        line_total = (product.price * quantity).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
        total += line_total
        bag_count += quantity
        cleaned_bag[str(product.id)] = quantity

        items.append({
            "product": product,
            "quantity": quantity,
            "line_total": line_total,
        })

    if cleaned_bag != bag:
        request.session["bag"] = cleaned_bag
        request.session.modified = True

    return render(request, "customer/bag.html", {
        "customer": customer,
        "items": items,
        "total": total,
        "bag_count": bag_count,
    })


@require_POST
def update_bag_quantity(request, product_id):
    bag = request.session.get("bag", {})
    product = get_object_or_404(Product, id=product_id)
    key = str(product.id)

    if key not in bag:
        messages.error(request, "This product is not in your bag.")
        return redirect("bag_view")

    try:
        quantity = int(bag[key])
    except (ValueError, TypeError):
        quantity = 1

    action = request.POST.get("action")

    if action == "increase":
        if product.stock < 1:
            bag.pop(key, None)
            messages.error(request, "This product is out of stock.")
        elif quantity < product.stock:
            bag[key] = quantity + 1
            messages.success(request, "Bag quantity updated.")
        else:
            messages.error(
                request,
                f"Only {product.stock} item(s) are available.",
            )
    elif action == "decrease":
        if quantity > 1:
            bag[key] = quantity - 1
            messages.success(request, "Bag quantity updated.")
        else:
            messages.info(
                request,
                "The minimum quantity is 1. Remove the item if you don't want it.",
            )
    else:
        messages.error(request, "Invalid quantity action.")

    request.session["bag"] = bag
    request.session.modified = True
    return redirect("bag_view")


@require_POST
def remove_from_bag(request, product_id):
    bag = request.session.get("bag", {})
    key = str(product_id)

    if key in bag:
        bag.pop(key)
        request.session["bag"] = bag
        request.session.modified = True
        messages.success(request, "Product removed from your bag.")
    else:
        messages.error(request, "This product is not in your bag.")

    return redirect("bag_view")


# ===================================================
# CHECKOUT COUPONS (DESK 13 SYNC)
# ===================================================

@require_POST
def apply_coupon(request):
    """
    Validate a Desk 13 coupon code against the active bag and store in session.
    Supports both JSON AJAX requests and standard form POST fallback.
    """
    is_ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.content_type or "")
    )

    customer = get_logged_in_customer(request)
    if not customer:
        if is_ajax:
            return JsonResponse(
                {"success": False, "error": "Please sign in to apply a coupon."},
                status=401,
            )
        return redirect("user_login")

    bag = request.session.get("bag", {})
    items, total = _compute_bag_items_and_total(bag)
    if not items:
        if is_ajax:
            return JsonResponse(
                {"success": False, "error": "Your acquisition bag is empty."},
                status=400,
            )
        messages.error(request, "Your bag is empty.")
        return redirect("bag_view")

    if "application/json" in (request.content_type or ""):
        try:
            payload = json.loads(request.body.decode("utf-8"))
            code = str(payload.get("code", "")).strip()
        except (ValueError, UnicodeDecodeError):
            code = ""
    else:
        code = request.POST.get("coupon_code", "").strip()

    coupon, discount, error = _validate_coupon_for_subtotal(
        code,
        total,
        items=items,
        lock=False,
    )

    if error:
        if is_ajax:
            return JsonResponse({"success": False, "error": error}, status=400)
        messages.error(request, error)
        return redirect("checkout")

    grand_total = max(Decimal("0.00"), total - discount).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )

    request.session["applied_coupon_code"] = coupon.code
    request.session.modified = True

    if is_ajax:
        return JsonResponse({
            "success": True,
            "code": coupon.code,
            "discount_amount": f"{discount:.2f}",
            "subtotal": f"{total:.2f}",
            "grand_total": f"{grand_total:.2f}",
            "message": f"Coupon {coupon.code} applied — you save ₹{discount:.2f}.",
        })

    messages.success(
        request,
        f"Coupon {coupon.code} applied — you save ₹{discount:.2f}.",
    )
    return redirect("checkout")


@require_POST
def remove_coupon(request):
    """Remove any applied checkout coupon from the session."""
    is_ajax = (
        request.headers.get("X-Requested-With") == "XMLHttpRequest"
        or "application/json" in (request.content_type or "")
    )

    request.session.pop("applied_coupon_code", None)
    request.session.modified = True

    bag = request.session.get("bag", {})
    _, total = _compute_bag_items_and_total(bag)

    if is_ajax:
        return JsonResponse({
            "success": True,
            "subtotal": f"{total:.2f}",
            "discount_amount": "0.00",
            "grand_total": f"{total:.2f}",
            "message": "Coupon removed.",
        })

    messages.info(request, "Coupon removed.")
    return redirect("checkout")


# ===================================================
# CHECKOUT & ORDER CREATION
# ===================================================

def generate_order_number():
    """
    Generate order numbers like UN-261127-0001.
    The sequence resets each day.
    Call this only inside transaction.atomic().
    """
    today = timezone.localdate()

    OrderDailySequence.objects.get_or_create(
        date=today,
        defaults={"last_sequence": 0},
    )

    sequence = (
        OrderDailySequence.objects
        .select_for_update()
        .get(date=today)
    )

    sequence.last_sequence += 1
    sequence.save(update_fields=["last_sequence"])

    return f"UN-{today:%y%m%d}-{sequence.last_sequence:04d}"


def checkout(request):
    customer = get_logged_in_customer(request)

    if not customer:
        request.session["next_after_login"] = "checkout"
        request.session.modified = True
        messages.info(request, "Please log in before checkout.")
        return redirect("user_login")

    buy_now_product_id = request.session.get("buy_now_product_id")
    is_buy_now = buy_now_product_id is not None
    bag = (
        {str(buy_now_product_id): 1}
        if is_buy_now
        else request.session.get("bag", {})
    )
    if not bag:
        messages.info(request, "Your bag is empty.")
        return redirect("bag_view")

    addresses = CustomerAddress.objects.filter(
        customer=customer
    ).order_by("-is_default", "-created_at")

    default_address = addresses.filter(is_default=True).first() or addresses.first()
    selected_address_id = str(default_address.id) if default_address else ""

    # -----------------------------------------------
    # BUILD BAG ITEMS
    # -----------------------------------------------
    items = []
    total = Decimal("0.00")

    for product_id, quantity in bag.items():
        try:
            product = Product.objects.get(id=int(product_id), is_archived=False)
            quantity = int(quantity)
        except (Product.DoesNotExist, ValueError, TypeError):
            continue

        if quantity < 1:
            continue

        if quantity > product.stock:
            if is_buy_now:
                request.session.pop("buy_now_product_id", None)
                request.session.modified = True
            messages.error(
                request,
                f"Only {product.stock} of {product.product_name} are available.",
            )
            return redirect("bag_view")

        line_total = (product.price * quantity).quantize(
            Decimal("0.01"),
            rounding=ROUND_HALF_UP,
        )
        total += line_total
        items.append({
            "product": product,
            "quantity": quantity,
            "line_total": line_total,
        })

    if not items:
        if is_buy_now:
            request.session.pop("buy_now_product_id", None)
        else:
            request.session["bag"] = {}
            request.session.pop("applied_coupon_code", None)
        request.session.modified = True
        messages.error(request, "Your bag contains no available products.")
        return redirect("bag_view")

    total = total.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    # -----------------------------------------------
    # EVALUATE SESSION COUPON (DESK 13)
    # -----------------------------------------------
    applied_coupon = None
    discount_amount = Decimal("0.00")
    session_coupon_code = (request.session.get("applied_coupon_code") or "").strip()

    if session_coupon_code:
        applied_coupon, discount_amount, coupon_err = _validate_coupon_for_subtotal(
            session_coupon_code,
            total,
            items=items,
            lock=False,
        )
        if coupon_err:
            request.session.pop("applied_coupon_code", None)
            request.session.modified = True
            applied_coupon = None
            discount_amount = Decimal("0.00")

    processing_fee = Decimal("0.00")
    shipping_fee = Decimal("0.00")
    grand_total = max(Decimal("0.00"), total - discount_amount).quantize(
        Decimal("0.01"),
        rounding=ROUND_HALF_UP,
    )

    base_context = {
        "customer": customer,
        "items": items,
        "total": total,
        "discount_amount": discount_amount,
        "applied_coupon": applied_coupon,
        "applied_coupon_code": applied_coupon.code if applied_coupon else "",
        "processing_fee": processing_fee,
        "shipping_fee": shipping_fee,
        "grand_total": grand_total,
        "addresses": addresses,
        "selected_address_id": selected_address_id,
    }

    # -----------------------------------------------
    # HANDLE CHECKOUT SUBMISSION
    # -----------------------------------------------
    if request.method == "POST":
        address_action = request.POST.get("address_action", "select")

        if address_action == "select":
            selected_address_id = request.POST.get("address_id", "").strip()
            if not selected_address_id:
                messages.error(request, "Please select a delivery address.")
                ctx = dict(base_context, selected_address_id=selected_address_id)
                return render(request, "customer/checkout.html", ctx)

            selected_address = get_object_or_404(
                CustomerAddress,
                id=selected_address_id,
                customer=customer,
            )

        elif address_action == "new":
            name = request.POST.get("name", "").strip()
            phone = request.POST.get("phone", "").strip()
            address_line = request.POST.get("address_line", "").strip()
            city = request.POST.get("city", "").strip()
            state = request.POST.get("state", "").strip()
            pincode = request.POST.get("pincode", "").strip()

            required_fields = {
                "Name": name,
                "Phone": phone,
                "Address": address_line,
                "City": city,
                "State": state,
                "PIN code": pincode,
            }
            missing_fields = [f for f, v in required_fields.items() if not v]

            if missing_fields:
                messages.error(
                    request,
                    "Please fill in: " + ", ".join(missing_fields),
                )
                ctx = dict(
                    base_context,
                    selected_address_id="",
                    new_address_data=request.POST,
                    show_new_address=True,
                )
                return render(request, "customer/checkout.html", ctx)

            new_address = CustomerAddress(
                customer=customer,
                name=name,
                phone=phone,
                address_line=address_line,
                city=city,
                state=state,
                pincode=pincode,
                is_default=not addresses.exists(),
            )

            try:
                new_address.full_clean()
                new_address.save()
            except ValidationError as exc:
                for field_errors in exc.message_dict.values():
                    for error in field_errors:
                        messages.error(request, error)
                ctx = dict(
                    base_context,
                    selected_address_id="",
                    new_address_data=request.POST,
                    show_new_address=True,
                )
                return render(request, "customer/checkout.html", ctx)

            selected_address = new_address
        else:
            messages.error(request, "Invalid address selection.")
            return redirect("checkout")

        shipping_address = (
            f"{selected_address.name}\n"
            f"{selected_address.phone}\n"
            f"{selected_address.address_line}\n"
            f"{selected_address.city}, {selected_address.state} "
            f"- {selected_address.pincode}"
        )

        payment_method = request.POST.get("payment_method", "PREPAID").strip().upper()
        if payment_method not in ("PREPAID", "COD"):
            messages.error(request, "Please select a valid payment method.")
            return redirect("checkout")

        # Coupon code can come from hidden form input or session
        submitted_coupon_code = (
            request.POST.get("coupon_code")
            or request.session.get("applied_coupon_code")
            or ""
        ).strip().upper()

        order = None
        verified_coupon_code = ""
        verified_discount = Decimal("0.00")

        try:
            with transaction.atomic():
                product_ids = sorted(item["product"].id for item in items)
                locked_products = {
                    product.id: product
                    for product in (
                        Product.objects
                        .select_for_update()
                        .filter(id__in=product_ids)
                        .order_by("id")
                    )
                }

                verified_items = []
                verified_total = Decimal("0.00")

                for item in items:
                    product = locked_products.get(item["product"].id)
                    quantity = item["quantity"]

                    if not product or product.stock < quantity:
                        messages.error(
                            request,
                            f"Insufficient stock for {item['product'].product_name}.",
                        )
                        return redirect("bag_view")

                    verified_items.append((product, quantity))
                    verified_total += product.price * quantity

                verified_total = verified_total.quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )

                # Re-validate coupon atomically inside the order transaction
                locked_coupon = None
                if submitted_coupon_code:
                    locked_coupon, verified_discount, coupon_err = (
                        _validate_coupon_for_subtotal(
                            submitted_coupon_code,
                            verified_total,
                            items=[
                                {"product": p, "quantity": q}
                                for p, q in verified_items
                            ],
                            lock=True,
                        )
                    )
                    if coupon_err:
                        request.session.pop("applied_coupon_code", None)
                        request.session.modified = True
                        messages.error(request, coupon_err)
                        return redirect("checkout")
                    verified_coupon_code = locked_coupon.code

                verified_processing_fee = Decimal("0.00")
                verified_shipping_fee = Decimal("0.00")
                verified_grand_total = max(
                    Decimal("0.00"),
                    verified_total - verified_discount,
                ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

                if payment_method == "PREPAID" and verified_grand_total < Decimal("1.00"):
                    messages.error(
                        request,
                        "Prepaid checkout requires a minimum payable amount of ₹1.00.",
                    )
                    return redirect("checkout")

                order_number = generate_order_number()

                order = Order.objects.create(
                    customer=customer,
                    order_number=order_number,
                    total_amount=verified_grand_total,
                    shipping_address=shipping_address,
                    payment_method=payment_method,
                    payment_status=(
                        "COD_PENDING" if payment_method == "COD" else "PENDING"
                    ),
                    status="PENDING",
                )

                OrderItem.objects.bulk_create([
                    OrderItem(
                        order=order,
                        product=product,
                        quantity=quantity,
                        price=product.price,
                    )
                    for product, quantity in verified_items
                ])

                # COD orders record CouponRedemption immediately (and stay on
                # Shiprocket hold until verified by admin).
                if payment_method == "COD" and verified_coupon_code and verified_discount > 0:
                    _record_coupon_redemption_atomic(
                        verified_coupon_code,
                        order,
                        verified_discount,
                    )

            # -------------------------------------------
            # CASH ON DELIVERY (HELD UNTIL ADMIN VERIFIES)
            # -------------------------------------------
            if payment_method == "COD":
                transaction.on_commit(
                    lambda order_id=order.pk: issue_and_email_invoice(order_id),
                    robust=True,
                )

                if is_buy_now:
                    request.session.pop("buy_now_product_id", None)
                else:
                    request.session["bag"] = {}
                    request.session.pop("applied_coupon_code", None)
                request.session.modified = True

                messages.success(
                    request,
                    "Your Cash on Delivery order has been placed and is on hold "
                    "pending verification by our team.",
                )
                return redirect("order_success", order_number=order.order_number)

            # -------------------------------------------
            # PREPAID CHECKOUT - RAZORPAY
            # -------------------------------------------
            amount_paise = int(verified_grand_total * 100)
            client = get_razorpay_client()

            rzp_notes = {"order_number": order.order_number}
            if verified_coupon_code:
                rzp_notes["coupon_code"] = verified_coupon_code

            razorpay_order = client.order.create({
                "amount": amount_paise,
                "currency": "INR",
                "receipt": order.order_number,
                "notes": rzp_notes,
            })

            payment = Payment.objects.create(
                order=order,
                razorpay_order_id=razorpay_order["id"],
                amount=verified_grand_total,
                currency="INR",
                status="CREATED",
            )

            if is_buy_now:
                direct_orders = request.session.get("buy_now_orders", {})
                direct_orders[order.order_number] = str(buy_now_product_id)
                request.session["buy_now_orders"] = dict(list(direct_orders.items())[-20:])
                request.session.modified = True

            # Track pending coupon per order in session as backup to Razorpay notes
            if verified_coupon_code:
                pending_coupons = request.session.get("pending_order_coupons", {})
                pending_coupons[order.order_number] = verified_coupon_code
                request.session["pending_order_coupons"] = pending_coupons
                request.session.modified = True

        except Exception:
            logger.exception("Failed to initialize checkout")

            if order is not None:
                Order.objects.filter(
                    pk=order.pk,
                    status="PENDING",
                ).update(
                    status="CANCELLED",
                    payment_status="FAILED",
                )

            messages.error(
                request,
                "We couldn't start checkout. Please try again.",
            )
            return redirect("checkout")

        razorpay_data = {
            "key": settings.RAZORPAY_KEY_ID,
            "amount": amount_paise,
            "currency": "INR",
            "order_number": order.order_number,
            "razorpay_order_id": payment.razorpay_order_id,
            "verify_url": reverse("verify_razorpay_payment"),
            "customer_name": (
                getattr(customer, "name", "")
                or getattr(customer, "username", "")
            ),
            "customer_email": getattr(customer, "email", ""),
            "customer_phone": getattr(customer, "phone", ""),
        }

        return render(request, "customer/checkout.html", {
            "customer": customer,
            "items": items,
            "total": verified_total,
            "discount_amount": verified_discount,
            "applied_coupon": applied_coupon,
            "applied_coupon_code": verified_coupon_code,
            "processing_fee": verified_processing_fee,
            "shipping_fee": verified_shipping_fee,
            "grand_total": verified_grand_total,
            "addresses": addresses,
            "selected_address_id": str(selected_address.id),
            "payment_method": payment_method,
            "razorpay_data": razorpay_data,
        })

    return render(request, "customer/checkout.html", base_context)


# ===================================================
# ORDER SUCCESS
# ===================================================

def order_success(request, order_number):
    customer = get_logged_in_customer(request)

    if not customer:
        messages.info(request, "Please log in to view your order.")
        return redirect("user_login")

    order = get_object_or_404(
        Order.objects.prefetch_related("items__product"),
        order_number=order_number,
        customer=customer,
    )

    coupon_redemption = (
        CouponRedemption.objects
        .select_related("coupon")
        .filter(order_number=order.order_number)
        .first()
    )
    items_subtotal = sum(
        (item.price * item.quantity for item in order.items.all()),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    is_cod_hold = order.payment_method == "COD" and order.status == "PENDING"

    return render(request, "customer/order_success.html", {
        "order": order,
        "coupon_redemption": coupon_redemption,
        "items_subtotal": items_subtotal,
        "is_cod_hold": is_cod_hold,
    })


# ===================================================
# PAYMENT FINALIZATION & CALLBACKS
# ===================================================

def _issue_invoice_callback(order_id):
    try:
        logger.info("INVOICE CALLBACK RUNNING: order_id=%s", order_id)
        issue_and_email_invoice(order_id)
    except Exception:
        logger.exception("INVOICE CALLBACK FAILED: order_id=%s", order_id)


def create_shiprocket_after_commit(order_id):
    try:
        order = Order.objects.get(pk=order_id)
        # Prepaid orders auto-push; COD orders stay on hold until verified by admin
        if order.payment_method != "PREPAID":
            logger.info(
                "Skipping auto-Shiprocket push for non-prepaid order %s",
                order.order_number,
            )
            return

        success = create_shiprocket_order(order)
        if not success:
            logger.error(
                "Shiprocket creation returned False for order %s",
                order.order_number,
            )
    except Exception:
        logger.exception(
            "Shiprocket callback failed for order id %s",
            order_id,
        )


def finalize_captured_payment(payment_record, razorpay_payment_id, coupon_code=""):
    """
    Call only after verifying the payment signature and confirming
    that Razorpay reports the expected payment as captured.
    Auto-pushes confirmed PREPAID orders to Shiprocket and records Desk 13
    CouponRedemption if a coupon was applied.
    """
    with transaction.atomic():
        payment = (
            Payment.objects
            .select_for_update()
            .select_related("order")
            .get(pk=payment_record.pk)
        )

        order = (
            Order.objects
            .select_for_update()
            .select_related("customer")
            .get(pk=payment.order_id)
        )

        # Razorpay must not process COD orders.
        if order.payment_method != "PREPAID":
            return False, "This order is not a prepaid order."

        order_items = list(
            OrderItem.objects
            .filter(order=order)
            .order_by("product_id")
        )

        items_subtotal = sum(
            (item.price * item.quantity for item in order_items),
            Decimal("0.00"),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        applied_discount = max(
            Decimal("0.00"),
            items_subtotal - Decimal(str(order.total_amount)),
        ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

        # Idempotency: avoid deducting stock again on retries.
        if order.status == "CONFIRMED" and order.payment_status == "PAID":
            if coupon_code and applied_discount > 0:
                _record_coupon_redemption_atomic(
                    coupon_code,
                    order,
                    applied_discount,
                )

            order_id = order.pk
            transaction.on_commit(
                lambda order_id=order_id: create_shiprocket_after_commit(order_id),
                robust=True,
            )
            transaction.on_commit(
                lambda order_id=order_id: _issue_invoice_callback(order_id),
                robust=True,
            )
            return True, "Payment already confirmed."

        product_ids = sorted({item.product_id for item in order_items})
        locked_products = {
            product.id: product
            for product in (
                Product.objects
                .select_for_update()
                .filter(id__in=product_ids)
                .order_by("id")
            )
        }

        insufficient = []
        for item in order_items:
            product = locked_products.get(item.product_id)
            if not product or product.stock < item.quantity:
                insufficient.append(
                    getattr(product, "product_name", f"Product #{item.product_id}")
                )

        payment.razorpay_payment_id = razorpay_payment_id
        payment.status = "PAID"
        payment.save(update_fields=[
            "razorpay_payment_id",
            "status",
            "updated_at",
        ])

        order.payment_status = "PAID"

        if insufficient:
            order.save(update_fields=["payment_status", "updated_at"])
            return False, (
                "Payment was captured, but stock is insufficient for: "
                + ", ".join(insufficient)
                + ". Manual fulfilment or refund is required."
            )

        for item in order_items:
            product = locked_products[item.product_id]
            product.stock -= item.quantity
            product.save(update_fields=["stock"])

        order.status = "CONFIRMED"
        order.save(update_fields=["status", "payment_status", "updated_at"])

        if coupon_code and applied_discount > 0:
            _record_coupon_redemption_atomic(
                coupon_code,
                order,
                applied_discount,
            )

        order_id = order.pk
        transaction.on_commit(
            lambda order_id=order_id: create_shiprocket_after_commit(order_id),
            robust=True,
        )
        transaction.on_commit(
            lambda order_id=order_id: _issue_invoice_callback(order_id),
            robust=True,
        )

        return True, "Payment confirmed successfully."


@require_POST
def verify_razorpay_payment(request):
    customer = get_logged_in_customer(request)
    if not customer:
        return JsonResponse(
            {"success": False, "error": "Please log in again."},
            status=401,
        )

    try:
        data = json.loads(request.body)
        order_number = data["order_number"]
        razorpay_order_id = data["razorpay_order_id"]
        razorpay_payment_id = data["razorpay_payment_id"]
        razorpay_signature = data["razorpay_signature"]
    except (ValueError, KeyError, TypeError):
        return JsonResponse(
            {"success": False, "error": "Invalid payment response."},
            status=400,
        )

    try:
        payment = Payment.objects.select_related("order").get(
            order__order_number=order_number,
            order__customer=customer,
            razorpay_order_id=razorpay_order_id,
        )
    except Payment.DoesNotExist:
        return JsonResponse(
            {"success": False, "error": "Payment record not found."},
            status=404,
        )

    try:
        client = get_razorpay_client()
        client.utility.verify_payment_signature({
            "razorpay_order_id": razorpay_order_id,
            "razorpay_payment_id": razorpay_payment_id,
            "razorpay_signature": razorpay_signature,
        })

        remote_payment = client.payment.fetch(razorpay_payment_id)
        expected_amount = int(payment.amount * 100)

        if (
            remote_payment.get("order_id") != payment.razorpay_order_id
            or int(remote_payment.get("amount", -1)) != expected_amount
            or remote_payment.get("currency") != payment.currency
        ):
            return JsonResponse(
                {"success": False, "error": "Payment details do not match."},
                status=400,
            )

        if remote_payment.get("status") != "captured":
            payment.status = "PENDING"
            payment.save(update_fields=["status", "updated_at"])

            Order.objects.filter(
                pk=payment.order_id,
                payment_status__in=["PENDING", "FAILED"],
            ).update(payment_status="PENDING")

            return JsonResponse(
                {
                    "success": False,
                    "error": (
                        "Payment is not captured yet. Please wait before "
                        "retrying or contact support if money was deducted."
                    ),
                },
                status=409,
            )

        notes = remote_payment.get("notes") or {}
        pending_coupons = request.session.get("pending_order_coupons", {})
        coupon_code = (
            (notes.get("coupon_code") if isinstance(notes, dict) else "")
            or pending_coupons.get(payment.order.order_number, "")
            or request.session.get("applied_coupon_code", "")
        )

        success, message = finalize_captured_payment(
            payment,
            razorpay_payment_id,
            coupon_code=coupon_code,
        )

        if not success:
            return JsonResponse(
                {"success": False, "error": message},
                status=409,
            )

        direct_orders = request.session.get("buy_now_orders", {})
        direct_buy_product_id = direct_orders.get(payment.order.order_number)
        if direct_buy_product_id is not None:
            if str(request.session.get("buy_now_product_id")) == str(direct_buy_product_id):
                request.session.pop("buy_now_product_id", None)
        else:
            request.session["bag"] = {}
            request.session.pop("applied_coupon_code", None)
        if payment.order.order_number in pending_coupons:
            pending_coupons.pop(payment.order.order_number, None)
            request.session["pending_order_coupons"] = pending_coupons
        request.session.modified = True

        return JsonResponse({
            "success": True,
            "redirect_url": reverse(
                "order_success",
                kwargs={"order_number": payment.order.order_number},
            ),
        })

    except razorpay.errors.SignatureVerificationError:
        return JsonResponse(
            {"success": False, "error": "Payment signature verification failed."},
            status=400,
        )
    except Exception:
        logger.exception("Razorpay payment verification/finalization failed")
        return JsonResponse(
            {
                "success": False,
                "error": (
                    "We couldn't confirm the payment status. Do not pay again "
                    "immediately; contact support if money was deducted."
                ),
            },
            status=502,
        )


@csrf_exempt
@require_POST
def razorpay_webhook(request):
    """
    Handles Razorpay payment.captured and payment.failed events.
    Webhook secret is separate from the Razorpay API secret.
    """
    signature = request.headers.get("X-Razorpay-Signature", "")
    webhook_secret = settings.RAZORPAY_WEBHOOK_SECRET

    if not signature or not webhook_secret:
        return HttpResponseBadRequest("Missing webhook signature or secret.")

    try:
        client = get_razorpay_client()
        client.utility.verify_webhook_signature(
            request.body.decode("utf-8"),
            signature,
            webhook_secret,
        )
        event_data = json.loads(request.body)
    except Exception:
        logger.exception("Razorpay webhook signature verification failed")
        return HttpResponseBadRequest("Invalid webhook.")

    event = event_data.get("event")
    entity = (
        event_data.get("payload", {})
        .get("payment", {})
        .get("entity", {})
    )

    if event not in ("payment.captured", "payment.failed"):
        return JsonResponse({"received": True})

    razorpay_order_id = entity.get("order_id")
    razorpay_payment_id = entity.get("id")

    if not razorpay_order_id or not razorpay_payment_id:
        return JsonResponse({"received": True})

    try:
        payment = Payment.objects.select_related("order").get(
            razorpay_order_id=razorpay_order_id
        )
    except Payment.DoesNotExist:
        return JsonResponse({"received": False}, status=404)

    if event == "payment.failed":
        with transaction.atomic():
            payment = Payment.objects.select_for_update().get(pk=payment.pk)
            order = Order.objects.select_for_update().get(pk=payment.order_id)

            if payment.status != "PAID":
                payment.status = "FAILED"
                payment.save(update_fields=["status", "updated_at"])

                if order.payment_status != "PAID":
                    order.payment_status = "FAILED"
                    order.save(update_fields=["payment_status", "updated_at"])

        return JsonResponse({"received": True})

    try:
        expected_amount = int(payment.amount * 100)
        received_amount = int(entity.get("amount", -1))
    except (TypeError, ValueError):
        return HttpResponseBadRequest("Invalid captured payment amount.")

    if (
        entity.get("status") != "captured"
        or received_amount != expected_amount
        or entity.get("currency") != payment.currency
    ):
        return HttpResponseBadRequest("Captured payment details do not match.")

    notes = entity.get("notes") or {}
    coupon_code = notes.get("coupon_code", "") if isinstance(notes, dict) else ""

    try:
        success, message = finalize_captured_payment(
            payment,
            razorpay_payment_id,
            coupon_code=coupon_code,
        )

        if not success:
            logger.error(
                "Razorpay captured payment needs manual resolution. "
                "Order: %s | Payment: %s | Reason: %s",
                payment.order.order_number,
                razorpay_payment_id,
                message,
            )

        return JsonResponse({
            "received": True,
            "success": success,
            "message": message,
        })

    except Exception:
        logger.exception(
            "Razorpay webhook processing failed for order %s",
            razorpay_order_id,
        )
        return JsonResponse({"received": False}, status=500)


# ===================================================
# SHIPROCKET TRACKING WEBHOOK
# ===================================================

@csrf_exempt
@require_POST
def delivery_tracking_webhook(request):
    """
    Receive Shiprocket tracking updates.
    Configure the same token in Shiprocket's webhook settings and
    Django's SHIPROCKET_WEBHOOK_SECRET setting.
    """
    expected_token = getattr(settings, "SHIPROCKET_WEBHOOK_SECRET", "")
    received_token = request.headers.get("x-api-key", "")

    if not expected_token or not received_token or not hmac.compare_digest(
        str(received_token), str(expected_token)
    ):
        return JsonResponse({"received": False, "error": "Unauthorized"}, status=401)

    try:
        payload = json.loads(request.body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return JsonResponse({"received": False, "error": "Invalid JSON"}, status=400)

    if not isinstance(payload, dict):
        return JsonResponse({"received": False, "error": "Invalid payload"}, status=400)

    awb = str(payload.get("awb") or payload.get("awb_code") or "").strip()
    if not awb:
        return JsonResponse({"received": False, "error": "Missing AWB"}, status=400)

    current_label = str(
        payload.get("current_status")
        or payload.get("shipment_status")
        or payload.get("status")
        or "Tracking update"
    ).strip()

    try:
        current_status_id = int(
            payload.get("shipment_status_id")
            or payload.get("current_status_id")
            or 0
        )
    except (TypeError, ValueError):
        current_status_id = 0

    scans = payload.get("scans") or []
    if not isinstance(scans, list):
        scans = []

    clean_scans = [scan for scan in scans if isinstance(scan, dict)]

    try:
        with transaction.atomic():
            shipment = (
                ShiprocketShipment.objects
                .select_for_update()
                .select_related("order")
                .get(awb_code=awb)
            )

            history = shipment.tracking_history or []
            if not isinstance(history, list):
                history = []

            known = {
                (
                    str(row.get("date", "")),
                    str(row.get("status", "")),
                    str(row.get("activity", "")),
                    str(row.get("location", "")),
                )
                for row in history
                if isinstance(row, dict)
            }

            for scan in clean_scans:
                key = (
                    str(scan.get("date", "")),
                    str(scan.get("status", "")),
                    str(scan.get("activity", "")),
                    str(scan.get("location", "")),
                )
                if key not in known:
                    history.append(scan)
                    known.add(key)

            shipment.courier_name = payload.get("courier_name") or shipment.courier_name
            shipment.current_status_label = current_label[:150]
            shipment.tracking_history = history
            shipment.estimated_delivery_date = (
                payload.get("etd") or shipment.estimated_delivery_date
            )

            if current_status_id in (7, 10):
                shipment.status = "DELIVERED" if current_status_id == 7 else "RTO"
                if current_status_id == 7 and shipment.order.status != "CANCELLED":
                    Order.objects.filter(pk=shipment.order_id).update(status="DELIVERED")
            elif current_status_id in (8, 45):
                shipment.status = "CANCELLED"
            elif current_status_id in (9, 14, 40, 41, 46):
                shipment.status = "RTO"
            elif current_status_id == 17:
                shipment.status = "OUT_FOR_DELIVERY"
            elif current_status_id in (6, 18, 38, 39, 50, 51, 54, 55, 56, 57):
                shipment.status = "IN_TRANSIT"
            elif current_status_id == 42:
                shipment.status = "PICKED_UP"
            elif current_status_id in (3, 4, 5, 19, 27):
                shipment.status = "PICKUP_PENDING"

            shipment.save(update_fields=[
                "courier_name",
                "current_status_label",
                "tracking_history",
                "estimated_delivery_date",
                "status",
                "updated_at",
            ])

            if shipment.order.status != "CANCELLED":
                if shipment.status in (
                    "PICKED_UP",
                    "IN_TRANSIT",
                    "OUT_FOR_DELIVERY",
                    "DELIVERED",
                ):
                    new_order_status = (
                        "DELIVERED" if shipment.status == "DELIVERED" else "SHIPPED"
                    )
                    Order.objects.filter(pk=shipment.order_id).exclude(
                        status="CANCELLED"
                    ).update(status=new_order_status)

    except ShiprocketShipment.DoesNotExist:
        logger.warning("Shiprocket webhook received unknown AWB: %s", awb)
        return JsonResponse({"received": True, "matched": False}, status=200)
    except Exception:
        logger.exception("Delivery tracking webhook processing failed for AWB %s", awb)
        return JsonResponse({"received": False}, status=500)

    return JsonResponse({"received": True, "matched": True}, status=200)


# ===================================================
# CUSTOMER ORDERS
# ===================================================

def my_orders(request):
    customer = get_logged_in_customer(request)
    if not customer:
        return redirect("user_login")

    orders = (
        Order.objects
        .filter(customer=customer)
        .prefetch_related("items__product")
        .order_by("-created_at")
    )

    return render(request, "customer/my_orders.html", {
        "customer": customer,
        "orders": orders,
    })


def order_detail(request, order_number):
    customer = get_logged_in_customer(request)
    if not customer:
        return redirect("user_login")

    order = get_object_or_404(
        Order.objects.prefetch_related("items__product"),
        order_number=order_number,
        customer=customer,
    )

    shipment = getattr(order, "shipment", None)

    status_text = ""
    if shipment:
        status_text = " ".join(
            str(value or "")
            for value in [
                getattr(shipment, "status", ""),
                getattr(shipment, "current_status_label", ""),
            ]
        ).upper()
        status_text = status_text.replace("-", " ").replace("_", " ")

    if "DELIVERED" in status_text:
        shipment_progress = 4
    elif "OUT FOR DELIVERY" in status_text:
        shipment_progress = 3
    elif "IN TRANSIT" in status_text or "EN ROUTE" in status_text:
        shipment_progress = 2
    elif "PICKED UP" in status_text or "PICKUP DONE" in status_text:
        shipment_progress = 1
    else:
        shipment_progress = 0

    tracking_history = (
        shipment.tracking_history
        if shipment and isinstance(shipment.tracking_history, list)
        else []
    )

    coupon_redemption = (
        CouponRedemption.objects
        .select_related("coupon")
        .filter(order_number=order.order_number)
        .first()
    )
    items_subtotal = sum(
        (item.price * item.quantity for item in order.items.all()),
        Decimal("0.00"),
    ).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP)

    is_cod_hold = order.payment_method == "COD" and order.status == "PENDING"

    return render(request, "customer/order_detail.html", {
        "customer": customer,
        "order": order,
        "shipment": shipment,
        "tracking_history": tracking_history,
        "shipment_progress": shipment_progress,
        "coupon_redemption": coupon_redemption,
        "items_subtotal": items_subtotal,
        "is_cod_hold": is_cod_hold,
    })


@require_POST
def cancel_order(request, order_number):
    customer = get_logged_in_customer(request)
    if not customer:
        return redirect("user_login")

    with transaction.atomic():
        order = get_object_or_404(
            Order.objects.select_for_update(),
            order_number=order_number,
            customer=customer,
        )

        # Only pending orders can be cancelled by customers.
        # Note: stock is NOT deducted while an order is PENDING (stock is only
        # deducted upon CONFIRMED), so we must NOT increment stock here.
        if order.status != "PENDING":
            messages.error(request, "Only pending orders can be cancelled.")
            return redirect("order_detail", order_number=order.order_number)

        # Release any Desk 13 coupon redemption recorded for a pending COD order
        _release_coupon_redemption_atomic(order.order_number)

        order.status = "CANCELLED"
        order.save(update_fields=["status", "updated_at"])

    messages.success(request, "Your order has been cancelled successfully.")
    return redirect("my_orders")


# ===================================================
# WISHLIST (PRIVATE VAULT)
# ===================================================

def wishlist_view(request):
    customer = get_logged_in_customer(request)

    if customer:
        wishlist_products = (
            Product.objects
            .filter(wishlisted_by__customer=customer, is_archived=False)
            .select_related("category")
            .order_by("-wishlisted_by__created_at")
        )
    else:
        wishlist_ids = request.session.get("wishlist", [])
        wishlist_products = Product.objects.filter(
            id__in=wishlist_ids,
            is_archived=False,
        ).select_related("category")

        product_map = {product.id: product for product in wishlist_products}
        wishlist_products = [
            product_map[int(product_id)]
            for product_id in wishlist_ids
            if str(product_id).isdigit() and int(product_id) in product_map
        ]

    return render(request, "customer/wishlist.html", {
        "customer": customer,
        "wishlist_products": wishlist_products,
        "wishlist_count": len(wishlist_products),
    })


@require_POST
def add_to_wishlist(request, product_id):
    product = get_object_or_404(Product, id=product_id, is_archived=False)
    customer = get_logged_in_customer(request)

    if customer:
        Wishlist.objects.get_or_create(customer=customer, product=product)
    else:
        wishlist = [str(pid) for pid in request.session.get("wishlist", [])]
        if str(product.id) not in wishlist:
            wishlist.append(str(product.id))
        request.session["wishlist"] = wishlist
        request.session.modified = True

    messages.success(request, "Product added to your wishlist.")
    return redirect("wishlist_view")


@require_POST
def remove_from_wishlist(request, product_id):
    customer = get_logged_in_customer(request)

    if customer:
        Wishlist.objects.filter(customer=customer, product_id=product_id).delete()
    else:
        wishlist = request.session.get("wishlist", [])
        request.session["wishlist"] = [
            str(pid) for pid in wishlist if str(pid) != str(product_id)
        ]
        request.session.modified = True

    messages.success(request, "Product removed from your wishlist.")
    return redirect("wishlist_view")


@require_POST
def move_to_bag(request, product_id):
    product = get_object_or_404(Product, id=product_id, is_archived=False)

    if product.stock < 1:
        messages.error(request, "This product is currently out of stock.")
        return redirect("wishlist_view")

    bag = request.session.get("bag", {})
    bag = {
        str(pid): int(quantity)
        for pid, quantity in bag.items()
        if str(pid).isdigit() and str(quantity).isdigit() and int(quantity) > 0
    }

    product_key = str(product.id)
    current_quantity = bag.get(product_key, 0)

    if current_quantity >= product.stock:
        messages.error(
            request,
            f"You already have the maximum available quantity of "
            f"{product.product_name} in your bag.",
        )
        return redirect("wishlist_view")

    bag[product_key] = current_quantity + 1
    request.session["bag"] = bag
    request.session.modified = True

    customer = get_logged_in_customer(request)
    if customer:
        Wishlist.objects.filter(customer=customer, product=product).delete()
    else:
        wishlist = request.session.get("wishlist", [])
        request.session["wishlist"] = [
            str(pid) for pid in wishlist if str(pid) != str(product.id)
        ]
        request.session.modified = True

    messages.success(request, "Product moved to your bag.")
    return redirect("bag_view")


# ===================================================
# PROFILE & ADDRESSES
# ===================================================

def customer_profile(request):
    customer = get_profile_customer(request)

    if not customer:
        messages.info(request, "Please sign in to view your profile.")
        return redirect("user_login")

    orders = Order.objects.filter(customer=customer).order_by("-created_at")
    customer_address = (
        CustomerAddress.objects
        .filter(customer=customer)
        .order_by("-is_default", "-created_at")
        .first()
    )

    return render(request, "customer/profile.html", {
        "customer": customer,
        "orders": orders,
        "total_orders": orders.count(),
        "delivered_orders": orders.filter(status="DELIVERED").count(),
        "customer_address": customer_address,
    })


def edit_customer_profile(request):
    customer = get_profile_customer(request)

    if not customer:
        messages.info(request, "Please sign in to edit your profile.")
        return redirect("user_login")

    if request.method == "POST":
        name = request.POST.get("name", "").strip()
        email = request.POST.get("email", "").strip().lower()
        username = request.POST.get("username", "").strip()
        phone = request.POST.get("phone", "").strip()

        if not all([name, email, username, phone]):
            messages.error(request, "Please fill in all fields.")
        elif Customer.objects.filter(email__iexact=email).exclude(pk=customer.pk).exists():
            messages.error(request, "That email is already registered.")
        elif Customer.objects.filter(username__iexact=username).exclude(pk=customer.pk).exists():
            messages.error(request, "That username is already taken.")
        else:
            customer.name = name
            customer.email = email
            customer.username = username
            customer.phone = phone
            customer.save()

            messages.success(request, "Your profile has been updated.")
            return redirect("customer_profile")

    return render(request, "customer/edit_profile.html", {"customer": customer})


def manage_address(request):
    """Redirect to profile where the embedded address editor lives."""
    return redirect("customer_profile")


@require_POST
def save_address(request):
    customer_id = request.session.get("customer_id")
    if not customer_id:
        messages.error(request, "Please log in first.")
        return redirect("user_login")

    customer = get_object_or_404(Customer, id=customer_id)

    name = request.POST.get("name", "").strip()
    phone = request.POST.get("phone", "").strip()
    address_line = request.POST.get("address_line", "").strip()
    city = request.POST.get("city", "").strip()
    state = request.POST.get("state", "").strip()
    pincode = request.POST.get("pincode", "").strip()

    if not all([name, phone, address_line, city, state, pincode]):
        messages.error(request, "Please fill in all address fields.")
        return redirect("customer_profile")

    if not pincode.isdigit() or len(pincode) != 6:
        messages.error(request, "Enter a valid 6-digit PIN code.")
        return redirect("customer_profile")

    phone_digits = "".join(char for char in phone if char.isdigit())
    if (
        len(phone_digits) < 10
        or len(phone_digits) > 15
        or any(char not in "0123456789+()- " for char in phone)
    ):
        messages.error(request, "Enter a valid phone number.")
        return redirect("customer_profile")

    with transaction.atomic():
        address = (
            CustomerAddress.objects
            .filter(customer=customer, is_default=True)
            .first()
        )
        if address is None:
            address = (
                CustomerAddress.objects
                .filter(customer=customer)
                .order_by("-created_at")
                .first()
            )
        if address is None:
            address = CustomerAddress(customer=customer)

        CustomerAddress.objects.filter(
            customer=customer,
            is_default=True,
        ).exclude(pk=address.pk).update(is_default=False)

        address.name = name
        address.phone = phone
        address.address_line = address_line
        address.city = city
        address.state = state
        address.pincode = pincode
        address.is_default = True
        address.save()

    messages.success(request, "Delivery address saved successfully.")
    return redirect("customer_profile")


@require_POST
def delete_address(request, address_id):
    customer_id = request.session.get("customer_id")
    if not customer_id:
        messages.error(request, "Please log in first.")
        return redirect("user_login")

    customer = get_object_or_404(Customer, id=customer_id)
    address = get_object_or_404(CustomerAddress, id=address_id, customer=customer)

    was_default = address.is_default
    address.delete()

    if was_default:
        next_address = (
            CustomerAddress.objects
            .filter(customer=customer)
            .order_by("-created_at")
            .first()
        )
        if next_address:
            next_address.is_default = True
            next_address.save(update_fields=["is_default"])

    messages.success(request, "Address deleted successfully.")
    return redirect("customer_profile")


# ===================================================
# STANDALONE LEGAL & TRUST PAGES (SEO & CONSOLE VERIFICATION)
# ===================================================

LEGAL_PAGES_CONTENT = {
    "about": {
        "slug": "about",
        "kicker": "The Story Behind the Collection",
        "title": "About UNCOMMEN",
        "meta_title": "About UNCOMMEN — Numbered Limited-Edition Luxury India",
        "meta_description": "Discover UNCOMMEN's ethos: singular lifestyle artifacts crafted across India, strictly capped at 100 individually numbered pieces per design and never restocked.",
        "lead": "Exclusivity Preserved. Restocks Forbidden.",
        "sections": [
            {
                "heading": "The Luxury of Being One in 100",
                "paragraphs": [
                    "In an era governed by mass production, individuality has become the ultimate luxury. UNCOMMEN was forged for the discerning few who refuse to conform.",
                    "Our sourcing team works with heritage ateliers and master craftsmen across India to curate singular pieces under an unyielding mandate: a maximum of 100 individually numbered pieces are ever issued per design.",
                ],
            },
            {
                "heading": "Our Permanent Vault Promise",
                "paragraphs": [
                    "Once your order is sealed, your unique serial number is recorded to your name. When the 100th piece of a design is claimed, it enters our permanent vault—never restocked or reproduced.",
                ],
                "bullets": [
                    "<strong>The Century Limit:</strong> Every design is capped at 100 iterations globally.",
                    "<strong>Exclusive Ownership:</strong> Each acquisition is individually numbered.",
                    "<strong>Vaulted in Perpetuity:</strong> No reprints, no duplicates, no exceptions.",
                ],
            },
        ],
    },
    "contact": {
        "slug": "contact",
        "kicker": "Personal Service, Considered",
        "title": "Contact Us",
        "meta_title": "Contact UNCOMMEN — Support & Grievance Redressal India",
        "meta_description": "Reach UNCOMMEN customer support and grievance redressal at Contact@uncommen.in or +91 7051259897 for order assistance, authentication, and sourcing inquiries.",
        "lead": "Direct support for your reserved edition, order status, or bespoke sourcing inquiry.",
        "sections": [
            {
                "heading": "Customer Support",
                "paragraphs": [
                    '<strong>General Inquiries &amp; Support:</strong> <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a>',
                    '<strong>Direct Line / Escalations:</strong> <a href="tel:+917051259897">+91 7051259897</a>',
                ],
            },
            {
                "heading": "Grievance Redressal",
                "paragraphs": [
                    'For priority assistance with an order, authentication, or delivery issue, email <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a> with your Order Number or call <a href="tel:+917051259897">+91 7051259897</a>.',
                    "Our team typically responds within 24–48 business hours.",
                ],
            },
        ],
    },
    "privacy-policy": {
        "slug": "privacy-policy",
        "kicker": "Data Protection & Transparency",
        "title": "Privacy Policy",
        "meta_title": "Privacy Policy & DPDP Act 2023 — UNCOMMEN India",
        "meta_description": "Read UNCOMMEN's Privacy Policy covering order data, Razorpay payments, Shiprocket delivery, and your DPDP Act 2023 data erasure rights in India.",
        "lead": "How UNCOMMEN collects, protects, and respects your personal data under Indian law.",
        "show_dpdp_form": True,
        "sections": [
            {
                "heading": "Information We Collect",
                "paragraphs": [
                    "We collect only the details required to fulfill your orders and support your account: your name, email address, phone number, shipping address, and order history.",
                ],
            },
            {
                "heading": "Payments & Logistics Partners",
                "paragraphs": [
                    "Online payments are processed securely through Razorpay; UNCOMMEN never stores your card, UPI PIN, or banking credentials. Delivery details are shared solely with our logistics partners (including Shiprocket) to dispatch and track your shipment.",
                ],
            },
            {
                "heading": "Your Rights & Contact",
                "paragraphs": [
                    'For privacy questions or grievances, email <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a> or call <a href="tel:+917051259897">+91 7051259897</a>, or submit a formal erasure request below.',
                ],
            },
        ],
    },
    "terms": {
        "slug": "terms",
        "kicker": "House Policies",
        "title": "Terms of Service",
        "meta_title": "Terms of Service — UNCOMMEN India",
        "meta_description": "Review UNCOMMEN's Terms of Service covering numbered editions, pricing in INR, prepaid and COD orders, intellectual property, and Indian governing law.",
        "lead": "The terms governing access to www.uncommen.in and acquisitions from UNCOMMEN.",
        "sections": [
            {
                "heading": "Products, Pricing & Availability",
                "paragraphs": [
                    "All prices are listed in Indian Rupees (INR) inclusive of applicable GST. Because each design is strictly limited, stock is allocated upon order confirmation.",
                ],
            },
            {
                "heading": "Orders, Payments & Verification",
                "paragraphs": [
                    "Prepaid orders placed via Razorpay are confirmed immediately upon payment capture and queued for Shiprocket dispatch. Cash on Delivery (COD) orders remain pending until verified by our team.",
                ],
            },
            {
                "heading": "Governing Law",
                "paragraphs": [
                    "These terms are governed by the laws of India. For questions, contact <a href=\"mailto:Contact@uncommen.in\">Contact@uncommen.in</a>.",
                ],
            },
        ],
    },
    "refund-policy": {
        "slug": "refund-policy",
        "kicker": "Returns, Cancellations & Refunds",
        "title": "Refund & Returns Policy",
        "meta_title": "Refund & Returns Policy — UNCOMMEN India",
        "meta_description": "Learn about UNCOMMEN's return eligibility, damaged item replacements, pending order cancellations, and Razorpay refund timelines across India.",
        "lead": "Clear guidance on order cancellations, return eligibility, and refunds.",
        "sections": [
            {
                "heading": "Order Cancellations",
                "paragraphs": [
                    "You may cancel an order directly from your Order Details page while its status is Pending. Once confirmed or dispatched, cancellations are no longer available.",
                ],
            },
            {
                "heading": "Damaged, Defective or Incorrect Items",
                "paragraphs": [
                    'If an item arrives damaged, defective, or incorrect, contact <a href="mailto:Contact@uncommen.in">Contact@uncommen.in</a> with your Order Number and unboxing photos/video so our team can assist promptly.',
                ],
            },
            {
                "heading": "Refund Timelines",
                "paragraphs": [
                    "Approved refunds for prepaid orders are issued back to the original payment method via Razorpay within standard banking settlement timelines.",
                ],
            },
        ],
    },
    "shipping-policy": {
        "slug": "shipping-policy",
        "kicker": "Dispatch & Delivery Across India",
        "title": "Shipping & Delivery Policy",
        "meta_title": "Shipping & Delivery Policy — UNCOMMEN India",
        "meta_description": "Complimentary insured shipping across India on UNCOMMEN orders via Shiprocket, with live AWB tracking and COD verification details.",
        "lead": "Complimentary shipping across India with end-to-end Shiprocket tracking.",
        "sections": [
            {
                "heading": "Shipping Charges",
                "paragraphs": [
                    "UNCOMMEN offers complimentary shipping across India at no extra cost.",
                ],
            },
            {
                "heading": "Dispatch & COD Verification",
                "paragraphs": [
                    "Prepaid orders auto-push to Shiprocket upon confirmation. Cash on Delivery (COD) orders remain on hold until verified by our team before dispatch.",
                ],
            },
            {
                "heading": "Tracking Your Order",
                "paragraphs": [
                    "Once shipped, your courier name, AWB number, and live milestone timeline are visible directly inside your Order Details page.",
                ],
            },
        ],
    },
}


def legal_page(request, page_slug):
    page = LEGAL_PAGES_CONTENT.get(page_slug)
    if not page:
        raise Http404("Page not found")
    customer = get_logged_in_customer(request)
    return render(request, "customer/legal_page.html", {
        "page": page,
        "customer": customer,
    })
import json
from django.http import JsonResponse
from django.views.decorators.http import require_POST


@require_POST
def public_dpdp_request(request):
    try:
        data = json.loads(request.body.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return JsonResponse(
            {"success": False, "error": "Invalid JSON payload."},
            status=400,
        )

    email = str(data.get("email", "")).strip()
    phone = str(data.get("phone", "")).strip()

    if not email or not phone:
        return JsonResponse(
            {"success": False, "error": "Please provide both email and phone number."},
            status=400,
        )

    request_record = CustomerErasureRequest(email=email, phone=phone)
    try:
        request_record.full_clean()
    except ValidationError:
        return JsonResponse(
            {"success": False, "error": "Enter a valid email address and phone number."},
            status=400,
        )
    request_record.save()

    return JsonResponse({
        "success": True,
        "message": (
            f"Request #{request_record.pk} was received for identity verification. "
            "Your data has not been erased automatically."
        ),
        "request_id": request_record.pk,
    })
