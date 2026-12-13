# Generated manually to align codigo_tubo with codigo_atencion digits

from django.db import migrations


def sync_codigo_tubo_with_atencion(apps, schema_editor):
    AtencionCiudadana = apps.get_model('activities', 'AtencionCiudadana')
    CompromisoAgenda = apps.get_model('agenda', 'CompromisoAgenda')

    used_tub = set(
        CompromisoAgenda.objects.exclude(codigo_tubo__isnull=True)
        .values_list('codigo_tubo', flat=True)
    )
    existing_at_tub = {
        at.id: at.codigo_tubo
        for at in AtencionCiudadana.objects.exclude(codigo_tubo__isnull=True)
    }
    used_tub.update(existing_at_tub.values())

    to_update = []
    for at in AtencionCiudadana.objects.filter(va_a_tubo=True).order_by('id'):
        cod_at = (at.codigo_atencion or '').strip()
        if '-' not in cod_at:
            continue
        sufijo = cod_at.split('-', 1)[1]
        target = f"TUB-{sufijo}"
        if at.codigo_tubo == target:
            continue
        if target in used_tub and at.codigo_tubo != target:
            continue
        if at.codigo_tubo:
            used_tub.discard(at.codigo_tubo)
        at.codigo_tubo = target
        used_tub.add(target)
        to_update.append(at)

    if to_update:
        AtencionCiudadana.objects.bulk_update(to_update, ['codigo_tubo'], batch_size=500)


class Migration(migrations.Migration):

    dependencies = [
        ('activities', '0026_remove_vecino_tipo_gestion_and_more'),
        ('agenda', '0008_compromisoagenda_codigo_tubo'),
    ]

    operations = [
        migrations.RunPython(sync_codigo_tubo_with_atencion, migrations.RunPython.noop),
    ]
