from django.db import migrations


class Migration(migrations.Migration):
    dependencies = [("identity", "0001_initial")]
    operations = [
        migrations.RunSQL(
            "ALTER TABLE identity_user ADD CONSTRAINT user_email_lowercase CHECK (email = lower(email));",
            "ALTER TABLE identity_user DROP CONSTRAINT user_email_lowercase;",
        )
    ]
