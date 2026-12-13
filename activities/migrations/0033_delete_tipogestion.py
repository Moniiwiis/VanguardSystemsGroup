from django.db import migrations


class Migration(migrations.Migration):

    dependencies = [
        ('activities', '0032_alter_felicitacionreclamo_options_and_more'),
    ]

    operations = [
        migrations.DeleteModel(
            name='TipoGestion',
        ),
    ]
