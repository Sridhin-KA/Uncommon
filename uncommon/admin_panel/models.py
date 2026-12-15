from decimal import Decimal
from django.core.exceptions import PermissionDenied
from django.db import models
from django.utils.text import slugify

# Create your models here.


class Admin(models.Model):
    email = models.EmailField(unique=True)
    password = models.CharField(max_length=255)

    def __str__(self):
        return self.email


class Category(models.Model):

    SECTION_CHOICES = [
        ('HIM', 'Him'),
        ('HER', 'Her'),
        ('RARE', 'Rare'),
    ]

    section = models.CharField(
        max_length=10,
        choices=SECTION_CHOICES
    )

    category_name = models.CharField(
        max_length=100
    )

    description = models.TextField(
        blank=True
    )

    def __str__(self):
        return f"{self.section} - {self.category_name}"
    
    


class Product(models.Model):
    category = models.ForeignKey(
        Category,
        on_delete=models.PROTECT,
        related_name="products"
    )

    product_name = models.CharField(max_length=150)

    overview = models.CharField(max_length=1000, blank=True)
    description = models.TextField(blank=True)

    price = models.DecimalField(
        max_digits=10,
        decimal_places=2
    )

    # Financial and GST information
    cost_price = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="Purchase or manufacturing cost per unit"
    )

    gst_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        null=True,
        blank=True,
        help_text="GST percentage, e.g. 5.00 or 18.00"
    )

    hsn_code = models.CharField(
        max_length=20,
        blank=True,
        default="",
        help_text="HSN or SAC code for GST reporting"
    )

    packaging_cost = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("120.00"),
        help_text="Internal packaging cost per unit (Admin only)"
    )

    est_shiprocket_cost = models.DecimalField(
        max_digits=10,
        decimal_places=2,
        default=Decimal("85.00"),
        help_text="Estimated Shiprocket freight cost per unit (Admin only)"
    )

    stock = models.PositiveIntegerField(default=0)

    image = models.ImageField(
        upload_to="products/",
        blank=True,
        null=True
    )

    image2 = models.ImageField(
        upload_to="products/",
        blank=True,
        null=True
    )

    image3 = models.ImageField(
        upload_to="products/",
        blank=True,
        null=True
    )

    image4 = models.ImageField(
        upload_to="products/",
        blank=True,
        null=True
    )
    is_archived = models.BooleanField(default=False)
    is_rare = models.BooleanField(default=False)
    is_limited = models.BooleanField(default=False)
        # Shiprocket package information
    weight = models.DecimalField(
        max_digits=8,
        decimal_places=3,
        default=0.500,
        help_text="Packed product weight in KG"
    )

    length = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=20.00,
        help_text="Packed length in CM"
    )

    breadth = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=15.00,
        help_text="Packed breadth in CM"
    )

    height = models.DecimalField(
        max_digits=8,
        decimal_places=2,
        default=10.00,
        help_text="Packed height in CM"
    )
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return self.product_name

    @property
    def url_slug(self):
        return slugify(self.product_name) or "product"

    def get_absolute_url(self):
        from django.urls import reverse

        return reverse(
            "product_detail",
            kwargs={"product_slug": self.url_slug, "product_id": self.pk},
        )


class Wishlist(models.Model):
    customer = models.ForeignKey(
        'customer.Customer',
        on_delete=models.CASCADE,
        related_name='wishlist_items'
    )

    product = models.ForeignKey(
        'admin_panel.Product',
        on_delete=models.CASCADE,
        related_name='wishlisted_by'
    )

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=['customer', 'product'],
                name='unique_customer_wishlist_product'
            )
        ]
        ordering = ['-created_at']

    def __str__(self):
        return f"{self.customer} - {self.product.product_name}"
    
    
    
class Feedback(models.Model):
    customer = models.ForeignKey(
        'customer.Customer',
        on_delete=models.CASCADE,
        related_name='feedbacks'
    )

    product = models.ForeignKey(
        'admin_panel.Product',
        on_delete=models.CASCADE,
        related_name='feedbacks'
    )

    # References the order number for which the product was delivered.
    order_number = models.CharField(max_length=50)

    rating = models.PositiveSmallIntegerField()

    comment = models.TextField(max_length=1000)

    created_at = models.DateTimeField(auto_now_add=True)

    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ['-created_at']
        constraints = [
            models.UniqueConstraint(
                fields=['customer', 'product', 'order_number'],
                name='unique_customer_product_order_feedback'
            ),
            models.CheckConstraint(
                condition=models.Q(rating__gte=1, rating__lte=5),
                name='feedback_rating_between_1_and_5'
            ),
        ]

    def __str__(self):
        return f'{self.customer} - {self.product} ({self.rating}/5)'
    
    
# models.py
# Add these models alongside your existing Product model.

from decimal import Decimal
from django.db import models
from django.core.validators import MinValueValidator, MaxValueValidator
from django.utils import timezone


ZERO = Decimal("0.00")


class Supplier(models.Model):
    """Supplier / vendor master."""

    supplier_code = models.CharField(max_length=30, unique=True)
    company_name = models.CharField(max_length=200)
    contact_person = models.CharField(max_length=150, blank=True)
    email = models.EmailField(blank=True)
    phone = models.CharField(max_length=20, blank=True)
    alternate_phone = models.CharField(max_length=20, blank=True)
    website = models.URLField(blank=True)

    gstin = models.CharField(max_length=15, blank=True, db_index=True)
    pan_number = models.CharField(max_length=10, blank=True)
    tax_registration_type = models.CharField(
        max_length=30,
        choices=[
            ("registered", "Regular Registered"),
            ("composition", "Composition"),
            ("unregistered", "Unregistered"),
            ("overseas", "Overseas"),
        ],
        default="registered",
    )

    billing_address = models.TextField(blank=True)
    billing_city = models.CharField(max_length=100, blank=True)
    billing_state = models.CharField(max_length=100, blank=True)
    billing_state_code = models.CharField(max_length=2, blank=True)
    billing_postal_code = models.CharField(max_length=10, blank=True)
    billing_country = models.CharField(max_length=100, default="India")

    shipping_address = models.TextField(blank=True)
    shipping_city = models.CharField(max_length=100, blank=True)
    shipping_state = models.CharField(max_length=100, blank=True)
    shipping_postal_code = models.CharField(max_length=10, blank=True)
    shipping_country = models.CharField(max_length=100, default="India")

    payment_terms_days = models.PositiveIntegerField(default=30)
    credit_limit = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    opening_balance = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )

    bank_name = models.CharField(max_length=150, blank=True)
    bank_account_name = models.CharField(max_length=150, blank=True)
    bank_account_number = models.CharField(max_length=50, blank=True)
    bank_ifsc = models.CharField(max_length=11, blank=True)
    bank_branch = models.CharField(max_length=150, blank=True)

    notes = models.TextField(blank=True)
    is_active = models.BooleanField(default=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["company_name"]

    def __str__(self):
        return f"{self.supplier_code} - {self.company_name}"


class PurchaseOrder(models.Model):
    """Purchase order header."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        SUBMITTED = "submitted", "Submitted for Approval"
        APPROVED = "approved", "Approved"
        SENT = "sent", "Sent to Supplier"
        PARTIAL = "partial", "Partially Received"
        RECEIVED = "received", "Fully Received"
        CANCELLED = "cancelled", "Cancelled"
        CLOSED = "closed", "Closed"

    class PaymentStatus(models.TextChoices):
        NOT_BILLED = "not_billed", "Not Billed"
        UNPAID = "unpaid", "Unpaid"
        PARTIAL = "partial", "Partially Paid"
        PAID = "paid", "Paid"
        OVERDUE = "overdue", "Overdue"

    po_number = models.CharField(max_length=40, unique=True)
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="purchase_orders",
    )

    order_date = models.DateField(default=timezone.localdate)
    expected_delivery_date = models.DateField(null=True, blank=True)
    validity_date = models.DateField(null=True, blank=True)

    status = models.CharField(
        max_length=20,
        choices=Status.choices,
        default=Status.DRAFT,
        db_index=True,
    )
    payment_status = models.CharField(
        max_length=20,
        choices=PaymentStatus.choices,
        default=PaymentStatus.NOT_BILLED,
    )

    # Snapshot the supplier address at the time of ordering.
    billing_address = models.TextField(blank=True)
    shipping_address = models.TextField(blank=True)
    shipping_city = models.CharField(max_length=100, blank=True)
    shipping_state = models.CharField(max_length=100, blank=True)
    shipping_postal_code = models.CharField(max_length=10, blank=True)

    currency = models.CharField(max_length=3, default="INR")
    exchange_rate = models.DecimalField(
        max_digits=12, decimal_places=6, default=Decimal("1.000000")
    )

    destination_warehouse = models.CharField(max_length=150, blank=True)
    delivery_method = models.CharField(max_length=100, blank=True)
    incoterm = models.CharField(max_length=30, blank=True)
    reference_number = models.CharField(max_length=100, blank=True)

    # Tax treatment.
    place_of_supply = models.CharField(max_length=100, blank=True)
    is_interstate = models.BooleanField(default=False)
    prices_include_tax = models.BooleanField(default=False)

    discount_type = models.CharField(
        max_length=10,
        choices=[("fixed", "Fixed Amount"), ("percent", "Percentage")],
        default="fixed",
    )
    discount_value = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )

    shipping_cost = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )
    other_charges = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )
    adjustment_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )

    # Persisted totals: recalculate from the lines on the server.
    subtotal = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    discount_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    taxable_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    cgst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    sgst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    igst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    total_tax = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    grand_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )

    terms_and_conditions = models.TextField(blank=True)
    internal_notes = models.TextField(blank=True)
    supplier_notes = models.TextField(blank=True)

    created_by = models.CharField(max_length=150, blank=True)
    approved_by = models.CharField(max_length=150, blank=True)
    approved_at = models.DateTimeField(null=True, blank=True)
    sent_at = models.DateTimeField(null=True, blank=True)
    cancelled_at = models.DateTimeField(null=True, blank=True)
    cancellation_reason = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return self.po_number


class PurchaseOrderLine(models.Model):
    """One product line inside a purchase order."""

    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    product = models.ForeignKey(
        "admin_panel.Product",
        on_delete=models.PROTECT,
        related_name="purchase_order_lines",
    )

    description = models.CharField(max_length=255, blank=True)
    supplier_product_code = models.CharField(max_length=100, blank=True)
    unit_of_measure = models.CharField(max_length=30, default="Units")

    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    received_quantity = models.DecimalField(
        max_digits=12, decimal_places=3, default=ZERO
    )
    billed_quantity = models.DecimalField(
        max_digits=12, decimal_places=3, default=ZERO
    )

    unit_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
    )
    discount_percent = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=ZERO,
        validators=[
            MinValueValidator(ZERO),
            MaxValueValidator(Decimal("100")),
        ],
    )

    # Enter the applicable rates for this product.
    gst_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=ZERO,
        validators=[
            MinValueValidator(ZERO),
            MaxValueValidator(Decimal("100")),
        ],
    )
    cgst_rate = models.DecimalField(
        max_digits=5, decimal_places=2, default=ZERO
    )
    sgst_rate = models.DecimalField(
        max_digits=5, decimal_places=2, default=ZERO
    )
    igst_rate = models.DecimalField(
        max_digits=5, decimal_places=2, default=ZERO
    )

    line_subtotal = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    line_discount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    taxable_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    cgst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    sgst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    igst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    line_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )

    expected_delivery_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    class Meta:
        ordering = ["id"]

    def calculate_totals(self):
        self.line_subtotal = self.quantity * self.unit_price
        self.line_discount = (
            self.line_subtotal * self.discount_percent / Decimal("100")
        )
        self.taxable_amount = self.line_subtotal - self.line_discount

        self.cgst_amount = (
            self.taxable_amount * self.cgst_rate / Decimal("100")
        )
        self.sgst_amount = (
            self.taxable_amount * self.sgst_rate / Decimal("100")
        )
        self.igst_amount = (
            self.taxable_amount * self.igst_rate / Decimal("100")
        )
        self.line_total = (
            self.taxable_amount
            + self.cgst_amount
            + self.sgst_amount
            + self.igst_amount
        )

    def save(self, *args, **kwargs):
        self.calculate_totals()
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.purchase_order.po_number} - {self.product}"


class GoodsReceipt(models.Model):
    """Records an actual delivery from the supplier."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        RECEIVED = "received", "Received"
        CANCELLED = "cancelled", "Cancelled"

    receipt_number = models.CharField(max_length=40, unique=True)
    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.PROTECT,
        related_name="goods_receipts",
    )
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="goods_receipts",
    )

    receipt_date = models.DateField(default=timezone.localdate)
    supplier_delivery_note = models.CharField(max_length=100, blank=True)
    carrier_name = models.CharField(max_length=150, blank=True)
    tracking_number = models.CharField(max_length=100, blank=True)
    warehouse = models.CharField(max_length=150, blank=True)

    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    received_by = models.CharField(max_length=150, blank=True)
    inspection_notes = models.TextField(blank=True)
    internal_notes = models.TextField(blank=True)

    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-receipt_date", "-id"]

    def __str__(self):
        return self.receipt_number


class GoodsReceiptLine(models.Model):
    """Quantities received for individual purchase-order lines."""

    receipt = models.ForeignKey(
        GoodsReceipt,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    purchase_order_line = models.ForeignKey(
        PurchaseOrderLine,
        on_delete=models.PROTECT,
        related_name="receipt_lines",
    )

    quantity_received = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    quantity_accepted = models.DecimalField(
        max_digits=12, decimal_places=3, default=ZERO
    )
    quantity_rejected = models.DecimalField(
        max_digits=12, decimal_places=3, default=ZERO
    )
    rejection_reason = models.TextField(blank=True)
    batch_number = models.CharField(max_length=100, blank=True)
    expiry_date = models.DateField(null=True, blank=True)
    notes = models.TextField(blank=True)

    def __str__(self):
        return f"{self.receipt.receipt_number} - {self.purchase_order_line}"


class VendorBill(models.Model):
    """Supplier invoice / accounts payable record."""

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        POSTED = "posted", "Posted"
        PARTIAL = "partial", "Partially Paid"
        PAID = "paid", "Paid"
        CANCELLED = "cancelled", "Cancelled"

    bill_number = models.CharField(max_length=40, unique=True)
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="vendor_bills",
    )
    purchase_order = models.ForeignKey(
        PurchaseOrder,
        on_delete=models.PROTECT,
        related_name="vendor_bills",
        null=True,
        blank=True,
    )

    supplier_invoice_number = models.CharField(max_length=100)
    invoice_date = models.DateField(default=timezone.localdate)
    accounting_date = models.DateField(default=timezone.localdate)
    due_date = models.DateField(null=True, blank=True)

    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.DRAFT,
    )

    currency = models.CharField(max_length=3, default="INR")
    subtotal = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    discount_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    taxable_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    cgst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    sgst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    igst_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    other_charges = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    grand_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    amount_paid = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    amount_due = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )

    attachment = models.FileField(
        upload_to="purchases/vendor_bills/",
        null=True,
        blank=True,
    )
    notes = models.TextField(blank=True)
    created_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["-invoice_date", "-id"]
        constraints = [
            models.UniqueConstraint(
                fields=["supplier", "supplier_invoice_number"],
                name="unique_supplier_invoice_number",
            )
        ]

    def __str__(self):
        return self.bill_number


class VendorBillLine(models.Model):
    """Items charged on a supplier's invoice."""

    bill = models.ForeignKey(
        VendorBill,
        on_delete=models.CASCADE,
        related_name="lines",
    )
    product = models.ForeignKey(
        "admin_panel.Product",
        on_delete=models.PROTECT,
        related_name="vendor_bill_lines",
    )
    purchase_order_line = models.ForeignKey(
        PurchaseOrderLine,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="vendor_bill_lines",
    )

    description = models.CharField(max_length=255, blank=True)
    quantity = models.DecimalField(
        max_digits=12,
        decimal_places=3,
        validators=[MinValueValidator(Decimal("0.001"))],
    )
    unit_price = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(ZERO)],
    )
    discount_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )
    taxable_amount = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )
    cgst_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )
    sgst_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )
    igst_amount = models.DecimalField(
        max_digits=12, decimal_places=2, default=ZERO
    )
    line_total = models.DecimalField(
        max_digits=14, decimal_places=2, default=ZERO
    )

    def __str__(self):
        return f"{self.bill.bill_number} - {self.product}"


class VendorPayment(models.Model):
    """Money paid to a supplier."""

    class Method(models.TextChoices):
        CASH = "cash", "Cash"
        BANK = "bank", "Bank Transfer"
        UPI = "upi", "UPI"
        CARD = "card", "Card"
        CHEQUE = "cheque", "Cheque"
        OTHER = "other", "Other"

    class Status(models.TextChoices):
        DRAFT = "draft", "Draft"
        POSTED = "posted", "Posted"
        CANCELLED = "cancelled", "Cancelled"

    payment_number = models.CharField(max_length=40, unique=True)
    supplier = models.ForeignKey(
        Supplier,
        on_delete=models.PROTECT,
        related_name="payments",
    )
    payment_date = models.DateField(default=timezone.localdate)
    amount = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )
    currency = models.CharField(max_length=3, default="INR")
    method = models.CharField(
        max_length=15, choices=Method.choices, default=Method.BANK
    )
    transaction_reference = models.CharField(max_length=150, blank=True)
    bank_name = models.CharField(max_length=150, blank=True)
    cheque_number = models.CharField(max_length=100, blank=True)

    status = models.CharField(
        max_length=15,
        choices=Status.choices,
        default=Status.DRAFT,
    )
    notes = models.TextField(blank=True)
    created_by = models.CharField(max_length=150, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-payment_date", "-id"]

    def __str__(self):
        return self.payment_number


class VendorPaymentAllocation(models.Model):
    """Allows one payment to settle one or multiple vendor bills."""

    payment = models.ForeignKey(
        VendorPayment,
        on_delete=models.PROTECT,
        related_name="allocations",
    )
    bill = models.ForeignKey(
        VendorBill,
        on_delete=models.PROTECT,
        related_name="payment_allocations",
    )
    amount_allocated = models.DecimalField(
        max_digits=14,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["payment", "bill"],
                name="unique_payment_bill_allocation",
            )
        ]

    def __str__(self):
        return f"{self.payment.payment_number} → {self.bill.bill_number}"


class VoidOnlyQuerySet(models.QuerySet):
    def delete(self):
        raise PermissionDenied("OperatingExpense cannot be bulk-deleted. Use is_voided=True.")


class OperatingExpense(models.Model):
    """Database-backed operating expenses & ad spend feeding Financial Desk (01) and ROAS (05)."""

    class Category(models.TextChoices):
        ADS = "ads", "Advertising & Marketing (Meta / Google)"
        SHIPPING = "shipping", "Shiprocket / Courier Freight"
        PACKAGING = "packaging", "Packaging & Consumables"
        FIXED = "fixed", "Fixed OpEx (Render / Cloudflare / Rent / Salaries)"
        COGS = "cogs", "Extra COGS Adjustment"
        OTHER = "other", "Other Operating Expense"

    expense_date = models.DateField(default=timezone.localdate, db_index=True)
    category = models.CharField(
        max_length=20,
        choices=Category.choices,
        default=Category.ADS,
        db_index=True,
    )
    title = models.CharField(max_length=150)
    vendor = models.CharField(max_length=150, blank=True)
    amount = models.DecimalField(
        max_digits=12,
        decimal_places=2,
        validators=[MinValueValidator(Decimal("0.01"))],
        help_text="Total amount paid in INR (inclusive of GST if applicable)",
    )
    gst_rate = models.DecimalField(
        max_digits=5,
        decimal_places=2,
        default=ZERO,
        validators=[MinValueValidator(ZERO), MaxValueValidator(Decimal("100"))],
    )
    includes_gst = models.BooleanField(default=True)
    gst_amount = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    reference = models.CharField(max_length=100, blank=True)
    notes = models.TextField(blank=True)
    created_by = models.CharField(max_length=150, blank=True)
    is_voided = models.BooleanField(default=False, db_index=True)
    voided_by = models.CharField(max_length=180, blank=True, default="")
    voided_at = models.DateTimeField(null=True, blank=True)
    void_reason = models.CharField(max_length=255, blank=True, default="")
    # Future-proof Meta Marketing API / Google Ads API daily sync columns
    source = models.CharField(
        max_length=20,
        choices=[("MANUAL", "Manual Entry"), ("META_ADS", "Meta Ads API"), ("GOOGLE_ADS", "Google Ads API")],
        default="MANUAL",
        db_index=True,
    )
    external_sync_key = models.CharField(max_length=120, unique=True, null=True, blank=True)
    campaign_id = models.CharField(max_length=80, blank=True, default="")
    ad_clicks = models.PositiveIntegerField(default=0)
    ad_impressions = models.PositiveIntegerField(default=0)
    created_at = models.DateTimeField(auto_now_add=True)

    objects = VoidOnlyQuerySet.as_manager()

    class Meta:
        ordering = ["-expense_date", "-id"]

    def delete(self, *args, **kwargs):
        raise PermissionDenied("OperatingExpense cannot be deleted. Use is_voided=True.")

    @property
    def base_amount(self):
        return max(ZERO, (self.amount or ZERO) - (self.gst_amount or ZERO))

    def save(self, *args, **kwargs):
        amt = Decimal(str(self.amount or "0"))
        rate = Decimal(str(self.gst_rate or "0"))
        if rate > 0:
            if self.includes_gst:
                base = amt / (Decimal("1") + rate / Decimal("100"))
                self.gst_amount = (amt - base).quantize(Decimal("0.01"))
            else:
                self.gst_amount = (amt * rate / Decimal("100")).quantize(Decimal("0.01"))
        else:
            self.gst_amount = ZERO
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.expense_date} · {self.get_category_display()} · ₹{self.amount}"

# =============================================================================
# ERP SECURITY, RBAC, AUDIT, B2B VAULT & DPDP MODELS (Merged)
# =============================================================================

class AdminProfile(models.Model):
    ROLE_CHOICES = [
        ("OWNER", "Owner / Founder"),
        ("FINANCE_ADMIN", "Finance Admin"),
        ("OPS_STAFF", "Operations Staff"),
        ("VIEW_ONLY", "View-Only Auditor"),
    ]
    email = models.EmailField(unique=True)
    full_name = models.CharField(max_length=120, blank=True)
    password_hash = models.CharField(max_length=256)
    role = models.CharField(max_length=20, choices=ROLE_CHOICES, default="OPS_STAFF")
    is_active = models.BooleanField(default=True)
    totp_secret = models.TextField(blank=True, default="")
    totp_enabled = models.BooleanField(default=False)
    failed_login_attempts = models.PositiveSmallIntegerField(default=0)
    locked_until = models.DateTimeField(null=True, blank=True)
    finance_failed_attempts = models.PositiveSmallIntegerField(default=0)
    finance_locked_until = models.DateTimeField(null=True, blank=True)
    created_at = models.DateTimeField(auto_now_add=True)

    def __str__(self):
        return f"{self.email} ({self.role})"


class AdminRecoveryCode(models.Model):
    admin = models.ForeignKey(AdminProfile, on_delete=models.CASCADE, related_name="recovery_codes")
    code_hash = models.CharField(max_length=256)
    is_used = models.BooleanField(default=False)
    used_at = models.DateTimeField(null=True, blank=True)


class AppendOnlyQuerySet(models.QuerySet):
    def delete(self):
        raise PermissionDenied("AdminAuditLog is append-only and cannot be deleted.")

    def update(self, **kwargs):
        raise PermissionDenied("AdminAuditLog is append-only and cannot be modified.")


class AdminAuditLog(models.Model):
    timestamp = models.DateTimeField(auto_now_add=True, db_index=True)
    actor_email = models.CharField(max_length=180)
    actor_role = models.CharField(max_length=32)
    action = models.CharField(max_length=48, db_index=True)
    target = models.CharField(max_length=255)
    ip_address = models.GenericIPAddressField(null=True, blank=True)
    status_code = models.PositiveSmallIntegerField(default=200)

    objects = AppendOnlyQuerySet.as_manager()

    class Meta:
        ordering = ["-timestamp"]

    def delete(self, *args, **kwargs):
        raise PermissionDenied("AdminAuditLog is append-only and cannot be deleted.")

    def save(self, *args, **kwargs):
        if self.pk is not None:
            raise PermissionDenied("AdminAuditLog entries are immutable once created.")
        super().save(*args, **kwargs)


class EncryptedB2BInvoiceFile(models.Model):
    provider = models.CharField(max_length=64, default="Google Drive (Encrypted)")
    folder_name = models.CharField(max_length=120, default="Leather_Suppliers")
    original_filename = models.CharField(max_length=255)
    encrypted_filename = models.CharField(max_length=255)
    supplier_name = models.CharField(max_length=180)
    bill_number = models.CharField(max_length=64, blank=True, default="")
    invoice_number = models.CharField(max_length=80, blank=True, default="")
    amount = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    gst_total = models.DecimalField(max_digits=12, decimal_places=2, default=Decimal("0.00"))
    cipher_version = models.CharField(max_length=32, default="AES-256-GCM · v1")
    sha256_checksum = models.CharField(max_length=64)
    cloud_url = models.URLField(blank=True, default="")
    encrypted_file = models.FileField(upload_to="encrypted_b2b_vault/", null=True, blank=True)
    uploaded_by = models.CharField(max_length=180, blank=True, default="")
    uploaded_at = models.DateTimeField(auto_now_add=True)


class EditionSerial(models.Model):
    STATUS_CHOICES = [
        ("AVAILABLE", "Available"),
        ("ALLOCATED", "Allocated"),
        ("DISPATCHED", "Dispatched"),
        ("RETURNED", "Returned"),
    ]
    serial_code = models.CharField(max_length=40, unique=True)
    product_name = models.CharField(max_length=200)
    order_number = models.CharField(max_length=64, blank=True, default="")
    owner_name = models.CharField(max_length=160, default="Atelier Vault")
    certificate_status = models.CharField(max_length=60, default="Ready")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="AVAILABLE")
    updated_at = models.DateTimeField(auto_now=True)


class ReturnRequest(models.Model):
    order_number = models.CharField(max_length=64, db_index=True)
    customer_name = models.CharField(max_length=160)
    item_name = models.CharField(max_length=200)
    refund_amount = models.DecimalField(max_digits=12, decimal_places=2)
    gst_rate = models.DecimalField(max_digits=5, decimal_places=2, default=Decimal("18.00"))
    reason = models.TextField()
    qc_status = models.CharField(max_length=32, default="Pending QC")
    refund_status = models.CharField(max_length=32, default="Pending")
    credit_note_number = models.CharField(max_length=64, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)


class CustomerErasureRecord(models.Model):
    CONSENT_CHANNELS = [
        ("grievance_desk", "Via Grievance Desk (Titan Mail)"),
        ("dpdp_desk", "Via DPDP Desk (Desk 12)"),
        ("user_profile", "Via User Profile (Frontend Account)"),
        ("website_footer", "Via Website Footer (Privacy / Data Request Form)"),
    ]
    customer_id = models.PositiveIntegerField(db_index=True)
    consent_channel = models.CharField(max_length=32, choices=CONSENT_CHANNELS)
    consent_reference = models.CharField(max_length=120)
    erased_by = models.CharField(max_length=180)
    erased_at = models.DateTimeField(auto_now_add=True)
    retention_note = models.CharField(
        max_length=255,
        default="Personal PII purged per DPDP Sec 12(3); anonymized GST tax invoices retained per GST Sec 36.",
    )

    class Meta:
        ordering = ["-erased_at"]


# =============================================================================
# DESK 13: COUPONS & DISCOUNTS (Synced to Desk 01 P&L, Desk 05 ROAS & Desk 12 Audit)
# =============================================================================

class Coupon(models.Model):
    class DiscountType(models.TextChoices):
        PERCENT = "PERCENT", "Percentage (%)"
        FLAT = "FLAT", "Flat Amount (INR)"

    code = models.CharField(max_length=40, unique=True, db_index=True)
    description = models.CharField(max_length=220, blank=True, default="")
    discount_type = models.CharField(max_length=12, choices=DiscountType.choices, default=DiscountType.PERCENT)
    discount_value = models.DecimalField(max_digits=10, decimal_places=2, validators=[MinValueValidator(Decimal("0.01"))])
    min_order_amount = models.DecimalField(max_digits=10, decimal_places=2, default=ZERO)
    max_discount_amount = models.DecimalField(max_digits=10, decimal_places=2, null=True, blank=True)
    usage_limit = models.PositiveIntegerField(null=True, blank=True)
    used_count = models.PositiveIntegerField(default=0)
    valid_from = models.DateTimeField(null=True, blank=True)
    valid_until = models.DateTimeField(null=True, blank=True)
    is_active = models.BooleanField(default=True, db_index=True)
    created_by = models.CharField(max_length=180, blank=True, default="")
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-created_at"]

    def save(self, *args, **kwargs):
        self.code = (self.code or "").strip().upper()
        super().save(*args, **kwargs)

    def compute_discount(self, order_subtotal: Decimal) -> Decimal:
        amt = Decimal(str(order_subtotal or "0"))
        if amt < (self.min_order_amount or ZERO):
            return ZERO
        if self.discount_type == self.DiscountType.PERCENT:
            disc = (amt * self.discount_value / Decimal("100")).quantize(Decimal("0.01"))
            if self.max_discount_amount is not None:
                disc = min(disc, self.max_discount_amount)
        else:
            disc = min(self.discount_value, amt)
        return max(ZERO, disc.quantize(Decimal("0.01")))

    def __str__(self):
        unit = "%" if self.discount_type == self.DiscountType.PERCENT else " INR"
        return f"{self.code} ({self.discount_value}{unit})"


class CouponRedemption(models.Model):
    coupon = models.ForeignKey(Coupon, on_delete=models.PROTECT, related_name="redemptions")
    order_number = models.CharField(max_length=64, db_index=True)
    customer_label = models.CharField(max_length=160, blank=True, default="")
    discount_amount = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    order_total = models.DecimalField(max_digits=12, decimal_places=2, default=ZERO)
    created_at = models.DateTimeField(auto_now_add=True, db_index=True)

    class Meta:
        ordering = ["-created_at"]

    def __str__(self):
        return f"{self.coupon.code} on {self.order_number} (-₹{self.discount_amount})"
