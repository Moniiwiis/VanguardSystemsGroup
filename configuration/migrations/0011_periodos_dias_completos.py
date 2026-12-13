from django.db import migrations


def actualizar_periodos_dias_completos(apps, schema_editor):
    from core.utils import contar_dias_habiles_chile

    Periodo = apps.get_model('configuration', 'Periodo')
    for p in Periodo.objects.all():
        if not p.fecha_inicio or not p.fecha_termino or p.fecha_termino < p.fecha_inicio:
            continue
        habiles = contar_dias_habiles_chile(p.fecha_inicio, p.fecha_termino)
        if p.dias_computables == habiles:
            completos = max((p.fecha_termino - p.fecha_inicio).days, 1)
            if p.dias_computables != completos:
                p.dias_computables = completos
                p.save(update_fields=['dias_computables'])


def revertir_periodos_dias_habiles(apps, schema_editor):
    pass


class Migration(migrations.Migration):

    dependencies = [
        ('configuration', '0010_reclamos_menos_10_porciento'),
    ]

    operations = [
        migrations.RunPython(
            actualizar_periodos_dias_completos,
            revertir_periodos_dias_habiles,
        ),
    ]
