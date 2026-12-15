from django.contrib.sitemaps.views import sitemap
from django.urls import path
from django.views.generic import TemplateView
from admin_panel.views import customer_login
from . import erp_sync, views
from .sitemaps import ProductSitemap, SectionSitemap, StaticViewSitemap

sitemaps = {
    "static": StaticViewSitemap,
    "sections": SectionSitemap,
    "products": ProductSitemap,
}

urlpatterns = [
    path("healthz/", views.healthz, name="healthz"),
    path(
        "delivery/webhook/tracking/",
        views.delivery_tracking_webhook,
        name="delivery_tracking_webhook",
    ),
    path("register/", views.customer_register, name="customer_register"),
    path("login/", customer_login, name="user_login"),
    path("logout/", views.customer_logout, name="customer_logout"),
    path("", views.customer_home, name="customer_home"),
    path(
        "collection/<str:section>/",
        views.section_products,
        name="section_products",
    ),
    path(
        "product/<slug:product_slug>-<int:product_id>/",
        views.product_detail,
        name="product_detail",
    ),
    path(
        "product/<int:product_id>/",
        views.legacy_product_detail,
        name="legacy_product_detail",
    ),
    path(
        "reserve-upcoming/",
        views.upcoming_reservation,
        name="upcoming_reservation",
    ),
    path("bag/", views.bag_view, name="bag_view"),
    path("bag/add/<int:product_id>/", views.add_to_bag, name="add_to_bag"),
    path(
        "bag/update/<int:product_id>/",
        views.update_bag_quantity,
        name="update_bag_quantity",
    ),
    path(
        "bag/remove/<int:product_id>/",
        views.remove_from_bag,
        name="remove_from_bag",
    ),
    path("checkout/", views.checkout, name="checkout"),
    path(
        "checkout/apply-coupon/",
        views.apply_coupon,
        name="apply_coupon",
    ),
    path(
        "checkout/remove-coupon/",
        views.remove_coupon,
        name="remove_coupon",
    ),
    path(
        "order/success/<str:order_number>/",
        views.order_success,
        name="order_success",
    ),
    path(
        "payment/verify/",
        views.verify_razorpay_payment,
        name="verify_razorpay_payment",
    ),
    path(
        "payment/webhook/",
        views.razorpay_webhook,
        name="razorpay_webhook",
    ),
    path("my-orders/", views.my_orders, name="my_orders"),
    path(
        "my-orders/<str:order_number>/",
        views.order_detail,
        name="order_detail",
    ),
    path(
        "my-orders/<str:order_number>/cancel/",
        views.cancel_order,
        name="cancel_order",
    ),
    path("wishlist/", views.wishlist_view, name="wishlist_view"),
    path(
        "wishlist/add/<int:product_id>/",
        views.add_to_wishlist,
        name="add_to_wishlist",
    ),
    path(
        "wishlist/remove/<int:product_id>/",
        views.remove_from_wishlist,
        name="remove_from_wishlist",
    ),
    path(
        "wishlist/move-to-bag/<int:product_id>/",
        views.move_to_bag,
        name="move_to_bag",
    ),
    path("profile/", views.customer_profile, name="customer_profile"),
    path("profile/edit/", views.edit_customer_profile, name="edit_customer_profile"),
    path("addresses/", views.manage_address, name="manage_address"),
    path("addresses/save/", views.save_address, name="save_address"),
    path(
        "addresses/delete/<int:address_id>/",
        views.delete_address,
        name="delete_address",
    ),
    path(
        "feedback/<int:product_id>/",
        views.submit_product_feedback,
        name="submit_product_feedback",
    ),
    path(
        "my-orders/<str:order_number>/return/",
        erp_sync.request_return,
        name="request_return",
    ),
    path(
        "contact/submit/",
        erp_sync.submit_support_ticket,
        name="submit_support_ticket",
    ),
    path(
        "api/dpdp/request/",
        erp_sync.public_dpdp_request,
        name="public_dpdp_request",
    ),
    path("about/", views.legal_page, {"page_slug": "about"}, name="about_page"),
    path("contact/", views.legal_page, {"page_slug": "contact"}, name="contact_page"),
    path("privacy-policy/", views.legal_page, {"page_slug": "privacy-policy"}, name="privacy_policy"),
    path("terms/", views.legal_page, {"page_slug": "terms"}, name="terms_page"),
    path("refund-policy/", views.legal_page, {"page_slug": "refund-policy"}, name="refund_policy"),
    path("shipping-policy/", views.legal_page, {"page_slug": "shipping-policy"}, name="shipping_policy"),
    path("faq/", views.faq_page, name="faq_page"),
    path(
        "sitemap.xml",
        sitemap,
        {"sitemaps": sitemaps},
        name="django.contrib.sitemaps.views.sitemap",
    ),
    path(
        "robots.txt",
        TemplateView.as_view(
            template_name="customer/robots.txt",
            content_type="text/plain",
        ),
        name="robots_txt",
    ),
]
