import datetime
from io import BytesIO
import re
from tempfile import TemporaryDirectory

from django.contrib.auth.models import User
from django.core import mail
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client, RequestFactory, TestCase, override_settings
from django.urls import reverse
from django.utils import timezone
from PIL import Image

from accounts.models import Delegacion, Funcionario, FuncionarioRol, Rol, Sector
from activities.models import Actividad, AtencionCiudadana, Evidencia, OrganizacionComunitaria, ValidacionEvidencia, Vecino
from agenda.models import CompromisoAgenda
from configuration.models import ItemMedicion, Periodo, SubAtencion, TipoAtencion
from core.utils import build_accent_query
from core.views import _apply_list_ordering, _get_page_size, _validate_password


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class LoginAndRecoveryTests(TestCase):
    def setUp(self):
        self.user = User.objects.create_user(
            username='funcionario',
            email='funcionario@example.test',
            password='Prueba123!',
        )

    def test_login_accepts_username_and_email(self):
        for identifier in ('funcionario', 'funcionario@example.test'):
            response = self.client.post(reverse('login'), {
                'username': identifier,
                'password': 'Prueba123!',
            })
            self.assertEqual(response.status_code, 302)
            self.assertEqual(
                str(self.client.session['_auth_user_id']),
                str(self.user.id),
            )
            self.client.post(reverse('logout'))

    def test_csrf_protected_login_accepts_both_username_and_email(self):
        for identifier in ('funcionario', 'funcionario@example.test'):
            client = Client(enforce_csrf_checks=True)
            login_page = client.get(reverse('login'))
            token_match = re.search(
                rb'name="csrfmiddlewaretoken" value="([^"]+)"',
                login_page.content,
            )
            self.assertIsNotNone(token_match)

            response = client.post(reverse('login'), {
                'username': identifier,
                'password': 'Prueba123!',
                'csrfmiddlewaretoken': token_match.group(1).decode(),
            })

            self.assertEqual(response.status_code, 302)

    def test_login_password_uses_hold_to_reveal_eye_icon(self):
        login_page = self.client.get(reverse('login'))
        self.assertEqual(login_page.status_code, 200)
        self.assertContains(login_page, 'id="toggle-login-pass"')
        self.assertContains(login_page, 'data-lucide="eye"')
        self.assertNotContains(login_page, '>Mostrar<')

    def test_recovery_sends_code_only_to_registered_email(self):
        response = self.client.post(reverse('recuperar_contrasena'), {
            'email': 'FUNCIONARIO@example.test',
        })

        self.assertRedirects(response, reverse('validar_codigo'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, [self.user.email])
        self.assertIn(self.client.session['recovery_code'], mail.outbox[0].body)
        self.assertEqual(self.client.session['recovery_user_id'], self.user.id)

    def test_unknown_email_is_not_sent_a_recovery_code(self):
        response = self.client.post(reverse('recuperar_contrasena'), {
            'email': 'unknown@example.test',
        })

        self.assertRedirects(response, reverse('validar_codigo'), fetch_redirect_response=False)
        self.assertEqual(mail.outbox, [])
        self.assertNotIn('recovery_code', self.client.session)
        self.assertNotIn('recovery_user_id', self.client.session)

    def test_resend_delivers_a_new_email(self):
        self.client.post(reverse('recuperar_contrasena'), {
            'email': self.user.email,
        })
        session = self.client.session
        session['recovery_resend_allowed'] = 0
        session.save()

        response = self.client.get(reverse('reenviar_codigo'))

        self.assertRedirects(response, reverse('validar_codigo'), fetch_redirect_response=False)
        self.assertEqual(len(mail.outbox), 2)

    def test_password_recovery_also_completes_forced_password_change(self):
        funcionario = Funcionario.objects.create(
            user=self.user,
            identificador_institucional='RECOVERY-001',
            debe_cambiar_contrasena=True,
        )
        session = self.client.session
        session['recovery_verified'] = True
        session['recovery_email'] = self.user.email
        session['recovery_user_id'] = self.user.id
        session.save()

        response = self.client.post(reverse('nueva_contrasena'), {
            'nueva_contrasena': 'ClaveNueva123!',
            'confirmar_contrasena': 'ClaveNueva123!',
        })

        self.assertRedirects(
            response,
            reverse('login'),
            fetch_redirect_response=False,
        )
        funcionario.refresh_from_db()
        self.assertFalse(funcionario.debe_cambiar_contrasena)


class SearchAndOrderingTests(TestCase):
    def test_accent_search_matches_names_with_or_without_accents(self):
        user = User.objects.create_user(
            username='jose',
            first_name='José',
            password='Prueba123!',
        )

        self.assertTrue(
            User.objects.filter(build_accent_query(['first_name'], 'jose')).filter(
                id=user.id
            ).exists()
        )
        self.assertTrue(
            User.objects.filter(build_accent_query(['first_name'], 'josé')).filter(
                id=user.id
            ).exists()
        )

    def test_ordering_uses_only_allowed_fields_and_defaults_when_invalid(self):
        User.objects.create_user(username='zeta', password='Prueba123!')
        User.objects.create_user(username='alfa', password='Prueba123!')
        options = [('username', 'Nombre'), ('-username', 'Nombre descendente')]

        request = RequestFactory().get('/?orden=-username')
        queryset, ordering = _apply_list_ordering(
            User.objects.all(), request, options, 'username'
        )
        self.assertEqual(ordering, '-username')
        self.assertEqual(list(queryset.values_list('username', flat=True)), ['zeta', 'alfa'])

        request = RequestFactory().get('/?orden=password')
        _queryset, ordering = _apply_list_ordering(
            User.objects.all(), request, options, 'username'
        )
        self.assertEqual(ordering, 'username')

    def test_page_size_accepts_only_five_fifteen_or_thirty(self):
        for requested_size, expected_size in (
            ('5', 5),
            ('15', 15),
            ('30', 30),
            ('10', 15),
            ('invalid', 15),
        ):
            request = RequestFactory().get('/', {'page_size': requested_size})
            self.assertEqual(_get_page_size(request), expected_size)

    def test_page_size_persists_in_session_on_refresh(self):
        """Clase 10 (Evidencia Esperada): Elegir 30, refrescar sin page_size y verificar que la sesión conserva 30."""
        # 1. Petición GET con page_size=30
        request1 = RequestFactory().get('/?page_size=30')
        request1.session = {}
        size1 = _get_page_size(request1, 'test_page_size')
        self.assertEqual(size1, 30)
        self.assertEqual(request1.session.get('test_page_size'), 30)

        # 2. Refrescar / siguiente petición sin parámetro page_size en URL
        request2 = RequestFactory().get('/')
        request2.session = request1.session  # conserva la misma sesión
        size2 = _get_page_size(request2, 'test_page_size')
        self.assertEqual(size2, 30)  # La sesión recuerda 30


@override_settings(EMAIL_BACKEND='django.core.mail.backends.locmem.EmailBackend')
class UserManagementTests(TestCase):
    def setUp(self):
        self.admin = User.objects.create_superuser(
            username='admin',
            email='admin@example.test',
            password='Admin1234!',
        )
        self.admin_role = Rol.objects.create(
            nombre_rol='Administrador',
            alcance='Autorizado',
            estado='Activo',
        )

    def test_admin_can_create_unassigned_admin_with_temporary_password(self):
        self.client.force_login(self.admin)

        response = self.client.post(reverse('gestion_usuarios'), {
            'primer_nombre': 'María',
            'segundo_nombre': 'Isabel',
            'apellido_paterno': 'González',
            'apellido_materno': 'Rojas',
            'rut': '12.345.678-5',
            'correo': 'usuario@example.test',
            'rol_id': str(self.admin_role.id),
            'estado': 'Activo',
            'delegacion_id': '',
        })

        self.assertRedirects(
            response,
            reverse('gestion_usuarios'),
            fetch_redirect_response=False,
        )
        created_user = User.objects.get(username='mgonzalez')
        self.assertEqual(created_user.first_name, 'María Isabel González Rojas')
        funcionario = Funcionario.objects.get(user=created_user)
        self.assertEqual(funcionario.rut, '12.345.678-5')
        self.assertEqual(funcionario.primer_nombre, 'María')
        self.assertEqual(funcionario.segundo_nombre, 'Isabel')
        self.assertEqual(funcionario.apellido_paterno, 'González')
        self.assertEqual(funcionario.apellido_materno, 'Rojas')
        self.assertTrue(funcionario.debe_cambiar_contrasena)
        self.assertEqual(len(mail.outbox), 1)
        self.assertEqual(mail.outbox[0].to, ['usuario@example.test'])
        self.assertIn('mgonzalez', mail.outbox[0].body)
        pw_match = re.search(r'Contraseña provisoria:\s*(\S+)', mail.outbox[0].body)
        self.assertIsNotNone(pw_match)
        provisional_pw = pw_match.group(1)
        self.assertIsNone(_validate_password(provisional_pw))
        self.assertTrue(created_user.check_password(provisional_pw))
        self.assertTrue(funcionario.funcionariorol_set.filter(rol=self.admin_role).exists())
        self.assertIsNone(funcionario.delegacion)
        list_response = self.client.get(
            reverse('gestion_usuarios'),
            {'page_size': '30'},
        )
        self.assertContains(list_response, 'mgonzalez')
        self.assertContains(list_response, 'Funcionarios del sistema')
        self.assertContains(list_response, 'name="rut"')
        self.assertNotContains(list_response, 'Se generará como inicial + apellido paterno')
        self.assertContains(list_response, 'id="ver-usuario"')
        self.assertContains(list_response, 'id="ver-rut"')
        self.assertEqual(
            list_response.context['page_obj'].paginator.per_page,
            30,
        )

        # Rechazar creación de funcionario sin RUT o con RUT duplicado
        self.client.post(reverse('gestion_usuarios'), {
            'primer_nombre': 'Sin',
            'apellido_paterno': 'Rut',
            'correo': 'sinrut@example.test',
            'rol_id': str(self.admin_role.id),
            'estado': 'Activo',
        })
        self.assertFalse(User.objects.filter(username='srut').exists())

        # Colisión de inicial + apellido paterno genera sufijo numérico automático (mgonzalez2)
        self.client.post(reverse('gestion_usuarios'), {
            'primer_nombre': 'Marcos',
            'apellido_paterno': 'González',
            'rut': '15.444.333-9',
            'correo': 'mgonzalez2@example.test',
            'rol_id': str(self.admin_role.id),
            'estado': 'Activo',
            'delegacion_id': '',
        })
        self.assertTrue(User.objects.filter(username='mgonzalez2').exists())

        # El funcionario puede iniciar sesión tanto con su usuario automático como con su correo
        self.client.logout()
        for ident in ('mgonzalez', 'usuario@example.test'):
            resp_login = self.client.post(reverse('login'), {
                'username': ident,
                'password': provisional_pw,
            })
            self.assertEqual(resp_login.status_code, 302)
            self.assertEqual(str(self.client.session['_auth_user_id']), str(created_user.id))
            self.client.post(reverse('logout'))

    def test_first_login_requires_password_change_and_clears_flag(self):
        user = User.objects.create_user(
            username='primer_ingreso',
            password='User1234!',
        )
        funcionario = Funcionario.objects.create(
            user=user,
            identificador_institucional='USR-FIRST',
            debe_cambiar_contrasena=True,
        )
        self.client.force_login(user)

        protected_response = self.client.get(reverse('gestion_usuarios'))
        self.assertRedirects(
            protected_response,
            reverse('cambiar_contrasena_inicial'),
            fetch_redirect_response=False,
        )
        self.assertEqual(
            self.client.get(reverse('cambiar_contrasena_inicial')).status_code,
            200,
        )

        response = self.client.post(reverse('cambiar_contrasena_inicial'), {
            'nueva_contrasena': 'MiNuevaClave123!',
            'confirmar_contrasena': 'MiNuevaClave123!',
        })

        self.assertRedirects(
            response,
            reverse('gestion_inicio'),
            fetch_redirect_response=False,
        )
        funcionario.refresh_from_db()
        user.refresh_from_db()
        self.assertFalse(funcionario.debe_cambiar_contrasena)
        self.assertTrue(user.check_password('MiNuevaClave123!'))
        post_change_response = self.client.get(reverse('gestion_usuarios'))
        self.assertRedirects(
            post_change_response,
            reverse('gestion_inicio'),
            fetch_redirect_response=False,
        )


class ActivityEvidenceUploadTests(TestCase):
    def test_evidence_is_added_after_attention_and_requires_before_and_after_to_approve(self):
        user = User.objects.create_superuser(
            username='administrador',
            email='admin@example.test',
            password='Prueba123!',
        )
        delegacion = Delegacion.objects.create(nombre='Centro')
        funcionario = Funcionario.objects.create(
            user=user,
            identificador_institucional='FUNC-001',
            delegacion=delegacion,
        )
        periodo = Periodo.objects.create(
            fecha_inicio='2026-01-01',
            fecha_termino='2026-12-31',
            dias_computables=365,
        )
        item = ItemMedicion.objects.create(nombre_item='Actividad comunitaria')
        tipo = TipoAtencion.objects.create(nombre='Asistencia')
        sub_atencion = SubAtencion.objects.create(
            nombre='Apoyo',
            tipo_atencion=tipo,
        )
        actividad = Actividad.objects.create(
            fecha_actividad='2026-10-15',
            descripcion_solicitud='Trabajo solicitado',
            accion_ejecutada='Trabajo completado',
            funcionario=funcionario,
            item=item,
            periodo=periodo,
        )
        atencion = AtencionCiudadana.objects.create(
            solicitante='Vecino de prueba',
            delegacion=delegacion,
            tipo_atencion=tipo,
            sub_atencion=sub_atencion,
            descripcion='Solicitud de prueba',
            usuario_responsable=user,
            actividad=actividad,
        )
        self.client.force_login(user)

        image_content = BytesIO()
        Image.new('RGB', (1, 1), color='red').save(image_content, format='PNG')

        with TemporaryDirectory() as media_root:
            with override_settings(MEDIA_ROOT=media_root):
                self.assertFalse(Evidencia.objects.filter(actividad=actividad).exists())
                before_response = self.client.post(
                    reverse('gestion_atenciones_subir_evidencia', args=[atencion.id]),
                    {
                        'momento': 'antes',
                        'imagenes': [
                            SimpleUploadedFile(
                                'antes.png',
                                image_content.getvalue(),
                                content_type='image/png',
                            ),
                        ],
                        'archivos': [
                            SimpleUploadedFile(
                                'respaldo.txt',
                                b'Respaldo',
                                content_type='text/plain',
                            ),
                        ],
                    },
                )
                self.assertRedirects(
                    before_response,
                    reverse('gestion_atenciones'),
                    fetch_redirect_response=False,
                )
                self.assertEqual(Evidencia.objects.filter(actividad=actividad).count(), 2)
                self.assertRedirects(
                    self.client.post(
                        reverse('gestion_atenciones_validar_evidencia', args=[atencion.id]),
                        {'resultado_evidencia': 'Aprobado'},
                    ),
                    reverse('gestion_atenciones'),
                    fetch_redirect_response=False,
                )
                self.assertFalse(
                    ValidacionEvidencia.objects.filter(actividad=actividad).exists()
                )
                # Tampoco debe permitir rechazar si falta la evidencia del despues
                self.assertRedirects(
                    self.client.post(
                        reverse('gestion_atenciones_validar_evidencia', args=[atencion.id]),
                        {'resultado_evidencia': 'Rechazado'},
                    ),
                    reverse('gestion_atenciones'),
                    fetch_redirect_response=False,
                )
                self.assertFalse(
                    ValidacionEvidencia.objects.filter(actividad=actividad).exists()
                )

                after_response = self.client.post(
                    reverse('gestion_atenciones_subir_evidencia', args=[atencion.id]),
                    {
                        'momento': 'despues',
                        'imagenes': [
                            SimpleUploadedFile(
                                'despues.png',
                                image_content.getvalue(),
                                content_type='image/png',
                            ),
                        ],
                    },
                )
                self.assertRedirects(
                    after_response,
                    reverse('gestion_atenciones'),
                    fetch_redirect_response=False,
                )
                self.assertContains(
                    self.client.get(reverse('gestion_atenciones')),
                    'Antes del trabajo',
                )
                approval_response = self.client.post(
                    reverse('gestion_atenciones_validar_evidencia', args=[atencion.id]),
                    {'resultado_evidencia': 'Aprobado'},
                )
                self.assertRedirects(
                    approval_response,
                    reverse('gestion_atenciones'),
                    fetch_redirect_response=False,
                )
                self.assertEqual(
                    ValidacionEvidencia.objects.get(actividad=actividad).resultado,
                    'Aprobado',
                )


class AtencionCiudadanaEnhancementTests(TestCase):
    def setUp(self):
        self.creador = User.objects.create_user(
            username='creador_user',
            first_name='Carlos',
            last_name='Creador',
            email='creador@example.test',
            password='Prueba123!',
        )
        self.representante = User.objects.create_user(
            username='representante_user',
            first_name='Ana',
            last_name='Representante',
            email='rep@example.test',
            password='Prueba123!',
        )
        self.delegacion = Delegacion.objects.create(nombre='Delegación Las Compañías', estado='Activa')
        self.func_creador = Funcionario.objects.create(
            user=self.creador,
            identificador_institucional='FUNC-CR01',
            delegacion=self.delegacion,
            estado='Activo',
        )
        self.func_rep = Funcionario.objects.create(
            user=self.representante,
            identificador_institucional='FUNC-RP02',
            delegacion=self.delegacion,
            estado='Activo',
        )
        self.rol_delegado = Rol.objects.create(nombre_rol='Delegado', alcance='Delegación', estado='Activo')
        from accounts.models import FuncionarioRol
        FuncionarioRol.objects.create(funcionario=self.func_creador, rol=self.rol_delegado)
        self.tipo = TipoAtencion.objects.create(nombre='Social', estado='Activo')
        self.sub = SubAtencion.objects.create(nombre='Subvención', tipo_atencion=self.tipo, estado='Activa')

    def test_admin_dashboard_global_consolida_datos_de_todas_las_delegaciones(self):
        delegacion2 = Delegacion.objects.create(nombre='Delegación Centro', estado='Activa')
        user2 = User.objects.create_user(
            username='funcionario_centro',
            first_name='Luis',
            last_name='Centro',
            password='Prueba123!',
        )
        Funcionario.objects.create(
            user=user2,
            identificador_institucional='FUNC-CEN03',
            delegacion=delegacion2,
            estado='Activo',
        )
        AtencionCiudadana.objects.create(
            solicitante='Vecino Las Compañías',
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Atención registrada en la primera delegación.',
            usuario_responsable=self.creador,
            estado='Resuelta',
        )
        AtencionCiudadana.objects.create(
            solicitante='Vecino Centro',
            delegacion=delegacion2,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Atención registrada en la segunda delegación.',
            usuario_responsable=user2,
            estado='En proceso',
        )
        admin_user = User.objects.create_superuser(
            username='admin_dashboard',
            email='admin_dashboard@example.test',
            password='Prueba123!',
        )
        self.client.force_login(admin_user)

        global_response = self.client.get(reverse('gestion_inicio'))
        self.assertEqual(global_response.status_code, 200)
        self.assertTrue(global_response.context['es_admin_global'])
        self.assertEqual(global_response.context['total_atenciones_del'], 2)
        self.assertEqual(global_response.context['total_funcionarios_del'], 3)
        self.assertEqual(
            {atencion.delegacion_id for atencion in global_response.context['ultimas_atenciones']},
            {self.delegacion.id, delegacion2.id},
        )

        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()
        territorial_response = self.client.get(reverse('gestion_inicio'))
        self.assertFalse(territorial_response.context['es_admin_global'])
        self.assertEqual(territorial_response.context['total_atenciones_del'], 1)
        self.assertEqual(territorial_response.context['total_funcionarios_del'], 2)

    def test_vecinos_disponibles_se_limita_a_delegacion_activa_incluso_para_admin(self):
        delegacion2 = Delegacion.objects.create(nombre='Delegación Centro', estado='Activa')
        vecino1 = Vecino.objects.create(
            nombre='Vecina Las Compañías',
            rut='11.111.111-1',
            delegacion=self.delegacion,
            estado='Activo',
        )
        vecino2 = Vecino.objects.create(
            nombre='Vecino Centro',
            rut='22.222.222-2',
            delegacion=delegacion2,
            estado='Activo',
        )
        admin_user = User.objects.create_superuser(
            username='admin_vecinos',
            email='admin_vecinos@example.test',
            password='Prueba123!',
        )
        self.client.force_login(admin_user)

        global_response = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(list(global_response.context['vecinos']), [])

        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()
        response = self.client.get(reverse('gestion_atenciones'))
        vecino_ids = {vecino.id for vecino in response.context['vecinos']}
        self.assertIn(vecino1.id, vecino_ids)
        self.assertNotIn(vecino2.id, vecino_ids)

    def test_atencion_no_acepta_vecino_de_otra_delegacion(self):
        delegacion2 = Delegacion.objects.create(nombre='Delegación Centro', estado='Activa')
        vecino_externo = Vecino.objects.create(
            nombre='Vecino Centro',
            rut='33.333.333-3',
            delegacion=delegacion2,
            estado='Activo',
        )
        admin_user = User.objects.create_superuser(
            username='admin_atencion',
            email='admin_atencion@example.test',
            password='Prueba123!',
        )
        self.client.force_login(admin_user)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        response = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'existente',
            'solicitante': f'{vecino_externo.nombre} ({vecino_externo.rut})',
            'vecino_id': vecino_externo.id,
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'descripcion': 'Atención intentando vincular un vecino de otro territorio.',
        })

        self.assertRedirects(response, reverse('gestion_atenciones'))
        self.assertFalse(AtencionCiudadana.objects.exists())

    def test_creacion_con_nuevo_vecino_y_representante(self):
        self.client.force_login(self.creador)
        post_data = {
            'modo_vecino': 'nuevo',
            'nuevo_vecino_nombre': 'Pedro Vecino Nuevo',
            'nuevo_vecino_rut': '12.345.678-5',
            'nuevo_vecino_correo': 'pedro.vecino@example.test',
            'nuevo_vecino_telefono': '+56987654321',
            'nuevo_vecino_direccion': 'Pasaje Los Aromos 123',
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'responsable_id': self.representante.id,
            'descripcion': 'Vecino solicita mediación comunitaria por poda de árboles.',
        }
        response = self.client.post(reverse('gestion_atenciones'), post_data)
        self.assertRedirects(response, reverse('gestion_atenciones'))

        # 1. Verificar que el nuevo vecino fue creado en la BD
        vecino = Vecino.objects.filter(rut='12.345.678-5').first()
        self.assertIsNotNone(vecino)
        self.assertEqual(vecino.nombre, 'Pedro Vecino Nuevo')

        # 2. Verificar que la atención quedó vinculada al creador y al representante
        atencion = AtencionCiudadana.objects.filter(vecino=vecino).first()
        self.assertIsNotNone(atencion)
        self.assertEqual(atencion.creado_por, self.creador)
        self.assertEqual(atencion.usuario_responsable, self.representante)
        self.assertEqual(atencion.estado, 'Pendiente')

        # 3. Verificar que la vista de atenciones expone los contadores por estado
        page_response = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(page_response.status_code, 200)
        self.assertIn('total_registradas', page_response.context)
        self.assertIn('total_pendientes', page_response.context)
        self.assertIn('total_en_proceso', page_response.context)
        self.assertIn('total_vencidas', page_response.context)
        self.assertIn('total_resueltas', page_response.context)
        self.assertIn('total_canceladas', page_response.context)
        self.assertGreaterEqual(page_response.context['total_pendientes'], 1)

    def test_editar_atencion_permite_reasignar_encargado_en_la_delegacion(self):
        self.client.force_login(self.creador)
        tipo_nuevo = TipoAtencion.objects.create(nombre='Nuevo tipo', estado='Activo')
        sub_nueva = SubAtencion.objects.create(
            nombre='Nueva subatención',
            tipo_atencion=tipo_nuevo,
            estado='Activa',
        )
        atencion = AtencionCiudadana.objects.create(
            solicitante='Solicitante original',
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Descripción original',
            usuario_responsable=self.creador,
        )
        response_get = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(response_get.status_code, 200)
        self.assertContains(response_get, 'Vecino solicitante:')
        self.assertNotContains(response_get, 'Cambiar vecino')
        self.assertContains(response_get, 'at-edit-responsable')
        self.assertContains(response_get, 'max-w-4xl')

        response = self.client.post(reverse('gestion_atenciones_editar', args=[atencion.id]), {
            'descripcion': 'Descripción actualizada',
            'responsable_id': self.representante.id,
            'tipo_atencion_id': tipo_nuevo.id,
            'sub_atencion_id': sub_nueva.id,
        })

        self.assertRedirects(response, reverse('gestion_atenciones'))
        atencion.refresh_from_db()
        self.assertEqual(atencion.solicitante, 'Solicitante original')
        self.assertEqual(atencion.descripcion, 'Descripción actualizada')
        self.assertEqual(atencion.usuario_responsable, self.representante)
        self.assertEqual(atencion.tipo_atencion, self.tipo)
        self.assertEqual(atencion.sub_atencion, self.sub)
        if atencion.actividad_id:
            atencion.actividad.refresh_from_db()
            self.assertEqual(atencion.actividad.funcionario, self.func_rep)

    def test_editar_atencion_rechaza_encargado_de_otra_delegacion(self):
        otra_delegacion = Delegacion.objects.create(nombre='Delegación Centro', estado='Activa')
        usuario_externo = User.objects.create_user(
            username='encargado_externo',
            password='Prueba123!',
        )
        Funcionario.objects.create(
            user=usuario_externo,
            identificador_institucional='FUNC-EXT01',
            delegacion=otra_delegacion,
            estado='Activo',
        )
        self.client.force_login(self.creador)
        atencion = AtencionCiudadana.objects.create(
            solicitante='Solicitante',
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Descripción',
            usuario_responsable=self.creador,
        )

        response = self.client.post(reverse('gestion_atenciones_editar', args=[atencion.id]), {
            'descripcion': 'Descripción',
            'responsable_id': usuario_externo.id,
        })

        self.assertRedirects(response, reverse('gestion_atenciones'))
        atencion.refresh_from_db()
        self.assertEqual(atencion.usuario_responsable, self.creador)

    def test_editar_atencion_no_permite_cambiar_vecino_solicitante(self):
        vecino_actual = Vecino.objects.create(
            nombre='Vecina original',
            rut='31.111.111-1',
            delegacion=self.delegacion,
            estado='Activo',
        )
        self.client.force_login(self.creador)
        atencion = AtencionCiudadana.objects.create(
            solicitante=f'{vecino_actual.nombre} ({vecino_actual.rut})',
            vecino=vecino_actual,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Descripción',
            usuario_responsable=self.creador,
        )

        response = self.client.post(reverse('gestion_atenciones_editar', args=[atencion.id]), {
            'solicitante': 'Cambio no autorizado',
            'vecino_id': vecino_actual.id + 100,
            'cambiar_vecino': '1',
            'descripcion': 'Descripción actualizada',
            'responsable_id': self.creador.id,
        })
        self.assertRedirects(response, reverse('gestion_atenciones'))
        atencion.refresh_from_db()
        self.assertEqual(atencion.solicitante, f'{vecino_actual.nombre} ({vecino_actual.rut})')
        self.assertEqual(atencion.vecino, vecino_actual)

    def test_eliminar_atencion_es_borrado_logico_y_conserva_actividad(self):
        self.client.force_login(self.creador)
        atencion = AtencionCiudadana.objects.create(
            solicitante='Solicitante',
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Descripción',
            usuario_responsable=self.creador,
        )
        actividad_id = atencion.actividad_id
        total_actividades = Actividad.objects.count()

        response = self.client.post(reverse('gestion_atenciones_eliminar', args=[atencion.id]))

        self.assertRedirects(response, reverse('gestion_atenciones'))
        self.assertFalse(AtencionCiudadana.objects.filter(id=atencion.id).exists())
        atencion_eliminada = AtencionCiudadana.all_objects.get(id=atencion.id)
        self.assertIsNotNone(atencion_eliminada.deleted_at)
        self.assertEqual(Actividad.objects.count(), total_actividades)
        if actividad_id:
            self.assertTrue(Actividad.objects.filter(id=actividad_id).exists())

    def test_representantes_filtrados_por_delegacion(self):
        # Crear otra delegación y otro funcionario
        otra_del = Delegacion.objects.create(nombre='Delegación Centro', estado='Activa')
        otro_user = User.objects.create_user(
            username='otro_funcionario',
            first_name='Pedro',
            last_name='Centro',
            email='pedro@example.test',
            password='Prueba123!',
        )
        Funcionario.objects.create(
            user=otro_user,
            identificador_institucional='FUNC-CEN01',
            delegacion=otra_del,
            estado='Activo',
        )

        self.client.force_login(self.creador)
        response = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(response.status_code, 200)

        rep_ids = [r['id'] for r in response.context['representantes_disponibles']]
        self.assertIn(self.representante.id, rep_ids)
        self.assertIn(self.creador.id, rep_ids)
        # El funcionario de otra delegación NO debe aparecer
        self.assertNotIn(otro_user.id, rep_ids)



class SectorYTerritorioTests(TestCase):
    def setUp(self):
        self.delegacion1 = Delegacion.objects.create(nombre='Delegación Las Compañías', estado='Activa')
        self.delegacion2 = Delegacion.objects.create(nombre='Delegación La Pampa', estado='Activa')

        self.user_delegado = User.objects.create_user(
            username='delegado_lc',
            first_name='Mónica',
            last_name='Soto',
            email='monica@example.test',
            password='Prueba123!',
        )
        self.func_delegado = Funcionario.objects.create(
            user=self.user_delegado,
            identificador_institucional='FUNC-DEL01',
            delegacion=self.delegacion1,
            estado='Activo',
        )
        self.rol_delegado = Rol.objects.create(nombre_rol='Delegado', alcance='Delegación', estado='Activo')
        FuncionarioRol.objects.create(funcionario=self.func_delegado, rol=self.rol_delegado)

        self.tipo = TipoAtencion.objects.create(nombre='Social', estado='Activo')
        self.sub = SubAtencion.objects.create(nombre='Subvención', tipo_atencion=self.tipo, estado='Activa')

        self.sector1 = Sector.objects.create(
            codigo='SEC-LC01',
            nombre='Villa Lambert',
            delegacion=self.delegacion1,
            estado='Activo',
        )
        self.sector2 = Sector.objects.create(
            codigo='SEC-PAM01',
            nombre='San Joaquín',
            delegacion=self.delegacion2,
            estado='Activo',
        )

    def test_crud_sectores_y_api(self):
        self.client.force_login(self.user_delegado)

        # 1. Crear nuevo sector
        response = self.client.post(reverse('gestion_sectores'), {
            'nombre': 'El Romero',
            'codigo': 'SEC-LC02',
            'descripcion': 'Sector rural norte',
            'estado': 'Activo',
        })
        self.assertRedirects(response, reverse('gestion_sectores'))
        nuevo_sector = Sector.objects.filter(nombre='El Romero').first()
        self.assertIsNotNone(nuevo_sector)
        self.assertEqual(nuevo_sector.delegacion, self.delegacion1)

        # 2. Modificar sector
        response_edit = self.client.post(reverse('gestion_sectores_editar', args=[nuevo_sector.id]), {
            'nombre': 'El Romero Alto',
            'codigo': 'SEC-LC02-MOD',
            'descripcion': 'Actualizado',
            'estado': 'Activo',
        })
        self.assertRedirects(response_edit, reverse('gestion_sectores'))
        nuevo_sector.refresh_from_db()
        self.assertEqual(nuevo_sector.nombre, 'El Romero Alto')

        # 3. Consultar API de sectores por delegación
        api_response = self.client.get(reverse('api_sectores', args=[self.delegacion1.id]))
        self.assertEqual(api_response.status_code, 200)
        data = api_response.json()
        items = data.get('sectores', data)
        nombres = [item['nombre'] for item in items]
        self.assertIn('Villa Lambert', nombres)
        self.assertIn('El Romero Alto', nombres)
        self.assertNotIn('San Joaquín', nombres)

    def test_creacion_vecino_bloquea_delegacion_activa_y_asigna_sector(self):
        self.client.force_login(self.user_delegado)

        # Intentar enviar otra delegacion en POST: debe quedar bloqueada a su delegación activa (delegacion1)
        response = self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Mariana Valenzuela',
            'rut': '18.999.888-0',
            'correo': 'mariana.valenzuela@example.test',
            'telefono': '+56911223344',
            'direccion': 'Avenida Central 456',
            'delegacion_id': self.delegacion2.id,  # Intento de bypass
            'sector_id': self.sector1.id,
            'estado': 'Activo',
        })
        self.assertRedirects(response, reverse('gestion_vecinos'))

        vecino = Vecino.objects.filter(rut='18.999.888-0').first()
        self.assertIsNotNone(vecino)
        # La delegación queda estrictamente bloqueada a la delegación activa
        self.assertEqual(vecino.delegacion, self.delegacion1)
        self.assertEqual(vecino.sector, self.sector1)
        self.assertEqual(vecino.territorio, 'Villa Lambert')

    def test_admin_puede_cambiar_delegacion_y_sector_de_vecino(self):
        admin_user = User.objects.create_superuser(
            username='admin_mudanza',
            email='admin_mudanza@example.test',
            password='Prueba123!',
        )
        vecino = Vecino.objects.create(
            nombre='Vecina en mudanza',
            rut='12.345.678-5',
            delegacion=self.delegacion1,
            sector=self.sector1,
            estado='Activo',
        )
        self.client.force_login(admin_user)

        response = self.client.post(reverse('gestion_vecinos_editar', args=[vecino.id]), {
            'nombre': vecino.nombre,
            'rut': vecino.rut,
            'direccion': '',
            'telefono': '',
            'delegacion_id': self.delegacion2.id,
            'sector_id': self.sector2.id,
            'estado': 'Activo',
        })

        self.assertRedirects(response, reverse('gestion_vecinos'))
        vecino.refresh_from_db()
        self.assertEqual(vecino.delegacion, self.delegacion2)
        self.assertEqual(vecino.sector, self.sector2)
        self.assertEqual(vecino.territorio, self.sector2.nombre)

        response = self.client.post(reverse('gestion_vecinos_editar', args=[vecino.id]), {
            'nombre': vecino.nombre,
            'rut': vecino.rut,
            'direccion': '',
            'telefono': '',
            'delegacion_id': self.delegacion1.id,
            'sector_id': self.sector2.id,
            'estado': 'Activo',
        })

        self.assertRedirects(response, reverse('gestion_vecinos'))
        vecino.refresh_from_db()
        self.assertEqual(vecino.delegacion, self.delegacion2)
        self.assertEqual(vecino.sector, self.sector2)

    def test_creacion_admin_exige_delegacion_activa_y_la_usa(self):
        admin_user = User.objects.create_superuser(
            username='admin_alta_vecinos',
            email='admin_alta_vecinos@example.test',
            password='Prueba123!',
        )
        self.client.force_login(admin_user)

        response = self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Vecino en contexto activo',
            'rut': '13.345.678-5',
            'delegacion_id': self.delegacion2.id,
            'sector_id': self.sector1.id,
            'estado': 'Activo',
        })
        self.assertRedirects(response, reverse('gestion_vecinos'))
        self.assertFalse(Vecino.objects.filter(rut='13.345.678-5').exists())

        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion1.id
        session.save()
        response = self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Vecino en contexto activo',
            'rut': '13.345.678-3',
            'correo': 'vecino.contexto@example.test',
            'delegacion_id': self.delegacion2.id,
            'sector_id': self.sector1.id,
            'estado': 'Activo',
        })

        self.assertRedirects(response, reverse('gestion_vecinos'))
        vecino = Vecino.objects.get(rut='13.345.678-3')
        self.assertEqual(vecino.delegacion, self.delegacion1)

    def test_atencion_con_nuevo_vecino_guarda_sector_y_delegacion_bloqueada(self):
        self.client.force_login(self.user_delegado)

        response = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'nuevo',
            'nuevo_vecino_nombre': 'Rodrigo Tapia',
            'nuevo_vecino_rut': '15.444.333-9',
            'nuevo_vecino_correo': 'rodrigo.tapia@example.test',
            'nuevo_vecino_telefono': '+56998877665',
            'nuevo_vecino_direccion': 'Calle del Sol 789',
            'nuevo_vecino_sector_id': self.sector1.id,
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'responsable_id': self.user_delegado.id,
            'descripcion': 'Atención con registro de nuevo vecino territorial.',
        })
        self.assertRedirects(response, reverse('gestion_atenciones'))

        vecino = Vecino.objects.filter(rut='15.444.333-9').first()
        self.assertIsNotNone(vecino)
        self.assertEqual(vecino.delegacion, self.delegacion1)
        self.assertEqual(vecino.sector, self.sector1)
        self.assertEqual(vecino.territorio, 'Villa Lambert')

    def test_admin_cambio_delegacion_activa_actualiza_filtros(self):
        admin_user = User.objects.create_superuser(
            username='admin_test',
            email='admin@example.test',
            password='Prueba123!',
        )
        self.client.force_login(admin_user)

        # Simular cambio de delegación activa desde /gestion/vecinos/
        referer_url = reverse('gestion_vecinos')
        response = self.client.get(
            reverse('cambiar_delegacion', args=[self.delegacion1.id]),
            HTTP_REFERER=referer_url
        )
        # Debe redirigir agregando ?delegacion=<id>
        self.assertIn(f'delegacion={self.delegacion1.id}', response.url)

        # Al cargar vecinos con esa delegación activa, los sectores mostrados corresponden estrictamente a esa delegación
        page_response = self.client.get(reverse('gestion_vecinos'))
        self.assertEqual(page_response.status_code, 200)
        self.assertEqual(page_response.context['delegacion_activa'], self.delegacion1)
        sectores_ctx = page_response.context['sectores']
        self.assertIn(self.sector1, sectores_ctx)
        self.assertNotIn(self.sector2, sectores_ctx)

    def test_admin_filtro_tabla_funciona_por_separado(self):
        admin_user = User.objects.create_superuser(
            username='admin_filtro',
            email='admin_filtro@example.test',
            password='Prueba123!',
        )
        self.client.force_login(admin_user)

        # Crear vecinos en ambas delegaciones
        v1 = Vecino.objects.create(nombre='Vecino Del 1', rut='1.111.111-1', delegacion=self.delegacion1, sector=self.sector1, estado='Activo')
        v2 = Vecino.objects.create(nombre='Vecino Del 2', rut='2.222.222-2', delegacion=self.delegacion2, sector=self.sector2, estado='Activo')

        # Establecer delegación activa en session como delegacion1
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion1.id
        session.save()

        # 1. Filtro tabla 'Todas' explícito: ?delegacion=
        resp_todas = self.client.get(reverse('gestion_vecinos') + '?delegacion=')
        self.assertEqual(resp_todas.status_code, 200)
        self.assertIsNone(resp_todas.context['delegacion_seleccionada'])
        vecinos_ids = [v.id for v in resp_todas.context['vecinos']]
        self.assertIn(v1.id, vecinos_ids)
        self.assertIn(v2.id, vecinos_ids)

        # 2. Filtro tabla delegacion2 por separado: ?delegacion=<delegacion2.id>
        resp_del2 = self.client.get(reverse('gestion_vecinos') + f'?delegacion={self.delegacion2.id}')
        self.assertEqual(resp_del2.status_code, 200)
        self.assertEqual(resp_del2.context['delegacion_seleccionada'], self.delegacion2)
        vecinos_ids_2 = [v.id for v in resp_del2.context['vecinos']]
        self.assertNotIn(v1.id, vecinos_ids_2)
        self.assertIn(v2.id, vecinos_ids_2)
        # La delegación activa en cabecera sigue siendo delegacion1
        self.assertEqual(resp_del2.context['delegacion_activa'], self.delegacion1)

    def test_admin_modo_global_renderiza_sin_errores(self):
        admin_user = User.objects.create_superuser(
            username='admin_global',
            email='admin_global@example.test',
            password='Prueba123!',
        )
        self.client.force_login(admin_user)

        # Cambiar a modo Global (0)
        resp_cambio = self.client.get(reverse('cambiar_delegacion', args=[0]))
        self.assertEqual(resp_cambio.status_code, 302)

        # Vecino sin delegación y con delegación
        Vecino.objects.create(nombre='Vecino Sin Del', rut='3.333.333-3', delegacion=None, estado='Activo')
        Vecino.objects.create(nombre='Vecino Con Del', rut='4.444.444-4', delegacion=self.delegacion1, estado='Activo')

        # Comprobar que gestion_vecinos carga con status 200 sin errores de lookup
        resp_vecinos = self.client.get(reverse('gestion_vecinos'))
        self.assertEqual(resp_vecinos.status_code, 200)
        self.assertIsNone(resp_vecinos.context.get('delegacion_activa'))
        self.assertContains(
            resp_vecinos,
            "Selecciona una delegación activa para registrar",
        )
        self.assertNotContains(resp_vecinos, ">Nuevo Vecino</span>")

        # Comprobar que gestion_atenciones carga con status 200 y muestra el aviso unificado en Global
        resp_atenciones = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(resp_atenciones.status_code, 200)
        self.assertContains(resp_atenciones, "Selecciona una delegación activa para registrar")

        # Comprobar que gestion_sectores carga con status 200
        resp_sectores = self.client.get(reverse('gestion_sectores'))
        self.assertEqual(resp_sectores.status_code, 200)

    def test_direccion_requiere_letras_y_numeros(self):
        self.client.force_login(self.user_delegado)

        # Dirección solo con letras: debe ser rechazada
        self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Vecino Sin Número',
            'rut': '18.999.888-0',
            'direccion': 'Avenida Francisco de Aguirre',
            'sector_id': self.sector1.id,
            'estado': 'Activo',
        })
        self.assertFalse(Vecino.objects.filter(rut='18.999.888-0').exists())

        # Dirección solo con números: debe ser rechazada
        self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Vecino Solo Números',
            'rut': '18.999.888-0',
            'direccion': '12345',
            'sector_id': self.sector1.id,
            'estado': 'Activo',
        })
        self.assertFalse(Vecino.objects.filter(rut='18.999.888-0').exists())

        # Dirección con letras y números: debe aceptarse
        self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Vecino Dirección Completa',
            'rut': '18.999.888-0',
            'correo': 'vecino.dir@example.test',
            'direccion': 'Avenida Francisco de Aguirre 123',
            'sector_id': self.sector1.id,
            'estado': 'Activo',
        })
        self.assertTrue(Vecino.objects.filter(rut='18.999.888-0').exists())


class TuboCompromisoYOrganizacionesTests(TestCase):
    def setUp(self):
        self.delegacion = Delegacion.objects.create(nombre='Delegación Centro', estado='Activa')
        self.otra_delegacion = Delegacion.objects.create(nombre='Delegación Norte', estado='Activa')
        self.user = User.objects.create_user(
            username='delegado_tubo',
            first_name='Carla',
            last_name='Vega',
            email='carla@example.test',
            password='Prueba123!',
        )
        self.func = Funcionario.objects.create(
            user=self.user,
            identificador_institucional='FUNC-TUB01',
            delegacion=self.delegacion,
            estado='Activo',
        )
        self.rol = Rol.objects.create(nombre_rol='Delegado', alcance='Delegación', estado='Activo')
        FuncionarioRol.objects.create(funcionario=self.func, rol=self.rol)
        self.tipo = TipoAtencion.objects.create(nombre='Social', estado='Activo')
        self.sub = SubAtencion.objects.create(nombre='Luminarias', tipo_atencion=self.tipo, estado='Activa')
        self.org_local = OrganizacionComunitaria.objects.create(
            nombre='JJVV El Brillador',
            tipo_organizacion='Junta de Vecinos',
            delegacion=self.delegacion,
            territorio='El Brillador',
            representante_legal='Marta Henríquez',
            telefono_contacto='+56 9 1234 5678',
            estado='Activo',
        )
        self.org_externa = OrganizacionComunitaria.objects.create(
            nombre='JJVV Las Compañías Norte',
            tipo_organizacion='Junta de Vecinos',
            delegacion=self.otra_delegacion,
            estado='Activo',
        )

    def test_atencion_permite_jjvv_existente_y_nueva(self):
        self.client.force_login(self.user)

        # 1. Crear atención con JJVV existente y envío a Tubo de Compromiso
        item_tubo = ItemMedicion.objects.create(codigo='IT001', nombre_item='Atención de usuario teléfono y presencial', estado='Activo')
        fecha_futura = (timezone.localdate() + datetime.timedelta(days=5)).isoformat()
        resp = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'organizacion_id': self.org_local.id,
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'item_id': item_tubo.id,
            'descripcion': 'Instalación de reductores de velocidad en Av. Islón',
            'va_a_tubo': '1',
            'fecha_compromiso': fecha_futura,
            'area_apoyo': 'Dirección de Tránsito',
            'origen': 'EXT',
        })
        self.assertRedirects(resp, reverse('gestion_atenciones'))
        at1 = AtencionCiudadana.objects.filter(organizacion=self.org_local).first()
        self.assertIsNotNone(at1)
        self.assertTrue(at1.va_a_tubo)
        self.assertIn('JJVV El Brillador', at1.solicitante)
        self.assertEqual(at1.area_apoyo, 'Dirección de Tránsito')
        self.assertRegex(at1.codigo_atencion, r'^ATN-\d{6}$')
        self.assertRegex(at1.get_codigo_tubo(), r'^TUB-\d{6}$')
        self.assertEqual(at1.codigo_tubo, f"TUB-{at1.codigo_atencion.split('-', 1)[1]}")
        self.assertEqual(at1.codigo_tubo, at1.get_codigo_tubo())
        self.assertEqual(at1.get_evidencia_codigo(), f"EVI-{at1.codigo_atencion.split('-', 1)[1]}")

        # 2. Crear nueva JJVV inline dentro de la atención
        resp_new = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'crear_nueva_org': '1',
            'nueva_org_nombre': 'JJVV Terrazas del Brillador',
            'nueva_org_tipo': 'Junta de Vecinos',
            'nueva_org_representante': 'Carlos Pérez',
            'nueva_org_telefono': '+56 9 8765 4321',
            'nueva_org_email_contacto': 'terrazas@brillador.test',
            'nueva_org_direccion': 'Av. El Brillador 450',
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'item_id': item_tubo.id,
            'descripcion': 'Solicitud de poda',
            'va_a_tubo': '0',
        })
        self.assertRedirects(resp_new, reverse('gestion_atenciones'))
        nueva_org = OrganizacionComunitaria.objects.filter(nombre='JJVV Terrazas del Brillador').first()
        self.assertIsNotNone(nueva_org)
        at2 = AtencionCiudadana.objects.filter(organizacion=nueva_org).first()
        self.assertIsNotNone(at2)
        self.assertFalse(at2.va_a_tubo)

        # 3. Una JJVV de otra delegación NO se expone ni puede vincularse
        resp_get = self.client.get(reverse('gestion_atenciones'))
        org_ids = [o['id'] for o in resp_get.context['organizaciones']]
        self.assertIn(self.org_local.id, org_ids)
        self.assertNotIn(self.org_externa.id, org_ids)

    def test_regla_estricta_no_crear_tubo_sin_atencion_ni_sector(self):
        self.client.force_login(self.user)

        # 1. POST directo en /gestion/tubo/ sin sector_id NO crea registros
        total_antes = AtencionCiudadana.objects.count()
        resp_tubo_post = self.client.post(reverse('gestion_tubo'), {
            'descripcion': 'Intento suelto',
            'va_a_tubo': '1',
        })
        self.assertRedirects(resp_tubo_post, reverse('gestion_tubo'))
        self.assertEqual(AtencionCiudadana.objects.count(), total_antes)
        self.assertEqual(CompromisoAgenda.objects.count(), 0)

        # 2. POST en /gestion/agenda/ redirige al Tubo sin crear CompromisoAgenda independiente
        resp_agenda_post = self.client.post(reverse('gestion_agenda'), {
            'solicitante': 'Alguien sin atención',
            'fecha_comprometida': '2026-12-10',
        })
        self.assertRedirects(resp_agenda_post, reverse('gestion_tubo'))
        self.assertEqual(CompromisoAgenda.objects.count(), 0)

        # 3. En atenciones: marcar va_a_tubo='1' SIN fecha_compromiso es rechazado
        self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'organizacion_id': self.org_local.id,
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'descripcion': 'Compromiso sin fecha',
            'va_a_tubo': '1',
            'fecha_compromiso': '',
        })
        self.assertEqual(AtencionCiudadana.objects.filter(descripcion='Compromiso sin fecha').count(), 0)

        # 4. Con va_a_tubo='0', incluso si envían fecha_compromiso/area_apoyo, NO entra al Tubo
        self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'organizacion_id': self.org_local.id,
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'descripcion': 'Atención regular limpia',
            'va_a_tubo': '0',
            'fecha_compromiso': '2026-12-05',
            'area_apoyo': 'Tránsito',
        })
        at_reg = AtencionCiudadana.objects.get(descripcion='Atención regular limpia')
        self.assertFalse(at_reg.va_a_tubo)
        self.assertIsNone(at_reg.fecha_compromiso)
        self.assertEqual(at_reg.area_apoyo, '')

    def test_tubo_vistas_tabla_y_canvas_y_transicion_estado(self):
        self.client.force_login(self.user)
        hoy = timezone.localdate()

        at_ing = AtencionCiudadana.objects.create(
            solicitante='Marta Henríquez',
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Revisión de luminarias en Pasaje Las Rosas',
            usuario_responsable=self.user,
            estado='Registrada',
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=5),
            area_apoyo='Alumbrado',
        )
        at_pend = AtencionCiudadana.objects.create(
            solicitante='JJVV El Brillador',
            organizacion=self.org_local,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Salida a terreno y catastro con dirigentes',
            usuario_responsable=self.user,
            estado='Pendiente',
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=10),
            area_apoyo='Obras Municipales',
        )
        at_real = AtencionCiudadana.objects.create(
            solicitante='Beatriz Ossa',
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Evaluación social urgente',
            usuario_responsable=self.user,
            estado='Resuelta',
            va_a_tubo=True,
            fecha_compromiso=hoy - datetime.timedelta(days=10),
        )

        # Vista Tabla
        resp_tabla = self.client.get(reverse('gestion_tubo') + '?vista=tabla')
        self.assertEqual(resp_tabla.status_code, 200)
        self.assertEqual(resp_tabla.context['vista'], 'tabla')
        self.assertContains(resp_tabla, 'Tubo de Compromiso')
        self.assertNotContains(resp_tabla, 'Tubo de Compromiso SGR')
        self.assertContains(resp_tabla, at_ing.get_codigo_tubo())

        # Vista Canvas (Kanban 4 columnas sin Vencidas + tarjetas KPI unificadas con Tabla)
        resp_canvas = self.client.get(reverse('gestion_tubo') + '?vista=canvas')
        self.assertEqual(resp_canvas.status_code, 200)
        self.assertEqual(resp_canvas.context['vista'], 'canvas')
        self.assertContains(resp_canvas, '1. INGRESADOS')
        self.assertContains(resp_canvas, '2. PENDIENTES')
        self.assertContains(resp_canvas, '3. EN PROCESO')
        self.assertNotContains(resp_canvas, 'VENCIDAS')
        self.assertContains(resp_canvas, '4. REALIZADOS')
        for kpi in ('Total Tubo', 'Ingresados', 'En Proceso', 'Pendientes', 'Vencidas', 'Realizados', '% Cumplimiento'):
            self.assertContains(resp_canvas, kpi)
        self.assertContains(resp_canvas, at_ing.get_codigo_tubo())
        self.assertContains(resp_canvas, at_pend.get_codigo_tubo())
        self.assertContains(resp_canvas, at_real.get_codigo_tubo())

        # Sesión recuerda vista=canvas si se omite parámetro
        resp_persist = self.client.get(reverse('gestion_tubo'))
        self.assertEqual(resp_persist.context['vista'], 'canvas')

        # Transición AJAX en Canvas (Ingresado -> En proceso OK; pasar a Realizado manual BLOQUEADO)
        resp_ajax = self.client.post(
            reverse('gestion_tubo_cambiar_estado', args=[at_ing.id]),
            {'nuevo_estado': 'En proceso'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_ajax.status_code, 200)
        self.assertEqual(resp_ajax.json()['estado'], 'En proceso')
        at_ing.refresh_from_db()
        self.assertEqual(at_ing.estado, 'En proceso')

        resp_realizar = self.client.post(
            reverse('gestion_tubo_cambiar_estado', args=[at_ing.id]),
            {'nuevo_estado': 'Realizado'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_realizar.status_code, 400)
        self.assertFalse(resp_realizar.json()['ok'])
        at_ing.refresh_from_db()
        self.assertEqual(at_ing.estado, 'En proceso')

    def test_compromiso_sectorial_directo_en_tubo(self):
        self.client.force_login(self.user)
        sector = Sector.objects.create(nombre='Sector Las Rosas', delegacion=self.delegacion, estado='Activo')

        resp = self.client.post(reverse('gestion_tubo'), {
            'sector_id': sector.id,
            'organizacion_id': self.org_local.id,
            'solicitante': 'Mesa Territorial Las Rosas',
            'origen': 'INT',
            'descripcion': 'Operativo de limpieza y bacheo sectorial',
            'fecha_compromiso': (timezone.localdate() + datetime.timedelta(days=10)).isoformat(),
            'area_apoyo': 'OOCC Municipal',
            'avance_observaciones': 'Coordinado con cuadrilla norte',
        })
        self.assertRedirects(resp, reverse('gestion_tubo'))
        self.assertEqual(AtencionCiudadana.objects.count(), 0)
        comp = CompromisoAgenda.objects.filter(sector=sector).first()
        self.assertIsNotNone(comp)
        self.assertEqual(comp.delegacion, self.delegacion)
        self.assertEqual(comp.solicitante, self.delegacion.nombre)
        self.assertEqual(comp.estado, 'Pendiente')
        self.assertRegex(comp.get_codigo_tubo(), r'^TUB-\d{6}$')
        self.assertRegex(comp.get_codigo_sector(), r'^SEC-\d{6}$')
        self.assertEqual(comp.codigo_tubo, comp.get_codigo_tubo())

        # Se visualiza en Tabla y Canvas junto con botones de edición
        resp_tabla = self.client.get(reverse('gestion_tubo') + '?vista=tabla')
        self.assertContains(resp_tabla, comp.get_codigo_tubo())
        self.assertContains(resp_tabla, 'Sector Las Rosas')
        self.assertNotContains(
            resp_tabla,
            'Compromiso territorial vinculado directamente a tu delegación activa, sin vecino ni organización',
        )

        resp_canvas = self.client.get(reverse('gestion_tubo') + '?vista=canvas')
        self.assertContains(resp_canvas, comp.get_codigo_tubo())
        self.assertContains(resp_canvas, self.delegacion.nombre)

        # Transición AJAX en Canvas para compromiso sectorial (no permite pasar manualmente a Realizado)
        resp_proc = self.client.post(
            reverse('gestion_tubo_sector_cambiar_estado', args=[comp.id]),
            {'nuevo_estado': 'En proceso'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_proc.status_code, 200)
        self.assertEqual(resp_proc.json()['estado'], 'En proceso')

        resp_done = self.client.post(
            reverse('gestion_tubo_sector_cambiar_estado', args=[comp.id]),
            {'nuevo_estado': 'Realizado'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_done.status_code, 400)
        self.assertFalse(resp_done.json()['ok'])
        comp.refresh_from_db()
        self.assertEqual(comp.estado, 'En proceso')

        # Edición del compromiso sectorial
        resp_edit = self.client.post(reverse('gestion_tubo_sector_editar', args=[comp.id]), {
            'descripcion': 'Operativo ampliado con áreas verdes',
            'estado': 'Pendiente',
            'responsable_id': self.user.id,
            'fecha_compromiso': (timezone.localdate() + datetime.timedelta(days=15)).isoformat(),
            'area_apoyo': 'Parques y Jardines',
            'avance_observaciones': 'Pendiente camión aljibe',
        })
        self.assertRedirects(resp_edit, reverse('gestion_tubo'))
        comp.refresh_from_db()
        self.assertIsNone(comp.organizacion)
        self.assertEqual(comp.observacion, 'Operativo ampliado con áreas verdes')
        self.assertEqual(comp.estado, 'Pendiente')
        self.assertEqual(comp.area_apoyo, 'Parques y Jardines')
        self.assertIsNotNone(comp.actividad_origen)

        # Eliminación lógica por usuario con permiso de eliminación (superuser/admin)
        admin = User.objects.create_superuser('admin_tubo_del', 'admin_t@example.test', 'Admin123!')
        self.client.force_login(admin)
        resp_del = self.client.post(reverse('gestion_tubo_sector_eliminar', args=[comp.id]))
        self.assertRedirects(resp_del, reverse('gestion_tubo'))
        self.assertFalse(CompromisoAgenda.objects.filter(id=comp.id).exists())

    def test_compromiso_sectorial_solo_delegacion_evidencia_y_modulo_areas_apoyo(self):
        from django.core.files.uploadedfile import SimpleUploadedFile
        from configuration.models import AreaApoyo

        admin = User.objects.create_superuser('admin_aa', 'admin_aa@example.test', 'Admin123!')
        self.client.force_login(admin)
        sess = self.client.session
        sess['delegacion_activa_id'] = self.delegacion.id
        sess.save()

        # 1. Módulo CRUD Áreas / Personas / Cuadrillas de Apoyo (incluye teléfono fijo/celular validado)
        resp_bad_tel = self.client.post(reverse('gestion_areas_apoyo'), {
            'nombre': 'Cuadrilla Tel Inválido',
            'tipo': 'Cuadrilla',
            'telefono': '1234',
            'descripcion': 'No debe crearse',
            'estado': 'Activo',
        })
        self.assertRedirects(resp_bad_tel, reverse('gestion_areas_apoyo'))
        self.assertFalse(AreaApoyo.objects.filter(nombre='Cuadrilla Tel Inválido').exists())

        resp_create_aa = self.client.post(reverse('gestion_areas_apoyo'), {
            'nombre': 'Cuadrilla Hidrolavado Sur',
            'tipo': 'Cuadrilla',
            'telefono': '+56512201234',
            'descripcion': 'Limpieza de espacios públicos',
            'estado': 'Activo',
        })
        self.assertRedirects(resp_create_aa, reverse('gestion_areas_apoyo'))
        aa = AreaApoyo.objects.get(nombre='Cuadrilla Hidrolavado Sur')
        self.assertEqual(aa.tipo, 'Cuadrilla')
        self.assertEqual(aa.telefono, '+56 51 220 1234')

        resp_list_aa = self.client.get(reverse('gestion_areas_apoyo'))
        self.assertContains(resp_list_aa, '>Teléfono</th>')
        self.assertContains(resp_list_aa, '+56 51 220 1234')
        self.assertContains(resp_list_aa, "return '+56 ';")

        # Editar área de apoyo
        resp_edit_aa = self.client.post(reverse('gestion_areas_apoyo_editar', args=[aa.id]), {
            'codigo': aa.get_codigo(),
            'nombre': 'Cuadrilla Hidrolavado Centro',
            'tipo': 'Cuadrilla',
            'telefono': '987654321',
            'descripcion': 'Actualizada',
            'estado': 'Activo',
        })
        self.assertRedirects(resp_edit_aa, reverse('gestion_areas_apoyo'))
        aa.refresh_from_db()
        self.assertEqual(aa.nombre, 'Cuadrilla Hidrolavado Centro')
        self.assertEqual(aa.telefono, '+56 9 8765 4321')

        # Aparece como opción en Atenciones y Tubo
        resp_at = self.client.get(reverse('gestion_atenciones'))
        self.assertContains(resp_at, '<option value="Cuadrilla Hidrolavado Centro"')
        resp_tubo_get = self.client.get(reverse('gestion_tubo'))
        self.assertContains(resp_tubo_get, '<option value="Cuadrilla Hidrolavado Centro"')
        # En el modal de Compromiso Sectorial se retiró el subtítulo antiguo y el referente es la delegación
        self.assertNotContains(resp_tubo_get, 'vinculado directamente a tu delegación activa, sin vecino ni organización')
        self.assertContains(resp_tubo_get, 'Referente / Solicitante')

        # Operador no puede gestionar el catálogo de áreas de apoyo
        self.client.force_login(self.user)
        resp_op_aa = self.client.get(reverse('gestion_areas_apoyo'))
        self.assertRedirects(resp_op_aa, reverse('gestion_inicio'))

        # 2. Compromiso Sectorial vinculado directamente a la Delegación (sin sector ni organización) + evidencia Antes/Después
        self.client.force_login(self.user)
        archivo_antes = SimpleUploadedFile('antes_sector.txt', b'Antes del operativo', content_type='text/plain')
        resp_comp = self.client.post(reverse('gestion_tubo'), {
            'organizacion_id': self.org_local.id,
            'fecha_compromiso': (timezone.localdate() + datetime.timedelta(days=15)).isoformat(),
            'origen': 'INT',
            'area_apoyo': aa.nombre,
            'descripcion': 'Mejoramiento directo en delegación sin organización',
            'momento_evidencia': 'antes',
            'archivos_evidencia': archivo_antes,
        })
        self.assertRedirects(resp_comp, reverse('gestion_tubo'))

        comp = CompromisoAgenda.objects.filter(observacion='Mejoramiento directo en delegación sin organización').first()
        self.assertIsNotNone(comp)
        self.assertEqual(comp.delegacion, self.delegacion)
        self.assertIsNone(comp.organizacion)
        self.assertIsNone(comp.sector)
        self.assertEqual(comp.area_apoyo, aa.nombre)
        self.assertIsNotNone(comp.actividad_origen)
        self.assertEqual(comp.actividad_origen.evidencias.filter(momento='antes').count(), 1)

        # No permite aprobar solo con evidencia Antes; al subir Antes pasó automáticamente a En proceso
        resp_val_fail = self.client.post(
            reverse('gestion_tubo_sector_validar_evidencia', args=[comp.id]),
            {'resultado_evidencia': 'Aprobado'},
        )
        self.assertRedirects(resp_val_fail, reverse('gestion_tubo'))
        comp.refresh_from_db()
        self.assertEqual(comp.estado, 'En proceso')

        # Subir evidencia Después y aprobar
        archivo_despues = SimpleUploadedFile('despues_sector.txt', b'Trabajo terminado', content_type='text/plain')
        resp_subir_despues = self.client.post(
            reverse('gestion_tubo_sector_subir_evidencia', args=[comp.id]),
            {'momento': 'despues', 'archivos': archivo_despues},
        )
        self.assertRedirects(resp_subir_despues, reverse('gestion_tubo'))
        self.assertEqual(comp.actividad_origen.evidencias.filter(momento='despues').count(), 1)

        resp_val_ok = self.client.post(
            reverse('gestion_tubo_sector_validar_evidencia', args=[comp.id]),
            {'resultado_evidencia': 'Aprobado'},
        )
        self.assertRedirects(resp_val_ok, reverse('gestion_tubo'))
        comp.refresh_from_db()
        self.assertEqual(comp.estado, 'Resuelta')
        self.assertEqual(comp.actividad_origen.estado_validacion(), 'Aprobado')

        # Eliminar área de apoyo desde admin
        self.client.force_login(admin)
        resp_del_aa = self.client.post(reverse('gestion_areas_apoyo_eliminar', args=[aa.id]))
        self.assertRedirects(resp_del_aa, reverse('gestion_areas_apoyo'))
        self.assertFalse(AreaApoyo.objects.filter(id=aa.id).exists())

    def test_directiva_jjvv_presidente_tesorero_secretario_crud_y_atencion(self):
        self.client.force_login(self.user)

        # 1. Rechaza RUT o correo inválido en directiva
        antes = OrganizacionComunitaria.objects.count()
        self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV RUT Inválido',
            'tipo_organizacion': 'Junta de Vecinos',
            'presidente_nombre': 'Ana Pérez',
            'presidente_rut': '12.345.678-0',
            'presidente_correo': 'ana@jjvv.cl',
        })
        self.assertEqual(OrganizacionComunitaria.objects.count(), antes)

        # 2. Crea JJVV con Presidente, Tesorero y Secretario válidos
        resp_create = self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV Vista Hermosa',
            'tipo_organizacion': 'Junta de Vecinos',
            'representante_legal': 'Ana Pérez',
            'presidente_nombre': 'Ana Pérez Soto',
            'presidente_rut': '11111111-1',
            'presidente_correo': 'presidencia@vistahermosa.cl',
            'tesorero_nombre': 'Luis Rojas Moya',
            'tesorero_rut': '12345678-5',
            'tesorero_correo': 'tesoreria@vistahermosa.cl',
            'secretario_nombre': 'Sofía Díaz Vera',
            'secretario_rut': '8765432-K',
            'secretario_correo': 'secretaria@vistahermosa.cl',
            'estado': 'Activa',
        })
        self.assertRedirects(resp_create, reverse('gestion_organizaciones'))
        org = OrganizacionComunitaria.objects.get(nombre='JJVV Vista Hermosa')
        self.assertEqual(org.presidente_nombre, 'Ana Pérez Soto')
        self.assertEqual(org.presidente_rut, '11.111.111-1')
        self.assertEqual(org.presidente_correo, 'presidencia@vistahermosa.cl')
        self.assertEqual(org.tesorero_nombre, 'Luis Rojas Moya')
        self.assertEqual(org.tesorero_rut, '12.345.678-5')
        self.assertEqual(org.secretario_rut, '8.765.432-K')
        self.assertEqual(org.secretario_correo, 'secretaria@vistahermosa.cl')

        # 3. Edita directiva existente
        resp_edit = self.client.post(reverse('gestion_organizaciones_editar', args=[org.id]), {
            'nombre': 'JJVV Vista Hermosa Sur',
            'tipo_organizacion': 'Junta de Vecinos',
            'presidente_nombre': 'Ana Pérez Soto',
            'presidente_rut': '111111111',
            'presidente_correo': 'ana@vistahermosa.cl',
            'tesorero_nombre': 'Mario Lagos',
            'tesorero_rut': '',
            'tesorero_correo': 'mario@vistahermosa.cl',
            'secretario_nombre': 'Sofía Díaz Vera',
            'secretario_rut': '8765432k',
            'secretario_correo': 'sofia@vistahermosa.cl',
            'estado': 'Activa',
        })
        self.assertRedirects(resp_edit, reverse('gestion_organizaciones'))
        org.refresh_from_db()
        self.assertEqual(org.nombre, 'JJVV Vista Hermosa Sur')
        self.assertEqual(org.presidente_correo, 'ana@vistahermosa.cl')
        self.assertEqual(org.tesorero_nombre, 'Mario Lagos')
        self.assertEqual(org.secretario_rut, '8.765.432-K')

        # 4. Crear nueva JJVV inline en Atención Ciudadana con directiva completa
        resp_at = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'crear_nueva_org': '1',
            'nueva_org_nombre': 'Club Adulto Mayor Sol Naciente',
            'nueva_org_tipo': 'Club Adulto Mayor',
            'nueva_org_presidente_nombre': 'Rosa Muñoz',
            'nueva_org_presidente_rut': '11111111-1',
            'nueva_org_presidente_correo': 'rosa@solnaciente.cl',
            'nueva_org_tesorero_nombre': 'Pedro Jara',
            'nueva_org_tesorero_rut': '12345678-5',
            'nueva_org_tesorero_correo': 'pedro@solnaciente.cl',
            'nueva_org_secretario_nombre': 'Elena Paredes',
            'nueva_org_secretario_rut': '8765432-K',
            'nueva_org_secretario_correo': 'elena@solnaciente.cl',
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'descripcion': 'Atención inline con directiva completa',
            'va_a_tubo': '0',
        })
        self.assertRedirects(resp_at, reverse('gestion_atenciones'))
        club = OrganizacionComunitaria.objects.get(nombre='Club Adulto Mayor Sol Naciente')
        self.assertEqual(club.presidente_rut, '11.111.111-1')
        self.assertEqual(club.tesorero_correo, 'pedro@solnaciente.cl')
        self.assertEqual(club.secretario_nombre, 'Elena Paredes')

    def test_editar_atencion_sube_evidencias_al_guardar_y_eliminar_en_tubo(self):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile

        admin = User.objects.create_superuser('admin_evi_tubo', 'admin_et@example.test', 'Admin123!')
        sector_norte = Sector.objects.create(nombre='Sector Las Compañías', delegacion=self.delegacion, estado='Activo')
        vecino_tel = Vecino.objects.create(
            nombre='Carlos Muñoz',
            rut='15.555.555-5',
            telefono='+56 9 8877 6655',
            delegacion=self.delegacion,
            sector=sector_norte,
            territorio='Sector Las Compañías',
            estado='Activo',
        )
        at = AtencionCiudadana.objects.create(
            delegacion=self.delegacion,
            vecino=vecino_tel,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            usuario_responsable=self.user,
            creado_por=self.user,
            solicitante=f'{vecino_tel.nombre} ({vecino_tel.rut})',
            descripcion='Revisión de luminaria LED en esquina',
            va_a_tubo=True,
            fecha_compromiso=datetime.date(2026, 12, 18),
        )

        self.client.force_login(self.user)
        # Teléfono del vecino y sector elegido visibles en Atenciones y Tubo (Tabla y Canvas)
        resp_at_list = self.client.get(reverse('gestion_atenciones'))
        self.assertContains(resp_at_list, '+56 9 8877 6655')
        self.assertContains(resp_at_list, 'Sector Las Compañías')

        resp_tubo_canvas = self.client.get(reverse('gestion_tubo') + '?vista=canvas')
        self.assertContains(resp_tubo_canvas, 'Sector Las Compañías')

        # Al guardar edición con imagen/archivo adjunto, la evidencia se guarda aunque no se presione "Adjuntar Evidencia"
        buf = BytesIO()
        Image.new('RGB', (12, 12), color='red').save(buf, format='PNG')
        img_file = SimpleUploadedFile('antes_obra.png', buf.getvalue(), content_type='image/png')
        pdf_file = SimpleUploadedFile('respaldo_acta.txt', b'Acta respaldo SGR', content_type='text/plain')

        tubo_url = reverse('gestion_tubo')
        resp_save = self.client.post(
            reverse('gestion_atenciones_editar', args=[at.id]),
            {
                'descripcion': 'Luminaria revisada con respaldo adjunto al guardar',
                'responsable_id': self.user.id,
                'estado': 'En proceso',
                'va_a_tubo': 'true',
                'fecha_compromiso': (timezone.localdate() + datetime.timedelta(days=15)).isoformat(),
                'area_apoyo': 'Alumbrado Público',
                'avance_observaciones': 'Se adjuntó respaldo al guardar',
                'momento': 'antes',
                'imagenes': [img_file],
                'archivos': [pdf_file],
            },
            HTTP_REFERER=tubo_url,
        )
        self.assertRedirects(resp_save, tubo_url)
        at.refresh_from_db()
        self.assertEqual(at.descripcion, 'Luminaria revisada con respaldo adjunto al guardar')
        self.assertIsNotNone(at.actividad)
        self.assertEqual(at.actividad.evidencias.filter(momento='antes').count(), 2)

        # Eliminación directa desde Tubo redirige de vuelta al Tubo cuando tiene HTTP_REFERER
        self.client.force_login(admin)
        resp_del_tubo = self.client.post(
            reverse('gestion_atenciones_eliminar', args=[at.id]),
            HTTP_REFERER=tubo_url,
        )
        self.assertRedirects(resp_del_tubo, tubo_url)
        self.assertFalse(AtencionCiudadana.objects.filter(id=at.id).exists())

    def test_compromiso_sectorial_solo_con_delegacion_activa_y_scoping_formularios(self):
        admin = User.objects.create_superuser('admin_scope_check', 'admin_sc@example.test', 'Admin123!')
        del_otra = Delegacion.objects.create(nombre='Delegación Sur', codigo='SUR')
        sector_norte = Sector.objects.create(nombre='Sector Norte Activo', delegacion=self.delegacion, estado='Activo')
        sector_sur = Sector.objects.create(nombre='Sector Sur Oculto', delegacion=del_otra, estado='Activo')
        vecino_sur = Vecino.objects.create(
            nombre='Vecino Sur Aislado',
            rut='16.666.666-6',
            delegacion=del_otra,
            sector=sector_sur,
            estado='Activo',
        )
        org_sur = OrganizacionComunitaria.objects.create(
            nombre='JJVV Sur Oculta',
            tipo_organizacion='Junta de Vecinos',
            delegacion=del_otra,
            sector=sector_sur,
            estado='Activa',
        )
        user_sur = User.objects.create_user('func_sur_aislado', 'fsur@example.test', 'Pass123!', first_name='Pedro Sur')
        Funcionario.objects.create(user=user_sur, delegacion=del_otra, estado='Activo')

        # Admin sin delegación activa (modo Global) NO puede crear compromiso sectorial y los formularios no mezclan regiones
        self.client.force_login(admin)
        resp_tubo_global = self.client.get(reverse('gestion_tubo'))
        self.assertFalse(resp_tubo_global.context['puede_crear_compromiso_sector'])
        self.assertEqual(resp_tubo_global.context['sectores_tubo'].count(), 0)
        self.assertEqual(len(resp_tubo_global.context['organizaciones_tubo']), 0)

        resp_post_global = self.client.post(reverse('gestion_tubo'), {
            'sector_id': sector_norte.id,
            'descripcion': 'Intento sin delegación activa',
            'fecha_compromiso': '2026-12-25',
        })
        self.assertRedirects(resp_post_global, reverse('gestion_tubo'))
        self.assertEqual(CompromisoAgenda.objects.filter(observacion='Intento sin delegación activa').count(), 0)

        # Seleccionando Delegación Norte como delegación activa para admin -> solo ve Norte y sí puede crear
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        resp_tubo_norte = self.client.get(reverse('gestion_tubo'))
        self.assertTrue(resp_tubo_norte.context['puede_crear_compromiso_sector'])
        sec_ids_tubo = set(resp_tubo_norte.context['sectores_tubo'].values_list('id', flat=True))
        self.assertIn(sector_norte.id, sec_ids_tubo)
        self.assertNotIn(sector_sur.id, sec_ids_tubo)
        org_ids_tubo = {o['id'] for o in resp_tubo_norte.context['organizaciones_tubo']}
        self.assertIn(self.org_local.id, org_ids_tubo)
        self.assertNotIn(org_sur.id, org_ids_tubo)
        rep_ids_tubo = {e['id'] for e in resp_tubo_norte.context['encargados_modal_tubo']}
        self.assertNotIn(user_sur.id, rep_ids_tubo)

        resp_at_norte = self.client.get(reverse('gestion_atenciones'))
        self.assertNotIn(sector_sur.id, set(resp_at_norte.context['sectores'].values_list('id', flat=True)))
        self.assertNotIn(vecino_sur.id, set(resp_at_norte.context['vecinos'].values_list('id', flat=True)))
        self.assertNotIn(org_sur.id, {o['id'] for o in resp_at_norte.context['organizaciones']})
        self.assertNotIn(user_sur.id, {r['id'] for r in resp_at_norte.context['representantes_disponibles']})

        resp_vec_norte = self.client.get(reverse('gestion_vecinos'))
        self.assertNotIn(sector_sur.id, set(resp_vec_norte.context['sectores'].values_list('id', flat=True)))

        resp_org_norte = self.client.get(reverse('gestion_organizaciones'))
        self.assertNotIn(sector_sur.id, set(resp_org_norte.context['sectores'].values_list('id', flat=True)))

        resp_act_norte = self.client.get(reverse('gestion_actividades'))
        self.assertNotIn(user_sur.id, set(resp_act_norte.context['funcionarios'].values_list('user_id', flat=True)))

        # Verificar secciones organizadas de módulos en Inicio / Sidebar (Admin ve todas; Operador solo las suyas)
        resp_inicio_admin = self.client.get(reverse('gestion_inicio'))
        self.assertEqual(resp_inicio_admin.status_code, 200)
        for sec_lbl in ('Gestión Territorial', 'Padrón y Comunidad', 'Metas y Catálogos', 'Administración', 'Cuenta y Comunicación'):
            self.assertContains(resp_inicio_admin, sec_lbl)
        self.assertContains(resp_inicio_admin, 'data-section-toggle')
        self.assertContains(resp_inicio_admin, 'data-section-body')
        self.assertContains(resp_inicio_admin, 'sgr_nav_sec_territorial')
        self.assertContains(resp_inicio_admin, 'sgr_inicio_sec_territorial')
        self.assertContains(resp_inicio_admin, 'id="btnToggleSidebar"')
        self.assertContains(resp_inicio_admin, 'id="btnShowSidebar"')
        self.assertContains(resp_inicio_admin, 'id="appSidebar"')
        html_inicio = resp_inicio_admin.content.decode('utf-8')
        self.assertGreater(html_inicio.index('id="btnToggleSidebar"'), html_inicio.index('id="appSidebar"'))
        self.assertContains(resp_inicio_admin, 'sgr-sticky-actions')

        resp_vec_html = self.client.get(reverse('gestion_vecinos'))
        self.assertContains(resp_vec_html, 'overflow-x-auto')
        resp_sec_html = self.client.get(reverse('gestion_sectores'))
        self.assertContains(resp_sec_html, 'overflow-x-auto')

        # Admin en Resumen por Colaborador usa delegación activa por defecto y puede filtrar por otra o Todas
        resp_colab_def = self.client.get(reverse('gestion_tubo') + '?tab=colaboradores')
        self.assertContains(resp_colab_def, '<select name="delegacion"')
        colab_ids_def = {c['user_id'] for c in resp_colab_def.context['resumen_colaboradores']}
        self.assertIn(self.user.id, colab_ids_def)
        self.assertNotIn(user_sur.id, colab_ids_def)

        resp_colab_sur = self.client.get(reverse('gestion_tubo') + f'?tab=colaboradores&delegacion={del_otra.id}')
        colab_ids_sur = {c['user_id'] for c in resp_colab_sur.context['resumen_colaboradores']}
        self.assertIn(user_sur.id, colab_ids_sur)
        self.assertNotIn(self.user.id, colab_ids_sur)

        resp_colab_todas = self.client.get(reverse('gestion_tubo') + '?tab=colaboradores&delegacion=todas')
        colab_ids_todas = {c['user_id'] for c in resp_colab_todas.context['resumen_colaboradores']}
        self.assertIn(self.user.id, colab_ids_todas)
        self.assertIn(user_sur.id, colab_ids_todas)

        # Delegado (self.user) SÍ puede ver Resumen por Colaborador limitado a su delegación activa (sin selector de otra)
        self.client.force_login(self.user)
        resp_colab_del = self.client.get(reverse('gestion_tubo') + f'?tab=colaboradores&delegacion={del_otra.id}')
        self.assertEqual(resp_colab_del.context['tab'], 'colaboradores')
        self.assertTrue(resp_colab_del.context['puede_ver_colaboradores'])
        self.assertNotContains(resp_colab_del, '<select name="delegacion"')
        colab_ids_del = {c['user_id'] for c in resp_colab_del.context['resumen_colaboradores']}
        self.assertIn(self.user.id, colab_ids_del)
        self.assertNotIn(user_sur.id, colab_ids_del)

        # Operador NO puede ver Resumen por Colaborador en Tubo
        rol_op_t = Rol.objects.create(nombre_rol='Operador')
        u_op_t = User.objects.create_user('op_tubo_col', 'otc@example.test', 'Op123!')
        f_op_t = Funcionario.objects.create(
            user=u_op_t, delegacion=self.delegacion, identificador_institucional='FUN-T01',
            estado='Activo', debe_cambiar_contrasena=False,
        )
        FuncionarioRol.objects.create(funcionario=f_op_t, rol=rol_op_t)
        self.client.force_login(u_op_t)
        resp_colab_op = self.client.get(reverse('gestion_tubo') + '?tab=colaboradores')
        self.assertEqual(resp_colab_op.context['tab'], 'requerimientos')
        self.assertFalse(resp_colab_op.context['puede_ver_colaboradores'])
        self.assertEqual(resp_colab_op.context['resumen_colaboradores'], [])
        self.assertNotContains(resp_colab_op, 'Resumen por Colaborador')
        self.client.force_login(self.user)

        resp_inicio_op = self.client.get(reverse('gestion_inicio'))
        self.assertContains(resp_inicio_op, 'Gestión Territorial')
        self.assertContains(resp_inicio_op, 'Padrón y Comunidad')
        self.assertNotContains(resp_inicio_op, 'CRUD Delegaciones')

    def test_crear_vecino_crea_usuario_cliente_fuera_de_tabla_usuarios_y_overflow_perfil(self):
        admin = User.objects.create_superuser('admin_vec_usr', 'avu@example.test', 'Admin123!')
        sector = Sector.objects.create(nombre='Sector Prueba Usuario', delegacion=self.delegacion, estado='Activo')
        rut_vec = '11.111.111-1'
        rut_sin_puntos = '11111111-1'

        self.client.force_login(admin)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        resp_post = self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Ximena ' + ('x' * 130),
            'rut': rut_vec,
            'correo': 'ximena.vecina@example.test',
            'direccion': 'Av. Balmaceda 1234',
            'telefono': '+56 9 8123 4567',
            'sector_id': sector.id,
            'estado': 'Activo',
        })
        self.assertRedirects(resp_post, reverse('gestion_vecinos'))

        vec_creado = Vecino.objects.get(rut=rut_vec)
        user_vec = User.objects.get(username=rut_vec)
        self.assertFalse(user_vec.is_staff)
        self.assertEqual(user_vec.email, 'ximena.vecina@example.test')

        # Aparece en la tabla de Vecinos, pero NO en la tabla de Usuarios ni en colaboradores del Tubo
        resp_vec = self.client.get(reverse('gestion_vecinos'))
        self.assertContains(resp_vec, rut_vec)
        self.assertContains(resp_vec, 'ximena.vecina@example.test')

        resp_usr = self.client.get(reverse('gestion_usuarios'))
        uids_tabla_usuarios = {f.user_id for f in resp_usr.context['funcionarios']}
        self.assertNotIn(user_vec.id, uids_tabla_usuarios)

        resp_tubo_col = self.client.get(reverse('gestion_tubo') + '?tab=colaboradores&delegacion=todas')
        colab_uids = {c['user_id'] for c in resp_tubo_col.context['resumen_colaboradores']}
        self.assertNotIn(user_vec.id, colab_uids)

        # El vecino puede acceder a su portal ciudadano y perfil tras cambio inicial de contraseña
        from core.views import _obtener_vecino_de_cliente
        self.assertEqual(_obtener_vecino_de_cliente(user_vec).id, vec_creado.id)
        func_vec = Funcionario.objects.get(user=user_vec)
        self.assertTrue(func_vec.debe_cambiar_contrasena)
        func_vec.debe_cambiar_contrasena = False
        func_vec.save(update_fields=['debe_cambiar_contrasena'])

        self.client.force_login(user_vec)
        resp_portal = self.client.get(reverse('portal_cliente'))
        self.assertEqual(resp_portal.status_code, 200)
        self.assertContains(resp_portal, '[overflow-wrap:anywhere]')

        resp_perfil = self.client.get(reverse('perfil_usuario'))
        self.assertEqual(resp_perfil.status_code, 200)
        self.assertContains(resp_perfil, '[overflow-wrap:anywhere]')
        self.assertContains(resp_perfil, 'truncate')

        # Eliminar el vecino desactiva su usuario asociado
        self.client.force_login(admin)
        self.client.post(reverse('gestion_vecinos_eliminar', args=[vec_creado.id]))
        user_vec.refresh_from_db()
        self.assertFalse(user_vec.is_active)

    def test_tubo_nueva_atencion_requiere_delegacion_activa_y_codigos_automaticos(self):
        admin = User.objects.create_superuser('admin_cod_auto', 'aca@example.test', 'Admin123!')
        self.client.force_login(admin)

        # 1. Sin delegación activa: aviso unificado y abrir_tubo=False
        resp_tubo_global = self.client.get(reverse('gestion_tubo'))
        self.assertContains(resp_tubo_global, 'Selecciona una delegación activa para registrar')
        self.assertNotContains(resp_tubo_global, 'href="/gestion/atenciones/?abrir_tubo=1"')
        resp_atn_global = self.client.get(reverse('gestion_atenciones') + '?abrir_tubo=1')
        self.assertFalse(resp_atn_global.context['abrir_tubo'])

        # Con delegación activa: enlace habilitado y abrir_tubo=True
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()
        resp_tubo_del = self.client.get(reverse('gestion_tubo'))
        self.assertContains(resp_tubo_del, 'href="/gestion/atenciones/?abrir_tubo=1"')
        resp_atn_del = self.client.get(reverse('gestion_atenciones') + '?abrir_tubo=1')
        self.assertTrue(resp_atn_del.context['abrir_tubo'])

        # 2. En los formularios de creación no existe campo de ingreso de código y se autogeneran
        for url_name in (
            'gestion_delegaciones',
            'gestion_sectores',
            'gestion_roles',
            'gestion_tipo_atencion',
            'gestion_sub_atencion',
            'gestion_metas',
        ):
            html = self.client.get(reverse(url_name)).content.decode('utf-8')
            self.assertNotIn('se genera automáticamente', html)
            self.assertNotIn('placeholder="Autogenerado"', html)

        self.client.post(reverse('gestion_delegaciones'), {'nombre': 'Delegación Auto', 'codigo': 'MANUAL', 'comuna': 'La Serena', 'estado': 'Activa'})
        del_auto = Delegacion.objects.get(nombre='Delegación Auto')
        self.assertTrue(del_auto.codigo.startswith('DEL'))

        self.client.post(reverse('gestion_roles'), {'nombre_rol': 'Rol Auto', 'codigo': 'MANUAL', 'alcance': 'Delegación', 'estado': 'Activo'})
        rol_auto = Rol.objects.get(nombre_rol='Rol Auto')
        self.assertTrue(rol_auto.codigo.startswith('ROL'))

        self.client.post(reverse('gestion_tipo_atencion'), {'nombre': 'Tipo Auto', 'codigo': 'MANUAL', 'estado': 'Activo'})
        ta_auto = TipoAtencion.objects.get(nombre='Tipo Auto')
        self.assertTrue(ta_auto.codigo.startswith('TA'))

        self.client.post(reverse('gestion_sub_atencion'), {'nombre': 'Sub Auto', 'tipo_atencion_id': ta_auto.id, 'codigo': 'MANUAL', 'estado': 'Activa'})
        sa_auto = SubAtencion.objects.get(nombre='Sub Auto')
        self.assertTrue(sa_auto.codigo.startswith('SA'))

        self.client.post(reverse('gestion_metas'), {'nombre_item': 'Ítem Auto', 'codigo': 'MANUAL', 'estado': 'Activo'})
        it_auto = ItemMedicion.objects.get(nombre_item='Ítem Auto')
        self.assertTrue(it_auto.codigo.startswith('IT'))

        self.client.post(reverse('gestion_sectores'), {'nombre': 'Sector Auto', 'codigo': 'MANUAL', 'estado': 'Activo'})
        sec_auto = Sector.objects.get(nombre='Sector Auto')
        self.assertTrue(sec_auto.codigo.startswith('SEC'))

    def test_periodo_formato_dmy_validacion_pasado_y_mini_calendario(self):
        from django.utils import timezone
        admin = User.objects.create_superuser('admin_per_dmy', 'apd@example.test', 'Admin123!')
        self.client.force_login(admin)

        hoy = timezone.localdate()
        ayer = hoy - datetime.timedelta(days=1)
        futuro = hoy + datetime.timedelta(days=10)
        futuro_fin = hoy + datetime.timedelta(days=20)

        url_periodos = reverse('gestion_metas') + '?tab=periodos'

        # Rechazar creación de período con fecha pasada
        resp_pasado = self.client.post(reverse('gestion_metas'), {
            'accion': 'crear_periodo',
            'fecha_inicio': ayer.isoformat(),
            'fecha_termino': futuro.isoformat(),
            'dias_computables': '12',
            'estado': 'Abierto',
        })
        self.assertRedirects(resp_pasado, url_periodos)
        self.assertFalse(Periodo.objects.filter(fecha_inicio=ayer).exists())

        # Permitir creación desde hoy en adelante y verificar formato DD-MM-YYYY y mini-calendario
        resp_ok = self.client.post(reverse('gestion_metas'), {
            'accion': 'crear_periodo',
            'fecha_inicio': futuro.isoformat(),
            'fecha_termino': futuro_fin.isoformat(),
            'dias_computables': '11',
            'estado': 'Abierto',
        })
        self.assertRedirects(resp_ok, url_periodos)
        p_creado = Periodo.objects.get(fecha_inicio=futuro, fecha_termino=futuro_fin)
        texto_esperado = f"{futuro.strftime('%d-%m-%Y')} a {futuro_fin.strftime('%d-%m-%Y')}"
        self.assertEqual(str(p_creado), texto_esperado)

        resp_get = self.client.get(reverse('gestion_metas'))
        self.assertEqual(resp_get.context['tab'], 'periodos')
        html_metas = resp_get.content.decode('utf-8')
        self.assertLess(html_metas.index('?tab=periodos'), html_metas.index('?tab=items'))
        self.assertLess(
            html_metas.index('id="periodos-rangos-existentes"'),
            html_metas.index('function abrirModalCrearPeriodo()'),
        )
        script_slice = html_metas[
            html_metas.index('function verDetalle('):html_metas.index('function abrirModalCrearPeriodo()')
        ]
        self.assertNotIn('</script>', script_slice)
        self.assertContains(resp_get, texto_esperado)
        self.assertContains(resp_get, 'mini-cal-new-dias')
        self.assertContains(resp_get, 'mini-cal-edit-dias')
        self.assertContains(resp_get, f'min="{hoy.isoformat()}"')
        self.assertContains(resp_get, 'Días Totales')
        self.assertContains(resp_get, 'Días Hábiles')

        # Rechazar creación si choca aunque sea 1 solo día con un período existente
        resp_choque = self.client.post(reverse('gestion_metas'), {
            'accion': 'crear_periodo',
            'fecha_inicio': futuro_fin.isoformat(),
            'fecha_termino': (futuro_fin + datetime.timedelta(days=5)).isoformat(),
            'dias_computables': '6',
            'estado': 'Abierto',
        })
        self.assertRedirects(resp_choque, url_periodos)
        self.assertFalse(Periodo.objects.filter(fecha_inicio=futuro_fin).exists())

        # Permitir edición modificando fechas hacia días anteriores (si no choca con otro período)
        resp_edit_past = self.client.post(reverse('gestion_metas'), {
            'accion': 'editar_periodo',
            'periodo_id': p_creado.id,
            'fecha_inicio': ayer.isoformat(),
            'fecha_termino': futuro_fin.isoformat(),
            'dias_computables': '22',
            'estado': 'Abierto',
        })
        self.assertRedirects(resp_edit_past, url_periodos)
        p_creado.refresh_from_db()
        self.assertEqual(p_creado.fecha_inicio, ayer)

        # Restaurar rango futuro para pruebas de ordenamiento y validar choque en edición contra otro período
        p_extra = Periodo.objects.create(
            fecha_inicio=hoy + datetime.timedelta(days=25),
            fecha_termino=hoy + datetime.timedelta(days=28),
            dias_computables=4,
            estado='Abierto',
        )
        resp_edit_choque = self.client.post(reverse('gestion_metas'), {
            'accion': 'editar_periodo',
            'periodo_id': p_creado.id,
            'fecha_inicio': futuro.isoformat(),
            'fecha_termino': p_extra.fecha_inicio.isoformat(),
            'dias_computables': '16',
            'estado': 'Abierto',
        })
        self.assertRedirects(resp_edit_choque, url_periodos)
        p_creado.refresh_from_db()
        self.assertEqual(p_creado.fecha_inicio, ayer)
        p_extra.delete()

        # Verificar orden por fecha, paginación y exportación Excel en pestaña Fechas / Períodos
        for idx in range(1, 6):
            Periodo.objects.create(
                fecha_inicio=hoy + datetime.timedelta(days=30 + idx * 10),
                fecha_termino=hoy + datetime.timedelta(days=35 + idx * 10),
                dias_computables=6,
                estado='Abierto',
            )
        resp_ord_asc = self.client.get(url_periodos + '&orden_per=fecha_inicio&page_size=5&page_per=1')
        inicios_asc = [p.fecha_inicio for p in resp_ord_asc.context['periodos']]
        self.assertEqual(inicios_asc, sorted(inicios_asc))
        self.assertEqual(len(inicios_asc), 5)
        self.assertTrue(resp_ord_asc.context['page_obj_per'].has_next())

        resp_ord_p2 = self.client.get(url_periodos + '&orden_per=fecha_inicio&page_size=5&page_per=2')
        self.assertGreaterEqual(len(resp_ord_p2.context['periodos']), 1)

        resp_excel = self.client.get(url_periodos + '&export=excel')
        self.assertEqual(resp_excel.status_code, 200)
        hoy_str = hoy.strftime('%d-%m-%Y')
        self.assertEqual(
            resp_excel['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        self.assertEqual(
            resp_excel['Content-Disposition'],
            f'attachment; filename="Periodos_{hoy_str}.xlsx"',
        )
        import openpyxl
        wb_per = openpyxl.load_workbook(BytesIO(resp_excel.content))
        ws_per = wb_per.active
        valores_per = [[cell.value for cell in row] for row in ws_per.iter_rows()]
        self.assertIn('Fecha de Inicio', valores_per[0])
        self.assertIn('Días Totales', valores_per[0])
        self.assertIn('Días Hábiles', valores_per[0])
        self.assertTrue(any(ayer.strftime('%d-%m-%Y') in row for row in valores_per))

        # Si se omite dias_computables al crear, usa días completos (ej: 01-07 al 30-09 => 91 días)
        f_jul = hoy + datetime.timedelta(days=500)
        f_sep = f_jul + datetime.timedelta(days=91)
        resp_auto = self.client.post(reverse('gestion_metas'), {
            'accion': 'crear_periodo',
            'fecha_inicio': f_jul.isoformat(),
            'fecha_termino': f_sep.isoformat(),
            'dias_computables': '',
            'estado': 'Abierto',
        })
        self.assertRedirects(resp_auto, url_periodos)
        p_auto = Periodo.objects.get(fecha_inicio=f_jul, fecha_termino=f_sep)
        self.assertEqual(p_auto.dias_computables, 91)
        self.assertLess(p_auto.dias_habiles(), 91)

        resp_xlsx = self.client.get(reverse('gestion_vecinos') + '?export=excel')
        self.assertEqual(resp_xlsx.status_code, 200)
        self.assertEqual(
            resp_xlsx['Content-Disposition'],
            f'attachment; filename="Vecinos_{hoy_str}.xlsx"',
        )

        # Todos los módulos con exportación Excel usan el mismo formato nativo .xlsx
        for export_url in (
            reverse('gestion_delegaciones') + '?export=excel',
            reverse('gestion_roles') + '?export=excel',
            reverse('gestion_usuarios') + '?export=excel',
            reverse('gestion_metas') + '?tab=items&export=excel',
            reverse('gestion_tipo_atencion') + '?export=excel',
            reverse('gestion_areas_apoyo') + '?export=excel',
            reverse('gestion_sub_atencion') + '?export=excel',
            reverse('gestion_reportes') + '?export=excel',
            reverse('gestion_tubo') + '?export=excel',
            reverse('gestion_atenciones') + '?export=excel',
            reverse('gestion_sectores') + '?export=excel',
            reverse('gestion_organizaciones') + '?export=excel',
        ):
            r_exp = self.client.get(export_url)
            self.assertEqual(r_exp.status_code, 200, f"Fallo exportando {export_url}")
            self.assertEqual(
                r_exp['Content-Type'],
                'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
                f"Se esperaba .xlsx en {export_url}",
            )
            self.assertTrue(r_exp['Content-Disposition'].endswith('.xlsx"'))

    def test_organizaciones_delegacion_bloqueada_sectores_fecha_y_boton_metas_eliminado(self):
        from django.utils import timezone
        admin = User.objects.create_superuser('admin_org_guard', 'aog@example.test', 'Admin123!')
        self.client.force_login(admin)

        # 1. En Ítems y Períodos, el botón duplicado "+ Agregar fecha de medición" fue eliminado
        resp_per_tab = self.client.get(reverse('gestion_metas') + '?tab=periodos')
        self.assertContains(resp_per_tab, 'Nueva Fecha de Medición')
        self.assertNotContains(resp_per_tab, 'Agregar fecha de medición')

        del_otra = Delegacion.objects.create(codigo='DEL-OT', nombre='Delegación Sur Test', estado='Activa')
        sec_principal = Sector.objects.create(nombre='Sector Principal', delegacion=self.delegacion, estado='Activo')
        sec_otra = Sector.objects.create(nombre='Sector Sur Oculto', delegacion=del_otra, estado='Activo')

        hoy = timezone.localdate()
        ayer = hoy - datetime.timedelta(days=1)
        futuro = hoy + datetime.timedelta(days=5)

        # 2. En modo Global (sin delegación activa) NO se permite crear organización y muestra aviso unificado
        resp_org_global = self.client.get(reverse('gestion_organizaciones'))
        self.assertContains(resp_org_global, 'Selecciona una delegación activa para registrar')
        self.assertNotContains(resp_org_global, 'onclick="abrirModalCrearOrg()"')
        self.assertEqual(resp_org_global.context['sectores'].count(), 0)

        antes = OrganizacionComunitaria.objects.count()
        self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'Org Sin Delegacion Activa',
            'delegacion_id': self.delegacion.id,
        })
        self.assertEqual(OrganizacionComunitaria.objects.count(), antes)

        # 3. Con delegación activa: delegación bloqueada, sectores solo de delegación activa y fecha inscripción >= hoy
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        resp_org_activa = self.client.get(reverse('gestion_organizaciones'))
        self.assertContains(resp_org_activa, 'onclick="abrirModalCrearOrg()"')
        sectores_ids = set(resp_org_activa.context['sectores'].values_list('id', flat=True))
        self.assertIn(sec_principal.id, sectores_ids)
        self.assertNotIn(sec_otra.id, sectores_ids)

        # Rechazar fecha de inscripción anterior a hoy
        self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'Org Fecha Pasada',
            'delegacion_id': del_otra.id,
            'fecha_inscripcion_registro': ayer.isoformat(),
        })
        self.assertFalse(OrganizacionComunitaria.objects.filter(nombre='Org Fecha Pasada').exists())

        # Crear con fecha válida usa obligatoriamente la delegación activa (ignora delegacion_id manipulada)
        self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'Org Delegacion Bloqueada',
            'email_contacto': 'delbloq@organizacion.test',
            'delegacion_id': del_otra.id,
            'sector_id': sec_principal.id,
            'fecha_inscripcion_registro': futuro.isoformat(),
        })
        org = OrganizacionComunitaria.objects.get(nombre='Org Delegacion Bloqueada')
        self.assertEqual(org.delegacion_id, self.delegacion.id)
        self.assertEqual(org.sector_id, sec_principal.id)
        self.assertEqual(org.fecha_inscripcion_registro, futuro)

        # Al editar no puede cambiar delegación ni asignar fecha de inscripción pasada
        self.client.post(reverse('gestion_organizaciones_editar', args=[org.id]), {
            'nombre': 'Org Delegacion Bloqueada Edit',
            'delegacion_id': del_otra.id,
            'fecha_inscripcion_registro': ayer.isoformat(),
        })
        org.refresh_from_db()
        self.assertEqual(org.nombre, 'Org Delegacion Bloqueada')
        self.assertEqual(org.delegacion_id, self.delegacion.id)
        self.assertEqual(org.fecha_inscripcion_registro, futuro)

        self.client.post(reverse('gestion_organizaciones_editar', args=[org.id]), {
            'nombre': 'Org Delegacion Bloqueada Edit',
            'delegacion_id': del_otra.id,
            'fecha_inscripcion_registro': hoy.isoformat(),
        })
        org.refresh_from_db()
        self.assertEqual(org.nombre, 'Org Delegacion Bloqueada Edit')
        self.assertEqual(org.delegacion_id, self.delegacion.id)
        self.assertEqual(org.fecha_inscripcion_registro, hoy)

        # Verificar etiqueta "Juntas de Vecinos y Organizaciones", sin candado en formularios y calendario clicable
        resp_ini = self.client.get(reverse('gestion_inicio'))
        self.assertContains(resp_ini, 'Juntas de Vecinos y Organizaciones')
        self.assertNotContains(resp_ini, 'JJVV y Organizaciones')
        self.assertContains(resp_org_activa, 'Juntas de Vecinos y Organizaciones')
        self.assertContains(resp_org_activa, 'window.SGR_CALENDAR')
        self.assertContains(resp_org_activa, 'sgr-date-picker')

        for mod_url in ('gestion_atenciones', 'gestion_sectores', 'gestion_vecinos', 'gestion_organizaciones'):
            resp_mod = self.client.get(reverse(mod_url))
            self.assertNotContains(resp_mod, 'data-lucide="lock"')

        # En Sectores el administrador siempre puede filtrar por delegación incluso con delegación activa
        resp_sec_con_activa = self.client.get(reverse('gestion_sectores'))
        self.assertContains(resp_sec_con_activa, 'id="filtro-del"')
        resp_sec_filtro = self.client.get(reverse('gestion_sectores') + f'?delegacion={del_otra.id}')
        self.assertContains(resp_sec_filtro, sec_otra.nombre)
        self.assertNotContains(resp_sec_filtro, sec_principal.nombre)

    def test_organizaciones_telefonos_por_cargo_y_contacto_prioritario(self):
        admin = User.objects.create_superuser('admin_prio_org', 'apo@example.test', 'Admin123!')
        self.client.force_login(admin)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        # Rechazar teléfono inválido en un cargo
        self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV Tel Malo',
            'contacto_prioritario': 'tesorero',
            'tesorero_nombre': 'Luis Rojas',
            'tesorero_telefono': '123',
        })
        self.assertFalse(OrganizacionComunitaria.objects.filter(nombre='JJVV Tel Malo').exists())

        # Crear con teléfonos en los 3 cargos y Tesorero como contacto prioritario
        resp_cre = self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV Prioridad Tesorero',
            'contacto_prioritario': 'tesorero',
            'presidente_nombre': 'Ana Presidente',
            'presidente_telefono': '911112222',
            'presidente_correo': 'pres@jjvv.test',
            'tesorero_nombre': 'Luis Tesorero',
            'tesorero_telefono': '933334444',
            'tesorero_correo': 'tes@jjvv.test',
            'secretario_nombre': 'Rosa Secretaria',
            'secretario_telefono': '955556666',
            'secretario_correo': 'sec@jjvv.test',
        })
        self.assertRedirects(resp_cre, reverse('gestion_organizaciones'))
        org = OrganizacionComunitaria.objects.get(nombre='JJVV Prioridad Tesorero')
        self.assertRegex(org.codigo, r'^JJVV-\d{6}$')
        self.assertEqual(org.contacto_prioritario, 'tesorero')
        self.assertEqual(org.representante_legal, 'Luis Tesorero')
        self.assertEqual(org.telefono_contacto, '+56 9 3333 4444')
        self.assertEqual(org.email_contacto, 'tes@jjvv.test')
        self.assertEqual(org.presidente_telefono, '+56 9 1111 2222')
        self.assertEqual(org.tesorero_telefono, '+56 9 3333 4444')
        self.assertEqual(org.secretario_telefono, '+56 9 5555 6666')

        org_cam = OrganizacionComunitaria.objects.create(
            nombre='Club Adulto Mayor Horizonte',
            tipo_organizacion='Club de Adulto Mayor',
            delegacion=self.delegacion,
            estado='Activa',
        )
        self.assertRegex(org_cam.codigo, r'^CAM-\d{6}$')
        resp_org_list = self.client.get(reverse('gestion_organizaciones'))
        self.assertContains(resp_org_list, org.codigo)
        self.assertContains(resp_org_list, org_cam.codigo)
        self.assertContains(resp_org_list, '>ID / RUT</th>')
        self.assertContains(resp_org_list, '>Contacto</th>')
        self.assertContains(resp_org_list, '>Representante</th>')

        # Al editar cambiando prioridad a Secretario, se actualiza automáticamente representante/teléfono
        resp_ed = self.client.post(reverse('gestion_organizaciones_editar', args=[org.id]), {
            'nombre': 'JJVV Prioridad Tesorero',
            'contacto_prioritario': 'secretario',
            'presidente_nombre': 'Ana Presidente',
            'presidente_telefono': '911112222',
            'presidente_correo': 'pres@jjvv.test',
            'tesorero_nombre': 'Luis Tesorero',
            'tesorero_telefono': '933334444',
            'tesorero_correo': 'tes@jjvv.test',
            'secretario_nombre': 'Rosa Secretaria',
            'secretario_telefono': '955556666',
            'secretario_correo': 'sec@jjvv.test',
        })
        self.assertRedirects(resp_ed, reverse('gestion_organizaciones'))
        org.refresh_from_db()
        self.assertEqual(org.contacto_prioritario, 'secretario')
        self.assertEqual(org.representante_legal, 'Rosa Secretaria')
        self.assertEqual(org.telefono_contacto, '+56 9 5555 6666')
        self.assertEqual(org.email_contacto, 'sec@jjvv.test')

        # Crear inline desde Atención Ciudadana con prioridad Secretario
        resp_at = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'crear_nueva_org': '1',
            'nueva_org_nombre': 'JJVV Inline Prioridad',
            'nueva_org_tipo': 'Junta de Vecinos',
            'nueva_org_contacto_prioritario': 'secretario',
            'nueva_org_secretario_nombre': 'Carla Secretaria',
            'nueva_org_secretario_telefono': '977778888',
            'nueva_org_secretario_correo': 'carla.inline@jjvv.test',
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'descripcion': 'Prueba prioridad contacto inline',
        })
        self.assertRedirects(resp_at, reverse('gestion_atenciones'))
        org_inline = OrganizacionComunitaria.objects.get(nombre='JJVV Inline Prioridad')
        self.assertEqual(org_inline.contacto_prioritario, 'secretario')
        self.assertEqual(org_inline.representante_legal, 'Carla Secretaria')
        self.assertEqual(org_inline.telefono_contacto, '+56 9 7777 8888')

    def test_listas_desplegables_buscables_con_rut_cargo_y_metadata(self):
        admin = User.objects.create_superuser('admin_combo', 'aco@example.test', 'Admin123!')
        rol = Rol.objects.create(nombre_rol='Operador', alcance='Delegación', estado='Activo')
        func_user = User.objects.create_user(
            username='op_combo', first_name='Mateo', last_name='Ríos', email='mr@example.test', password='User123!'
        )
        func = Funcionario.objects.create(
            user=func_user,
            identificador_institucional='12.345.678-5',
            delegacion=self.delegacion,
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=func, rol=rol)
        sector = Sector.objects.create(nombre='Sector Combo', delegacion=self.delegacion, estado='Activo')
        Vecino.objects.create(
            nombre='Vecina Lista', rut='11.111.111-1', delegacion=self.delegacion, sector=sector, estado='Activo'
        )
        OrganizacionComunitaria.objects.create(
            nombre='JJVV Lista Buscable', rut='65.123.456-7',
            numero_registro_pj='PJ-9081', registro_directiva_numero='DIR-314',
            delegacion=self.delegacion, sector=sector,
            representante_legal='Laura Dirigente', estado='Activa',
        )

        self.client.force_login(admin)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        resp_atn = self.client.get(reverse('gestion_atenciones'))
        self.assertContains(resp_atn, 'sgr-combo-menu')
        self.assertContains(resp_atn, 'data-search="Vecina Lista 11.111.111-1')
        self.assertContains(resp_atn, 'data-search="JJVV Lista Buscable 65.123.456-7 PJ-9081')
        self.assertContains(resp_atn, 'DIR-314')
        self.assertContains(resp_atn, 'Operador')
        # La línea principal del dropdown muestra solo el nombre corto (sin username ni cargo grande al lado)
        self.assertContains(resp_atn, 'value="Mateo Ríos"')
        self.assertNotContains(resp_atn, 'op_combo')

        resp_tubo = self.client.get(reverse('gestion_tubo'))
        self.assertContains(resp_tubo, 'data-search-select="true"')
        self.assertContains(resp_tubo, 'Sector Combo')
        self.assertNotContains(resp_tubo, 'JJVV Lista Buscable 65.123.456-7 PJ-9081')
        self.assertNotContains(resp_tubo, 'op_combo')
        self.assertNotContains(resp_tubo, 'Mateo Ríos · Operador')

        resp_rep = self.client.get(reverse('gestion_reportes'))
        self.assertContains(resp_rep, '12.345.678-5')
        self.assertContains(resp_rep, 'value="Mateo Ríos"')
        self.assertNotContains(resp_rep, 'op_combo')
        self.assertNotContains(resp_rep, 'value="Mateo Ríos (Gestor Social Senior)"')

    def test_custom_404_page_renders_with_debug_true_and_preserves_append_slash(self):
        admin = User.objects.create_superuser('admin_404', 'admin404@example.test', 'Admin123!')
        with self.settings(DEBUG=True):
            # Usuario anónimo y autenticado reciben la plantilla personalizada 404
            resp_anon = self.client.get('/gestion/atenciones/fgdgfdgdf')
            self.assertEqual(resp_anon.status_code, 404)
            self.assertContains(resp_anon, 'Página no encontrada', status_code=404)
            self.assertNotContains(resp_anon, 'Using the URLconf defined in', status_code=404)

            self.client.force_login(admin)
            resp_auth = self.client.get('/gestion/atenciones/fgdgfdgdf')
            self.assertEqual(resp_auth.status_code, 404)
            self.assertContains(resp_auth, 'Página no encontrada', status_code=404)
            self.assertNotContains(resp_auth, 'Using the URLconf defined in', status_code=404)

            # APPEND_SLASH sigue redirigiendo rutas válidas sin slash final
            resp_slash = self.client.get('/gestion/atenciones')
            self.assertEqual(resp_slash.status_code, 301)
            self.assertTrue(resp_slash['Location'].endswith('/gestion/atenciones/'))

    def test_custom_400_403_500_error_pages_render_with_debug_true(self):
        from django.http import HttpResponse, JsonResponse
        from django.test import Client, RequestFactory
        from core.middleware import CustomErrorPagesMiddleware

        rf = RequestFactory()
        with self.settings(DEBUG=True):
            # 400, 403 y 500 renderizan sus plantillas personalizadas
            for code, expected_text in (
                (400, 'Solicitud inválida'),
                (403, 'Acceso denegado'),
                (500, 'Error interno del servidor'),
            ):
                mw = CustomErrorPagesMiddleware(lambda req, c=code: HttpResponse('debug', status=c))
                resp = mw(rf.get('/gestion/'))
                self.assertEqual(resp.status_code, code)
                self.assertIn(expected_text, resp.content.decode('utf-8'))

            # Las respuestas JSON de error no se reemplazan por HTML
            mw_json = CustomErrorPagesMiddleware(lambda req: JsonResponse({'ok': False}, status=403))
            resp_json = mw_json(rf.post('/gestion/tubo/1/cambiar-estado/'))
            self.assertEqual(resp_json.status_code, 403)
            self.assertEqual(resp_json['Content-Type'], 'application/json')

            # CSRF 403 real en cliente HTTP muestra plantilla personalizada 403
            csrf_client = Client(enforce_csrf_checks=True)
            resp_csrf = csrf_client.post('/login/', {'username': 'x', 'password': 'y'})
            self.assertEqual(resp_csrf.status_code, 403)
            self.assertContains(resp_csrf, 'Acceso denegado', status_code=403)
            self.assertNotContains(resp_csrf, 'CSRF verification failed', status_code=403)

    def test_formulario_unico_atencion_checkboxes_y_combobox_autorestaurable(self):
        admin = User.objects.create_superuser('admin_uniq_at', 'uniq@example.test', 'Admin123!')
        self.client.force_login(admin)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        resp_get = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(resp_get.status_code, 200)
        # No deben existir las 3 pestañas anteriores
        self.assertNotContains(resp_get, 'id="tab-vecino-existente"')
        self.assertNotContains(resp_get, 'id="tab-vecino-organizacion"')
        self.assertNotContains(resp_get, 'id="tab-vecino-nuevo"')
        # Deben existir las dos opciones pequeñas en el formulario único + opción anidada de nueva organización
        self.assertContains(resp_get, 'id="chk_nuevo_vecino"')
        self.assertContains(resp_get, 'Registrar nuevo vecino')
        self.assertContains(resp_get, 'id="chk_representa_org"')
        self.assertContains(resp_get, 'Representa JJVV o Organización')
        self.assertContains(resp_get, 'id="crear_nueva_org_chk"')
        self.assertContains(resp_get, 'Registrar nueva organización')
        # Lógica JS para limpiar al empezar a escribir y restaurar al salir sin cambio
        self.assertContains(resp_get, 'beginEditSession')
        self.assertContains(resp_get, 'restorePreviousValue')
        self.assertContains(resp_get, 'stripPrevFromIME')
        # Formularios embebidos idénticos a los módulos de Vecinos y Organizaciones (correo obligatorio y sin tipo de gestión inicial)
        self.assertContains(resp_get, 'name="nuevo_vecino_correo"')
        self.assertNotContains(resp_get, 'name="nuevo_vecino_tipo_gestion_id"')
        self.assertNotContains(resp_get, 'Tipo de Gestión Inicial')
        self.assertContains(resp_get, 'name="nuevo_vecino_estado"')
        resp_vec_get = self.client.get(reverse('gestion_vecinos'))
        self.assertEqual(resp_vec_get.status_code, 200)
        self.assertNotContains(resp_vec_get, 'Tipo de Gestión Inicial')
        self.assertContains(resp_get, 'name="nueva_org_domicilio_legal"')
        self.assertContains(resp_get, 'name="nueva_org_socios_activos"')
        self.assertContains(resp_get, 'name="nueva_org_fecha_constitucion"')
        self.assertContains(resp_get, 'name="nueva_org_numero_registro_pj"')
        self.assertContains(resp_get, 'name="nueva_org_fecha_inscripcion_registro"')
        self.assertContains(resp_get, 'name="nueva_org_registro_directiva_numero"')
        self.assertContains(resp_get, 'name="nueva_org_rut"')
        self.assertContains(resp_get, 'name="nueva_org_email_contacto"')
        self.assertContains(resp_get, 'name="nueva_org_directiva_actual"')
        self.assertContains(resp_get, 'name="nueva_org_observaciones"')

        org_sector = Sector.objects.create(
            nombre='Sector Unificado',
            delegacion=self.delegacion,
            estado='Activo',
        )

        # Rechazar creación de vecino sin correo (tanto en módulo Vecinos como en Atención)
        resp_vec_no_email = self.client.post(reverse('gestion_vecinos'), {
            'nombre': 'Vecino Sin Correo',
            'rut': '19.111.222-4',
            'sector_id': org_sector.id,
            'estado': 'Activo',
        })
        self.assertRedirects(resp_vec_no_email, reverse('gestion_vecinos'))
        self.assertFalse(Vecino.objects.filter(rut='19.111.222-4').exists())

        # Lógica JS para mantener el vecino arriba al marcar JJVV y desplegar organización abajo
        self.assertContains(resp_get, 'Vecino solicitante / representante')
        self.assertContains(resp_get, "actualizarModoSolicitante('org')")

        # POST 1: Registrar nuevo vecino con correo obligatorio mediante chk_nuevo_vecino
        item_uniq = ItemMedicion.objects.create(codigo='IT001', nombre_item='Atención de usuario teléfono y presencial', estado='Activo')
        resp_post_vec = self.client.post(reverse('gestion_atenciones'), {
            'chk_nuevo_vecino': '1',
            'nuevo_vecino_nombre': 'Rosa Dirigente',
            'nuevo_vecino_rut': '12.345.678-5',
            'nuevo_vecino_correo': 'rosa.dirigente@example.test',
            'nuevo_vecino_sector_id': org_sector.id,
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'item_id': item_uniq.id,
            'descripcion': 'Solicitud de vecino nuevo en formulario único',
            'origen': 'EXT',
            'responsable_id': admin.id,
        })
        self.assertRedirects(resp_post_vec, reverse('gestion_atenciones'))
        at_vec = AtencionCiudadana.objects.filter(descripcion__icontains='Solicitud de vecino nuevo').first()
        self.assertIsNotNone(at_vec)
        self.assertIsNotNone(at_vec.vecino)
        self.assertIsNone(at_vec.organizacion)
        self.assertEqual(at_vec.vecino.nombre, 'Rosa Dirigente')
        self.assertTrue(User.objects.filter(username='12.345.678-5', email='rosa.dirigente@example.test').exists())

        # POST 2: Al ingresar un vecino arriba y marcar Representa JJVV o Organización abajo, conserva el vecino y valida su directiva
        resp_post_org = self.client.post(reverse('gestion_atenciones'), {
            'chk_representa_org': '1',
            'crear_nueva_org': '1',
            'vecino_id': at_vec.vecino.id,
            'solicitante': f'{at_vec.vecino.nombre} ({at_vec.vecino.rut})',
            'nueva_org_nombre': 'JJVV Unificada',
            'nueva_org_tipo_organizacion': 'Junta de Vecinos',
            'nueva_org_domicilio_legal': 'Calle Central 100',
            'nueva_org_socios_activos': '42',
            'nueva_org_numero_registro_pj': 'PJ-7788',
            'nueva_org_registro_directiva_numero': 'DIR-990',
            'nueva_org_presidente_nombre': 'Rosa Dirigente',
            'nueva_org_presidente_rut': '12.345.678-5',
            'nueva_org_email_contacto': 'jjvv.unificada@example.test',
            'nueva_org_sector_id': org_sector.id,
            'tipo_atencion_id': self.tipo.id,
            'sub_atencion_id': self.sub.id,
            'item_id': item_uniq.id,
            'descripcion': 'Solicitud exclusiva de JJVV en formulario único',
            'origen': 'EXT',
            'responsable_id': admin.id,
        })
        self.assertRedirects(resp_post_org, reverse('gestion_atenciones'))
        at_org = AtencionCiudadana.objects.filter(descripcion__icontains='Solicitud exclusiva de JJVV').first()
        self.assertIsNotNone(at_org)
        self.assertEqual(at_org.vecino, at_vec.vecino)
        self.assertIsNotNone(at_org.organizacion)
        self.assertEqual(at_org.organizacion.nombre, 'JJVV Unificada')
        self.assertEqual(at_org.organizacion.socios_activos, 42)
        self.assertEqual(at_org.organizacion.numero_registro_pj, 'PJ-7788')

        # Verificar tarjetas interactivas en inicio y reportes (todos los perfiles internos)
        resp_inicio = self.client.get(reverse('gestion_inicio'))
        self.assertContains(resp_inicio, f'href="{reverse("gestion_atenciones")}?estado=Resuelta"')
        resp_rep = self.client.get(reverse('gestion_reportes'))
        self.assertContains(resp_rep, f'href="{reverse("gestion_atenciones")}?estado=Resuelta')
        self.assertContains(resp_rep, f'href="{reverse("gestion_atenciones")}?estado=En+proceso')

        # Verificar tarjetas interactivas en Portal Cliente (Total, Registradas, En Proceso, Resueltas)
        vec_user = User.objects.get(username='12.345.678-5')
        vec_user.funcionario.debe_cambiar_contrasena = False
        vec_user.funcionario.save()
        AtencionCiudadana.objects.create(
            solicitante='Rosa Dirigente (12.345.678-5)',
            vecino=at_vec.vecino,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Atención en proceso del cliente',
            estado='En proceso',
            creado_por=admin,
            usuario_responsable=admin,
        )
        AtencionCiudadana.objects.create(
            solicitante='Rosa Dirigente (12.345.678-5)',
            vecino=at_vec.vecino,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Atención resuelta del cliente',
            estado='Resuelta',
            creado_por=admin,
            usuario_responsable=admin,
        )
        self.client.force_login(vec_user)
        resp_cli = self.client.get(reverse('portal_cliente'))
        self.assertContains(resp_cli, 'href="?estado=Registrada"')
        self.assertContains(resp_cli, 'href="?estado=En+proceso"')
        self.assertContains(resp_cli, 'href="?estado=Resuelta"')

        resp_cli_proc = self.client.get(reverse('portal_cliente') + '?estado=En+proceso')
        self.assertContains(resp_cli_proc, 'Atención en proceso del cliente')
        self.assertNotContains(resp_cli_proc, 'Atención resuelta del cliente')

        resp_cli_res = self.client.get(reverse('portal_cliente') + '?estado=Resuelta')
        self.assertContains(resp_cli_res, 'Atención resuelta del cliente')
        self.assertNotContains(resp_cli_res, 'Atención en proceso del cliente')

    def test_nombres_estructurados_vecino_y_login_con_rut_o_correo(self):
        admin = User.objects.create_superuser('admin_nom4', 'nom4@example.test', 'Admin123!')
        self.client.force_login(admin)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        sector = Sector.objects.create(nombre='Sector Nombres', delegacion=self.delegacion, estado='Activo')

        # Verificar etiquetas "Funcionarios" en inicio/sidebar y 4 campos de nombre en Vecinos
        resp_inicio = self.client.get(reverse('gestion_inicio'))
        self.assertContains(resp_inicio, 'Funcionarios')
        self.assertContains(resp_inicio, 'CRUD Funcionarios')

        resp_vec_get = self.client.get(reverse('gestion_vecinos'))
        self.assertContains(resp_vec_get, 'name="primer_nombre"')
        self.assertContains(resp_vec_get, 'name="segundo_nombre"')
        self.assertContains(resp_vec_get, 'name="apellido_paterno"')
        self.assertContains(resp_vec_get, 'name="apellido_materno"')

        # Crear vecino con los 4 campos de nombre + correo obligatorio
        mail.outbox.clear()
        resp_vec_post = self.client.post(reverse('gestion_vecinos'), {
            'primer_nombre': 'Camila',
            'segundo_nombre': 'Andrea',
            'apellido_paterno': 'Pérez',
            'apellido_materno': 'Muñoz',
            'rut': '17.654.321-3',
            'correo': 'camila.perez@example.test',
            'sector_id': sector.id,
            'estado': 'Activo',
        })
        self.assertRedirects(resp_vec_post, reverse('gestion_vecinos'))
        vec = Vecino.objects.get(rut='17.654.321-3')
        self.assertEqual(vec.nombre, 'Camila Andrea Pérez Muñoz')
        self.assertEqual(vec.get_partes_nombre(), ('Camila', 'Andrea', 'Pérez', 'Muñoz'))

        user_vec = User.objects.get(email='camila.perez@example.test')
        user_vec.set_password('Vecina123!')
        user_vec.save()
        user_vec.funcionario.debe_cambiar_contrasena = False
        user_vec.funcionario.save()

        # Vecino puede ingresar con RUT formateado, RUT sin puntos/guion o correo
        self.client.logout()
        for ident in ('17.654.321-3', '176543213', 'camila.perez@example.test'):
            resp_in = self.client.post(reverse('login'), {
                'username': ident,
                'password': 'Vecina123!',
            })
            self.assertRedirects(resp_in, reverse('portal_cliente'), fetch_redirect_response=False)
            self.client.post(reverse('logout'))

        # En Mi Perfil los 4 campos de nombre/apellido y RUT son solo lectura y no mutan por POST
        self.client.force_login(user_vec)
        resp_perfil_get = self.client.get(reverse('perfil_usuario'))
        self.assertContains(resp_perfil_get, 'value="Camila"')
        self.assertContains(resp_perfil_get, 'value="Andrea"')
        self.assertContains(resp_perfil_get, 'value="Pérez"')
        self.assertContains(resp_perfil_get, 'value="Muñoz"')
        self.assertContains(resp_perfil_get, 'value="17.654.321-3"')
        self.assertNotContains(resp_perfil_get, 'name="first_name"')
        self.assertNotContains(resp_perfil_get, 'name="last_name"')

        resp_perfil_post = self.client.post(reverse('perfil_usuario'), {
            'accion': 'actualizar_datos',
            'first_name': 'Hackeado',
            'email': 'camila.nuevo@example.test',
            'telefono': '+56 9 9988 7766',
        })
        self.assertRedirects(resp_perfil_post, reverse('perfil_usuario'))
        user_vec.refresh_from_db()
        vec.refresh_from_db()
        self.assertEqual(user_vec.first_name, 'Camila Andrea Pérez Muñoz')
        self.assertEqual(user_vec.email, 'camila.nuevo@example.test')
        self.assertEqual(vec.telefono, '+56 9 9988 7766')
        # Arriba en el perfil debe verse solo primer nombre + apellido paterno
        self.assertContains(resp_perfil_get, 'Camila Pérez')
        self.assertNotContains(resp_perfil_get, 'Camila Andrea Pérez Muñoz')

        # Verificar que funcionario con 4 nombres muestre Primer Nombre + Apellido Paterno arriba y en tablas
        func_u = User.objects.create_user(
            username='mgonzalez',
            first_name='María Isabel González Rojas',
            email='mg@example.test',
            password='User123!',
            is_staff=True,
        )
        rol_op = Rol.objects.create(nombre_rol='Operador', alcance='Delegación', estado='Activo')
        func_obj = Funcionario.objects.create(
            user=func_u,
            identificador_institucional='FUN-CORTO',
            rut='16.777.888-1',
            primer_nombre='María',
            segundo_nombre='Isabel',
            apellido_paterno='González',
            apellido_materno='Rojas',
            delegacion=self.delegacion,
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=func_obj, rol=rol_op)
        AtencionCiudadana.objects.create(
            solicitante='Camila Pérez (17.654.321-3)',
            vecino=vec,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Atención para verificar nombre corto en tabla',
            creado_por=func_u,
            usuario_responsable=func_u,
            va_a_tubo=True,
            fecha_compromiso=datetime.date.today(),
        )

        self.client.force_login(admin)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()
        resp_usr_tbl = self.client.get(reverse('gestion_usuarios'))
        self.assertContains(resp_usr_tbl, '>María González</span>')
        for url in (
            reverse('gestion_atenciones'),
            reverse('gestion_inicio'),
            reverse('gestion_tubo'),
        ):
            resp_tbl = self.client.get(url)
            self.assertContains(resp_tbl, 'María González')
            self.assertNotContains(resp_tbl, 'María Isabel González Rojas')

        self.client.force_login(func_u)
        resp_func_home = self.client.get(reverse('gestion_atenciones'))
        self.assertContains(resp_func_home, 'María González')

    def test_database_tables_in_english(self):
        from django.apps import apps
        from django.db import connection

        expected = {
            ('accounts', 'Delegacion'): 'accounts_delegation',
            ('accounts', 'Sector'): 'accounts_sector',
            ('accounts', 'Cargo'): 'accounts_position',
            ('accounts', 'Funcionario'): 'accounts_staff',
            ('accounts', 'Rol'): 'accounts_role',
            ('accounts', 'FuncionarioRol'): 'accounts_staff_role',
            ('activities', 'Actividad'): 'activities_activity',
            ('activities', 'Evidencia'): 'activities_evidence',
            ('activities', 'ValidacionEvidencia'): 'activities_evidence_validation',
            ('activities', 'AtencionSocialGestion'): 'activities_social_management',
            ('activities', 'OrganizacionComunitaria'): 'activities_community_organization',
            ('activities', 'Vecino'): 'activities_neighbor',
            ('activities', 'AtencionCiudadana'): 'activities_citizen_request',
            ('agenda', 'CompromisoAgenda'): 'agenda_commitment',
            ('agenda', 'AjusteDesempenio'): 'agenda_performance_adjustment',
            ('configuration', 'Periodo'): 'configuration_period',
            ('configuration', 'TipoAtencion'): 'configuration_request_type',
            ('configuration', 'SubAtencion'): 'configuration_request_subtype',
            ('configuration', 'CatalogoActividad'): 'configuration_activity_catalog',
            ('configuration', 'ItemMedicion'): 'configuration_measurement_item',
            ('configuration', 'ConfiguracionMeta'): 'configuration_goal_configuration',
        }
        actual_tables = set(connection.introspection.table_names())
        for (app_label, model_name), table_name in expected.items():
            model = apps.get_model(app_label, model_name)
            self.assertEqual(model._meta.db_table, table_name)
            self.assertIn(table_name, actual_tables)

        admin = User.objects.create_superuser('admin_en', 'adminen@example.test', 'Admin123!')
        self.client.force_login(admin)
        resp_admin = self.client.get('/admin/')
        self.assertEqual(resp_admin.status_code, 200)
        for en_label in (
            'Delegations', 'Positions', 'Staff', 'Staff Roles', 'Roles',
            'Sectors / Territories', 'Activities', 'Citizen Requests',
            'Social Managements', 'Evidences',
            'Evidence Validations', 'Neighbors', 'Commitments',
            'Performance Adjustments', 'Periods', 'Activity Catalogs',
            'Measurement Items', 'Goal Configurations',
        ):
            self.assertContains(resp_admin, en_label)
        for es_label in ('Delegacions', 'Actividads', 'Atencion ciudadanas', 'Cargos', 'Vecinos'):
            self.assertNotContains(resp_admin, es_label)

    def test_usuario_organizacion_provisoria_correo_y_portal(self):
        from django.core import mail
        from django.contrib.auth.models import User
        from django.utils import timezone
        from accounts.models import Delegacion, Sector, Rol, Funcionario, FuncionarioRol
        from agenda.models import CompromisoAgenda
        import re

        admin = User.objects.create_superuser('admin_org_usr', 'adminorgu@example.test', 'Admin123!')
        self.client.force_login(admin)
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()

        sec = Sector.objects.create(nombre='Sector Org Portal', delegacion=self.delegacion, estado='Activo')
        vec_existente = Vecino.objects.create(
            nombre='Raúl Andrés Gómez Tapia',
            primer_nombre='Raúl',
            segundo_nombre='Andrés',
            apellido_paterno='Gómez',
            apellido_materno='Tapia',
            rut='8.765.432-K',
            telefono='+56 9 4444 5555',
            delegacion=self.delegacion,
            sector=sec,
            estado='Activo',
        )

        # GET Organizaciones verifica búsqueda de vecinos en directiva, opción "Registrar nuevo vecino" con formulario completo
        # de vecinos y sin texto Opcional en editar
        resp_org_get = self.client.get(reverse('gestion_organizaciones'))
        self.assertEqual(resp_org_get.status_code, 200)
        self.assertContains(resp_org_get, 'id="vecinos-directiva-list"')
        self.assertContains(resp_org_get, 'value="Raúl Gómez"')
        self.assertContains(resp_org_get, 'name="presidente_vecino_id"')
        self.assertContains(resp_org_get, 'name="presidente_primer_nombre" data-rep-field="primer_nombre" readonly')
        self.assertContains(resp_org_get, 'name="presidente_rut" data-rep-field="rut" readonly')
        self.assertContains(resp_org_get, 'name="presidente_nuevo_vecino"')
        self.assertContains(resp_org_get, 'name="presidente_vecino_primer_nombre"')
        self.assertContains(resp_org_get, 'name="presidente_vecino_segundo_nombre"')
        self.assertContains(resp_org_get, 'name="presidente_vecino_apellido_materno"')
        self.assertContains(resp_org_get, 'name="presidente_vecino_direccion"')
        self.assertNotContains(resp_org_get, '(Opcional — si se deja vacío usa el del contacto prioritario)')

        # 1. Rechaza crear organización si no se ingresa correo institucional ni en directiva
        antes = OrganizacionComunitaria.objects.count()
        resp_no_mail = self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV Sin Correo',
            'tipo_organizacion': 'Junta de Vecinos',
            'sector_id': sec.id,
        })
        self.assertRedirects(resp_no_mail, reverse('gestion_organizaciones'))
        self.assertEqual(OrganizacionComunitaria.objects.count(), antes)

        # 2. Al crear organización usando el formulario completo de nuevo vecino para Presidente + Tesorero manual,
        # crea usuario de la organización + envía provisoria + crea vecinos con datos completos en padrón
        mail.outbox.clear()
        resp_create = self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV Portal Las Compañías',
            'tipo_organizacion': 'Junta de Vecinos',
            'rut': '65.987.654-K',
            'domicilio_legal': 'Av. Viña del Mar 123',
            'socios_activos': '85',
            'numero_registro_pj': 'PJ-5544',
            'registro_directiva_numero': 'DIR-77',
            'sector_id': sec.id,
            'contacto_prioritario': 'presidente',
            'presidente_nuevo_vecino': '1',
            'presidente_vecino_primer_nombre': 'Carmen',
            'presidente_vecino_segundo_nombre': 'Elena',
            'presidente_vecino_apellido_paterno': 'Soto',
            'presidente_vecino_apellido_materno': 'Rivas',
            'presidente_vecino_rut': '11.111.111-1',
            'presidente_vecino_telefono': '912345678',
            'presidente_vecino_correo': 'contacto@jjvvcompanias.test',
            'presidente_vecino_direccion': 'Los Cipreses 400',
            'presidente_vecino_sector_id': sec.id,
            'presidente_vecino_estado': 'Activo',
            'tesorero_primer_nombre': 'Marta',
            'tesorero_apellido_paterno': 'Rojas',
            'tesorero_rut': '12.345.678-5',
            'tesorero_telefono': '922223333',
            'tesorero_correo': 'marta.tesorera@jjvvcompanias.test',
            'secretario_primer_nombre': 'Raúl',
            'secretario_apellido_paterno': 'Gómez',
            'secretario_rut': '8.765.432-K',
            'estado': 'Activa',
        })
        self.assertRedirects(resp_create, reverse('gestion_organizaciones'))
        org = OrganizacionComunitaria.objects.get(nombre='JJVV Portal Las Compañías')
        self.assertEqual(org.presidente_nombre, 'Carmen Soto')
        self.assertEqual(org.tesorero_nombre, 'Marta Rojas')
        self.assertEqual(org.secretario_nombre, 'Raúl Gómez')
        self.assertEqual(org.telefono_contacto, '+56 9 1234 5678')

        # Representantes que no existían fueron creados en Vecinos con sus campos completos; el existente se reutilizó sin duplicar
        vec_pres = Vecino.objects.filter(rut='11.111.111-1').first()
        self.assertIsNotNone(vec_pres)
        self.assertEqual(vec_pres.primer_nombre, 'Carmen')
        self.assertEqual(vec_pres.segundo_nombre, 'Elena')
        self.assertEqual(vec_pres.apellido_paterno, 'Soto')
        self.assertEqual(vec_pres.apellido_materno, 'Rivas')
        self.assertEqual(vec_pres.direccion, 'Los Cipreses 400')
        vec_tes = Vecino.objects.filter(rut='12.345.678-5').first()
        self.assertIsNotNone(vec_tes)
        self.assertEqual(vec_tes.primer_nombre, 'Marta')
        self.assertEqual(vec_tes.apellido_paterno, 'Rojas')
        self.assertEqual(Vecino.objects.filter(rut='8.765.432-K').count(), 1)
        user_org = User.objects.filter(email='contacto@jjvvcompanias.test').first()
        self.assertIsNotNone(user_org)
        self.assertFalse(user_org.is_staff)
        self.assertEqual(user_org.username, '65.987.654-K')

        func_org = Funcionario.objects.get(user=user_org)
        self.assertEqual(func_org.identificador_institucional, f'ORG-{org.id:05d}')
        self.assertTrue(func_org.debe_cambiar_contrasena)

        # No debe aparecer en la tabla administrativa de Funcionarios
        resp_func = self.client.get(reverse('gestion_usuarios'))
        self.assertNotContains(resp_func, '65.987.654-K')

        # Correo enviado con contraseña provisoria (al correo de la organización y opcionalmente a nuevo vecino representante con correo propio)
        emails_org = [e for e in mail.outbox if e.to == ['contacto@jjvvcompanias.test']]
        self.assertEqual(len(emails_org), 1)
        m = re.search(r'Contraseña provisoria:\s*(\S+)', emails_org[0].body)
        self.assertIsNotNone(m)
        prov_pwd = m.group(1)
        self.assertTrue(user_org.check_password(prov_pwd))
        self.assertTrue(any(e.to == ['marta.tesorera@jjvvcompanias.test'] for e in mail.outbox))

        # Registrar una atención y un compromiso vinculados a la organización + una atención ajena
        at_propia = AtencionCiudadana.objects.create(
            solicitante=f"{org.nombre} ({org.tipo_organizacion})",
            organizacion=org,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Solicitud propia de sede comunitaria',
            creado_por=admin,
            usuario_responsable=admin,
            estado='En proceso',
        )
        other_org = OrganizacionComunitaria.objects.create(
            nombre='Otra JJVV Ajena',
            tipo_organizacion='Junta de Vecinos',
            delegacion=self.delegacion,
            estado='Activa',
        )
        at_ajena = AtencionCiudadana.objects.create(
            solicitante='Otra JJVV Ajena',
            organizacion=other_org,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Solicitud confidencial ajena',
            creado_por=admin,
            usuario_responsable=admin,
            estado='Registrada',
        )
        u_resp = User.objects.create_user('resp_org_comp', 'respcomp@example.test', 'Resp123!')
        func_resp = Funcionario.objects.create(
            user=u_resp, identificador_institucional='FUN-9101', delegacion=self.delegacion
        )
        CompromisoAgenda.objects.create(
            delegacion=self.delegacion,
            sector=sec,
            organizacion=org,
            solicitante=org.nombre,
            responsable=func_resp,
            fecha_comprometida=timezone.localdate(),
            estado='Registrada',
            observacion='Compromiso territorial de luminarias',
        )

        # 3. Iniciar sesión por correo (o RUT) con la clave provisoria exige cambio obligatorio y luego entra al portal
        self.client.logout()
        resp_login = self.client.post(reverse('login'), {
            'username': 'contacto@jjvvcompanias.test',
            'password': prov_pwd,
        })
        self.assertRedirects(resp_login, reverse('cambiar_contrasena_inicial'))

        resp_change = self.client.post(reverse('cambiar_contrasena_inicial'), {
            'nueva_contrasena': 'NuevaClaveOrg!99',
            'confirmar_contrasena': 'NuevaClaveOrg!99',
        })
        self.assertRedirects(resp_change, reverse('portal_cliente'))

        # 4. Mis Registros NO duplica la ficha de organización y muestra exclusivamente sus solicitudes y compromisos propios
        resp_portal = self.client.get(reverse('portal_cliente'))
        self.assertEqual(resp_portal.status_code, 200)
        self.assertContains(resp_portal, 'JJVV Portal Las Compañías')
        self.assertNotContains(resp_portal, 'data-realtime-card="portal-datos-organizacion"')
        self.assertNotContains(resp_portal, 'PJ-5544')
        self.assertContains(resp_portal, 'Solicitud propia de sede comunitaria')
        self.assertContains(resp_portal, 'Compromiso territorial de luminarias')
        self.assertNotContains(resp_portal, 'Solicitud confidencial ajena')

        # Detalle propio 200, detalle ajeno 404, ruta interna 403
        self.assertEqual(self.client.get(reverse('portal_cliente_detalle', args=[at_propia.id])).status_code, 200)
        self.assertEqual(self.client.get(reverse('portal_cliente_detalle', args=[at_ajena.id])).status_code, 404)
        self.assertEqual(self.client.get(reverse('gestion_organizaciones')).status_code, 403)

        # Mis Datos y Perfil muestra UNA sola tarjeta, sin crear nuevos vecinos, solo prioridad y teléfono/correo
        resp_perf = self.client.get(reverse('perfil_usuario'))
        self.assertContains(resp_perf, 'Directiva de la Organización')
        self.assertContains(resp_perf, 'Socios Activos')
        self.assertContains(resp_perf, 'PJ-5544')
        self.assertContains(resp_perf, 'Carmen Soto')
        self.assertContains(resp_perf, 'Marta Rojas')
        self.assertContains(resp_perf, 'abrirModalEditarRepPerfil')
        self.assertNotContains(resp_perf, 'Editar Contacto de la Organización')
        self.assertNotContains(resp_perf, 'Registrar nuevo vecino')
        self.assertNotContains(resp_perf, 'vecinos-directiva-list')

        # El cliente NO puede crear un nuevo vecino desde Mi Perfil
        antes_vec_cli = Vecino.objects.count()
        self.client.post(reverse('perfil_usuario'), {
            'accion': 'editar_representante_org',
            'cargo': 'tesorero',
            'rep_nuevo_vecino': '1',
            'rep_vecino_primer_nombre': 'Intruso',
            'rep_vecino_apellido_paterno': 'Falso',
            'rep_vecino_rut': '19.111.222-4',
            'rep_vecino_correo': 'intruso@test.cl',
        })
        self.assertEqual(Vecino.objects.count(), antes_vec_cli)

        # Editar correo de la organización conserva automáticamente el teléfono del contacto prioritario
        self.client.post(reverse('perfil_usuario'), {
            'accion': 'actualizar_datos',
            'email': 'nuevo.correo@jjvvcompanias.test',
        })
        org.refresh_from_db()
        self.assertEqual(org.email_contacto, 'nuevo.correo@jjvvcompanias.test')
        self.assertEqual(org.telefono_contacto, '+56 9 1234 5678')
        self.assertEqual(org.presidente_correo, 'nuevo.correo@jjvvcompanias.test')

        # Editar representante (cambio de teléfono, correo y prioridad) actualiza org y también la tabla Vecinos
        # e ignora cualquier intento de alterar nombre/apellido/RUT
        self.client.post(reverse('perfil_usuario'), {
            'accion': 'editar_representante_org',
            'cargo': 'tesorero',
            'primer_nombre': 'NombreAlterado',
            'apellido_paterno': 'ApellidoAlterado',
            'rut': '9.999.999-9',
            'telefono': '988887777',
            'correo': 'marta.nueva@jjvvcompanias.test',
            'establecer_prioritario': '1',
        })
        org.refresh_from_db()
        func_org.refresh_from_db()
        vec_tes = Vecino.objects.get(rut='12.345.678-5')
        func_tes = Funcionario.objects.get(identificador_institucional='VEC-123456785')
        self.assertEqual(org.tesorero_nombre, 'Marta Rojas')
        self.assertEqual(org.tesorero_rut, '12.345.678-5')
        self.assertEqual(org.contacto_prioritario, 'tesorero')
        self.assertEqual(org.representante_legal, 'Marta Rojas')
        self.assertEqual(org.telefono_contacto, '+56 9 8888 7777')
        self.assertEqual(func_org.telefono, '+56 9 8888 7777')
        # Impacto reflejado directamente en la tabla y ficha de Vecinos
        self.assertEqual(vec_tes.telefono, '+56 9 8888 7777')
        self.assertEqual(func_tes.telefono, '+56 9 8888 7777')
        self.assertEqual(func_tes.user.email, 'marta.nueva@jjvvcompanias.test')

        # Verificar que en la vista /gestion/vecinos/ aparecen el teléfono y correo actualizados
        self.client.force_login(admin)
        session_adm = self.client.session
        session_adm['delegacion_activa_id'] = self.delegacion.id
        session_adm.save()
        resp_vec_list = self.client.get(reverse('gestion_vecinos'))
        self.assertContains(resp_vec_list, '+56 9 8888 7777')
        self.assertContains(resp_vec_list, 'marta.nueva@jjvvcompanias.test')
        self.assertContains(resp_vec_list, '>Contacto</th>')
        self.assertNotContains(resp_vec_list, '>Tipo de Gestión</th>')
        self.assertNotContains(resp_vec_list, 'edit-vecino-tipo-gestion')

        # Volver a sesión de organización para validar login por RUT
        self.client.logout()
        resp_login_re = self.client.post(reverse('login'), {
            'username': 'nuevo.correo@jjvvcompanias.test',
            'password': 'NuevaClaveOrg!99',
        })
        self.assertRedirects(resp_login_re, reverse('portal_cliente'))

        # También puede ingresar al Portal usando su RUT de organización
        self.client.logout()
        resp_login_rut = self.client.post(reverse('login'), {
            'username': '65987654-k',
            'password': 'NuevaClaveOrg!99',
        })
        self.assertRedirects(resp_login_rut, reverse('portal_cliente'))

        # 5. Reutilizar el correo de un vecino existente al crear/editar una JJVV (mismos vecinos)
        #    y viceversa (crear vecino con correo ya usado por una JJVV) funciona y autentica por clave
        self.client.force_login(admin)
        session_adm2 = self.client.session
        session_adm2['delegacion_activa_id'] = self.delegacion.id
        session_adm2.save()

        mail.outbox.clear()
        resp_vec_share = self.client.post(reverse('gestion_vecinos'), {
            'primer_nombre': 'Camila',
            'apellido_paterno': 'Fuentes',
            'rut': '16.543.210-K',
            'correo': 'camila.shared@example.test',
            'sector_id': sec.id,
            'estado': 'Activo',
        })
        self.assertRedirects(resp_vec_share, reverse('gestion_vecinos'))
        vec_camila = Vecino.objects.get(rut='16.543.210-K')
        u_camila = User.objects.get(username='16.543.210-K')
        u_camila.set_password('ClaveCamila!22')
        u_camila.save()
        func_camila = Funcionario.objects.get(user=u_camila)
        func_camila.debe_cambiar_contrasena = False
        func_camila.save(update_fields=['debe_cambiar_contrasena'])

        mail.outbox.clear()
        resp_org_share = self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV Camila Compartida',
            'tipo_organizacion': 'Junta de Vecinos',
            'sector_id': sec.id,
            'contacto_prioritario': 'presidente',
            'presidente_vecino_id': vec_camila.id,
            'presidente_correo': 'camila.shared@example.test',
            'estado': 'Activa',
        })
        self.assertRedirects(resp_org_share, reverse('gestion_organizaciones'))
        org_camila = OrganizacionComunitaria.objects.get(nombre='JJVV Camila Compartida')
        self.assertEqual(org_camila.presidente_nombre, 'Camila Fuentes')
        self.assertEqual(org_camila.email_contacto, 'camila.shared@example.test')
        m_org_cam = re.search(r'Contraseña provisoria:\s*(\S+)', mail.outbox[0].body)
        self.assertIsNotNone(m_org_cam)
        pwd_org_cam = m_org_cam.group(1)

        # Ambas cuentas (vecino y organización) con el mismo correo pueden iniciar sesión usando su respectiva clave
        self.client.logout()
        self.assertRedirects(
            self.client.post(reverse('login'), {'username': 'camila.shared@example.test', 'password': 'ClaveCamila!22'}),
            reverse('portal_cliente'),
        )
        self.client.logout()
        self.assertRedirects(
            self.client.post(reverse('login'), {'username': 'camila.shared@example.test', 'password': pwd_org_cam}),
            reverse('cambiar_contrasena_inicial'),
        )

        # Y al crear el vecino después usando el correo ya asignado a una JJVV tampoco bloquea
        self.client.force_login(admin)
        session_adm3 = self.client.session
        session_adm3['delegacion_activa_id'] = self.delegacion.id
        session_adm3.save()
        resp_vec_after = self.client.post(reverse('gestion_vecinos'), {
            'primer_nombre': 'Diego',
            'apellido_paterno': 'Muñoz',
            'rut': '18.222.333-6',
            'correo': 'nuevo.correo@jjvvcompanias.test',
            'sector_id': sec.id,
            'estado': 'Activo',
        })
        self.assertRedirects(resp_vec_after, reverse('gestion_vecinos'))
        self.assertTrue(Vecino.objects.filter(rut='18.222.333-6').exists())

        # 6. El editar a Inactiva o eliminar la organización desactiva su cuenta de acceso
        self.client.force_login(admin)
        self.client.post(reverse('gestion_organizaciones_eliminar', args=[org.id]))
        user_org.refresh_from_db()
        self.assertFalse(user_org.is_active)

    def test_no_visible_sgr_and_no_visible_role_badges(self):
        import re

        admin = User.objects.create_user(
            username='admin_sin_sgr_test',
            password='Password123!',
            first_name='Carla',
            last_name='Torres',
            email='carla.torres@example.test',
            is_staff=True,
            is_superuser=True,
        )
        rol_especial = Rol.objects.create(
            nombre_rol='RolOcultoVisualCheck',
            alcance='Global',
            estado='Activo',
        )
        func = Funcionario.objects.create(
            user=admin,
            delegacion=self.delegacion,
            identificador_institucional='FUNC-VISUAL-01',
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=func, rol=rol_especial)

        at = AtencionCiudadana.objects.create(
            codigo_atencion='AT-VIS-001',
            solicitante='Juan Pérez',
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Revisión territorial sin siglas visibles',
            usuario_responsable=admin,
            estado='Registrada',
            va_a_tubo=True,
            fecha_compromiso=timezone.localdate() + datetime.timedelta(days=5),
        )

        self.client.force_login(admin)
        for url_name in (
            'gestion_inicio',
            'perfil_usuario',
            'gestion_atenciones',
            'gestion_tubo',
            'gestion_reportes',
            'gestion_metas',
            'gestion_configuracion',
        ):
            resp = self.client.get(reverse(url_name))
            self.assertEqual(resp.status_code, 200)
            html = resp.content.decode('utf-8')
            m = re.search(r'(?<![_-])\bSGR\b(?![_-])', html, flags=re.IGNORECASE)
            self.assertIsNone(
                m,
                f'Se encontró SGR visible en {url_name}: {html[max(0, m.start()-80):m.end()+80] if m else ""}',
            )
            if url_name in ('gestion_inicio', 'perfil_usuario'):
                self.assertNotIn('RolOcultoVisualCheck', html)
                self.assertNotIn('Rol: <strong>', html)

        # Tampoco aparece el rol del responsable en la columna de Atenciones ni Tubo
        resp_at = self.client.get(reverse('gestion_atenciones'))
        self.assertNotContains(resp_at, '<div class="text-[10px] text-slate-500">RolOcultoVisualCheck</div>')
        # En barra superior y pie Creado por sí se ve Rol para funcionarios
        self.assertContains(resp_at, '<span>Administrador</span>')
        self.assertContains(resp_at, '(Administrador)')

        resp_tubo = self.client.get(reverse('gestion_tubo') + '?vista=tabla')
        self.assertNotContains(resp_tubo, '<div class="text-[10px] text-slate-400">RolOcultoVisualCheck</div>')
        self.assertContains(resp_tubo, 'Responsable / Creador')
        self.assertContains(resp_tubo, 'Creado por: <strong class="text-slate-800">Carla Torres</strong> <span class="text-slate-400 font-semibold">(Administrador)</span>')
        self.assertTrue(at.id)

        # Para Cliente NO se muestra rol ni cargo en la cabecera ni en perfil
        cli_user = User.objects.create_user(
            username='cliente_vis_test',
            password='Password123!',
            first_name='Rosa',
            last_name='Molina',
            email='rosa.molina@example.test',
        )
        rol_cli = Rol.objects.create(nombre_rol='Cliente', alcance='Personal', estado='Activo')
        func_cli = Funcionario.objects.create(
            user=cli_user,
            delegacion=self.delegacion,
            identificador_institucional='CLI-VISUAL-01',
            rut='19.333.444-5',
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=func_cli, rol=rol_cli)
        Vecino.objects.create(
            nombre='Rosa Molina',
            primer_nombre='Rosa',
            apellido_paterno='Molina',
            rut='19.333.444-5',
            telefono='+56 9 1234 0000',
            delegacion=self.delegacion,
            estado='Activo',
        )
        self.client.force_login(cli_user)
        resp_cli = self.client.get(reverse('portal_cliente'))
        self.assertEqual(resp_cli.status_code, 200)
        self.assertNotContains(resp_cli, '<span>Ciudadano</span>')
        self.assertNotContains(resp_cli, '<span>Cliente</span>')

    def test_selects_universales_modal_tubo_y_tubo_cartas_excel(self):
        import re
        from cartas.models import Carta

        # 1. Cliente no puede acceder a Tubo de Cartas (404)
        cli_user = User.objects.create_user('cli_cartas_check', 'clicartas@example.test', 'Pass123!')
        rol_cli = Rol.objects.create(nombre_rol='Cliente', alcance='Personal', estado='Activo')
        func_cli = Funcionario.objects.create(
            user=cli_user,
            delegacion=self.delegacion,
            identificador_institucional='CLI-CARTA-01',
            rut='17.654.321-7',
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=func_cli, rol=rol_cli)
        Vecino.objects.create(nombre='Vecino Carta', rut='17.654.321-7', delegacion=self.delegacion, estado='Activo')
        self.client.force_login(cli_user)
        self.assertIn(self.client.get(reverse('cartas_listado')).status_code, (403, 404))

        # 2. Funcionario accede a selects buscables universales y modal Tubo sin recortes ni badge extra
        self.client.force_login(self.user)
        resp_tubo = self.client.get(reverse('gestion_tubo'))
        self.assertEqual(resp_tubo.status_code, 200)
        self.assertContains(resp_tubo, 'select:not([data-native-select="true"]):not([multiple])')
        self.assertContains(resp_tubo, 'max-h-[92vh] overflow-y-auto')
        self.assertNotContains(
            resp_tubo,
            '<span class="inline-flex items-center gap-1 px-1.5 py-0.5 mt-0.5 rounded text-[9px] font-extrabold bg-purple-50 text-purple-700 border border-purple-200">\n                  Compromiso Sectorial',
        )

        # 3. Tubo de Cartas según Excel TUBO CARTAS / CARTAS (PARA, PRONUNCIAMIENTO, UNIDAD, teléfono, Excel xlsx, sin SGR)
        resp_new = self.client.post(reverse('cartas_nueva'), {
            'fecha': '2026-07-02',
            'numero': '10093',
            'para': 'Otro',
            'remite': 'ALICIA PADILLA',
            'fono_contacto': '952316534',
            'actividad_tema': 'AGUAS DEL VALLE INFORMA CORTE PROGRAMADO',
            'fecha_actividad': '03/07/2026',
            'encargado_seguimiento': 'JAVIER ROJAS',
            'estado': 'FINALIZADA',
            'pronunciamiento': 'DELEGADO',
            'derivada_a': 'DORIS ÁLVAREZ',
            'observacion': 'Socializada con vecinos',
            'unidad': '1',
        })
        self.assertRedirects(resp_new, reverse('cartas_listado'))
        carta = Carta.objects.get(numero='10093', remite='ALICIA PADILLA')
        self.assertEqual(carta.delegacion, self.delegacion)
        self.assertEqual(carta.fono_contacto, '+56 9 5231 6534')
        self.assertEqual(carta.pronunciamiento, 'DELEGADO')
        self.assertEqual(carta.unidad, '1')

        # Listado, filtros y detalle sin SGR visible
        for url in (
            reverse('cartas_listado') + '?para=Otro&estado=FINALIZADA&pronunciamiento=DELEGADO',
            reverse('cartas_nueva'),
            reverse('cartas_detalle', args=[carta.id]),
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200)
            html = r.content.decode('utf-8')
            m = re.search(r'(?<![_-])\bSGR\b(?![_-])', html, flags=re.IGNORECASE)
            self.assertIsNone(m, f'Se encontró SGR en {url}: {html[max(0, m.start()-60):m.end()+60] if m else ""}')

        # Exportación Excel (.xlsx) sin SGR
        resp_xlsx = self.client.get(reverse('cartas_listado') + '?export=excel')
        self.assertEqual(resp_xlsx.status_code, 200)
        self.assertEqual(
            resp_xlsx['Content-Type'],
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        )
        self.assertNotIn('sgr', resp_xlsx['Content-Disposition'].lower())

        # Solo admin puede eliminar
        resp_no_del = self.client.post(reverse('cartas_eliminar', args=[carta.id]))
        self.assertRedirects(resp_no_del, reverse('cartas_listado'))
        self.assertTrue(Carta.objects.filter(id=carta.id).exists())

        admin = User.objects.create_superuser('adm_cartas', 'admcartas@example.test', 'Admin123!')
        self.client.force_login(admin)
        for view_name in (
            'cartas_listado',
            'gestion_atenciones',
            'gestion_tubo',
            'gestion_organizaciones',
            'gestion_vecinos',
            'gestion_sectores',
            'gestion_reportes',
            'gestion_usuarios',
        ):
            r_del = self.client.get(reverse(view_name))
            self.assertEqual(r_del.status_code, 200)
            self.assertContains(r_del, 'Filtrar Delegación: Todas')
            self.assertContains(r_del, self.delegacion.nombre)
            self.assertContains(r_del, f'data-meta="{self.delegacion.get_codigo()}')

        r_cartas_fmt = self.client.get(reverse('cartas_listado'))
        self.assertContains(r_cartas_fmt, '>En proceso</option>')
        self.assertContains(r_cartas_fmt, '>No aplica</option>')
        self.assertContains(r_cartas_fmt, '>Delegado</option>')

        resp_del = self.client.post(reverse('cartas_eliminar', args=[carta.id]))
        self.assertRedirects(resp_del, reverse('cartas_listado'))
        self.assertFalse(Carta.objects.filter(id=carta.id).exists())

    def test_seed_cartas_idempotente_y_cobertura_delegaciones(self):
        import os
        from django.conf import settings
        from cartas.models import Carta
        from core.management.commands.seed_data import Command as SeedCommand

        del_norte, _ = Delegacion.objects.get_or_create(
            nombre='Delegación Norte', defaults={'codigo': 'DEL02', 'estado': 'Activa'}
        )
        del_sur, _ = Delegacion.objects.get_or_create(
            nombre='Delegación Sur', defaults={'codigo': 'DEL03', 'estado': 'Activa'}
        )
        del_rural, _ = Delegacion.objects.get_or_create(
            nombre='Delegación Rural', defaults={'codigo': 'DEL04', 'estado': 'Activa'}
        )
        xlsx_sgr = os.path.join(settings.BASE_DIR, 'fixtures', 'matriz_sgr.xlsx')

        cmd = SeedCommand()
        creadas_1 = cmd.seed_cartas(
            self.delegacion, del_norte, del_sur, del_rural, self.user, xlsx_sgr,
        )
        self.assertGreaterEqual(creadas_1, 45)
        for d in (self.delegacion, del_norte, del_sur, del_rural):
            self.assertTrue(Carta.objects.filter(delegacion=d).exists())
        for est, _ in Carta.ESTADOS:
            self.assertTrue(Carta.objects.filter(estado=est).exists())

        total_1 = Carta.objects.count()
        creadas_2 = cmd.seed_cartas(
            self.delegacion, del_norte, del_sur, del_rural, self.user, xlsx_sgr,
        )
        self.assertEqual(creadas_2, 0)
        self.assertEqual(Carta.objects.count(), total_1)

    def test_static_root_and_admin_assets_resolvable(self):
        from django.conf import settings
        from django.contrib.staticfiles import finders

        self.assertEqual(settings.STATIC_URL, '/static/')
        self.assertEqual(settings.STATIC_ROOT, settings.BASE_DIR / 'staticfiles')
        self.assertNotIn(settings.BASE_DIR, settings.STATICFILES_DIRS)
        self.assertIsNotNone(finders.find('horizontal-blanco.svg'))
        self.assertIsNotNone(finders.find('admin/css/base.css'))

    def test_modal_cartas_en_misma_pagina_alerta_cancelar_y_buscador_atenciones(self):
        from cartas.models import Carta

        # 1. Funcionario: Nueva Carta se abre en modal en la misma página + exclusión de .swal2-select + alerta global Cancelar
        self.client.force_login(self.user)
        r_cartas = self.client.get(reverse('cartas_listado'))
        self.assertEqual(r_cartas.status_code, 200)
        self.assertContains(r_cartas, 'id="modal-carta"')
        self.assertContains(r_cartas, 'onclick="abrirModalNuevaCarta()"')
        self.assertContains(r_cartas, ':not(.swal2-select)')
        self.assertContains(r_cartas, "btn.dataset.sgrConfirmedCancel = '1'")

        # 2. Atenciones: barra de búsqueda con flex-wrap y min-w-[240px] para no comprimirse
        r_at = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(r_at.status_code, 200)
        self.assertContains(r_at, 'relative flex-1 min-w-[240px]')

        # 3. Admin global puede crear carta desde el modal enviando delegacion_id
        admin = User.objects.create_superuser('adm_modal_carta', 'admmodal@example.test', 'Admin123!')
        self.client.force_login(admin)
        resp_post = self.client.post(reverse('cartas_nueva'), {
            'delegacion_id': str(self.delegacion.id),
            'fecha': '2026-08-01',
            'numero': 'MODAL-01',
            'para': 'Alcaldesa',
            'remite': 'JJVV Modal Test',
            'fono_contacto': '912345678',
            'actividad_tema': 'Prueba creación desde modal',
            'estado': 'EN PROCESO',
            'pronunciamiento': 'NO APLICA',
            'unidad': '1',
        })
        self.assertRedirects(resp_post, reverse('cartas_listado'))
        self.assertTrue(Carta.objects.filter(numero='MODAL-01', delegacion=self.delegacion).exists())

        # Si admin cambia delegación activa, Cartas sincroniza el filtro y permite cambiarlo independientemente
        session = self.client.session
        session['delegacion_activa_id'] = self.delegacion.id
        session.save()
        r_sync = self.client.get(reverse('cartas_listado'))
        self.assertEqual(r_sync.context['delegacion_seleccionada'], self.delegacion)
        r_all = self.client.get(reverse('cartas_listado') + '?delegacion=')
        self.assertIsNone(r_all.context['delegacion_seleccionada'])

    def test_feriados_trimestre_periodo_atenciones_pendientes_y_cartas_canva(self):
        from datetime import date, timedelta
        from django.utils import timezone
        from configuration.models import Periodo, TipoAtencion, SubAtencion
        from activities.models import Vecino, AtencionCiudadana
        from agenda.models import CompromisoAgenda
        from cartas.models import Carta
        from core.utils import (
            feriados_chile_por_anio,
            es_dia_habil_chile,
            contar_dias_habiles_chile,
            obtener_trimestre,
        )

        # 1. Feriados chilenos, días hábiles y Trimestre
        feriados_2026 = feriados_chile_por_anio(2026)
        self.assertIn(date(2026, 1, 1), feriados_2026)
        self.assertIn(date(2026, 4, 3), feriados_2026)  # Viernes Santo
        self.assertIn(date(2026, 9, 18), feriados_2026)
        self.assertIn(date(2026, 9, 19), feriados_2026)
        self.assertIn(date(2026, 12, 25), feriados_2026)
        self.assertFalse(es_dia_habil_chile(date(2026, 9, 18)))  # Feriado
        self.assertFalse(es_dia_habil_chile(date(2026, 9, 20)))  # Domingo
        self.assertTrue(es_dia_habil_chile(date(2026, 9, 17)))   # Jueves hábil
        self.assertEqual(contar_dias_habiles_chile(date(2026, 9, 17), date(2026, 9, 21)), 2)

        self.assertEqual(obtener_trimestre(date(2026, 2, 10)), (1, 'Trimestre 1 - 01-01-2026 a 31-03-2026'))
        self.assertEqual(obtener_trimestre(date(2026, 5, 10)), (2, 'Trimestre 2 - 01-04-2026 a 30-06-2026'))
        self.assertEqual(obtener_trimestre(date(2026, 8, 10)), (3, 'Trimestre 3 - 01-07-2026 a 30-09-2026'))
        self.assertEqual(obtener_trimestre(date(2026, 11, 21)), (4, 'Trimestre 4 - 01-10-2026 a 31-12-2026'))

        hoy = timezone.localdate()
        maniana = hoy + timedelta(days=1)
        ayer = hoy - timedelta(days=1)
        fin_periodo = hoy + timedelta(days=20)
        periodo = Periodo.objects.create(
            fecha_inicio=ayer,
            fecha_termino=fin_periodo,
            dias_computables=contar_dias_habiles_chile(ayer, fin_periodo),
            estado='Abierto',
        )

        # 2. Enlace de Período a Atenciones y Tubo + validación de fechas pasadas
        self.client.force_login(self.user)
        tipo_at = TipoAtencion.objects.create(nombre='Social Test', estado='Activo')
        sub_at = SubAtencion.objects.create(tipo_atencion=tipo_at, nombre='Ayuda Directa', estado='Activo')
        vecino = Vecino.objects.create(
            nombre='Laura Rojas',
            primer_nombre='Laura',
            apellido_paterno='Rojas',
            rut='18.111.222-3',
            delegacion=self.delegacion,
            estado='Activo',
        )

        # Atención al Tubo con fecha compromiso pasada debe rechazarse
        self.client.post(reverse('gestion_atenciones'), {
            'solicitante': 'Laura Rojas (18.111.222-3)',
            'vecino_id': str(vecino.id),
            'tipo_atencion_id': str(tipo_at.id),
            'sub_atencion_id': str(sub_at.id),
            'descripcion': 'Intento fecha pasada',
            'va_a_tubo': '1',
            'fecha_compromiso': ayer.isoformat(),
        })
        self.assertFalse(AtencionCiudadana.objects.filter(descripcion='Intento fecha pasada').exists())

        # Atención válida al Tubo se enlaza automáticamente con el Período correspondiente
        self.client.post(reverse('gestion_atenciones'), {
            'solicitante': 'Laura Rojas (18.111.222-3)',
            'vecino_id': str(vecino.id),
            'tipo_atencion_id': str(tipo_at.id),
            'sub_atencion_id': str(sub_at.id),
            'descripcion': 'Solicitud válida en período',
            'va_a_tubo': '1',
            'fecha_compromiso': maniana.isoformat(),
        })
        at = AtencionCiudadana.objects.get(descripcion='Solicitud válida en período')
        self.assertEqual(at.periodo, periodo)

        # Compromiso sectorial en Tubo con fecha pasada también se rechaza; con fecha futura liga período
        self.client.post(reverse('gestion_tubo'), {
            'accion': 'crear_compromiso_sector',
            'descripcion': 'Compromiso pasado rechazado',
            'fecha_compromiso': ayer.isoformat(),
        })
        self.assertFalse(CompromisoAgenda.objects.filter(observacion='Compromiso pasado rechazado').exists())

        self.client.post(reverse('gestion_tubo'), {
            'accion': 'crear_compromiso_sector',
            'descripcion': 'Compromiso futuro válido',
            'fecha_compromiso': maniana.isoformat(),
        })
        comp = CompromisoAgenda.objects.get(observacion='Compromiso futuro válido')
        self.assertEqual(comp.periodo, periodo)

        # 3. API de solicitudes pendientes al ingresar RUT o nombre
        at_resuelta = AtencionCiudadana.objects.create(
            solicitante='Laura Rojas',
            vecino=vecino,
            delegacion=self.delegacion,
            tipo_atencion=tipo_at,
            sub_atencion=sub_at,
            descripcion='Caso ya resuelto',
            usuario_responsable=self.user,
            creado_por=self.user,
            estado='Resuelta',
        )
        self.assertIsNotNone(at_resuelta.id)
        for query_str in ('?rut=18111222-3', '?q=Laura', f'?vecino_id={vecino.id}'):
            r_api = self.client.get(reverse('api_atenciones_pendientes') + query_str)
            self.assertEqual(r_api.status_code, 200)
            payload = r_api.json()
            self.assertEqual(payload['total'], 1)
            self.assertEqual(payload['pendientes'][0]['codigo_atencion'], at.codigo_atencion)

        # Scoping por delegación en API pendientes
        del_otra = Delegacion.objects.create(codigo='DEL_API', nombre='Delegación Externa API', estado='Activa')
        otro_u = User.objects.create_user('otro_api', 'otroapi@example.test', 'Pass123!')
        Funcionario.objects.create(user=otro_u, delegacion=del_otra, identificador_institucional='FUNC-API-2', estado='Activo')
        self.client.force_login(otro_u)
        r_api_otro = self.client.get(reverse('api_atenciones_pendientes') + '?rut=18111222-3')
        self.assertEqual(r_api_otro.status_code, 200)
        self.assertEqual(r_api_otro.json()['total'], 0)

        # 4. Vistas de Metas (Trimestre + Calendario Feriados), Atenciones, Tubo y Reportes
        admin_u = User.objects.create_superuser('adm_cal_test', 'admcal@example.test', 'Admin123!')
        self.client.force_login(admin_u)
        r_metas = self.client.get(reverse('gestion_metas') + f'?tab=periodos&trimestre={obtener_trimestre(hoy)[0]}')
        self.assertEqual(r_metas.status_code, 200)
        self.assertContains(r_metas, 'window.SGR_CALENDAR')
        self.assertContains(r_metas, periodo.get_trimestre_label())

        r_rep = self.client.get(reverse('gestion_reportes') + f'?trimestre={obtener_trimestre(hoy)[0]}')
        self.assertEqual(r_rep.status_code, 200)
        self.assertContains(r_rep, periodo.get_trimestre_label())

        r_at_per = self.client.get(reverse('gestion_atenciones') + f'?delegacion={self.delegacion.id}&periodo={periodo.id}')
        self.assertEqual(r_at_per.status_code, 200)
        self.assertContains(r_at_per, 'Solicitud válida en período')
        self.assertContains(r_at_per, 'id="alerta-solicitudes-pendientes"')

        r_tubo_per = self.client.get(reverse('gestion_tubo') + f'?delegacion={self.delegacion.id}&periodo={periodo.id}')
        self.assertEqual(r_tubo_per.status_code, 200)
        self.assertContains(r_tubo_per, 'Compromiso futuro válido')
        self.assertContains(r_tubo_per, 'id="topbar-periodo-badge"')
        self.assertContains(r_tubo_per, 'max-w-[1920px]')
        self.assertContains(r_tubo_per, 'sgr-date-picker')
        self.assertNotContains(r_tubo_per, 'this.showPicker')

        # 5. Vistas y reglas de calendarios (fecha antigua vs hoy en adelante)
        self.client.force_login(self.user)
        r_at_func = self.client.get(reverse('gestion_atenciones') + f'?periodo={periodo.id}')
        self.assertContains(r_at_func, f'id="fecha_compromiso" name="fecha_compromiso" min="{hoy.isoformat()}"')
        self.assertContains(r_at_func, 'id="topbar-periodo-badge"')
        self.assertContains(r_metas, f'id="per-new-inicio" name="fecha_inicio" min="{hoy.isoformat()}"')
        r_org = self.client.get(reverse('gestion_organizaciones'))
        self.assertEqual(r_org.status_code, 200)
        self.assertContains(r_org, 'name="fecha_constitucion"')
        self.assertContains(r_org, f'name="fecha_inscripcion_registro" min="{hoy.isoformat()}"')

        # 6. Vista Canva y cambio de estado en Tubo de Cartas
        carta_proc = Carta.objects.create(
            delegacion=self.delegacion,
            fecha=hoy,
            numero='CANVA-01',
            para='Alcaldesa',
            remite='JJVV Norte',
            actividad_tema='Solicitud reparación luminarias',
            estado='EN PROCESO',
            creado_por=self.user,
        )
        r_canva = self.client.get(reverse('cartas_listado') + '?vista=canvas')
        self.assertEqual(r_canva.status_code, 200)
        self.assertContains(r_canva, '1. En proceso')
        self.assertContains(r_canva, '2. Aprobada')
        self.assertContains(r_canva, '3. Finalizada')
        self.assertContains(r_canva, '4. No aplica')
        self.assertContains(r_canva, 'CANVA-01')

        r_move = self.client.post(
            reverse('cartas_cambiar_estado', args=[carta_proc.pk]),
            {'nuevo_estado': 'APROBADA'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_move.status_code, 200)
        self.assertTrue(r_move.json()['ok'])
        carta_proc.refresh_from_db()
        self.assertEqual(carta_proc.estado, 'APROBADA')

        # Otro usuario de distinta delegación no puede mover carta ajena (404)
        self.client.force_login(otro_u)
        r_move_ext = self.client.post(
            reverse('cartas_cambiar_estado', args=[carta_proc.pk]),
            {'nuevo_estado': 'FINALIZADA'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertIn(r_move_ext.status_code, (403, 404))

    def test_sidebar_full_width_y_validacion_directivo_jjvv_en_atencion(self):
        from activities.models import OrganizacionComunitaria, Vecino, AtencionCiudadana
        from configuration.models import TipoAtencion, SubAtencion

        self.client.force_login(self.user)

        # 1. Al ocultar el menú lateral, btnShowSidebar va dentro de <main> y tablas rellenan 100% ancho
        r_tubo = self.client.get(reverse('gestion_tubo'))
        self.assertEqual(r_tubo.status_code, 200)
        html_tubo = r_tubo.content.decode('utf-8')
        self.assertIn('html.sgr-sidebar-collapsed main {', html_tubo)
        self.assertIn('width: 100% !important;', html_tubo)
        self.assertGreater(html_tubo.index('id="btnShowSidebar"'), html_tubo.index('<main '))

        # 2. Validación de vecino representante de JJVV (Presidente, Tesorero o Secretario)
        org_jjvv = OrganizacionComunitaria.objects.create(
            nombre='JJVV Directiva Verificada',
            tipo_organizacion='Junta de Vecinos',
            delegacion=self.delegacion,
            presidente_nombre='Ana Pérez',
            presidente_rut='11.111.111-1',
            tesorero_nombre='Luis Rojas',
            tesorero_rut='12.345.678-5',
            secretario_nombre='Marta Díaz',
            secretario_rut='14.555.666-2',
            estado='Activa',
        )
        vecino_pres = Vecino.objects.create(
            nombre='Ana Pérez',
            primer_nombre='Ana',
            apellido_paterno='Pérez',
            rut='11.111.111-1',
            delegacion=self.delegacion,
            estado='Activo',
        )
        vecino_no_dir = Vecino.objects.create(
            nombre='Pedro Ajeno',
            primer_nombre='Pedro',
            apellido_paterno='Ajeno',
            rut='19.222.333-4',
            delegacion=self.delegacion,
            estado='Activo',
        )
        tipo_at = TipoAtencion.objects.create(nombre='Territorial Dir', estado='Activo')
        sub_at = SubAtencion.objects.create(tipo_atencion=tipo_at, nombre='Alumbrado', estado='Activo')

        # Caso A: Vecino NO directivo ingresado arriba intenta crear solicitud -> bloqueado
        r_fail = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'chk_representa_org': '1',
            'organizacion_id': str(org_jjvv.id),
            'vecino_id': str(vecino_no_dir.id),
            'solicitante': f'{vecino_no_dir.nombre} ({vecino_no_dir.rut})',
            'tipo_atencion_id': str(tipo_at.id),
            'sub_atencion_id': str(sub_at.id),
            'descripcion': 'Intento por vecino no directivo',
        }, follow=True)
        self.assertFalse(AtencionCiudadana.objects.filter(descripcion='Intento por vecino no directivo').exists())
        self.assertContains(r_fail, 'no pertenece')

        # Caso B: Vecino vacío arriba con representa JJVV activo -> bloqueado
        self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'chk_representa_org': '1',
            'organizacion_id': str(org_jjvv.id),
            'vecino_id': '',
            'solicitante': '',
            'tipo_atencion_id': str(tipo_at.id),
            'sub_atencion_id': str(sub_at.id),
            'descripcion': 'Intento sin representante',
        })
        self.assertFalse(AtencionCiudadana.objects.filter(descripcion='Intento sin representante').exists())

        # Caso C: Vecino SÍ pertenece como Presidente -> permite crear solicitud
        r_ok = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'chk_representa_org': '1',
            'organizacion_id': str(org_jjvv.id),
            'vecino_id': str(vecino_pres.id),
            'solicitante': f'{vecino_pres.nombre} ({vecino_pres.rut})',
            'tipo_atencion_id': str(tipo_at.id),
            'sub_atencion_id': str(sub_at.id),
            'descripcion': 'Solicitud válida de presidenta JJVV',
        })
        self.assertEqual(r_ok.status_code, 302)
        at_ok = AtencionCiudadana.objects.get(descripcion='Solicitud válida de presidenta JJVV')
        self.assertEqual(at_ok.organizacion, org_jjvv)
        self.assertEqual(at_ok.vecino, vecino_pres)
        self.assertIn('Presidente', at_ok.solicitante)

    def test_prevencion_duplicado_organizacion_y_aviso_correo_funcionario(self):
        from activities.models import OrganizacionComunitaria

        self.client.force_login(self.user)

        # 1. Al usar el correo de un funcionario municipal interno debe indicar específicamente que pertenece a un funcionario
        r_staff_mail = self.client.post(reverse('gestion_organizaciones'), {
            'nombre': 'JJVV Correo Funcionario',
            'tipo_organizacion': 'Junta de Vecinos',
            'email_contacto': self.user.email,
            'estado': 'Activa',
        }, follow=True)
        self.assertEqual(r_staff_mail.status_code, 200)
        self.assertFalse(OrganizacionComunitaria.objects.filter(nombre='JJVV Correo Funcionario').exists())
        self.assertContains(r_staff_mail, 'funcionario municipal')
        self.assertContains(r_staff_mail, 'sgrSubmitting')
        self.assertContains(r_staff_mail, 'Guardando...')

        # 2. Al crear una organización con el mismo nombre dos veces en la misma delegación se bloquea el duplicado
        for _ in range(2):
            self.client.post(reverse('gestion_organizaciones'), {
                'nombre': 'Los torreones',
                'tipo_organizacion': 'Junta de Vecinos',
                'email_contacto': 'torreones@jjvv.cl',
                'socios_activos': '5',
                'estado': 'Activa',
            })
        self.assertEqual(
            OrganizacionComunitaria.objects.filter(nombre='Los torreones', delegacion=self.delegacion).count(),
            1,
        )

        # 3. Tarjetas superiores con toggle (segundo clic en la tarjeta activa limpia el filtro de estado)
        import re
        for url_name, val, card_label in (
            ('gestion_atenciones', 'Registrada', 'Ingresados'),
            ('gestion_tubo', 'Pendiente', 'Pendientes'),
            ('cartas_listado', 'EN PROCESO', 'En Proceso'),
            ('gestion_organizaciones', 'Activa', 'Activas'),
        ):
            r_active = self.client.get(reverse(url_name), {'estado': val})
            self.assertEqual(r_active.status_code, 200)
            html_act = r_active.content.decode('utf-8')
            m_card = re.search(
                rf'<a\s+href="([^"]+)"[^>]*>(?:(?!</a>).)*?{card_label}(?:(?!</a>).)*?</a>',
                html_act,
                flags=re.DOTALL,
            )
            self.assertIsNotNone(m_card, f'No se encontró tarjeta {card_label} en {url_name}')
            self.assertNotIn('estado=', m_card.group(1), f'La tarjeta {card_label} en {url_name} debe quitar estado= al estar activa')

        # 4. Menú de módulos sin scroll interno y modo burbuja del chat limpio sin bordes duplicados
        html_base = self.client.get(reverse('gestion_organizaciones')).content.decode('utf-8')
        self.assertNotIn('lg:overflow-y-auto lg:max-h-full', html_base)
        self.assertIn('overflow-x: clip;', html_base)
        self.assertNotIn('<i data-lucide="git-pull-request" class="w-4 h-4 shrink-0 text-[#C41230]">', html_base)
        self.assertNotIn('<i data-lucide="mail" class="w-4 h-4 shrink-0 text-[#C41230]">', html_base)
        self.assertNotIn('<i data-lucide="messages-square" class="w-4 h-4 shrink-0 text-red-600">', html_base)

        r_widget = self.client.get(reverse('websocket:chat_index') + '?widget=1')
        self.assertEqual(r_widget.status_code, 200)
        html_widget = r_widget.content.decode('utf-8')
        self.assertIn('body.chat-widget-mode .chat-layout > aside', html_widget)
        self.assertIn('height: 100vh !important;', html_widget)

    def test_botones_exportar_excel_uniformes_e_independientes_por_tabla(self):
        import openpyxl
        admin = User.objects.create_superuser('admin_excel_unif', 'excel@example.test', 'Admin123!')
        self.client.force_login(admin)

        # 1. Todos los módulos renderizan el botón unificado "Exportar a Excel" con estilo blanco e ícono verde
        for url in (
            reverse('gestion_delegaciones'),
            reverse('gestion_roles'),
            reverse('gestion_usuarios'),
            reverse('gestion_metas') + '?tab=items',
            reverse('gestion_metas') + '?tab=periodos',
            reverse('gestion_tipo_atencion'),
            reverse('gestion_areas_apoyo'),
            reverse('gestion_sub_atencion'),
            reverse('gestion_reportes'),
            reverse('gestion_tubo') + '?tab=requerimientos',
            reverse('gestion_tubo') + '?tab=colaboradores',
            reverse('gestion_atenciones'),
            reverse('gestion_sectores'),
            reverse('gestion_organizaciones'),
            reverse('gestion_vecinos'),
            reverse('cartas_listado'),
        ):
            r = self.client.get(url)
            self.assertEqual(r.status_code, 200, f'Error cargando {url}')
            self.assertContains(r, '<span>Exportar a Excel</span>', msg_prefix=f'Falta texto unificado en {url}')
            self.assertContains(r, 'file-spreadsheet', msg_prefix=f'Falta icono spreadsheet en {url}')
            self.assertContains(r, 'text-emerald-600', msg_prefix=f'Falta icono verde en {url}')
            self.assertNotContains(r, '<span>Exportar Excel</span>', msg_prefix=f'Etiqueta antigua en {url}')
            self.assertContains(
                r,
                'bg-white rounded-2xl shadow-sm border border-slate-200 overflow-hidden',
                msg_prefix=f'Tarjeta de tabla no unificada en {url}',
            )
            thead_esperado = (
                'bg-slate-50/90 border-b border-slate-200 text-slate-800 font-bold tracking-wider text-[11px]'
                if url == reverse('gestion_reportes')
                else 'bg-slate-50/90 border-b border-slate-200 text-slate-800 font-bold uppercase tracking-wider text-[11px]'
            )
            self.assertContains(
                r,
                thead_esperado,
                msg_prefix=f'Encabezado thead no unificado en {url}',
            )
            self.assertNotContains(
                r,
                'border-[rgba(196,18,48,0.18)] shadow-sm overflow-hidden',
                msg_prefix=f'Quedó tarjeta unida antigua en {url}',
            )

        # 2. Tubo de Compromiso: exportaciones independientes para Requerimientos y Resumen por Colaborador
        r_tubo_req = self.client.get(reverse('gestion_tubo') + '?tab=requerimientos')
        self.assertContains(r_tubo_req, '&export=excel"')
        self.assertNotContains(r_tubo_req, 'export=excel_colaboradores')

        r_tubo_col = self.client.get(reverse('gestion_tubo') + '?tab=colaboradores&q_colab=noexiste')
        self.assertContains(r_tubo_col, '&export=excel_colaboradores"')

        xlsx_col = self.client.get(reverse('gestion_tubo') + '?tab=colaboradores&export=excel_colaboradores')
        self.assertEqual(xlsx_col.status_code, 200)
        self.assertIn('Tubo_Colaboradores_', xlsx_col['Content-Disposition'])
        wb_col = openpyxl.load_workbook(BytesIO(xlsx_col.content))
        headers_col = [cell.value for cell in wb_col.active[1]]
        self.assertIn('Colaborador', headers_col)
        self.assertIn('% Cumplimiento', headers_col)

        xlsx_req = self.client.get(reverse('gestion_tubo') + '?tab=requerimientos&export=excel')
        self.assertEqual(xlsx_req.status_code, 200)
        self.assertIn('Tubo_', xlsx_req['Content-Disposition'])
        wb_req = openpyxl.load_workbook(BytesIO(xlsx_req.content))
        headers_req = [cell.value for cell in wb_req.active[1]]
        self.assertIn('N° Tubo', headers_req)

        # 3. Reportes: exportación independiente para Planilla de Cumplimiento y para Ajustes de Desempeño
        r_rep = self.client.get(reverse('gestion_reportes'))
        self.assertContains(r_rep, '?export=excel_planilla')
        self.assertContains(r_rep, '?export=excel_ajustes')

        xlsx_aj = self.client.get(reverse('gestion_reportes') + '?export=excel_ajustes')
        self.assertEqual(xlsx_aj.status_code, 200)
        self.assertIn('Ajustes_Desempenio_', xlsx_aj['Content-Disposition'])
        wb_aj = openpyxl.load_workbook(BytesIO(xlsx_aj.content))
        headers_aj = [cell.value for cell in wb_aj.active[1]]
        self.assertIn('Concepto', headers_aj)
        self.assertIn('% Ajuste', headers_aj)

    def test_portal_cliente_solo_estado_y_datos_personales_solo_en_perfil(self):
        from django.utils import timezone
        from configuration.models import ItemMedicion, Periodo

        admin = User.objects.create_superuser('admin_portal_clean', 'apc@example.test', 'Admin123!')
        sector = Sector.objects.create(nombre='Sector Casco Test', delegacion=self.delegacion, estado='Activo')
        vec = Vecino.objects.create(
            nombre='María González Pérez',
            primer_nombre='María',
            apellido_paterno='González',
            apellido_materno='Pérez',
            rut='12.345.678-5',
            direccion='Av. Balmaceda 120, La Serena',
            telefono='+56 9 8765 4321',
            sector=sector,
            delegacion=self.delegacion,
            estado='Activo',
        )
        cli_user = User.objects.create_user(
            '12345678-5', 'maria.portal@example.test', 'Pass123!', first_name='María', last_name='González Pérez'
        )
        rol_cli = Rol.objects.create(nombre_rol='Cliente', alcance='Personal', estado='Activo')
        func_cli = Funcionario.objects.create(
            user=cli_user,
            delegacion=self.delegacion,
            identificador_institucional='VEC-123456785',
            rut='12.345.678-5',
            telefono='+56 9 8765 4321',
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=func_cli, rol=rol_cli)

        hoy = timezone.localdate()
        periodo = Periodo.objects.create(
            fecha_inicio=hoy, fecha_termino=hoy + datetime.timedelta(days=30), dias_computables=20, estado='Abierto'
        )
        item = ItemMedicion.objects.create(nombre_item='Atención Portal', estado='Activo')
        func_admin = Funcionario.objects.filter(user=self.user).first() or Funcionario.objects.create(
            user=admin, delegacion=self.delegacion, identificador_institucional='FUN-APC'
        )
        actividad = Actividad.objects.create(
            funcionario=func_admin,
            item=item,
            periodo=periodo,
            fecha_actividad=hoy,
            descripcion_solicitud='Gestión interna',
            accion_ejecutada='Revisión técnica interna',
            tipo_registro='accion',
        )
        Evidencia.objects.create(actividad=actividad, momento='antes', ruta_archivo_url='evidencias/secret.png')

        at_cli = AtencionCiudadana.objects.create(
            solicitante='María González Pérez',
            vecino=vec,
            delegacion=self.delegacion,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Reparación de luminaria exterior',
            avance_observaciones='NOTA INTERNA CONFIDENCIAL DEL EQUIPO',
            estado='En proceso',
            actividad=actividad,
            creado_por=admin,
            usuario_responsable=admin,
        )

        self.client.force_login(cli_user)

        # 1. En /portal-cliente/ no se muestran datos personales duplicados, ni avances internos ni evidencias
        resp_portal = self.client.get(reverse('portal_cliente'))
        self.assertEqual(resp_portal.status_code, 200)
        self.assertNotContains(resp_portal, 'portal-datos-personales')
        self.assertNotContains(resp_portal, 'Mis Datos Personales')
        self.assertNotContains(resp_portal, 'NOTA INTERNA CONFIDENCIAL DEL EQUIPO')
        self.assertNotContains(resp_portal, 'Respuesta municipal')
        self.assertNotContains(resp_portal, 'Ver detalle y evidencias')
        self.assertContains(resp_portal, 'Ver estado')
        self.assertContains(resp_portal, 'abrirModalEstadoSolicitud')
        self.assertContains(resp_portal, 'id="modal-estado-solicitud"')
        self.assertNotContains(resp_portal, reverse('portal_cliente_detalle', args=[at_cli.id]))
        self.assertContains(resp_portal, 'En proceso')

        # 2. En /portal-cliente/atenciones/<id>/ solo estado y solicitud; sin evidencias ni notas internas
        resp_det = self.client.get(reverse('portal_cliente_detalle', args=[at_cli.id]))
        self.assertEqual(resp_det.status_code, 200)
        self.assertContains(resp_det, at_cli.codigo_atencion)
        self.assertContains(resp_det, 'En proceso')
        self.assertNotContains(resp_det, 'Evidencias y Registros del Terreno')
        self.assertNotContains(resp_det, 'Evidencia Validada')
        self.assertNotContains(resp_det, 'Respuesta y Avance Municipal')
        self.assertNotContains(resp_det, 'NOTA INTERNA CONFIDENCIAL DEL EQUIPO')

        # 3. En /perfil/ (Mis Datos y Foto) se muestran sus datos completos en solo lectura salvo teléfono y correo
        resp_perf = self.client.get(reverse('perfil_usuario'))
        self.assertEqual(resp_perf.status_code, 200)
        self.assertContains(resp_perf, 'Av. Balmaceda 120, La Serena')
        self.assertContains(resp_perf, 'Sector Casco Test')
        self.assertContains(resp_perf, self.delegacion.nombre)
        self.assertContains(resp_perf, 'name="email"')
        self.assertContains(resp_perf, 'name="telefono"')
        self.assertNotContains(resp_perf, 'name="direccion"')
        self.assertNotContains(resp_perf, 'name="rut"')

        # POST solo actualiza correo y teléfono, nunca dirección ni RUT ni nombre
        self.client.post(reverse('perfil_usuario'), {
            'accion': 'actualizar_datos',
            'email': 'maria.actualizada@example.test',
            'telefono': '977776666',
            'direccion': 'Calle Falsa 999',
            'rut': '9.999.999-9',
        })
        cli_user.refresh_from_db()
        vec.refresh_from_db()
        self.assertEqual(cli_user.email, 'maria.actualizada@example.test')
        self.assertEqual(vec.telefono, '+56 9 7777 6666')
        self.assertEqual(vec.direccion, 'Av. Balmaceda 120, La Serena')
        self.assertEqual(vec.rut, '12.345.678-5')

        # 4. Buscador en tiempo real (tarjetas del portal) y filtro por Tipo de Atención en /portal-cliente/
        tipo_alt = TipoAtencion.objects.create(nombre='Seguridad Vecinal Test', estado='Activo')
        sub_alt = SubAtencion.objects.create(tipo_atencion=tipo_alt, nombre='Ronda Preventiva Test', estado='Activa')
        at_alt = AtencionCiudadana.objects.create(
            solicitante='María González Pérez',
            vecino=vec,
            delegacion=self.delegacion,
            tipo_atencion=tipo_alt,
            sub_atencion=sub_alt,
            descripcion='Solicitud de patrullaje nocturno en pasaje',
            estado='Registrada',
            creado_por=admin,
            usuario_responsable=admin,
        )
        r_busq = self.client.get(reverse('portal_cliente'), {'q': 'luminaria'})
        self.assertContains(r_busq, at_cli.codigo_atencion)
        self.assertNotContains(r_busq, at_alt.codigo_atencion)
        self.assertContains(r_busq, 'data-realtime-card="portal-solicitudes"')
        self.assertContains(r_busq, 'newPortalSolicitudes')

        r_tipo = self.client.get(reverse('portal_cliente'), {'tipo': str(tipo_alt.id)})
        self.assertContains(r_tipo, at_alt.codigo_atencion)
        self.assertNotContains(r_tipo, at_cli.codigo_atencion)
        self.assertContains(r_tipo, 'name="tipo"')


class PlanillaReportesYPermisosTests(TestCase):
    def setUp(self):
        self.del1 = Delegacion.objects.create(nombre='Delegación Centro', estado='Activa')
        self.del2 = Delegacion.objects.create(nombre='Delegación Norte', estado='Activa')

        self.rol_admin = Rol.objects.create(nombre_rol='Administrador')
        self.rol_coord = Rol.objects.create(nombre_rol='Coordinador')
        self.rol_del = Rol.objects.create(nombre_rol='Delegado Municipal')
        self.rol_op = Rol.objects.create(nombre_rol='Operador')
        self.rol_cons = Rol.objects.create(nombre_rol='Consultor')
        self.rol_cli = Rol.objects.create(nombre_rol='Cliente')

        hoy = timezone.localdate()
        self.periodo = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=15),
            fecha_termino=hoy + datetime.timedelta(days=45),
            dias_computables=60,
            estado='Abierto',
        )

        self.u_admin, self.f_admin = self._mk_func(
            'adm_planilla', 'Admin', 'General', 'ADM-01', self.del1, self.rol_admin, superuser=True
        )
        self.u_coord, self.f_coord = self._mk_func(
            'coord_planilla', 'Camila', 'Coord', 'CRD-01', self.del1, self.rol_coord
        )
        self.u_del1, self.f_del1 = self._mk_func(
            'del1_planilla', 'Roberto', 'DelUno', 'DEL-01', self.del1, self.rol_del
        )
        self.u_del2, self.f_del2 = self._mk_func(
            'del2_planilla', 'Marcela', 'DelDos', 'DEL-02', self.del2, self.rol_del
        )
        self.u_op1, self.f_op1 = self._mk_func(
            'op1_planilla', 'Diego', 'OperadorUno', 'FUN-01', self.del1, self.rol_op
        )
        self.u_cons1, self.f_cons1 = self._mk_func(
            'cons1_planilla', 'Sofia', 'ConsultoraUno', 'CON-01', self.del1, self.rol_cons
        )
        self.u_op2, self.f_op2 = self._mk_func(
            'op2_planilla', 'Pablo', 'OperadorDos', 'FUN-02', self.del2, self.rol_op
        )
        self.u_cli, self.f_cli = self._mk_func(
            'cli_planilla', 'Vecino', 'Portal', 'CLI-01', self.del1, self.rol_cli
        )

    def _mk_func(self, username, first, last, ident, delegacion, rol, superuser=False):
        user = User.objects.create_user(
            username=username,
            email=f'{username}@example.test',
            password='Password123!',
            first_name=first,
            last_name=last,
            is_staff=superuser,
            is_superuser=superuser,
        )
        func = Funcionario.objects.create(
            user=user,
            delegacion=delegacion,
            identificador_institucional=ident,
            estado='Activo',
            debe_cambiar_contrasena=False,
        )
        FuncionarioRol.objects.create(funcionario=func, rol=rol)
        return user, func

    def test_planilla_fija_y_asignacion_por_admin_y_coordinador(self):
        import openpyxl
        from configuration.models import ConfiguracionMeta
        from configuration.planilla import PLANILLA_ITEMS_FIJOS, ensure_fixed_items

        items = ensure_fixed_items()
        self.assertEqual(len(items), 8)
        self.assertEqual(
            sum(spec['ponderacion'] for spec, _ in items if spec['grupo'] == 'base'),
            100.0,
        )

        # Validar que ConfiguracionMeta acepta meta=0 y ponderacion=-10 para RECLAMOS
        reclamos_item = next(it for spec, it in items if spec['codigo'] == 'IT008')
        meta_recl = ConfiguracionMeta(
            periodo=self.periodo,
            item=reclamos_item,
            funcionario=self.f_op1,
            valor_objetivo=0,
            ponderacion=-10,
        )
        meta_recl.full_clean()
        meta_recl.save()

        # Coordinador accede a reportes, ve a todos los funcionarios aparte de sí mismo y asigna metas a op1
        self.client.force_login(self.u_coord)
        resp_coord = self.client.get(reverse('gestion_reportes'))
        self.assertEqual(resp_coord.status_code, 200)
        self.assertContains(resp_coord, 'Diego OperadorUno')
        self.assertContains(resp_coord, 'Pablo OperadorDos')
        self.assertContains(resp_coord, 'Camila Coord')
        self.assertContains(resp_coord, '+ Asignar Metas a Funcionario')
        self.assertNotContains(resp_coord, 'Configurar Metas')
        self.assertNotContains(resp_coord, 'Consolidado Comunal — Todas las Delegaciones')
        self.assertNotContains(resp_coord, 'Estado Semáforo')
        coord_html = resp_coord.content.decode('utf-8')
        self.assertEqual(coord_html.count('onclick="abrirModalMetasPlanilla()"'), 1)
        self.assertIn('(Max 3)', coord_html)
        self.assertIn('id="tabla-semaforo-general"', coord_html)
        for col_hdr in (
            'Área', 'Responsable', 'Licencias', 'Vacaciones', 'Emergencias',
            'Compensatorios Administrativos', 'Días Totales',
            'Objetivo al Día de Hoy', '60%', 'Avance', 'Promedio',
        ):
            self.assertIn(col_hdr, coord_html)
        self.assertIn('<td class="py-2 px-3 text-left">Reclamos</td>', coord_html)
        self.assertIn('<td class="py-2 px-3 text-left">', coord_html)
        self.assertContains(resp_coord, 'Diego OperadorUno')
        self.assertContains(resp_coord, 'Pablo OperadorDos')
        self.assertContains(resp_coord, 'Camila Coord')
        self.assertContains(resp_coord, 'Meta Trimestre')
        self.assertContains(resp_coord, 'Avance Actual Meta')
        self.assertContains(resp_coord, '% de Cumplimiento')
        self.assertContains(resp_coord, 'Cumplimiento Ponderado')
        for spec in PLANILLA_ITEMS_FIJOS:
            self.assertContains(resp_coord, spec['nombre'])

        # Intentar asignar meta > 3 a FELICITACIONES (IT007) debe ser rechazado por sistema
        fel_item = next(it for spec, it in items if spec['codigo'] == 'IT007')
        resp_fel_err = self.client.post(reverse('gestion_reportes'), {
            'accion': 'asignar_metas_funcionario',
            'funcionario_id': str(self.f_op1.id),
            'periodo_id': str(self.periodo.id),
            f'meta_{fel_item.id}': '4',
            f'ponderacion_{fel_item.id}': '10',
        }, follow=True)
        self.assertContains(resp_fel_err, 'máximo permitido de 3')

        # Asignar metas y ponderador personalizado (ej. 20% al primer ítem en vez de 15%)
        post_data = {
            'accion': 'asignar_metas_funcionario',
            'funcionario_id': str(self.f_op1.id),
            'periodo_id': str(self.periodo.id),
        }
        for spec, it in items:
            post_data[f'meta_{it.id}'] = str(int(spec['meta_default']))
            post_data[f'ponderacion_{it.id}'] = '20' if spec['codigo'] == 'IT001' else str(int(spec['ponderacion']))

        resp_post = self.client.post(reverse('gestion_reportes'), post_data, follow=True)
        self.assertEqual(resp_post.status_code, 200)
        self.assertEqual(
            ConfiguracionMeta.objects.filter(funcionario=self.f_op1, periodo=self.periodo).count(),
            8,
        )
        self.assertEqual(
            float(ConfiguracionMeta.objects.get(funcionario=self.f_op1, periodo=self.periodo, item=items[0][1]).ponderacion),
            20.0,
        )
        self.assertContains(resp_post, 'Diego OperadorUno')
        self.assertContains(resp_post, '60')
        self.assertContains(resp_post, '20%')

        # Verificar tope máximo de 3 felicitaciones registradas por sistema en actividades/atenciones
        for idx in range(3):
            r_act = self.client.post(reverse('gestion_actividades'), {
                'fecha_actividad': timezone.localdate().isoformat(),
                'descripcion_solicitud': f'Felicitación {idx + 1}',
                'accion_ejecutada': 'Reconocimiento ciudadano',
                'contacto_nombre': 'Vecino Feliz',
                'contacto_telefono': '+56911112222',
                'funcionario_id': str(self.f_op1.id),
                'item_id': str(fel_item.id),
                'periodo_id': str(self.periodo.id),
                'tipo_registro': 'felicitacion',
            }, follow=True)
            self.assertEqual(r_act.status_code, 200)
        self.assertEqual(Actividad.objects.filter(funcionario=self.f_op1, periodo=self.periodo, tipo_registro='felicitacion').count(), 3)

        r_act_4 = self.client.post(reverse('gestion_actividades'), {
            'fecha_actividad': timezone.localdate().isoformat(),
            'descripcion_solicitud': 'Felicitación 4 bloqueada',
            'accion_ejecutada': 'No debe guardarse',
            'contacto_nombre': 'Vecino Feliz',
            'contacto_telefono': '+56911112222',
            'funcionario_id': str(self.f_op1.id),
            'item_id': str(fel_item.id),
            'periodo_id': str(self.periodo.id),
            'tipo_registro': 'felicitacion',
        }, follow=True)
        self.assertContains(r_act_4, 'máximo de 3 felicitaciones permitidas')
        self.assertEqual(Actividad.objects.filter(funcionario=self.f_op1, periodo=self.periodo, tipo_registro='felicitacion').count(), 3)

        # Administrador también ve todas las delegaciones, edita meta y exporta planilla Excel
        self.client.force_login(self.u_admin)
        resp_adm = self.client.get(reverse('gestion_reportes') + f'?func_id={self.f_op1.id}&periodo_id={self.periodo.id}')
        self.assertEqual(resp_adm.status_code, 200)
        self.assertContains(resp_adm, '+ Asignar Metas a Funcionario')
        self.assertIsNone(re.search(r'(?<![_-])\bSGR\b(?![_-])', resp_adm.content.decode('utf-8'), flags=re.IGNORECASE))

        xlsx_resp = self.client.get(
            reverse('gestion_reportes') + f'?export=excel_planilla&func_id={self.f_op1.id}&periodo_id={self.periodo.id}'
        )
        self.assertEqual(xlsx_resp.status_code, 200)
        wb = openpyxl.load_workbook(BytesIO(xlsx_resp.content))
        ws = wb.active
        valores = [ws.cell(row=r, column=1).value for r in range(1, ws.max_row + 1)]
        self.assertIn('Atención de usuario teléfono y presencial', valores)
        self.assertIn('Soluciones al ingreso al tubo', valores)
        self.assertIn('Felicitaciones (Max 3)', valores)
        self.assertIn('Reclamos', valores)

        xlsx_sem = self.client.get(
            reverse('gestion_reportes') + f'?export=excel_semaforo&periodo_id={self.periodo.id}'
        )
        self.assertEqual(xlsx_sem.status_code, 200)
        wb_sem = openpyxl.load_workbook(BytesIO(xlsx_sem.content))
        ws_sem = wb_sem.active
        sem_headers = [ws_sem.cell(row=1, column=c).value for c in range(1, 12)]
        self.assertEqual(sem_headers[0], 'ÁREA')
        self.assertEqual(sem_headers[-1], 'SEMÁFORO')
        col1_vals = [ws_sem.cell(row=r, column=1).value for r in range(1, ws_sem.max_row + 1)]
        self.assertIn('PROMEDIO', col1_vals)
        # Cuando no hay licencias/vacaciones/emergencias/compensatorios debe mostrar '0' en Excel y tabla
        self.assertEqual(ws_sem.cell(row=2, column=3).value, '0')
        self.assertEqual(ws_sem.cell(row=2, column=4).value, '0')
        self.assertEqual(ws_sem.cell(row=2, column=5).value, '0')
        self.assertEqual(ws_sem.cell(row=2, column=6).value, '0')

        # Emergencias se ingresan como Ajuste de Desempeño (pudiendo aplicarse a toda la delegación/región)
        resp_em = self.client.post(reverse('gestion_ajuste_desempenio'), {
            'periodo_id': str(self.periodo.id),
            'concepto': 'Emergencia',
            'valor_porcentaje': '10',
            'motivo': 'Contingencia climática regional',
            'aplicar_toda_delegacion': '1',
        }, follow=True)
        self.assertEqual(resp_em.status_code, 200)
        from configuration.planilla import build_semaforo_equipo
        sem_data = build_semaforo_equipo([self.f_op1, self.f_coord], self.periodo)
        self.assertTrue(all(f['emergencias'] == '10%' for f in sem_data['filas']))

    def test_visibilidad_por_rol_delegado_operador_consultor_y_cliente(self):
        from configuration.models import ConfiguracionMeta
        from configuration.planilla import ensure_fixed_items

        items = ensure_fixed_items()
        item_at = items[0][1]

        # Asignar meta distinta a op1 (Del1, 50% avance) y op2 (Del2, 100% meta=10)
        ConfiguracionMeta.objects.create(
            periodo=self.periodo, item=item_at,
            funcionario=self.f_op1, valor_objetivo=2, ponderacion=15,
        )
        ConfiguracionMeta.objects.create(
            periodo=self.periodo, item=item_at,
            funcionario=self.f_cons1, valor_objetivo=1, ponderacion=15,
        )
        ConfiguracionMeta.objects.create(
            periodo=self.periodo, item=item_at,
            funcionario=self.f_op2, valor_objetivo=10, ponderacion=15,
        )
        act_op1 = Actividad.objects.create(
            fecha_actividad=timezone.localdate(),
            descripcion_solicitud='Atención validada OP1',
            accion_ejecutada='Atención presencial realizada',
            contacto_nombre='Vecino Prueba',
            contacto_telefono='+56912345678',
            funcionario=self.f_op1,
            item=item_at,
            periodo=self.periodo,
            da_puntaje=True,
        )
        ValidacionEvidencia.objects.create(actividad=act_op1, resultado='Aprobado', verificador=self.f_del1)

        # 1. Delegado Del1: ve empleados de Del1 y a sí mismo en la tabla semáforo, NO ve a Del2, y NO puede asignar metas
        self.client.force_login(self.u_del1)
        r_del = self.client.get(reverse('gestion_reportes'))
        self.assertEqual(r_del.status_code, 200)
        self.assertContains(r_del, 'id="tabla-semaforo-general"')
        self.assertContains(r_del, 'Diego OperadorUno')
        self.assertContains(r_del, 'Roberto DelUno')
        self.assertNotContains(r_del, 'PABLO OPERADORDOS')
        self.assertNotContains(r_del, 'Pablo OperadorDos')
        self.assertNotContains(r_del, '+ Asignar Metas a Funcionario')

        r_del_post = self.client.post(reverse('gestion_reportes'), {
            'accion': 'asignar_metas_funcionario',
            'funcionario_id': str(self.f_op1.id),
            'periodo_id': str(self.periodo.id),
            f'meta_{item_at.id}': '99',
        })
        self.assertRedirects(r_del_post, reverse('gestion_reportes'))
        self.assertEqual(ConfiguracionMeta.objects.get(funcionario=self.f_op1, item=item_at).valor_objetivo, 2)

        # 2. Operador (Del1): solo se ve a sí mismo (sin tabla semáforo multi-persona) y ve Puntaje General Promediado (op1=50%, cons1=0% -> promedio 25.0%)
        self.client.force_login(self.u_op1)
        r_op = self.client.get(reverse('gestion_reportes') + f'?func_id={self.f_cons1.id}')
        self.assertEqual(r_op.status_code, 200)
        self.assertContains(r_op, 'Diego OperadorUno')
        self.assertNotContains(r_op, 'id="tabla-semaforo-general"')
        self.assertNotContains(r_op, 'Sofia ConsultoraUno')
        self.assertNotContains(r_op, 'SOFIA CONSULTORAUNO')
        self.assertNotContains(r_op, 'Pablo OperadorDos')
        self.assertNotContains(r_op, 'name="func_id"')
        self.assertNotContains(r_op, '+ Asignar Metas a Funcionario')
        self.assertContains(r_op, 'Puntaje General Promediado')
        self.assertContains(r_op, '25.0%')

        # 3. Consultor (Del1): también ve solo su ficha y puntaje general promediado
        self.client.force_login(self.u_cons1)
        r_cons = self.client.get(reverse('gestion_reportes'))
        self.assertEqual(r_cons.status_code, 200)
        self.assertContains(r_cons, 'Sofia ConsultoraUno')
        self.assertNotContains(r_cons, 'id="tabla-semaforo-general"')
        self.assertNotContains(r_cons, 'Diego OperadorUno')
        self.assertNotContains(r_cons, 'DIEGO OPERADORUNO')
        self.assertContains(r_cons, '25.0%')

        # 4. Cliente sigue bloqueado en reportes
        self.client.force_login(self.u_cli)
        r_cli = self.client.get(reverse('gestion_reportes'))
        self.assertIn(r_cli.status_code, (302, 403))

    def test_archivo_opcional_ajustes_y_semaforo_por_funcionario(self):
        from agenda.models import AjusteDesempenio
        from configuration.planilla import ensure_fixed_items

        items = ensure_fixed_items()
        self.client.force_login(self.u_coord)

        post_data = {
            'accion': 'asignar_metas_funcionario',
            'funcionario_id': str(self.f_op1.id),
            'periodo_id': str(self.periodo.id),
        }
        for spec, it in items:
            post_data[f'meta_{it.id}'] = str(int(spec['meta_default']))
            post_data[f'ponderacion_{it.id}'] = str(int(spec['ponderacion']))

        resp = self.client.post(reverse('gestion_reportes'), post_data, follow=True)
        self.assertEqual(resp.status_code, 200)
        self.assertNotContains(resp, 'id="meta-archivo-respaldo"')

        # Resumen de Semáforos debe contar por funcionario, no por cantidad de ConfiguracionMeta (8+ ítems)
        ctx = resp.context
        total_sem = ctx['verdes'] + ctx['ambares'] + ctx['rojos']
        self.assertEqual(total_sem, len(ctx['semaforo_equipo']['filas']))
        self.assertEqual(total_sem, 7)  # 7 funcionarios activos no-cliente

        # El archivo de respaldo opcional vive en Ajustes de Meta (AjusteDesempenio)
        self.client.force_login(self.u_del1)
        with TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                archivo = SimpleUploadedFile('respaldo_ajuste.pdf', b'%PDF-1.4 ajuste', content_type='application/pdf')
                resp_aj_file = self.client.post(reverse('gestion_ajuste_desempenio'), {
                    'funcionario_id': str(self.f_op1.id),
                    'periodo_id': str(self.periodo.id),
                    'concepto': 'Licencia Médica',
                    'valor_porcentaje': '10',
                    'motivo': 'Licencia médica con respaldo PDF',
                    'archivo_respaldo': archivo,
                }, follow=True)
                self.assertEqual(resp_aj_file.status_code, 200)
                self.assertContains(resp_aj_file, 'id="ajuste-archivo-respaldo"')
                self.assertContains(resp_aj_file, 'Ver archivo')
                aj_file = AjusteDesempenio.objects.get(motivo='Licencia médica con respaldo PDF')
                self.assertTrue(bool(aj_file.archivo_respaldo.name))

                # También debe permitir crear ajuste sin adjuntar archivo (opcional)
                resp_aj_plain = self.client.post(reverse('gestion_ajuste_desempenio'), {
                    'funcionario_id': str(self.f_op1.id),
                    'periodo_id': str(self.periodo.id),
                    'concepto': 'Vacaciones',
                    'valor_porcentaje': '5',
                    'motivo': 'Vacaciones sin archivo',
                }, follow=True)
                self.assertEqual(resp_aj_plain.status_code, 200)
                aj_plain = AjusteDesempenio.objects.get(motivo='Vacaciones sin archivo')
                self.assertFalse(bool(aj_plain.archivo_respaldo.name))

    def test_atencion_item_y_flujo_vecino_mas_jjvv_y_comentarios_edicion(self):
        from activities.models import get_or_create_actividad_para_atencion

        tipo = TipoAtencion.objects.create(nombre='Social', estado='Activo')
        sub = SubAtencion.objects.create(tipo_atencion=tipo, nombre='Orientación Social', estado='Activa')
        item_esp = ItemMedicion.objects.create(codigo='IT002', nombre_item='Visitas, reuniones con organizaciones', estado='Activo')

        vec_dir = Vecino.objects.create(
            nombre='Carlos Presidente',
            primer_nombre='Carlos',
            apellido_paterno='Presidente',
            rut='15.111.222-3',
            delegacion=self.del1,
            estado='Activo',
        )
        vec_no_dir = Vecino.objects.create(
            nombre='Luis Externo',
            primer_nombre='Luis',
            apellido_paterno='Externo',
            rut='16.222.333-4',
            delegacion=self.del1,
            estado='Activo',
        )
        org = OrganizacionComunitaria.objects.create(
            nombre='JJVV Los Copihues',
            tipo_organizacion='Junta de Vecinos',
            delegacion=self.del1,
            presidente_nombre='Carlos Presidente',
            presidente_rut='15.111.222-3',
            estado='Activa',
        )

        self.client.force_login(self.u_op1)

        # 1. Al seleccionar vecino arriba + representa JJVV abajo, rechaza si no pertenece a la directiva
        r_bad = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'chk_representa_org': '1',
            'vecino_id': str(vec_no_dir.id),
            'solicitante': f'{vec_no_dir.nombre} ({vec_no_dir.rut})',
            'organizacion_id': str(org.id),
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'item_id': str(item_esp.id),
            'descripcion': 'Intento con vecino ajeno a directiva',
            'va_a_tubo': '0',
        }, follow=True)
        self.assertContains(r_bad, 'no pertenece a la junta de vecinos')
        self.assertEqual(AtencionCiudadana.objects.filter(descripcion='Intento con vecino ajeno a directiva').count(), 0)

        # 2. Con vecino directivo + JJVV + Ítem elegido: guarda ambos (vecino y organización) e ítem
        r_ok = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'organizacion',
            'chk_representa_org': '1',
            'vecino_id': str(vec_dir.id),
            'solicitante': f'{vec_dir.nombre} ({vec_dir.rut})',
            'organizacion_id': str(org.id),
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'item_id': str(item_esp.id),
            'descripcion': 'Reunión vecinal con directiva',
            'va_a_tubo': '0',
        }, follow=True)
        self.assertEqual(r_ok.status_code, 200)
        at = AtencionCiudadana.objects.get(descripcion='Reunión vecinal con directiva')
        self.assertEqual(at.vecino_id, vec_dir.id)
        self.assertEqual(at.organizacion_id, org.id)
        self.assertEqual(at.item_id, item_esp.id)

        act_gen = get_or_create_actividad_para_atencion(at)
        self.assertEqual(act_gen.item_id, item_esp.id)

        # 3. Al editar atención regular (va_a_tubo=False), recuadro de comentarios visible y guarda avance_observaciones
        html_at = r_ok.content.decode('utf-8')
        self.assertNotIn('id="bloque-org-representante"', html_at)
        self.assertNotIn('id="org_representante_vecino_input"', html_at)
        self.assertIn('Solo se permite crear la solicitud si el vecino pertenece a la junta de vecinos u organización como Presidente, Tesorero o Secretario.', html_at)
        idx_obs = html_at.index('id="at-edit-avanceobs"')
        idx_tubo = html_at.index('id="seccion-campos-tubo-edicion"')
        self.assertLess(idx_obs, idx_tubo)

        r_edit = self.client.post(reverse('gestion_atenciones_editar', args=[at.id]), {
            'descripcion': 'Reunión vecinal actualizada',
            'responsable_id': str(self.u_op1.id),
            'estado': 'En proceso',
            'va_a_tubo': 'false',
            'item_id': str(item_esp.id),
            'avance_observaciones': 'Se coordinó visita en terreno con directiva.',
        }, follow=True)
        self.assertEqual(r_edit.status_code, 200)
        at.refresh_from_db()
        self.assertEqual(at.avance_observaciones, 'Se coordinó visita en terreno con directiva.')
        self.assertFalse(at.va_a_tubo)

    def test_reglas_estados_pendiente_vencida_y_resuelta_exclusiva_evidencia(self):
        from core.utils import actualizar_atenciones_y_tubo_vencidos

        hoy = timezone.localdate()
        # Crear un período vigente que cubre hoy .. hoy + 20 días
        Periodo.objects.filter(fecha_inicio__lte=hoy, fecha_termino__gte=hoy).delete()
        per_actual = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=2),
            fecha_termino=hoy + datetime.timedelta(days=20),
            dias_computables=15,
            estado='Abierto',
        )
        per_siguiente = Periodo.objects.create(
            fecha_inicio=hoy + datetime.timedelta(days=21),
            fecha_termino=hoy + datetime.timedelta(days=50),
            dias_computables=20,
            estado='Abierto',
        )
        tipo = TipoAtencion.objects.create(nombre='Infraestructura', estado='Activo')
        sub = SubAtencion.objects.create(tipo_atencion=tipo, nombre='Alumbrado Público', estado='Activa')
        item_est = ItemMedicion.objects.create(codigo='IT001', nombre_item='Atención de usuario teléfono y presencial', estado='Activo')

        self.client.force_login(self.u_op1)

        # 1. Atención regular (va_a_tubo=0) -> queda automáticamente en 'Pendiente'
        r_reg = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'existente',
            'solicitante': 'Vecino Directo Reg',
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'item_id': str(item_est.id),
            'descripcion': 'Atención regular sin tubo',
            'va_a_tubo': '0',
        }, follow=True)
        self.assertEqual(r_reg.status_code, 200)
        at_reg = AtencionCiudadana.objects.get(descripcion='Atención regular sin tubo')
        self.assertEqual(at_reg.estado, 'Pendiente')

        # 2. Atención al Tubo en período vigente -> queda en 'Pendiente'
        self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'existente',
            'solicitante': 'Vecino Tubo Vigente',
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'item_id': str(item_est.id),
            'descripcion': 'Atención tubo período actual',
            'va_a_tubo': '1',
            'fecha_compromiso': (hoy + datetime.timedelta(days=5)).isoformat(),
        }, follow=True)
        at_tubo_pend = AtencionCiudadana.objects.get(descripcion='Atención tubo período actual')
        self.assertEqual(at_tubo_pend.periodo_id, per_actual.id)
        self.assertEqual(at_tubo_pend.estado, 'Pendiente')

        # 3. Atención al Tubo en otro período/trimestre -> queda en 'Registrada' (Ingresada)
        self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'existente',
            'solicitante': 'Vecino Tubo Futuro',
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'item_id': str(item_est.id),
            'descripcion': 'Atención tubo otro período',
            'va_a_tubo': '1',
            'fecha_compromiso': (hoy + datetime.timedelta(days=35)).isoformat(),
        }, follow=True)
        at_tubo_ing = AtencionCiudadana.objects.get(descripcion='Atención tubo otro período')
        self.assertEqual(at_tubo_ing.periodo_id, per_siguiente.id)
        self.assertEqual(at_tubo_ing.estado, 'Registrada')

        # 4. Bloqueo manual para pasar a 'Resuelta' (desde atenciones y desde tubo)
        r_blk_est = self.client.post(reverse('gestion_atenciones_estado', args=[at_reg.id]), {
            'nuevo_estado': 'Resuelta',
        }, follow=True)
        self.assertContains(r_blk_est, 'aprobarse una evidencia')
        at_reg.refresh_from_db()
        self.assertEqual(at_reg.estado, 'Pendiente')

        r_blk_edit = self.client.post(reverse('gestion_atenciones_editar', args=[at_reg.id]), {
            'descripcion': 'Intento cambiar a resuelta editando',
            'responsable_id': str(self.u_op1.id),
            'estado': 'Resuelta',
        }, follow=True)
        self.assertContains(r_blk_edit, 'aprobarse una evidencia')
        at_reg.refresh_from_db()
        self.assertEqual(at_reg.estado, 'Pendiente')

        r_blk_tubo = self.client.post(
            reverse('gestion_tubo_cambiar_estado', args=[at_tubo_pend.id]),
            {'nuevo_estado': 'Resuelta'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_blk_tubo.status_code, 400)
        at_tubo_pend.refresh_from_db()
        self.assertEqual(at_tubo_pend.estado, 'Pendiente')

        # 5. Exclusivamente al aprobar evidencia (Antes + Después) pasa a 'Resuelta'
        img_antes = SimpleUploadedFile('antes_at.txt', b'evidencia antes', content_type='text/plain')
        img_despues = SimpleUploadedFile('despues_at.txt', b'evidencia despues', content_type='text/plain')
        self.client.post(reverse('gestion_atenciones_subir_evidencia', args=[at_reg.id]), {
            'momento': 'antes',
            'archivos': img_antes,
        })
        self.client.post(reverse('gestion_atenciones_subir_evidencia', args=[at_reg.id]), {
            'momento': 'despues',
            'archivos': img_despues,
        })
        self.client.force_login(self.u_del1)
        self.client.post(reverse('gestion_atenciones_validar_evidencia', args=[at_reg.id]), {
            'resultado_evidencia': 'Aprobado',
        }, follow=True)
        at_reg.refresh_from_db()
        self.assertEqual(at_reg.estado, 'Resuelta')

        # 6. Auto-vencimiento a 'Vencida' cuando pasa fecha propuesta, período o trimestre
        at_exp_tubo = AtencionCiudadana.objects.create(
            solicitante='Tubo Vencido',
            delegacion=self.del1,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Compromiso con fecha pasada',
            usuario_responsable=self.u_op1,
            estado='Pendiente',
            va_a_tubo=True,
            fecha_compromiso=hoy - datetime.timedelta(days=1),
        )
        per_antiguo = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=40),
            fecha_termino=hoy - datetime.timedelta(days=5),
            dias_computables=25,
            estado='Cerrado',
        )
        at_exp_reg = AtencionCiudadana.objects.create(
            solicitante='Regular Período Vencido',
            delegacion=self.del1,
            periodo=per_antiguo,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Atención de período ya terminado',
            usuario_responsable=self.u_op1,
            estado='En proceso',
            va_a_tubo=False,
        )
        AtencionCiudadana.all_objects.filter(id=at_exp_reg.id).update(
            created_at=timezone.now() - datetime.timedelta(days=10)
        )
        comp_exp = CompromisoAgenda.objects.create(
            delegacion=self.del1,
            solicitante='Compromiso Sector Vencido',
            responsable=self.f_op1,
            fecha_comprometida=hoy - datetime.timedelta(days=2),
            estado='En proceso',
            observacion='Pendiente pasado de fecha',
        )
        at_resuelta_pasada = AtencionCiudadana.objects.create(
            solicitante='Resuelta Histórica',
            delegacion=self.del1,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Ya resuelta anteriormente',
            usuario_responsable=self.u_op1,
            estado='Resuelta',
            va_a_tubo=True,
            fecha_compromiso=hoy - datetime.timedelta(days=20),
        )

        actualizar_atenciones_y_tubo_vencidos(hoy=hoy)
        at_exp_tubo.refresh_from_db()
        at_exp_reg.refresh_from_db()
        comp_exp.refresh_from_db()
        at_resuelta_pasada.refresh_from_db()
        self.assertEqual(at_exp_tubo.estado, 'Vencida')
        self.assertEqual(at_exp_reg.estado, 'Vencida')
        self.assertEqual(comp_exp.estado, 'Vencida')
        self.assertEqual(at_resuelta_pasada.estado, 'Resuelta')

        # 7. Atención regular (va_a_tubo=False) del período/trimestre actual NO vence aunque tenga fecha_compromiso legado
        at_reg_legada = AtencionCiudadana.objects.create(
            solicitante='Regular Vigente Con Fecha Legada',
            delegacion=self.del1,
            periodo=per_actual,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Atención vigente sin tubo con fecha_compromiso histórica',
            usuario_responsable=self.u_op1,
            estado='Pendiente',
            va_a_tubo=False,
            fecha_compromiso=hoy - datetime.timedelta(days=30),
        )
        actualizar_atenciones_y_tubo_vencidos(hoy=hoy)
        at_reg_legada.refresh_from_db()
        self.assertEqual(at_reg_legada.estado, 'Pendiente')

    def test_metas_json_script_fuera_de_script_para_abrir_modal_fecha(self):
        self.client.force_login(self.u_coord)
        resp = self.client.get(reverse('gestion_metas'))
        self.assertEqual(resp.status_code, 200)
        html = resp.content.decode('utf-8')
        idx_json = html.index('id="periodos-rangos-existentes"')
        idx_js = html.index('function abrirModalCrearPeriodo()')
        self.assertLess(idx_json, idx_js)
        self.assertIn('onclick="abrirModalCrearPeriodo()"', html)

    def test_tarjeta_cumplimiento_roja_estados_sistema_evidencia_antes_y_periodo_actual_reportes(self):
        from agenda.models import AjusteDesempenio, CompromisoAgenda
        from core.utils import obtener_trimestre

        hoy = timezone.localdate()
        per_actual = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=5),
            fecha_termino=hoy + datetime.timedelta(days=20),
            dias_computables=18,
            estado='Abierto',
        )
        per_futuro = Periodo.objects.create(
            fecha_inicio=hoy + datetime.timedelta(days=25),
            fecha_termino=hoy + datetime.timedelta(days=55),
            dias_computables=20,
            estado='Abierto',
        )
        tipo = TipoAtencion.objects.create(nombre='Territorial', estado='Activo')
        sub = SubAtencion.objects.create(tipo_atencion=tipo, nombre='Visita', estado='Activa')

        # 1. Selectores manuales de edición no deben ofrecer 'Resuelta' ni 'Vencida', y backend los bloquea
        self.client.force_login(self.u_coord)
        resp_at = self.client.get(reverse('gestion_atenciones'))
        resp_tb = self.client.get(reverse('gestion_tubo'))
        html_at = resp_at.content.decode('utf-8')
        html_tb = resp_tb.content.decode('utf-8')

        for html_view in (html_at, html_tb):
            sel_ini = html_view.index('id="at-edit-estado"')
            sel_fin = html_view.index('</select>', sel_ini)
            sel_block = html_view[sel_ini:sel_fin]
            self.assertNotIn('value="Resuelta"', sel_block)
            self.assertNotIn('value="Vencida"', sel_block)

        # La tarjeta de % Cumplimiento en Tubo mantiene estilo rojo con mismo tamaño de tarjeta
        self.assertIn('bg-gradient-to-br from-[#8B1D19] to-[#C41230] rounded-2xl p-4', html_tb)

        at = AtencionCiudadana.objects.create(
            solicitante='Vecino Prueba',
            delegacion=self.del1,
            periodo=per_actual,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Caso para bloqueo manual de Vencida',
            usuario_responsable=self.u_op1,
            estado='Pendiente',
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=5),
        )
        resp_blk_v = self.client.post(
            reverse('gestion_atenciones_estado', args=[at.id]),
            {'nuevo_estado': 'Vencida'},
            follow=True,
        )
        self.assertContains(resp_blk_v, 'No se puede cambiar a')
        at.refresh_from_db()
        self.assertEqual(at.estado, 'Pendiente')

        resp_blk_tb = self.client.post(
            reverse('gestion_tubo_cambiar_estado', args=[at.id]),
            {'nuevo_estado': 'Vencida'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(resp_blk_tb.status_code, 400)

        # 2. Subir evidencia de 'antes' pasa automáticamente a 'En proceso' en Atención y Compromiso
        img_antes_1 = SimpleUploadedFile('antes_at.txt', b'evidencia antes atencion', content_type='text/plain')
        self.client.post(reverse('gestion_atenciones_subir_evidencia', args=[at.id]), {
            'momento': 'antes',
            'archivos': img_antes_1,
        })
        at.refresh_from_db()
        self.assertEqual(at.estado, 'En proceso')

        comp = CompromisoAgenda.objects.create(
            delegacion=self.del1,
            solicitante='Sector Prueba',
            responsable=self.f_op1,
            fecha_comprometida=hoy - datetime.timedelta(days=1),
            estado='Vencida',
            observacion='Compromiso vencido que recibe evidencia antes',
        )
        img_antes_2 = SimpleUploadedFile('antes_comp.txt', b'evidencia antes comp', content_type='text/plain')
        self.client.post(reverse('gestion_tubo_sector_subir_evidencia', args=[comp.id]), {
            'momento': 'antes',
            'archivos': img_antes_2,
        })
        comp.refresh_from_db()
        self.assertEqual(comp.estado, 'En proceso')

        # 3. En Reportes las tablas seleccionan automáticamente el período actual (no un período futuro)
        AjusteDesempenio.objects.create(
            funcionario=self.f_op1,
            periodo=per_actual,
            concepto='Vacaciones',
            valor_porcentaje=5,
            motivo='Ajuste período actual',
            autorizador=self.f_del1,
        )
        AjusteDesempenio.objects.create(
            funcionario=self.f_op1,
            periodo=per_futuro,
            concepto='Vacaciones',
            valor_porcentaje=5,
            motivo='Ajuste período futuro',
            autorizador=self.f_del1,
        )
        resp_rep = self.client.get(reverse('gestion_reportes'))
        self.assertEqual(resp_rep.status_code, 200)
        self.assertEqual(resp_rep.context['periodo_planilla'].id, per_actual.id)
        motivos_rep = [a.motivo for a in resp_rep.context['ajustes_desempenio']]
        self.assertIn('Ajuste período actual', motivos_rep)
        self.assertNotIn('Ajuste período futuro', motivos_rep)
        self.assertContains(resp_rep, per_actual.get_trimestre_label())
        self.assertContains(resp_rep, str(per_actual))
        self.assertNotIn('Período ', str(per_actual))

    def test_inicio_semaforo_unificado_iconos_topbar_una_fecha_observaciones_e_items_obligatorios(self):
        from configuration.planilla import ensure_fixed_items
        from core.utils import obtener_trimestre

        items = ensure_fixed_items()
        item_taller = next(it for spec, it in items if spec['codigo'] == 'IT004')
        self.assertEqual(item_taller.nombre_item, 'Gestión de talleres y actividades')

        hoy = timezone.localdate()
        per_actual = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=5),
            fecha_termino=hoy + datetime.timedelta(days=20),
            dias_computables=18,
            estado='Abierto',
        )

        # 1. Semáforo e indicadores en Inicio coinciden con Reportes en el mismo ámbito y sus íconos de módulo son neutros (no rojos)
        self.client.force_login(self.u_coord)
        resp_rep = self.client.get(reverse('gestion_reportes') + f'?delegacion={self.del1.id}')
        resp_ini = self.client.get(reverse('gestion_inicio'))
        self.assertEqual(resp_ini.status_code, 200)
        self.assertEqual(resp_ini.context['verdes_del'], resp_rep.context['verdes'])
        self.assertEqual(resp_ini.context['ambares_del'], resp_rep.context['ambares'])
        self.assertEqual(resp_ini.context['rojos_del'], resp_rep.context['rojos'])
        self.assertEqual(resp_ini.context['promedio_meta_del'], resp_rep.context['pct_equipo_global'])

        # También en ámbito Global (Admin) concuerda exactamente con Reportes Global
        self.client.force_login(self.u_admin)
        self.client.get(reverse('cambiar_delegacion', args=[0]))
        resp_rep_glob = self.client.get(reverse('gestion_reportes'))
        resp_ini_glob = self.client.get(reverse('gestion_inicio'))
        self.assertEqual(resp_ini_glob.context['verdes_del'], resp_rep_glob.context['verdes'])
        self.assertEqual(resp_ini_glob.context['ambares_del'], resp_rep_glob.context['ambares'])
        self.assertEqual(resp_ini_glob.context['rojos_del'], resp_rep_glob.context['rojos'])
        self.assertEqual(resp_ini_glob.context['promedio_meta_del'], resp_rep_glob.context['pct_equipo_global'])

        self.client.force_login(self.u_coord)

        html_ini = resp_ini.content.decode('utf-8')
        # Tarjetas de módulos (Tubo de Compromiso / Cartas) usan íconos neutros, no bg-red-50 fijo
        idx_tubo_card = html_ini.index('>Tubo de Compromiso</h4>')
        slice_tubo = html_ini[max(0, idx_tubo_card - 350):idx_tubo_card]
        self.assertIn('bg-slate-100', slice_tubo)
        self.assertNotIn('w-10 h-10 rounded-xl bg-red-50 text-[#C41230]', slice_tubo)

        # 2. Topbar muestra una sola fecha (Trimestre N - fecha_inicio a fecha_termino)
        q_num, _ = obtener_trimestre(hoy)
        idx_badge = html_ini.index('id="topbar-periodo-badge"')
        badge_slice = html_ini[idx_badge:html_ini.index('</div>', idx_badge)]
        self.assertIn(f'Trimestre {q_num} - {per_actual}', badge_slice)
        self.assertNotIn('·', badge_slice)

        # 3. En Atenciones: ítem obligatorio, sin IT004 en nombre de opción (va abajo en data-meta),
        #    columna Observaciones en tabla y sincronización change de vaTuboSelect al editar
        tipo = TipoAtencion.objects.create(codigo='TA001', nombre='Asistencia Social', estado='Activo')
        sub = SubAtencion.objects.create(codigo='SA001', tipo_atencion=tipo, nombre='Orientación Vecinal', estado='Activa')

        resp_no_item = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'existente',
            'solicitante': 'Vecino Sin Item',
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'descripcion': 'Debe exigir ítem de medición',
        }, follow=True)
        self.assertContains(resp_no_item, 'Debes seleccionar un ítem asociado.')
        self.assertFalse(AtencionCiudadana.objects.filter(descripcion='Debe exigir ítem de medición').exists())

        resp_ok = self.client.post(reverse('gestion_atenciones'), {
            'modo_vecino': 'existente',
            'solicitante': 'Vecino Con Observación',
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'item_id': str(item_taller.id),
            'descripcion': 'Atención con ítem obligatorio',
            'va_a_tubo': '0',
        }, follow=True)
        at_creada = AtencionCiudadana.objects.get(descripcion='Atención con ítem obligatorio')
        self.assertRegex(at_creada.codigo_atencion, r'^ATN-\d{6}$')
        self.assertIsNone(at_creada.codigo_tubo)
        self.assertEqual(at_creada.get_evidencia_codigo(), f"EVI-{at_creada.codigo_atencion.split('-', 1)[1]}")
        at_creada.avance_observaciones = 'Seguimiento inicial coordinado con cuadrilla'
        at_creada.save(update_fields=['avance_observaciones'])

        resp_at_get = self.client.get(reverse('gestion_atenciones'))
        html_at = resp_at_get.content.decode('utf-8')
        self.assertIn('>Descripción</th>', html_at)
        self.assertIn('<th class="py-2.5 px-3 whitespace-nowrap">Observaciones</th>', html_at)
        self.assertIn('>Fecha de<br>Recepción</th>', html_at)
        self.assertIn('desc-roll', html_at)
        self.assertIn('sgr-table-card', html_at)
        self.assertNotIn('Sincronizar con Tubo', html_at)
        self.assertNotIn('sincronizan en ambos módulos', html_at)
        self.assertIn('id="at-tubo-cod-badge"', html_at)
        self.assertIn('Seguimiento inicial coordinado con cuadrilla', html_at)
        self.assertIn(f'data-meta="IT004', html_at)
        self.assertNotIn('IT004 — Gestión de talleres y actividades', html_at)
        self.assertIn('Gestión de talleres y actividades</option>', html_at)
        self.assertIn('vaTuboSelect.dispatchEvent(new Event(\'change\'))', html_at)

        # API de subatenciones incluye código para mostrarlo en data-meta y no en el nombre visible
        resp_sub_api = self.client.get(reverse('api_subatenciones', args=[tipo.id]))
        self.assertEqual(resp_sub_api.status_code, 200)
        subs_json = resp_sub_api.json()['subatenciones']
        self.assertEqual(subs_json[0]['codigo'], 'SA001')
        self.assertEqual(subs_json[0]['nombre'], 'Orientación Vecinal')

        # 4. Tabla de Atenciones y Tubo muestran Ítem, NO muestran trimestre en la tabla,
        #    se filtran automáticamente al período actual y Compromiso Sectorial tiene su formulario de edición
        self.assertIn('>Ítem</th>', html_at)
        self.assertNotIn('Ítem de Medición', html_at)
        self.assertIn(item_taller.nombre_item, html_at)
        self.assertEqual(resp_at_get.context['filtro_periodo'], str(per_actual.id))

        # Verificar que el trimestre NO aparece en ninguna celda de la fila de Atenciones
        idx_at_row = html_at.index(at_creada.codigo_atencion)
        at_row_end = html_at.index('</tr>', idx_at_row)
        at_row_html = html_at[idx_at_row:at_row_end]
        self.assertNotIn(per_actual.get_trimestre_label(), at_row_html)

        from agenda.models import CompromisoAgenda
        sec_nuevo = Sector.objects.create(delegacion=self.del1, nombre='Sector Las Compañías', estado='Activo')
        per_futuro = Periodo.objects.create(
            fecha_inicio=hoy + datetime.timedelta(days=25),
            fecha_termino=hoy + datetime.timedelta(days=55),
            dias_computables=20,
            estado='Abierto',
        )
        at_futuro = AtencionCiudadana.objects.create(
            solicitante='Vecino Período Futuro',
            delegacion=self.del1,
            periodo=per_futuro,
            item=item_taller,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Atención de otro período oculta por defecto',
            usuario_responsable=self.u_op1,
            estado='Registrada',
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=30),
        )
        at_tubo = AtencionCiudadana.objects.create(
            solicitante='Vecino Tubo Ítem',
            delegacion=self.del1,
            periodo=per_actual,
            item=item_taller,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Atención en Tubo con ítem',
            usuario_responsable=self.u_op1,
            estado='Pendiente',
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=4),
        )
        comp_sec = CompromisoAgenda.objects.create(
            delegacion=self.del1,
            periodo=per_actual,
            responsable=self.f_op1,
            solicitante='Referente Sectorial Inicial',
            origen='INT',
            fecha_comprometida=hoy + datetime.timedelta(days=6),
            estado='Pendiente',
            observacion='Compromiso sectorial inicial',
        )
        # Por defecto Atenciones y Tubo filtran al período actual (ocultan período futuro)
        resp_at_def = self.client.get(reverse('gestion_atenciones'))
        self.assertNotContains(resp_at_def, at_futuro.codigo_atencion)
        self.assertContains(resp_at_def, at_tubo.codigo_atencion)

        resp_tb_get = self.client.get(reverse('gestion_tubo'))
        html_tb = resp_tb_get.content.decode('utf-8')
        self.assertEqual(resp_tb_get.context['filtro_periodo'], str(per_actual.id))
        self.assertNotIn(at_futuro.get_codigo_tubo(), html_tb)
        self.assertIn(at_tubo.get_codigo_tubo(), html_tb)
        self.assertIn('>Descripción</th>', html_tb)
        self.assertIn('>Avance / Observaciones</th>', html_tb)
        self.assertIn('>Ítem</th>', html_tb)
        self.assertNotIn('Ítem de Medición', html_tb)
        self.assertNotIn('Sincronizar con Tubo', html_tb)
        self.assertNotIn('sincronizan en ambos módulos', html_tb)
        self.assertIn(f'data-codigotubo="{at_tubo.get_codigo_tubo()}"', html_tb)
        self.assertIn('data-vatubo="1"', html_tb)
        self.assertNotIn('data-vatubo="0"', html_tb)
        self.assertIn('id="at-tubo-cod-badge"', html_tb)
        self.assertIn('id="sec-tubo-cod"', html_tb)
        self.assertIn(item_taller.nombre_item, html_tb)
        self.assertIn('id="modal-detalle-compromiso-sector"', html_tb)
        self.assertIn('id="form-editar-compromiso-sector"', html_tb)

        # Enviar atención previamente creada sin tubo a Tubo vía edición genera su código TUB-YYYYMMDD-XXXXXX con mismos dígitos de ATN
        resp_to_tubo = self.client.post(
            reverse('gestion_atenciones_editar', args=[at_creada.id]),
            {
                'descripcion': at_creada.descripcion,
                'item_id': str(item_taller.id),
                'responsable_id': str(self.u_op1.id),
                'estado': 'Pendiente',
                'va_a_tubo': '1',
                'fecha_compromiso': (hoy + datetime.timedelta(days=5)).isoformat(),
            },
        )
        self.assertEqual(resp_to_tubo.status_code, 302)
        at_creada.refresh_from_db()
        self.assertRegex(at_creada.codigo_tubo, r'^TUB-\d{6}$')
        self.assertEqual(at_creada.codigo_tubo, f"TUB-{at_creada.codigo_atencion.split('-', 1)[1]}")

        # Con filtro explícito periodo= (Todos), sí muestra el período futuro
        resp_tb_todos = self.client.get(reverse('gestion_tubo') + '?periodo=')
        self.assertContains(resp_tb_todos, at_futuro.get_codigo_tubo())

        # En Tubo tampoco se muestra el trimestre dentro de las filas de la tabla
        idx_tb_row = html_tb.index(at_tubo.get_codigo_tubo())
        tb_row_html = html_tb[idx_tb_row:html_tb.index('</tr>', idx_tb_row)]
        self.assertNotIn(per_actual.get_trimestre_label(), tb_row_html)

        # Edición exclusiva de Compromiso Sectorial (incluyendo sector_id, solicitante y origen)
        resp_sec_edit = self.client.post(
            reverse('gestion_tubo_sector_editar', args=[comp_sec.id]),
            {
                'sector_id': str(sec_nuevo.id),
                'solicitante': 'JJVV Las Compañías',
                'origen': 'EXT',
                'fecha_compromiso': (hoy + datetime.timedelta(days=8)).isoformat(),
                'responsable_id': str(self.u_op1.id),
                'estado': 'En proceso',
                'area_apoyo': 'Aseo y Ornato',
                'descripcion': 'Compromiso sectorial editado desde su formulario',
                'avance_observaciones': 'Coordinación en terreno realizada',
            },
            follow=True,
        )
        self.assertEqual(resp_sec_edit.status_code, 200)
        comp_sec.refresh_from_db()
        self.assertEqual(comp_sec.sector_id, sec_nuevo.id)
        self.assertEqual(comp_sec.solicitante, self.del1.nombre)
        self.assertEqual(comp_sec.origen, 'EXT')
        self.assertEqual(comp_sec.estado, 'En proceso')
        self.assertEqual(comp_sec.avance_observaciones, 'Coordinación en terreno realizada')

        # 4b. En Atenciones: #seccion-campos-tubo no mezcla hidden+grid, ?abrir_tubo=1 dispara change, y formularios unifican Delegación Municipal
        self.assertIn('id="seccion-campos-tubo" class="hidden pt-2.5 border-t border-slate-200"', html_at)
        self.assertNotIn('id="seccion-campos-tubo" class="hidden grid', html_at)
        self.assertIn("selTubo.dispatchEvent(new Event('change'))", html_at)
        self.assertIn('Delegación Municipal</label>', html_at)
        self.assertIn('data-lucide="building-2"', html_at)

        # 5. Evidencias compactas en tabla: sin archivo muestra "Sin evidencias", con archivo "Evidencia pendiente por validar"
        self.assertIn(f'id="evidencias-atencion-{at_creada.id}" class="hidden"', html_at)
        self.assertIn('Sin evidencias', html_at)
        self.assertIn(f'id="evidencias-tubo-atencion-{at_tubo.id}" class="hidden"', html_tb)
        self.assertIn('Sin evidencias', html_tb)

        ev_archivo = SimpleUploadedFile('prueba_evidencia.txt', b'evidencia subida', content_type='text/plain')
        self.client.post(
            reverse('gestion_atenciones_subir_evidencia', args=[at_tubo.id]),
            {'momento': 'antes', 'archivos': ev_archivo},
        )
        resp_at_evi = self.client.get(reverse('gestion_atenciones'))
        resp_tb_evi = self.client.get(reverse('gestion_tubo'))
        self.assertContains(resp_at_evi, 'Evidencia pendiente por validar')
        self.assertContains(resp_tb_evi, 'Evidencia pendiente por validar')

        # 6. Al modificar un período en Ítems y Períodos, los compromisos cuyas fechas caen dentro se reasignan automáticamente
        per_ext = Periodo.objects.create(
            fecha_inicio=hoy + datetime.timedelta(days=70),
            fecha_termino=hoy + datetime.timedelta(days=90),
            dias_computables=20,
            estado='Abierto',
        )
        per_ext_2 = Periodo.objects.create(
            fecha_inicio=hoy + datetime.timedelta(days=100),
            fecha_termino=hoy + datetime.timedelta(days=120),
            dias_computables=20,
            estado='Abierto',
        )
        fecha_borde = hoy + datetime.timedelta(days=95)  # brecha entre per_ext (..+90) y per_ext_2 (+100..)
        at_borde = AtencionCiudadana.objects.create(
            solicitante='Vecino Fecha Borde',
            delegacion=self.del1,
            item=item_taller,
            tipo_atencion=tipo,
            sub_atencion=sub,
            descripcion='Compromiso en brecha entre períodos',
            usuario_responsable=self.u_op1,
            estado='Registrada',
            va_a_tubo=True,
            fecha_compromiso=fecha_borde,
        )
        comp_borde = CompromisoAgenda.objects.create(
            delegacion=self.del1,
            responsable=self.f_op1,
            solicitante='Sector Brecha',
            origen='INT',
            fecha_comprometida=fecha_borde,
            estado='Pendiente',
            observacion='Compromiso sectorial en brecha',
        )
        self.assertIsNone(at_borde.periodo_id)
        self.assertIsNone(comp_borde.periodo_id)

        # Ampliar per_ext para cubrir fecha_borde (+95) -> debe asignarlos automáticamente a per_ext y mostrarlos en Tubo
        self.client.post(reverse('gestion_metas'), {
            'accion': 'editar_periodo',
            'periodo_id': str(per_ext.id),
            'fecha_inicio': per_ext.fecha_inicio.isoformat(),
            'fecha_termino': (hoy + datetime.timedelta(days=96)).isoformat(),
            'dias_computables': '26',
            'estado': 'Abierto',
        })
        at_borde.refresh_from_db()
        comp_borde.refresh_from_db()
        self.assertEqual(at_borde.periodo_id, per_ext.id)
        self.assertEqual(comp_borde.periodo_id, per_ext.id)
        resp_tb_ampliado = self.client.get(reverse('gestion_tubo') + f'?periodo={per_ext.id}')
        self.assertContains(resp_tb_ampliado, at_borde.get_codigo_tubo())
        self.assertContains(resp_tb_ampliado, comp_borde.get_codigo_tubo())

        # Reducir per_ext a +90 y ampliar per_ext_2 desde +92 -> deben moverse automáticamente a per_ext_2
        self.client.post(reverse('gestion_metas'), {
            'accion': 'editar_periodo',
            'periodo_id': str(per_ext.id),
            'fecha_inicio': per_ext.fecha_inicio.isoformat(),
            'fecha_termino': (hoy + datetime.timedelta(days=90)).isoformat(),
            'dias_computables': '20',
            'estado': 'Abierto',
        })
        self.client.post(reverse('gestion_metas'), {
            'accion': 'editar_periodo',
            'periodo_id': str(per_ext_2.id),
            'fecha_inicio': (hoy + datetime.timedelta(days=92)).isoformat(),
            'fecha_termino': per_ext_2.fecha_termino.isoformat(),
            'dias_computables': '28',
            'estado': 'Abierto',
        })
        at_borde.refresh_from_db()
        comp_borde.refresh_from_db()
        self.assertEqual(at_borde.periodo_id, per_ext_2.id)
        self.assertEqual(comp_borde.periodo_id, per_ext_2.id)
        resp_tb_movido = self.client.get(reverse('gestion_tubo') + f'?periodo={per_ext_2.id}')
        self.assertContains(resp_tb_movido, at_borde.get_codigo_tubo())
        self.assertContains(resp_tb_movido, comp_borde.get_codigo_tubo())

    def test_tablas_ancho_original_cabeceras_compactas_y_codigos_prefijo_0001(self):
        import re
        from django.contrib.auth.models import User
        from accounts.models import Delegacion, Sector, Rol, Funcionario
        from activities.models import Vecino
        from configuration.models import Periodo, TipoAtencion, SubAtencion, AreaApoyo

        self.client.force_login(self.u_admin)

        # 1. Ancho original de tarjetas/tablas (sin fit-content ni width:auto) y cabeceras compactas
        resp_orgs = self.client.get(reverse('gestion_organizaciones'))
        self.assertEqual(resp_orgs.status_code, 200)
        html_orgs = resp_orgs.content.decode('utf-8')
        self.assertIn('sgr-table-card', html_orgs)
        self.assertIn('.sgr-table-card {\n      width: 100%;\n    }', html_orgs)
        self.assertNotIn('width: fit-content;', html_orgs)
        self.assertNotIn('width: auto !important;', html_orgs)
        self.assertIn('Socios<br>Activos', html_orgs)
        self.assertIn('N° Registro<br>Pers. Jurídica', html_orgs)

        resp_atn = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(resp_atn.status_code, 200)
        html_atn = resp_atn.content.decode('utf-8')
        self.assertIn('Tipo /<br>Sub Atención', html_atn)
        self.assertIn('Fecha de<br>Recepción', html_atn)

        # 2. Generación automática PREF-0001 y presencia en columna inicial de tablas
        del_n = Delegacion.objects.create(nombre='Delegación Código Test', estado='Activa')
        sec_n = Sector.objects.create(nombre='Sector Código Test', delegacion=self.del1, estado='Activo')
        rol_n = Rol.objects.create(nombre_rol='Rol Código Test', estado='Activo')
        u_test = User.objects.create_user(username='fun_codigo_test', password='Password123!')
        fun_n = Funcionario.objects.create(
            user=u_test,
            identificador_institucional='FUN-TEST-1',
            delegacion=self.del1,
            estado='Activo',
        )
        vec_n = Vecino.objects.create(nombre='Vecino Código Test', rut='20.111.222-3', delegacion=self.del1, estado='Activo')
        per_n = Periodo.objects.create(
            fecha_inicio=datetime.date(2028, 1, 1),
            fecha_termino=datetime.date(2028, 1, 31),
            dias_computables=20,
            estado='Abierto',
        )
        ta_n = TipoAtencion.objects.create(nombre='Tipo Código Test', estado='Activo')
        sa_n = SubAtencion.objects.create(nombre='Sub Código Test', tipo_atencion=ta_n, estado='Activa')
        aa_n = AreaApoyo.objects.create(nombre='Area Código Test', tipo='Área Municipal', estado='Activo')

        pares = [
            (del_n.get_codigo(), r'^DEL\d{3}$', 'gestion_delegaciones', ''),
            (sec_n.get_codigo(), r'^SEC\d{3}$', 'gestion_sectores', ''),
            (rol_n.get_codigo(), r'^ROL\d{3}$', 'gestion_roles', ''),
            (fun_n.get_codigo(), r'^FUN\d{3}$', 'gestion_usuarios', ''),
            (vec_n.get_codigo(), r'^VEC\d{3}$', 'gestion_vecinos', ''),
            (per_n.get_codigo(), r'^PER\d{3}$', 'gestion_metas', '?tab=periodos'),
            (ta_n.get_codigo(), r'^TA\d{3}$', 'gestion_tipo_atencion', ''),
            (sa_n.get_codigo(), r'^SA\d{3}$', 'gestion_sub_atencion', ''),
            (aa_n.get_codigo(), r'^AA\d{3}$', 'gestion_areas_apoyo', ''),
        ]
        for cod, regex, url_name, qs in pares:
            self.assertRegex(cod, regex, f"Código inválido {cod} en {url_name}")
            resp = self.client.get(reverse(url_name) + qs)
            self.assertEqual(resp.status_code, 200)
            self.assertContains(resp, cod)
            self.assertContains(resp, '<th class="py-2.5')

        resp_ag = self.client.get(reverse('gestion_agenda'), follow=True)
        self.assertEqual(resp_ag.status_code, 200)
        from django.template.loader import render_to_string
        from agenda.models import CompromisoAgenda
        comp_ag = CompromisoAgenda.objects.create(
            delegacion=self.del1,
            responsable=self.f_admin,
            solicitante='Solicitante Test Agenda',
            origen='INT',
            fecha_comprometida=datetime.date(2028, 1, 15),
            estado='Pendiente',
        )
        html_ag = render_to_string('gestion/agenda.html', {'compromisos': [comp_ag]}, request=resp_ag.wsgi_request)
        self.assertIn('<th class="py-2.5 px-3 whitespace-nowrap">Código</th>', html_ag)
        self.assertIn(comp_ag.get_codigo_tubo(), html_ag)

    def test_funcionarios_id_rut_edicion_delegacion_sin_tratamiento_coordinador_y_modales_jjvv(self):
        from core.utils import formatear_rut

        # 1. Coordinador tiene los mismos permisos que Administrador y ve todo el sistema
        self.client.force_login(self.u_coord)
        urls_admin_coord = [
            'gestion_delegaciones', 'gestion_roles', 'gestion_usuarios',
            'gestion_metas', 'gestion_tipo_atencion', 'gestion_sub_atencion',
            'gestion_areas_apoyo', 'gestion_sectores',
            'gestion_vecinos', 'gestion_organizaciones', 'gestion_atenciones',
            'gestion_tubo', 'gestion_reportes',
        ]
        for uname in urls_admin_coord:
            resp = self.client.get(reverse(uname))
            self.assertEqual(resp.status_code, 200, f"Coordinador debe acceder a {uname}")
            self.assertTrue(resp.context['permisos']['es_admin'])
            self.assertTrue(resp.context['can_switch_delegacion'])

        # 2. Tabla Funcionarios: ID al inicio + columna RUT separada + sin Tratamiento AURA + sync delegación en editar
        rut_op = formatear_rut(16345123)
        self.f_op1.rut = rut_op
        self.f_op1.save(update_fields=['rut'])

        resp_usr = self.client.get(reverse('gestion_usuarios') + '?delegacion=0')
        html_usr = resp_usr.content.decode('utf-8')
        self.assertIn('<th class="py-2.5 px-3 whitespace-nowrap">ID</th>', html_usr)
        self.assertIn('<th class="py-2.5 px-3 whitespace-nowrap">RUT</th>', html_usr)
        idx_th_id = html_usr.index('>ID</th>')
        idx_th_nom = html_usr.index('>Nombre</th>')
        idx_th_rut = html_usr.index('>RUT</th>')
        self.assertLess(idx_th_id, idx_th_nom)
        self.assertLess(idx_th_nom, idx_th_rut)
        self.assertIn(self.f_op1.get_codigo(), html_usr)
        self.assertRegex(self.f_op1.get_codigo(), r'^OPE\d{3}$')
        self.assertRegex(self.f_coord.get_codigo(), r'^COO\d{3}$')
        self.assertRegex(self.f_admin.get_codigo(), r'^ADM\d{3}$')
        self.assertIn(rut_op, html_usr)
        self.assertNotIn('Tratamiento del saludo de AURA', html_usr)
        self.assertIn('Preferencia de trato', html_usr)
        self.assertNotIn('ID Institucional', html_usr)
        self.assertIn('_sgrSyncFromSelect = syncInputFromSelect', html_usr)
        self.assertIn("sel.dispatchEvent(new Event('change', { bubbles: true }))", html_usr)

        # Delegación activa en la barra superior no muestra el código
        self.assertNotIn(f'{self.del1.get_codigo()} · {self.del1.nombre}', html_usr)
        self.assertNotIn(f'{self.del1.get_codigo()} | {self.del1.nombre}', html_usr)

        # Reportes solo muestra una fecha (sin el segundo badge verde duplicado)
        resp_rep_una = self.client.get(reverse('gestion_reportes'))
        html_rep_una = resp_rep_una.content.decode('utf-8')
        self.assertNotIn('bg-emerald-50 px-2.5 py-0.5 rounded-xl border border-emerald-200/80', html_rep_una)

        # Códigos en rojo unificado en tablas de catálogos
        from configuration.models import TipoAtencion, SubAtencion, AreaApoyo
        ta_c = TipoAtencion.objects.create(nombre='Tipo Rojo Test', estado='Activo')
        SubAtencion.objects.create(nombre='Sub Rojo Test', tipo_atencion=ta_c, estado='Activa')
        AreaApoyo.objects.create(nombre='Area Rojo Test', tipo='Área Municipal', estado='Activo')
        for cat_url in ('gestion_delegaciones', 'gestion_roles', 'gestion_areas_apoyo', 'gestion_tipo_atencion', 'gestion_sub_atencion'):
            r_cat = self.client.get(reverse(cat_url))
            self.assertIn('font-mono font-extrabold text-[#C41230] whitespace-nowrap', r_cat.content.decode('utf-8'))

        # Crear funcionario sin identificador institucional ni tratamiento funciona y asigna código por rol (OPE###)
        rut_nuevo = '11.111.111-1'
        resp_crear = self.client.post(reverse('gestion_usuarios'), {
            'primer_nombre': 'Lucia',
            'apellido_paterno': 'Paredes',
            'rut': rut_nuevo,
            'correo': 'lucia.paredes@laserena.cl',
            'rol_id': str(self.rol_op.id),
            'delegacion_id': str(self.del2.id),
            'estado': 'Activo',
        }, follow=True)
        self.assertEqual(resp_crear.status_code, 200)
        self.assertContains(resp_crear, rut_nuevo)
        from accounts.models import Funcionario
        func_lucia = Funcionario.objects.get(rut=rut_nuevo)
        self.assertRegex(func_lucia.get_codigo(), r'^OPE\d{3}$')

        # 3. Todos los formularios modales usan max-w-5xl igual que Crear JJVV
        for uname in ('gestion_atenciones', 'gestion_tubo', 'gestion_vecinos', 'gestion_delegaciones', 'gestion_roles', 'gestion_sectores', 'gestion_metas', 'gestion_organizaciones'):
            r_mod = self.client.get(reverse(uname))
            self.assertEqual(r_mod.status_code, 200)
            self.assertIn('max-w-5xl', r_mod.content.decode('utf-8'), f"{uname} debe usar max-w-5xl")

    def test_atenciones_sin_unidad_auto_tubo_item_sectorial_y_felicitaciones_reclamos_reportes(self):
        from activities.models import AtencionCiudadana, FelicitacionReclamo
        from agenda.models import CompromisoAgenda
        from configuration.models import ItemMedicion, SubAtencion, TipoAtencion
        from configuration.planilla import build_planilla_funcionario, ensure_fixed_items

        ensure_fixed_items()
        it_taller = ItemMedicion.objects.get(codigo='IT004')
        it_tubo = ItemMedicion.objects.get(codigo='IT006')
        it_fel = ItemMedicion.objects.get(codigo='IT007')
        it_rec = ItemMedicion.objects.get(codigo='IT008')

        tipo = TipoAtencion.objects.create(nombre='Social FR Test', estado='Activo')
        sub = SubAtencion.objects.create(tipo_atencion=tipo, nombre='Visita FR Test', estado='Activa')

        self.client.force_login(self.u_coord)
        hoy = timezone.localdate()

        # 1. En Atenciones no aparece Cantidad / Porcentaje (%) en ítems ni aparecen Felicitaciones (IT007) / Reclamos (IT008)
        resp_at = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(resp_at.status_code, 200)
        html_at = resp_at.content.decode('utf-8')
        sel_at = html_at[html_at.index('id="item_id"'):html_at.index('</select>', html_at.index('id="item_id"'))]
        self.assertNotIn('· Cantidad', sel_at)
        self.assertNotIn('· Porcentaje (%)', sel_at)
        self.assertNotIn('IT007', sel_at)
        self.assertNotIn('IT008', sel_at)
        self.assertIn('onItemAtencionChange', html_at)
        # El enlace Felicitaciones y Reclamos aparece en el menú Gestión Territorial
        self.assertIn(reverse('gestion_felicitaciones_reclamos'), html_at)

        # 2. Al seleccionar Soluciones al ingreso al tubo (IT006), fuerza ingreso a Tubo aunque va_a_tubo='0'
        resp_it6_ok = self.client.post(reverse('gestion_atenciones'), {
            'solicitante': 'Vecino Tubo Auto',
            'tipo_atencion_id': str(tipo.id),
            'sub_atencion_id': str(sub.id),
            'item_id': str(it_tubo.id),
            'descripcion': 'Requerimiento solucionado por tubo automáticamente',
            'va_a_tubo': '0',
            'fecha_compromiso': (hoy + datetime.timedelta(days=5)).isoformat(),
        }, follow=True)
        self.assertEqual(resp_it6_ok.status_code, 200)
        at_auto = AtencionCiudadana.objects.filter(solicitante='Vecino Tubo Auto').first()
        self.assertIsNotNone(at_auto)
        self.assertTrue(at_auto.va_a_tubo)
        self.assertRegex(at_auto.codigo_tubo, r'^TUB-\d{6}$')

        # 3. Compromiso Sectorial tiene opción Ítem y se propaga a la tabla de Tubo y su Actividad
        resp_tb_get = self.client.get(reverse('gestion_tubo'))
        html_tb_get = resp_tb_get.content.decode('utf-8')
        self.assertIn('id="sec-edit-item"', html_tb_get)
        self.assertNotIn('· Cantidad', html_tb_get[html_tb_get.index('id="sec-edit-item"'):html_tb_get.index('</select>', html_tb_get.index('id="sec-edit-item"'))])

        resp_sec = self.client.post(reverse('gestion_tubo'), {
            'item_id': str(it_taller.id),
            'fecha_compromiso': (hoy + datetime.timedelta(days=7)).isoformat(),
            'responsable_id': str(self.f_op1.id),
            'origen': 'INT',
            'descripcion': 'Compromiso sectorial con ítem talleres',
        }, follow=True)
        self.assertEqual(resp_sec.status_code, 200)
        comp_sec = CompromisoAgenda.objects.filter(observacion='Compromiso sectorial con ítem talleres').first()
        self.assertIsNotNone(comp_sec)
        self.assertEqual(comp_sec.item_id, it_taller.id)
        self.assertEqual(comp_sec.actividad_origen.item_id, it_taller.id)
        self.assertContains(resp_sec, it_taller.nombre_item)

        # 4. Módulo Felicitaciones y Reclamos exclusivo (IT007 / IT008) y conectado a Reportes
        resp_fr_get = self.client.get(reverse('gestion_felicitaciones_reclamos'))
        self.assertEqual(resp_fr_get.status_code, 200)
        html_fr = resp_fr_get.content.decode('utf-8')
        sel_fr = html_fr[html_fr.index('id="fr-item-id"'):html_fr.index('</select>', html_fr.index('id="fr-item-id"'))]
        self.assertIn('IT007', sel_fr)
        self.assertIn('IT008', sel_fr)
        self.assertNotIn('IT004', sel_fr)

        # Sin respaldo formal debe rechazarse la felicitación (Regla 8)
        r_fel_sin_arch = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
            'item_id': str(it_fel.id),
            'funcionario_id': str(self.f_op1.id),
            'solicitante': 'Juan Pérez Vecino',
            'telefono_contacto': '+56 9 8888 7777',
            'origen': 'EXT',
            'fecha_evento': hoy.isoformat(),
            'descripcion': 'Felicitación sin respaldo debe rechazarse.',
        }, follow=True)
        self.assertContains(r_fel_sin_arch, 'obligatorio adjuntar respaldo formal')

        # Un funcionario Operador no puede registrar felicitaciones (solo Delegado / Admin / Coord)
        self.client.force_login(self.u_op1)
        from tempfile import TemporaryDirectory
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        with TemporaryDirectory() as tmp_media_fr:
            with override_settings(MEDIA_ROOT=tmp_media_fr):
                f_op_try = SimpleUploadedFile('carta_op.pdf', b'%PDF-1.4 op', content_type='application/pdf')
                r_fel_op = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
                    'item_id': str(it_fel.id),
                    'funcionario_id': str(self.f_op1.id),
                    'solicitante': 'Auto felicitación bloqueada',
                    'origen': 'EXT',
                    'fecha_evento': hoy.isoformat(),
                    'descripcion': 'No puede venir del funcionario.',
                    'archivo_respaldo': f_op_try,
                }, follow=True)
                self.assertContains(r_fel_op, 'Solo el Delegado Municipal')
                self.assertFalse(FelicitacionReclamo.objects.filter(solicitante='Auto felicitación bloqueada').exists())

                # Delegado sí registra felicitación con respaldo formal obligatorio
                self.client.force_login(self.u_del1)
                f_del_respaldo = SimpleUploadedFile('carta_formal.pdf', b'%PDF-1.4 formal', content_type='application/pdf')
                r_fel = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
                    'item_id': str(it_fel.id),
                    'funcionario_id': str(self.f_op1.id),
                    'solicitante': 'Juan Pérez Vecino',
                    'telefono_contacto': '+56 9 8888 7777',
                    'origen': 'EXT',
                    'fecha_evento': hoy.isoformat(),
                    'descripcion': 'Excelente atención y gestión en terreno.',
                    'archivo_respaldo': f_del_respaldo,
                }, follow=True)
                self.assertEqual(r_fel.status_code, 200)

        r_rec = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
            'item_id': str(it_rec.id),
            'funcionario_id': str(self.f_op1.id),
            'solicitante': 'Vecino Reclamo Formal',
            'origen': 'EXT',
            'fecha_evento': hoy.isoformat(),
            'descripcion': 'Demora en visita programada.',
        }, follow=True)
        self.assertEqual(r_rec.status_code, 200)

        reg_fel = FelicitacionReclamo.objects.filter(tipo='felicitacion', funcionario=self.f_op1).first()
        reg_rec = FelicitacionReclamo.objects.filter(tipo='reclamo', funcionario=self.f_op1).first()
        self.assertIsNotNone(reg_fel)
        self.assertIsNotNone(reg_rec)
        self.assertRegex(reg_fel.get_codigo(), r'^FEL-\d{6}$')
        self.assertRegex(reg_rec.get_codigo(), r'^REC-\d{6}$')

        # Verificar conexión directa en Reportes (planilla del funcionario op1)
        from configuration.models import ConfiguracionMeta
        ConfiguracionMeta.objects.update_or_create(
            periodo=self.periodo, item=it_fel, funcionario=self.f_op1,
            defaults={'valor_objetivo': 3, 'ponderacion': 10},
        )
        planilla = build_planilla_funcionario(self.f_op1, self.periodo)
        fila_fel = planilla['felicitaciones']
        fila_rec = planilla['reclamos']
        self.assertEqual(fila_fel['avance_valor'], 1)
        self.assertEqual(fila_fel['cumplimiento_ponderado'], 3.3)
        self.assertEqual(fila_rec['avance_valor'], 1)
        self.assertEqual(fila_rec['cumplimiento_ponderado'], -10.0)

        resp_rep = self.client.get(reverse('gestion_reportes') + f'?func_id={self.f_op1.id}&periodo_id={self.periodo.id}')
        self.assertEqual(resp_rep.status_code, 200)
        self.assertEqual(resp_rep.context['planilla_actual']['felicitaciones']['avance_valor'], 1)
        self.assertEqual(resp_rep.context['planilla_actual']['reclamos']['avance_valor'], 1)

    def test_ajuste_metas_sin_mensaje_dias_calculo_automatico_y_manual(self):
        from decimal import Decimal
        from agenda.models import AjusteDesempenio

        self.client.force_login(self.u_del1)
        resp_get = self.client.get(reverse('gestion_reportes'))
        self.assertEqual(resp_get.status_code, 200)
        self.assertNotContains(
            resp_get,
            'Los días libres, de vacaciones, días administrativos y licencias deben ser ingresados por el delegado',
        )
        self.assertContains(resp_get, 'id="ajuste-dias"')
        self.assertContains(resp_get, 'recalcularPorcentajeAjuste()')
        self.assertContains(resp_get, f'data-dias="{self.periodo.dias_computables}"')

        # 1) Ingresar días (ej. 5 días sobre período de 60 días -> 8.33%) sin enviar %: backend calcula automáticamente
        resp_auto = self.client.post(reverse('gestion_ajuste_desempenio'), {
            'funcionario_id': str(self.f_op1.id),
            'periodo_id': str(self.periodo.id),
            'concepto': 'Vacaciones',
            'dias': '5',
            'valor_porcentaje': '',
            'motivo': 'Vacaciones legales calculadas por días',
        }, follow=True)
        self.assertEqual(resp_auto.status_code, 200)
        aj_auto = AjusteDesempenio.objects.get(motivo='Vacaciones legales calculadas por días')
        self.assertEqual(aj_auto.dias, Decimal('5.0'))
        self.assertEqual(aj_auto.valor_porcentaje, Decimal('8.33'))
        self.assertContains(resp_auto, '5 d')

        # 2) Ingresar días de emergencia junto a un porcentaje modificado manualmente: respeta el % manual
        resp_manual = self.client.post(reverse('gestion_ajuste_desempenio'), {
            'periodo_id': str(self.periodo.id),
            'concepto': 'Emergencia',
            'dias': '4',
            'valor_porcentaje': '15',
            'aplicar_toda_delegacion': '1',
            'motivo': 'Emergencia comunal con ajuste manual',
        }, follow=True)
        self.assertEqual(resp_manual.status_code, 200)
        ajustes_em = AjusteDesempenio.objects.filter(motivo='Emergencia comunal con ajuste manual')
        self.assertTrue(ajustes_em.exists())
        for aj in ajustes_em:
            self.assertEqual(aj.dias, Decimal('4.0'))
            self.assertEqual(aj.valor_porcentaje, Decimal('15.00'))

    def test_formulario_completo_felicitaciones_reclamos_sugerencias_persona_externa_y_adjuntos(self):
        from tempfile import TemporaryDirectory
        from django.core.files.uploadedfile import SimpleUploadedFile
        from django.test import override_settings
        from activities.models import FelicitacionReclamo, FelicitacionReclamoAdjunto, Vecino
        from configuration.planilla import build_planilla_funcionario, ensure_fixed_items

        ensure_fixed_items()
        hoy = timezone.localdate()

        vec_del1 = Vecino.objects.create(
            nombre='María Torres Díaz',
            primer_nombre='María',
            apellido_paterno='Torres',
            apellido_materno='Díaz',
            rut='12.345.678-5',
            direccion='Av. Francisco de Aguirre 450',
            telefono='+56 9 8111 2222',
            delegacion=self.del1,
            estado='Activo',
        )
        vec_otra = Vecino.objects.create(
            nombre='Pedro Salas Vera',
            primer_nombre='Pedro',
            apellido_paterno='Salas',
            apellido_materno='Vera',
            rut='11.111.111-1',
            direccion='Las Compañías 890',
            telefono='+56 9 7222 3333',
            delegacion=self.del2,
            estado='Activo',
        )

        self.client.force_login(self.u_del1)
        resp_get = self.client.get(reverse('gestion_felicitaciones_reclamos'))
        self.assertEqual(resp_get.status_code, 200)
        self.assertNotContains(resp_get, 'Modo Persona Externa activo')
        self.assertNotContains(resp_get, '+10% c/u')
        self.assertNotContains(resp_get, '-30% c/u')
        self.assertNotContains(resp_get, 'Felicitación (+10%)')
        self.assertNotContains(resp_get, 'Reclamo (-30%)')
        self.assertNotContains(resp_get, 'conectadas con Reportes')
        self.assertNotContains(resp_get, 'Registro territorial conectado con la evaluación')
        self.assertNotContains(resp_get, 'Sin ítem de puntaje')
        self.assertNotContains(resp_get, 'mensajes al gestor no generan puntaje')
        html_get = resp_get.content.decode('utf-8')
        self.assertIn('id="fr-solicitante" name="solicitante" required readonly', html_get)
        self.assertIn('id="fr-rut" name="solicitante_rut" data-rut="true" readonly', html_get)
        for texto in [
            'btn-persona-externa-create',
            'Declaración de veracidad',
            'Solicitud de reserva de identidad',
            'Medio preferente de respuesta',
            'Dirigido a',
            'Lugar o sector donde ocurrió',
            'value="sugerencia"',
        ]:
            self.assertContains(resp_get, texto)

        # 1) Verificación opcional de RUT en otra delegación
        resp_rut_api = self.client.get(reverse('api_buscar_vecino_por_rut') + '?rut=11111111-1')
        self.assertEqual(resp_rut_api.status_code, 200)
        data_rut = resp_rut_api.json()
        self.assertTrue(data_rut['ok'])
        self.assertTrue(data_rut['found'])
        self.assertTrue(data_rut['en_otra_delegacion'])
        self.assertEqual(data_rut['vecino']['nombre'], 'Pedro Salas Vera')
        self.assertEqual(data_rut['vecino']['domicilio_calle'], 'Las Compañías')
        self.assertEqual(data_rut['vecino']['domicilio_numero'], '890')

        # 2) Registro llenado desde Vecino (autocompleta datos faltantes) + multi-adjunto + Cierre completo
        with TemporaryDirectory() as tmp_media:
            with override_settings(MEDIA_ROOT=tmp_media):
                f1 = SimpleUploadedFile('foto_hecho.jpg', b'fakeimg1', content_type='image/jpeg')
                f2 = SimpleUploadedFile('respaldo.pdf', b'%PDF-1.4 respaldo', content_type='application/pdf')
                resp_vec = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
                    'tipo': 'reclamo',
                    'funcionario_id': str(self.f_op1.id),
                    'vecino_id': str(vec_del1.id),
                    'es_persona_externa': '0',
                    'dirigido_a': 'Inspección Municipal',
                    'fecha_evento': hoy.isoformat(),
                    'lugar_incidencia': 'Sector Centro, Plaza de Armas',
                    'descripcion': 'Demora prolongada en retiro de escombros en la esquina.',
                    'medio_respuesta': 'postal',
                    'declaracion_veracidad': '1',
                    'firma': 'María Torres Díaz',
                    'lugar_presentacion': 'La Serena',
                    'fecha_presentacion': hoy.isoformat(),
                    'reserva_identidad': '1',
                    'adjuntos': [f1, f2],
                }, follow=True)
                self.assertEqual(resp_vec.status_code, 200)
                reg_vec = FelicitacionReclamo.objects.get(vecino=vec_del1)
                self.assertEqual(reg_vec.tipo, 'reclamo')
                self.assertEqual(reg_vec.solicitante, 'María Torres Díaz')
                self.assertEqual(reg_vec.solicitante_rut, '12.345.678-5')
                self.assertEqual(reg_vec.domicilio_calle, 'Av. Francisco de Aguirre')
                self.assertEqual(reg_vec.domicilio_numero, '450')
                self.assertEqual(reg_vec.dirigido_a, 'Inspección Municipal')
                self.assertEqual(reg_vec.lugar_incidencia, 'Sector Centro, Plaza de Armas')
                self.assertEqual(reg_vec.medio_respuesta, 'postal')
                self.assertTrue(reg_vec.declaracion_veracidad)
                self.assertEqual(reg_vec.firma, 'María Torres Díaz')
                self.assertTrue(reg_vec.reserva_identidad)
                self.assertTrue(bool(reg_vec.archivo_respaldo.name))
                self.assertEqual(FelicitacionReclamoAdjunto.objects.filter(registro=reg_vec).count(), 1)
                self.assertContains(resp_vec, 'Reserva de identidad')

        # 3) Persona externa + Sugerencia (sin funcionario obligatorio ni afectación de puntaje IT007/IT008)
        resp_sug = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
            'tipo': 'sugerencia',
            'es_persona_externa': '1',
            'solicitante': 'Visitante Externo Coquimbo',
            'solicitante_rut': vec_otra.rut,
            'domicilio_calle': 'Av. Costanera',
            'domicilio_numero': '120',
            'domicilio_comuna': 'Coquimbo',
            'telefono_contacto': '+56 9 9999 0000',
            'correo_electronico': 'externo@correo.cl',
            'dirigido_a': 'Alcalde',
            'fecha_evento': hoy.isoformat(),
            'lugar_incidencia': 'Av. del Mar',
            'descripcion': 'Sugiero instalar más señalética turística en la costanera.',
            'medio_respuesta': 'correo',
            'declaracion_veracidad': '1',
            'firma': 'Visitante Externo Coquimbo',
            'lugar_presentacion': 'Delegación Centro',
            'fecha_presentacion': hoy.isoformat(),
        }, follow=True)
        self.assertEqual(resp_sug.status_code, 200)
        reg_sug = FelicitacionReclamo.objects.get(tipo='sugerencia')
        self.assertRegex(reg_sug.get_codigo(), r'^SUG-\d{6}$')
        self.assertTrue(reg_sug.es_persona_externa)
        self.assertIsNone(reg_sug.vecino)
        self.assertIsNone(reg_sug.item)
        self.assertEqual(reg_sug.correo_electronico, 'externo@correo.cl')
        self.assertEqual(reg_sug.domicilio_comuna, 'Coquimbo')

        # Verificar en Reportes: 1 reclamo del op1 (-10%), 0 felicitaciones, sugerencia no altera puntaje
        planilla = build_planilla_funcionario(self.f_op1, self.periodo)
        self.assertEqual(planilla['reclamos']['avance_valor'], 1)
        self.assertEqual(planilla['reclamos']['cumplimiento_ponderado'], -10.0)
        self.assertEqual(planilla['felicitaciones']['avance_valor'], 0)

        # Verificar botón Editar en Planilla Individual y reflejo de ajustes en tabla y porcentajes de Reportes
        from agenda.models import AjusteDesempenio
        from configuration.models import ConfiguracionMeta
        from configuration.planilla import build_semaforo_equipo
        it_atn = ItemMedicion.objects.get(codigo='IT001')
        ConfiguracionMeta.objects.update_or_create(
            periodo=self.periodo, item=it_atn, funcionario=self.f_op1,
            defaults={'valor_objetivo': 10, 'ponderacion': 20},
        )
        AjusteDesempenio.objects.create(
            funcionario=self.f_op1,
            periodo=self.periodo,
            concepto='Vacaciones',
            dias=6,
            valor_porcentaje=10,
            motivo='Vacaciones reflejadas en planilla y semáforo',
            autorizador=self.f_del1,
        )
        self.client.force_login(self.u_coord)
        resp_rep = self.client.get(reverse('gestion_reportes') + f'?func_id={self.f_op1.id}&periodo_id={self.periodo.id}')
        self.assertEqual(resp_rep.status_code, 200)
        self.assertContains(resp_rep, 'editarMetasPlanillaIndividual(')
        self.assertContains(resp_rep, 'Editar metas')
        self.assertNotContains(resp_rep, 'Base 10 (-10%)')
        p_ctx = resp_rep.context['planilla_actual']
        self.assertTrue(p_ctx['tiene_ajuste'])
        self.assertEqual(p_ctx['filas_base'][0]['meta_display'], '9')
        self.assertTrue(p_ctx['subtotal']['meta_display'].isdigit())
        self.assertTrue(p_ctx['subtotal']['avance_display'].isdigit())
        sem_row = next(r for r in resp_rep.context['semaforo_equipo']['filas'] if r['funcionario_id'] == self.f_op1.id)
        esperado_base = float(self.periodo.meta_esperada_al_dia())
        self.assertEqual(sem_row['objetivo_hoy'], round(esperado_base * 0.90, 2))
        self.assertEqual(sem_row['umbral_60'], round(sem_row['objetivo_hoy'] * 0.60, 2))

        # Verificar tope máximo de 120% por ítem base: por más gestiones que se agreguen (>120%), no sube el puntaje
        from activities.models import Actividad
        ConfiguracionMeta.objects.update_or_create(
            periodo=self.periodo, item=it_atn, funcionario=self.f_op1,
            defaults={'valor_objetivo': 10, 'ponderacion': 25},
        )
        AjusteDesempenio.objects.filter(funcionario=self.f_op1, periodo=self.periodo).delete()
        for idx in range(15):
            Actividad.objects.create(
                fecha_actividad=hoy,
                descripcion_solicitud=f'Atención tope {idx}',
                accion_ejecutada='Atendida',
                contacto_nombre='Vecino Contacto',
                contacto_telefono='+56 9 1234 5678',
                funcionario=self.f_op1,
                item=it_atn,
                periodo=self.periodo,
            )
        plan_tope = build_planilla_funcionario(self.f_op1, self.periodo)
        fila_atn = next(r for r in plan_tope['filas_base'] if r['codigo'] == 'IT001')
        self.assertEqual(fila_atn['avance_valor'], 15)
        self.assertEqual(fila_atn['pct_cumplimiento'], 120.0)
        self.assertEqual(fila_atn['pct_display'], '120%')
        self.assertEqual(fila_atn['cumplimiento_ponderado'], 30.0)  # 25% * 120% tope = 30.0% máximo

        # En la zona de Felicitaciones y Reclamos NO hay límite de 120%:
        # 2 reclamos -> 200% (-20.0%) y el total final puede superar 120% con felicitaciones (hasta 130%)
        it_rec = ItemMedicion.objects.get(codigo='IT008')
        FelicitacionReclamo.objects.create(
            tipo='reclamo',
            item=it_rec,
            delegacion=self.del1,
            funcionario=self.f_op1,
            solicitante='Segundo Reclamo',
            fecha_evento=hoy,
            descripcion='Segundo reclamo del período',
        )
        plan_sin_tope_inf = build_planilla_funcionario(self.f_op1, self.periodo)
        self.assertEqual(plan_sin_tope_inf['reclamos']['avance_valor'], 2)
        self.assertEqual(plan_sin_tope_inf['reclamos']['pct_cumplimiento'], 200.0)
        self.assertEqual(plan_sin_tope_inf['reclamos']['cumplimiento_ponderado'], -20.0)

        # 4) Si se selecciona JJVV u Organización en Felicitaciones/Reclamos/Sugerencias, verifica pertenencia a directiva
        from activities.models import OrganizacionComunitaria
        org_fr = OrganizacionComunitaria.objects.create(
            nombre='JJVV Prueba Directiva FR',
            tipo_organizacion='JJVV',
            delegacion=self.del1,
            estado='Activa',
            presidente_nombre='María Torres Díaz',
            presidente_rut='12.345.678-5',
        )
        vec_no_dir = Vecino.objects.create(
            nombre='Carlos No Directivo',
            rut='15.666.777-2',
            delegacion=self.del1,
            estado='Activo',
        )
        antes_fr = FelicitacionReclamo.objects.count()
        resp_no_dir = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
            'tipo': 'sugerencia',
            'vecino_id': str(vec_no_dir.id),
            'organizacion_id': str(org_fr.id),
            'es_persona_externa': '0',
            'fecha_evento': hoy.isoformat(),
            'descripcion': 'Intento con vecino ajeno a directiva',
        }, follow=True)
        self.assertEqual(FelicitacionReclamo.objects.count(), antes_fr)
        self.assertContains(resp_no_dir, 'no pertenece a la junta de vecinos u organización')

        resp_si_dir = self.client.post(reverse('gestion_felicitaciones_reclamos'), {
            'tipo': 'sugerencia',
            'vecino_id': str(vec_del1.id),
            'organizacion_id': str(org_fr.id),
            'es_persona_externa': '0',
            'fecha_evento': hoy.isoformat(),
            'descripcion': 'Sugerencia válida presentada por presidenta de la JJVV',
        }, follow=True)
        self.assertEqual(resp_si_dir.status_code, 200)
        self.assertEqual(FelicitacionReclamo.objects.count(), antes_fr + 1)
        reg_org_ok = FelicitacionReclamo.objects.get(organizacion=org_fr)
        self.assertEqual(reg_org_ok.vecino_id, vec_del1.id)

    def test_dashboard_por_perfiles_y_tarjeta_felicitaciones(self):
        from activities.models import FelicitacionReclamo
        from configuration.models import ItemMedicion
        hoy = timezone.localdate()
        it_rec, _ = ItemMedicion.objects.get_or_create(
            codigo='IT008', defaults={'nombre_item': 'Reclamos', 'estado': 'Activo'}
        )
        FelicitacionReclamo.objects.create(
            tipo='reclamo',
            item=it_rec,
            delegacion=self.del1,
            funcionario=self.f_op1,
            solicitante='Vecino Prueba Dashboard',
            fecha_evento=hoy,
            descripcion='Reclamo de prueba para conteo en dashboard',
        )

        # 1. Administrador: ve tarjeta Felicitaciones y Reclamos, Vista Administrador y delegación sin código prefijo
        self.client.force_login(self.u_admin)
        r_adm = self.client.get(reverse('gestion_inicio'))
        self.assertEqual(r_adm.status_code, 200)
        self.assertContains(r_adm, 'Felicitaciones, Reclamos y Sugerencias')
        self.assertContains(r_adm, reverse('gestion_felicitaciones_reclamos'))
        self.assertEqual(r_adm.context['total_felicitaciones_reclamos_del'], 1)
        self.assertContains(r_adm, 'Vista Administrador')
        self.assertContains(r_adm, 'Nueva Atención')
        self.assertNotContains(r_adm, f'{self.del1.get_codigo()} · {self.del1.nombre}')
        html_adm = r_adm.content.decode('utf-8')
        idx_fr = html_adm.index('>Felicitaciones, Reclamos y Sugerencias</h4>')
        self.assertIn('bg-slate-100', html_adm[max(0, idx_fr - 350):idx_fr])

        # 2. Coordinador: ve Vista Coordinador (no Vista Administrador) y acceso completo
        self.client.force_login(self.u_coord)
        r_crd = self.client.get(reverse('gestion_inicio'))
        self.assertContains(r_crd, 'Vista Coordinador')
        self.assertNotContains(r_crd, 'Vista Administrador')
        self.assertContains(r_crd, 'CRUD Ítems y Períodos')
        self.assertContains(r_crd, 'Felicitaciones, Reclamos y Sugerencias')

        # 3. Delegado Municipal: ve Vista Delegado Municipal, Resumen Territorial y conteo de su delegación (sin Delegaciones/Metas)
        self.client.force_login(self.u_del1)
        r_del = self.client.get(reverse('gestion_inicio'))
        self.assertContains(r_del, 'Vista Delegado Municipal')
        self.assertContains(r_del, 'Resumen Territorial')
        self.assertContains(r_del, 'CRUD Funcionarios')
        self.assertEqual(r_del.context['total_funcionarios_modulo'], r_del.context['total_funcionarios_del'])
        self.assertNotContains(r_del, 'CRUD Delegaciones')
        self.assertNotContains(r_del, 'CRUD Ítems y Períodos')
        self.assertContains(r_del, 'Felicitaciones, Reclamos y Sugerencias')

        # 4. Operador / Funcionario: ve Mi Cumplimiento + Tubo de Compromiso arriba y Felicitaciones y Reclamos abajo
        self.client.force_login(self.u_op1)
        r_op = self.client.get(reverse('gestion_inicio'))
        self.assertContains(r_op, 'Mi Cumplimiento')
        self.assertContains(r_op, 'Tubo de Compromiso')
        self.assertContains(r_op, 'Felicitaciones, Reclamos y Sugerencias')
        self.assertNotContains(r_op, 'Vista Administrador')
        self.assertNotContains(r_op, 'CRUD Funcionarios')

        # 5. Consultor: no ve botón Nueva Atención
        self.client.force_login(self.u_cons1)
        r_cons = self.client.get(reverse('gestion_inicio'))
        self.assertNotContains(r_cons, 'Nueva Atención')

    def test_reportes_tarjetas_general_por_funcionario_y_personal_otros_roles(self):
        from activities.models import Actividad, AtencionCiudadana, ValidacionEvidencia, Vecino
        from configuration.models import ConfiguracionMeta, ItemMedicion, TipoAtencion, SubAtencion

        hoy = timezone.localdate()
        it_atn, _ = ItemMedicion.objects.get_or_create(
            codigo='IT001', defaults={'nombre_item': 'Atención de usuario teléfono y presencial', 'estado': 'Activo'}
        )
        ConfiguracionMeta.objects.update_or_create(
            periodo=self.periodo, item=it_atn, funcionario=self.f_op1,
            defaults={'valor_objetivo': 2, 'ponderacion': 15},
        )
        for i in range(2):
            act = Actividad.objects.create(
                fecha_actividad=hoy,
                descripcion_solicitud=f'Gestión op1 {i}',
                accion_ejecutada='Resuelta',
                contacto_nombre='Vecino Uno',
                contacto_telefono='+56 9 1234 5678',
                funcionario=self.f_op1,
                item=it_atn,
                periodo=self.periodo,
            )
            ValidacionEvidencia.objects.create(actividad=act, verificador=self.f_del1, resultado='Aprobado')

        act_del = Actividad.objects.create(
            fecha_actividad=hoy,
            descripcion_solicitud='Gestión otro funcionario',
            accion_ejecutada='Atendida',
            contacto_nombre='Vecino Dos',
            contacto_telefono='+56 9 8765 4321',
            funcionario=self.f_del1,
            item=it_atn,
            periodo=self.periodo,
        )
        ValidacionEvidencia.objects.create(actividad=act_del, verificador=self.f_admin, resultado='Rechazado')

        tipo = TipoAtencion.objects.create(nombre='Social Tarjetas', estado='Activo')
        sub = SubAtencion.objects.create(tipo_atencion=tipo, nombre='Ayuda Tarjetas', estado='Activo')
        vec = Vecino.objects.create(nombre='Vecino Tarjetas', rut='19.222.333-4', delegacion=self.del1, estado='Activo')
        AtencionCiudadana.objects.create(
            vecino=vec, solicitante='Vecino Tarjetas', tipo_atencion=tipo, sub_atencion=sub,
            delegacion=self.del1, usuario_responsable=self.u_op1, creado_por=self.u_op1,
            descripcion='Atención propia op1', estado='Resuelta', item=it_atn, periodo=self.periodo,
        )
        AtencionCiudadana.objects.create(
            vecino=vec, solicitante='Vecino Tarjetas', tipo_atencion=tipo, sub_atencion=sub,
            delegacion=self.del1, usuario_responsable=self.u_del1, creado_por=self.u_del1,
            descripcion='Atención del delegado', estado='Pendiente', item=it_atn, periodo=self.periodo,
        )

        # Admin / Coordinador / Delegado: Vista General por defecto (por funcionario)
        self.client.force_login(self.u_del1)
        r_gen = self.client.get(reverse('gestion_reportes') + f'?periodo_id={self.periodo.id}')
        self.assertEqual(r_gen.status_code, 200)
        self.assertContains(r_gen, 'name="resumen_func"')
        self.assertContains(r_gen, 'Vista General')
        self.assertEqual(r_gen.context['total_val'], 3)
        self.assertEqual(r_gen.context['total_atenciones'], 2)
        self.assertEqual(
            r_gen.context['verdes'] + r_gen.context['ambares'] + r_gen.context['rojos'],
            len(r_gen.context['semaforo_equipo']['filas']),
        )

        # Admin / Coordinador / Delegado filtrando tarjetas por funcionario (op1)
        r_func = self.client.get(
            reverse('gestion_reportes') + f'?periodo_id={self.periodo.id}&resumen_func={self.f_op1.id}'
        )
        self.assertEqual(r_func.status_code, 200)
        self.assertNotContains(r_func, 'Por funcionario:')
        self.assertContains(r_func, self.f_op1.get_nombre_corto())
        self.assertEqual(r_func.context['verdes'] + r_func.context['ambares'] + r_func.context['rojos'], 6)
        self.assertGreaterEqual(r_func.context['verdes'], 1)
        self.assertEqual(r_func.context['total_val'], 2)
        self.assertEqual(r_func.context['total_atenciones'], 1)

        # Operador / otros roles: siempre personal y por ítem de atención (sin selector general)
        self.client.force_login(self.u_op1)
        r_op = self.client.get(reverse('gestion_reportes') + f'?periodo_id={self.periodo.id}&resumen_func={self.f_del1.id}')
        self.assertEqual(r_op.status_code, 200)
        self.assertNotContains(r_op, 'name="resumen_func"')
        self.assertContains(r_op, 'Estado personal por ítem de atención')
        self.assertContains(r_op, 'evidencias personales auditadas')
        self.assertContains(r_op, 'requerimientos personales')
        self.assertEqual(r_op.context['verdes'] + r_op.context['ambares'] + r_op.context['rojos'], 6)
        self.assertGreaterEqual(r_op.context['verdes'], 1)
        self.assertEqual(r_op.context['total_val'], 2)
        self.assertEqual(r_op.context['total_atenciones'], 1)

        # Consultor: también personal y por ítem de atención (tiene 0 propios)
        self.client.force_login(self.u_cons1)
        r_cons_rep = self.client.get(reverse('gestion_reportes') + f'?periodo_id={self.periodo.id}')
        self.assertEqual(r_cons_rep.status_code, 200)
        self.assertNotContains(r_cons_rep, 'name="resumen_func"')
        self.assertEqual(r_cons_rep.context['verdes'] + r_cons_rep.context['ambares'] + r_cons_rep.context['rojos'], 6)
        self.assertEqual(r_cons_rep.context['total_val'], 0)
        self.assertEqual(r_cons_rep.context['total_atenciones'], 0)

    def test_atenciones_canvas_y_colaboradores_exclusivo_jefaturas(self):
        from activities.models import AtencionCiudadana, Vecino
        from configuration.models import ItemMedicion, TipoAtencion, SubAtencion

        it_atn, _ = ItemMedicion.objects.get_or_create(
            codigo='IT001', defaults={'nombre_item': 'Atención de usuario teléfono y presencial', 'estado': 'Activo'}
        )
        tipo = TipoAtencion.objects.create(nombre='Social Canvas', estado='Activo')
        sub = SubAtencion.objects.create(tipo_atencion=tipo, nombre='Ayuda Canvas', estado='Activo')
        vec = Vecino.objects.create(nombre='Vecino Canvas', rut='14.333.444-5', delegacion=self.del1, estado='Activo')

        at1 = AtencionCiudadana.objects.create(
            vecino=vec, solicitante='Vecino Canvas', tipo_atencion=tipo, sub_atencion=sub,
            delegacion=self.del1, usuario_responsable=self.u_op1, creado_por=self.u_op1,
            descripcion='Caso canvas en atención', estado='Registrada', item=it_atn, periodo=self.periodo,
        )
        AtencionCiudadana.objects.create(
            vecino=vec, solicitante='Vecino Canvas', tipo_atencion=tipo, sub_atencion=sub,
            delegacion=self.del1, usuario_responsable=self.u_del1, creado_por=self.u_del1,
            descripcion='Caso canvas resuelto', estado='Resuelta', item=it_atn, periodo=self.periodo,
        )

        # 1. Operador: puede cambiar entre Tabla y Canvas, pero NO ve Resumen por Colaborador en Atenciones ni en Tubo
        self.client.force_login(self.u_op1)
        r_at_op_canvas = self.client.get(reverse('gestion_atenciones') + f'?vista=canvas&periodo={self.periodo.id}')
        self.assertEqual(r_at_op_canvas.status_code, 200)
        self.assertEqual(r_at_op_canvas.context['vista'], 'canvas')
        self.assertContains(r_at_op_canvas, '(Vista Canvas)')
        self.assertContains(r_at_op_canvas, '1. INGRESADOS')
        self.assertNotContains(r_at_op_canvas, 'VENCIDAS')
        self.assertContains(r_at_op_canvas, '4. REALIZADOS')
        self.assertContains(r_at_op_canvas, at1.codigo_atencion)
        self.assertNotContains(r_at_op_canvas, 'Resumen por Colaborador')

        # Operador intentando forzar tab=colaboradores o export_colaboradores -> restringido
        r_op_forzado = self.client.get(reverse('gestion_atenciones') + '?tab=colaboradores')
        self.assertEqual(r_op_forzado.context['tab'], 'requerimientos')
        self.assertFalse(r_op_forzado.context['puede_ver_colaboradores'])
        r_op_xls = self.client.get(reverse('gestion_atenciones') + '?tab=colaboradores&export=excel_colaboradores')
        self.assertRedirects(r_op_xls, reverse('gestion_atenciones'))

        # Consultor también bloqueado en Resumen por Colaborador
        self.client.force_login(self.u_cons1)
        r_cons_at = self.client.get(reverse('gestion_atenciones') + '?tab=colaboradores')
        self.assertEqual(r_cons_at.context['tab'], 'requerimientos')
        self.assertNotContains(r_cons_at, 'Resumen por Colaborador')

        # 2. Delegado: sí ve Resumen por Colaborador en Atenciones y puede mover tarjeta en Canvas vía AJAX
        self.client.force_login(self.u_del1)
        r_del_col = self.client.get(reverse('gestion_atenciones') + f'?tab=colaboradores&periodo={self.periodo.id}')
        self.assertEqual(r_del_col.status_code, 200)
        self.assertEqual(r_del_col.context['tab'], 'colaboradores')
        self.assertTrue(r_del_col.context['puede_ver_colaboradores'])
        self.assertContains(r_del_col, 'Resumen por Colaborador')
        self.assertContains(r_del_col, 'Ver Atenciones')
        col_uids = {c['user_id'] for c in r_del_col.context['resumen_colaboradores']}
        self.assertIn(self.u_op1.id, col_uids)
        self.assertNotIn(self.u_op2.id, col_uids)

        r_del_xls = self.client.get(
            reverse('gestion_atenciones') + f'?tab=colaboradores&periodo={self.periodo.id}&export=excel_colaboradores'
        )
        self.assertEqual(r_del_xls.status_code, 200)
        self.assertIn('Atenciones_Colaboradores_', r_del_xls['Content-Disposition'])

        # Movimiento AJAX de estado en Canvas (Registrada -> Pendiente)
        r_move = self.client.post(
            reverse('gestion_atenciones_estado', args=[at1.id]),
            {'nuevo_estado': 'Pendiente'},
            HTTP_X_REQUESTED_WITH='XMLHttpRequest',
        )
        self.assertEqual(r_move.status_code, 200)
        self.assertTrue(r_move.json()['ok'])
        at1.refresh_from_db()
        self.assertEqual(at1.estado, 'Pendiente')

    def test_importacion_masiva_excel_modulos_principales_y_permisos(self):
        import io
        import openpyxl
        from django.core.files.uploadedfile import SimpleUploadedFile
        from activities.models import AtencionCiudadana, OrganizacionComunitaria, Vecino
        from agenda.models import CompromisoAgenda
        from cartas.models import Carta
        from configuration.models import SubAtencion, TipoAtencion
        from configuration.planilla import ensure_fixed_items

        ensure_fixed_items()
        tipo = TipoAtencion.objects.create(nombre='Social Imp', estado='Activo')
        SubAtencion.objects.create(nombre='Ayuda social Imp', tipo_atencion=tipo, estado='Activa')

        def _make_xlsx(headers, rows):
            wb = openpyxl.Workbook()
            ws = wb.active
            ws.append(headers)
            for row in rows:
                ws.append(row)
            buf = io.BytesIO()
            wb.save(buf)
            wb.close()
            buf.seek(0)
            return SimpleUploadedFile(
                'carga.xlsx',
                buf.read(),
                content_type='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
            )

        # 1. Consultor y Operador NO ven Importar Excel ni pueden importar (solo Delegado, Coordinador y Administrador)
        for user_sin_permiso in (self.u_cons1, self.u_op1):
            self.client.force_login(user_sin_permiso)
            for uname in ('gestion_atenciones', 'gestion_tubo', 'cartas_listado', 'gestion_organizaciones', 'gestion_vecinos'):
                r_no = self.client.get(reverse(uname))
                self.assertEqual(r_no.status_code, 200)
                self.assertNotContains(r_no, 'Importar Excel')

            r_no_imp = self.client.post(
                reverse('gestion_importar_excel', args=['vecinos']),
                {'archivo_excel': _make_xlsx(['RUT', 'Nombre Completo', 'Dirección'], [['12.345.678-5', 'Test', 'Calle 1']])},
            )
            self.assertRedirects(r_no_imp, reverse('gestion_vecinos'))
            self.assertFalse(Vecino.objects.filter(nombre='Test').exists())

        # 2. Delegado Municipal (y Coordinador/Admin): ve botón, descarga plantillas e importa en los 5 módulos
        self.client.force_login(self.u_coord)
        self.assertContains(self.client.get(reverse('gestion_vecinos')), 'Importar Excel')

        self.client.force_login(self.u_del1)
        for mod, uname in (
            ('atenciones', 'gestion_atenciones'),
            ('tubo', 'gestion_tubo'),
            ('cartas', 'cartas_listado'),
            ('organizaciones', 'gestion_organizaciones'),
            ('vecinos', 'gestion_vecinos'),
        ):
            r_page = self.client.get(reverse(uname))
            self.assertContains(r_page, 'Importar Excel')
            r_tpl = self.client.get(reverse('gestion_importar_plantilla_excel', args=[mod]))
            self.assertEqual(r_tpl.status_code, 200)
            self.assertIn('spreadsheetml', r_tpl['Content-Type'])

        # Importar Vecinos (1 válido + 1 RUT inválido rechazado)
        r_vec = self.client.post(
            reverse('gestion_importar_excel', args=['vecinos']),
            {
                'archivo_excel': _make_xlsx(
                    ['RUT', 'Nombre Completo', 'Dirección', 'Teléfono', 'Correo'],
                    [
                        ['12.345.678-5', 'Vecino Excel Uno', 'Av. Balmaceda 900', '+56987654321', 'vec.excel1@vecino.cl'],
                        ['11.111.111-2', 'RUT Malo', 'Calle Falsa 123', '', ''],
                    ],
                )
            },
        )
        self.assertRedirects(r_vec, reverse('gestion_vecinos'))
        self.assertTrue(Vecino.objects.filter(nombre='Vecino Excel Uno', delegacion=self.del1).exists())
        self.assertFalse(Vecino.objects.filter(nombre='RUT Malo').exists())

        # Importar Organizaciones
        r_org = self.client.post(
            reverse('gestion_importar_excel', args=['organizaciones']),
            {
                'archivo_excel': _make_xlsx(
                    ['Nombre', 'Tipo', 'Domicilio Legal', 'Socios Activos'],
                    [['JJVV Importada Excel', 'Junta de Vecinos', 'Calle Prat 100', 35]],
                )
            },
        )
        self.assertRedirects(r_org, reverse('gestion_organizaciones'))
        self.assertTrue(OrganizacionComunitaria.objects.filter(nombre='JJVV Importada Excel', delegacion=self.del1).exists())

        # Importar Atenciones
        r_atn = self.client.post(
            reverse('gestion_importar_excel', args=['atenciones']),
            {
                'archivo_excel': _make_xlsx(
                    ['Solicitante', 'RUT', 'Ítem', 'Descripción', 'Estado'],
                    [['Vecino Excel Uno', '12.345.678-5', 'IT001', 'Atención importada Excel', 'Pendiente']],
                )
            },
        )
        self.assertRedirects(r_atn, reverse('gestion_atenciones'))
        self.assertTrue(AtencionCiudadana.objects.filter(descripcion='Atención importada Excel', delegacion=self.del1, va_a_tubo=False).exists())

        # Importar Tubo (1 Atención al Tubo + 1 Compromiso Sectorial solo delegación)
        f_fut = (timezone.localdate() + datetime.timedelta(days=10)).isoformat()
        r_tub = self.client.post(
            reverse('gestion_importar_excel', args=['tubo']),
            {
                'archivo_excel': _make_xlsx(
                    ['Tipo Registro', 'Solicitante', 'Ítem', 'Descripción', 'Fecha Compromiso', 'Área Apoyo'],
                    [
                        ['Atención al Tubo', 'Vecino Excel Uno', 'IT006', 'Luminaria importada al Tubo', f_fut, 'Obras'],
                        ['Compromiso Sectorial', 'JJVV Ignorada', 'IT005', 'Compromiso sectorial importado', f_fut, 'Aseo'],
                    ],
                )
            },
        )
        self.assertRedirects(r_tub, reverse('gestion_tubo'))
        self.assertTrue(AtencionCiudadana.objects.filter(descripcion='Luminaria importada al Tubo', va_a_tubo=True, delegacion=self.del1).exists())
        comp_imp = CompromisoAgenda.objects.filter(observacion='Compromiso sectorial importado', delegacion=self.del1).first()
        self.assertIsNotNone(comp_imp)
        self.assertIsNone(comp_imp.organizacion)
        self.assertEqual(comp_imp.solicitante, self.del1.nombre)

        # Importar Cartas
        r_car = self.client.post(
            reverse('gestion_importar_excel', args=['cartas']),
            {
                'archivo_excel': _make_xlsx(
                    ['Fecha', 'N° Carta', 'Para', 'Remite', 'Actividad o Tema', 'Estado'],
                    [[timezone.localdate().isoformat(), 'IMP-2026-01', 'Alcaldesa', 'JJVV Centro', 'Tema importado Excel', 'EN PROCESO']],
                )
            },
        )
        self.assertRedirects(r_car, reverse('cartas_listado'))
        self.assertTrue(Carta.objects.filter(numero='IMP-2026-01', delegacion=self.del1).exists())


class AuditoriaRechazoPorVencerYFiltroEvidenciaTests(TestCase):
    def setUp(self):
        from accounts.models import Delegacion, Funcionario, FuncionarioRol, Rol
        from configuration.models import ItemMedicion, Periodo, SubAtencion, TipoAtencion

        self.del1 = Delegacion.objects.create(nombre='Delegación Centro Audit', codigo='DEL801', estado='Activa')
        self.rol_coord, _ = Rol.objects.get_or_create(nombre_rol='Coordinador', defaults={'estado': 'Activo'})
        self.coord_user = User.objects.create_user(
            username='coord_aud', first_name='Laura', last_name='Rojas', password='Password123!'
        )
        self.f_coord = Funcionario.objects.create(
            user=self.coord_user,
            identificador_institucional='COO-AUD-1',
            delegacion=self.del1,
            estado='Activo',
            telefono='+56 9 7777 8888',
        )
        FuncionarioRol.objects.create(funcionario=self.f_coord, rol=self.rol_coord)

        hoy = timezone.localdate()
        self.periodo = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=75),
            fecha_termino=hoy + datetime.timedelta(days=10),
            dias_computables=85,
            estado='Abierto',
        )
        self.tipo = TipoAtencion.objects.create(nombre='Infraestructura Audit', estado='Activo')
        self.sub = SubAtencion.objects.create(nombre='Luminaria Audit', tipo_atencion=self.tipo, estado='Activo')
        self.item, _ = ItemMedicion.objects.get_or_create(
            codigo='IT006',
            defaults={'nombre_item': 'Soluciones al ingreso al tubo', 'estado': 'Activo'},
        )
        self.client.force_login(self.coord_user)

    def test_rechazo_requiere_razon_y_registra_auditoria_y_filtros_evidencia(self):
        from io import BytesIO
        from PIL import Image
        from django.core.files.uploadedfile import SimpleUploadedFile
        from activities.models import AtencionCiudadana, AuditoriaValidacionEvidencia, Evidencia, ValidacionEvidencia

        hoy = timezone.localdate()
        at_rej = AtencionCiudadana.objects.create(
            solicitante='Camila Rechazo',
            telefono_contacto='+56 9 1111 2222',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Requerimiento con evidencia rechazada',
            usuario_responsable=self.coord_user,
            creado_por=self.coord_user,
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=2),
            estado='Pendiente',
        )
        at_sin = AtencionCiudadana.objects.create(
            solicitante='Pedro Sin Evidencia',
            telefono_contacto='+56 9 3333 4444',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Requerimiento sin fotos',
            usuario_responsable=self.coord_user,
            creado_por=self.coord_user,
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=8),
            estado='Pendiente',
        )

        buf = BytesIO()
        Image.new('RGB', (16, 16), color='blue').save(buf, format='PNG')
        self.client.post(
            reverse('gestion_atenciones_subir_evidencia', args=[at_rej.id]),
            {'momento': 'antes', 'imagenes': [SimpleUploadedFile('a.png', buf.getvalue(), content_type='image/png')]},
        )
        buf.seek(0)
        self.client.post(
            reverse('gestion_atenciones_subir_evidencia', args=[at_rej.id]),
            {'momento': 'despues', 'imagenes': [SimpleUploadedFile('d.png', buf.getvalue(), content_type='image/png')]},
        )

        # Rechazar SIN razón debe bloquear y no guardar auditoría
        self.client.post(
            reverse('gestion_atenciones_validar_evidencia', args=[at_rej.id]),
            {'resultado_evidencia': 'Rechazado', 'observaciones': ''},
        )
        self.assertFalse(ValidacionEvidencia.objects.filter(actividad=at_rej.actividad).exists())

        # Rechazar CON razón registra ValidacionEvidencia + AuditoriaValidacionEvidencia
        razon_txt = 'La foto del después está desenfocada y falta vista general.'
        self.client.post(
            reverse('gestion_atenciones_validar_evidencia', args=[at_rej.id]),
            {'resultado_evidencia': 'Rechazado', 'observaciones': razon_txt},
        )
        aud = AuditoriaValidacionEvidencia.objects.filter(actividad=at_rej.actividad, resultado='Rechazado').first()
        self.assertIsNotNone(aud)
        self.assertEqual(aud.razon, razon_txt)

        # Verificar filtros por estado de evidencia en Atenciones y en Tubo
        r_at_rej = self.client.get(reverse('gestion_atenciones') + '?evidencia=rechazado')
        ids_at_rej = [a.id for a in r_at_rej.context['atenciones']]
        self.assertEqual(ids_at_rej, [at_rej.id])
        self.assertContains(r_at_rej, 'La foto del después está desenfocada')

        r_tubo_sin = self.client.get(reverse('gestion_tubo') + '?evidencia=sin_evidencia')
        ids_tubo_sin = [it['id'] for it in r_tubo_sin.context['atenciones_tubo']]
        self.assertEqual(ids_tubo_sin, [at_sin.id])

        # Subir nueva evidencia deja estado pendiente pero conserva la auditoría histórica del rechazo
        buf.seek(0)
        self.client.post(
            reverse('gestion_atenciones_subir_evidencia', args=[at_rej.id]),
            {'momento': 'despues', 'imagenes': [SimpleUploadedFile('d2.png', buf.getvalue(), content_type='image/png')]},
        )
        r_tubo_pend = self.client.get(reverse('gestion_tubo') + '?evidencia=pendiente')
        self.assertContains(r_tubo_pend, at_rej.codigo_atencion)
        self.assertContains(r_tubo_pend, 'Último rechazo:')

    def test_aviso_por_vencer_diferenciado_telefonos_y_orden_primero_en_tablas(self):
        from activities.models import AtencionCiudadana

        hoy = timezone.localdate()
        # Atención regular (expira por fin de trimestre en 10 días)
        at_reg = AtencionCiudadana.objects.create(
            solicitante='Marta Vecina Regular',
            telefono_contacto='+56 9 5555 1111',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Atención normal en trimestre por terminar',
            usuario_responsable=self.coord_user,
            creado_por=self.coord_user,
            va_a_tubo=False,
            estado='Pendiente',
        )
        # Atención en Tubo NO por vencer (otro período futuro lejano)
        from configuration.models import Periodo
        per_fut = Periodo.objects.create(
            fecha_inicio=hoy + datetime.timedelta(days=11),
            fecha_termino=hoy + datetime.timedelta(days=100),
            dias_computables=89,
            estado='Abierto',
        )
        at_tubo_lejano = AtencionCiudadana.objects.create(
            solicitante='Carlos Lejano',
            telefono_contacto='+56 9 6666 2222',
            delegacion=self.del1,
            periodo=per_fut,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Compromiso lejano',
            usuario_responsable=self.coord_user,
            creado_por=self.coord_user,
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=45),
            estado='Registrada',
        )
        # Atención en Tubo POR VENCER (en 3 días), creada ANTES que at_tubo_lejano
        at_tubo_urgente = AtencionCiudadana.objects.create(
            solicitante='Lucía Urgente Tubo',
            telefono_contacto='+56 9 9999 0000',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Compromiso urgente en 3 días',
            usuario_responsable=self.coord_user,
            creado_por=self.coord_user,
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=3),
            estado='Pendiente',
        )
        # Re-crear un registro más reciente en Atenciones fuera de urgencia (estado Cancelada no vence)
        at_cancelada = AtencionCiudadana.objects.create(
            solicitante='Registro Cancelado Reciente',
            telefono_contacto='+56 9 0000 0001',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='No está por vencer porque está cancelada',
            usuario_responsable=self.coord_user,
            creado_por=self.coord_user,
            va_a_tubo=False,
            estado='Cancelada',
        )

        r_at = self.client.get(reverse('gestion_atenciones'))
        self.assertEqual(r_at.status_code, 200)
        aviso = r_at.context['aviso_por_vencer']
        self.assertTrue(aviso['hay_aviso'])
        self.assertEqual(aviso['total_tubo'], 1)
        self.assertEqual(aviso['total_atenciones'], 1)
        self.assertContains(r_at, 'En Tubo: 1')
        self.assertContains(r_at, 'Atenciones: 1')
        self.assertContains(r_at, '+56 9 9999 0000')
        self.assertContains(r_at, '+56 9 5555 1111')
        self.assertContains(r_at, 'contacte con el solicitante para modificar fechas')
        self.assertContains(r_at, 'complete las atenciones o contacte con el solicitante para crear un compromiso de fecha')

        # En Atenciones (tabla), at_reg / at_tubo_urgente deben aparecer ANTES que at_cancelada (más reciente pero no por vencer)
        page_at_ids = [a.id for a in r_at.context['atenciones']]
        self.assertLess(page_at_ids.index(at_tubo_urgente.id), page_at_ids.index(at_cancelada.id))
        self.assertLess(page_at_ids.index(at_reg.id), page_at_ids.index(at_cancelada.id))

        # Compromiso en Tubo dentro del trimestre por terminar, pero con fecha > 10 días (hoy + 12): NO debe alertar en Tubo (solo por fecha de compromiso <= 10 días)
        at_tubo_trim_no_urg = AtencionCiudadana.objects.create(
            solicitante='Diego Mismo Trimestre',
            telefono_contacto='+56 9 4444 3333',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='En Tubo mismo trimestre pero a 12 días',
            usuario_responsable=self.coord_user,
            creado_por=self.coord_user,
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=12),
            estado='Pendiente',
        )

        # En Tubo sin filtro de período (?periodo=), at_tubo_urgente debe aparecer ANTES que at_tubo_lejano y total_tubo sigue siendo 1
        r_tubo = self.client.get(reverse('gestion_tubo') + '?periodo=')
        self.assertEqual(r_tubo.status_code, 200)
        self.assertEqual(r_tubo.context['aviso_por_vencer']['total_tubo'], 1)
        tubo_ids = [it['id'] for it in r_tubo.context['atenciones_tubo']]
        self.assertLess(tubo_ids.index(at_tubo_urgente.id), tubo_ids.index(at_tubo_lejano.id))
        self.assertLess(tubo_ids.index(at_tubo_urgente.id), tubo_ids.index(at_tubo_trim_no_urg.id))

        # Scoping por responsable: un Operador solo ve avisos de sus propios registros, no de otros funcionarios;
        # Coordinador/Delegado/Admin sí ven propios + equipo para notificarles.
        from accounts.models import Funcionario, FuncionarioRol, Rol
        rol_op, _ = Rol.objects.get_or_create(nombre_rol='Operador', defaults={'estado': 'Activo'})
        op_user = User.objects.create_user(
            username='op_pv_user', first_name='Rosa', last_name='Operadora', password='Password123!'
        )
        f_op = Funcionario.objects.create(
            user=op_user, identificador_institucional='OPE-PV-1', delegacion=self.del1, estado='Activo'
        )
        FuncionarioRol.objects.create(funcionario=f_op, rol=rol_op)

        at_op_urgente = AtencionCiudadana.objects.create(
            solicitante='Vecino de Rosa',
            telefono_contacto='+56 9 8888 7777',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Atención asignada a operadora en trimestre por cerrar',
            usuario_responsable=op_user,
            creado_por=op_user,
            va_a_tubo=False,
            estado='Pendiente',
        )

        # Coordinador ve sus propios registros (1 tubo, 1 atencion) y un contador resumido por funcionario (Rosa Operadora: 1) con enlace Notificar al chat
        r_coord2 = self.client.get(reverse('gestion_atenciones'))
        av_coord = r_coord2.context['aviso_por_vencer']
        self.assertTrue(av_coord['ver_todos'])
        self.assertEqual(av_coord['total_tubo'], 1)
        self.assertEqual(av_coord['total_atenciones'], 1)
        self.assertEqual(av_coord['total_equipo'], 1)
        self.assertEqual(len(av_coord['equipo_por_vencer']), 1)
        eq_rosa = av_coord['equipo_por_vencer'][0]
        self.assertEqual(eq_rosa['user_id'], op_user.id)
        self.assertEqual(eq_rosa['nombre'], 'Rosa Operadora')
        self.assertEqual(eq_rosa['total'], 1)
        self.assertTrue(eq_rosa['puede_notificar'])
        self.assertIn(f"contact={op_user.id}", eq_rosa['chat_url'])
        self.assertContains(r_coord2, 'id="btn-notificaciones-vencimiento"')
        self.assertContains(r_coord2, 'id="panel-notificaciones-vencimiento"')
        self.assertNotContains(r_coord2, 'id="sgr-aviso-por-vencer-banner"')
        self.assertContains(r_coord2, 'Rosa Operadora')
        self.assertContains(r_coord2, 'Ver equipo (1)')
        self.assertContains(r_coord2, 'Notificar')
        # El botón Notificar vive solo dentro del modal (#modal-aviso-por-vencer), no en el panel de la campana
        html_coord2 = r_coord2.content.decode('utf-8')
        banner_chunk = html_coord2.split('id="modal-aviso-por-vencer"')[0]
        self.assertNotIn('>Notificar<', banner_chunk)
        self.assertEqual([x['id'] for x in av_coord['items_atenciones']], [at_reg.id])
        self.assertEqual([x['id'] for x in av_coord['items_tubo']], [at_tubo_urgente.id])

        # Al hacer clic en Notificar lleva directo al chat privado con Rosa Operadora y borrador mencionando el módulo correspondiente
        r_chat_notif = self.client.get(eq_rosa['chat_url'])
        self.assertEqual(r_chat_notif.status_code, 200)
        self.assertEqual(r_chat_notif.context['direct_contact'].id, op_user.id)
        self.assertContains(r_chat_notif, 'Hola Rosa Operadora')
        self.assertContains(r_chat_notif, 'Por favor revisar en Atenciones.')

        # Operador solo ve aviso de la suya (at_op_urgente), NO at_tubo_urgente ni contador de equipo
        self.client.force_login(op_user)
        r_op = self.client.get(reverse('gestion_atenciones'))
        av_op = r_op.context['aviso_por_vencer']
        self.assertFalse(av_op['ver_todos'])
        self.assertEqual(av_op['total_tubo'], 0)
        self.assertEqual(av_op['total_atenciones'], 1)
        self.assertEqual(av_op['equipo_por_vencer'], [])
        self.assertEqual([x['id'] for x in av_op['items_atenciones']], [at_op_urgente.id])
        op_at_por_vencer = [a.id for a in r_op.context['atenciones'] if a.por_vencer_info]
        self.assertEqual(op_at_por_vencer, [at_op_urgente.id])
        self.assertEqual(r_op.context['atenciones'][0].id, at_op_urgente.id)

        # Umbral exacto de 10 días en ambos casos:
        # 1) Si un compromiso en Tubo vence exactamente en 10 días (hoy + 10), SÍ alerta
        at_tubo_10d = AtencionCiudadana.objects.create(
            solicitante='Pedro Limite Diez Dias',
            telefono_contacto='+56 9 1212 3434',
            delegacion=self.del1,
            periodo=self.periodo,
            item=self.item,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            descripcion='Compromiso exactamente a 10 días',
            usuario_responsable=op_user,
            creado_por=op_user,
            va_a_tubo=True,
            fecha_compromiso=hoy + datetime.timedelta(days=10),
            estado='Pendiente',
        )
        r_op_10 = self.client.get(reverse('gestion_tubo') + '?periodo=')
        self.assertEqual(r_op_10.context['aviso_por_vencer']['total_tubo'], 1)
        self.assertEqual([x['id'] for x in r_op_10.context['aviso_por_vencer']['items_tubo']], [at_tubo_10d.id])

        # 2) Si el período termina en 11 días (> 10 días), trimestre_por_cambiar pasa a False y las atenciones sin plazo cercano NO alertan
        self.periodo.fecha_termino = hoy + datetime.timedelta(days=11)
        self.periodo.save(update_fields=['fecha_termino'])
        r_op_11 = self.client.get(reverse('gestion_atenciones'))
        av_11 = r_op_11.context['aviso_por_vencer']
        self.assertFalse(av_11['trimestre_por_cambiar'])
        self.assertEqual(av_11['total_atenciones'], 0)
        self.assertEqual(av_11['total_tubo'], 1)

        # 3) Para Coordinador cuando Rosa solo tiene 1 compromiso en Tubo, el borrador menciona exactamente 'Por favor revisar en Tubo.'
        self.client.force_login(self.coord_user)
        r_coord_tubo_msg = self.client.get(reverse('gestion_atenciones'))
        eq_rosa_tubo = [x for x in r_coord_tubo_msg.context['aviso_por_vencer']['equipo_por_vencer'] if x['user_id'] == op_user.id][0]
        self.assertEqual(eq_rosa_tubo['total'], 1)
        self.assertIn('Por+favor+revisar+en+Tubo.', eq_rosa_tubo['chat_url'])


class SincronizacionEdicionVecinoTests(TestCase):
    def setUp(self):
        from accounts.models import Delegacion, Funcionario, FuncionarioRol, Rol
        from configuration.models import ItemMedicion, Periodo, SubAtencion, TipoAtencion

        self.del1 = Delegacion.objects.create(nombre='Delegación Centro Sync', codigo='DEL810', estado='Activa')
        self.rol_coord, _ = Rol.objects.get_or_create(nombre_rol='Coordinador', defaults={'estado': 'Activo'})
        self.coord_user = User.objects.create_user(
            username='coord_sync', first_name='Ana', last_name='Silva', password='Password123!'
        )
        self.f_coord = Funcionario.objects.create(
            user=self.coord_user,
            identificador_institucional='COO-SYNC-1',
            delegacion=self.del1,
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=self.f_coord, rol=self.rol_coord)
        self.item, _ = ItemMedicion.objects.get_or_create(codigo='IT001', defaults={'nombre_item': 'Atención'})
        self.tipo = TipoAtencion.objects.create(nombre='Tipo Sync')
        self.sub = SubAtencion.objects.create(nombre='Sub Sync', tipo_atencion=self.tipo)
        hoy = timezone.localdate()
        self.periodo = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=5),
            fecha_termino=hoy + datetime.timedelta(days=30),
            dias_computables=36,
            estado='Activo',
        )

    def test_editar_vecino_sincroniza_jjvv_atenciones_tubo_y_reclamos(self):
        from activities.models import (
            Actividad,
            AtencionCiudadana,
            FelicitacionReclamo,
            OrganizacionComunitaria,
            Vecino,
        )

        self.client.force_login(self.coord_user)
        vecino = Vecino.objects.create(
            nombre='Pedro Antigüo',
            rut='12.345.678-5',
            direccion='Calle Vieja 100',
            telefono='+56 9 1111 2222',
            delegacion=self.del1,
            estado='Activo',
        )
        org = OrganizacionComunitaria.objects.create(
            nombre='JJVV Los Aromos',
            tipo_organizacion='Junta de Vecinos',
            delegacion=self.del1,
            contacto_prioritario='presidente',
            presidente_nombre='Pedro Antigüo',
            presidente_rut='12.345.678-5',
            presidente_telefono='+56 9 1111 2222',
            presidente_correo='pedro.viejo@vecino.cl',
            representante_legal='Pedro Antigüo',
            telefono_contacto='+56 9 1111 2222',
            estado='Activa',
        )
        act_atn = Actividad.objects.create(
            funcionario=self.f_coord,
            item=self.item,
            periodo=self.periodo,
            fecha_actividad=timezone.localdate(),
            contacto_nombre='Pedro Antigüo',
            contacto_telefono='+56 9 1111 2222',
        )
        atn_directa = AtencionCiudadana.objects.create(
            solicitante='Pedro Antigüo',
            vecino=vecino,
            telefono_contacto='+56 9 1111 2222',
            delegacion=self.del1,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            item=self.item,
            periodo=self.periodo,
            actividad=act_atn,
            usuario_responsable=self.coord_user,
            descripcion='Solicitud directa del vecino',
            va_a_tubo=False,
        )
        atn_tubo_org = AtencionCiudadana.objects.create(
            solicitante='JJVV Los Aromos — Rep: Pedro Antigüo',
            vecino=vecino,
            organizacion=org,
            telefono_contacto='+56 9 1111 2222',
            delegacion=self.del1,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            item=self.item,
            periodo=self.periodo,
            usuario_responsable=self.coord_user,
            descripcion='Compromiso al Tubo con JJVV',
            va_a_tubo=True,
            fecha_compromiso=timezone.localdate() + datetime.timedelta(days=15),
        )
        fr = FelicitacionReclamo.objects.create(
            tipo='reclamo',
            es_persona_externa=False,
            vecino=vecino,
            solicitante='Pedro Antigüo',
            solicitante_rut='12.345.678-5',
            domicilio_calle='Calle Vieja 100',
            telefono_contacto='+56 9 1111 2222',
            correo_electronico='pedro.viejo@vecino.cl',
            delegacion=self.del1,
            funcionario=self.f_coord,
            fecha_evento=timezone.localdate(),
            descripcion='Reclamo de prueba',
        )

        resp = self.client.post(
            reverse('gestion_vecinos_editar', args=[vecino.id]),
            {
                'delegacion_id': str(self.del1.id),
                'nombre': 'Pedro Renovado Tapia',
                'rut': '12.345.678-5',
                'correo': 'pedro.nuevo@vecino.cl',
                'direccion': 'Av. Nueva 555',
                'telefono': '+56 9 8888 9999',
                'estado': 'Activo',
            },
        )
        self.assertRedirects(resp, reverse('gestion_vecinos'))

        org.refresh_from_db()
        self.assertEqual(org.presidente_nombre, 'Pedro Renovado Tapia')
        self.assertEqual(org.presidente_telefono, '+56 9 8888 9999')
        self.assertEqual(org.presidente_correo, 'pedro.nuevo@vecino.cl')
        self.assertEqual(org.representante_legal, 'Pedro Renovado Tapia')
        self.assertEqual(org.telefono_contacto, '+56 9 8888 9999')

        atn_directa.refresh_from_db()
        self.assertEqual(atn_directa.solicitante, 'Pedro Renovado Tapia')
        self.assertEqual(atn_directa.telefono_contacto, '+56 9 8888 9999')

        act_atn.refresh_from_db()
        self.assertEqual(act_atn.contacto_nombre, 'Pedro Renovado Tapia')
        self.assertEqual(act_atn.contacto_telefono, '+56 9 8888 9999')

        atn_tubo_org.refresh_from_db()
        self.assertEqual(atn_tubo_org.solicitante, 'JJVV Los Aromos — Rep: Pedro Renovado Tapia')
        self.assertEqual(atn_tubo_org.telefono_contacto, '+56 9 8888 9999')

        fr.refresh_from_db()
        self.assertEqual(fr.solicitante, 'Pedro Renovado Tapia')
        self.assertEqual(fr.telefono_contacto, '+56 9 8888 9999')
        self.assertEqual(fr.domicilio_calle, 'Av. Nueva 555')
        self.assertEqual(fr.correo_electronico, 'pedro.nuevo@vecino.cl')

    def test_operador_filtro_evidencia_sin_validacion_previa_en_atenciones(self):
        from accounts.models import Funcionario, FuncionarioRol, Rol
        from activities.models import Actividad, AtencionCiudadana, Evidencia

        rol_op, _ = Rol.objects.get_or_create(nombre_rol='Operador', defaults={'estado': 'Activo'})
        op_user = User.objects.create_user(username='op_evi_null', first_name='Luis', last_name='Vega', password='Password123!')
        f_op = Funcionario.objects.create(
            user=op_user,
            identificador_institucional='OPE-EVI-NULL',
            delegacion=self.del1,
            estado='Activo',
        )
        FuncionarioRol.objects.create(funcionario=f_op, rol=rol_op)

        # Atención sin evidencias y SIN ValidacionEvidencia (_val_res IS NULL)
        atn_sin = AtencionCiudadana.objects.create(
            solicitante='Vecino Sin Evidencia',
            delegacion=self.del1,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            item=self.item,
            periodo=self.periodo,
            usuario_responsable=op_user,
            descripcion='Sin archivos',
        )
        # Atención con evidencia cargada pero SIN ValidacionEvidencia (_val_res IS NULL)
        act_pend = Actividad.objects.create(
            funcionario=f_op,
            item=self.item,
            periodo=self.periodo,
            fecha_actividad=timezone.localdate(),
            contacto_nombre='Vecino Pendiente',
            contacto_telefono='+56 9 7777 6666',
        )
        Evidencia.objects.create(actividad=act_pend, momento='antes', imagen='evidencias/antes_null_test.jpg')
        atn_pend = AtencionCiudadana.objects.create(
            solicitante='Vecino Pendiente Validar',
            delegacion=self.del1,
            tipo_atencion=self.tipo,
            sub_atencion=self.sub,
            item=self.item,
            periodo=self.periodo,
            actividad=act_pend,
            usuario_responsable=op_user,
            descripcion='Con archivo sin validar',
        )

        self.client.force_login(op_user)
        r_sin = self.client.get(reverse('gestion_atenciones') + '?evidencia=sin_evidencia')
        self.assertEqual(r_sin.status_code, 200)
        ids_sin = [a.id for a in r_sin.context['atenciones']]
        self.assertIn(atn_sin.id, ids_sin)
        self.assertNotIn(atn_pend.id, ids_sin)

        r_pend = self.client.get(reverse('gestion_atenciones') + '?evidencia=pendiente')
        self.assertEqual(r_pend.status_code, 200)
        ids_pend = [a.id for a in r_pend.context['atenciones']]
        self.assertIn(atn_pend.id, ids_pend)
        self.assertNotIn(atn_sin.id, ids_pend)

        # Operador NO ve los botones de aprobar/rechazar evidencia en Atenciones ni en Tubo
        self.assertNotContains(r_pend, 'id="form-aprobar-evidencia"')
        self.assertNotContains(r_pend, 'id="form-rechazar-evidencia"')
        r_tubo_op = self.client.get(reverse('gestion_tubo'))
        self.assertEqual(r_tubo_op.status_code, 200)
        self.assertNotContains(r_tubo_op, 'id="form-aprobar-evidencia"')
        self.assertNotContains(r_tubo_op, 'id="form-sec-aprobar-evidencia"')

        # Coordinador SÍ ve los botones de aprobar/rechazar evidencia
        self.client.force_login(self.coord_user)
        r_coord_at = self.client.get(reverse('gestion_atenciones'))
        self.assertContains(r_coord_at, 'id="form-aprobar-evidencia"')
        r_coord_tubo = self.client.get(reverse('gestion_tubo'))
        self.assertContains(r_coord_tubo, 'id="form-aprobar-evidencia"')
        self.assertContains(r_coord_tubo, 'id="form-sec-aprobar-evidencia"')




















