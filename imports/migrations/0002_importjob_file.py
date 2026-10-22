import imports.models
from django.db import migrations, models


class Migration(migrations.Migration):

    dependencies = [
        ('imports', '0001_initial'),
    ]

    operations = [
        migrations.AddField(
            model_name='importjob',
            name='file',
            field=models.FileField(default='', max_length=255, upload_to=imports.models.import_upload_path),
            preserve_default=False,
        ),
    ]
