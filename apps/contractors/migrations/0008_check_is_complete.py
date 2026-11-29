from django.db import migrations, models


class Migration(migrations.Migration):
    dependencies = [("contractors", "0007_reclassify_incomplete")]
    operations = [
        migrations.AddField(
            model_name="checksession", name="is_complete",
            field=models.BooleanField(default=True, verbose_name="Все источники опрошены"),
        ),
    ]
