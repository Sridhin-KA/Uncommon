from django.urls import path
from admin_panel import views

urlpatterns = [
    # ---- Auth ---------------------------------------------------------------
    path("first", views.home, name="home"),
    path("login", views.login, name="login"),
    path("logout", views.admin_logout, name="admin_logout"),
    path("verify-finance-access/", views.verify_finance_password, name="verify_finance_password"),

    # ---- Dashboard ----------------------------------------------------------
    path("", views.admin_index, name="admin_index_root"),
    path("index/", views.admin_index, name="admin_index"),

    # ---- Financial and tax reports ------------------------------------------
    path("api/admin/finance/weekly/", views.admin_finance_weekly, name="admin_finance_weekly"),
    path("api/admin/finance/gst/", views.admin_tax_gst, name="admin_tax_gst"),
    path("finance/gst/<str:table>.csv", views.admin_tax_csv, name="admin_tax_csv"),
    path("finance/ledger/<str:fy>.csv", views.admin_ledger_csv, name="admin_ledger_csv"),

    # ---- Customers ----------------------------------------------------------
    path("customers/", views.view_customers, name="view_customers"),
    path("customers/edit/<int:id>/", views.edit_customer, name="edit_customer"),
    path("customers/delete/<int:id>/", views.delete_customer, name="delete_customer"),

    # ---- Products -----------------------------------------------------------
    path("products/", views.view_products, name="view_products"),
    path("products/add/", views.add_product, name="add_product"),
    path("products/<int:id>/move-to-inventory/", views.move_product_to_inventory, name="move_product_to_inventory"),
    path("products/edit/<int:id>/", views.edit_product, name="edit_product"),
    path("products/delete/<int:id>/", views.delete_product, name="delete_product"),

    # ---- Categories ---------------------------------------------------------
    path("categories/", views.view_categories, name="view_categories"),
    path("categories/add/", views.add_category, name="add_category"),
    path("categories/edit/<int:id>/", views.edit_category, name="edit_category"),
    path("categories/delete/<int:id>/", views.delete_category, name="delete_category"),

    # ---- Orders -------------------------------------------------------------
    path("orders/", views.view_orders, name="view_orders"),
    path("orders/status/<int:id>/", views.update_order_status, name="update_order_status"),

    # ---- Feedback -----------------------------------------------------------
    path("view_feedback", views.admin_feedback, name="admin_feedback"),
    path("feedback/add/<str:order_number>/<int:product_id>/", views.add_feedback, name="add_feedback"),
    path("feedback/delete/<int:feedback_id>/", views.delete_feedback, name="delete_feedback"),

    # ---- Purchasing ---------------------------------------------------------
    path("purchases/", views.purchases, name="purchases"),
    path("purchases/desk/", views.purchases, name="view_purchases"),
    path("purchases/create/", views.create_purchase_order, name="create_purchase_order"),
    path("purchases/<int:po_id>/update-status/", views.update_purchase_status, name="update_purchase_status"),

    # Suppliers
    path("purchases/suppliers/create/", views.supplier_create, name="supplier_create"),
    path("purchases/suppliers/<int:supplier_id>/update/", views.supplier_update, name="supplier_update"),
    path("purchases/suppliers/<int:supplier_id>/toggle/", views.supplier_toggle, name="supplier_toggle"),

    # Purchase orders, goods receipts, bills, payments
    path("purchases/orders/create/", views.purchase_order_create, name="purchase_order_create"),
    path("purchases/orders/<int:po_id>/status/", views.purchase_order_status_update, name="purchase_order_status_update"),
    path("purchases/receipts/create/", views.goods_receipt_create, name="goods_receipt_create"),
    path("purchases/bills/create/", views.vendor_bill_create, name="vendor_bill_create"),
    path("purchases/payments/create/", views.vendor_payment_create, name="vendor_payment_create"),

    # ---- ERP Desk APIs ------------------------------------------------------
    path("api/admin/desks/settlement/", views.admin_desk_settlement, name="admin_desk_settlement"),
    path("api/admin/desks/rto/", views.admin_desk_rto, name="admin_desk_rto"),
    path("api/admin/desks/sales/", views.admin_desk_sales, name="admin_desk_sales"),
    path("api/admin/desks/stock/", views.admin_desk_stock, name="admin_desk_stock"),
    path("api/admin/hsn/apply/", views.admin_hsn_apply, name="admin_hsn_apply"),
    path("api/admin/desks/shiprocket/", views.admin_desk_shiprocket, name="admin_desk_shiprocket"),
    path("api/admin/shiprocket/retry/", views.admin_shiprocket_retry, name="admin_shiprocket_retry"),
    path("api/admin/desks/grievance/", views.admin_desk_grievance, name="admin_desk_grievance"),
    path("api/admin/grievance/reply/", views.admin_grievance_reply, name="admin_grievance_reply"),
    path("api/admin/desks/waitlist/", views.admin_desk_waitlist, name="admin_desk_waitlist"),
    path("waitlist/export.csv", views.admin_waitlist_csv, name="admin_waitlist_csv"),
    path("api/admin/desks/expenses/", views.admin_desk_expenses, name="admin_desk_expenses"),
    path("api/admin/expenses/create/", views.admin_expense_create, name="admin_expense_create"),
    path("api/admin/expenses/delete/", views.admin_expense_delete, name="admin_expense_delete"),
    path("api/admin/expenses/void/", views.expense_void, name="expense_void"),

    # ---- Security, RBAC, TOTP 2FA, B2B Vault & DPDP (Merged) ----------------
    path("api/admin/verify-finance-totp/", views.verify_finance_totp, name="verify_finance_totp"),
    path("api/admin/lock-finance/", views.lock_finance_now, name="lock_finance_now"),
    path("api/admin/finance-lock-status/", views.finance_lock_status, name="finance_lock_status"),
    path("api/admin/staff/<int:staff_id>/role/", views.update_staff_role, name="update_staff_role"),
    path("api/admin/audit-logs/", views.audit_log_list, name="audit_log_list"),
    path("api/admin/staff/", views.admin_staff_list, name="admin_staff_list"),
    path("api/admin/desks/editions/", views.admin_desk_editions, name="admin_desk_editions"),
    path("api/admin/desks/returns/", views.admin_desk_returns, name="admin_desk_returns"),
    path("api/admin/returns/sync-razorpay/", views.admin_returns_sync_razorpay, name="admin_returns_sync_razorpay"),
    path("api/admin/returns/issue-refund/", views.admin_return_issue_refund, name="admin_return_issue_refund"),
    path("api/admin/desks/coupons/", views.admin_desk_coupons, name="admin_desk_coupons"),
    path("api/admin/coupons/create/", views.admin_coupon_create, name="admin_coupon_create"),
    path("api/admin/coupons/toggle/", views.admin_coupon_toggle, name="admin_coupon_toggle"),
    path("api/admin/coupons/broadcast/", views.admin_coupon_broadcast, name="admin_coupon_broadcast"),

    # COD Verification & Shiprocket Sync (both template & RESTful aliases)
    path("api/admin/shiprocket/confirm-cod/", views.approve_cod_and_push_shiprocket, name="confirm_cod_push_sr"),
    path("api/admin/shiprocket/cancel-cod/", views.cancel_fake_cod, name="cancel_fake_cod_sr"),
    path("api/admin/shiprocket/sync-awb/", views.sync_shiprocket_awb, name="sync_shiprocket_awb"),
    path("api/admin/orders/<int:order_id>/approve-cod-push/", views.approve_cod_and_push_shiprocket, name="approve_cod_and_push_shiprocket"),
    path("api/admin/orders/<int:order_id>/cancel-fake-cod/", views.cancel_fake_cod, name="cancel_fake_cod"),

    # Encrypted B2B PDF Vault
    path("api/admin/b2b-vault/", views.b2b_vault_list, name="b2b_vault_list"),
    path("api/admin/b2b/quick-receipt/", views.b2b_quick_receipt, name="b2b_quick_receipt"),
    path("api/admin/b2b-vault/upload/", views.upload_encrypted_b2b_pdf, name="upload_encrypted_b2b_pdf"),
    path("api/admin/b2b-vault/<int:file_id>/decrypt/", views.decrypt_b2b_pdf, name="decrypt_b2b_pdf"),

    # DPDP Act (Sec 12) Erasure (both template & RESTful aliases)
    path("api/admin/dpdp/erase/<int:customer_id>/", views.dpdp_erase_customer, name="dpdp_erase_customer_api"),
    path("api/admin/customers/<int:customer_id>/dpdp-erase/", views.dpdp_erase_customer, name="dpdp_erase_customer"),

    # ---- Utilities ----------------------------------------------------------
    path("uncommen/", views.admin_login, name="admin_login"),
    path("test-email/", views.test_email, name="test_email"),
]

# Apply centralized URL-level RBAC after URL declarations. Authentication routes
# remain public; all other admin routes fail closed unless explicitly mapped.
from admin_panel.security import route_access_required

_PUBLIC_ADMIN_ROUTES = {"home", "login", "admin_login", "admin_logout", "add_feedback"}
for _pattern in urlpatterns:
    if _pattern.name and _pattern.name not in _PUBLIC_ADMIN_ROUTES:
        _pattern.callback = route_access_required(_pattern.name)(_pattern.callback)
        