"""
Importación masiva unificada desde archivos Excel (.xlsx) para los módulos
operativos principales del sistema municipal.
"""

import datetime
import re
import unicodedata

import openpyxl
from django.contrib.auth.models import User
from django.db.models import Q
from django.utils import timezone

from accounts.models import Delegacion, Funcionario, Sector
from activities.models import AtencionCiudadana, OrganizacionComunitaria, Vecino
from agenda.models import CompromisoAgenda
from cartas.models import Carta
from configuration.models import AreaApoyo, ItemMedicion, SubAtencion, TipoAtencion
from configuration.planilla import ensure_fixed_items
from core.utils import (
    buscar_periodo_exacto_para_fecha,
    determinar_estado_inicial_atencion,
    formatear_telefono_chileno,
    separar_nombre_completo,
    validar_largo,
    validar_rut,
    validar_telefono_chileno,
)


MAX_IMPORT_MB = 10
MAX_IMPORT_ROWS = 5000


def _norm_key(texto):
    norm = unicodedata.normalize('NFKD', str(texto or '').strip().lower())
    ascii_txt = ''.join(ch for ch in norm if not unicodedata.combining(ch))
    return re.sub(r'[^a-z0-9]+', ' ', ascii_txt).strip()


def _parse_excel_date(value):
    if value is None or value == '':
        return None
    if isinstance(value, datetime.datetime):
        return value.date()
    if isinstance(value, datetime.date):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    for fmt in ('%Y-%m-%d', '%d-%m-%Y', '%d/%m/%Y', '%Y/%m/%d'):
        try:
            return datetime.datetime.strptime(raw, fmt).date()
        except ValueError:
            continue
    return None


def _parse_bool_si(value, default=False):
    if value is None or value == '':
        return default
    txt = _norm_key(value)
    if txt in {'si', 's', '1', 'true', 'yes', 'x', 'tubo'}:
        return True
    if txt in {'no', 'n', '0', 'false'}:
        return False
    return default


def _cell_str(row_dict, *aliases, max_len=None):
    for alias in aliases:
        key = _norm_key(alias)
        val = row_dict.get(key)
        if val is not None:
            txt = str(val).strip()
            if txt:
                return txt[:max_len] if max_len else txt
    return ''


def _cell_raw(row_dict, *aliases):
    for alias in aliases:
        key = _norm_key(alias)
        if key in row_dict and row_dict[key] not in (None, ''):
            return row_dict[key]
    return None


def _leer_filas_excel(uploaded_file, known_headers, preferred_sheets=None):
    if not uploaded_file:
        raise ValueError("Debes adjuntar un archivo Excel (.xlsx).")
    nombre = (getattr(uploaded_file, 'name', '') or '').lower()
    if not nombre.endswith(('.xlsx', '.xlsm')):
        raise ValueError("Formato no compatible. Sube un archivo Excel .xlsx válido.")
    if getattr(uploaded_file, 'size', 0) > MAX_IMPORT_MB * 1024 * 1024:
        raise ValueError(f"El archivo supera el límite permitido de {MAX_IMPORT_MB} MB.")

    try:
        wb = openpyxl.load_workbook(uploaded_file, read_only=True, data_only=True)
    except Exception as exc:
        raise ValueError(f"No se pudo leer el archivo Excel: {exc}") from exc

    try:
        ws = wb.active
        if preferred_sheets:
            for sh_name in preferred_sheets:
                if sh_name in wb.sheetnames:
                    ws = wb[sh_name]
                    break

        known_norm = {_norm_key(h) for h in known_headers}
        header_row_idx = None
        headers = []
        preview_rows = []
        for idx, row in enumerate(ws.iter_rows(min_row=1, values_only=True), start=1):
            preview_rows.append((idx, row))
            if idx <= 6 and header_row_idx is None:
                cand = [_norm_key(c) for c in row]
                matches = sum(1 for c in cand if c and c in known_norm)
                if matches >= 2:
                    header_row_idx = idx
                    headers = cand
            if idx >= 6:
                break

        if header_row_idx is None:
            raise ValueError(
                "No se reconocieron encabezados válidos en las primeras filas. "
                "Descarga la plantilla .xlsx de ejemplo o verifica los nombres de columna."
            )

        rows_out = []
        for idx, row in enumerate(ws.iter_rows(min_row=header_row_idx + 1, values_only=True), start=header_row_idx + 1):
            if not row or all(cell is None or str(cell).strip() == '' for cell in row):
                continue
            row_map = {}
            for col_i, cell in enumerate(row):
                if col_i < len(headers) and headers[col_i]:
                    row_map[headers[col_i]] = cell
            rows_out.append((idx, row_map))
            if len(rows_out) > MAX_IMPORT_ROWS:
                raise ValueError(f"El archivo excede el máximo de {MAX_IMPORT_ROWS} filas por carga.")
        return rows_out
    finally:
        wb.close()


def _resolver_delegacion_fila(row_map, delegacion_activa, es_admin, delegaciones_map):
    del_txt = _cell_str(row_map, 'delegacion', 'territorio delegacion')
    if not es_admin:
        if not delegacion_activa:
            return None, "No tienes una delegación asignada."
        if del_txt:
            del_match = delegaciones_map.get(_norm_key(del_txt))
            if del_match and del_match.id != delegacion_activa.id:
                return None, f"La delegación '{del_txt}' está fuera de tu ámbito asignado ({delegacion_activa.nombre})."
        return delegacion_activa, None

    if del_txt:
        del_match = delegaciones_map.get(_norm_key(del_txt))
        if del_match:
            return del_match, None
        return None, f"Delegación '{del_txt}' no encontrada."
    if delegacion_activa:
        return delegacion_activa, None
    return None, "Selecciona una delegación activa o incluye la columna 'Delegación'."


def _delegaciones_lookup():
    dels = {}
    for d in Delegacion.objects.filter(estado='Activa'):
        dels[_norm_key(d.nombre)] = d
        dels[_norm_key(d.get_codigo())] = d
        short_name = _norm_key(d.nombre.replace('Delegación', '').replace('Delegacion', ''))
        if short_name:
            dels[short_name] = d
    return dels


def _items_atencion_lookup():
    ensure_fixed_items()
    qs = ItemMedicion.objects.filter(estado='Activo').exclude(
        Q(codigo__iexact='IT007') | Q(codigo__iexact='IT008')
    ).order_by('codigo', 'id')
    by_key = {}
    items = list(qs)
    for it in items:
        by_key[_norm_key(it.get_codigo())] = it
        by_key[_norm_key(it.nombre_item)] = it
    return items, by_key


def _resolver_responsable_delegacion(request, delegacion, row_map=None):
    resp_txt = _cell_str(row_map, 'responsable', 'encargado', 'responsable del trabajo') if row_map else ''
    if resp_txt:
        norm_r = _norm_key(resp_txt)
        for f in Funcionario.objects.select_related('user').filter(delegacion=delegacion, estado='Activo', user__is_active=True):
            full = _norm_key(f.user.get_full_name() or f.user.username)
            if norm_r in (full, _norm_key(f.user.username), _norm_key(f.get_codigo())):
                return f.user, f
    func_req = Funcionario.objects.filter(user=request.user, delegacion=delegacion, estado='Activo').first()
    if func_req:
        return request.user, func_req
    func_del = Funcionario.objects.select_related('user').filter(
        delegacion=delegacion, estado='Activo', user__is_active=True
    ).exclude(identificador_institucional__startswith='VEC-').exclude(identificador_institucional__startswith='ORG-').first()
    if func_del:
        return func_del.user, func_del
    func_fallback = Funcionario.objects.filter(user=request.user).first() or Funcionario.objects.filter(estado='Activo').first()
    return request.user, func_fallback


def _import_atenciones(request, rows, delegacion_activa, es_admin, force_tubo=False):
    delegaciones_map = _delegaciones_lookup()
    items_list, items_map = _items_atencion_lookup()
    tipos = list(TipoAtencion.objects.filter(estado='Activo').order_by('id'))
    tipos_map = {_norm_key(t.nombre): t for t in tipos}
    tipos_map.update({_norm_key(t.get_codigo()): t for t in tipos})
    subs = list(SubAtencion.objects.select_related('tipo_atencion').filter(estado='Activa').order_by('id'))
    sub_default = subs[0] if subs else None
    tipo_default = tipos[0] if tipos else None
    if not tipo_default or not sub_default or not items_list:
        raise ValueError("Debes tener al menos un Tipo de Atención, Sub Atención e Ítem activo configurados.")

    vecinos_by_rut = {_norm_key(v.rut): v for v in Vecino.objects.all() if v.rut}
    areas_map = {_norm_key(a.nombre): a.nombre for a in AreaApoyo.objects.filter(estado='Activo')}
    estados_map = {
        'ingresado': 'Registrada',
        'ingresada': 'Registrada',
        'registrada': 'Registrada',
        'pendiente': 'Pendiente',
        'en proceso': 'En proceso',
        'proceso': 'En proceso',
        'cancelada': 'Cancelada',
        'cancelado': 'Cancelada',
    }
    hoy = timezone.localdate()
    creados = 0
    actualizados = 0
    omitidos = 0
    errores = []

    for row_num, row_map in rows:
        deleg, err_del = _resolver_delegacion_fila(row_map, delegacion_activa, es_admin, delegaciones_map)
        if err_del:
            errores.append(f"Fila {row_num}: {err_del}")
            continue

        descripcion = _cell_str(row_map, 'descripcion', 'actividad solicitud problema', 'actividad', 'detalle', max_len=1000)
        if not descripcion:
            omitidos += 1
            continue

        tipo_reg_txt = _norm_key(_cell_str(row_map, 'tipo registro', 'modalidad'))
        es_sectorial = force_tubo and ('sectorial' in tipo_reg_txt or 'compromiso sectorial' in tipo_reg_txt)

        rut_raw = _cell_str(row_map, 'rut', 'rut vecino', 'rut solicitante')
        vec_obj = None
        if rut_raw:
            ok_r, rut_fmt = validar_rut(rut_raw)
            if ok_r:
                vec_obj = vecinos_by_rut.get(_norm_key(rut_fmt))
        solicitante = _cell_str(row_map, 'solicitante', 'vecino', 'nombre solicitante', max_len=150)
        if not solicitante and vec_obj:
            solicitante = vec_obj.nombre[:150]
        if not solicitante and not es_sectorial:
            errores.append(f"Fila {row_num}: falta el Solicitante.")
            continue

        it_txt = _cell_str(row_map, 'item', 'item de medicion', 'codigo item')
        item_obj = items_map.get(_norm_key(it_txt)) if it_txt else items_list[0]
        if not item_obj:
            item_obj = items_list[0]

        fecha_comp = _parse_excel_date(_cell_raw(row_map, 'fecha compromiso', 'fecha propuesta', 'compromiso'))
        area_txt = _cell_str(row_map, 'area apoyo', 'area persona apoyo', 'cuadrilla', max_len=100)
        if area_txt and _norm_key(area_txt) in areas_map:
            area_txt = areas_map[_norm_key(area_txt)]
        obs = _cell_str(row_map, 'observaciones', 'avance observaciones', 'avance u observaciones', 'avance', max_len=1000)
        tel = _cell_str(row_map, 'telefono', 'fono', 'telefono contacto', max_len=30)
        if tel:
            ok_t, err_t = validar_telefono_chileno(tel)
            if not ok_t:
                errores.append(f"Fila {row_num}: {err_t}")
                continue
            tel = formatear_telefono_chileno(tel)

        origen_raw = _cell_str(row_map, 'origen', 'int ext').upper()
        origen = 'INT' if origen_raw == 'INT' else 'EXT'
        resp_user, resp_func = _resolver_responsable_delegacion(request, deleg, row_map)

        est_raw = _norm_key(_cell_str(row_map, 'estado', 'estatus'))
        if es_sectorial:
            fecha_comp_sec = fecha_comp or (hoy + datetime.timedelta(days=14))
            per_sec = buscar_periodo_exacto_para_fecha(fecha_comp_sec)
            est_sec = estados_map.get(est_raw) or determinar_estado_inicial_atencion(
                va_a_tubo=True, fecha_compromiso=fecha_comp_sec, hoy=hoy,
            )
            if CompromisoAgenda.objects.filter(delegacion=deleg, origen='INT', observacion=descripcion, fecha_comprometida=fecha_comp_sec).exists():
                omitidos += 1
                continue
            CompromisoAgenda.objects.create(
                delegacion=deleg,
                item=item_obj,
                periodo=per_sec,
                organizacion=None,
                origen='INT',
                solicitante=deleg.nombre[:150],
                territorio=deleg.nombre,
                responsable=resp_func,
                creado_por=request.user,
                area_apoyo=area_txt,
                fecha_comprometida=fecha_comp_sec,
                estado=est_sec,
                observacion=descripcion,
                avance_observaciones=obs,
            )
            creados += 1
            continue

        va_tubo = force_tubo or _parse_bool_si(_cell_raw(row_map, 'va a tubo', 'tubo'), default=bool(fecha_comp))
        if item_obj and (item_obj.codigo or '').upper() == 'IT006':
            va_tubo = True
        if va_tubo and not fecha_comp:
            fecha_comp = hoy + datetime.timedelta(days=14)
        per_at = buscar_periodo_exacto_para_fecha(fecha_comp if (va_tubo and fecha_comp) else hoy)
        estado_val = estados_map.get(est_raw) or determinar_estado_inicial_atencion(
            va_a_tubo=va_tubo, fecha_compromiso=fecha_comp, hoy=hoy,
        )

        ta_txt = _cell_str(row_map, 'tipo atencion', 'tipo de atencion')
        ta_obj = tipos_map.get(_norm_key(ta_txt)) or tipo_default
        sa_txt = _cell_str(row_map, 'sub atencion', 'subatencion')
        sa_obj = next(
            (s for s in subs if s.tipo_atencion_id == ta_obj.id and (not sa_txt or _norm_key(s.nombre) == _norm_key(sa_txt) or _norm_key(s.get_codigo()) == _norm_key(sa_txt))),
            next((s for s in subs if s.tipo_atencion_id == ta_obj.id), sub_default),
        )

        existente = AtencionCiudadana.objects.filter(
            delegacion=deleg,
            solicitante__iexact=solicitante,
            descripcion=descripcion,
        ).first()
        if existente:
            omitidos += 1
            continue

        AtencionCiudadana.objects.create(
            solicitante=solicitante,
            vecino=vec_obj,
            delegacion=deleg,
            periodo=per_at,
            item=item_obj,
            tipo_atencion=ta_obj,
            sub_atencion=sa_obj,
            descripcion=descripcion,
            origen=origen,
            area_apoyo=area_txt if va_tubo else '',
            fecha_compromiso=fecha_comp if va_tubo else None,
            avance_observaciones=obs,
            telefono_contacto=tel,
            usuario_responsable=resp_user,
            creado_por=request.user,
            estado=estado_val,
            va_a_tubo=va_tubo,
        )
        creados += 1

    return creados, actualizados, omitidos, errores


def _import_cartas(request, rows, delegacion_activa, es_admin):
    delegaciones_map = _delegaciones_lookup()
    estados_ok = {c[0] for c in Carta.ESTADOS}
    para_ok = {c[0] for c in Carta.PARA_CHOICES}
    pron_ok = {c[0] for c in Carta.PRONUNCIAMIENTO_CHOICES}
    hoy = timezone.localdate()

    creados = 0
    actualizados = 0
    omitidos = 0
    errores = []

    for row_num, row_map in rows:
        deleg, err_del = _resolver_delegacion_fila(row_map, delegacion_activa, es_admin, delegaciones_map)
        if err_del:
            errores.append(f"Fila {row_num}: {err_del}")
            continue

        remite = _cell_str(row_map, 'remite', 'remitente', max_len=180)
        tema = _cell_str(row_map, 'actividad o tema', 'actividad tema', 'tema', 'actividad', max_len=1000)
        if not remite or not tema:
            errores.append(f"Fila {row_num}: 'Remite' y 'Actividad o tema' son obligatorios.")
            continue

        fecha_dt = _parse_excel_date(_cell_raw(row_map, 'fecha', 'fecha ingreso')) or hoy
        numero = _cell_str(row_map, 'n', 'n carta', 'numero', 'numero carta', max_len=60)
        para_raw = _cell_str(row_map, 'para') or 'Alcaldesa'
        para_val = next((p for p in para_ok if _norm_key(p) == _norm_key(para_raw)), 'Otro')
        fono = _cell_str(row_map, 'fono contacto', 'telefono', 'fono', max_len=60)
        fecha_act = _cell_str(row_map, 'fecha de actividad', 'fecha actividad', max_len=100)
        encargado = _cell_str(row_map, 'encargado de seguimiento', 'encargado seguimiento', 'encargado', max_len=160)
        est_raw = (_cell_str(row_map, 'estado', 'estatus') or 'EN PROCESO').upper()
        est_val = est_raw if est_raw in estados_ok else 'EN PROCESO'
        pron_raw = (_cell_str(row_map, 'pronunciamiento') or 'NO APLICA').upper()
        pron_val = pron_raw if pron_raw in pron_ok else 'NO APLICA'
        derivada = _cell_str(row_map, 'derivada a', max_len=180)
        obs = _cell_str(row_map, 'observacion', 'observaciones', max_len=1000)
        uni_raw = _cell_str(row_map, 'unidad')
        uni_val = '0' if uni_raw in {'0', '0.0', 'no'} else '1'

        _, created = Carta.objects.get_or_create(
            delegacion=deleg,
            fecha=fecha_dt,
            numero=numero,
            remite=remite,
            defaults={
                'para': para_val,
                'fono_contacto': fono,
                'actividad_tema': tema,
                'fecha_actividad': fecha_act,
                'encargado_seguimiento': encargado,
                'estado': est_val,
                'pronunciamiento': pron_val,
                'derivada_a': derivada,
                'observacion': obs,
                'unidad': uni_val,
                'creado_por': request.user,
            },
        )
        if created:
            creados += 1
        else:
            omitidos += 1

    return creados, actualizados, omitidos, errores


def _import_organizaciones(request, rows, delegacion_activa, es_admin):
    delegaciones_map = _delegaciones_lookup()
    tipos_validos = {_norm_key(c[0]): c[0] for c in OrganizacionComunitaria.TIPO_CHOICES}
    creados = 0
    actualizados = 0
    omitidos = 0
    errores = []

    for row_num, row_map in rows:
        deleg, err_del = _resolver_delegacion_fila(row_map, delegacion_activa, es_admin, delegaciones_map)
        if err_del:
            errores.append(f"Fila {row_num}: {err_del}")
            continue

        nombre = _cell_str(row_map, 'nombre', 'nombre organizacion', 'organizacion', max_len=200)
        if not nombre:
            errores.append(f"Fila {row_num}: falta el nombre de la organización.")
            continue

        tipo_raw = _cell_str(row_map, 'tipo', 'tipo organizacion')
        tipo_val = tipos_validos.get(_norm_key(tipo_raw))
        if not tipo_val:
            up = nombre.upper()
            tipo_val = 'Junta de Vecinos' if ('JJVV' in up or 'JUNTA' in up or 'VECIN' in up) else 'Otra Organización Funcional'

        domicilio = _cell_str(row_map, 'domicilio legal', 'domicilio', 'direccion', max_len=250)
        territorio = _cell_str(row_map, 'territorio', 'sector', 'territ deleg', max_len=100)
        sector_obj = Sector.objects.filter(delegacion=deleg, nombre__iexact=territorio, estado='Activo').first() if territorio else None
        socios_raw = _cell_raw(row_map, 'socios activos', 'socios', 'n socios')
        try:
            socios = max(0, int(float(str(socios_raw)))) if socios_raw is not None else 0
        except (ValueError, TypeError):
            socios = 0

        fecha_const = _parse_excel_date(_cell_raw(row_map, 'fecha constitucion', 'fecha de constitucion'))
        fecha_insc = _parse_excel_date(_cell_raw(row_map, 'fecha inscripcion', 'fecha inscripcion registro'))
        num_pj = _cell_str(row_map, 'n reg p j', 'n reg pj', 'registro pj', 'personalidad juridica', max_len=50)
        reg_dir = _cell_str(row_map, 'registro directiva n', 'registro directiva', 'reg dir', max_len=50)
        rut_raw = _cell_str(row_map, 'rut', 'rut organizacion', max_len=20)
        if rut_raw:
            ok_r, rut_res = validar_rut(rut_raw)
            if not ok_r:
                errores.append(f"Fila {row_num}: {rut_res}")
                continue
            rut_raw = rut_res
        tel = _cell_str(row_map, 'telefono', 'telefono contacto', max_len=20)
        if tel:
            ok_t, err_t = validar_telefono_chileno(tel)
            if not ok_t:
                errores.append(f"Fila {row_num}: {err_t}")
                continue
            tel = formatear_telefono_chileno(tel)
        correo = _cell_str(row_map, 'correo', 'email', 'correo contacto', max_len=100)
        est_raw = _cell_str(row_map, 'estado')
        estado = 'Inactiva' if _norm_key(est_raw) in {'inactiva', 'inactivo'} else 'Activa'

        existente = OrganizacionComunitaria.all_objects.filter(nombre__iexact=nombre).first()
        if existente:
            existente.tipo_organizacion = tipo_val
            existente.domicilio_legal = domicilio or existente.domicilio_legal
            existente.delegacion = deleg
            existente.sector = sector_obj or existente.sector
            existente.territorio = territorio or (sector_obj.nombre if sector_obj else existente.territorio)
            if socios > 0:
                existente.socios_activos = socios
            existente.numero_registro_pj = num_pj or existente.numero_registro_pj
            existente.registro_directiva_numero = reg_dir or existente.registro_directiva_numero
            existente.rut = rut_raw or existente.rut
            existente.telefono_contacto = tel or existente.telefono_contacto
            existente.email_contacto = correo or existente.email_contacto
            existente.estado = estado
            existente.deleted_at = None
            existente.save()
            actualizados += 1
        else:
            OrganizacionComunitaria.objects.create(
                nombre=nombre,
                tipo_organizacion=tipo_val,
                domicilio_legal=domicilio,
                delegacion=deleg,
                sector=sector_obj,
                territorio=territorio or (sector_obj.nombre if sector_obj else deleg.nombre),
                socios_activos=socios,
                fecha_constitucion=fecha_const,
                fecha_inscripcion_registro=fecha_insc,
                numero_registro_pj=num_pj,
                registro_directiva_numero=reg_dir,
                rut=rut_raw or None,
                telefono_contacto=tel or None,
                email_contacto=correo or None,
                estado=estado,
            )
            creados += 1

    return creados, actualizados, omitidos, errores


def _import_vecinos(request, rows, delegacion_activa, es_admin):
    from core.views import _crear_o_sincronizar_usuario_vecino

    delegaciones_map = _delegaciones_lookup()
    creados = 0
    actualizados = 0
    omitidos = 0
    errores = []

    for row_num, row_map in rows:
        deleg, err_del = _resolver_delegacion_fila(row_map, delegacion_activa, es_admin, delegaciones_map)
        if err_del:
            errores.append(f"Fila {row_num}: {err_del}")
            continue

        rut_raw = _cell_str(row_map, 'rut')
        ok_r, rut_fmt = validar_rut(rut_raw)
        if not ok_r:
            errores.append(f"Fila {row_num}: {rut_fmt}")
            continue

        pn = _cell_str(row_map, 'primer nombre', 'nombres', max_len=50)
        sn = _cell_str(row_map, 'segundo nombre', max_len=50)
        ap = _cell_str(row_map, 'apellido paterno', max_len=50)
        am = _cell_str(row_map, 'apellido materno', max_len=50)
        nombre_comp = _cell_str(row_map, 'nombre completo', 'nombre', max_len=150)
        if not nombre_comp and (pn or ap):
            nombre_comp = ' '.join(p for p in (pn, sn, ap, am) if p).strip()[:150]
        if not nombre_comp:
            errores.append(f"Fila {row_num}: falta el nombre del vecino.")
            continue
        if not (pn and ap):
            pn2, sn2, ap2, am2 = separar_nombre_completo(nombre_comp)
            pn = pn or pn2
            sn = sn or sn2
            ap = ap or ap2
            am = am or am2

        direccion = _cell_str(row_map, 'direccion', 'domicilio', max_len=200)
        if not direccion:
            errores.append(f"Fila {row_num}: falta la dirección del vecino.")
            continue
        tel = _cell_str(row_map, 'telefono', 'celular', 'fono', max_len=20)
        if tel:
            ok_t, err_t = validar_telefono_chileno(tel)
            if not ok_t:
                errores.append(f"Fila {row_num}: {err_t}")
                continue
            tel = formatear_telefono_chileno(tel)
        correo = _cell_str(row_map, 'correo', 'email', 'correo electronico', max_len=150)
        territorio = _cell_str(row_map, 'sector', 'territorio', max_len=100)
        sec_obj = Sector.objects.filter(delegacion=deleg, nombre__iexact=territorio, estado='Activo').first() if territorio else None
        est_raw = _cell_str(row_map, 'estado')
        estado = 'Inactivo' if _norm_key(est_raw) == 'inactivo' else 'Activo'

        ok_l, err_l = validar_largo(nombre_comp, 150, 'Nombre')
        if not ok_l:
            errores.append(f"Fila {row_num}: {err_l}")
            continue

        existente = Vecino.all_objects.filter(rut__iexact=rut_fmt).first()
        if existente:
            existente.nombre = nombre_comp
            existente.primer_nombre = pn
            existente.segundo_nombre = sn
            existente.apellido_paterno = ap
            existente.apellido_materno = am
            existente.direccion = direccion
            if tel:
                existente.telefono = tel
            existente.delegacion = deleg
            if sec_obj:
                existente.sector = sec_obj
                existente.territorio = sec_obj.nombre
            elif territorio:
                existente.territorio = territorio
            existente.estado = estado
            existente.deleted_at = None
            existente.save()
            if correo and not User.objects.filter(email__iexact=correo).exists():
                _crear_o_sincronizar_usuario_vecino(existente, correo=correo, crear=True, actualizar_correo=False)
            actualizados += 1
        else:
            vec = Vecino.objects.create(
                rut=rut_fmt,
                nombre=nombre_comp,
                primer_nombre=pn,
                segundo_nombre=sn,
                apellido_paterno=ap,
                apellido_materno=am,
                direccion=direccion,
                telefono=tel or None,
                delegacion=deleg,
                sector=sec_obj,
                territorio=sec_obj.nombre if sec_obj else (territorio or deleg.nombre),
                estado=estado,
            )
            correo_dest = correo if (correo and not User.objects.filter(email__iexact=correo).exists()) else f"vecino.{vec.id}@vecino.cl"
            _crear_o_sincronizar_usuario_vecino(vec, correo=correo_dest, crear=True, actualizar_correo=False)
            creados += 1

    return creados, actualizados, omitidos, errores


IMPORT_MODULE_SPECS = {
    'atenciones': {
        'label': 'Atenciones Ciudadanas',
        'redirect_url_name': 'gestion_atenciones',
        'template_filename': 'Plantilla_Importar_Atenciones',
        'sheet_title': 'Atenciones',
        'headers': [
            'Solicitante', 'RUT', 'Teléfono', 'Tipo Atención', 'Sub Atención',
            'Ítem', 'Descripción', 'Observaciones', 'Origen', 'Va a Tubo',
            'Fecha Compromiso', 'Área Apoyo', 'Estado', 'Delegación',
        ],
        'example_row': [
            'María González Pérez', '12.345.678-9', '+56 9 8765 4321', 'Social', 'Ayuda social',
            'IT001', 'Solicitud de orientación social territorial.', 'Contacto inicial realizado.', 'EXT', 'No',
            '', '', 'Pendiente', 'Delegación Centro',
        ],
        'known_headers': [
            'solicitante', 'descripcion', 'actividad solicitud problema', 'actividad',
            'tipo atencion', 'item', 'fecha compromiso', 'estado', 'estatus',
        ],
        'preferred_sheets': None,
        'importer': lambda req, rows, del_act, es_adm: _import_atenciones(req, rows, del_act, es_adm, force_tubo=False),
    },
    'tubo': {
        'label': 'Tubo de Compromiso',
        'redirect_url_name': 'gestion_tubo',
        'template_filename': 'Plantilla_Importar_Tubo',
        'sheet_title': 'Tubo de Compromiso',
        'headers': [
            'Tipo Registro', 'Solicitante', 'RUT', 'Teléfono', 'Tipo Atención', 'Sub Atención',
            'Ítem', 'Descripción', 'Observaciones', 'Origen', 'Fecha Compromiso',
            'Área Apoyo', 'Estado', 'Delegación',
        ],
        'example_row': [
            'Atención al Tubo', 'Pedro Rojas Soto', '9.876.543-2', '+56 9 7654 3210', 'Infraestructura', 'Luminaria pública',
            'IT006', 'Reposición de luminaria LED en pasaje vecinal.', 'Evaluación con cuadrilla.', 'EXT',
            (timezone.localdate() + datetime.timedelta(days=14)).strftime('%Y-%m-%d'),
            'Alumbrado Público', 'Pendiente', 'Delegación Centro',
        ],
        'known_headers': [
            'descripcion', 'actividad solicitud problema', 'solicitante', 'fecha compromiso',
            'area apoyo', 'area persona apoyo', 'item', 'tipo registro',
        ],
        'preferred_sheets': None,
        'importer': lambda req, rows, del_act, es_adm: _import_atenciones(req, rows, del_act, es_adm, force_tubo=True),
    },
    'cartas': {
        'label': 'Tubo de Cartas',
        'redirect_url_name': 'cartas_listado',
        'template_filename': 'Plantilla_Importar_Cartas',
        'sheet_title': 'Tubo de Cartas',
        'headers': [
            'Fecha', 'N° Carta', 'Para', 'Remite', 'Fono Contacto', 'Actividad o Tema',
            'Fecha Actividad', 'Encargado Seguimiento', 'Estado', 'Pronunciamiento',
            'Derivada a', 'Observación', 'Unidad', 'Delegación',
        ],
        'example_row': [
            timezone.localdate().strftime('%Y-%m-%d'), 'CEN-2026-100', 'Alcaldesa', 'JJVV N° 1 Casco Histórico',
            '+56 9 8210 4401', 'Solicitud de mejoramiento de plaza vecinal.', '28/12/2026',
            'Camila Paredes', 'EN PROCESO', 'DELEGADO', 'Obras Municipales', 'En seguimiento.', '1', 'Delegación Centro',
        ],
        'known_headers': [
            'remite', 'remitente', 'actividad o tema', 'actividad tema', 'para', 'pronunciamiento', 'n carta', 'numero',
        ],
        'preferred_sheets': ('TUBO CARTAS', 'CARTAS '),
        'importer': _import_cartas,
    },
    'organizaciones': {
        'label': 'Juntas de Vecinos y Organizaciones',
        'redirect_url_name': 'gestion_organizaciones',
        'template_filename': 'Plantilla_Importar_Organizaciones',
        'sheet_title': 'Organizaciones',
        'headers': [
            'Nombre', 'Tipo', 'RUT', 'Domicilio Legal', 'Sector', 'Socios Activos',
            'N° Reg. P.J.', 'Registro Directiva N°', 'Teléfono', 'Correo', 'Estado', 'Delegación',
        ],
        'example_row': [
            'JJVV Ejemplo La Serena', 'Junta de Vecinos', '65.111.099-8', 'Av. Balmaceda 500', 'Casco Histórico',
            48, 'PJ-2026-99', 'DIR-2026-99', '+56 9 8111 2233', 'jjvv.ejemplo@organizacion.cl', 'Activa', 'Delegación Centro',
        ],
        'known_headers': [
            'nombre', 'nombre organizacion', 'organizacion', 'domicilio legal', 'domicilio', 'territorio', 'territ deleg', 'socios activos',
        ],
        'preferred_sheets': None,
        'importer': _import_organizaciones,
    },
    'vecinos': {
        'label': 'Padrón de Vecinos',
        'redirect_url_name': 'gestion_vecinos',
        'template_filename': 'Plantilla_Importar_Vecinos',
        'sheet_title': 'Vecinos',
        'headers': [
            'RUT', 'Nombre Completo', 'Dirección', 'Teléfono', 'Correo', 'Sector', 'Estado', 'Delegación',
        ],
        'example_row': [
            '12.345.678-9', 'María González Pérez', 'Av. Balmaceda 120, La Serena', '+56 9 8765 4321',
            'maria.gonzalez@vecino.cl', 'Casco Histórico', 'Activo', 'Delegación Centro',
        ],
        'known_headers': [
            'rut', 'nombre completo', 'nombre', 'primer nombre', 'direccion', 'domicilio', 'telefono',
        ],
        'preferred_sheets': None,
        'importer': _import_vecinos,
    },
}


def ejecutar_importacion_excel(request, modulo, delegacion_activa, es_admin):
    spec = IMPORT_MODULE_SPECS.get(modulo)
    if not spec:
        raise ValueError("Módulo de importación no soportado.")
    archivo = request.FILES.get('archivo_excel')
    rows = _leer_filas_excel(archivo, spec['known_headers'], spec.get('preferred_sheets'))
    if not rows:
        raise ValueError("El archivo Excel no contiene filas de datos para importar.")
    return spec['importer'](request, rows, delegacion_activa, es_admin)
