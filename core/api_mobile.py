"""
API REST JSON v1 para la app móvil Android (SGR).
Reutiliza los modelos, permisos y lógica de negocio existentes sin alterar las vistas web.
Usa tokens firmados con django.core.signing (sin dependencias externas adicionales).
"""

import datetime
import hashlib
import hmac
import json
import logging
import os
import secrets
from functools import wraps
from smtplib import SMTPException
from types import SimpleNamespace

from django.contrib.auth import authenticate
from django.contrib.auth.decorators import login_required
from django.contrib.auth.models import User
from django.core import signing
from django.core.exceptions import ValidationError
from django.core.mail.message import BadHeaderError
from django.core.validators import validate_email
from django.db import transaction
from django.db.models import Max, Q
from django.http import JsonResponse
from django.shortcuts import get_object_or_404
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt

from accounts.models import Delegacion, Funcionario, FuncionarioRol, Sector
from activities.models import (
    Actividad,
    AtencionCiudadana,
    AuditoriaValidacionEvidencia,
    Evidencia,
    ValidacionEvidencia,
    get_or_create_actividad_para_atencion,
    get_or_create_actividad_para_compromiso,
)
from agenda.models import AjusteDesempenio, CompromisoAgenda
from configuration.models import AreaApoyo, ConfiguracionMeta, Periodo
from configuration.planilla import (
    build_planilla_funcionario,
    build_semaforo_equipo,
    contar_semaforo_items_funcionario,
    ensure_fixed_items,
)
from core.context_processors import global_context
from core.utils import (
    ESTADOS_ATENCION_MANUALES,
    actualizar_atenciones_y_tubo_vencidos,
    buscar_periodo_exacto_para_fecha,
    buscar_periodo_para_fecha,
    formatear_telefono_chileno,
    obtener_nombre_corto,
    separar_nombre_completo,
    sincronizar_periodos_por_fechas,
    validar_imagen_subida,
    validar_largo,
    validar_rut,
    validar_telefono_chileno,
)
from core.views import (
    _adjuntar_roles_tubo_items,
    _calcular_metricas_semaforo_equipo,
    _construir_item_tubo,
    _correo_en_uso_por_otra_cuenta,
    _estado_grupo_tubo,
    _funcionarios_municipales_qs,
    _guardar_evidencias_atencion,
    _guardar_evidencias_compromiso,
    _identificador_vecino,
    _items_atencion_qs,
    _normalizar_estado_tubo,
    _send_recovery_code,
    _validate_password,
    _validar_estado_manual_objeto,
)
from websocket.services import publish_module_changed

logger = logging.getLogger(__name__)

MOBILE_TOKEN_SALT = "sgr.mobile.api.v1"
MOBILE_TOKEN_MAX_AGE = 60 * 60 * 24 * 7  # 7 días
MOBILE_RECOVERY_SALT = "sgr.mobile.recovery.v1"
MOBILE_RESET_SALT = "sgr.mobile.reset.v1"
MOBILE_RECOVERY_MAX_AGE = 600  # 10 minutos


def _json_error(message, status=400, code=None):
    payload = {"ok": False, "error": message}
    if code:
        payload["code"] = code
    return JsonResponse(payload, status=status)


def _parse_json_body(request):
    if not request.body:
        return {}
    try:
        data = json.loads(request.body.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except (ValueError, UnicodeDecodeError):
        return {}


def _create_mobile_token(user):
    return signing.dumps(
        {"uid": user.id, "username": user.username},
        salt=MOBILE_TOKEN_SALT,
    )


def _decode_mobile_token(token):
    return signing.loads(
        token,
        salt=MOBILE_TOKEN_SALT,
        max_age=MOBILE_TOKEN_MAX_AGE,
    )


def _build_mobile_context(request, user):
    """Construye global_context sin mutar sesiones de cookies ni escribir en django_session."""
    sess = {}
    raw_del_hdr = (
        request.headers.get("X-Delegacion-Id")
        or request.GET.get("delegacion_activa")
        or ""
    ).strip()
    if raw_del_hdr:
        if raw_del_hdr.lower() in {"global", "0", "todas"}:
            sess["delegacion_activa_id"] = "global"
        elif raw_del_hdr.isdigit():
            sess["delegacion_activa_id"] = int(raw_del_hdr)

    fake_req = SimpleNamespace(
        user=user,
        session=sess,
        GET=request.GET,
        META=request.META,
        headers=request.headers,
    )
    return global_context(fake_req)


def _serialize_delegacion(del_obj):
    if not del_obj:
        return None
    return {
        "id": del_obj.id,
        "codigo": del_obj.get_codigo(),
        "nombre": del_obj.nombre,
        "comuna": del_obj.comuna or "",
        "estado": del_obj.estado,
    }


def _serialize_user_session(request, user, ctx):
    func = ctx.get("funcionario_actual")
    permisos = dict(ctx.get("permisos", {}))
    permisos["puede_validar_evidencia"] = bool(
        permisos.get("es_admin")
        or permisos.get("es_coordinador")
        or permisos.get("es_delegado")
    )

    foto_url = None
    if func:
        rel_foto = func.get_foto_url()
        if rel_foto:
            foto_url = request.build_absolute_uri(rel_foto)

    if func:
        pn, sn, ap, am = func.get_partes_nombre()
        if not any((pn, sn, ap, am)):
            pn, sn, ap, am = separar_nombre_completo(user.get_full_name() or user.first_name or "")
        perfil_rut = func.get_rut()
        perfil_telefono = func.telefono or ""
        if func.delegacion:
            perfil_delegacion = func.delegacion.nombre
        elif ctx.get("delegacion_activa"):
            perfil_delegacion = ctx["delegacion_activa"].nombre
        elif permisos.get("es_admin"):
            perfil_delegacion = "Global (Todas las delegaciones)"
        else:
            perfil_delegacion = "Comuna de La Serena"
    else:
        pn, sn, ap, am = separar_nombre_completo(user.get_full_name() or user.first_name)
        perfil_rut = ""
        perfil_telefono = ""
        if ctx.get("delegacion_activa"):
            perfil_delegacion = ctx["delegacion_activa"].nombre
        elif permisos.get("es_admin"):
            perfil_delegacion = "Global (Todas las delegaciones)"
        else:
            perfil_delegacion = "Comuna de La Serena"

    return {
        "id": user.id,
        "funcionario_id": func.id if func else None,
        "username": user.username,
        "email": user.email or "",
        "nombre_corto": ctx.get("usuario_nombre_corto") or obtener_nombre_corto(user),
        "nombre_completo": func.get_nombre_completo() if func else (user.get_full_name() or user.username),
        "primer_nombre": pn or "",
        "segundo_nombre": sn or "",
        "apellido_paterno": ap or "",
        "apellido_materno": am or "",
        "rut": perfil_rut or "",
        "telefono": perfil_telefono,
        "perfil_delegacion": perfil_delegacion,
        "perfil_sector": "",
        "rol": ctx.get("user_rol_name", "Operador"),
        "identificador": func.identificador_institucional if func else "",
        "foto_url": foto_url,
        "debe_cambiar_contrasena": bool(func and func.debe_cambiar_contrasena),
        "permisos": permisos,
        "can_switch_delegacion": bool(ctx.get("can_switch_delegacion", False)),
        "delegacion_activa": _serialize_delegacion(ctx.get("delegacion_activa")),
        "delegaciones_autorizadas": [
            _serialize_delegacion(d) for d in ctx.get("delegaciones_autorizadas", [])
        ],
    }


def mobile_api_auth(allow_password_change_pending=False):
    def decorator(view_func):
        @wraps(view_func)
        def _wrapped(request, *args, **kwargs):
            auth_header = request.headers.get("Authorization", "").strip()
            if not auth_header.lower().startswith("bearer "):
                return _json_error("Token de autenticación requerido.", status=401, code="auth_required")
            token = auth_header[7:].strip()
            if not token:
                return _json_error("Token de autenticación vacío.", status=401, code="auth_required")

            try:
                payload = _decode_mobile_token(token)
            except signing.SignatureExpired:
                return _json_error("Tu sesión ha expirado. Inicia sesión nuevamente.", status=401, code="token_expired")
            except signing.BadSignature:
                return _json_error("Token inválido.", status=401, code="token_invalid")

            user = User.objects.filter(id=payload.get("uid")).first()
            if not user or not user.is_active:
                return _json_error("Usuario inactivo o no encontrado.", status=401, code="user_inactive")

            ctx = _build_mobile_context(request, user)
            if ctx.get("permisos", {}).get("es_cliente"):
                return _json_error(
                    "Acceso denegado: la app móvil SGR es exclusiva para funcionarios municipales.",
                    status=403,
                    code="client_forbidden",
                )

            func = ctx.get("funcionario_actual")
            if not allow_password_change_pending and func and func.debe_cambiar_contrasena:
                return _json_error(
                    "Debes cambiar tu contraseña inicial antes de continuar.",
                    status=403,
                    code="password_change_required",
                )

            request.user = user
            request.mobile_ctx = ctx
            return view_func(request, *args, **kwargs)

        return _wrapped

    return decorator


# =====================================================================
# 1. MÓDULO LOGIN Y SESIÓN
# =====================================================================


@csrf_exempt
def api_mobile_login(request):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    data = _parse_json_body(request)
    identifier = str(data.get("username") or "").strip()
    password = str(data.get("password") or "")

    if not identifier or not password:
        return _json_error("Ingresa usuario/correo/RUT y contraseña.", status=400)

    # Misma resolución de usuario que core.views.login_view
    auth_candidates = []
    for u_cand in User.objects.filter(
        Q(username__iexact=identifier) | Q(email__iexact=identifier)
    ).order_by("-is_active", "id"):
        if u_cand not in auth_candidates:
            auth_candidates.append(u_cand)

    rut_ok, rut_fmt = validar_rut(identifier)
    if rut_ok:
        for u_r in User.objects.filter(username__iexact=rut_fmt).order_by("-is_active", "id"):
            if u_r not in auth_candidates:
                auth_candidates.append(u_r)
        for func_cli in Funcionario.all_objects.filter(
            Q(identificador_institucional=_identificador_vecino(rut_fmt))
            | (Q(identificador_institucional__startswith="ORG-") & Q(rut__iexact=rut_fmt))
        ).select_related("user").order_by("-user__is_active", "user_id"):
            if func_cli.user not in auth_candidates:
                auth_candidates.append(func_cli.user)

    user = None
    user_candidate = auth_candidates[0] if auth_candidates else None
    inactive_user_matched = None
    for cand in auth_candidates:
        if not cand.is_active:
            if cand.check_password(password):
                inactive_user_matched = cand
            continue
        auth_u = authenticate(request, username=cand.username, password=password)
        if auth_u is not None:
            user = auth_u
            user_candidate = cand
            break

    if user is None and not auth_candidates:
        user = authenticate(request, username=identifier, password=password)

    if user is None:
        if inactive_user_matched is not None or (
            user_candidate and not user_candidate.is_active and len(auth_candidates) == 1
        ):
            return _json_error(
                "La cuenta de usuario se encuentra inactiva en el sistema. Contacte al administrador.",
                status=403,
                code="user_inactive",
            )
        return _json_error(
            "Credenciales incorrectas. Verifique usuario, correo o RUT y contraseña.",
            status=401,
            code="invalid_credentials",
        )

    if not user.is_active:
        return _json_error(
            "La cuenta de usuario se encuentra inactiva en el sistema. Contacte al administrador.",
            status=403,
            code="user_inactive",
        )

    ctx = _build_mobile_context(request, user)
    if ctx.get("permisos", {}).get("es_cliente"):
        return _json_error(
            "Esta app es exclusiva para funcionarios municipales.",
            status=403,
            code="client_forbidden",
        )

    token = _create_mobile_token(user)
    return JsonResponse(
        {
            "ok": True,
            "token": token,
            "user": _serialize_user_session(request, user, ctx),
        }
    )


@csrf_exempt
@mobile_api_auth(allow_password_change_pending=True)
def api_mobile_me(request):
    if request.method != "GET":
        return _json_error("Método no permitido. Usa GET.", status=405)
    return JsonResponse(
        {
            "ok": True,
            "user": _serialize_user_session(request, request.user, request.mobile_ctx),
        }
    )


@csrf_exempt
@mobile_api_auth(allow_password_change_pending=True)
def api_mobile_cambiar_contrasena(request):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    data = _parse_json_body(request)
    password = str(data.get("nueva_contrasena") or "")
    confirmation = str(data.get("confirmar_contrasena") or "")

    err = _validate_password(password)
    if err:
        return _json_error(err, status=400)
    if password != confirmation:
        return _json_error("Las contraseñas no coinciden.", status=400)

    func = Funcionario.all_objects.filter(user=request.user).first()
    request.user.set_password(password)
    request.user.save()
    if func and func.debe_cambiar_contrasena:
        func.debe_cambiar_contrasena = False
        func.save(update_fields=["debe_cambiar_contrasena"])

    ctx = _build_mobile_context(request, request.user)
    return JsonResponse(
        {
            "ok": True,
            "message": "Contraseña actualizada exitosamente.",
            "token": _create_mobile_token(request.user),
            "user": _serialize_user_session(request, request.user, ctx),
        }
    )


def _hash_recovery_code(email, code):
    raw = f"{email.lower().strip()}:{str(code).strip()}".encode("utf-8")
    return hashlib.sha256(raw).hexdigest()


@csrf_exempt
def api_mobile_recuperar_contrasena(request):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    data = _parse_json_body(request)
    email = str(data.get("email") or "").strip().lower()
    if not email:
        return _json_error("Ingresa tu correo electrónico registrado.", status=400)
    try:
        validate_email(email)
    except ValidationError:
        return _json_error("Por favor ingresa un correo electrónico válido.", status=400)

    user = User.objects.filter(email__iexact=email, is_active=True).first()
    code_hash = ""
    uid = None
    if user:
        code = f"{secrets.randbelow(1_000_000):06d}"
        try:
            _send_recovery_code(user.email, code)
        except (OSError, SMTPException, BadHeaderError):
            logger.exception("No se pudo enviar el código de recuperación desde la API móvil.")
            return _json_error(
                "No fue posible enviar el correo en este momento. Verifica la configuración SMTP e inténtalo nuevamente.",
                status=500,
            )
        uid = user.id
        code_hash = _hash_recovery_code(email, code)

    parts = email.split("@")
    masked_email = f"{parts[0][0]}***@{parts[1]}" if len(parts) == 2 and parts[0] else email

    recovery_token = signing.dumps(
        {"uid": uid, "email": email, "code_hash": code_hash},
        salt=MOBILE_RECOVERY_SALT,
    )
    return JsonResponse(
        {
            "ok": True,
            "message": "Si la cuenta existe, recibirás un código de 6 dígitos en el correo asociado.",
            "recovery_token": recovery_token,
            "masked_email": masked_email,
        }
    )


@csrf_exempt
def api_mobile_validar_codigo(request):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    data = _parse_json_body(request)
    recovery_token = str(data.get("recovery_token") or "").strip()
    codigo = str(data.get("codigo") or "").strip()

    if not recovery_token or not codigo:
        return _json_error("Ingresa el código de verificación de 6 dígitos.", status=400)

    try:
        payload = signing.loads(
            recovery_token,
            salt=MOBILE_RECOVERY_SALT,
            max_age=MOBILE_RECOVERY_MAX_AGE,
        )
    except signing.SignatureExpired:
        return _json_error(
            "El código de verificación ha vencido (vigencia máxima de 10 minutos). Solicita uno nuevo.",
            status=400,
        )
    except signing.BadSignature:
        return _json_error("Sesión de recuperación inválida. Inicia el proceso nuevamente.", status=400)

    uid = payload.get("uid")
    email = payload.get("email") or ""
    expected_hash = payload.get("code_hash") or ""
    entered_hash = _hash_recovery_code(email, codigo)

    if not uid or not expected_hash or not hmac.compare_digest(expected_hash, entered_hash):
        return _json_error("Código de verificación incorrecto. Revísalo e inténtalo nuevamente.", status=400)

    reset_token = signing.dumps({"uid": uid, "email": email}, salt=MOBILE_RESET_SALT)
    return JsonResponse(
        {
            "ok": True,
            "message": "Código validado correctamente. Ahora define tu nueva contraseña.",
            "reset_token": reset_token,
        }
    )


@csrf_exempt
def api_mobile_nueva_contrasena(request):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    data = _parse_json_body(request)
    reset_token = str(data.get("reset_token") or "").strip()
    password = str(data.get("nueva_contrasena") or "")
    confirmation = str(data.get("confirmar_contrasena") or "")

    if not reset_token:
        return _json_error("Sesión de restablecimiento expirada. Inicia nuevamente.", status=400)

    try:
        payload = signing.loads(
            reset_token,
            salt=MOBILE_RESET_SALT,
            max_age=MOBILE_RECOVERY_MAX_AGE,
        )
    except signing.SignatureExpired:
        return _json_error("El tiempo para cambiar la contraseña expiró. Solicita un nuevo código.", status=400)
    except signing.BadSignature:
        return _json_error("Token de restablecimiento inválido.", status=400)

    err = _validate_password(password)
    if err:
        return _json_error(err, status=400)
    if password != confirmation:
        return _json_error("Las contraseñas no coinciden.", status=400)

    user = User.objects.filter(id=payload.get("uid"), is_active=True).first()
    if not user:
        return _json_error("No se encontró una cuenta activa asociada.", status=404)

    user.set_password(password)
    user.save()
    func = Funcionario.all_objects.filter(user=user).first()
    if func and func.debe_cambiar_contrasena:
        func.debe_cambiar_contrasena = False
        func.save(update_fields=["debe_cambiar_contrasena"])

    return JsonResponse(
        {
            "ok": True,
            "message": "Contraseña restablecida exitosamente. Ya puedes iniciar sesión.",
        }
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_perfil_datos(request):
    """Actualiza correo electrónico y teléfono del usuario autenticado (misma lógica que perfil_usuario web)."""
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    user = request.user
    funcionario = Funcionario.all_objects.filter(user=user).first()
    data = _parse_json_body(request)

    email = str(data.get("email") or "").strip()
    telefono = str(data.get("telefono") or "").strip()

    ok, err = validar_largo(telefono, 20, "Teléfono")
    if not ok:
        return _json_error(err, status=400)
    if telefono:
        ok, err = validar_telefono_chileno(telefono)
        if not ok:
            return _json_error(err, status=400)
        telefono = formatear_telefono_chileno(telefono)

    if not email:
        return _json_error("El correo electrónico es obligatorio.", status=400)
    ok, err = validar_largo(email, 100, "Correo Electrónico")
    if not ok:
        return _json_error(err, status=400)
    try:
        validate_email(email)
    except ValidationError:
        return _json_error("El correo electrónico no tiene un formato válido.", status=400)

    if _correo_en_uso_por_otra_cuenta(email, exclude_user_id=user.id, tipo_cuenta="staff"):
        return _json_error("Ese correo electrónico ya pertenece a otra cuenta.", status=400)

    user.email = email
    user.save(update_fields=["email"])
    if funcionario:
        funcionario.telefono = telefono
        funcionario.save(update_fields=["telefono"])

    del_id_ws = funcionario.delegacion_id if (funcionario and funcionario.delegacion_id) else "global"
    transaction.on_commit(lambda: publish_module_changed("usuarios", del_id_ws, "update", user.id))

    ctx = _build_mobile_context(request, user)
    return JsonResponse(
        {
            "ok": True,
            "message": "Tus datos fueron actualizados correctamente.",
            "user": _serialize_user_session(request, user, ctx),
        }
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_perfil_foto(request):
    """Actualiza la foto de perfil del usuario autenticado (recorta cuadrado 1:1 a 400x400 si es necesario)."""
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST multipart.", status=405)

    user = request.user
    foto_file = request.FILES.get("foto") or request.FILES.get("imagen")
    if not foto_file:
        return _json_error("No se seleccionó ninguna imagen para guardar.", status=400)

    funcionario = Funcionario.all_objects.filter(user=user).first()
    if not funcionario:
        del_def = Delegacion.objects.first()
        funcionario = Funcionario.objects.create(
            user=user,
            identificador_institucional=f"FUN-{user.id:04d}",
            delegacion=del_def,
        )

    # Validar y normalizar a cuadrado 1:1 (igual que Croppr.js en la web)
    import io
    from django.core.files.base import ContentFile
    from PIL import Image, ImageOps

    try:
        foto_file.seek(0)
        img = Image.open(foto_file)
        img = ImageOps.exif_transpose(img)
        if img.mode not in ("RGB", "RGBA"):
            img = img.convert("RGB")
        w, h = img.size
        side = min(w, h)
        left = (w - side) // 2
        top = (h - side) // 2
        img = img.crop((left, top, left + side, top + side))
        if side > 512:
            img = img.resize((512, 512), Image.Resampling.LANCZOS)

        buf = io.BytesIO()
        if img.mode == "RGBA":
            img.save(buf, format="PNG", optimize=True)
            ext = "png"
        else:
            img.save(buf, format="JPEG", quality=88, optimize=True)
            ext = "jpg"
        raw_bytes = buf.getvalue()
        if len(raw_bytes) > 2 * 1024 * 1024:
            return _json_error("La fotografía supera el límite máximo de 2 MiB.", status=400)

        file_name = f"avatar_{user.username}_{timezone.now().strftime('%Y%m%d%H%M%S')}.{ext}"
        c_file = ContentFile(raw_bytes, name=file_name)
        valido, err = validar_imagen_subida(c_file, max_mb=2)
        if not valido:
            return _json_error(err or "Imagen inválida.", status=400)

        funcionario.foto.save(file_name, c_file, save=True)
    except Exception:
        logger.exception("Error procesando foto de perfil desde la app móvil.")
        return _json_error("No se pudo procesar la imagen seleccionada. Usa formato JPG o PNG.", status=400)

    del_id_ws = funcionario.delegacion_id if funcionario.delegacion_id else "global"
    transaction.on_commit(lambda: publish_module_changed("usuarios", del_id_ws, "update", user.id))

    ctx = _build_mobile_context(request, user)
    return JsonResponse(
        {
            "ok": True,
            "message": "¡Foto de perfil actualizada exitosamente!",
            "user": _serialize_user_session(request, user, ctx),
        }
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_perfil_password(request):
    """Cambio de contraseña voluntario desde Mi Perfil (pide contraseña actual + nueva + confirmación)."""
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    user = request.user
    funcionario = Funcionario.all_objects.filter(user=user).first()
    data = _parse_json_body(request)

    current_pw = str(data.get("password_actual") or "")
    new_pw1 = str(data.get("password_nueva") or "")
    new_pw2 = str(data.get("password_confirmacion") or "")

    if not user.check_password(current_pw):
        return _json_error("La contraseña actual no es correcta.", status=400)
    if new_pw1 != new_pw2:
        return _json_error("Las nuevas contraseñas no coinciden.", status=400)

    err_pw = _validate_password(new_pw1)
    if err_pw:
        return _json_error(err_pw, status=400)

    user.set_password(new_pw1)
    user.save()
    if funcionario and funcionario.debe_cambiar_contrasena:
        funcionario.debe_cambiar_contrasena = False
        funcionario.save(update_fields=["debe_cambiar_contrasena"])

    ctx = _build_mobile_context(request, user)
    return JsonResponse(
        {
            "ok": True,
            "message": "¡Contraseña actualizada exitosamente!",
            "token": _create_mobile_token(user),
            "user": _serialize_user_session(request, user, ctx),
        }
    )


# =====================================================================
# 2. MÓDULO TUBO DE COMPROMISOS (COMPLETO + VALIDACIÓN DE EVIDENCIAS)
# =====================================================================


def _serialize_tubo_item(request, it, ctx, validaciones_by_act_id=None):
    permisos = ctx["permisos"]
    es_admin = permisos["es_admin"]
    es_coordinador = permisos["es_coordinador"]
    es_delegado = permisos["es_delegado"]
    del_activa = ctx["delegacion_activa"]

    same_delegacion = bool(
        es_admin or es_coordinador or (del_activa and it["delegacion_id"] == del_activa.id)
    )

    actividad = it.get("actividad")
    evidencias_list = []
    if actividad is not None:
        raw_evs = list(actividad.evidencias.all())
        raw_evs.sort(key=lambda e: e.created_at)
        for ev in raw_evs:
            has_img = bool(ev.imagen and str(ev.imagen.name).strip())
            has_file = bool(ev.archivo and str(ev.archivo.name).strip())
            if not has_img and not has_file:
                continue
            file_field = ev.imagen if has_img else ev.archivo
            try:
                url = request.build_absolute_uri(file_field.url)
            except Exception:
                url = ""
            evidencias_list.append(
                {
                    "id": ev.id,
                    "momento": ev.momento,
                    "es_imagen": has_img,
                    "nombre_archivo": os.path.basename(file_field.name),
                    "url": url,
                    "created_at": ev.created_at.isoformat() if ev.created_at else "",
                }
            )

    has_before = any(e["momento"] == "antes" for e in evidencias_list)
    has_after = any(e["momento"] == "despues" for e in evidencias_list)

    val_obj = None
    if actividad is not None:
        if validaciones_by_act_id is not None:
            val_obj = validaciones_by_act_id.get(actividad.id)
        else:
            val_obj = (
                ValidacionEvidencia.objects.select_related("verificador__user")
                .filter(actividad=actividad)
                .order_by("-updated_at", "-id")
                .first()
            )

    validacion_data = None
    if val_obj is not None:
        validacion_data = {
            "resultado": val_obj.resultado,
            "observaciones": val_obj.observaciones or "",
            "verificador_nombre": val_obj.verificador.get_nombre_corto() if val_obj.verificador_id else "",
            "fecha": val_obj.updated_at.isoformat() if val_obj.updated_at else "",
        }

    raw_estado_ev = it.get("estado_evidencia") or "Pendiente"
    has_any_ev = bool(evidencias_list)
    if raw_estado_ev.lower() == "aprobado":
        estado_ev = "Aprobado"
    elif raw_estado_ev.lower() == "rechazado":
        estado_ev = "Rechazado"
    elif has_any_ev:
        estado_ev = "Pendiente"
    else:
        estado_ev = "Sin evidencias"
    can_audit_role = bool(es_admin or es_coordinador or es_delegado)
    can_validate = bool(can_audit_role and same_delegacion and has_before and has_after)
    can_upload = bool(
        permisos.get("puede_ingresar_atencion", True)
        and same_delegacion
        and estado_ev != "Aprobado"
    )
    can_change_state = bool(
        permisos.get("puede_cambiar_estado_atencion", True) and same_delegacion
    )
    can_edit = bool((not it["es_atencion"]) and can_change_state)
    can_delete = bool(
        (not it["es_atencion"])
        and permisos.get("puede_eliminar", False)
        and same_delegacion
    )

    delegacion = it.get("delegacion")
    organizacion = it.get("organizacion")

    return {
        "item_tipo": it["item_tipo"],
        "es_atencion": bool(it["es_atencion"]),
        "id": it["id"],
        "codigo_tubo": it["codigo_tubo"],
        "codigo_atencion": it["codigo_atencion"],
        "origen": it["origen"],
        "created_at": it["created_at"].isoformat() if it.get("created_at") else "",
        "solicitante": it["solicitante"],
        "telefono": it.get("telefono") or "",
        "organizacion_nombre": organizacion.nombre if organizacion else "",
        "delegacion_id": it["delegacion_id"],
        "delegacion_nombre": delegacion.nombre if delegacion else "",
        "sector_id": it.get("sector_id"),
        "territorio_sub": it.get("territorio_sub") or "",
        "item_id": it.get("item_id"),
        "item_nombre": it.get("item_nombre") or "",
        "tipo_nombre": it.get("tipo_nombre") or "",
        "sub_nombre": it.get("sub_nombre") or "",
        "descripcion": it.get("descripcion") or "",
        "evidencia_codigo": it.get("evidencia_codigo") or "",
        "estado_evidencia": estado_ev,
        "has_before": has_before,
        "has_after": has_after,
        "evidencias": evidencias_list,
        "validacion": validacion_data,
        "auditoria_rechazo": actividad.auditoria_rechazo_actual() if actividad is not None else None,
        "auditoria_historial": actividad.historial_auditoria_evidencia() if actividad is not None else [],
        "usuario_responsable_id": it.get("usuario_responsable_id"),
        "responsable_nombre": it.get("responsable_nombre") or "Sin asignar",
        "responsable_username": it.get("responsable_username") or "",
        "responsable_rol": it.get("responsable_rol") or "",
        "creado_por_nombre": it.get("creado_por_nombre") or "Sistema",
        "fecha_compromiso": it["fecha_compromiso"].isoformat() if it.get("fecha_compromiso") else None,
        "area_apoyo": it.get("area_apoyo") or "",
        "avance_observaciones": it.get("avance_observaciones") or "",
        "periodo_id": it.get("periodo_id"),
        "periodo_nombre": it.get("periodo_nombre") or "",
        "trimestre_label": it.get("trimestre_label") or "",
        "estado": it["estado"],
        "estado_grupo": it["estado_grupo"],
        "puede_validar_evidencia": can_validate,
        "puede_auditar_rol": bool(can_audit_role and same_delegacion),
        "puede_subir_evidencia": can_upload,
        "puede_cambiar_estado": can_change_state,
        "puede_editar": can_edit,
        "puede_eliminar": can_delete,
    }


def _resolver_delegacion_mobile(request, ctx):
    es_admin = ctx["permisos"]["es_admin"]
    del_activa = ctx["delegacion_activa"]
    if es_admin:
        del_param_raw = request.GET.get("delegacion")
        if del_param_raw is not None:
            del_param = del_param_raw.strip()
            if del_param and del_param.isdigit():
                return Delegacion.objects.filter(id=int(del_param), estado="Activa").first()
            return None
        return del_activa
    return del_activa


def _obtener_objeto_tubo(tipo, obj_id):
    if tipo == "atencion":
        obj = get_object_or_404(
            AtencionCiudadana.objects.select_related(
                "delegacion", "item", "periodo", "tipo_atencion", "sub_atencion",
                "usuario_responsable", "creado_por", "vecino", "vecino__sector",
                "organizacion", "organizacion__sector", "actividad",
            ).prefetch_related("actividad__evidencias"),
            id=obj_id,
            va_a_tubo=True,
        )
        return obj
    if tipo == "sector":
        obj = get_object_or_404(
            CompromisoAgenda.objects.select_related(
                "delegacion", "periodo", "item", "sector", "organizacion",
                "organizacion__sector", "responsable__user", "creado_por",
                "actividad_origen",
            ).prefetch_related("actividad_origen__evidencias"),
            id=obj_id,
        )
        return obj
    return None


@csrf_exempt
@mobile_api_auth()
def api_mobile_tubo_list(request):
    if request.method != "GET":
        return _json_error("Método no permitido. Usa GET.", status=405)

    ctx = request.mobile_ctx
    sincronizar_periodos_por_fechas()
    actualizar_atenciones_y_tubo_vencidos()

    es_admin = ctx["permisos"]["es_admin"]
    del_activa = ctx["delegacion_activa"]
    todas_delegaciones = Delegacion.objects.filter(estado="Activa").order_by("id")
    delegacion_seleccionada = _resolver_delegacion_mobile(request, ctx)

    qs_at = (
        AtencionCiudadana.objects.filter(va_a_tubo=True)
        .select_related(
            "delegacion", "item", "periodo", "tipo_atencion", "sub_atencion",
            "usuario_responsable", "creado_por", "vecino", "vecino__sector",
            "organizacion", "organizacion__sector", "actividad",
        )
        .prefetch_related("actividad__evidencias")
    )

    qs_sec = (
        CompromisoAgenda.objects.filter(Q(sector__isnull=False) | Q(delegacion__isnull=False))
        .select_related(
            "delegacion", "periodo", "item", "sector", "organizacion",
            "organizacion__sector", "responsable__user", "creado_por",
            "actividad_origen",
        )
        .prefetch_related("actividad_origen__evidencias")
    )

    if not es_admin:
        if del_activa:
            qs_at = qs_at.filter(delegacion=del_activa)
            qs_sec = qs_sec.filter(delegacion=del_activa)
        else:
            qs_at = qs_at.none()
            qs_sec = qs_sec.none()
    elif delegacion_seleccionada:
        qs_at = qs_at.filter(delegacion=delegacion_seleccionada)
        qs_sec = qs_sec.filter(delegacion=delegacion_seleccionada)

    items_base = [_construir_item_tubo("atencion", at) for at in qs_at] + [
        _construir_item_tubo("sector", comp) for comp in qs_sec
    ]

    periodo_actual = ctx.get("periodo_activo_global") or buscar_periodo_para_fecha()
    periodo_actual_id = str(periodo_actual.id) if periodo_actual else ""
    if "periodo" in request.GET:
        filtro_periodo = request.GET.get("periodo", "").strip()
    else:
        filtro_periodo = periodo_actual_id

    if filtro_periodo.isdigit():
        items_base = [it for it in items_base if str(it.get("periodo_id") or "") == filtro_periodo]

    tubo_total_count = len(items_base)
    ingresados_count = sum(1 for it in items_base if it["estado_grupo"] == "ingresado")
    proceso_count = sum(1 for it in items_base if it["estado_grupo"] == "proceso")
    pendientes_count = sum(1 for it in items_base if it["estado_grupo"] == "pendiente")
    vencidas_count = sum(1 for it in items_base if it["estado_grupo"] == "vencida")
    realizados_count = sum(1 for it in items_base if it["estado_grupo"] == "realizado")
    canceladas_count = sum(1 for it in items_base if it["estado_grupo"] == "cancelada")
    pct_realizado = round((realizados_count / tubo_total_count * 100), 1) if tubo_total_count > 0 else 0.0
    pct_pendientes = round((pendientes_count / tubo_total_count * 100), 1) if tubo_total_count > 0 else 0.0

    # Filtros de lista
    q = request.GET.get("q", "").strip()
    filtro_estado = request.GET.get("estado", "").strip()
    filtro_origen = request.GET.get("origen", "").strip()
    filtro_responsable = request.GET.get("responsable", "").strip()
    filtro_evidencia = request.GET.get("evidencia", "").strip().lower()

    items_filtrados = list(items_base)
    if q:
        q_low = q.lower()
        items_filtrados = [
            it
            for it in items_filtrados
            if (
                q_low in it["codigo_tubo"].lower()
                or q_low in it["codigo_atencion"].lower()
                or q_low in it["solicitante"].lower()
                or q_low in it["descripcion"].lower()
                or q_low in it["avance_observaciones"].lower()
                or q_low in it["area_apoyo"].lower()
                or q_low in it["territorio_sub"].lower()
                or q_low in it["responsable_nombre"].lower()
                or q_low in it["responsable_username"].lower()
                or (it["organizacion"] and q_low in it["organizacion"].nombre.lower())
            )
        ]

    if filtro_estado:
        grupo_filtro = _estado_grupo_tubo(_normalizar_estado_tubo(filtro_estado))
        items_filtrados = [it for it in items_filtrados if it["estado_grupo"] == grupo_filtro]

    if filtro_origen:
        orig_low = filtro_origen.lower()
        items_filtrados = [it for it in items_filtrados if it["origen"].lower() == orig_low]

    if filtro_responsable and filtro_responsable.isdigit():
        resp_uid = int(filtro_responsable)
        items_filtrados = [it for it in items_filtrados if it["usuario_responsable_id"] == resp_uid]

    if filtro_evidencia in {"sin_evidencias", "pendiente", "aprobado", "rechazado"}:
        def _ev_bucket(it):
            est = (it.get("estado_evidencia") or "Pendiente").lower()
            if est == "aprobado":
                return "aprobado"
            if est == "rechazado":
                return "rechazado"
            act = it.get("actividad")
            has_any = False
            if act is not None:
                has_any = any(
                    bool((ev.imagen and str(ev.imagen.name).strip()) or (ev.archivo and str(ev.archivo.name).strip()))
                    for ev in act.evidencias.all()
                )
            return "pendiente" if has_any else "sin_evidencias"

        items_filtrados = [it for it in items_filtrados if _ev_bucket(it) == filtro_evidencia]

    orden = request.GET.get("orden", "-fecha_registro").strip()
    if orden == "fecha_registro":
        items_filtrados.sort(key=lambda it: it["created_at"])
    elif orden == "fecha_compromiso":
        items_filtrados.sort(key=lambda it: (it["fecha_compromiso"] is None, it["fecha_compromiso"] or datetime.date.max))
    elif orden == "-fecha_compromiso":
        items_filtrados.sort(
            key=lambda it: (it["fecha_compromiso"] is None, it["fecha_compromiso"] or datetime.date.min),
            reverse=True,
        )
    elif orden == "solicitante":
        items_filtrados.sort(key=lambda it: it["solicitante"].lower())
    elif orden == "estado":
        items_filtrados.sort(key=lambda it: it["estado"].lower())
    else:
        items_filtrados.sort(key=lambda it: it["created_at"], reverse=True)

    items_filtrados = _adjuntar_roles_tubo_items(items_filtrados)

    # Precargar validaciones en una sola consulta
    act_ids = [it["actividad"].id for it in items_filtrados if it.get("actividad") is not None]
    validaciones_by_act_id = {}
    if act_ids:
        for val in (
            ValidacionEvidencia.objects.filter(actividad_id__in=act_ids)
            .select_related("verificador__user")
            .order_by("updated_at", "id")
        ):
            validaciones_by_act_id[val.actividad_id] = val

    serialized_items = [
        _serialize_tubo_item(request, it, ctx, validaciones_by_act_id=validaciones_by_act_id)
        for it in items_filtrados
    ]

    # Resumen por colaboradores
    funcionarios_scope = (
        _funcionarios_municipales_qs(
            Funcionario.objects.filter(estado="Activo", user__is_active=True)
        )
        .select_related("user", "delegacion")
        .prefetch_related("funcionariorol_set__rol")
        .order_by("user__first_name")
    )
    if not es_admin:
        if del_activa:
            funcionarios_scope = funcionarios_scope.filter(delegacion=del_activa)
        else:
            funcionarios_scope = funcionarios_scope.none()
    elif delegacion_seleccionada:
        funcionarios_scope = funcionarios_scope.filter(delegacion=delegacion_seleccionada)

    uids_con_atencion = {it["usuario_responsable_id"] for it in items_base if it["usuario_responsable_id"]}
    resumen_colaboradores = []
    procesados_uids = set()

    def _stats_usuario(uid):
        u_items = [it for it in items_base if it["usuario_responsable_id"] == uid]
        u_total = len(u_items)
        u_ing = sum(1 for it in u_items if it["estado_grupo"] == "ingresado")
        u_pend = sum(1 for it in u_items if it["estado_grupo"] == "pendiente")
        u_proc = sum(1 for it in u_items if it["estado_grupo"] == "proceso")
        u_venc = sum(1 for it in u_items if it["estado_grupo"] == "vencida")
        u_real = sum(1 for it in u_items if it["estado_grupo"] == "realizado")
        u_pct = round((u_real / u_total * 100), 1) if u_total > 0 else 0.0
        return u_total, u_ing, u_pend, u_proc, u_venc, u_real, u_pct

    for f in funcionarios_scope:
        u = f.user
        procesados_uids.add(u.id)
        u_total, u_ing, u_pend, u_proc, u_venc, u_real, u_pct = _stats_usuario(u.id)
        resumen_colaboradores.append(
            {
                "user_id": u.id,
                "funcionario_id": f.id,
                "nombre": f.get_nombre_corto(),
                "username": u.username,
                "cargo": f.get_rol_nombre("Funcionario Municipal"),
                "delegacion_nombre": f.delegacion.nombre if f.delegacion else "",
                "total": u_total,
                "ingresados": u_ing,
                "pendientes": u_pend,
                "en_proceso": u_proc,
                "vencidas": u_venc,
                "realizados": u_real,
                "pct_realizado": u_pct,
            }
        )

    for uid in uids_con_atencion - procesados_uids:
        u = User.objects.filter(id=uid).first()
        if not u:
            continue
        f_extra = (
            Funcionario.objects.filter(user=u)
            .select_related("delegacion")
            .prefetch_related("funcionariorol_set__rol")
            .first()
        )
        u_total, u_ing, u_pend, u_proc, u_venc, u_real, u_pct = _stats_usuario(u.id)
        resumen_colaboradores.append(
            {
                "user_id": u.id,
                "funcionario_id": f_extra.id if f_extra else None,
                "nombre": f_extra.get_nombre_corto() if f_extra else obtener_nombre_corto(u),
                "username": u.username,
                "cargo": f_extra.get_rol_nombre("Encargado de Gestión") if f_extra else "Encargado de Gestión",
                "delegacion_nombre": (f_extra.delegacion.nombre if f_extra and f_extra.delegacion else "Global"),
                "total": u_total,
                "ingresados": u_ing,
                "pendientes": u_pend,
                "en_proceso": u_proc,
                "vencidas": u_venc,
                "realizados": u_real,
                "pct_realizado": u_pct,
            }
        )
    resumen_colaboradores.sort(key=lambda x: (-x["total"], x["nombre"].lower()))

    # Catálogos para formularios (crear/editar) y filtros
    delegacion_objetivo = del_activa or delegacion_seleccionada
    puede_crear_compromiso_sector = bool(delegacion_objetivo) and ctx["permisos"].get("puede_ingresar_atencion", True)

    delegacion_ids_cat = set()
    if delegacion_objetivo:
        delegacion_ids_cat.add(delegacion_objetivo.id)
    for it in items_filtrados:
        if it["delegacion_id"]:
            delegacion_ids_cat.add(it["delegacion_id"])

    sectores_qs = (
        Sector.objects.filter(delegacion_id__in=delegacion_ids_cat, estado="Activo")
        .select_related("delegacion")
        .order_by("nombre")
        if delegacion_ids_cat
        else Sector.objects.none()
    )
    encargados_qs = (
        _funcionarios_municipales_qs(
            Funcionario.objects.filter(
                delegacion_id__in=delegacion_ids_cat,
                estado__iexact="Activo",
                user__is_active=True,
            )
        )
        .select_related("user", "delegacion")
        .prefetch_related("funcionariorol_set__rol")
        .order_by("user__first_name", "user__username")
        if delegacion_ids_cat
        else Funcionario.objects.none()
    )

    periodos_cat = [
        {
            "id": p.id,
            "nombre": str(p),
            "estado": p.estado,
            "fecha_inicio": p.fecha_inicio.isoformat() if p.fecha_inicio else "",
            "fecha_termino": p.fecha_termino.isoformat() if p.fecha_termino else "",
        }
        for p in Periodo.objects.order_by("-fecha_inicio")
    ]

    return JsonResponse(
        {
            "ok": True,
            "kpis": {
                "total": tubo_total_count,
                "ingresados": ingresados_count,
                "proceso": proceso_count,
                "pendientes": pendientes_count,
                "vencidas": vencidas_count,
                "realizados": realizados_count,
                "canceladas": canceladas_count,
                "pct_realizado": pct_realizado,
                "pct_pendientes": pct_pendientes,
                "alerta_pendientes_10": pct_pendientes > 10.0,
            },
            "filtros": {
                "periodo": filtro_periodo,
                "periodo_actual_id": periodo_actual_id,
                "delegacion_id": delegacion_seleccionada.id if delegacion_seleccionada else None,
                "es_admin": es_admin,
                "puede_crear_compromiso_sector": puede_crear_compromiso_sector,
            },
            "items": serialized_items,
            "colaboradores": resumen_colaboradores,
            "catalogos": {
                "periodos": periodos_cat,
                "delegaciones": [_serialize_delegacion(d) for d in todas_delegaciones] if es_admin else (
                    [_serialize_delegacion(del_activa)] if del_activa else []
                ),
                "sectores": [
                    {"id": s.id, "nombre": s.nombre, "delegacion_id": s.delegacion_id}
                    for s in sectores_qs
                ],
                "encargados": [
                    {
                        "id": f.user_id,
                        "funcionario_id": f.id,
                        "nombre": f.get_nombre_corto(),
                        "username": f.user.username,
                        "rol": f.get_rol_nombre("Funcionario Municipal"),
                        "delegacion_id": f.delegacion_id,
                    }
                    for f in encargados_qs
                ],
                "areas_apoyo": [
                    {"id": a.id, "nombre": a.nombre}
                    for a in AreaApoyo.objects.filter(estado="Activo").order_by("nombre")
                ],
                "items_medicion": [
                    {"id": im.id, "codigo": im.get_codigo(), "nombre": im.nombre_item}
                    for im in _items_atencion_qs()
                ],
                "estados_manuales": list(ESTADOS_ATENCION_MANUALES),
            },
        }
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_tubo_crear_sector(request):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)

    ctx = request.mobile_ctx
    if not ctx["permisos"].get("puede_ingresar_atencion", True):
        return _json_error("Acceso denegado: Tu perfil no tiene permisos para crear compromisos.", status=403)

    data = _parse_json_body(request)
    del_activa = ctx["delegacion_activa"]
    if not del_activa and ctx["permisos"]["es_admin"]:
        del_id_raw = str(data.get("delegacion_id") or "").strip()
        if del_id_raw.isdigit():
            del_activa = Delegacion.objects.filter(id=int(del_id_raw), estado="Activa").first()
    if not del_activa:
        return _json_error(
            "Debes seleccionar una delegación activa antes de registrar un compromiso sectorial.",
            status=400,
        )

    sector_id = str(data.get("sector_id") or "").strip()
    descripcion = str(data.get("descripcion") or "").strip()
    fecha_str = str(data.get("fecha_compromiso") or "").strip()
    area_apoyo = str(data.get("area_apoyo") or "").strip()
    avance_obs = str(data.get("avance_observaciones") or "").strip()
    origen = str(data.get("origen") or "INT").strip().upper()
    responsable_id = str(data.get("responsable_id") or "").strip()
    item_sec_id = str(data.get("item_id") or "").strip()

    item_sec_obj = _items_atencion_qs().filter(id=int(item_sec_id)).first() if item_sec_id.isdigit() else None

    sector_obj = None
    if sector_id:
        if not sector_id.isdigit():
            return _json_error("El sector territorial indicado no es válido.", status=400)
        sector_obj = Sector.objects.filter(
            id=int(sector_id), estado="Activo", delegacion=del_activa
        ).first()
        if not sector_obj:
            return _json_error("El sector seleccionado no pertenece a la delegación activa.", status=400)

    if not descripcion:
        return _json_error("La descripción del compromiso sectorial es obligatoria.", status=400)
    for val, max_len, lbl in [
        (descripcion, 1000, "Descripción del compromiso"),
        (area_apoyo, 100, "Área de apoyo"),
        (avance_obs, 1000, "Avance u observaciones"),
    ]:
        ok_len, err_len = validar_largo(val, max_len, lbl)
        if not ok_len:
            return _json_error(err_len, status=400)

    if not fecha_str:
        return _json_error("Debes indicar una fecha de compromiso.", status=400)
    try:
        fecha_comp = datetime.date.fromisoformat(fecha_str)
    except ValueError:
        return _json_error("La fecha de compromiso debe tener formato YYYY-MM-DD.", status=400)
    if fecha_comp < timezone.localdate():
        return _json_error("La fecha de compromiso no puede ser anterior al día de hoy.", status=400)

    func_resp = None
    if responsable_id and responsable_id.isdigit():
        func_resp = Funcionario.objects.filter(
            Q(user_id=int(responsable_id)) | Q(id=int(responsable_id)),
            delegacion=del_activa,
            estado="Activo",
        ).first()
    if not func_resp:
        func_resp = (
            Funcionario.objects.filter(user=request.user, delegacion=del_activa, estado="Activo").first()
            or Funcionario.objects.filter(delegacion=del_activa, estado="Activo").first()
            or Funcionario.objects.filter(user=request.user, estado="Activo").first()
        )
    if not func_resp:
        return _json_error("No hay un funcionario responsable activo disponible.", status=400)

    territorio_val = sector_obj.nombre if sector_obj else del_activa.nombre
    solicitante_val = del_activa.nombre[:150]

    comp = CompromisoAgenda.objects.create(
        delegacion=del_activa,
        item=item_sec_obj,
        sector=sector_obj,
        organizacion=None,
        origen=origen if origen in ("INT", "EXT") else "INT",
        solicitante=solicitante_val,
        territorio=territorio_val[:100],
        responsable=func_resp,
        creado_por=request.user,
        area_apoyo=area_apoyo[:100],
        fecha_comprometida=fecha_comp,
        estado="Pendiente",
        observacion=descripcion,
        avance_observaciones=avance_obs,
    )
    get_or_create_actividad_para_compromiso(comp)

    del_id_ws = comp.delegacion_id if comp.delegacion_id else "global"
    transaction.on_commit(lambda: publish_module_changed("atenciones", del_id_ws, "create", comp.id))
    transaction.on_commit(lambda: publish_module_changed("tubo", del_id_ws, "create", comp.id))

    comp = _obtener_objeto_tubo("sector", comp.id)
    item_norm = _adjuntar_roles_tubo_items([_construir_item_tubo("sector", comp)])[0]
    return JsonResponse(
        {
            "ok": True,
            "message": f"Compromiso {comp.get_codigo_tubo()} creado exitosamente.",
            "item": _serialize_tubo_item(request, item_norm, ctx),
        },
        status=201,
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_tubo_cambiar_estado(request, tipo, obj_id):
    if request.method not in {"POST", "PATCH"}:
        return _json_error("Método no permitido.", status=405)
    if tipo not in {"atencion", "sector"}:
        return _json_error("Tipo de registro inválido.", status=400)

    ctx = request.mobile_ctx
    if not ctx["permisos"].get("puede_cambiar_estado_atencion", True):
        return _json_error("Acceso denegado: Tu perfil no tiene permisos para modificar estados.", status=403)

    obj = _obtener_objeto_tubo(tipo, obj_id)
    if not ctx["permisos"]["es_admin"]:
        del_activa = ctx["delegacion_activa"]
        if not del_activa or obj.delegacion_id != del_activa.id:
            return _json_error("Acceso denegado: No puedes modificar requerimientos de otra delegación.", status=403)

    data = _parse_json_body(request)
    estado_validado, err_estado = _validar_estado_manual_objeto(
        obj.estado, str(data.get("nuevo_estado") or "")
    )
    if err_estado:
        return _json_error(err_estado, status=400)

    nuevo_avance = str(data.get("avance_observaciones") or "").strip()
    nueva_area = str(data.get("area_apoyo") or "").strip()
    nueva_fecha_comp = str(data.get("fecha_compromiso") or "").strip()

    if estado_validado:
        obj.estado = estado_validado
    if nueva_area:
        obj.area_apoyo = nueva_area[:100]
    if nueva_fecha_comp:
        try:
            fecha_parsed = datetime.date.fromisoformat(nueva_fecha_comp)
            if tipo == "atencion":
                obj.fecha_compromiso = fecha_parsed
            else:
                obj.fecha_comprometida = fecha_parsed
                obj.periodo = buscar_periodo_exacto_para_fecha(fecha_parsed)
        except ValueError:
            return _json_error("Formato de fecha inválido (usa YYYY-MM-DD).", status=400)
    if nuevo_avance:
        prefijo = f"{obj.avance_observaciones}\n" if obj.avance_observaciones else ""
        obj.avance_observaciones = f"{prefijo}[{timezone.now().strftime('%d/%m/%Y')}] {nuevo_avance}"[:1000]

    if tipo == "sector" and "item_id" in data:
        item_sec_id = str(data.get("item_id") or "").strip()
        if item_sec_id.isdigit():
            item_sec_obj = _items_atencion_qs().filter(id=int(item_sec_id)).first()
            if item_sec_obj:
                obj.item = item_sec_obj
        elif item_sec_id == "":
            obj.item = None

    obj.save()
    if tipo == "atencion" and obj.actividad_id:
        Actividad.objects.filter(id=obj.actividad_id).update(va_a_tubo=obj.va_a_tubo, updated_at=timezone.now())
    elif tipo == "sector" and obj.actividad_origen_id and "item_id" in data and obj.item_id:
        Actividad.objects.filter(id=obj.actividad_origen_id).update(item=obj.item, updated_at=timezone.now())

    del_id_ws = obj.delegacion_id if obj.delegacion_id else "global"
    transaction.on_commit(lambda: publish_module_changed("atenciones", del_id_ws, "update", obj.id))
    transaction.on_commit(lambda: publish_module_changed("tubo", del_id_ws, "update", obj.id))

    obj = _obtener_objeto_tubo(tipo, obj.id)
    item_norm = _adjuntar_roles_tubo_items([_construir_item_tubo(tipo, obj)])[0]
    return JsonResponse(
        {
            "ok": True,
            "message": f"Requerimiento {item_norm['codigo_tubo']} actualizado exitosamente.",
            "item": _serialize_tubo_item(request, item_norm, ctx),
        }
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_tubo_editar_sector(request, compromiso_id):
    if request.method not in {"POST", "PUT", "PATCH"}:
        return _json_error("Método no permitido.", status=405)

    ctx = request.mobile_ctx
    if not ctx["permisos"].get("puede_cambiar_estado_atencion", True):
        return _json_error("Acceso denegado: Tu perfil no tiene permisos para editar compromisos.", status=403)

    comp = _obtener_objeto_tubo("sector", compromiso_id)
    if not ctx["permisos"]["es_admin"]:
        del_activa = ctx["delegacion_activa"]
        if not del_activa or comp.delegacion_id != del_activa.id:
            return _json_error("Acceso denegado: No puedes modificar compromisos de otra delegación.", status=403)

    data = _parse_json_body(request)
    descripcion = str(data.get("descripcion") or "").strip()
    if not descripcion:
        return _json_error("La descripción del compromiso es obligatoria.", status=400)
    ok_len, err_len = validar_largo(descripcion, 1000, "Descripción")
    if not ok_len:
        return _json_error(err_len, status=400)

    comp.observacion = descripcion

    if "estado" in data and str(data.get("estado") or "").strip():
        estado_validado, err_estado = _validar_estado_manual_objeto(comp.estado, str(data.get("estado")))
        if err_estado:
            return _json_error(err_estado, status=400)
        if estado_validado:
            comp.estado = estado_validado

    if "area_apoyo" in data:
        comp.area_apoyo = str(data.get("area_apoyo") or "").strip()[:100]
    if "avance_observaciones" in data:
        comp.avance_observaciones = str(data.get("avance_observaciones") or "").strip()[:1000]
    if "origen" in data:
        orig_new = str(data.get("origen") or "").strip().upper()
        if orig_new in ("INT", "EXT"):
            comp.origen = orig_new
    if "sector_id" in data:
        sec_id_str = str(data.get("sector_id") or "").strip()
        if sec_id_str.isdigit():
            sec_new = Sector.objects.filter(
                id=int(sec_id_str), delegacion=comp.delegacion, estado="Activo"
            ).first()
            if sec_new:
                comp.sector = sec_new
                comp.territorio = sec_new.nombre
        elif sec_id_str == "":
            comp.sector = None
            comp.territorio = comp.delegacion.nombre if comp.delegacion else ""

    fecha_str = str(data.get("fecha_compromiso") or "").strip()
    if fecha_str:
        try:
            comp.fecha_comprometida = datetime.date.fromisoformat(fecha_str)
            comp.periodo = buscar_periodo_exacto_para_fecha(comp.fecha_comprometida)
        except ValueError:
            return _json_error("Fecha inválida (usa YYYY-MM-DD).", status=400)

    responsable_id = str(data.get("responsable_id") or "").strip()
    if responsable_id and responsable_id.isdigit():
        func_nuevo = Funcionario.objects.filter(
            Q(user_id=int(responsable_id)) | Q(id=int(responsable_id)),
            delegacion=comp.delegacion,
            estado="Activo",
        ).first()
        if func_nuevo:
            comp.responsable = func_nuevo

    if "item_id" in data:
        item_sec_id = str(data.get("item_id") or "").strip()
        if item_sec_id.isdigit():
            item_sec_obj = _items_atencion_qs().filter(id=int(item_sec_id)).first()
            if item_sec_obj:
                comp.item = item_sec_obj
        elif item_sec_id == "":
            comp.item = None

    comp.save()
    if comp.actividad_origen_id and "item_id" in data and comp.item_id:
        Actividad.objects.filter(id=comp.actividad_origen_id).update(item=comp.item, updated_at=timezone.now())

    del_id_ws = comp.delegacion_id if comp.delegacion_id else "global"
    transaction.on_commit(lambda: publish_module_changed("atenciones", del_id_ws, "update", comp.id))
    transaction.on_commit(lambda: publish_module_changed("tubo", del_id_ws, "update", comp.id))

    comp = _obtener_objeto_tubo("sector", comp.id)
    item_norm = _adjuntar_roles_tubo_items([_construir_item_tubo("sector", comp)])[0]
    return JsonResponse(
        {
            "ok": True,
            "message": f"Compromiso {comp.get_codigo_tubo()} actualizado exitosamente.",
            "item": _serialize_tubo_item(request, item_norm, ctx),
        }
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_tubo_eliminar_sector(request, compromiso_id):
    if request.method not in {"POST", "DELETE"}:
        return _json_error("Método no permitido.", status=405)

    ctx = request.mobile_ctx
    if not ctx["permisos"].get("puede_eliminar", False):
        return _json_error("Acceso denegado: Tu perfil no tiene autorización para eliminar compromisos.", status=403)

    comp = get_object_or_404(CompromisoAgenda, id=compromiso_id)
    if not ctx["permisos"]["es_admin"]:
        del_activa = ctx["delegacion_activa"]
        if not del_activa or comp.delegacion_id != del_activa.id:
            return _json_error("Acceso denegado: No puedes eliminar compromisos de otra delegación.", status=403)

    codigo = comp.get_codigo_tubo()
    del_id_ws = comp.delegacion_id if comp.delegacion_id else "global"
    comp.delete()
    transaction.on_commit(lambda: publish_module_changed("atenciones", del_id_ws, "delete", compromiso_id))
    transaction.on_commit(lambda: publish_module_changed("tubo", del_id_ws, "delete", compromiso_id))
    return JsonResponse({"ok": True, "message": f"Compromiso {codigo} archivado del Tubo de Compromiso."})


@csrf_exempt
@mobile_api_auth()
def api_mobile_tubo_subir_evidencia(request, tipo, obj_id):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST multipart.", status=405)
    if tipo not in {"atencion", "sector"}:
        return _json_error("Tipo de registro inválido.", status=400)

    ctx = request.mobile_ctx
    if not ctx["permisos"].get("puede_ingresar_atencion", True):
        return _json_error("No tienes autorización para adjuntar evidencias.", status=403)

    obj = _obtener_objeto_tubo(tipo, obj_id)
    es_admin = ctx["permisos"]["es_admin"] or ctx["permisos"].get("es_coordinador", False)
    if not es_admin:
        del_activa = ctx["delegacion_activa"]
        if not del_activa or obj.delegacion_id != del_activa.id:
            return _json_error("No puedes adjuntar evidencias a registros de otra delegación.", status=403)

    actividad_getter = (
        get_or_create_actividad_para_atencion if tipo == "atencion" else get_or_create_actividad_para_compromiso
    )
    saver_fn = _guardar_evidencias_atencion if tipo == "atencion" else _guardar_evidencias_compromiso

    actividad = actividad_getter(obj)
    if not actividad:
        return _json_error("No se pudo asociar la actividad a este registro.", status=400)
    if actividad.estado_validacion() == "Aprobado":
        return _json_error("La evidencia ya fue aprobada y no se puede modificar.", status=400)

    momento = (request.POST.get("momento") or "").strip().lower()
    imagenes = request.FILES.getlist("imagenes")
    archivos = request.FILES.getlist("archivos")
    if not imagenes and not archivos and "archivo" in request.FILES:
        archivos = request.FILES.getlist("archivo")
    if not imagenes and not archivos and "imagen" in request.FILES:
        imagenes = request.FILES.getlist("imagen")

    if momento not in {"antes", "despues"}:
        return _json_error("Selecciona si la evidencia corresponde a 'antes' o 'despues'.", status=400)
    if not imagenes and not archivos:
        return _json_error("Selecciona al menos una imagen o archivo para adjuntar.", status=400)

    ok_ev, archivos_guardados, err_ev = saver_fn(obj, momento, imagenes, archivos)
    if not ok_ev:
        return _json_error(err_ev or "Error al guardar los archivos adjuntos.", status=400)

    del_id_ws = obj.delegacion_id if obj.delegacion_id else "global"
    transaction.on_commit(lambda: publish_module_changed("atenciones", del_id_ws, "update", obj.id))
    transaction.on_commit(lambda: publish_module_changed("tubo", del_id_ws, "update", obj.id))

    obj = _obtener_objeto_tubo(tipo, obj.id)
    item_norm = _adjuntar_roles_tubo_items([_construir_item_tubo(tipo, obj)])[0]
    return JsonResponse(
        {
            "ok": True,
            "message": f"Evidencia adjuntada exitosamente ({archivos_guardados} archivo(s), {momento}). Quedó pendiente de revisión.",
            "item": _serialize_tubo_item(request, item_norm, ctx),
        }
    )


@csrf_exempt
@mobile_api_auth()
def api_mobile_tubo_validar_evidencia(request, tipo, obj_id):
    if request.method != "POST":
        return _json_error("Método no permitido. Usa POST.", status=405)
    if tipo not in {"atencion", "sector"}:
        return _json_error("Tipo de registro inválido.", status=400)

    ctx = request.mobile_ctx
    permisos = ctx["permisos"]
    if not (permisos["es_admin"] or permisos["es_coordinador"] or permisos["es_delegado"]):
        return _json_error("Acceso denegado: No tienes autorización para aprobar o rechazar evidencias.", status=403)

    obj = _obtener_objeto_tubo(tipo, obj_id)
    es_admin = permisos["es_admin"] or permisos.get("es_coordinador", False)
    del_activa = ctx["delegacion_activa"]
    if not es_admin and del_activa and obj.delegacion_id != del_activa.id:
        return _json_error("Acceso denegado: No puedes validar evidencias de otra delegación.", status=403)

    funcionario_actual = ctx.get("funcionario_actual")
    if not funcionario_actual:
        return _json_error("No se encontró un perfil de funcionario para registrar la validación.", status=400)

    actividad_getter = (
        get_or_create_actividad_para_atencion if tipo == "atencion" else get_or_create_actividad_para_compromiso
    )
    actividad = actividad_getter(obj)
    if not actividad:
        return _json_error("No fue posible acceder a la actividad asociada a este registro.", status=400)

    data = _parse_json_body(request)
    resultado = str(data.get("resultado") or data.get("resultado_evidencia") or "").strip()
    codigo_ref = obj.codigo_atencion if tipo == "atencion" else obj.get_codigo_tubo()
    razon = str(data.get("motivo_rechazo") or data.get("observaciones") or "").strip()

    if resultado not in {"Aprobado", "Rechazado"}:
        return _json_error("El resultado debe ser 'Aprobado' o 'Rechazado'.", status=400)

    evidence_files = actividad.evidencias.filter(Q(imagen__gt="") | Q(archivo__gt=""))
    has_before = evidence_files.filter(momento="antes").exists()
    has_after = evidence_files.filter(momento="despues").exists()
    if not has_before or not has_after:
        return _json_error(
            "Para aprobar o rechazar, se debe contar obligatoriamente con una evidencia de ANTES y otra de DESPUÉS del trabajo.",
            status=400,
        )

    if resultado == "Rechazado" and not razon:
        return _json_error(
            "Debes indicar la razón o motivo del rechazo de la evidencia para registrar la auditoría.",
            status=400,
        )

    observaciones = razon or f"Validación de evidencia para {codigo_ref}"

    val, _ = ValidacionEvidencia.objects.get_or_create(
        actividad=actividad,
        defaults={
            "verificador": funcionario_actual,
            "resultado": resultado,
            "observaciones": observaciones,
        },
    )
    val.resultado = resultado
    val.verificador = funcionario_actual
    val.observaciones = observaciones
    val.save()

    AuditoriaValidacionEvidencia.objects.create(
        actividad=actividad,
        verificador=funcionario_actual,
        resultado=resultado,
        razon=observaciones,
    )

    if resultado == "Aprobado" and obj.estado in ["Registrada", "Pendiente", "En proceso", "Vencida"]:
        obj.estado = "Resuelta"
        obj.save(update_fields=["estado"])

    del_id_ws = obj.delegacion_id if obj.delegacion_id else "global"
    publish_module_changed("atenciones", del_id_ws, "update", obj.id)
    publish_module_changed("tubo", del_id_ws, "update", obj.id)

    obj = _obtener_objeto_tubo(tipo, obj.id)
    item_norm = _adjuntar_roles_tubo_items([_construir_item_tubo(tipo, obj)])[0]
    return JsonResponse(
        {
            "ok": True,
            "message": f"Evidencia {actividad.codigo_evidencia_unico} ({codigo_ref}) validada como '{resultado}'.",
            "item": _serialize_tubo_item(request, item_norm, ctx),
        }
    )


# =====================================================================
# 3. MÓDULO REPORTES Y DESEMPEÑO
# =====================================================================


def _serialize_planilla(planilla):
    if not planilla:
        return None
    func = planilla.get("funcionario")
    periodo = planilla.get("periodo")
    return {
        "funcionario_id": func.id if func else None,
        "periodo_id": periodo.id if periodo else None,
        "periodo_nombre": str(periodo) if periodo else "",
        "codigo_func": planilla["codigo_func"],
        "nombre_func": planilla["nombre_func"],
        "cargo_func": planilla["cargo_func"],
        "umbral_minimo": planilla["umbral_minimo"],
        "filas_base": planilla["filas_base"],
        "subtotal": planilla["subtotal"],
        "felicitaciones": planilla["felicitaciones"],
        "reclamos": planilla["reclamos"],
        "total_final": planilla["total_final"],
        "total_final_display": planilla["total_final_display"],
        "cumple_minimo": bool(planilla["cumple_minimo"]),
        "ajuste_total_pct": float(planilla["ajuste_total_pct"]),
        "ajuste_total_display": planilla["ajuste_total_display"],
        "tiene_ajuste": bool(planilla["tiene_ajuste"]),
    }


@csrf_exempt
@mobile_api_auth()
def api_mobile_reportes(request):
    if request.method != "GET":
        return _json_error("Método no permitido. Usa GET.", status=405)

    ctx = request.mobile_ctx
    permisos = ctx["permisos"]
    if not permisos.get("ver_reportes", False):
        return _json_error("Acceso denegado: Se requiere perfil interno para acceder a reportes.", status=403)

    es_coordinador = permisos["es_coordinador"]
    es_delegado = permisos["es_delegado"]
    sincronizar_periodos_por_fechas()
    actualizar_atenciones_y_tubo_vencidos()

    solo_propio = not es_coordinador and not es_delegado
    puede_ver_varios = not solo_propio
    del_activa = ctx["delegacion_activa"]

    todas_delegaciones = Delegacion.objects.filter(estado="Activa").order_by("id")
    funcionario_actual = (
        Funcionario.objects.select_related("user", "delegacion")
        .filter(user=request.user)
        .first()
    )
    items_fijos_con_obj = ensure_fixed_items()

    delegacion_seleccionada = None
    if es_coordinador:
        del_param = request.GET.get("delegacion", "").strip()
        if del_param and del_param.isdigit():
            delegacion_seleccionada = Delegacion.objects.filter(id=int(del_param), estado="Activa").first()
        elif del_param == "todas":
            delegacion_seleccionada = None
        else:
            delegacion_seleccionada = del_activa
    else:
        delegacion_seleccionada = del_activa

    base_funcs_qs = _funcionarios_municipales_qs(
        Funcionario.objects.select_related("user", "delegacion")
        .prefetch_related("funcionariorol_set__rol")
        .filter(estado="Activo")
    )
    if solo_propio:
        funcionarios_planilla_qs = base_funcs_qs.filter(id=funcionario_actual.id) if funcionario_actual else Funcionario.objects.none()
    elif es_coordinador:
        funcionarios_planilla_qs = base_funcs_qs
        if delegacion_seleccionada:
            q_del = Q(delegacion=delegacion_seleccionada)
            if funcionario_actual:
                q_del |= Q(id=funcionario_actual.id)
            funcionarios_planilla_qs = funcionarios_planilla_qs.filter(q_del)
    else:
        if del_activa and funcionario_actual:
            funcionarios_planilla_qs = base_funcs_qs.filter(Q(delegacion=del_activa) | Q(id=funcionario_actual.id))
        elif del_activa:
            funcionarios_planilla_qs = base_funcs_qs.filter(delegacion=del_activa)
        elif funcionario_actual:
            funcionarios_planilla_qs = base_funcs_qs.filter(id=funcionario_actual.id)
        else:
            funcionarios_planilla_qs = Funcionario.objects.none()

    funcionarios_planilla = list(funcionarios_planilla_qs.order_by("user__first_name", "user__username"))
    periodos_planilla = list(Periodo.objects.order_by("-fecha_inicio"))
    periodo_activo_ctx = ctx.get("periodo_activo_global") or buscar_periodo_para_fecha()

    func_param = request.GET.get("func_id", "").strip()
    periodo_param = request.GET.get("periodo_id", "").strip()

    funcionario_planilla = None
    if func_param.isdigit():
        fid = int(func_param)
        funcionario_planilla = next((f for f in funcionarios_planilla if f.id == fid), None)
    if not funcionario_planilla:
        if funcionario_actual and any(f.id == funcionario_actual.id for f in funcionarios_planilla):
            funcionario_planilla = funcionario_actual
        elif funcionarios_planilla:
            funcionario_planilla = funcionarios_planilla[0]

    periodo_planilla = None
    if periodo_param.isdigit():
        pid = int(periodo_param)
        periodo_planilla = next((p for p in periodos_planilla if p.id == pid), None)
    if not periodo_planilla:
        periodo_planilla = periodo_activo_ctx or (periodos_planilla[0] if periodos_planilla else None)

    planilla_actual = build_planilla_funcionario(funcionario_planilla, periodo_planilla, items_specs=items_fijos_con_obj)
    semaforo_equipo = (
        build_semaforo_equipo(funcionarios_planilla, periodo_planilla, items_specs=items_fijos_con_obj)
        if puede_ver_varios
        else None
    )

    esperado_dia = float(periodo_planilla.meta_esperada_al_dia()) if periodo_planilla else 100.0
    resumen_func_param = request.GET.get("resumen_func", "").strip() if puede_ver_varios else ""
    resumen_func = None
    if puede_ver_varios and resumen_func_param.isdigit():
        rfid = int(resumen_func_param)
        resumen_func = next((f for f in funcionarios_planilla if f.id == rfid), None)

    resumen_es_personal = bool(solo_propio or resumen_func is not None)
    func_tarjetas = funcionario_actual if solo_propio else resumen_func

    if resumen_es_personal and func_tarjetas:
        planilla_tarjetas = (
            planilla_actual
            if (funcionario_planilla and funcionario_planilla.id == func_tarjetas.id)
            else build_planilla_funcionario(func_tarjetas, periodo_planilla, items_specs=items_fijos_con_obj)
        )
        objetivo_tarjetas = esperado_dia
        if semaforo_equipo and semaforo_equipo.get("filas"):
            fila_tar = next(
                (r for r in semaforo_equipo["filas"] if r.get("funcionario_id") == func_tarjetas.id),
                None,
            )
            if fila_tar is not None:
                objetivo_tarjetas = float(fila_tar.get("objetivo_hoy", esperado_dia))
        else:
            sem_solo = build_semaforo_equipo([func_tarjetas], periodo_planilla, items_specs=items_fijos_con_obj)
            if sem_solo.get("filas"):
                objetivo_tarjetas = float(sem_solo["filas"][0].get("objetivo_hoy", esperado_dia))
        verdes, ambares, rojos = contar_semaforo_items_funcionario(planilla_tarjetas, objetivo_tarjetas)
    elif semaforo_equipo is not None:
        semaforos_list = [r["semaforo"] for r in semaforo_equipo["filas"]]
        verdes = semaforos_list.count("VERDE")
        ambares = semaforos_list.count("AMBAR")
        rojos = semaforos_list.count("ROJO")
    else:
        verdes = ambares = rojos = 0

    # Validaciones de evidencias
    val_qs = ValidacionEvidencia.objects.select_related("actividad__funcionario__delegacion")
    if func_tarjetas:
        val_qs = val_qs.filter(actividad__funcionario=func_tarjetas)
    elif solo_propio:
        val_qs = val_qs.none()
    elif not es_coordinador:
        val_qs = val_qs.filter(actividad__funcionario__delegacion=del_activa) if del_activa else val_qs.none()
    elif delegacion_seleccionada:
        val_qs = val_qs.filter(actividad__funcionario__delegacion=delegacion_seleccionada)

    total_val = val_qs.count()
    aprobadas = val_qs.filter(resultado__iexact="Aprobado").count()
    rechazadas = val_qs.filter(resultado__iexact="Rechazado").count()
    pct_aprobadas = round((aprobadas / total_val) * 100, 1) if total_val > 0 else 100.0
    pct_pendientes = round(100 - pct_aprobadas, 1) if total_val > 0 else 0.0

    # Atenciones
    atenciones_qs = AtencionCiudadana.objects.select_related("delegacion")
    if func_tarjetas:
        atenciones_qs = atenciones_qs.filter(
            Q(usuario_responsable=func_tarjetas.user) | Q(creado_por=func_tarjetas.user)
        )
        if not solo_propio and delegacion_seleccionada:
            atenciones_qs = atenciones_qs.filter(delegacion=delegacion_seleccionada)
    elif solo_propio:
        atenciones_qs = atenciones_qs.filter(Q(usuario_responsable=request.user) | Q(creado_por=request.user))
    elif not es_coordinador:
        atenciones_qs = atenciones_qs.filter(delegacion=del_activa) if del_activa else atenciones_qs.none()
    elif delegacion_seleccionada:
        atenciones_qs = atenciones_qs.filter(delegacion=delegacion_seleccionada)

    total_atenciones = atenciones_qs.count()
    atenciones_resueltas = atenciones_qs.filter(estado__iexact="Resuelta").count()
    atenciones_proceso = atenciones_qs.filter(estado__iexact="En proceso").count()
    pct_resueltas = round((atenciones_resueltas / total_atenciones) * 100, 1) if total_atenciones > 0 else 0.0

    # Puntaje general promediado
    metas_equipo_qs = ConfiguracionMeta.objects.select_related(
        "periodo", "item", "funcionario", "funcionario__delegacion", "funcionario__user"
    ).order_by("id")
    if es_coordinador:
        if delegacion_seleccionada:
            metas_equipo_qs = metas_equipo_qs.filter(funcionario__delegacion=delegacion_seleccionada)
    elif del_activa:
        metas_equipo_qs = metas_equipo_qs.filter(funcionario__delegacion=del_activa)

    funcs_metricas_rep = (
        list(funcionarios_planilla)
        if semaforo_equipo is not None
        else ([funcionario_actual] if funcionario_actual else [])
    )
    resumen_sem_rep = _calcular_metricas_semaforo_equipo(
        funcs_metricas_rep,
        periodo_planilla,
        metas_equipo_qs,
        items_specs=items_fijos_con_obj,
        fallback_metas_list=list(metas_equipo_qs),
    )

    # Ajustes de desempeño
    ajustes_qs = AjusteDesempenio.objects.select_related(
        "funcionario__user", "funcionario__delegacion", "periodo", "autorizador__user"
    ).order_by("-created_at")
    if solo_propio:
        ajustes_qs = ajustes_qs.filter(funcionario=funcionario_actual) if funcionario_actual else ajustes_qs.none()
    elif not es_coordinador:
        if del_activa and funcionario_actual:
            ajustes_qs = ajustes_qs.filter(Q(funcionario__delegacion=del_activa) | Q(funcionario=funcionario_actual))
        elif del_activa:
            ajustes_qs = ajustes_qs.filter(funcionario__delegacion=del_activa)
        elif funcionario_actual:
            ajustes_qs = ajustes_qs.filter(funcionario=funcionario_actual)
        else:
            ajustes_qs = ajustes_qs.none()
    elif delegacion_seleccionada:
        ajustes_qs = ajustes_qs.filter(funcionario__delegacion=delegacion_seleccionada)
    if periodo_planilla:
        ajustes_qs = ajustes_qs.filter(periodo=periodo_planilla)

    semaforo_serialized = None
    if semaforo_equipo is not None:
        semaforo_serialized = {
            "periodo_nombre": str(semaforo_equipo["periodo"]) if semaforo_equipo.get("periodo") else "",
            "filas": semaforo_equipo["filas"],
            "promedio": semaforo_equipo["promedio"],
        }

    return JsonResponse(
        {
            "ok": True,
            "kpis": {
                "verdes": verdes,
                "ambares": ambares,
                "rojos": rojos,
                "pct_equipo_global": float(resumen_sem_rep.get("pct_equipo_global", 0.0)),
                "esperado_al_dia": round(esperado_dia, 1),
                "total_val": total_val,
                "aprobadas_val": aprobadas,
                "rechazadas_val": rechazadas,
                "pct_aprobadas": pct_aprobadas,
                "pct_pendientes": pct_pendientes,
                "total_atenciones": total_atenciones,
                "atenciones_resueltas": atenciones_resueltas,
                "atenciones_proceso": atenciones_proceso,
                "pct_resueltas": pct_resueltas,
                "resumen_es_personal": resumen_es_personal,
            },
            "planilla": _serialize_planilla(planilla_actual),
            "semaforo_equipo": semaforo_serialized,
            "ajustes": [
                {
                    "id": aj.id,
                    "funcionario_nombre": aj.funcionario.get_nombre_corto(),
                    "delegacion_nombre": aj.funcionario.delegacion.nombre if aj.funcionario.delegacion else "Global",
                    "periodo_nombre": str(aj.periodo),
                    "concepto": aj.concepto,
                    "dias": float(aj.dias) if aj.dias is not None else None,
                    "valor_porcentaje": float(aj.valor_porcentaje),
                    "motivo": aj.motivo or "",
                    "autorizador_nombre": aj.autorizador.get_nombre_corto() if aj.autorizador_id else "",
                    "fecha": aj.created_at.strftime("%d/%m/%Y") if aj.created_at else "",
                }
                for aj in ajustes_qs[:50]
            ],
            "filtros": {
                "periodo_id": periodo_planilla.id if periodo_planilla else None,
                "delegacion_id": delegacion_seleccionada.id if delegacion_seleccionada else None,
                "func_id": funcionario_planilla.id if funcionario_planilla else None,
                "puede_ver_varios": puede_ver_varios,
                "puede_gestionar_metas": es_coordinador,
                "solo_propio": solo_propio,
            },
            "catalogos": {
                "periodos": [
                    {
                        "id": p.id,
                        "nombre": str(p),
                        "estado": p.estado,
                        "fecha_inicio": p.fecha_inicio.isoformat() if p.fecha_inicio else "",
                        "fecha_termino": p.fecha_termino.isoformat() if p.fecha_termino else "",
                    }
                    for p in periodos_planilla
                ],
                "delegaciones": (
                    [_serialize_delegacion(d) for d in todas_delegaciones]
                    if es_coordinador
                    else ([_serialize_delegacion(del_activa)] if del_activa else [])
                ),
                "funcionarios": [
                    {
                        "id": f.id,
                        "user_id": f.user_id,
                        "nombre": f.get_nombre_corto(),
                        "rol": f.get_rol_nombre("Funcionario Municipal"),
                        "delegacion_nombre": f.delegacion.nombre if f.delegacion else "Global",
                    }
                    for f in funcionarios_planilla
                ],
            },
        }
    )


@login_required
def api_web_sync_version(request):
    """
    Endpoint liviano para que la web detecte cambios hechos desde la app móvil u otros workers
    (funciona incluso en Gunicorn WSGI / múltiples workers con InMemoryChannelLayer).
    """
    timestamps = [
        AtencionCiudadana.all_objects.aggregate(m=Max("updated_at"))["m"],
        CompromisoAgenda.all_objects.aggregate(m=Max("updated_at"))["m"],
        Evidencia.all_objects.aggregate(m=Max("updated_at"))["m"],
        ValidacionEvidencia.all_objects.aggregate(m=Max("updated_at"))["m"],
        AjusteDesempenio.all_objects.aggregate(m=Max("updated_at"))["m"],
        ConfiguracionMeta.all_objects.aggregate(m=Max("updated_at"))["m"],
        Funcionario.all_objects.filter(user=request.user).aggregate(m=Max("updated_at"))["m"],
    ]
    counts = [
        AtencionCiudadana.objects.count(),
        CompromisoAgenda.objects.count(),
        Evidencia.objects.count(),
        ValidacionEvidencia.objects.count(),
    ]
    raw_sig = "|".join(
        [ts.isoformat() if ts else "0" for ts in timestamps] + [str(c) for c in counts]
    )
    version = hashlib.md5(raw_sig.encode("utf-8")).hexdigest()[:16]
    resp = JsonResponse({"ok": True, "v": version})
    resp["Cache-Control"] = "no-store, no-cache, must-revalidate"
    return resp
