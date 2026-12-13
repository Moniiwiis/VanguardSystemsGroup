"""
Utilidades de cálculo y construcción de la Planilla Fija de Cumplimiento por Funcionario.
Mantiene las 8 filas fijas institucionales (6 ítems base = 100% + Felicitaciones +10% + Reclamos -30%)
y permite asignar los valores numéricos de meta por funcionario y período.
"""

from decimal import Decimal
from django.db.models import Count, Q
from django.http import HttpResponse
from django.utils import timezone

from configuration.models import ConfiguracionMeta, ItemMedicion, Periodo


PLANILLA_ITEMS_FIJOS = [
    {
        'codigo': 'IT001',
        'nombre': 'Atención de usuario teléfono y presencial',
        'descripcion': 'Atenciones ciudadanas realizadas por vía telefónica o presencial.',
        'unidad': 'Cantidad',
        'ponderacion': 15.0,
        'meta_default': 60.0,
        'es_porcentaje': False,
        'grupo': 'base',
        'subtitulo': '',
    },
    {
        'codigo': 'IT002',
        'nombre': 'Visitas, reuniones con organizaciones',
        'descripcion': 'Visitas en terreno y reuniones sostenidas con organizaciones comunitarias.',
        'unidad': 'Cantidad',
        'ponderacion': 15.0,
        'meta_default': 24.0,
        'es_porcentaje': False,
        'grupo': 'base',
        'subtitulo': '',
    },
    {
        'codigo': 'IT003',
        'nombre': 'Conformación de organizaciones',
        'descripcion': 'Apoyo y constitución formal de organizaciones comunitarias.',
        'unidad': 'Cantidad',
        'ponderacion': 25.0,
        'meta_default': 1.0,
        'es_porcentaje': False,
        'grupo': 'base',
        'subtitulo': '',
    },
    {
        'codigo': 'IT004',
        'nombre': 'Gestión de talleres y actividades',
        'descripcion': 'Organización y ejecución de talleres y actividades territoriales.',
        'unidad': 'Cantidad',
        'ponderacion': 15.0,
        'meta_default': 6.0,
        'es_porcentaje': False,
        'grupo': 'base',
        'subtitulo': '',
    },
    {
        'codigo': 'IT005',
        'nombre': 'Emergencia',
        'descripcion': 'Atención y respuesta oportuna ante contingencias o emergencias territoriales.',
        'unidad': 'Cantidad',
        'ponderacion': 5.0,
        'meta_default': 6.0,
        'es_porcentaje': False,
        'grupo': 'base',
        'subtitulo': '',
    },
    {
        'codigo': 'IT006',
        'nombre': 'Soluciones al ingreso al tubo',
        'descripcion': 'Porcentaje de requerimientos ingresados al Tubo que fueron solucionados.',
        'unidad': 'Porcentaje (%)',
        'ponderacion': 25.0,
        'meta_default': 80.0,
        'es_porcentaje': True,
        'grupo': 'base',
        'subtitulo': '',
    },
    {
        'codigo': 'IT007',
        'nombre': 'Felicitaciones',
        'descripcion': 'Reconocimientos ciudadanos recibidos por la atención prestada (máximo 3).',
        'unidad': 'Cantidad',
        'ponderacion': 10.0,
        'meta_default': 3.0,
        'es_porcentaje': False,
        'grupo': 'bonus',
        'subtitulo': 'Max 3',
    },
    {
        'codigo': 'IT008',
        'nombre': 'Reclamos',
        'descripcion': 'Reclamos formales vinculados a la gestión realizada (penalización -10%).',
        'unidad': 'Cantidad',
        'ponderacion': -10.0,
        'meta_default': 0.0,
        'es_porcentaje': False,
        'grupo': 'penalty',
        'subtitulo': '',
    },
]


def ensure_fixed_items():
    """Asegura que existan en BD los 8 ítems fijos de medición (1 consulta si no hay cambios)."""
    codigos = [s['codigo'].upper() for s in PLANILLA_ITEMS_FIJOS]
    nombres_lower = {s['nombre'].lower() for s in PLANILLA_ITEMS_FIJOS}
    existentes = list(ItemMedicion.all_objects.filter(
        Q(codigo__in=codigos) | Q(nombre_item__in=[s['nombre'] for s in PLANILLA_ITEMS_FIJOS])
    ))
    by_nombre = {(it.nombre_item or '').strip().lower(): it for it in existentes if it.nombre_item}
    by_codigo = {(it.codigo or '').strip().upper(): it for it in existentes if it.codigo}

    items_res = []
    for spec in PLANILLA_ITEMS_FIJOS:
        it = by_nombre.get(spec['nombre'].lower()) or by_codigo.get(spec['codigo'].upper())
        if it is None:
            it = (
                ItemMedicion.all_objects.filter(nombre_item__iexact=spec['nombre']).first()
                or ItemMedicion.all_objects.filter(codigo__iexact=spec['codigo']).first()
            )
        if it:
            desc_objetivo = spec['descripcion'] if (spec['codigo'] == 'IT008' and '-30%' in (it.descripcion or '')) else (it.descripcion or spec['descripcion'])
            needs_save = (
                it.nombre_item != spec['nombre']
                or it.codigo != spec['codigo']
                or it.unidad_medida != spec['unidad']
                or it.descripcion != desc_objetivo
                or it.estado != 'Activo'
                or it.deleted_at is not None
            )
            if needs_save:
                it.nombre_item = spec['nombre']
                it.codigo = spec['codigo']
                it.unidad_medida = spec['unidad']
                it.descripcion = desc_objetivo
                it.estado = 'Activo'
                it.deleted_at = None
                it.save()
        else:
            it = ItemMedicion.objects.create(
                codigo=spec['codigo'],
                nombre_item=spec['nombre'],
                descripcion=spec['descripcion'],
                unidad_medida=spec['unidad'],
                estado='Activo',
            )
        items_res.append((spec, it))
    return items_res


def precalcular_metricas_metas(metas_list):
    """
    Precarga en lote avance y porcentaje de ajuste para una lista de ConfiguracionMeta
    reduciendo cientos de consultas N+1 a ~3 consultas agregadas.
    """
    if not metas_list:
        return
    from activities.models import Actividad, ValidacionEvidencia
    from agenda.models import AjusteDesempenio

    item_ids = {m.item_id for m in metas_list if m.item_id}
    periodo_ids = {m.periodo_id for m in metas_list if m.periodo_id}
    func_ids = {m.funcionario_id for m in metas_list if m.funcionario_id}

    act_qs = Actividad.objects.filter(
        item_id__in=item_ids,
        periodo_id__in=periodo_ids,
        da_puntaje=True,
    )
    if ValidacionEvidencia.objects.exists():
        valid_ids = ValidacionEvidencia.objects.filter(resultado__iexact='Aprobado').values_list('actividad_id', flat=True)
        act_qs = act_qs.filter(id__in=valid_ids)

    counts_by_func = {}
    counts_global = {}
    for row in act_qs.values('item_id', 'periodo_id', 'funcionario_id').annotate(c=Count('id')):
        k_full = (row['item_id'], row['periodo_id'], row['funcionario_id'])
        counts_by_func[k_full] = counts_by_func.get(k_full, 0) + row['c']
        k_glob = (row['item_id'], row['periodo_id'])
        counts_global[k_glob] = counts_global.get(k_glob, 0) + row['c']

    ajustes_map = {}
    if func_ids:
        for aj in AjusteDesempenio.objects.filter(funcionario_id__in=func_ids, periodo_id__in=periodo_ids).values('funcionario_id', 'periodo_id', 'valor_porcentaje'):
            k_aj = (aj['funcionario_id'], aj['periodo_id'])
            ajustes_map[k_aj] = ajustes_map.get(k_aj, 0.0) + float(aj['valor_porcentaje'] or 0.0)

    for m in metas_list:
        if m.funcionario_id:
            m._precalc_avance = counts_by_func.get((m.item_id, m.periodo_id, m.funcionario_id), 0)
            m._precalc_ajuste = min(ajustes_map.get((m.funcionario_id, m.periodo_id), 0.0), 50.0)
        else:
            m._precalc_avance = counts_global.get((m.item_id, m.periodo_id), 0)
            m._precalc_ajuste = 0.0


def _contar_soluciones_tubo(funcionario, periodo):
    """Retorna porcentaje real (0..100) de atenciones/compromisos en Tubo resueltos por el funcionario."""
    from activities.models import AtencionCiudadana
    from agenda.models import CompromisoAgenda

    at_qs = AtencionCiudadana.objects.filter(va_a_tubo=True, usuario_responsable=funcionario.user)
    comp_qs = CompromisoAgenda.objects.filter(responsable=funcionario)
    if periodo:
        at_qs = at_qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_registro__date__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        comp_qs = comp_qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_comprometida__range=(periodo.fecha_inicio, periodo.fecha_termino)))

    total = at_qs.count() + comp_qs.count()
    if total == 0:
        return 0.0
    resueltas = at_qs.filter(estado__iexact='Resuelta').count() + comp_qs.filter(estado__iexact='Resuelta').count()
    return round((resueltas / total) * 100.0, 2)


def contar_felicitaciones_registradas(funcionario, periodo=None, item_obj=None, exclude_actividad_id=None, exclude_fr_id=None):
    """Cuenta todas las felicitaciones registradas para un funcionario en un período (sin tope)."""
    if not funcionario:
        return 0
    from activities.models import Actividad, AtencionCiudadana, FelicitacionReclamo

    if item_obj is None:
        item_obj = (
            ItemMedicion.all_objects.filter(codigo__iexact='IT007').first()
            or ItemMedicion.all_objects.filter(nombre_item__iexact='FELICITACIONES').first()
        )

    act_qs = Actividad.objects.filter(funcionario=funcionario)
    at_qs = AtencionCiudadana.objects.filter(usuario_responsable=funcionario.user, tipo_registro='felicitacion')
    fr_qs = FelicitacionReclamo.objects.filter(funcionario=funcionario, tipo='felicitacion')
    if periodo:
        act_qs = act_qs.filter(periodo=periodo)
        at_qs = at_qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_registro__date__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        fr_qs = fr_qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_evento__range=(periodo.fecha_inicio, periodo.fecha_termino)))
    if exclude_actividad_id:
        act_qs = act_qs.exclude(id=exclude_actividad_id)
    if exclude_fr_id:
        fr_qs = fr_qs.exclude(id=exclude_fr_id)

    q_act = Q(tipo_registro='felicitacion')
    if item_obj is not None:
        q_act |= Q(item=item_obj)
    act_fel = act_qs.filter(q_act)
    return act_fel.count() + at_qs.count() + fr_qs.count()


def _contar_felicitaciones(funcionario, periodo, item_obj):
    from activities.models import Actividad, AtencionCiudadana, FelicitacionReclamo, ValidacionEvidencia

    act_qs = Actividad.objects.filter(funcionario=funcionario)
    at_qs = AtencionCiudadana.objects.filter(usuario_responsable=funcionario.user, tipo_registro='felicitacion')
    fr_qs = FelicitacionReclamo.objects.filter(funcionario=funcionario, tipo='felicitacion')
    if periodo:
        act_qs = act_qs.filter(periodo=periodo)
        at_qs = at_qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_registro__date__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        fr_qs = fr_qs.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_evento__range=(periodo.fecha_inicio, periodo.fecha_termino)))

    act_fel = act_qs.filter(Q(tipo_registro='felicitacion') | Q(item=item_obj))
    valid_ids = ValidacionEvidencia.objects.filter(resultado__iexact='Aprobado').values_list('actividad_id', flat=True)
    if ValidacionEvidencia.objects.exists():
        act_fel = act_fel.filter(id__in=valid_ids)

    return min(act_fel.count() + at_qs.count() + fr_qs.count(), 3)


def _contar_reclamos(funcionario, periodo, item_obj):
    from activities.models import Actividad, AtencionCiudadana, FelicitacionReclamo

    act_rec = Actividad.objects.filter(funcionario=funcionario, item=item_obj)
    at_rec = AtencionCiudadana.objects.filter(usuario_responsable=funcionario.user).filter(
        Q(tipo_atencion__nombre__icontains='reclamo') | Q(sub_atencion__nombre__icontains='reclamo')
    )
    fr_rec = FelicitacionReclamo.objects.filter(funcionario=funcionario, tipo='reclamo')
    if periodo:
        act_rec = act_rec.filter(periodo=periodo)
        at_rec = at_rec.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_registro__date__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        fr_rec = fr_rec.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_evento__range=(periodo.fecha_inicio, periodo.fecha_termino)))
    return act_rec.count() + at_rec.count() + fr_rec.count()


def _preload_planilla_batch(funcionarios, periodo, items_specs):
    """Precarga metas, ajustes, actividades, Tubo, felicitaciones y reclamos en ~7 consultas."""
    from activities.models import Actividad, AtencionCiudadana, FelicitacionReclamo, ValidacionEvidencia
    from agenda.models import AjusteDesempenio, CompromisoAgenda

    func_ids = [f.id for f in funcionarios if f]
    user_ids = [f.user_id for f in funcionarios if f and f.user_id]
    metas_por_func = {fid: {} for fid in func_ids}

    if func_ids:
        metas_qs = ConfiguracionMeta.objects.filter(funcionario_id__in=func_ids).select_related('item', 'periodo')
        if periodo:
            metas_qs = metas_qs.filter(periodo=periodo)
        else:
            metas_qs = metas_qs.order_by('-id')
        for m in metas_qs:
            metas_por_func[m.funcionario_id].setdefault(m.item_id, m)

    hay_validaciones = ValidacionEvidencia.objects.exists()
    valid_ids = (
        set(ValidacionEvidencia.objects.filter(resultado__iexact='Aprobado').values_list('actividad_id', flat=True))
        if hay_validaciones else None
    )

    act_base_counts = {}
    if func_ids:
        act_qs = Actividad.objects.filter(funcionario_id__in=func_ids, da_puntaje=True)
        if periodo:
            act_qs = act_qs.filter(periodo=periodo)
        if hay_validaciones:
            act_qs = act_qs.filter(id__in=valid_ids)
        for row in act_qs.values('funcionario_id', 'item_id').annotate(c=Count('id')):
            act_base_counts[(row['funcionario_id'], row['item_id'])] = row['c']

    ajustes_por_func = {}
    if func_ids:
        aj_qs = AjusteDesempenio.objects.filter(funcionario_id__in=func_ids)
        if periodo:
            aj_qs = aj_qs.filter(periodo=periodo)
        for aj in aj_qs.values('funcionario_id', 'concepto', 'valor_porcentaje', 'dias'):
            b = ajustes_por_func.setdefault(
                aj['funcionario_id'],
                {'licencias': 0.0, 'vacaciones': 0.0, 'emergencias': 0.0, 'compensatorios': 0.0, 'total': 0.0, 'dias_total': 0.0},
            )
            val = float(aj['valor_porcentaje'] or 0.0)
            conc = (aj['concepto'] or '').lower()
            if 'licencia' in conc:
                b['licencias'] += val
            elif 'vacacion' in conc:
                b['vacaciones'] += val
            elif 'emergencia' in conc:
                b['emergencias'] += val
            else:
                b['compensatorios'] += val
            b['total'] += val
            b['dias_total'] += float(aj['dias'] or 0.0)

    for fid, mmap in metas_por_func.items():
        aj_total = min(ajustes_por_func.get(fid, {}).get('total', 0.0), 50.0)
        for m in mmap.values():
            m._precalc_ajuste = aj_total
            m._precalc_avance = act_base_counts.get((fid, m.item_id), 0)

    # Tubo de compromiso por usuario/funcionario
    tubo_at_tot, tubo_at_res = {}, {}
    tubo_co_tot, tubo_co_res = {}, {}
    if user_ids:
        at_tubo = AtencionCiudadana.objects.filter(va_a_tubo=True, usuario_responsable_id__in=user_ids)
        if periodo:
            at_tubo = at_tubo.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_registro__date__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        for r in at_tubo.values('usuario_responsable_id').annotate(c=Count('id')):
            tubo_at_tot[r['usuario_responsable_id']] = r['c']
        for r in at_tubo.filter(estado__iexact='Resuelta').values('usuario_responsable_id').annotate(c=Count('id')):
            tubo_at_res[r['usuario_responsable_id']] = r['c']

    if func_ids:
        co_tubo = CompromisoAgenda.objects.filter(responsable_id__in=func_ids)
        if periodo:
            co_tubo = co_tubo.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_comprometida__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        for r in co_tubo.values('responsable_id').annotate(c=Count('id')):
            tubo_co_tot[r['responsable_id']] = r['c']
        for r in co_tubo.filter(estado__iexact='Resuelta').values('responsable_id').annotate(c=Count('id')):
            tubo_co_res[r['responsable_id']] = r['c']

    # Felicitaciones & Reclamos por lote
    fel_item = next((it for sp, it in items_specs if sp['codigo'] == 'IT007'), None)
    rec_item = next((it for sp, it in items_specs if sp['codigo'] == 'IT008'), None)
    fel_act_counts, fel_at_counts = {}, {}
    rec_act_counts, rec_at_counts = {}, {}

    if func_ids:
        if fel_item:
            qf = Actividad.objects.filter(funcionario_id__in=func_ids).filter(Q(tipo_registro='felicitacion') | Q(item=fel_item))
            if periodo:
                qf = qf.filter(periodo=periodo)
            if hay_validaciones:
                qf = qf.filter(id__in=valid_ids)
            for r in qf.values('funcionario_id').annotate(c=Count('id')):
                fel_act_counts[r['funcionario_id']] = r['c']
        if rec_item:
            qr = Actividad.objects.filter(funcionario_id__in=func_ids, item=rec_item)
            if periodo:
                qr = qr.filter(periodo=periodo)
            for r in qr.values('funcionario_id').annotate(c=Count('id')):
                rec_act_counts[r['funcionario_id']] = r['c']

    if user_ids:
        at_fel = AtencionCiudadana.objects.filter(usuario_responsable_id__in=user_ids, tipo_registro='felicitacion')
        if periodo:
            at_fel = at_fel.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_registro__date__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        for r in at_fel.values('usuario_responsable_id').annotate(c=Count('id')):
            fel_at_counts[r['usuario_responsable_id']] = r['c']

        at_rec = AtencionCiudadana.objects.filter(usuario_responsable_id__in=user_ids).filter(
            Q(tipo_atencion__nombre__icontains='reclamo') | Q(sub_atencion__nombre__icontains='reclamo')
        )
        if periodo:
            at_rec = at_rec.filter(Q(periodo=periodo) | Q(periodo__isnull=True, fecha_registro__date__range=(periodo.fecha_inicio, periodo.fecha_termino)))
        for r in at_rec.values('usuario_responsable_id').annotate(c=Count('id')):
            rec_at_counts[r['usuario_responsable_id']] = r['c']

    if func_ids:
        fr_qs = FelicitacionReclamo.objects.filter(funcionario_id__in=func_ids)
        if periodo:
            fr_qs = fr_qs.filter(
                Q(periodo=periodo) | Q(periodo__isnull=True, fecha_evento__range=(periodo.fecha_inicio, periodo.fecha_termino))
            )
        for r in fr_qs.values('funcionario_id', 'tipo').annotate(c=Count('id')):
            fid_r = r['funcionario_id']
            if r['tipo'] == 'felicitacion':
                fel_act_counts[fid_r] = fel_act_counts.get(fid_r, 0) + r['c']
            elif r['tipo'] == 'reclamo':
                rec_act_counts[fid_r] = rec_act_counts.get(fid_r, 0) + r['c']

    return {
        'metas_por_func': metas_por_func,
        'act_base_counts': act_base_counts,
        'ajustes_por_func': ajustes_por_func,
        'tubo_at_tot': tubo_at_tot,
        'tubo_at_res': tubo_at_res,
        'tubo_co_tot': tubo_co_tot,
        'tubo_co_res': tubo_co_res,
        'fel_act_counts': fel_act_counts,
        'fel_at_counts': fel_at_counts,
        'rec_act_counts': rec_act_counts,
        'rec_at_counts': rec_at_counts,
    }


def build_planilla_funcionario(funcionario, periodo=None, items_specs=None, batch_cache=None):
    """
    Construye la planilla fija completa de cumplimiento para un funcionario y período dado,
    respetando exactamente las 6 filas base, fila subtotal, Felicitaciones, Reclamos y Total Final.
    """
    if items_specs is None:
        items_specs = ensure_fixed_items()
    if batch_cache is None and funcionario:
        batch_cache = _preload_planilla_batch([funcionario], periodo, items_specs)

    metas_map = batch_cache['metas_por_func'].get(funcionario.id, {}) if (batch_cache and funcionario) else {}
    aj_info = batch_cache.get('ajustes_por_func', {}).get(funcionario.id, {}) if (batch_cache and funcionario) else {}
    total_aj_func = min(float(aj_info.get('total', 0.0)), 50.0)

    def _fmt_meta_entero(v):
        return str(int(round(v)))

    filas_base = []
    fila_felicitaciones = None
    fila_reclamos = None

    suma_ponderador_base = 0.0
    suma_meta_base = 0.0
    suma_avance_base = 0.0
    suma_ponderado_base = 0.0

    for spec, item_obj in items_specs:
        meta_obj = metas_map.get(item_obj.id)
        ponderador = float(meta_obj.ponderacion) if meta_obj is not None else spec['ponderacion']
        meta_val = float(meta_obj.valor_objetivo) if meta_obj is not None else 0.0

        # Ajuste por días libres / licencias si existe meta configurada
        meta_ajustada = meta_val
        if meta_obj is not None and meta_val > 0 and spec['grupo'] == 'base':
            meta_ajustada = meta_obj.valor_objetivo_ajustado()
        meta_entera = int(round(meta_ajustada)) if meta_ajustada > 0 else 0

        # Avance real desde batch_cache precargado (en números enteros)
        if not funcionario:
            avance_val = 0.0
        elif spec['codigo'] == 'IT006':
            uid = funcionario.user_id
            tot = batch_cache['tubo_at_tot'].get(uid, 0) + batch_cache['tubo_co_tot'].get(funcionario.id, 0)
            res = batch_cache['tubo_at_res'].get(uid, 0) + batch_cache['tubo_co_res'].get(funcionario.id, 0)
            avance_val = float(int(round((res / tot) * 100.0))) if tot > 0 else 0.0
        elif spec['grupo'] == 'bonus':
            uid = funcionario.user_id
            avance_val = float(min(
                batch_cache['fel_act_counts'].get(funcionario.id, 0) + batch_cache['fel_at_counts'].get(uid, 0),
                3,
            ))
        elif spec['grupo'] == 'penalty':
            uid = funcionario.user_id
            avance_val = float(
                batch_cache['rec_act_counts'].get(funcionario.id, 0) + batch_cache['rec_at_counts'].get(uid, 0)
            )
        else:
            avance_val = float(batch_cache['act_base_counts'].get((funcionario.id, item_obj.id), 0))
        avance_entero = int(round(avance_val))

        # Cálculos de porcentaje y cumplimiento ponderado (siempre Ponderador × % de cumplimiento)
        if spec['grupo'] == 'penalty':
            pct_cumpl = round(avance_entero * 100.0, 1) if avance_entero > 0 else 0.0
            pond_res = round((ponderador * pct_cumpl) / 100.0, 1) if avance_entero > 0 else 0.0
        elif spec['grupo'] == 'bonus':
            if meta_entera > 0:
                pct_cumpl = min(round((avance_entero / float(meta_entera)) * 100.0, 1), 100.0)
            else:
                pct_cumpl = 0.0
            pond_res = round((ponderador * pct_cumpl) / 100.0, 1)
        else:
            if meta_entera > 0:
                pct_raw = (avance_entero / float(meta_entera)) * 100.0
                pct_cumpl = round(min(pct_raw, 120.0), 1)
                pond_res = round((ponderador * pct_cumpl) / 100.0, 1)
            else:
                pct_cumpl = 0.0
                pond_res = 0.0

        meta_display = _fmt_meta_entero(meta_entera)
        meta_original_display = _fmt_meta_entero(meta_val)
        avance_display = _fmt_meta_entero(avance_entero)

        row_dict = {
            'codigo': spec['codigo'],
            'item_id': item_obj.id,
            'nombre': spec['nombre'],
            'subtitulo': spec['subtitulo'],
            'ponderador': ponderador,
            'ponderador_display': (
                f"{int(ponderador)}%" if float(ponderador).is_integer()
                else f"{ponderador:.1f}%".replace('.', ',')
            ),
            'meta_valor': meta_val,
            'meta_ajustada': float(meta_entera),
            'meta_display': meta_display,
            'meta_original_display': meta_original_display,
            'tiene_ajuste': bool(total_aj_func > 0 and meta_val > 0 and spec['grupo'] == 'base'),
            'avance_valor': avance_entero,
            'avance_display': avance_display,
            'pct_cumplimiento': pct_cumpl,
            'pct_display': (
                f"{int(pct_cumpl)}%" if float(pct_cumpl).is_integer()
                else f"{pct_cumpl:.1f}%".replace('.', ',')
            ),
            'cumplimiento_ponderado': pond_res,
            'ponderado_display': f"{pond_res:.1f}%".replace('.', ',') if pond_res != 0 or spec['grupo'] == 'base' else "0%",
            'es_porcentaje': spec['es_porcentaje'],
            'grupo': spec['grupo'],
            'tiene_meta': meta_obj is not None,
        }

        if spec['grupo'] == 'base':
            filas_base.append(row_dict)
            suma_ponderador_base += ponderador
            suma_meta_base += meta_entera
            suma_avance_base += avance_entero
            suma_ponderado_base += pond_res
        elif spec['grupo'] == 'bonus':
            fila_felicitaciones = row_dict
        else:
            fila_reclamos = row_dict

    bono_fel = fila_felicitaciones['cumplimiento_ponderado'] if fila_felicitaciones else 0.0
    penal_rec = fila_reclamos['cumplimiento_ponderado'] if fila_reclamos else 0.0
    total_final = round(suma_ponderado_base + bono_fel + penal_rec, 1)

    umbral_min = 80.0
    cumple_minimo = total_final >= umbral_min

    return {
        'funcionario': funcionario,
        'periodo': periodo,
        'codigo_func': funcionario.identificador_institucional if funcionario else '—',
        'nombre_func': funcionario.get_nombre_corto() if funcionario else 'Sin funcionario',
        'cargo_func': (
            f"{funcionario.get_rol_nombre('Funcionario Municipal')}"
            + (f" · {funcionario.delegacion.nombre}" if funcionario.delegacion else "")
            if funcionario else "Municipalidad de La Serena"
        ),
        'umbral_minimo': int(umbral_min),
        'filas_base': filas_base,
        'subtotal': {
            'ponderador_display': (
                f"{int(suma_ponderador_base)}%" if float(suma_ponderador_base).is_integer()
                else f"{suma_ponderador_base:.1f}%".replace('.', ',')
            ),
            'meta_total': int(round(suma_meta_base)),
            'meta_display': str(int(round(suma_meta_base))),
            'avance_total': int(round(suma_avance_base)),
            'avance_display': str(int(round(suma_avance_base))),
            'ponderado_total': round(suma_ponderado_base, 1),
            'ponderado_display': f"{suma_ponderado_base:.1f}%".replace('.', ','),
        },
        'felicitaciones': fila_felicitaciones,
        'reclamos': fila_reclamos,
        'total_final': total_final,
        'total_final_display': f"{total_final:.1f}%".replace('.', ','),
        'cumple_minimo': cumple_minimo,
        'ajuste_total_pct': total_aj_func,
        'ajuste_total_display': (
            f"{int(total_aj_func)}%" if float(total_aj_func).is_integer()
            else f"{total_aj_func:.1f}%".replace('.', ',')
        ),
        'tiene_ajuste': total_aj_func > 0,
    }


def export_planilla_excel(planilla):
    """Exporta la Planilla Fija de Cumplimiento con formato tabular institucional (.xlsx)."""
    import io
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Planilla Desempeño"

    rojo_hdr = PatternFill(start_color="991B1B", end_color="991B1B", fill_type="solid")
    gris_lbl = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    blanco = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    font_hdr = Font(name="Calibri", size=11, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_reg = Font(name="Calibri", size=10, color="0F172A")
    thin = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    ws.append([
        planilla['codigo_func'],
        planilla['nombre_func'],
        planilla['cargo_func'],
        "",
        f"(Cumplimiento Mínimo {planilla['umbral_minimo']}%)",
        str(planilla['periodo'] or ''),
    ])
    for col_i in range(1, 7):
        c = ws.cell(row=1, column=col_i)
        c.fill = rojo_hdr
        c.font = font_hdr
        c.alignment = Alignment(vertical="center")

    headers = [
        "ITEM", "PONDERADOR", "META TRIMESTRE",
        "AVANCE ACTUAL META", "% DE CUMPLIMIENTO", "CUMPLIMIENTO PONDERADO",
    ]
    ws.append(headers)
    for col_i in range(1, 7):
        c = ws.cell(row=2, column=col_i)
        c.fill = rojo_hdr
        c.font = font_hdr
        c.alignment = Alignment(horizontal="left" if col_i == 1 else "center", vertical="center")

    for r in planilla['filas_base']:
        ws.append([
            r['nombre'],
            r['ponderador_display'],
            r['meta_display'],
            r['avance_display'],
            r['pct_display'],
            r['ponderado_display'],
        ])
        row_idx = ws.max_row
        for col_i in range(1, 7):
            c = ws.cell(row=row_idx, column=col_i)
            c.fill = gris_lbl if col_i == 1 else blanco
            c.font = font_reg
            c.border = thin
            c.alignment = Alignment(horizontal="left" if col_i == 1 else "center", vertical="center")

    sub = planilla['subtotal']
    ws.append([
        "CUMPLIMIENTO TOTAL PONDERADO",
        sub['ponderador_display'],
        sub['meta_display'],
        sub['avance_display'],
        "",
        sub['ponderado_display'],
    ])
    for col_i in range(1, 7):
        c = ws.cell(row=ws.max_row, column=col_i)
        c.fill = rojo_hdr
        c.font = font_hdr
        c.alignment = Alignment(horizontal="center", vertical="center")

    for extra_row in (planilla['felicitaciones'], planilla['reclamos']):
        if not extra_row:
            continue
        titulo = f"{extra_row['nombre']} ({extra_row['subtitulo']})" if extra_row['subtitulo'] else extra_row['nombre']
        ws.append([
            titulo,
            extra_row['ponderador_display'],
            extra_row['meta_display'],
            extra_row['avance_display'],
            extra_row['pct_display'],
            extra_row['ponderado_display'],
        ])
        for col_i in range(1, 7):
            c = ws.cell(row=ws.max_row, column=col_i)
            c.fill = gris_lbl
            c.font = font_bold
            c.border = thin
            c.alignment = Alignment(horizontal="center" if col_i > 1 else "left", vertical="center")

    ws.append([
        "CUMPLIMIENTO TOTAL PONDERADO", "", "", "", "", planilla['total_final_display']
    ])
    for col_i in range(1, 7):
        c = ws.cell(row=ws.max_row, column=col_i)
        c.fill = rojo_hdr
        c.font = font_hdr
        c.alignment = Alignment(horizontal="center", vertical="center")

    widths = [46, 15, 18, 21, 20, 25]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    resp = HttpResponse(
        out.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="Planilla_Desempeno_{planilla["codigo_func"]}.xlsx"'
    return resp


def _clasificar_semaforo(avance, esperado):
    if avance >= esperado:
        return 'VERDE'
    if avance >= (0.60 * esperado):
        return 'AMBAR'
    return 'ROJO'


def build_semaforo_equipo(funcionarios, periodo=None, items_specs=None):
    """
    Construye el consolidado tipo semáforo para todos los funcionarios recibidos:
    ÁREA | RESPONSABLE | LICENCIAS | VACACIONES | EMERGENCIAS |
    COMPENSATORIOS / ADMINISTRATIVOS | DÍAS TOTALES | OBJETIVO AL DÍA DE HOY | 60% | AVANCE | SEMÁFORO.
    """
    if items_specs is None:
        items_specs = ensure_fixed_items()
    batch_cache = _preload_planilla_batch(funcionarios, periodo, items_specs)

    esperado = float(periodo.meta_esperada_al_dia()) if periodo else 100.0
    umbral_60 = round(esperado * 0.60, 2)
    dias_base = int(periodo.dias_computables) if periodo and periodo.dias_computables else 0
    ajustes_por_func = batch_cache['ajustes_por_func']

    def _fmt_aj(v):
        if v <= 0:
            return '0'
        return f"{int(v)}%" if float(v).is_integer() else f"{v:.1f}%".replace('.', ',')

    filas = []
    for func in funcionarios:
        planilla = build_planilla_funcionario(func, periodo, items_specs=items_specs, batch_cache=batch_cache)
        aj = ajustes_por_func.get(
            func.id,
            {'licencias': 0.0, 'vacaciones': 0.0, 'emergencias': 0.0, 'compensatorios': 0.0, 'total': 0.0},
        )

        total_aj = min(aj['total'], 50.0)
        dias_totales = max(int(round(dias_base * (1.0 - total_aj / 100.0))), 0) if dias_base else 0
        objetivo_func = round(esperado * (1.0 - total_aj / 100.0), 2)
        umbral_60_func = round(objetivo_func * 0.60, 2)
        avance = float(planilla['total_final'])
        estado_sem = _clasificar_semaforo(avance, objetivo_func)

        area_lbl = func.get_rol_nombre('Sin rol')
        filas.append({
            'funcionario_id': func.id,
            'area': area_lbl,
            'delegacion': func.delegacion.nombre if func.delegacion else 'Global',
            'responsable': func.get_nombre_corto(),
            'licencias_display': _fmt_aj(aj['licencias']),
            'vacaciones_display': _fmt_aj(aj['vacaciones']),
            'emergencias': _fmt_aj(aj['emergencias']),
            'compensatorios_display': _fmt_aj(aj['compensatorios']),
            'dias_totales': dias_totales,
            'ajuste_total_pct': total_aj,
            'ajuste_total_display': _fmt_aj(total_aj),
            'objetivo_hoy': objetivo_func,
            'objetivo_hoy_display': f"{objetivo_func:.2f}%".replace('.', ','),
            'umbral_60': umbral_60_func,
            'umbral_60_display': f"{umbral_60_func:.1f}%".replace('.', ','),
            'avance': avance,
            'avance_display': f"{avance:.1f}%".replace('.', ','),
            'semaforo': estado_sem,
            'semaforo_display': {'VERDE': 'Verde', 'AMBAR': 'Ámbar', 'ROJO': 'Rojo'}.get(estado_sem, estado_sem),
        })

    filas.sort(key=lambda r: (-r['avance'], r['responsable']))

    if filas:
        avg_avance = round(sum(r['avance'] for r in filas) / len(filas), 2)
        avg_objetivo = round(sum(r['objetivo_hoy'] for r in filas) / len(filas), 2)
        avg_60 = round(sum(r['umbral_60'] for r in filas) / len(filas), 2)
    else:
        avg_avance = 0.0
        avg_objetivo = round(esperado, 2)
        avg_60 = umbral_60

    return {
        'periodo': periodo,
        'filas': filas,
        'promedio': {
            'objetivo_hoy_display': f"{avg_objetivo:.2f}%".replace('.', ','),
            'umbral_60_display': f"{avg_60:.2f}%".replace('.', ','),
            'avance': avg_avance,
            'avance_display': f"{avg_avance:.2f}%".replace('.', ','),
            'semaforo': _clasificar_semaforo(avg_avance, avg_objetivo),
            'semaforo_display': {'VERDE': 'Verde', 'AMBAR': 'Ámbar', 'ROJO': 'Rojo'}.get(
                _clasificar_semaforo(avg_avance, avg_objetivo), _clasificar_semaforo(avg_avance, avg_objetivo)
            ),
        },
    }


def contar_semaforo_items_funcionario(planilla, objetivo_func):
    """Clasifica cada ítem base de una planilla individual en VERDE, AMBAR o ROJO."""
    estados = [
        _clasificar_semaforo(float(fila.get('pct_cumplimiento') or 0.0), float(objetivo_func))
        for fila in (planilla or {}).get('filas_base', [])
    ]
    return estados.count('VERDE'), estados.count('AMBAR'), estados.count('ROJO')


def export_semaforo_excel(semaforo_data, nombre_ambito='Equipo'):
    """Exporta la Tabla General de Semáforo a Excel (.xlsx) con colores de estado."""
    import io
    import openpyxl
    from openpyxl.styles import Alignment, Border, Font, PatternFill, Side

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = "Semaforo Cumplimiento"

    rojo_hdr = PatternFill(start_color="991B1B", end_color="991B1B", fill_type="solid")
    gris_lbl = PatternFill(start_color="E2E8F0", end_color="E2E8F0", fill_type="solid")
    blanco = PatternFill(start_color="FFFFFF", end_color="FFFFFF", fill_type="solid")
    sem_fills = {
        'VERDE': PatternFill(start_color="22C55E", end_color="22C55E", fill_type="solid"),
        'AMBAR': PatternFill(start_color="F59E0B", end_color="F59E0B", fill_type="solid"),
        'ROJO': PatternFill(start_color="DC2626", end_color="DC2626", fill_type="solid"),
    }
    font_hdr = Font(name="Calibri", size=10, bold=True, color="FFFFFF")
    font_bold = Font(name="Calibri", size=10, bold=True, color="0F172A")
    font_reg = Font(name="Calibri", size=10, color="0F172A")
    thin = Border(
        left=Side(style="thin", color="CBD5E1"),
        right=Side(style="thin", color="CBD5E1"),
        top=Side(style="thin", color="CBD5E1"),
        bottom=Side(style="thin", color="CBD5E1"),
    )

    headers = [
        "ÁREA", "RESPONSABLE", "LICENCIAS", "VACACIONES", "EMERGENCIAS",
        "COMPENSATORIOS / ADMINISTRATIVOS", "DÍAS TOTALES",
        "OBJETIVO AL DÍA DE HOY", "60%", "AVANCE", "SEMÁFORO",
    ]
    ws.append(headers)
    for col_i in range(1, 12):
        c = ws.cell(row=1, column=col_i)
        c.fill = rojo_hdr
        c.font = font_hdr
        c.alignment = Alignment(horizontal="center", vertical="center", wrap_text=True)
    ws.row_dimensions[1].height = 28

    for r in semaforo_data['filas']:
        ws.append([
            r['area'],
            r['responsable'],
            r['licencias_display'],
            r['vacaciones_display'],
            r['emergencias'],
            r['compensatorios_display'],
            r['dias_totales'],
            r['objetivo_hoy_display'],
            r['umbral_60_display'],
            r['avance_display'],
            r['semaforo'],
        ])
        row_idx = ws.max_row
        for col_i in range(1, 12):
            c = ws.cell(row=row_idx, column=col_i)
            c.border = thin
            if col_i == 11:
                c.fill = sem_fills.get(r['semaforo'], blanco)
                c.font = font_hdr
            elif col_i in (1, 2):
                c.fill = gris_lbl
                c.font = font_bold
            else:
                c.fill = blanco
                c.font = font_reg
            c.alignment = Alignment(horizontal="left" if col_i == 1 else "center", vertical="center")

    prom = semaforo_data['promedio']
    ws.append([
        "PROMEDIO", "", "", "", "", "", "",
        prom['objetivo_hoy_display'],
        prom['umbral_60_display'],
        prom['avance_display'],
        prom['semaforo'],
    ])
    prom_row = ws.max_row
    for col_i in range(1, 12):
        c = ws.cell(row=prom_row, column=col_i)
        c.border = thin
        if col_i == 11:
            c.fill = sem_fills.get(prom['semaforo'], blanco)
            c.font = font_hdr
        else:
            c.fill = rojo_hdr
            c.font = font_hdr
        c.alignment = Alignment(horizontal="center", vertical="center")

    widths = [26, 26, 12, 12, 14, 22, 14, 18, 12, 14, 14]
    for idx, w in enumerate(widths, start=1):
        ws.column_dimensions[openpyxl.utils.get_column_letter(idx)].width = w

    out = io.BytesIO()
    wb.save(out)
    out.seek(0)
    resp = HttpResponse(
        out.getvalue(),
        content_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    )
    resp["Content-Disposition"] = f'attachment; filename="Semaforo_Cumplimiento_{nombre_ambito}.xlsx"'
    return resp
