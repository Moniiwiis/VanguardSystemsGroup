from django.db import migrations
from django.db.models import Q


def remove_delegacion_global_role(apps, schema_editor):
    Rol = apps.get_model('accounts', 'Rol')
    FuncionarioRol = apps.get_model('accounts', 'FuncionarioRol')
    Funcionario = apps.get_model('accounts', 'Funcionario')

    global_roles = list(
        Rol._base_manager.filter(
            Q(nombre_rol__iexact='Delegación Global')
            | Q(nombre_rol__iexact='Delegacion Global')
        )
    )
    if not global_roles:
        return

    global_role_ids = [r.pk for r in global_roles]
    rol_admin = (
        Rol._base_manager.filter(
            Q(nombre_rol__iexact='Administrador')
            | Q(nombre_rol__iexact='Superadministrador'),
            deleted_at__isnull=True,
        )
        .order_by('id')
        .first()
    )

    affected_func_ids = set()
    for fr in FuncionarioRol._base_manager.filter(rol_id__in=global_role_ids):
        affected_func_ids.add(fr.funcionario_id)
        if rol_admin and not FuncionarioRol._base_manager.filter(
            funcionario_id=fr.funcionario_id,
            rol_id=rol_admin.pk,
        ).exists():
            fr.rol_id = rol_admin.pk
            fr.save(update_fields=['rol'])
        else:
            fr.delete()

    if affected_func_ids:
        used_codes = {
            (c or '').strip().upper()
            for c in Funcionario._base_manager.values_list('codigo', flat=True)
            if c
        }
        seq = 1
        for func in Funcionario._base_manager.filter(pk__in=affected_func_ids).order_by('id'):
            if (func.codigo or '').strip().upper().startswith('DGL'):
                while True:
                    cand = f'ADM{seq:03d}'
                    seq += 1
                    if cand not in used_codes:
                        used_codes.add(cand)
                        func.codigo = cand
                        func.save(update_fields=['codigo'])
                        break

    Rol._base_manager.filter(pk__in=global_role_ids).delete()


class Migration(migrations.Migration):

    dependencies = [
        ('accounts', '0015_funcionario_codigo'),
    ]

    operations = [
        migrations.RunPython(remove_delegacion_global_role, migrations.RunPython.noop),
    ]
