from django.db import models
from django.contrib.auth.models import User
from core.models import BaseModel

class Delegacion(BaseModel):
    codigo = models.CharField(max_length=20, null=True, blank=True)
    nombre = models.CharField(max_length=100)
    direccion = models.CharField(max_length=200, null=True, blank=True)
    comuna = models.CharField(max_length=100, null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activa')
    ambito = models.CharField(max_length=100, null=True, blank=True)

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"DEL{self.id:03d}" if self.id else "DEL001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            self.codigo = generar_codigo_secuencial(Delegacion, 'DEL', pad=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.get_codigo()} - {self.nombre}"

    class Meta:
        db_table = 'accounts_delegation'
        verbose_name = "Delegation"
        verbose_name_plural = "Delegations"

class Sector(BaseModel):
    codigo = models.CharField(max_length=20, null=True, blank=True)
    nombre = models.CharField(max_length=150)
    delegacion = models.ForeignKey(Delegacion, on_delete=models.CASCADE, related_name='sectores')
    descripcion = models.TextField(null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activo')

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"SEC{self.id:03d}" if self.id else "SEC001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            self.codigo = generar_codigo_secuencial(Sector, 'SEC', pad=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return f"{self.nombre} ({self.delegacion.nombre})"

    class Meta:
        db_table = 'accounts_sector'
        verbose_name = "Sector / Territory"
        verbose_name_plural = "Sectors / Territories"
        ordering = ['delegacion', 'nombre']

class Cargo(BaseModel):
    nombre_cargo = models.CharField(max_length=100)
    descripcion = models.TextField(null=True, blank=True)

    def __str__(self):
        return self.nombre_cargo

    class Meta:
        db_table = 'accounts_position'
        verbose_name = "Position"
        verbose_name_plural = "Positions"

ROLE_CODE_PREFIX_MAP = {
    'administrador': 'ADM',
    'superadministrador': 'ADM',
    'coordinador': 'COO',
    'delegado municipal': 'DLM',
    'operador': 'OPE',
    'consultor': 'CON',
    'cliente': 'CLI',
    'delegación global': 'DGL',
    'delegacion global': 'DGL',
}


def obtener_prefijo_codigo_rol(rol_nombre):
    import unicodedata
    norm = ' '.join((rol_nombre or '').strip().lower().split())
    if norm in ROLE_CODE_PREFIX_MAP:
        return ROLE_CODE_PREFIX_MAP[norm]
    ascii_txt = ''.join(
        c for c in unicodedata.normalize('NFKD', norm)
        if not unicodedata.combining(c) and c.isalpha()
    ).upper()
    return ascii_txt[:3] if len(ascii_txt) >= 3 else 'FUN'


class Funcionario(BaseModel):
    TRATAMIENTO_CHOICES = [
        ('masculino', 'Estimado'),
        ('femenino', 'Estimada'),
        ('neutral', 'Estimado/a'),
    ]

    user = models.OneToOneField(User, on_delete=models.CASCADE, related_name='funcionario')
    codigo = models.CharField(max_length=20, unique=True, null=True, blank=True)
    identificador_institucional = models.CharField(max_length=20, unique=True)
    rut = models.CharField(max_length=20, null=True, blank=True)
    primer_nombre = models.CharField(max_length=50, blank=True, default='')
    segundo_nombre = models.CharField(max_length=50, blank=True, default='')
    apellido_paterno = models.CharField(max_length=50, blank=True, default='')
    apellido_materno = models.CharField(max_length=50, blank=True, default='')
    delegacion = models.ForeignKey(Delegacion, on_delete=models.RESTRICT, null=True, blank=True)
    estado = models.CharField(max_length=20, default='Activo')
    debe_cambiar_contrasena = models.BooleanField(default=False)
    foto = models.ImageField(upload_to='perfiles/', null=True, blank=True)
    telefono = models.CharField(max_length=20, null=True, blank=True, verbose_name='Teléfono de contacto')
    tratamiento = models.CharField(
        max_length=10,
        choices=TRATAMIENTO_CHOICES,
        default='neutral',
        verbose_name='Tratamiento del saludo',
    )

    def _prefijo_rol(self, rol_nombre=None):
        nom = rol_nombre if rol_nombre is not None else (self.get_rol_nombre(default='') if self.pk else '')
        return obtener_prefijo_codigo_rol(nom)

    def asignar_codigo_por_rol(self, rol_nombre=None, save=True):
        import re
        from core.models import generar_codigo_secuencial
        prefijo = self._prefijo_rol(rol_nombre)
        if self.codigo and re.match(rf'^{prefijo}\d{{3}}$', self.codigo):
            return self.codigo
        qs = Funcionario.all_objects.exclude(pk=self.pk) if self.pk else Funcionario.all_objects.all()
        nuevo = generar_codigo_secuencial(Funcionario, prefijo, pad=3, queryset=qs)
        self.codigo = nuevo
        if save and self.pk:
            Funcionario.all_objects.filter(pk=self.pk).update(codigo=nuevo)
        return nuevo

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        prefijo = self._prefijo_rol() if self.id else 'FUN'
        return f"{prefijo}{self.id:03d}" if self.id else "FUN001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            prefijo = self._prefijo_rol() if self.pk else 'FUN'
            self.codigo = generar_codigo_secuencial(Funcionario, prefijo, pad=3)
        super().save(*args, **kwargs)

    def get_rol_nombre(self, default='Funcionario Municipal'):
        for fr in self.funcionariorol_set.select_related('rol').all():
            if fr.rol_id and fr.rol:
                return fr.rol.nombre_rol
        return default

    def get_partes_nombre(self):
        from core.utils import separar_nombre_usuario
        if self.primer_nombre or self.apellido_paterno:
            return (
                self.primer_nombre,
                self.segundo_nombre,
                self.apellido_paterno,
                self.apellido_materno,
            )
        return separar_nombre_usuario(self.user.first_name, self.user.last_name)

    def get_nombre_corto(self):
        pn, _sn, ap, _am = self.get_partes_nombre()
        return ' '.join(p for p in (pn, ap) if p).strip() or self.user.username

    def get_nombre_completo(self):
        from core.utils import construir_nombre_completo
        pn, sn, ap, am = self.get_partes_nombre()
        return construir_nombre_completo(pn, sn, ap, am) or self.user.first_name or self.user.username

    def get_foto_url(self):
        if self.foto and hasattr(self.foto, 'url'):
            return self.foto.url
        return None

    def get_rut(self):
        if self.rut:
            return self.rut
        from activities.models import Vecino
        from core.utils import validar_rut
        if self.identificador_institucional and self.identificador_institucional.startswith('VEC-'):
            raw = self.identificador_institucional[4:]
            ok, fmt = validar_rut(raw)
            if ok:
                return fmt
        vec = Vecino.objects.filter(rut=self.user.username).first()
        return vec.rut if vec else ''

    def __str__(self):
        return f"{self.user.username} - {self.identificador_institucional}"

    class Meta:
        db_table = 'accounts_staff'
        verbose_name = "Staff Member"
        verbose_name_plural = "Staff"

class Rol(BaseModel):
    codigo = models.CharField(max_length=20, null=True, blank=True)
    nombre_rol = models.CharField(max_length=50)
    descripcion = models.TextField(null=True, blank=True)
    alcance = models.CharField(max_length=50, default='Delegación')
    estado = models.CharField(max_length=20, default='Activo')
    permisos = models.TextField(null=True, blank=True)

    def get_codigo(self):
        if self.codigo:
            return self.codigo
        return f"ROL{self.id:03d}" if self.id else "ROL001"

    def save(self, *args, **kwargs):
        if not self.codigo:
            from core.models import generar_codigo_secuencial
            self.codigo = generar_codigo_secuencial(Rol, 'ROL', pad=3)
        super().save(*args, **kwargs)

    def __str__(self):
        return self.nombre_rol

    class Meta:
        db_table = 'accounts_role'
        verbose_name = "Role"
        verbose_name_plural = "Roles"

class FuncionarioRol(BaseModel):
    funcionario = models.ForeignKey(Funcionario, on_delete=models.CASCADE)
    rol = models.ForeignKey(Rol, on_delete=models.CASCADE)

    def save(self, *args, **kwargs):
        super().save(*args, **kwargs)
        if self.deleted_at is None and self.funcionario_id and self.rol_id and self.rol:
            self.funcionario.asignar_codigo_por_rol(self.rol.nombre_rol, save=True)

    class Meta:
        db_table = 'accounts_staff_role'
        verbose_name = "Staff Role"
        verbose_name_plural = "Staff Roles"
        unique_together = ('funcionario', 'rol')