from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ("customer", "0014_customererasurerequest"),
    ]

    operations = [
        migrations.CreateModel(
            name="CollectionNotificationSubscription",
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
                ("name", models.CharField(max_length=120)),
                ("email", models.EmailField(max_length=254)),
                (
                    "section",
                    models.CharField(
                        choices=[("HIM", "Him"), ("HER", "Her"), ("RARE", "The Hundred")],
                        db_index=True,
                        max_length=10,
                    ),
                ),
                ("created_at", models.DateTimeField(auto_now_add=True)),
            ],
            options={
                "ordering": ["-created_at"],
            },
        ),
        migrations.AddConstraint(
            model_name="collectionnotificationsubscription",
            constraint=models.UniqueConstraint(
                fields=("email", "section"),
                name="unique_collection_notify_email_section",
            ),
        ),
    ]
