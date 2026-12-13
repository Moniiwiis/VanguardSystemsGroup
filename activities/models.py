import uuid
import datetime
from django.db import models
from django.db.models import Q
from django.utils import timezone
from django.core.exceptions import ValidationError
from core.models import BaseModel

class Actividad(BaseModel):
    """
    Registro de actividad del Tubo SGR.
    Criterios de registro:
      - da_puntaje: False si es coordinación/gestión interna, o si falta contacto_nombre/contacto_telefono,
                    o si el creador es delegado registrando su propia gestión.
      - es_gestion_delegado: True cuando el funcionario tiene rol Delegado y registra la actividad para sí mismo.
      - Cierre de semana: lunes de la semana siguiente (semana lunes-viernes).
      - Tope 120%: el puntaje se ajusta equitativamente hasta el 120% del objetivo.
    """
    # Categoría de la gestión territorial
    TIPO_GESTION_CHOICES = [
        ('accion', 'Acción realizada'),
        ('coordinacion', 'Coordinación interna'),
        ('felicitacion', 'Felicitación / Reconocimiento'),
        ('otro', 'Otra gestión'),
    ]

    codigo_evidencia_unico = models.CharField(max_length=50, unique=True, blank=True)
    fecha_actividad = models.DateField()
    descripcion_solicitud = models.TextField()
    accion_ejecutada = models.TextField()
    contacto_nombre = models.CharField(max_length=100, null=True, blank=True)
    contacto_telefono = models.CharField(max_length=20, null=True, blank=True)
    funcionario = models.ForeignKey("accounts.Funcionario", on_delete=models.RESTRICT)
    item = models.ForeignKey("configuration.ItemMedicion", on_delete=models.RESTRICT)
    periodo = models.ForeignKey("configuration.Periodo", on_delete=models.RESTRICT)

    # ── Campos de control Tubo SGR ────────────────────────────────────────────
    tipo_registro = models.CharField(
        max_length=20, choices=TIPO_GESTION_CHOICES,
        default='accion', verbose_name='Tipo de registro'
    )
    da_puntaje = models.BooleanField(
        default=True,
        verbose_name='Da puntaje',
        help_text='False si es coordinación, falta contacto, o el delegado registra su propia gestión.'
    )
    es_gestion_delegado = models.BooleanField(
        default=False,
        verbose_name='Gestión del Delegado',
        help_text='Gestiones del delegado no se contabilizan en el puntaje del equipo.'
    )
    motivo_sin_punto = models.CharField(
        max_length=200, null=True, blank=True,
        verbose_name='Observación de registro',
        help_text='Detalle de validación del registro.'
    )
    va_a_tubo = models.BooleanField(
        default=False,
        verbose_name='Va a Tubo de Trabajo',
        help_text='Indica si esta actividad forma parte del Tubo de Trabajo SGR para seguimiento a futuro.'
    )

    def clean(self):
        super().clean()
        if self.fecha_actividad and self.periodo:
            if self.fecha_actividad < self.periodo.fecha_inicio or self.fecha_actividad > self.periodo.fecha_termino:
                raise ValidationError({'fecha_actividad': f'La fecha de la actividad debe estar dentro del período configurado ({self.periodo.fecha_inicio} a {self.periodo.fecha_termino}).'})

    @staticmethod
    def _lunes_de_semana(fecha):
        """Devuelve el lunes de la semana ISO a la que pertenece 'fecha'."""
        return fecha - timezone.timedelta(days=fecha.weekday())

    @classmethod
    def limite_diario_alcanzado(cls, funcionario, fecha=None):
        """
        Consulta de ingresos diarios por funcionario (sin bloqueo).
        Retorna (alcanzado: bool, conteo_actual: int).
        """
        from django.utils import timezone as tz
        hoy = fecha or tz.now().date()
        conteo = cls.objects.filter(funcionario=funcionario, fecha_actividad=hoy).count()
        return False, conteo

    @classmethod
    def semana_cerrada(cls, fecha_actividad):
        """
        La semana (lun-vie) se cierra el lunes de la semana siguiente.
        Retorna True si ya no se pueden ingresar actividades para esa semana.
        """
        from django.utils import timezone as tz
        hoy = tz.now().date()
        lunes_actividad = cls._lunes_de_semana(fecha_actividad)
        lunes_cierre = lunes_actividad + timezone.timedelta(weeks=1)
        return hoy > lunes_cierre

    def _evaluar_puntaje(self):
        """
        Aplica los criterios del sistema para determinar si da_puntaje = True/False.
        Modifica self.da_puntaje y self.motivo_sin_punto directamente.
        """
        razones = []

        # Si el funcionario es Delegado registrando su propia gestión:
        if self.es_gestion_delegado:
            razones.append("Gestión realizada por el delegado (se contabiliza como otra gestión)")

        # Datos de contacto solicitante:
        nombre_ok = bool(self.contacto_nombre and str(self.contacto_nombre).strip())
        telefono_ok = bool(self.contacto_telefono and str(self.contacto_telefono).strip())
        if not nombre_ok or not telefono_ok:
            faltantes = []
            if not nombre_ok:
                faltantes.append("nombre de contacto")
            if not telefono_ok:
                faltantes.append("teléfono de contacto")
            razones.append(f"Faltan datos de contacto: {', '.join(faltantes)}")

        # Coordinaciones, envíos de correo, invitaciones, gestiones internas:
        if self.tipo_registro in ('coordinacion', 'felicitacion', 'otro'):
            etiquetas = {
                'coordinacion': 'Coordinación / gestión interna',
                'felicitacion': 'Felicitación / reconocimiento',
                'otro': 'Gestión sin acción directa en terreno',
            }
            razones.append(etiquetas.get(self.tipo_registro, 'Gestión sin acción directa'))

        if razones:
            self.da_puntaje = False
            self.motivo_sin_punto = '; '.join(razones)[:200]
        else:
            self.da_puntaje = True
            self.motivo_sin_punto = None

    def save(self, *args, **kwargs):
        if not self.codigo_evidencia_unico:
            self.codigo_evidencia_unico = generar_codigo_unico('EVI', 'evidencia')
        self._evaluar_puntaje()
        super().save(*args, **kwargs)

    def estado_validacion(self):
        prefetched = getattr(self, '_prefetched_objects_cache', {}).get('validacionevidencia_set')
        if prefetched is not None:
            val = max(prefetched, key=lambda v: (v.updated_at or v.created_at, v.id or 0)) if prefetched else None
        else:
            val = ValidacionEvidencia.objects.filter(actividad=self).order_by('-updated_at', '-id').first()
        if not val:
            return 'Pendiente'
        return val.resultado

    def tiene_evidencias_archivos(self):
        prefetched = getattr(self, '_prefetched_objects_cache', {}).get('evidencias')
        if prefetched is not None:
            return any(bool(e.imagen) or bool(e.archivo) for e in prefetched)
        return self.evidencias.filter(Q(imagen__gt='') | Q(archivo__gt='')).exists()

    def auditoria_rechazo_actual(self):
        """Retorna el último registro de auditoría de rechazo (o fallback desde ValidacionEvidencia) para mostrar la razón."""
        prefetched_aud = getattr(self, '_prefetched_objects_cache', {}).get('auditorias_validacion')
        if prefetched_aud is not None:
            rechazos = [a for a in prefetched_aud if (a.resultado or '').lower() == 'rechazado']
            aud = max(rechazos, key=lambda a: (a.created_at, a.id or 0)) if rechazos else None
        else:
            aud = (
                AuditoriaValidacionEvidencia.objects.select_related('verificador__user')
                .filter(actividad=self, resultado__iexact='Rechazado')
                .order_by('-created_at', '-id')
                .first()
            )
        if aud:
            return {
                'razon': aud.razon or '',
                'verificador': aud.verificador.get_nombre_corto() if aud.verificador_id else 'Supervisor',
                'fecha': aud.created_at.strftime('%d/%m/%Y %H:%M') if aud.created_at else '',
                'resultado': aud.resultado,
            }
        # Fallback si existiera ValidacionEvidencia Rechazada previa a AuditoriaValidacionEvidencia
        prefetched_val = getattr(self, '_prefetched_objects_cache', {}).get('validacionevidencia_set')
        if prefetched_val is not None:
            rejs = [v for v in prefetched_val if (v.resultado or '').lower() == 'rechazado']
            val = max(rejs, key=lambda v: (v.updated_at or v.created_at, v.id or 0)) if rejs else None
        else:
            val = (
                ValidacionEvidencia.objects.select_related('verificador__user')
                .filter(actividad=self, resultado__iexact='Rechazado')
                .order_by('-updated_at', '-id')
                .first()
            )
        if val:
            fecha_ref = val.updated_at or val.created_at
            return {
                'razon': val.observaciones or '',
                'verificador': val.verificador.get_nombre_corto() if val.verificador_id else 'Supervisor',
                'fecha': fecha_ref.strftime('%d/%m/%Y %H:%M') if fecha_ref else '',
                'resultado': val.resultado,
            }
        return None

    def historial_auditoria_evidencia(self):
        """Lista cronológica inversa de auditorías (rechazos y aprobaciones) de la actividad."""
        prefetched_aud = getattr(self, '_prefetched_objects_cache', {}).get('auditorias_validacion')
        if prefetched_aud is not None:
            auds = sorted(prefetched_aud, key=lambda a: (a.created_at, a.id or 0), reverse=True)
        else:
            auds = list(
                AuditoriaValidacionEvidencia.objects.select_related('verificador__user')
                .filter(actividad=self)
                .order_by('-created_at', '-id')
            )
        salida = [
            {
                'resultado': a.resultado,
                'razon': a.razon or '',
                'verificador': a.verificador.get_nombre_corto() if a.verificador_id else 'Supervisor',
                'fecha': a.created_at.strftime('%d/%m/%Y %H:%M') if a.created_at else '',
            }
            for a in auds
        ]
        if not salida:
            fallback = self.auditoria_rechazo_actual()
            if fallback:
                salida.append(fallback)
        return salida

    def tiene_evidencias_completas(self):
        evis = self.evidencias.filter(
            Q(imagen__gt='') | Q(archivo__gt='')
        )
        return evis.filter(momento='antes').exists() and evis.filter(momento='despues').exists()

    def __str__(self):
        return f"Actividad {self.codigo_evidencia_unico} {'✓' if self.da_puntaje else '✗'}"

    class Meta:
        db_table = 'activities_activity'
        verbose_name = "Activity"
        verbose_name_plural = "Activities"

class Evidencia(BaseModel):
    MOMENTO_CHOICES = [
        ('antes', 'Antes del trabajo'),
        ('despues', 'Después del trabajo'),
    ]

    actividad = models.ForeignKey(Actividad, on_delete=models.CASCADE, related_name='evidencias')
    ruta_archivo_url = models.CharField(max_length=255, blank=True)
    imagen = models.ImageField(upload_to='evidencias/imagenes/', null=True, blank=True)
    archivo = models.FileField(upload_to='evidencias/archivos/', null=True, blank=True)
    momento = models.CharField(max_length=10, choices=MOMENTO_CHOICES, default='despues')
    metadatos = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'activities_evidence'
        verbose_name = "Evidence"
        verbose_name_plural = "Evidences"

class ValidacionEvidencia(BaseModel):
    actividad = models.ForeignKey(Actividad, on_delete=models.CASCADE)
    verificador = models.ForeignKey("accounts.Funcionario", on_delete=models.RESTRICT)
    resultado = models.CharField(max_length=30)
    observaciones = models.TextField(null=True, blank=True)

    class Meta:
        db_table = 'activities_evidence_validation'
        verbose_name = "Evidence Validation"
        verbose_name_plural = "Evidence Validations"


class AuditoriaValidacionEvidencia(BaseModel):
    """Bitácora histórica inmutable de aprobaciones y rechazos de evidencia con razón de auditoría."""
    actividad = models.ForeignKey(Actividad, on_delete=models.CASCADE, related_name='auditorias_validacion')
    verificador = models.ForeignKey("accounts.Funcionario", on_delete=models.RESTRICT)
    resultado = models.CharField(max_length=30)
    razon = models.TextField(blank=True, default='', verbose_name="Razón de auditoría")

    class Meta:
        db_table = 'activities_evidence_validation_audit'
        verbose_name = "Evidence Validation Audit"
        verbose_name_plural = "Evidence Validation Audits"
        ordering = ['-created_at', '-id']

    def __str__(self):
        return f"{self.actividad.codigo_evidencia_unico} · {self.resultado}"

class AtencionSocialGestion(BaseModel):
    actividad = models.ForeignKey(Actividad, on_delete=models.CASCADE)
    numero_gestion = models.IntegerField()
    tipo_gestion = models.CharField(max_length=100)
    fecha_gestion = models.DateField()
    resultado_gestion = models.TextField(null=True, blank=True)
    class Meta:
        db_table = 'activities_social_management'
        verbose_name = "Social Management"
        verbose_name_plural = "Social Managements"
        # Garantiza que una actividad no tenga dos veces la gestión número 1, 2 o 3
        unique_together = ('actividad', 'numero_gestion')

    def __str__(self):
        return f"Gestión {self.numero_gestion} - Actividad {self.actividad.codigo_evidencia_unico}"

class OrganizacionComunitaria(BaseModel):
    """
    Organizaciones Comunitarias y Juntas de Vecinos de la comuna de La Serena.
    Coherente con la matriz territorial OROC y el archivo 'base datos JJVV sin verificar.xlsx'.
    """
    TIPO_CHOICES = [
        ('Junta de Vecinos', 'Junta de Vecinos'),
        ('Club de Adulto Mayor', 'Club de Adulto Mayor'),
        ('Organización Deportiva', 'Organización Deportiva'),
        ('Centro de Madres', 'Centro de Madres'),
        ('Comité de Vecinos/Seguridad', 'Comité de Vecinos o Seguridad'),
        ('Agrupación Cultural/Juvenil', 'Agrupación Cultural o Juvenil'),
        ('Comité de Vivienda/APR', 'Comité de Vivienda o APR'),
        ('Otra Organización Funcional', 'Otra Organización Funcional'),
    ]

    CONTACTO_PRIORITARIO_CHOICES = [
        ('presidente', 'Presidente'),
        ('tesorero', 'Tesorero'),
        ('secretario', 'Secretario'),
    ]

    TIPO_PREFIJO_MAP = {
        'Junta de Vecinos': 'JJVV',
        'Club de Adulto Mayor': 'CAM',
        'Organización Deportiva': 'DEP',
        'Centro de Madres': 'CMA',
        'Comité de Vecinos/Seguridad': 'CVS',
        'Agrupación Cultural/Juvenil': 'ACJ',
        'Comité de Vivienda/APR': 'APR',
        'Otra Organización Funcional': 'ORG',
    }

    codigo = models.CharField(max_length=30, unique=True, null=True, blank=True, verbose_name="Código Identificador")
    nombre = models.CharField(max_length=200)
    tipo_organizacion = models.CharField(max_length=100, choices=TIPO_CHOICES, default='Junta de Vecinos')
    domicilio_legal = models.CharField(max_length=250, null=True, blank=True)
    delegacion = models.ForeignKey("accounts.Delegacion", on_delete=models.SET_NULL, null=True, blank=True, related_name='organizaciones')
    sector = models.ForeignKey("accounts.Sector", on_delete=models.SET_NULL, null=True, blank=True, related_name='organizaciones')
    territorio = models.CharField(max_length=100, null=True, blank=True)
    socios_activos = models.IntegerField(default=0)
    fecha_constitucion = models.DateField(null=True, blank=True)
    numero_registro_pj = models.CharField(max_length=50, null=True, blank=True, verbose_name="N° Reg. Personalidad Jurídica")
    fecha_inscripcion_registro = models.DateField(null=True, blank=True, verbose_name="Fecha Inscripción Registro")
    registro_directiva_numero = models.CharField(max_length=50, null=True, blank=True, verbose_name="Registro Directiva N°")
    estado = models.CharField(max_length=20, default='Activa')
    # Campos adicionales coherentes con archivo JJVV xlsx
    rut = models.CharField(max_length=20, null=True, blank=True, verbose_name="RUT Organización")
    personalidad_juridica = models.CharField(max_length=100, null=True, blank=True, verbose_name="Personalidad Jurídica")
    representante_legal = models.CharField(max_length=150, null=True, blank=True, verbose_name="Representante Legal")
    telefono_contacto = models.CharField(max_length=20, null=True, blank=True, verbose_name="Teléfono Contacto")
    email_contacto = models.EmailField(max_length=100, null=True, blank=True, verbose_name="Correo Contacto")
    direccion_sede = models.CharField(max_length=250, null=True, blank=True, verbose_name="Dirección Sede")
    contacto_prioritario = models.CharField(
        max_length=20,
        choices=CONTACTO_PRIORITARIO_CHOICES,
        default='presidente',
        verbose_name="Representante / Contacto Prioritario",
    )
    # Directiva estructurada (Presidente, Tesorero, Secretario)
    presidente_nombre = models.CharField(max_length=150, null=True, blank=True, verbose_name="Presidente - Nombre y Apellido")
    presidente_rut = models.CharField(max_length=20, null=True, blank=True, verbose_name="Presidente - RUT")
    presidente_correo = models.EmailField(max_length=100, null=True, blank=True, verbose_name="Presidente - Correo")
    presidente_telefono = models.CharField(max_length=20, null=True, blank=True, verbose_name="Presidente - Teléfono")
    tesorero_nombre = models.CharField(max_length=150, null=True, blank=True, verbose_name="Tesorero - Nombre y Apellido")
    tesorero_rut = models.CharField(max_length=20, null=True, blank=True, verbose_name="Tesorero - RUT")
    tesorero_correo = models.EmailField(max_length=100, null=True, blank=True, verbose_name="Tesorero - Correo")
    tesorero_telefono = models.CharField(max_length=20, null=True, blank=True, verbose_name="Tesorero - Teléfono")
    secretario_nombre = models.CharField(max_length=150, null=True, blank=True, verbose_name="Secretario - Nombre y Apellido")
    secretario_rut = models.CharField(max_length=20, null=True, blank=True, verbose_name="Secretario - RUT")
    secretario_correo = models.EmailField(max_length=100, null=True, blank=True, verbose_name="Secretario - Correo")
    secretario_telefono = models.CharField(max_length=20, null=True, blank=True, verbose_name="Secretario - Teléfono")
    directiva_actual = models.TextField(null=True, blank=True, verbose_name="Directiva Actual")
    observaciones = models.TextField(null=True, blank=True, verbose_name="Observaciones")

    def clean(self):
        super().clean()
        from core.utils import validar_direccion
        if self.nombre and len(self.nombre.strip()) > 200:
            raise ValidationError({'nombre': 'El nombre de la organización no puede exceder los 200 caracteres.'})
        if self.socios_activos is not None and self.socios_activos < 0:
            raise ValidationError({'socios_activos': 'El número de socios activos no puede ser negativo.'})
        if self.domicilio_legal:
            ok_dom, err_dom = validar_direccion(self.domicilio_legal, 'Domicilio Legal', 250)
            if not ok_dom:
                raise ValidationError({'domicilio_legal': err_dom})
        if self.direccion_sede:
            ok_sede, err_sede = validar_direccion(self.direccion_sede, 'Dirección Sede', 250)
            if not ok_sede:
                raise ValidationError({'direccion_sede': err_sede})

    def get_codigo_prefijo(self):
        return self.TIPO_PREFIJO_MAP.get(self.tipo_organizacion, 'ORG')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"{self.get_codigo_prefijo()}-{(self.id or 0):06d}"

    def _generar_codigo_unico(self):
        import random
        prefijo = self.get_codigo_prefijo()
        for _ in range(30):
            cand = f"{prefijo}-{random.randint(0, 999999):06d}"
            if not OrganizacionComunitaria.all_objects.filter(codigo=cand).exists():
                return cand
        return f"{prefijo}-{uuid.uuid4().hex[:6].upper()}"

    def save(self, *args, **kwargs):
        if not self.codigo:
            self.codigo = self._generar_codigo_unico()
        if self.sector:
            if not self.territorio:
                self.territorio = self.sector.nombre
            if not self.delegacion:
                self.delegacion = self.sector.delegacion
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nombre} ({self.tipo_organizacion})"

    class Meta:
        db_table = 'activities_community_organization'
        verbose_name = "Community Organization"
        verbose_name_plural = "Community Organizations"
        ordering = ['nombre']

class Vecino(BaseModel):
    codigo = models.CharField(max_length=20, unique=True, null=True, blank=True)
    nombre = models.CharField(max_length=150)
    primer_nombre = models.CharField(max_length=50, blank=True, default='')
    segundo_nombre = models.CharField(max_length=50, blank=True, default='')
    apellido_paterno = models.CharField(max_length=50, blank=True, default='')
    apellido_materno = models.CharField(max_length=50, blank=True, default='')
    rut = models.CharField(max_length=20, unique=True)
    direccion = models.CharField(max_length=200, null=True, blank=True)
    telefono = models.CharField(max_length=30, null=True, blank=True)
    delegacion = models.ForeignKey("accounts.Delegacion", on_delete=models.SET_NULL, null=True, blank=True)
    sector = models.ForeignKey("accounts.Sector", on_delete=models.SET_NULL, null=True, blank=True, related_name='vecinos')
    territorio = models.CharField(max_length=100, null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activo')

    def get_partes_nombre(self):
        from core.utils import separar_nombre_completo
        if self.primer_nombre or self.apellido_paterno:
            return (
                self.primer_nombre,
                self.segundo_nombre,
                self.apellido_paterno,
                self.apellido_materno,
            )
        return separar_nombre_completo(self.nombre)

    def clean(self):
        super().clean()
        from core.utils import validar_rut, validar_direccion
        if self.rut:
            valido, res = validar_rut(self.rut)
            if not valido:
                raise ValidationError({'rut': res})
            self.rut = res
        if self.nombre and len(self.nombre.strip()) > 150:
            raise ValidationError({'nombre': 'El nombre no puede exceder 150 caracteres.'})
        if self.direccion:
            ok_dir, err_dir = validar_direccion(self.direccion, 'Dirección', 200)
            if not ok_dir:
                raise ValidationError({'direccion': err_dir})

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"VEC{self.id:03d}" if self.id else "VEC001"

    def save(self, *args, **kwargs):
        from core.models import generar_codigo_secuencial
        from core.utils import construir_nombre_completo, validar_rut
        if not self.codigo:
            self.codigo = generar_codigo_secuencial(Vecino, 'VEC', pad=3)
        if self.primer_nombre or self.apellido_paterno:
            compuesto = construir_nombre_completo(
                self.primer_nombre,
                self.segundo_nombre,
                self.apellido_paterno,
                self.apellido_materno,
            )
            if compuesto:
                self.nombre = compuesto[:150]
        if self.rut:
            valido, res = validar_rut(self.rut)
            if valido:
                self.rut = res
        if self.sector:
            if not self.territorio:
                self.territorio = self.sector.nombre
            if not self.delegacion:
                self.delegacion = self.sector.delegacion
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nombre} ({self.rut})"

    class Meta:
        db_table = 'activities_neighbor'
        verbose_name = "Neighbor"
        verbose_name_plural = "Neighbors"

class AtencionCiudadana(BaseModel):
    codigo_atencion = models.CharField(max_length=50, unique=True, blank=True)
    codigo_tubo = models.CharField(max_length=50, unique=True, null=True, blank=True)
    solicitante = models.CharField(max_length=150)
    vecino = models.ForeignKey(Vecino, on_delete=models.SET_NULL, null=True, blank=True)
    organizacion = models.ForeignKey(OrganizacionComunitaria, on_delete=models.SET_NULL, null=True, blank=True, related_name='atenciones')
    delegacion = models.ForeignKey("accounts.Delegacion", on_delete=models.RESTRICT)
    periodo = models.ForeignKey("configuration.Periodo", on_delete=models.SET_NULL, null=True, blank=True, related_name='atenciones')
    item = models.ForeignKey("configuration.ItemMedicion", on_delete=models.SET_NULL, null=True, blank=True, related_name='atenciones')
    tipo_atencion = models.ForeignKey("configuration.TipoAtencion", on_delete=models.RESTRICT)
    sub_atencion = models.ForeignKey("configuration.SubAtencion", on_delete=models.RESTRICT)
    descripcion = models.TextField()
    origen = models.CharField(max_length=10, default='EXT', verbose_name="Interno o Externo")
    area_apoyo = models.CharField(max_length=100, null=True, blank=True, verbose_name="Área o Persona de Apoyo")
    fecha_compromiso = models.DateField(null=True, blank=True, verbose_name="Fecha de Compromiso")
    avance_observaciones = models.TextField(null=True, blank=True, verbose_name="Avance u Observaciones")
    telefono_contacto = models.CharField(max_length=30, null=True, blank=True, verbose_name="Teléfono de Contacto")
    usuario_responsable = models.ForeignKey("auth.User", on_delete=models.RESTRICT)
    creado_por = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name='atenciones_creadas', verbose_name="Creado por")
    fecha_registro = models.DateTimeField(auto_now_add=True)
    estado = models.CharField(max_length=30, default='Pendiente')
    actividad = models.ForeignKey(Actividad, on_delete=models.SET_NULL, null=True, blank=True, related_name='atenciones')
    # ── Tipo de registro propagado a la Actividad auto-creada ──
    tipo_registro = models.CharField(
        max_length=20,
        choices=Actividad.TIPO_GESTION_CHOICES,
        default='accion',
        verbose_name='Tipo de registro',
        help_text='Tipo de gestión territorial efectuada.',
    )
    # ── Matriz SGR (Lógica del Tubo): ¿Va a Tubo de Trabajo? ──
    va_a_tubo = models.BooleanField(
        default=False,
        verbose_name='Va a Tubo de Trabajo',
        help_text='Define si este requerimiento se gestiona en el Tubo de Trabajo SGR con fecha de compromiso a futuro.',
    )

    def get_evidencia_codigo(self):
        if self.actividad and self.actividad.codigo_evidencia_unico:
            return self.actividad.codigo_evidencia_unico
        sufijo = _extraer_sufijo_codigo(self.codigo_atencion)
        return f"EVI-{sufijo}" if sufijo else ""

    def get_codigo_tubo(self):
        if self.codigo_tubo:
            return self.codigo_tubo
        return f"TUB-{(self.id or 0):06d}"

    def estado_evidencia(self):
        if self.actividad:
            return self.actividad.estado_validacion()
        return "Pendiente"

    def tiene_evidencias_archivos(self):
        if not self.actividad_id:
            return False
        return self.actividad.tiene_evidencias_archivos()

    def estado_evidencia_filtro_key(self):
        est = (self.estado_evidencia() or '').strip().lower()
        if est == 'aprobado':
            return 'aprobado'
        if est == 'rechazado':
            return 'rechazado'
        if self.tiene_evidencias_archivos():
            return 'pendiente'
        return 'sin_evidencia'

    def auditoria_rechazo(self):
        if not self.actividad_id:
            return None
        return self.actividad.auditoria_rechazo_actual()

    def historial_auditoria_evidencia(self):
        if not self.actividad_id:
            return []
        return self.actividad.historial_auditoria_evidencia()

    def telefono_solicitante_display(self):
        if self.vecino_id and self.vecino.telefono:
            return self.vecino.telefono
        if self.telefono_contacto:
            return self.telefono_contacto
        if self.organizacion_id and self.organizacion.telefono_contacto:
            return self.organizacion.telefono_contacto
        return ''

    def tiene_evidencias_completas(self):
        if not self.actividad_id:
            return False
        return self.actividad.tiene_evidencias_completas()

    def save(self, *args, **kwargs):
        if not self.codigo_atencion:
            self.codigo_atencion = generar_codigo_unico('ATN', 'atencion')
        if self.va_a_tubo and not self.codigo_tubo:
            self.codigo_tubo = codigo_tubo_para_atencion(self)
        if not self.creado_por and self.usuario_responsable:
            self.creado_por = self.usuario_responsable
        if not self.periodo_id:
            from core.utils import buscar_periodo_exacto_para_fecha
            ref_fecha = self.fecha_compromiso if (self.va_a_tubo and self.fecha_compromiso) else timezone.localdate()
            self.periodo = buscar_periodo_exacto_para_fecha(ref_fecha)
        super().save(*args, **kwargs)

        if not self.actividad_id:
            get_or_create_actividad_para_atencion(self)

    def __str__(self):
        return f"{self.codigo_atencion} - {self.solicitante}"

    class Meta:
        db_table = 'activities_citizen_request'
        verbose_name = "Citizen Request"
        verbose_name_plural = "Citizen Requests"


class FelicitacionReclamo(BaseModel):
    """Registro territorial dedicado de Felicitaciones (IT007), Reclamos (IT008) y Sugerencias conectado a Reportes."""

    TIPO_CHOICES = [
        ('felicitacion', 'Felicitación'),
        ('reclamo', 'Reclamo'),
        ('sugerencia', 'Sugerencia'),
    ]
    ORIGEN_CHOICES = [
        ('EXT', 'Externo (Vecino / JJVV)'),
        ('INT', 'Interno (Municipal)'),
    ]
    MEDIO_RESPUESTA_CHOICES = [
        ('correo', 'Correo electrónico'),
        ('postal', 'Correo postal'),
        ('presencial', 'Presencial'),
    ]

    codigo = models.CharField(max_length=20, unique=True, blank=True)
    tipo = models.CharField(max_length=20, choices=TIPO_CHOICES, default='felicitacion')
    item = models.ForeignKey("configuration.ItemMedicion", on_delete=models.SET_NULL, null=True, blank=True, related_name='felicitaciones_reclamos')
    delegacion = models.ForeignKey("accounts.Delegacion", on_delete=models.RESTRICT, related_name='felicitaciones_reclamos')
    periodo = models.ForeignKey("configuration.Periodo", on_delete=models.SET_NULL, null=True, blank=True, related_name='felicitaciones_reclamos')
    funcionario = models.ForeignKey("accounts.Funcionario", on_delete=models.SET_NULL, null=True, blank=True, related_name='felicitaciones_reclamos')
    creado_por = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name='felicitaciones_reclamos_creados')

    # Solicitante
    es_persona_externa = models.BooleanField(default=False)
    solicitante = models.CharField(max_length=150)
    solicitante_rut = models.CharField(max_length=20, blank=True, default='')
    domicilio_calle = models.CharField(max_length=150, blank=True, default='')
    domicilio_numero = models.CharField(max_length=30, blank=True, default='')
    domicilio_comuna = models.CharField(max_length=100, blank=True, default='')
    vecino = models.ForeignKey(Vecino, on_delete=models.SET_NULL, null=True, blank=True, related_name='felicitaciones_reclamos')
    organizacion = models.ForeignKey(OrganizacionComunitaria, on_delete=models.SET_NULL, null=True, blank=True, related_name='felicitaciones_reclamos')
    telefono_contacto = models.CharField(max_length=30, null=True, blank=True)
    correo_electronico = models.EmailField(max_length=150, blank=True, default='')
    origen = models.CharField(max_length=10, choices=ORIGEN_CHOICES, default='EXT')

    # Asunto
    dirigido_a = models.CharField(max_length=150, blank=True, default='')
    fecha_evento = models.DateField(default=timezone.localdate)
    lugar_incidencia = models.CharField(max_length=200, blank=True, default='')
    descripcion = models.TextField()
    observaciones = models.TextField(null=True, blank=True)

    # Adjuntos
    archivo_respaldo = models.FileField(upload_to='felicitaciones_reclamos/', null=True, blank=True)

    # Cierre y opcionales
    medio_respuesta = models.CharField(max_length=20, choices=MEDIO_RESPUESTA_CHOICES, default='correo')
    declaracion_veracidad = models.BooleanField(default=False)
    firma = models.CharField(max_length=150, blank=True, default='')
    lugar_presentacion = models.CharField(max_length=150, blank=True, default='')
    fecha_presentacion = models.DateField(default=timezone.localdate)
    reserva_identidad = models.BooleanField(default=False)

    def _prefijo_codigo(self):
        return {'felicitacion': 'FEL', 'reclamo': 'REC', 'sugerencia': 'SUG'}.get(self.tipo, 'FEL')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"{self._prefijo_codigo()}-{(self.id or 0):06d}"

    def _generar_codigo_unico(self):
        import random
        pref = self._prefijo_codigo()
        for _ in range(40):
            cand = f"{pref}-{random.randint(100000, 999999):06d}"
            if not FelicitacionReclamo.all_objects.filter(codigo=cand).exists():
                return cand
        return f"{pref}-{uuid.uuid4().hex[:6].upper()}"

    def get_domicilio_completo(self):
        calle_num = ' '.join(p for p in (self.domicilio_calle, self.domicilio_numero) if p).strip()
        if calle_num and self.domicilio_comuna:
            return f"{calle_num}, {self.domicilio_comuna}"
        return calle_num or self.domicilio_comuna or ''

    def save(self, *args, **kwargs):
        from configuration.models import ItemMedicion
        if self.tipo == 'sugerencia':
            self.item = None
        elif self.item_id:
            cod_it = (self.item.codigo or '').strip().upper()
            nom_it = (self.item.nombre_item or '').strip().lower()
            if cod_it == 'IT008' or 'reclamo' in nom_it:
                self.tipo = 'reclamo'
            elif cod_it == 'IT007' or 'felicitacion' in nom_it:
                self.tipo = 'felicitacion'
        else:
            target_cod = 'IT008' if self.tipo == 'reclamo' else 'IT007'
            it_match = ItemMedicion.all_objects.filter(codigo__iexact=target_cod).first()
            if it_match:
                self.item = it_match

        if not self.codigo:
            self.codigo = self._generar_codigo_unico()
        if not self.periodo_id:
            from core.utils import buscar_periodo_exacto_para_fecha
            ref_fecha = self.fecha_evento or timezone.localdate()
            self.periodo = buscar_periodo_exacto_para_fecha(ref_fecha)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_codigo()} - {self.get_tipo_display()} ({self.solicitante})"

    class Meta:
        db_table = 'activities_felicitacion_reclamo'
        verbose_name = "Felicitación, Reclamo o Sugerencia"
        verbose_name_plural = "Felicitaciones, Reclamos y Sugerencias"
        ordering = ['-fecha_evento', '-id']


class FelicitacionReclamoAdjunto(BaseModel):
    """Adjuntos adicionales (documentos, fotos u otros antecedentes) de Felicitaciones, Reclamos y Sugerencias."""
    registro = models.ForeignKey(FelicitacionReclamo, on_delete=models.CASCADE, related_name='adjuntos')
    archivo = models.FileField(upload_to='felicitaciones_reclamos/adjuntos/')
    nombre_original = models.CharField(max_length=255, blank=True, default='')

    class Meta:
        db_table = 'activities_felicitacion_reclamo_adjunto'
        verbose_name = "Adjunto de Felicitación o Reclamo"
        verbose_name_plural = "Adjuntos de Felicitaciones y Reclamos"
        ordering = ['id']


def _extraer_sufijo_codigo(codigo):
    """Extrae los 6 dígitos aleatorios (o sufijo tras el prefijo ATN/TUB/EVI/SEC) de un código institucional."""
    import re
    raw = (codigo or '').strip()
    m = re.match(r'^(?:ATN|TUB|EVI|SEC)-?(.+)$', raw, flags=re.IGNORECASE)
    if m:
        return m.group(1).lstrip('-')
    if '-' in raw:
        return raw.split('-', 1)[1]
    return raw


def _codigo_existe(codigo, kind):
    """Verifica unicidad transversal de códigos institucionales."""
    if kind == 'tubo':
        from agenda.models import CompromisoAgenda
        return (
            AtencionCiudadana.all_objects.filter(codigo_tubo=codigo).exists()
            or CompromisoAgenda.all_objects.filter(codigo_tubo=codigo).exists()
        )
    if kind == 'atencion':
        sufijo = _extraer_sufijo_codigo(codigo)
        return (
            AtencionCiudadana.all_objects.filter(codigo_atencion=codigo).exists()
            or Actividad.all_objects.filter(codigo_evidencia_unico=f"EVI-{sufijo}").exists()
        )
    return Actividad.all_objects.filter(codigo_evidencia_unico=codigo).exists()


def generar_codigo_unico(prefijo, kind, fecha=None):
    """Genera un identificador `PREFIJO-XXXXXX` único con 6 dígitos numéricos aleatorios."""
    import random
    for _ in range(40):
        uid = f"{random.randint(100000, 999999):06d}"
        candidato = f"{prefijo}-{uid}"
        if not _codigo_existe(candidato, kind):
            return candidato
    return f"{prefijo}-{uuid.uuid4().hex[:6].upper()}"


def codigo_tubo_para_atencion(atencion):
    """Genera `TUB-XXXXXX` enlazado con los mismos dígitos aleatorios de `codigo_atencion`."""
    sufijo = _extraer_sufijo_codigo(getattr(atencion, 'codigo_atencion', ''))
    if sufijo:
        candidato = f"TUB-{sufijo}"
        if not _codigo_existe(candidato, 'tubo'):
            return candidato
    return generar_codigo_unico('TUB', 'tubo')


def _crear_actividad_soporte(
    *,
    func,
    delegacion,
    fallback_user,
    tipo_atencion_nombre='',
    descripcion_solicitud='',
    accion_ejecutada='',
    contacto_nombre='Delegación',
    contacto_telefono=None,
    tipo_registro='accion',
    va_a_tubo=False,
    item_preferido=None,
    codigo_evidencia_preferido=None,
):
    """Crea una Actividad con sus dependencias mínimas garantizadas (Funcionario, Periodo, ItemMedicion)."""
    import datetime
    from django.utils import timezone
    from configuration.models import Periodo, ItemMedicion
    from accounts.models import Funcionario, FuncionarioRol, Delegacion
    from django.contrib.auth.models import User

    if not func and delegacion:
        func = Funcionario.all_objects.filter(delegacion=delegacion).first()
    if not func:
        func = Funcionario.all_objects.first()
    if not func:
        del_obj = delegacion or Delegacion.objects.first()
        if not del_obj:
            del_obj = Delegacion.objects.create(nombre="Delegación Centro", codigo="DEL001", estado="Activa")
        user_obj = fallback_user or User.objects.filter(is_superuser=True).first() or User.objects.first()
        func = Funcionario.objects.create(
            user=user_obj,
            identificador_institucional=f"FUNC-{user_obj.id if user_obj else 1:04d}",
            delegacion=del_obj,
            estado="Activo",
        )

    periodo = Periodo.objects.filter(estado='Abierto').first() or Periodo.objects.first()
    if not periodo:
        anio = timezone.now().year
        periodo = Periodo.objects.create(
            fecha_inicio=datetime.date(anio, 1, 1),
            fecha_termino=datetime.date(anio, 12, 31),
            dias_computables=365,
            estado='Abierto',
        )

    item = item_preferido
    if not item and tipo_atencion_nombre and 'social' in tipo_atencion_nombre.lower():
        item = ItemMedicion.objects.filter(nombre_item__icontains='social').first()
    if not item:
        item = ItemMedicion.objects.filter(nombre_item__icontains='operativo').first()
    if not item:
        item = ItemMedicion.objects.first()
    if not item:
        item = ItemMedicion.objects.create(
            nombre_item="Atención Ciudadana y Requerimientos Territoriales",
            descripcion="Ítem base para requerimientos territoriales y evidencias",
            estado="Activo",
        )

    hoy = timezone.now().date()
    fecha_act = hoy
    if periodo.fecha_inicio and periodo.fecha_termino:
        if hoy < periodo.fecha_inicio:
            fecha_act = periodo.fecha_inicio
        elif hoy > periodo.fecha_termino:
            fecha_act = periodo.fecha_termino

    cod_evi = (codigo_evidencia_preferido or '').strip()
    if not cod_evi or Actividad.all_objects.filter(codigo_evidencia_unico=cod_evi).exists():
        cod_evi = generar_codigo_unico('EVI', 'evidencia')

    es_delegado = False
    if func:
        fr = FuncionarioRol.objects.filter(funcionario=func).select_related('rol').first()
        if fr and fr.rol and 'delegado' in fr.rol.nombre_rol.lower():
            es_delegado = True

    return Actividad.objects.create(
        codigo_evidencia_unico=cod_evi,
        fecha_actividad=fecha_act,
        descripcion_solicitud=descripcion_solicitud,
        accion_ejecutada=accion_ejecutada,
        contacto_nombre=(contacto_nombre or 'Delegación')[:100],
        contacto_telefono=str(contacto_telefono)[:20] if contacto_telefono else None,
        funcionario=func,
        item=item,
        periodo=periodo,
        tipo_registro=tipo_registro or 'accion',
        es_gestion_delegado=es_delegado,
        va_a_tubo=va_a_tubo,
    )


def get_or_create_actividad_para_atencion(atencion):
    """
    Garantiza que una AtencionCiudadana tenga una Actividad vinculada con código EVI único,
    generando dinámicamente cualquier dependencia faltante en la base de datos (Funcionario, Periodo, ItemMedicion).
    """
    if atencion.actividad_id:
        try:
            return atencion.actividad
        except Exception:
            pass

    from accounts.models import Funcionario
    func = Funcionario.all_objects.filter(user_id=atencion.usuario_responsable_id).first() if atencion.usuario_responsable_id else None
    contacto_tel = (
        atencion.telefono_contacto
        or (atencion.vecino.telefono if atencion.vecino else None)
        or (atencion.organizacion.telefono_contacto if atencion.organizacion else None)
    )
    sufijo_at = _extraer_sufijo_codigo(atencion.codigo_atencion)
    cod_evi_pref = f"EVI-{sufijo_at}" if sufijo_at else None
    actividad = _crear_actividad_soporte(
        func=func,
        delegacion=atencion.delegacion,
        fallback_user=atencion.usuario_responsable or atencion.creado_por,
        tipo_atencion_nombre=atencion.tipo_atencion.nombre if atencion.tipo_atencion else '',
        descripcion_solicitud=atencion.descripcion or f"Solicitud ciudadana {atencion.codigo_atencion}",
        accion_ejecutada=f"Atención ciudadana {atencion.codigo_atencion} ({atencion.tipo_atencion.nombre if atencion.tipo_atencion else 'General'})",
        contacto_nombre=atencion.solicitante[:100] if atencion.solicitante else 'Vecino/a',
        contacto_telefono=contacto_tel,
        tipo_registro=getattr(atencion, 'tipo_registro', 'accion') or 'accion',
        va_a_tubo=getattr(atencion, 'va_a_tubo', False),
        item_preferido=getattr(atencion, 'item', None),
        codigo_evidencia_preferido=cod_evi_pref,
    )
    updates = {'actividad': actividad}
    if not atencion.periodo_id and actividad.periodo_id:
        from core.utils import buscar_periodo_exacto_para_fecha
        ref_fecha = atencion.fecha_compromiso if (atencion.va_a_tubo and atencion.fecha_compromiso) else (
            atencion.created_at.date() if atencion.created_at else timezone.localdate()
        )
        per_match = buscar_periodo_exacto_para_fecha(ref_fecha)
        if per_match:
            updates['periodo'] = per_match
            atencion.periodo = per_match
    AtencionCiudadana.all_objects.filter(id=atencion.id).update(**updates)
    atencion.actividad = actividad
    return actividad


def get_or_create_actividad_para_compromiso(compromiso):
    """Garantiza que un CompromisoAgenda sectorial tenga una Actividad vinculada para evidencias y validación."""
    if compromiso.actividad_origen_id:
        try:
            return compromiso.actividad_origen
        except Exception:
            pass

    from agenda.models import CompromisoAgenda
    func = compromiso.responsable if compromiso.responsable_id else None
    del_nombre = compromiso.delegacion.nombre if compromiso.delegacion_id else 'Delegación Municipal'
    sufijo_comp = _extraer_sufijo_codigo(compromiso.get_codigo_tubo())
    cod_evi_pref = f"EVI-{sufijo_comp}" if sufijo_comp else None
    actividad = _crear_actividad_soporte(
        func=func,
        delegacion=compromiso.delegacion,
        fallback_user=(func.user if func else None) or compromiso.creado_por,
        descripcion_solicitud=compromiso.observacion or f"Compromiso sectorial {compromiso.get_codigo_tubo()}",
        accion_ejecutada=f"Compromiso sectorial {compromiso.get_codigo_tubo()} ({del_nombre})",
        contacto_nombre=(compromiso.solicitante[:100] if compromiso.solicitante else del_nombre[:100]),
        contacto_telefono=None,
        tipo_registro='accion',
        va_a_tubo=True,
        item_preferido=getattr(compromiso, 'item', None),
        codigo_evidencia_preferido=cod_evi_pref,
    )
    updates = {'actividad_origen': actividad}
    if not compromiso.periodo_id and actividad.periodo_id:
        from core.utils import buscar_periodo_exacto_para_fecha
        ref_fecha = compromiso.fecha_comprometida or (
            compromiso.created_at.date() if compromiso.created_at else timezone.localdate()
        )
        per_match = buscar_periodo_exacto_para_fecha(ref_fecha)
        if per_match:
            updates['periodo'] = per_match
            compromiso.periodo = per_match
    CompromisoAgenda.all_objects.filter(id=compromiso.id).update(**updates)
    compromiso.actividad_origen = actividad
    return actividad
