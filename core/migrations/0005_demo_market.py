from django.db import migrations


def forwards(apps, schema_editor):
    from core.services.demo_market import seed
    seed(apps)


class Migration(migrations.Migration):
    dependencies = [("core", "0004_market"), ("auth", "0012_alter_user_first_name_max_length")]
    operations = [migrations.RunPython(forwards, migrations.RunPython.noop)]
