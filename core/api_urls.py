from django.urls import path
from core import api_mobile

urlpatterns = [
    # 1. Login, Sesión y Recuperación de Contraseña
    path('auth/login/', api_mobile.api_mobile_login, name='api_mobile_login'),
    path('auth/me/', api_mobile.api_mobile_me, name='api_mobile_me'),
    path('auth/cambiar-contrasena/', api_mobile.api_mobile_cambiar_contrasena, name='api_mobile_cambiar_contrasena'),
    path('auth/recuperar-contrasena/', api_mobile.api_mobile_recuperar_contrasena, name='api_mobile_recuperar_contrasena'),
    path('auth/validar-codigo/', api_mobile.api_mobile_validar_codigo, name='api_mobile_validar_codigo'),
    path('auth/nueva-contrasena/', api_mobile.api_mobile_nueva_contrasena, name='api_mobile_nueva_contrasena'),
    path('auth/perfil/datos/', api_mobile.api_mobile_perfil_datos, name='api_mobile_perfil_datos'),
    path('auth/perfil/foto/', api_mobile.api_mobile_perfil_foto, name='api_mobile_perfil_foto'),
    path('auth/perfil/password/', api_mobile.api_mobile_perfil_password, name='api_mobile_perfil_password'),

    # 2. Tubo de Compromisos (Completo + Validación de Evidencias)
    path('tubo/', api_mobile.api_mobile_tubo_list, name='api_mobile_tubo_list'),
    path('tubo/sector/crear/', api_mobile.api_mobile_tubo_crear_sector, name='api_mobile_tubo_crear_sector'),
    path('tubo/sector/<int:compromiso_id>/editar/', api_mobile.api_mobile_tubo_editar_sector, name='api_mobile_tubo_editar_sector'),
    path('tubo/sector/<int:compromiso_id>/eliminar/', api_mobile.api_mobile_tubo_eliminar_sector, name='api_mobile_tubo_eliminar_sector'),
    path('tubo/<str:tipo>/<int:obj_id>/cambiar-estado/', api_mobile.api_mobile_tubo_cambiar_estado, name='api_mobile_tubo_cambiar_estado'),
    path('tubo/<str:tipo>/<int:obj_id>/evidencia/', api_mobile.api_mobile_tubo_subir_evidencia, name='api_mobile_tubo_subir_evidencia'),
    path('tubo/<str:tipo>/<int:obj_id>/validar-evidencia/', api_mobile.api_mobile_tubo_validar_evidencia, name='api_mobile_tubo_validar_evidencia'),

    # 3. Reportes y Desempeño
    path('reportes/', api_mobile.api_mobile_reportes, name='api_mobile_reportes'),
]
