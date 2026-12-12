from django.db import models
from django.utils import timezone

class SoftDeleteQuerySet(models.QuerySet):
    def delete(self):
        return super().update(deleted_at=timezone.now())

    def hard_delete(self):
        return super().delete()

    def active(self):
        return self.filter(deleted_at__isnull=True)

    def deleted(self):
        return self.filter(deleted_at__isnull=False)

class SoftDeleteManager(models.Manager):
    def get_queryset(self):
        return SoftDeleteQuerySet(self.model, using=self._db).filter(deleted_at__isnull=True)

def generar_codigo_secuencial(model_cls, prefix, pad=4, queryset=None):
    """Genera el siguiente código secuencial único con formato `PREF-0001`."""
    qs = queryset if queryset is not None else model_cls.all_objects.all()
    usados = {
        (c or '').strip().upper()
        for c in qs.values_list('codigo', flat=True)
    }
    n = qs.count() + 1
    while True:
        cand = f"{prefix}{n:0{pad}d}"
        if cand.upper() not in usados:
            return cand
        n += 1


class BaseModel(models.Model):
    created_at = models.DateTimeField(auto_now_add=True)
    updated_at = models.DateTimeField(auto_now=True)
    deleted_at = models.DateTimeField(null=True, blank=True)

    objects = SoftDeleteManager()
    all_objects = models.Manager()

    def delete(self, using=None, keep_parents=False):
        self.deleted_at = timezone.now()
        self.save()

    def hard_delete(self):
        super().delete()

    class Meta:
        abstract = True
