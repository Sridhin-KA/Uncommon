from django.contrib import admin
from .models import *


admin.site.register(Admin)
admin.site.register(Category)
admin.site.register(Product)
admin.site.register(VendorBill)
admin.site.register(VendorPayment)
admin.site.register(VendorBillLine)
admin.site.register(VendorPaymentAllocation)
admin.site.register(Supplier)
admin.site.register(PurchaseOrder)
admin.site.register(PurchaseOrderLine)
admin.site.register(Feedback)
admin.site.register(GoodsReceipt)
admin.site.register(GoodsReceiptLine)
admin.site.register(AdminProfile)

for _erp_model in (
    OperatingExpense,
    AdminProfile,
    AdminRecoveryCode,
    AdminAuditLog,
    EncryptedB2BInvoiceFile,
    EditionSerial,
    ReturnRequest,
    CustomerErasureRecord,
):
    if _erp_model not in admin.site._registry:
        admin.site.register(_erp_model)
