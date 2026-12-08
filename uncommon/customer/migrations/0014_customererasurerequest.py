from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("customer", "0013_order_coupon_code_order_discount_amount"),
    ]

    operations = [
        migrations.CreateModel(
            name="CustomerErasureRequest",
            fields=[
                (
                    "id",
                    models.BigAutoField(
                        auto_created=True,
                        primary_key=True,
                        serialize=False,
                        verbose_name="ID",
                    ),
                ),
                ("email", models.EmailField(db_index=True, max_length=254)),
                ("phone", models.CharField(max_length=20)),
                (
                    "status",
                    models.CharField(
                        choices=[
                            ("RECEIVED", "Received"),
                            ("VERIFYING", "Identity verification"),
                            ("COMPLETED", "Completed"),
                            ("DECLINED", "Declined"),
                        ],
                        db_index=True,
                        default="RECEIVED",
                        max_length=12,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
                ("updated_at", models.DateTimeField(auto_now=True)),
                ("staff_notes", models.TextField(blank=True, default="")),
            ],
            options={
                "verbose_name": "customer erasure request",
                "verbose_name_plural": "customer erasure requests",
                "ordering": ["-created_at"],
            },
        ),
    ]
