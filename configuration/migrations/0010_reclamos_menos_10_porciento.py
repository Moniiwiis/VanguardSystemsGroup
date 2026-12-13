from django.db import migrations


def actualizar_reclamos_a_10_porciento(apps, schema_editor):
    ItemMedicion = apps.get_model('configuration', 'ItemMedicion')
    ConfiguracionMeta = apps.get_model('configuration', 'ConfiguracionMeta')

    items_rec = ItemMedicion._base_manager.filter(codigo__iexact='IT008')
    if items_rec.exists():
        items_rec.update(descripcion='Reclamos formales vinculados a la gestión realizada (penalización -10%).')
        ConfiguracionMeta._base_manager.filter(
            item__in=items_rec,
            ponderacion=-30,
        ).update(ponderacion=-10)


class Migration(migrations.Migration):

    dependencies = [
        ('configuration', '0009_periodo_codigo'),
    ]

    operations = [
        migrations.RunPython(actualizar_reclamos_a_10_porciento, migrations.RunPython.noop),
    ]
