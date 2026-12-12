import calendar
import csv
import datetime
import io
import itertools
import re
import unicodedata
from django.db.models import F, Q
from django.http import HttpResponse
from django.utils import timezone

# Mapeo bidireccional de vocales y caracteres especiales para búsquedas en español
VOWEL_MAP = {
    'a': ('a', 'á', 'A', 'Á'),
    'e': ('e', 'é', 'E', 'É'),
    'i': ('i', 'í', 'I', 'Í'),
    'o': ('o', 'ó', 'O', 'Ó'),
    'u': ('u', 'ú', 'ü', 'U', 'Ú', 'Ü'),
    'á': ('a', 'á', 'A', 'Á'),
    'é': ('e', 'é', 'E', 'É'),
    'í': ('i', 'í', 'I', 'Í'),
    'ó': ('o', 'ó', 'O', 'Ó'),
    'ú': ('u', 'ú', 'ü', 'U', 'Ú', 'Ü'),
    'ü': ('u', 'ú', 'ü', 'U', 'Ú', 'Ü'),
    'n': ('n', 'ñ', 'N', 'Ñ'),
    'ñ': ('n', 'ñ', 'N', 'Ñ'),
}

def get_accent_variations(word):
    """
    Genera permutaciones fonéticas y con tildes para una palabra en español,
    permitiendo que búsquedas como 'medica', 'educacion' o 'compania' coincidan 
    con 'médica', 'educación' o 'compañía' en SQLite y PostgreSQL.
    """
    if not word:
        return []
    word = word.strip()
    if len(word) > 25:
        return [word]

    choices = [VOWEL_MAP.get(c.lower(), (c,)) for c in word]
    total = 1
    for ch in choices:
        total *= len(ch)
        if total > 64:
            base = ''.join(c[0] for c in choices)
            res = {word, base}
            for i, c in enumerate(base):
                if c in ('a', 'e', 'i', 'o', 'u', 'n'):
                    alt = VOWEL_MAP[c][1]
                    res.add(base[:i] + alt + base[i+1:])
            return list(res)
            
    return [''.join(p) for p in itertools.product(*choices)]

def build_accent_query(field_names, q):
    """
    Construye un objeto Q compuesto tolerante a tildes y mayúsculas/minúsculas.
    """
    if not q or not q.strip():
        return Q()
    
    words = q.strip().split()
    overall_q = Q()
    for word in words:
        variants = get_accent_variations(word)
        word_q = Q()
        for field in field_names:
            for v in variants:
                word_q |= Q(**{f"{field}__icontains": v})
        overall_q &= word_q
    return overall_q


# =====================================================================
# VALIDACIÓN MATEMÁTICA Y NORMALIZACIÓN DE RUT CHILENO (MÓDULO 11)
# =====================================================================

def calcular_dv(cuerpo_str):
    """
    Calcula el dígito verificador para un cuerpo numérico de RUT mediante algoritmo Módulo 11.
    Retorna un caracter ('0'-'9' o 'K').
    """
    cuerpo = str(cuerpo_str).strip()
    if not cuerpo.isdigit():
        return None
    
    multiplicador = 2
    suma = 0
    for digito in reversed(cuerpo):
        suma += int(digito) * multiplicador
        multiplicador = 2 if multiplicador == 7 else multiplicador + 1
        
    resto = suma % 11
    resultado = 11 - resto
    if resultado == 11:
        return '0'
    elif resultado == 10:
        return 'K'
    return str(resultado)

def validar_rut(rut_completo):
    """
    Valida rigurosamente un RUT chileno:
    1. Verifica caracteres permitidos (dígitos, puntos, guion, K/k)
    2. Valida rango de longitud (entre 7 y 9 dígitos más DV)
    3. Comprueba el dígito verificador con el algoritmo Módulo 11
    
    Retorna una tupla: (es_valido: bool, rut_formateado_o_error: str)
    """
    if not rut_completo or not isinstance(rut_completo, str):
        return False, "El RUT es obligatorio."

    # Limpiar caracteres de formato
    rut_limpio = rut_completo.strip().replace('.', '').replace('-', '').replace(' ', '').upper()
    
    if len(rut_limpio) < 7 or len(rut_limpio) > 10:
        return False, "El RUT debe tener entre 7 y 9 dígitos más el dígito verificador."

    cuerpo = rut_limpio[:-1]
    dv = rut_limpio[-1]

    if not cuerpo.isdigit():
        return False, "El cuerpo del RUT debe contener únicamente números."

    if dv not in "0123456789K":
        return False, "El dígito verificador debe ser un número del 0 al 9 o la letra K."

    # Validar que no sea un número absurdo (menor a 50.000)
    if int(cuerpo) < 50000:
        return False, "El número de RUT ingresado no corresponde a un rango válido."

    dv_calculado = calcular_dv(cuerpo)
    if dv != dv_calculado:
        return False, f"El dígito verificador '{dv}' es incorrecto."

    # Formatear canónicamente como XX.XXX.XXX-Y
    rut_formateado = formatear_rut(cuerpo + dv)
    return True, rut_formateado

def formatear_rut(rut_str):
    """
    Convierte cualquier RUT limpio o sucio en el formato estándar chileno: 12.345.678-K
    """
    if not rut_str:
        return ""
    limpio = str(rut_str).strip().replace('.', '').replace('-', '').replace(' ', '').upper()
    if len(limpio) < 2:
        return limpio
    cuerpo = limpio[:-1]
    dv = limpio[-1]
    if not cuerpo.isdigit():
        return f"{cuerpo}-{dv}"
    cuerpo_fmt = "{:,}".format(int(cuerpo)).replace(',', '.')
    return f"{cuerpo_fmt}-{dv}"

def generar_rut_valido(numero):
    """Genera un RUT chileno válido dado un número base."""
    num_str = str(numero).strip()
    dv = calcular_dv(num_str)
    return formatear_rut(f"{num_str}{dv}")


# =====================================================================
# VALIDACIONES DE LONGITUD DE CARACTERES Y FORMATO GENERAL
# =====================================================================

def validar_largo(texto, max_len, nombre_campo):
    """
    Verifica que el texto no supere el largo máximo de caracteres.
    Retorna (valido: bool, mensaje_error: str o None)
    """
    if texto and len(str(texto).strip()) > max_len:
        return False, f"El campo '{nombre_campo}' excede el límite máximo permitido de {max_len} caracteres (actual: {len(str(texto).strip())})."
    return True, None


def validar_direccion(direccion, nombre_campo="Dirección", max_len=250):
    """
    Valida que una dirección o domicilio legal contenga obligatoriamente letras
    (nombre de calle, avenida o pasaje) y números (numeración), además de respetar el largo máximo.
    Si está vacía, retorna (True, None) para permitir campos opcionales vacíos.
    """
    if not direccion or not str(direccion).strip():
        return True, None
    texto = str(direccion).strip()
    ok_len, err_len = validar_largo(texto, max_len, nombre_campo)
    if not ok_len:
        return False, err_len
    tiene_letras = bool(re.search(r'[a-zA-ZáéíóúÁÉÍÓÚñÑüÜ]', texto))
    tiene_numeros = bool(re.search(r'\d', texto))
    if not (tiene_letras and tiene_numeros):
        return False, f"El campo '{nombre_campo}' debe contener tanto letras (calle o pasaje) como números (numeración)."
    return True, None

def validar_telefono_chileno(telefono):
    """
    Valida un número telefónico chileno fijo o móvil (+56 seguido de 9 dígitos nacionales).
    """
    if not telefono or not str(telefono).strip():
        return True, None  # Es opcional si no viene
    tel_limpio = re.sub(r'[\s\-\+\(\)]', '', str(telefono).strip())
    if tel_limpio in ('', '56'):
        return True, None  # Solo el prefijo internacional sin dígitos adicionales
    if not tel_limpio.isdigit():
        return False, "El teléfono debe contener únicamente números y código internacional (+56)."
    nac = tel_limpio[2:] if tel_limpio.startswith('56') else tel_limpio
    if len(nac) == 0:
        return True, None
    if len(nac) != 9 or nac[0] == '0':
        return False, "El teléfono debe tener 9 dígitos tras +56 (ej: +56 9 1234 5678 para celular o +56 51 220 1234 para fijo)."
    return True, None

def formatear_telefono_chileno(telefono):
    """
    Normaliza y formatea un número telefónico chileno fijo o móvil:
    +56 9 1234 5678, +56 2 2123 4567 o +56 51 220 1234.
    """
    if not telefono or not str(telefono).strip():
        return ""
    digits = re.sub(r'\D', '', str(telefono).strip())
    if digits in ('', '56'):
        return ""
    nac = digits[2:] if digits.startswith('56') else digits
    if not nac:
        return ""
    if len(nac) == 9:
        if nac[0] in ('9', '2'):
            return f"+56 {nac[0]} {nac[1:5]} {nac[5:]}"
        return f"+56 {nac[:2]} {nac[2:5]} {nac[5:]}"
    if len(nac) == 8:
        return f"+56 9 {nac[:4]} {nac[4:]}"
    return str(telefono).strip()

def validar_imagen_subida(archivo, max_mb=2):
    """
    Valida que el archivo subido sea una imagen real JPEG o PNG de hasta 2 MiB.
    Verifica cabeceras mágicas para evitar spoofing de extensiones.
    """
    if not archivo:
        return False, "No se adjuntó ningún archivo de imagen."

    # Límite de tamaño: max_mb * 1024 * 1024 bytes
    limite_bytes = max_mb * 1024 * 1024
    if archivo.size > limite_bytes:
        return False, f"La imagen supera el tamaño máximo permitido de {max_mb} MiB ({round(archivo.size / (1024*1024), 2)} MiB)."

    # Validar extensión
    ext = archivo.name.lower().split('.')[-1] if '.' in archivo.name else ''
    if ext not in ['jpg', 'jpeg', 'png']:
        return False, "Formato no permitido. Solo se aceptan imágenes en formato JPEG o PNG (.jpg, .jpeg, .png)."

    # Validar cabeceras binarias reales (Magic bytes)
    try:
        pos_inicial = archivo.tell()
        cabecera = archivo.read(16)
        archivo.seek(pos_inicial)
        
        es_jpeg = cabecera.startswith(b'\xff\xd8\xff')
        es_png = cabecera.startswith(b'\x89PNG\r\n\x1a\n')
        if not (es_jpeg or es_png):
            return False, "El archivo no contiene una imagen JPEG o PNG válida y bien formada."
    except Exception as e:
        return False, f"Error al validar el archivo de imagen: {str(e)}"

    return True, None


# =====================================================================
# EXPORTACIÓN GENUINA A MICROSOFT EXCEL (.XLSX)
# =====================================================================

def _build_dated_filename(filename, ext):
    """Agrega la fecha actual en formato DD-MM-YYYY al nombre del archivo exportado."""
    base = str(filename).strip()
    if base.lower().endswith(f".{ext}"):
        base = base[:-len(ext) - 1]
    fecha_str = timezone.localdate().strftime('%d-%m-%Y')
    if not re.search(r'\d{2}-\d{2}-\d{4}$', base):
        base = f"{base}_{fecha_str}"
    return f"{base}.{ext}"


def export_to_excel_xlsx(filename, sheet_title, headers, rows):
    """
    Genera un archivo binario nativo de Microsoft Excel (.xlsx) usando openpyxl.
    Aplica diseño profesional institucional:
    - Encabezado con fondo azul oscuro/pizarra (#1E293B), texto blanco y negrita.
    - Bordes delgados y celdas legibles.
    - Auto-ajuste de ancho de columnas según el contenido.
    """
    import openpyxl
    from openpyxl.styles import Font, PatternFill, Alignment, Border, Side
    from openpyxl.utils import get_column_letter

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = str(sheet_title)[:31]  # Excel limita el nombre de hoja a 31 caracteres

    # Estilos del encabezado
    header_font = Font(name='Segoe UI', size=11, bold=True, color='FFFFFF')
    header_fill = PatternFill(start_color='1E293B', end_color='1E293B', fill_type='solid')
    header_alignment = Alignment(horizontal='center', vertical='center', wrap_text=True)

    thin_border = Border(
        left=Side(style='thin', color='E2E8F0'),
        right=Side(style='thin', color='E2E8F0'),
        top=Side(style='thin', color='E2E8F0'),
        bottom=Side(style='thin', color='E2E8F0')
    )
    cell_font = Font(name='Segoe UI', size=10, color='1E293B')
    cell_alignment = Alignment(vertical='center')

    # Escribir encabezados
    ws.append(headers)
    ws.row_dimensions[1].height = 26

    for col_idx in range(1, len(headers) + 1):
        cell = ws.cell(row=1, column=col_idx)
        cell.font = header_font
        cell.fill = header_fill
        cell.alignment = header_alignment
        cell.border = thin_border

    # Escribir filas de datos
    for row_idx, row_data in enumerate(rows, start=2):
        ws.append(list(row_data))
        ws.row_dimensions[row_idx].height = 20
        for col_idx in range(1, len(headers) + 1):
            cell = ws.cell(row=row_idx, column=col_idx)
            cell.font = cell_font
            cell.border = thin_border
            cell.alignment = cell_alignment

    # Autoajustar ancho de columnas
    for col in ws.columns:
        max_len = 0
        col_letter = get_column_letter(col[0].column)
        for cell in col:
            val_str = str(cell.value or '')
            max_len = max(max_len, len(val_str))
        ws.column_dimensions[col_letter].width = max(max_len + 4, 12)

    # Preparar respuesta HTTP binaria
    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    clean_filename = _build_dated_filename(filename, 'xlsx')
    response = HttpResponse(
        output.getvalue(),
        content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'
    )
    response['Content-Disposition'] = f'attachment; filename="{clean_filename}"'
    return response

def export_to_excel_csv(filename, headers, rows):
    """Fallback a CSV en caso de ser necesario."""
    clean_filename = _build_dated_filename(filename, 'csv')
    response = HttpResponse(content_type='text/csv; charset=utf-8-sig')
    response['Content-Disposition'] = f'attachment; filename="{clean_filename}"'
    response.write('\ufeff')
    writer = csv.writer(response, delimiter=';', dialect='excel')
    writer.writerow(headers)
    for row in rows:
        writer.writerow(row)
    return response


def construir_nombre_completo(primer_nombre, segundo_nombre='', apellido_paterno='', apellido_materno=''):
    """Une primer nombre, segundo nombre y apellidos omitiendo vacíos y normalizando espacios."""
    partes = [
        ' '.join((p or '').split())
        for p in (primer_nombre, segundo_nombre, apellido_paterno, apellido_materno)
    ]
    return ' '.join(p for p in partes if p)


def separar_nombre_completo(nombre_completo):
    """Divide un nombre completo legado en (primer_nombre, segundo_nombre, apellido_paterno, apellido_materno)."""
    tokens = (nombre_completo or '').strip().split()
    if not tokens:
        return '', '', '', ''
    if len(tokens) == 1:
        return tokens[0], '', '', ''
    if len(tokens) == 2:
        return tokens[0], '', tokens[1], ''
    if len(tokens) == 3:
        return tokens[0], '', tokens[1], tokens[2]
    return tokens[0], ' '.join(tokens[1:-2]), tokens[-2], tokens[-1]


def separar_nombre_usuario(first_name, last_name=''):
    """Divide first_name + last_name de Django User sin duplicar apellidos ya incluidos en first_name."""
    fn = ' '.join((first_name or '').split())
    ln = ' '.join((last_name or '').split())
    if not fn and not ln:
        return '', '', '', ''
    if ln and fn and not fn.lower().endswith(ln.lower()):
        ft = fn.split()
        lt = ln.split()
        pn = ft[0] if ft else ''
        sn = ' '.join(ft[1:])
        ap = lt[0] if lt else ''
        am = ' '.join(lt[1:])
        return pn, sn, ap, am
    return separar_nombre_completo(fn or ln)


def obtener_partes_nombre_objeto(obj):
    """Retorna (primer_nombre, segundo_nombre, apellido_paterno, apellido_materno) para Funcionario, Vecino o User."""
    if not obj:
        return '', '', '', ''
    if hasattr(obj, 'get_partes_nombre'):
        return obj.get_partes_nombre()
    if hasattr(obj, 'username'):
        try:
            func = obj.funcionario
        except Exception:
            func = None
        if func is not None and (func.primer_nombre or func.apellido_paterno):
            return (
                func.primer_nombre,
                func.segundo_nombre,
                func.apellido_paterno,
                func.apellido_materno,
            )
        return separar_nombre_usuario(getattr(obj, 'first_name', ''), getattr(obj, 'last_name', ''))
    return separar_nombre_completo(str(obj))


def obtener_nombre_corto(obj):
    """Retorna 'PrimerNombre ApellidoPaterno' (o nombre completo de organización si corresponde)."""
    if not obj:
        return ''
    if hasattr(obj, 'tipo_organizacion') and hasattr(obj, 'nombre'):
        return (obj.nombre or '').strip()
    ident = getattr(obj, 'identificador_institucional', '') or ''
    user_ref = obj if hasattr(obj, 'username') else getattr(obj, 'user', None)
    if not ident and user_ref is not None:
        try:
            func = user_ref.funcionario
            ident = getattr(func, 'identificador_institucional', '') or ''
        except Exception:
            ident = ''
    if ident.startswith('ORG-'):
        nombre_org = (getattr(user_ref, 'first_name', '') or '').strip() if user_ref else ''
        if nombre_org:
            return nombre_org
    pn, _sn, ap, _am = obtener_partes_nombre_objeto(obj)
    corto = ' '.join(p for p in (pn, ap) if p).strip()
    if corto:
        return corto
    if hasattr(obj, 'user'):
        return getattr(obj.user, 'username', '')
    if hasattr(obj, 'username'):
        return obj.username
    return str(obj)


def extraer_partes_persona_desde_post(post_data, prefix='', exigir_estructurado=True):
    """
    Extrae primer_nombre, segundo_nombre, apellido_paterno y apellido_materno desde POST.
    Si solo viene el campo legado 'nombre', lo separa automáticamente como respaldo.
    Retorna (nombre_completo, partes_dict, error_msg).
    """
    pn = ' '.join(post_data.get(f'{prefix}primer_nombre', '').split())
    sn = ' '.join(post_data.get(f'{prefix}segundo_nombre', '').split())
    ap = ' '.join(post_data.get(f'{prefix}apellido_paterno', '').split())
    am = ' '.join(post_data.get(f'{prefix}apellido_materno', '').split())
    nombre_legado = ' '.join(post_data.get(f'{prefix}nombre', '').split())

    usando_legado = not pn and not ap and bool(nombre_legado)
    if usando_legado:
        if len(nombre_legado) > 150:
            return '', {}, "El nombre completo no puede superar los 150 caracteres."
        return nombre_legado, {}, None

    if exigir_estructurado and (not pn or not ap):
        return '', {}, "El primer nombre y el apellido paterno son obligatorios."

    if not usando_legado:
        for campo, val in (
            ('Primer nombre', pn),
            ('Segundo nombre', sn),
            ('Apellido paterno', ap),
            ('Apellido materno', am),
        ):
            if len(val) > 50:
                return '', {}, f"El campo '{campo}' no puede superar los 50 caracteres."

    nombre_completo = nombre_legado if usando_legado else construir_nombre_completo(pn, sn, ap, am)
    if not nombre_completo:
        return '', {}, "El nombre completo es obligatorio."
    if len(nombre_completo) > 150:
        return '', {}, "El nombre completo no puede superar los 150 caracteres."

    return nombre_completo, {
        'primer_nombre': pn,
        'segundo_nombre': sn,
        'apellido_paterno': ap,
        'apellido_materno': am,
    }, None


def normalizar_slug_usuario(texto):
    """Normaliza tildes/ñ/espacios dejando solo caracteres ASCII alfanuméricos en minúscula."""
    descompuesto = unicodedata.normalize('NFKD', (texto or '').strip())
    sin_tildes = ''.join(c for c in descompuesto if not unicodedata.combining(c))
    return re.sub(r'[^a-z0-9]', '', sin_tildes.lower())


def generar_username_funcionario(primer_nombre, apellido_paterno, exclude_user_id=None):
    """
    Genera automáticamente un nombre de usuario único con la inicial del primer nombre
    y el apellido paterno (ej. María González -> mgonzalez, colisión -> mgonzalez2).
    """
    from django.contrib.auth.models import User

    pn = normalizar_slug_usuario(primer_nombre)
    ap = normalizar_slug_usuario(apellido_paterno)
    base = f"{pn[:1]}{ap}"[:140] or "func"

    candidato = base
    sufijo = 2
    qs = User.objects.all()
    if exclude_user_id:
        qs = qs.exclude(id=exclude_user_id)
    while qs.filter(username__iexact=candidato).exists():
        candidato = f"{base[:140]}{sufijo}"
        sufijo += 1
    return candidato


# =====================================================================
# FERIADOS CHILE, DÍAS HÁBILES, TRIMESTRES Y PERÍODOS
# =====================================================================

_SOLSTICIO_PUEBLOS_INDIGENAS = {
    2024: 20,
    2025: 20,
    2026: 21,
    2027: 21,
    2028: 20,
    2029: 20,
    2030: 21,
}


def calcular_pascua(anio):
    """Calcula la fecha de Domingo de Resurrección según algoritmo gregoriano."""
    a = anio % 19
    b = anio // 100
    c = anio % 100
    d = b // 4
    e = b % 4
    f = (b + 8) // 25
    g = (b - f + 1) // 3
    h = (19 * a + b - d - g + 15) % 30
    i = c // 4
    k = c % 4
    l = (32 + 2 * e + 2 * i - h - k) % 7
    m = (a + 11 * h + 22 * l) // 451
    mes = (h + l - 7 * m + 114) // 31
    dia = ((h + l - 7 * m + 114) % 31) + 1
    return datetime.date(anio, mes, dia)


def _trasladar_lunes_ley_19668(fecha):
    """Traslada feriado al lunes correspondiente según Ley 19.668 (Chile)."""
    wd = fecha.weekday()  # 0=Lu .. 6=Do
    if wd in (1, 2, 3):  # Ma, Mi, Ju -> lunes anterior
        return fecha - datetime.timedelta(days=wd)
    if wd == 4:  # Vi -> lunes siguiente
        return fecha + datetime.timedelta(days=3)
    return fecha


def feriados_chile_por_anio(anio):
    """Retorna dict {date: nombre_feriado} con los feriados legales nacionales de Chile."""
    anio = int(anio)
    feriados = {
        datetime.date(anio, 1, 1): 'Año Nuevo',
        datetime.date(anio, 5, 1): 'Día Nacional del Trabajo',
        datetime.date(anio, 5, 21): 'Día de las Glorias Navales',
        datetime.date(anio, 6, _SOLSTICIO_PUEBLOS_INDIGENAS.get(anio, 21)): 'Día Nacional de los Pueblos Indígenas',
        _trasladar_lunes_ley_19668(datetime.date(anio, 6, 29)): 'San Pedro y San Pablo',
        datetime.date(anio, 7, 16): 'Día de la Virgen del Carmen',
        datetime.date(anio, 8, 15): 'Asunción de la Virgen',
        datetime.date(anio, 9, 18): 'Independencia Nacional',
        datetime.date(anio, 9, 19): 'Día de las Glorias del Ejército',
        _trasladar_lunes_ley_19668(datetime.date(anio, 10, 12)): 'Encuentro de Dos Mundos',
        datetime.date(anio, 10, 31): 'Día de las Iglesias Evangélicas y Protestantes',
        datetime.date(anio, 11, 1): 'Día de Todos los Santos',
        datetime.date(anio, 12, 8): 'Inmaculada Concepción',
        datetime.date(anio, 12, 25): 'Navidad',
    }
    pascua = calcular_pascua(anio)
    feriados[pascua - datetime.timedelta(days=2)] = 'Viernes Santo'
    feriados[pascua - datetime.timedelta(days=1)] = 'Sábado Santo'
    # Ley 20.215: 17 sep si 18 es martes; 20 sep si 19 es jueves
    sep18 = datetime.date(anio, 9, 18)
    if sep18.weekday() == 1:
        feriados[datetime.date(anio, 9, 17)] = 'Feriado Fiestas Patrias'
    elif sep18.weekday() == 2:
        feriados[datetime.date(anio, 9, 20)] = 'Feriado Fiestas Patrias'
    return feriados


def es_dia_habil_chile(fecha):
    """Retorna True si la fecha es lunes a viernes y no es feriado legal de Chile."""
    if not fecha or fecha.weekday() >= 5:
        return False
    return fecha not in feriados_chile_por_anio(fecha.year)


def contar_dias_habiles_chile(inicio, termino):
    """Cuenta días hábiles (lunes a viernes descontando feriados legales de Chile) en [inicio, termino]."""
    if not inicio or not termino or termino < inicio:
        return 0
    cache_feriados = {}
    habiles = 0
    cur = inicio
    while cur <= termino:
        if cur.weekday() < 5:
            if cur.year not in cache_feriados:
                cache_feriados[cur.year] = feriados_chile_por_anio(cur.year)
            if cur not in cache_feriados[cur.year]:
                habiles += 1
        cur += datetime.timedelta(days=1)
    return habiles


def obtener_trimestre(fecha=None):
    """Retorna (numero_trimestre, etiqueta) ej. (4, 'Trimestre 4 - 01-10-2026 a 31-12-2026')."""
    fecha = fecha or timezone.localdate()
    q = ((fecha.month - 1) // 3) + 1
    mes_inicio = (q - 1) * 3 + 1
    mes_fin = q * 3
    dia_fin = calendar.monthrange(fecha.year, mes_fin)[1]
    f_ini = datetime.date(fecha.year, mes_inicio, 1)
    f_fin = datetime.date(fecha.year, mes_fin, dia_fin)
    return q, f"Trimestre {q} - {f_ini.strftime('%d-%m-%Y')} a {f_fin.strftime('%d-%m-%Y')}"


def buscar_periodo_exacto_para_fecha(fecha):
    """Retorna el Período cuyo rango [fecha_inicio, fecha_termino] contiene exactamente a `fecha` (o None)."""
    if not fecha:
        return None
    from configuration.models import Periodo
    return (
        Periodo.objects.filter(estado__iexact='Abierto', fecha_inicio__lte=fecha, fecha_termino__gte=fecha)
        .order_by('-fecha_inicio', '-id')
        .first()
        or Periodo.objects.filter(fecha_inicio__lte=fecha, fecha_termino__gte=fecha)
        .order_by('-fecha_inicio', '-id')
        .first()
    )


def buscar_periodo_para_fecha(fecha=None):
    """Retorna el Período activo que contiene la fecha (o el período Abierto vigente más cercano)."""
    from configuration.models import Periodo
    ref = fecha or timezone.localdate()
    return (
        buscar_periodo_exacto_para_fecha(ref)
        or Periodo.objects.filter(estado__iexact='Abierto').order_by('-fecha_inicio', '-id').first()
    )


def sincronizar_periodos_por_fechas():
    """
    Reasigna automáticamente el `periodo` de Atenciones Ciudadanas, Compromisos
    Sectoriales y Actividades según las fechas vigentes de los Períodos registrados.
    Útil tanto al crear/modificar/eliminar un Período como al cargar vistas operativas.
    """
    from activities.models import Actividad, AtencionCiudadana, FelicitacionReclamo
    from agenda.models import CompromisoAgenda
    from configuration.models import Periodo

    periodos = list(Periodo.objects.order_by('-fecha_inicio', '-id'))

    def _match_periodo_id(fecha):
        if not fecha:
            return None
        fallback_id = None
        for p in periodos:
            if p.fecha_inicio and p.fecha_termino and p.fecha_inicio <= fecha <= p.fecha_termino:
                if (p.estado or '').strip().lower() == 'abierto':
                    return p.id
                if fallback_id is None:
                    fallback_id = p.id
        return fallback_id

    def _to_local_date(val):
        if not val:
            return timezone.localdate()
        if isinstance(val, datetime.datetime):
            return timezone.localdate(val) if timezone.is_aware(val) else val.date()
        return val

    now_ts = timezone.now()
    actualizados = 0

    at_updates = {}
    for at_id, va_tubo, f_comp, created_at, per_id in AtencionCiudadana.all_objects.values_list(
        'id', 'va_a_tubo', 'fecha_compromiso', 'created_at', 'periodo_id'
    ):
        ref_fecha = f_comp if (va_tubo and f_comp) else _to_local_date(created_at)
        target_id = _match_periodo_id(ref_fecha)
        if per_id != target_id:
            at_updates.setdefault(target_id, []).append(at_id)
    for target_id, ids in at_updates.items():
        actualizados += AtencionCiudadana.all_objects.filter(id__in=ids).update(
            periodo_id=target_id, updated_at=now_ts
        )

    comp_updates = {}
    for comp_id, f_comp, created_at, per_id in CompromisoAgenda.all_objects.values_list(
        'id', 'fecha_comprometida', 'created_at', 'periodo_id'
    ):
        ref_fecha = f_comp or _to_local_date(created_at)
        target_id = _match_periodo_id(ref_fecha)
        if per_id != target_id:
            comp_updates.setdefault(target_id, []).append(comp_id)
    for target_id, ids in comp_updates.items():
        actualizados += CompromisoAgenda.all_objects.filter(id__in=ids).update(
            periodo_id=target_id, updated_at=now_ts
        )

    act_updates = {}
    for act_id, f_act, per_id in Actividad.all_objects.values_list(
        'id', 'fecha_actividad', 'periodo_id'
    ):
        target_id = _match_periodo_id(f_act)
        if target_id is not None and per_id != target_id:
            act_updates.setdefault(target_id, []).append(act_id)
    for target_id, ids in act_updates.items():
        actualizados += Actividad.all_objects.filter(id__in=ids).update(
            periodo_id=target_id, updated_at=now_ts
        )

    fr_updates = {}
    for fr_id, f_ev, created_at, per_id in FelicitacionReclamo.all_objects.values_list(
        'id', 'fecha_evento', 'created_at', 'periodo_id'
    ):
        ref_fecha = f_ev or _to_local_date(created_at)
        target_id = _match_periodo_id(ref_fecha)
        if per_id != target_id:
            fr_updates.setdefault(target_id, []).append(fr_id)
    for target_id, ids in fr_updates.items():
        actualizados += FelicitacionReclamo.all_objects.filter(id__in=ids).update(
            periodo_id=target_id, updated_at=now_ts
        )

    return actualizados


ESTADOS_ATENCION_VALIDOS = (
    'Registrada',
    'Pendiente',
    'En proceso',
    'Vencida',
    'Resuelta',
    'Cancelada',
)
ESTADOS_ATENCION_MANUALES = (
    'Registrada',
    'Pendiente',
    'En proceso',
    'Cancelada',
)


def determinar_estado_inicial_atencion(va_a_tubo, fecha_compromiso=None, hoy=None):
    """
    Determina el estado inicial según reglas del SGR:
    - Atención regular (`va_a_tubo=False`): siempre 'Pendiente'.
    - Enviada al Tubo (`va_a_tubo=True`):
      * 'Pendiente' si la fecha propuesta pertenece al período/trimestre actual.
      * 'Registrada' (Ingresada) si pertenece a otro período o trimestre.
    """
    if not va_a_tubo or not fecha_compromiso:
        return 'Pendiente'

    from configuration.models import Periodo
    hoy = hoy or timezone.localdate()
    per_hoy = (
        Periodo.objects.filter(estado__iexact='Abierto', fecha_inicio__lte=hoy, fecha_termino__gte=hoy)
        .order_by('-fecha_inicio', '-id')
        .first()
        or Periodo.objects.filter(fecha_inicio__lte=hoy, fecha_termino__gte=hoy)
        .order_by('-fecha_inicio', '-id')
        .first()
    )
    per_comp = (
        Periodo.objects.filter(estado__iexact='Abierto', fecha_inicio__lte=fecha_compromiso, fecha_termino__gte=fecha_compromiso)
        .order_by('-fecha_inicio', '-id')
        .first()
        or Periodo.objects.filter(fecha_inicio__lte=fecha_compromiso, fecha_termino__gte=fecha_compromiso)
        .order_by('-fecha_inicio', '-id')
        .first()
    )
    if per_hoy:
        if per_comp and per_comp.id == per_hoy.id:
            return 'Pendiente'
        return 'Registrada'

    q_hoy = (hoy.year, ((hoy.month - 1) // 3) + 1)
    q_comp = (fecha_compromiso.year, ((fecha_compromiso.month - 1) // 3) + 1)
    return 'Pendiente' if q_comp == q_hoy else 'Registrada'


def actualizar_atenciones_y_tubo_vencidos(hoy=None):
    """
    Marca automáticamente como 'Vencida' toda Atención o Compromiso de Tubo activo
    cuya fecha propuesta (`fecha_compromiso` / `fecha_comprometida`), período o
    trimestre correspondiente ya haya pasado. Nunca modifica registros 'Resuelta'
    ni 'Cancelada'.
    """
    from activities.models import AtencionCiudadana
    from agenda.models import CompromisoAgenda

    hoy = hoy or timezone.localdate()
    q_start_month = (((hoy.month - 1) // 3) * 3) + 1
    inicio_trimestre = datetime.date(hoy.year, q_start_month, 1)
    inicio_trimestre_dt = datetime.datetime.combine(inicio_trimestre, datetime.time.min)
    if timezone.is_naive(inicio_trimestre_dt):
        try:
            inicio_trimestre_dt = timezone.make_aware(inicio_trimestre_dt, timezone.get_current_timezone())
        except Exception:
            pass

    estados_activos = ['Registrada', 'Pendiente', 'En proceso']
    now_ts = timezone.now()

    vencidas_at = AtencionCiudadana.objects.filter(
        estado__in=estados_activos
    ).filter(
        Q(va_a_tubo=True, fecha_compromiso__lt=hoy)
        | (
            Q(va_a_tubo=True, fecha_compromiso__isnull=True)
            & (
                Q(periodo__fecha_termino__lt=hoy, created_at__date__lte=F('periodo__fecha_termino'))
                | Q(created_at__lt=inicio_trimestre_dt)
            )
        )
        | (
            Q(va_a_tubo=False)
            & (
                Q(periodo__fecha_termino__lt=hoy, created_at__date__lte=F('periodo__fecha_termino'))
                | Q(created_at__lt=inicio_trimestre_dt)
            )
        )
    ).update(estado='Vencida', updated_at=now_ts)

    vencidas_comp = CompromisoAgenda.objects.filter(
        estado__in=estados_activos,
        fecha_comprometida__lt=hoy,
    ).update(estado='Vencida', updated_at=now_ts)

    return vencidas_at + vencidas_comp

