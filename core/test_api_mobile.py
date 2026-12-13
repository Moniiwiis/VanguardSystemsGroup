import datetime
import io
import json

from django.contrib.auth.models import User
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import TestCase
from django.utils import timezone
from PIL import Image

from accounts.models import Delegacion, Funcionario, FuncionarioRol, Rol, Sector
from configuration.models import Periodo


def _make_test_image(name="foto.png"):
    buf = io.BytesIO()
    img = Image.new("RGB", (20, 20), color=(30, 120, 200))
    img.save(buf, format="PNG")
    buf.seek(0)
    return SimpleUploadedFile(name, buf.read(), content_type="image/png")


class MobileApiV1Tests(TestCase):
    def setUp(self):
        hoy = timezone.localdate()
        self.periodo = Periodo.objects.create(
            fecha_inicio=hoy - datetime.timedelta(days=15),
            fecha_termino=hoy + datetime.timedelta(days=45),
            estado="Abierto",
            dias_computables=60,
        )
        self.delegacion = Delegacion.objects.create(
            nombre="Delegación Centro",
            comuna="La Serena",
            estado="Activa",
        )
        self.sector = Sector.objects.create(
            nombre="Sector Centro Histórico",
            delegacion=self.delegacion,
            estado="Activo",
        )
        self.rol_admin = Rol.objects.create(
            nombre_rol="Administrador",
            alcance="Global",
            estado="Activo",
        )
        self.user = User.objects.create_user(
            username="admin_mobile",
            email="admin_mobile@example.com",
            password="Password123!",
            first_name="Ana",
            last_name="Pérez",
            is_superuser=True,
            is_staff=True,
        )
        self.func = Funcionario.objects.create(
            user=self.user,
            identificador_institucional="ADM-TEST-01",
            primer_nombre="Ana",
            apellido_paterno="Pérez",
            delegacion=self.delegacion,
            estado="Activo",
        )
        FuncionarioRol.objects.create(funcionario=self.func, rol=self.rol_admin)

    def _login(self):
        resp = self.client.post(
            "/api/v1/auth/login/",
            data=json.dumps({"username": "admin_mobile", "password": "Password123!"}),
            content_type="application/json",
        )
        self.assertEqual(resp.status_code, 200, resp.content)
        body = resp.json()
        self.assertTrue(body["ok"])
        self.assertIn("token", body)
        return body["token"], body["user"]

    def test_full_mobile_flow(self):
        # 1. Login & Me
        token, user_data = self._login()
        self.assertEqual(user_data["rol"], "Administrador")
        self.assertTrue(user_data["permisos"]["puede_validar_evidencia"])

        headers = {
            "HTTP_AUTHORIZATION": f"Bearer {token}",
            "HTTP_X_DELEGACION_ID": str(self.delegacion.id),
        }

        me_resp = self.client.get("/api/v1/auth/me/", **headers)
        self.assertEqual(me_resp.status_code, 200)
        self.assertTrue(me_resp.json()["ok"])

        # 2. Crear compromiso sectorial en Tubo
        fecha_comp = (timezone.localdate() + datetime.timedelta(days=5)).isoformat()
        create_resp = self.client.post(
            "/api/v1/tubo/sector/crear/",
            data=json.dumps(
                {
                    "descripcion": "Reparar luminaria plaza central",
                    "fecha_compromiso": fecha_comp,
                    "sector_id": self.sector.id,
                    "origen": "INT",
                    "area_apoyo": "Alumbrado",
                }
            ),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.content)
        item = create_resp.json()["item"]
        comp_id = item["id"]
        self.assertEqual(item["item_tipo"], "sector")
        self.assertEqual(item["estado"], "Pendiente")

        # 3. Listar Tubo
        list_resp = self.client.get("/api/v1/tubo/", **headers)
        self.assertEqual(list_resp.status_code, 200)
        list_data = list_resp.json()
        self.assertEqual(list_data["kpis"]["total"], 1)
        self.assertEqual(len(list_data["items"]), 1)

        # 4. Cambiar estado manual (En proceso permitido, Resuelta bloqueado)
        bad_state = self.client.post(
            f"/api/v1/tubo/sector/{comp_id}/cambiar-estado/",
            data=json.dumps({"nuevo_estado": "Resuelta"}),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(bad_state.status_code, 400)

        ok_state = self.client.post(
            f"/api/v1/tubo/sector/{comp_id}/cambiar-estado/",
            data=json.dumps({"nuevo_estado": "En proceso", "avance_observaciones": "Cuadrilla en terreno"}),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(ok_state.status_code, 200, ok_state.content)
        self.assertEqual(ok_state.json()["item"]["estado"], "En proceso")

        # 5. Validar evidencia sin fotos antes/después debe fallar
        val_fail = self.client.post(
            f"/api/v1/tubo/sector/{comp_id}/validar-evidencia/",
            data=json.dumps({"resultado": "Aprobado", "observaciones": "Ok"}),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(val_fail.status_code, 400)

        # 6. Subir evidencia ANTES y DESPUÉS
        ev_antes = self.client.post(
            f"/api/v1/tubo/sector/{comp_id}/evidencia/",
            data={"momento": "antes", "imagenes": _make_test_image("antes.png")},
            **headers,
        )
        self.assertEqual(ev_antes.status_code, 200, ev_antes.content)
        self.assertTrue(ev_antes.json()["item"]["has_before"])
        self.assertFalse(ev_antes.json()["item"]["has_after"])

        ev_despues = self.client.post(
            f"/api/v1/tubo/sector/{comp_id}/evidencia/",
            data={"momento": "despues", "imagenes": _make_test_image("despues.png")},
            **headers,
        )
        self.assertEqual(ev_despues.status_code, 200, ev_despues.content)
        self.assertTrue(ev_despues.json()["item"]["has_after"])
        self.assertTrue(ev_despues.json()["item"]["puede_validar_evidencia"])

        # 7. Rechazar evidencia primero, luego Aprobar (debe pasar estado a Resuelta)
        val_rej = self.client.post(
            f"/api/v1/tubo/sector/{comp_id}/validar-evidencia/",
            data=json.dumps({"resultado": "Rechazado", "observaciones": "Falta mejor enfoque"}),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(val_rej.status_code, 200, val_rej.content)
        self.assertEqual(val_rej.json()["item"]["estado_evidencia"], "Rechazado")
        self.assertEqual(val_rej.json()["item"]["estado"], "En proceso")

        val_ok = self.client.post(
            f"/api/v1/tubo/sector/{comp_id}/validar-evidencia/",
            data=json.dumps({"resultado": "Aprobado", "observaciones": "Trabajo conforme"}),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(val_ok.status_code, 200, val_ok.content)
        self.assertEqual(val_ok.json()["item"]["estado_evidencia"], "Aprobado")
        self.assertEqual(val_ok.json()["item"]["estado"], "Resuelta")

        # 8. Reportes
        rep_resp = self.client.get("/api/v1/reportes/", **headers)
        self.assertEqual(rep_resp.status_code, 200, rep_resp.content)
        rep_data = rep_resp.json()
        self.assertTrue(rep_data["ok"])
        self.assertIsNotNone(rep_data["planilla"])
        self.assertIsNotNone(rep_data["semaforo_equipo"])
        self.assertEqual(rep_data["kpis"]["aprobadas_val"], 1)

        # 9. Eliminar compromiso sectorial
        del_resp = self.client.delete(f"/api/v1/tubo/sector/{comp_id}/eliminar/", **headers)
        self.assertEqual(del_resp.status_code, 200, del_resp.content)
        self.assertTrue(del_resp.json()["ok"])

    def test_password_recovery_flow(self):
        from django.core import mail
        from django.test import override_settings
        import re

        with override_settings(EMAIL_BACKEND="django.core.mail.backends.locmem.EmailBackend"):
            r1 = self.client.post(
                "/api/v1/auth/recuperar-contrasena/",
                data=json.dumps({"email": "admin_mobile@example.com"}),
                content_type="application/json",
            )
            self.assertEqual(r1.status_code, 200, r1.content)
            body1 = r1.json()
            self.assertTrue(body1["ok"])
            self.assertEqual(len(mail.outbox), 1)
            match = re.search(r"(\d{6})", mail.outbox[0].body)
            self.assertIsNotNone(match)
            code = match.group(1)

            # Código incorrecto
            r_bad = self.client.post(
                "/api/v1/auth/validar-codigo/",
                data=json.dumps({"recovery_token": body1["recovery_token"], "codigo": "000000" if code != "000000" else "999999"}),
                content_type="application/json",
            )
            self.assertEqual(r_bad.status_code, 400)

            # Código correcto
            r2 = self.client.post(
                "/api/v1/auth/validar-codigo/",
                data=json.dumps({"recovery_token": body1["recovery_token"], "codigo": code}),
                content_type="application/json",
            )
            self.assertEqual(r2.status_code, 200, r2.content)
            reset_token = r2.json()["reset_token"]

            # Nueva contraseña
            r3 = self.client.post(
                "/api/v1/auth/nueva-contrasena/",
                data=json.dumps(
                    {
                        "reset_token": reset_token,
                        "nueva_contrasena": "NuevaPassword123!",
                        "confirmar_contrasena": "NuevaPassword123!",
                    }
                ),
                content_type="application/json",
            )
            self.assertEqual(r3.status_code, 200, r3.content)
            self.assertTrue(r3.json()["ok"])

            # Login con la nueva contraseña
            r_login = self.client.post(
                "/api/v1/auth/login/",
                data=json.dumps({"username": "admin_mobile", "password": "NuevaPassword123!"}),
                content_type="application/json",
            )
            self.assertEqual(r_login.status_code, 200, r_login.content)

    def test_profile_update_photo_and_password(self):
        token, user_data = self._login()
        self.assertEqual(user_data["primer_nombre"], "Ana")
        self.assertEqual(user_data["apellido_paterno"], "Pérez")

        headers = {"HTTP_AUTHORIZATION": f"Bearer {token}"}

        # 1. Actualizar correo y teléfono
        r_datos = self.client.post(
            "/api/v1/auth/perfil/datos/",
            data=json.dumps({"email": "ana.perez@laserena.cl", "telefono": "+56 9 8765 4321"}),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(r_datos.status_code, 200, r_datos.content)
        self.assertEqual(r_datos.json()["user"]["email"], "ana.perez@laserena.cl")
        self.assertIn("8765", r_datos.json()["user"]["telefono"])

        # 2. Subir foto de perfil
        r_foto = self.client.post(
            "/api/v1/auth/perfil/foto/",
            data={"foto": _make_test_image("perfil.png")},
            **headers,
        )
        self.assertEqual(r_foto.status_code, 200, r_foto.content)
        self.assertTrue(bool(r_foto.json()["user"]["foto_url"]))

        # 3. Cambiar contraseña (actual incorrecta falla, correcta funciona)
        r_pw_bad = self.client.post(
            "/api/v1/auth/perfil/password/",
            data=json.dumps(
                {
                    "password_actual": "Incorrecta99!",
                    "password_nueva": "SeguraNueva123!",
                    "password_confirmacion": "SeguraNueva123!",
                }
            ),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(r_pw_bad.status_code, 400)

        r_pw_ok = self.client.post(
            "/api/v1/auth/perfil/password/",
            data=json.dumps(
                {
                    "password_actual": "Password123!",
                    "password_nueva": "SeguraNueva123!",
                    "password_confirmacion": "SeguraNueva123!",
                }
            ),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(r_pw_ok.status_code, 200, r_pw_ok.content)
        self.assertTrue(r_pw_ok.json()["ok"])

    def test_web_sync_version_changes_after_mobile_mutation(self):
        token, _ = self._login()
        headers = {
            "HTTP_AUTHORIZATION": f"Bearer {token}",
            "HTTP_X_DELEGACION_ID": str(self.delegacion.id),
        }
        self.client.force_login(self.user)

        v1_resp = self.client.get("/gestion/api/sync-version/")
        self.assertEqual(v1_resp.status_code, 200)
        v1 = v1_resp.json()["v"]

        fecha_comp = (timezone.localdate() + datetime.timedelta(days=3)).isoformat()
        create_resp = self.client.post(
            "/api/v1/tubo/sector/crear/",
            data=json.dumps(
                {
                    "descripcion": "Compromiso creado desde celular",
                    "fecha_compromiso": fecha_comp,
                    "sector_id": self.sector.id,
                    "origen": "INT",
                }
            ),
            content_type="application/json",
            **headers,
        )
        self.assertEqual(create_resp.status_code, 201, create_resp.content)

        v2_resp = self.client.get("/gestion/api/sync-version/")
        self.assertEqual(v2_resp.status_code, 200)
        v2 = v2_resp.json()["v"]
        self.assertNotEqual(v1, v2)
