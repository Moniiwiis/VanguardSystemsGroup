from django.db import models
from core.models import BaseModel

class CompromisoAgenda(BaseModel):
    actividad_origen = models.ForeignKey("activities.Actividad", on_delete=models.SET_NULL, null=True, blank=True)
    codigo_tubo = models.CharField(max_length=50, unique=True, null=True, blank=True)
    delegacion = models.ForeignKey("accounts.Delegacion", on_delete=models.SET_NULL, null=True, blank=True, related_name='compromisos_sector')
    periodo = models.ForeignKey("configuration.Periodo", on_delete=models.SET_NULL, null=True, blank=True, related_name='compromisos_tubo')
    item = models.ForeignKey("configuration.ItemMedicion", on_delete=models.SET_NULL, null=True, blank=True, related_name='compromisos_tubo')
    sector = models.ForeignKey("accounts.Sector", on_delete=models.SET_NULL, null=True, blank=True, related_name='compromisos_tubo')
    organizacion = models.ForeignKey("activities.OrganizacionComunitaria", on_delete=models.SET_NULL, null=True, blank=True, related_name='compromisos_sector')
    origen = models.CharField(max_length=10, default='INT', verbose_name="Interno o Externo")
    solicitante = models.CharField(max_length=150)
    territorio = models.CharField(max_length=100, null=True, blank=True)
    responsable = models.ForeignKey("accounts.Funcionario", on_delete=models.RESTRICT)
    creado_por = models.ForeignKey("auth.User", on_delete=models.SET_NULL, null=True, blank=True, related_name='compromisos_sector_creados')
    area_apoyo = models.CharField(max_length=100, null=True, blank=True)
    fecha_comprometida = models.DateField()
    estado = models.CharField(max_length=30, default='Pendiente')
    observacion = models.TextField(null=True, blank=True)
    avance_observaciones = models.TextField(null=True, blank=True, verbose_name="Avance u Observaciones")

    def get_codigo_tubo(self):
        if self.codigo_tubo:
            return self.codigo_tubo
        return f"TUB-{(self.id or 0):06d}"

    def get_codigo_sector(self):
        cod_tubo = self.get_codigo_tubo()
        if cod_tubo.upper().startswith('TUB'):
            suf = cod_tubo[3:].lstrip('-')
            return f"SEC-{suf}"
        return cod_tubo

    def save(self, *args, **kwargs):
        if not self.codigo_tubo:
            from activities.models import generar_codigo_unico
            self.codigo_tubo = generar_codigo_unico('TUB', 'tubo')
        if self.sector:
            if not self.territorio:
                self.territorio = self.sector.nombre
            if not self.delegacion_id and self.sector.delegacion_id:
                self.delegacion_id = self.sector.delegacion_id
        if not self.periodo_id:
            from django.utils import timezone
            from core.utils import buscar_periodo_exacto_para_fecha
            ref_fecha = self.fecha_comprometida or timezone.localdate()
            self.periodo = buscar_periodo_exacto_para_fecha(ref_fecha)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_codigo_tubo()} - {self.solicitante} ({self.estado})"

    class Meta:
        db_table = 'agenda_commitment'
        verbose_name = "Commitment"
        verbose_name_plural = "Commitments"

class AjusteDesempenio(BaseModel):
    funcionario = models.ForeignKey("accounts.Funcionario", on_delete=models.RESTRICT, related_name='ajustes')
    periodo = models.ForeignKey("configuration.Periodo", on_delete=models.RESTRICT)
    concepto = models.CharField(max_length=50)
    dias = models.DecimalField(max_digits=5, decimal_places=1, null=True, blank=True)
    valor_porcentaje = models.DecimalField(max_digits=5, decimal_places=2)
    motivo = models.TextField()
    archivo_respaldo = models.FileField(upload_to='ajustes_respaldo/', null=True, blank=True)
    autorizador = models.ForeignKey("accounts.Funcionario", on_delete=models.RESTRICT, related_name='ajustes_autorizados')

    class Meta:
        db_table = 'agenda_performance_adjustment'
        verbose_name = "Performance Adjustment"
        verbose_name_plural = "Performance Adjustments"