from django.contrib import admin
from.models import *
# Register your models here.


@admin.register(CustomerErasureRequest)
class CustomerErasureRequestAdmin(admin.ModelAdmin):
    list_display = ("id", "email", "phone", "status", "created_at", "updated_at")
    list_filter = ("status", "created_at")
    search_fields = ("email", "phone")
    readonly_fields = ("created_at", "updated_at")
    list_editable = ("status",)


admin.site.register(Customer)
admin.site.register(Order)
admin.site.register(OrderItem)
admin.site.register(UpcomingReservation)
admin.site.register(CustomerAddress)
admin.site.register(Payment)
admin.site.register(ShiprocketShipment)
admin.site.register(TaxInvoice)
admin.site.register(CollectionNotificationSubscription)