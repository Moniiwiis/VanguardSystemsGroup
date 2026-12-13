from django.db import models
from django.db.models.signals import post_delete, post_save
from django.dispatch import receiver
from django.utils import timezone
from django.core.exceptions import ValidationError
from core.models import BaseModel

class Periodo(BaseModel):
    codigo = models.CharField(max_length=20, null=True, blank=True)
    fecha_inicio = models.DateField()
    fecha_termino = models.DateField()
    dias_computables = models.IntegerField()
    estado = models.CharField(max_length=20, default='Abierto')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"PER{self.id:03d}" if self.id else "PER001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            self.codigo = generar_codigo_secuencial(Periodo, 'PER', pad=3)
        super().save(*args, **kwargs)

    def clean(self):
        super().clean()
        if self.fecha_inicio and self.fecha_termino:
            if self.fecha_termino < self.fecha_inicio:
                raise ValidationError({'fecha_termino': 'La fecha de término no puede ser anterior a la fecha de inicio.'})
            qs_solape = Periodo.objects.filter(
                fecha_inicio__lte=self.fecha_termino,
                fecha_termino__gte=self.fecha_inicio,
            )
            if self.pk:
                qs_solape = qs_solape.exclude(pk=self.pk)
            conflicto = qs_solape.first()
            if conflicto:
                raise ValidationError(
                    f"El rango ingresado se solapa con {conflicto}. No puede coincidir ni un día con otro período."
                )
        if self.dias_computables is not None and self.dias_computables <= 0:
            raise ValidationError({'dias_computables': 'Los días computables deben ser mayores a cero.'})

    def dias_transcurridos(self):
        hoy = timezone.now().date()
        if hoy < self.fecha_inicio:
            return 0
        if hoy > self.fecha_termino:
            return self.dias_computables
        delta = (hoy - self.fecha_inicio).days
        return min(delta, self.dias_computables)

    def meta_esperada_al_dia(self):
        if not self.dias_computables or self.dias_computables <= 0:
            return 100.0
        pct = (self.dias_transcurridos() / float(self.dias_computables)) * 100.0
        return min(round(pct, 2), 100.0)

    def get_trimestre_label(self):
        import calendar
        import datetime
        from core.utils import obtener_trimestre
        if not self.fecha_inicio:
            return ''
        q_ini, lbl_ini = obtener_trimestre(self.fecha_inicio)
        if not self.fecha_termino:
            return lbl_ini
        q_fin, _ = obtener_trimestre(self.fecha_termino)
        if q_ini == q_fin and self.fecha_inicio.year == self.fecha_termino.year:
            return lbl_ini
        f_ini_q = datetime.date(self.fecha_inicio.year, (q_ini - 1) * 3 + 1, 1)
        mes_fin_q = q_fin * 3
        f_fin_q = datetime.date(
            self.fecha_termino.year,
            mes_fin_q,
            calendar.monthrange(self.fecha_termino.year, mes_fin_q)[1],
        )
        return f"Trimestre {q_ini}–{q_fin} - {f_ini_q.strftime('%d-%m-%Y')} a {f_fin_q.strftime('%d-%m-%Y')}"

    def dias_habiles(self):
        from core.utils import contar_dias_habiles_chile
        return contar_dias_habiles_chile(self.fecha_inicio, self.fecha_termino)

    def __str__(self):
        inicio_fmt = self.fecha_inicio.strftime('%d-%m-%Y') if self.fecha_inicio else ''
        termino_fmt = self.fecha_termino.strftime('%d-%m-%Y') if self.fecha_termino else ''
        return f"{inicio_fmt} a {termino_fmt}"

    class Meta:
        db_table = 'configuration_period'
        verbose_name = "Period"
        verbose_name_plural = "Periods"


@receiver(post_save, sender=Periodo)
def _reconciliar_registros_al_guardar_periodo(sender, instance, **kwargs):
    if kwargs.get('raw'):
        return
    from core.utils import sincronizar_periodos_por_fechas
    sincronizar_periodos_por_fechas()


@receiver(post_delete, sender=Periodo)
def _reconciliar_registros_al_eliminar_periodo(sender, instance, **kwargs):
    from core.utils import sincronizar_periodos_por_fechas
    sincronizar_periodos_por_fechas()

class TipoAtencion(BaseModel):
    codigo = models.CharField(max_length=20, null=True, blank=True)
    nombre = models.CharField(max_length=100)
    descripcion = models.TextField(null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activo')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"TA{self.id:03d}" if self.id else "TA001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            self.codigo = generar_codigo_secuencial(TipoAtencion, 'TA', pad=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_codigo()} - {self.nombre}"

    class Meta:
        db_table = 'configuration_request_type'
        verbose_name = "Request Type"
        verbose_name_plural = "Request Types"

class SubAtencion(BaseModel):
    codigo = models.CharField(max_length=20, null=True, blank=True)
    nombre = models.CharField(max_length=100)
    tipo_atencion = models.ForeignKey(TipoAtencion, on_delete=models.CASCADE, related_name='sub_atenciones')
    estado = models.CharField(max_length=20, default='Activo')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"SA{self.id:03d}" if self.id else "SA001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            self.codigo = generar_codigo_secuencial(SubAtencion, 'SA', pad=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_codigo()} - {self.nombre} ({self.tipo_atencion.nombre})"

    class Meta:
        db_table = 'configuration_request_subtype'
        verbose_name = "Request Subtype"
        verbose_name_plural = "Request Subtypes"

class CatalogoActividad(BaseModel):
    tipo_actividad = models.CharField(max_length=100)
    servicio = models.CharField(max_length=100)
    tipo_atencion = models.CharField(max_length=100, null=True, blank=True)
    subtipo_atencion = models.CharField(max_length=100, null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activo')

    def __str__(self):
        return f"{self.tipo_actividad} - {self.servicio}"

    class Meta:
        db_table = 'configuration_activity_catalog'
        verbose_name = "Activity Catalog"
        verbose_name_plural = "Activity Catalogs"

class ItemMedicion(BaseModel):
    codigo = models.CharField(max_length=20, null=True, blank=True)
    cargo = models.ForeignKey("accounts.Cargo", on_delete=models.RESTRICT, null=True, blank=True)
    catalogo = models.ForeignKey(CatalogoActividad, on_delete=models.RESTRICT, null=True, blank=True)
    nombre_item = models.CharField(max_length=150)
    descripcion = models.TextField(null=True, blank=True)
    unidad_medida = models.CharField(max_length=50, null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activo')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"IT{self.id:03d}" if self.id else "IT001"

    def __str__(self):
        return f"{self.get_codigo()} - {self.nombre_item}"

    class Meta:
        db_table = 'configuration_measurement_item'
        verbose_name = "Measurement Item"
        verbose_name_plural = "Measurement Items"


class AreaApoyo(BaseModel):
    """Catálogo administrable de áreas municipales, personas o cuadrillas de apoyo."""

    TIPO_CHOICES = [
        ('Área Municipal', 'Área Municipal'),
        ('Persona', 'Persona'),
        ('Cuadrilla', 'Cuadrilla'),
    ]

    codigo = models.CharField(max_length=20, null=True, blank=True)
    nombre = models.CharField(max_length=100)
    tipo = models.CharField(max_length=30, choices=TIPO_CHOICES, default='Área Municipal')
    telefono = models.CharField(max_length=20, null=True, blank=True)
    descripcion = models.TextField(null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activo')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"AA{self.id:03d}" if self.id else "AA001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            self.codigo = generar_codigo_secuencial(AreaApoyo, 'AA', pad=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nombre} ({self.tipo})"

    class Meta:
        db_table = 'configuration_support_area'
        verbose_name = "Support Area"
        verbose_name_plural = "Support Areas"
        ordering = ['nombre']

class ConfiguracionMeta(BaseModel):
    item = models.ForeignKey(ItemMedicion, on_delete=models.RESTRICT)
    periodo = models.ForeignKey(Periodo, on_delete=models.RESTRICT)
    funcionario = models.ForeignKey("accounts.Funcionario", on_delete=models.SET_NULL, null=True, blank=True)
    valor_objetivo = models.DecimalField(max_digits=10, decimal_places=2)
    ponderacion = models.DecimalField(max_digits=5, decimal_places=2)
    umbral_minimo = models.DecimalField(max_digits=5, decimal_places=2, default=80.00)
    maximo_computable = models.DecimalField(max_digits=5, decimal_places=2, default=150.00)

    def clean(self):
        super().clean()
        if self.valor_objetivo is not None and self.valor_objetivo < 0:
            raise ValidationError({'valor_objetivo': 'El valor objetivo de la meta no puede ser negativo.'})
        if self.item_id and self.valor_objetivo is not None:
            cod = (getattr(self.item, 'codigo', '') or '').upper()
            nom = (getattr(self.item, 'nombre_item', '') or '').lower()
            if (cod == 'IT007' or 'felicitaciones' in nom) and self.valor_objetivo > 3:
                raise ValidationError({'valor_objetivo': 'Las felicitaciones tienen un máximo permitido de 3 por período.'})
        if self.ponderacion is not None and (self.ponderacion < -100 or self.ponderacion > 100):
            raise ValidationError({'ponderacion': 'La ponderación debe estar entre -100% y 100%.'})

    class Meta:
        db_table = 'configuration_goal_configuration'
        verbose_name = "Goal Configuration"
        verbose_name_plural = "Goal Configurations"
        # Asegura que no exista una meta duplicada para la misma combinación de ítem, período y funcionario
        unique_together = ('item', 'periodo', 'funcionario')

    def calcular_avance(self):
        """
        Cálculo de avance: cuenta actividades con da_puntaje=True.
        Excluye coordinaciones, gestiones del delegado, y actividades sin contacto.
        """
        cached = getattr(self, '_precalc_avance', None)
        if cached is not None:
            return cached
        from activities.models import Actividad, ValidacionEvidencia
        qs = Actividad.objects.filter(
            item=self.item,
            periodo=self.periodo,
            da_puntaje=True,
        )
        if self.funcionario:
            qs = qs.filter(funcionario=self.funcionario)

        valid_ids = ValidacionEvidencia.objects.filter(resultado__iexact='Aprobado').values_list('actividad_id', flat=True)
        if ValidacionEvidencia.objects.exists():
            qs = qs.filter(id__in=valid_ids)
        return qs.count()

    def total_ajuste_desempenio(self):
        """
        Días libres, vacaciones, días administrativos y licencias
        ingresados por el delegado en la pestaña de semáforo para el ajuste de metas.
        """
        if not self.funcionario:
            return 0.0
        cached = getattr(self, '_precalc_ajuste', None)
        if cached is not None:
            return cached
        from agenda.models import AjusteDesempenio
        ajustes = AjusteDesempenio.objects.filter(
            funcionario=self.funcionario,
            periodo=self.periodo
        )
        total = sum(float(a.valor_porcentaje) for a in ajustes)
        return min(total, 50.0)

    def valor_objetivo_ajustado(self):
        """
        Valor objetivo corregido según los días libres o licencias ingresados por el delegado.
        """
        base = float(self.valor_objetivo) if self.valor_objetivo else 0.0
        ajuste = self.total_ajuste_desempenio()
        if ajuste > 0 and base > 0:
            return round(base * (1.0 - (ajuste / 100.0)), 2)
        return base

    def porcentaje_cumplimiento(self):
        obj = self.valor_objetivo_ajustado()
        if obj <= 0:
            return 0.0
        avance = self.calcular_avance()
        return round((avance / obj) * 100.0, 2)

    def _es_item_sin_tope_120(self):
        cod = (getattr(self.item, 'codigo', '') or '').strip().upper() if self.item_id else ''
        nom = (getattr(self.item, 'nombre_item', '') or '').strip().lower() if self.item_id else ''
        return cod in ('IT007', 'IT008') or 'felicitacion' in nom or 'reclamo' in nom

    def porcentaje_cumplimiento_tope_120(self):
        """
        Tope máximo computable del 120% para ítems base.
        Felicitaciones y Reclamos (zona inferior) no tienen tope de 120%.
        """
        pct = self.porcentaje_cumplimiento()
        if self._es_item_sin_tope_120():
            return pct
        return min(pct, 120.0)

    def cumplimiento_ponderado(self):
        """
        Tope máximo computable es 120% del objetivo para ítems base.
        Felicitaciones y Reclamos no usan tope de 120%.
        """
        pct_tope = self.porcentaje_cumplimiento_tope_120()
        pond = float(self.ponderacion) if self.ponderacion else 0.0
        res = (pond * pct_tope) / 100.0
        return round(res, 2)

    def estado_semaforo(self):
        pct = self.porcentaje_cumplimiento()
        esperado = self.periodo.meta_esperada_al_dia()
        if pct >= esperado:
            return 'VERDE'
        elif pct >= 0.6 * esperado:
            return 'AMBAR'
        else:
            return 'ROJO'

    def __str__(self):
        return f"Meta para {self.item} - Período {self.periodo}"
