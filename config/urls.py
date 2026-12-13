from django.contrib import admin
from django.urls import path, include
from django.conf import settings
from django.conf.urls.static import static
from core import views, api_mobile

urlpatterns = [
    path('admin/', admin.site.urls),
    
    # Auth Flow
    path('login/', views.login_view, name='login'),
    path('accounts/login/', views.login_view, name='accounts_login'),
    path('logout/', views.logout_view, name='logout'),
    path('recuperar-contrasena/', views.recuperar_contrasena_view, name='recuperar_contrasena'),
    path('reenviar-codigo/', views.reenviar_codigo_view, name='reenviar_codigo'),
    path('validar-codigo/', views.validar_codigo_view, name='validar_codigo'),
    path('nueva-contrasena/', views.nueva_contrasena_view, name='nueva_contrasena'),
    path('cambiar-contrasena-inicial/', views.cambiar_contrasena_inicial_view, name='cambiar_contrasena_inicial'),
    path('perfil/', views.perfil_usuario, name='perfil_usuario'),

    # Portal Ciudadano / Cliente (Evaluación Sumativa 3)
    path('portal-cliente/', views.portal_cliente, name='portal_cliente'),
    path('portal-cliente/atenciones/<int:atencion_id>/', views.portal_cliente_detalle, name='portal_cliente_detalle'),

    # WebSocket Real-Time Chat & Monitoring
    path('chat/', include('websocket.urls')),

    # Contexto y APIs
    path('gestion/cambiar-delegacion/<int:del_id>/', views.cambiar_delegacion_view, name='cambiar_delegacion'),
    path('gestion/api/subatenciones/<int:tipo_id>/', views.api_subatenciones, name='api_subatenciones'),
    path('gestion/api/sectores/<int:delegacion_id>/', views.api_sectores_por_delegacion, name='api_sectores'),
    path('gestion/api/vecino-por-rut/', views.api_buscar_vecino_por_rut, name='api_buscar_vecino_por_rut'),
    path('gestion/api/sync-version/', api_mobile.api_web_sync_version, name='api_web_sync_version'),

    # Inicio
    path('', views.gestion_inicio, name='gestion_inicio'),
    path('gestion/', views.gestion_inicio, name='gestion_inicio_alt'),

    # Mantenedores (PDF Wireframes)
    # 1. Delegaciones Municipales
    path('gestion/delegaciones/', views.gestion_delegaciones, name='gestion_delegaciones'),
    path('gestion/delegaciones/<int:del_id>/editar/', views.gestion_delegaciones_editar, name='gestion_delegaciones_editar'),
    path('gestion/delegaciones/<int:del_id>/eliminar/', views.gestion_delegaciones_eliminar, name='gestion_delegaciones_eliminar'),

    # 2. Usuarios
    path('gestion/usuarios/', views.gestion_usuarios, name='gestion_usuarios'),
    path('gestion/usuarios/<int:user_id>/editar/', views.gestion_usuarios_editar, name='gestion_usuarios_editar'),
    path('gestion/usuarios/<int:user_id>/eliminar/', views.gestion_usuarios_eliminar, name='gestion_usuarios_eliminar'),

    # 3. Roles
    path('gestion/roles/', views.gestion_roles, name='gestion_roles'),
    path('gestion/roles/<int:rol_id>/editar/', views.gestion_roles_editar, name='gestion_roles_editar'),
    path('gestion/roles/<int:rol_id>/eliminar/', views.gestion_roles_eliminar, name='gestion_roles_eliminar'),

    # 4. Metas
    path('gestion/metas/', views.gestion_metas, name='gestion_metas'),
    path('gestion/metas/<int:item_id>/editar/', views.gestion_metas_editar, name='gestion_metas_editar'),
    path('gestion/metas/<int:item_id>/eliminar/', views.gestion_metas_eliminar, name='gestion_metas_eliminar'),

    # 5. Tipo de Atención
    path('gestion/tipo-atencion/', views.gestion_tipo_atencion, name='gestion_tipo_atencion'),
    path('gestion/tipo-atencion/<int:tipo_id>/editar/', views.gestion_tipo_atencion_editar, name='gestion_tipo_atencion_editar'),
    path('gestion/tipo-atencion/<int:tipo_id>/eliminar/', views.gestion_tipo_atencion_eliminar, name='gestion_tipo_atencion_eliminar'),

    # 6. Sub Atención
    path('gestion/sub-atencion/', views.gestion_sub_atencion, name='gestion_sub_atencion'),
    path('gestion/sub-atencion/<int:sub_id>/editar/', views.gestion_sub_atencion_editar, name='gestion_sub_atencion_editar'),
    path('gestion/sub-atencion/<int:sub_id>/eliminar/', views.gestion_sub_atencion_eliminar, name='gestion_sub_atencion_eliminar'),

    # 6b. Áreas / Personas / Cuadrillas de Apoyo
    path('gestion/areas-apoyo/', views.gestion_areas_apoyo, name='gestion_areas_apoyo'),
    path('gestion/areas-apoyo/<int:area_id>/editar/', views.gestion_areas_apoyo_editar, name='gestion_areas_apoyo_editar'),
    path('gestion/areas-apoyo/<int:area_id>/eliminar/', views.gestion_areas_apoyo_eliminar, name='gestion_areas_apoyo_eliminar'),

    # 7. Atenciones
    path('gestion/atenciones/', views.gestion_atenciones, name='gestion_atenciones'),
    path('gestion/api/atenciones-pendientes/', views.api_atenciones_pendientes, name='api_atenciones_pendientes'),
    path('gestion/atenciones/<int:atencion_id>/editar/', views.gestion_atenciones_editar, name='gestion_atenciones_editar'),
    path('gestion/atenciones/<int:atencion_id>/eliminar/', views.gestion_atenciones_eliminar, name='gestion_atenciones_eliminar'),
    path('gestion/atenciones/<int:atencion_id>/estado/', views.gestion_atenciones_estado, name='gestion_atenciones_estado'),
    path('gestion/atenciones/<int:atencion_id>/validar-evidencia/', views.gestion_atenciones_validar_evidencia, name='gestion_atenciones_validar_evidencia'),
    path('gestion/atenciones/<int:atencion_id>/evidencia/', views.gestion_atenciones_subir_evidencia, name='gestion_atenciones_subir_evidencia'),
    path('gestion/evidencias/<int:actividad_id>/validar/', views.gestion_evidencias_validar, name='gestion_evidencias_validar'),
    path('gestion/metas/<int:meta_id>/simular-evidencia/', views.gestion_metas_simular_evidencia, name='gestion_metas_simular_evidencia'),

    # 8. Vecinos CRUD
    path('gestion/vecinos/', views.gestion_vecinos, name='gestion_vecinos'),
    path('gestion/vecinos/<int:vecino_id>/editar/', views.gestion_vecinos_editar, name='gestion_vecinos_editar'),
    path('gestion/vecinos/<int:vecino_id>/eliminar/', views.gestion_vecinos_eliminar, name='gestion_vecinos_eliminar'),

    # 10. Organizaciones Comunitarias / JJVV (Coherencia Excel JJVV)
    path('gestion/organizaciones/', views.gestion_organizaciones, name='gestion_organizaciones'),
    path('gestion/organizaciones/<int:org_id>/editar/', views.gestion_organizaciones_editar, name='gestion_organizaciones_editar'),
    path('gestion/organizaciones/<int:org_id>/eliminar/', views.gestion_organizaciones_eliminar, name='gestion_organizaciones_eliminar'),

    # 11. Sectores / Territorios CRUD
    path('gestion/sectores/', views.gestion_sectores, name='gestion_sectores'),
    path('gestion/sectores/<int:sector_id>/editar/', views.gestion_sectores_editar, name='gestion_sectores_editar'),
    path('gestion/sectores/<int:sector_id>/eliminar/', views.gestion_sectores_eliminar, name='gestion_sectores_eliminar'),

    # Legacy routes
    path('gestion/funcionarios/', views.gestion_funcionarios, name='gestion_funcionarios'),
    path('gestion/funcionarios/<int:funcionario_id>/editar/', views.gestion_funcionarios_editar, name='gestion_funcionarios_editar'),
    path('gestion/funcionarios/<int:funcionario_id>/eliminar/', views.gestion_funcionarios_eliminar, name='gestion_funcionarios_eliminar'),

    path('gestion/actividades/', views.gestion_actividades, name='gestion_actividades'),
    path('gestion/actividades/<int:actividad_id>/editar/', views.gestion_actividades_editar, name='gestion_actividades_editar'),
    path('gestion/actividades/<int:actividad_id>/eliminar/', views.gestion_actividades_eliminar, name='gestion_actividades_eliminar'),

    path('gestion/agenda/', views.gestion_agenda, name='gestion_agenda'),
    path('gestion/agenda/<int:compromiso_id>/editar/', views.gestion_agenda_editar, name='gestion_agenda_editar'),
    path('gestion/agenda/<int:compromiso_id>/eliminar/', views.gestion_agenda_eliminar, name='gestion_agenda_eliminar'),

    path('gestion/configuracion/', views.gestion_configuracion, name='gestion_configuracion'),
    path('gestion/configuracion/<int:meta_id>/editar/', views.gestion_configuracion_editar, name='gestion_configuracion_editar'),
    path('gestion/configuracion/<int:meta_id>/eliminar/', views.gestion_configuracion_eliminar, name='gestion_configuracion_eliminar'),

    path('gestion/reportes/', views.gestion_reportes, name='gestion_reportes'),
    path('gestion/reportes/ajustes/', views.gestion_ajuste_desempenio, name='gestion_ajuste_desempenio'),

    # 15. Módulo Tubo SGR de Trabajo (Matriz Excel)
    path('gestion/tubo/', views.gestion_tubo, name='gestion_tubo'),
    path('gestion/tubo/<int:atencion_id>/cambiar-estado/', views.gestion_tubo_cambiar_estado, name='gestion_tubo_cambiar_estado'),
    path('gestion/tubo/sector/<int:compromiso_id>/cambiar-estado/', views.gestion_tubo_sector_cambiar_estado, name='gestion_tubo_sector_cambiar_estado'),
    path('gestion/tubo/sector/<int:compromiso_id>/editar/', views.gestion_tubo_sector_editar, name='gestion_tubo_sector_editar'),
    path('gestion/tubo/sector/<int:compromiso_id>/validar-evidencia/', views.gestion_tubo_sector_validar_evidencia, name='gestion_tubo_sector_validar_evidencia'),
    path('gestion/tubo/sector/<int:compromiso_id>/evidencia/', views.gestion_tubo_sector_subir_evidencia, name='gestion_tubo_sector_subir_evidencia'),
    path('gestion/tubo/sector/<int:compromiso_id>/eliminar/', views.gestion_tubo_sector_eliminar, name='gestion_tubo_sector_eliminar'),

    # 16. Felicitaciones y Reclamos (Gestión Territorial conectado a Reportes)
    path('gestion/felicitaciones-reclamos/', views.gestion_felicitaciones_reclamos, name='gestion_felicitaciones_reclamos'),
    path('gestion/felicitaciones-reclamos/<int:reg_id>/editar/', views.gestion_felicitaciones_reclamos_editar, name='gestion_felicitaciones_reclamos_editar'),
    path('gestion/felicitaciones-reclamos/<int:reg_id>/eliminar/', views.gestion_felicitaciones_reclamos_eliminar, name='gestion_felicitaciones_reclamos_eliminar'),

    # 17. Importación masiva desde Excel (.xlsx) y plantillas
    path('gestion/importar/<str:modulo>/', views.gestion_importar_excel, name='gestion_importar_excel'),
    path('gestion/importar/<str:modulo>/plantilla/', views.gestion_importar_plantilla_excel, name='gestion_importar_plantilla_excel'),
]

from django.views.static import serve
from django.urls import re_path

urlpatterns += [
    re_path(r'^media/(?P<path>.*)$', serve, {'document_root': settings.MEDIA_ROOT}),
]

# Custom Error Handlers (Evaluación Sumativa 3)
handler400 = 'core.views.error_400'
handler403 = 'core.views.error_403'
handler404 = 'core.views.error_404'
handler500 = 'core.views.error_500'

# Módulo independiente Tubo de Cartas / Oficina de Partes.
urlpatterns += [
    path('gestion/tubo-cartas/', include('cartas.urls')),
    # API REST JSON v1 para la app móvil Android SGR
    path('api/v1/', include('core.api_urls')),
]
