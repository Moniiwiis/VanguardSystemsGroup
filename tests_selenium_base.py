"""
Script base de pruebas automatizadas E2E con Selenium para SGR (Municipalidad de La Serena).
Guía Formulación de Proyecto 4 — Criterios 3.1.4 (OWASP / Seguridad) y 3.1.5 (Testing y Corrección).

Requisitos:
    pip install selenium

Uso (con el servidor Django corriendo local o en AWS):
    # Por defecto apunta a http://127.0.0.1:8000
    python tests_selenium_base.py

    # Para probar contra AWS u otro túnel/URL:
    # PowerShell: $env:SGR_URL="http://34.227.36.243"; python tests_selenium_base.py
    # Git Bash:   SGR_URL="http://34.227.36.243" python tests_selenium_base.py
"""

import os
import sys
import time
import unittest

_IN_DJANGO_TEST = "DJANGO_SETTINGS_MODULE" in os.environ and os.getenv("RUN_SELENIUM_IN_MANAGE") != "1"

if not _IN_DJANGO_TEST:
    # Evitar colisión entre la app local 'websocket/' del proyecto y el paquete 'websocket-client' que usa Selenium
    _repo_root = os.path.dirname(os.path.abspath(__file__))
    _removed_paths = [p for p in sys.path if os.path.abspath(p or os.getcwd()) == _repo_root]
    sys.path = [p for p in sys.path if os.path.abspath(p or os.getcwd()) != _repo_root]
    try:
        from selenium import webdriver
        from selenium.webdriver.common.by import By
        from selenium.webdriver.chrome.options import Options
        from selenium.webdriver.support.ui import WebDriverWait, Select
        from selenium.webdriver.support import expected_conditions as EC
    finally:
        for _p in reversed(_removed_paths):
            sys.path.insert(0, _p)


def load_tests(loader, standard_tests, pattern):
    if _IN_DJANGO_TEST:
        return unittest.TestSuite()
    return standard_tests


BASE_URL = os.getenv("SGR_URL", "http://127.0.0.1:8000").rstrip("/")
EVIDENCE_DIR = os.path.join(os.path.dirname(__file__), "evidencias_selenium")


class SGRSeleniumBaseTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        os.makedirs(EVIDENCE_DIR, exist_ok=True)

    def setUp(self):
        options = Options()
        if os.getenv("SGR_HEADLESS", "0").strip().lower() in {"1", "true", "si"}:
            options.add_argument("--headless=new")
        options.add_argument("--window-size=1366,768")
        self.driver = webdriver.Chrome(options=options)
        self.wait = WebDriverWait(self.driver, 10)

    def tearDown(self):
        self.driver.quit()

    def _iniciar_sesion(self, usuario, clave):
        self.driver.get(f"{BASE_URL}/login/")
        user_input = self.wait.until(EC.visibility_of_element_located((By.NAME, "username")))
        pass_input = self.driver.find_element(By.ID, "login-pass")
        user_input.clear()
        user_input.send_keys(usuario)
        pass_input.clear()
        pass_input.send_keys(clave)
        self.driver.find_element(By.CSS_SELECTOR, "button[type='submit']").click()

    def _guardar_captura(self, nombre):
        ruta = os.path.join(EVIDENCE_DIR, f"{nombre}.png")
        self.driver.save_screenshot(ruta)

    # ------------------------------------------------------------------
    # PRUEBA 1 (Seguridad / Caja Negra): Rechazo de credenciales inválidas
    # ------------------------------------------------------------------
    def test_01_login_credenciales_invalidas_bloqueado(self):
        self._iniciar_sesion("editor_a", "ClaveIncorrecta999!")
        self.wait.until(EC.url_contains("/login/"))
        self._guardar_captura("01_login_invalido_bloqueado")
        self.assertIn("/login/", self.driver.current_url)

    # ------------------------------------------------------------------
    # PRUEBA 2 (Funcional): Login exitoso de Funcionario / Operador
    # ------------------------------------------------------------------
    def test_02_login_exitoso_funcionario(self):
        self._iniciar_sesion("editor_a", "Editor1234!")
        self.wait.until(lambda d: "/login/" not in d.current_url)
        self.wait.until(EC.presence_of_element_located((By.TAG_NAME, "body")))
        self._guardar_captura("02_panel_funcionario")
        self.assertNotIn("/login/", self.driver.current_url)
        self.assertTrue(
            "Atenciones Ciudadanas" in self.driver.page_source
            or "Panel de Gestión Territorial" in self.driver.page_source,
            "No se cargó el módulo esperado tras iniciar sesión como operador.",
        )

    # ------------------------------------------------------------------
    # PRUEBA 3 (Seguridad OWASP A01 / ISO 27000): Aislamiento de Cliente
    # ------------------------------------------------------------------
    def test_03_cliente_bloqueado_en_modulos_internos(self):
        self._iniciar_sesion("cliente_1", "Cliente1234!")
        self.wait.until(EC.url_contains("/portal-cliente/"))
        self._guardar_captura("03a_portal_cliente")

        # Intento de acceso no autorizado a módulo interno de Atenciones (403 o redirección)
        self.driver.get(f"{BASE_URL}/gestion/atenciones/")
        self.wait.until(
            lambda d: "/gestion/atenciones/" not in d.current_url
            or "Acceso denegado" in d.page_source
            or "403" in d.title
        )
        self._guardar_captura("03b_cliente_bloqueado_atenciones")
        self.assertTrue(
            "/gestion/atenciones/" not in self.driver.current_url
            or "Acceso denegado" in self.driver.page_source,
            "El perfil cliente logró acceder al módulo interno de Atenciones.",
        )

        # Intento de acceso no autorizado al Chat en vivo (403 o redirección)
        self.driver.get(f"{BASE_URL}/chat/")
        self.wait.until(
            lambda d: "/chat/" not in d.current_url
            or "Acceso denegado" in d.page_source
            or "403" in d.title
        )
        self.assertTrue(
            "/chat/" not in self.driver.current_url
            or "Acceso denegado" in self.driver.page_source,
            "El perfil cliente logró acceder al módulo interno de Chat.",
        )

    # ------------------------------------------------------------------
    # PRUEBA 4 (Funcional E2E): Ingreso de Atención Ciudadana
    # ------------------------------------------------------------------
    def test_04_ingreso_atencion_ciudadana(self):
        self._iniciar_sesion("editor_a", "Editor1234!")
        self.wait.until(lambda d: "/login/" not in d.current_url)

        self.driver.get(f"{BASE_URL}/gestion/atenciones/")
        btn_nueva = self.wait.until(
            EC.element_to_be_clickable((By.CSS_SELECTOR, "button[onclick='abrirModalNuevaAtencion()']"))
        )
        btn_nueva.click()

        # Esperar apertura del modal
        self.wait.until(EC.visibility_of_element_located((By.ID, "modal-nueva-atencion")))

        # Seleccionar el primer vecino desde el combo buscable de #solicitante
        campo_solicitante = self.driver.find_element(By.ID, "solicitante")
        campo_solicitante.click()
        primer_item = self.wait.until(
            lambda d: campo_solicitante.find_element(By.XPATH, "./following-sibling::div//button[@data-idx='0']")
        )
        self.driver.execute_script(
            "arguments[0].dispatchEvent(new MouseEvent('mousedown', { bubbles: true, cancelable: true }));",
            primer_item,
        )
        self.assertTrue(campo_solicitante.get_attribute("value"), "No se seleccionó el vecino en el buscador.")

        # Seleccionar primer Tipo de Atención (compatible con selects buscables en UI) y esperar carga AJAX de SubAtenciones
        num_tipos = self.driver.execute_script(
            "return document.querySelectorAll('#tipo_atencion_id option').length;"
        )
        self.assertGreater(num_tipos, 1, "No hay tipos de atención configurados.")
        self.driver.execute_script(
            "const s = document.getElementById('tipo_atencion_id');"
            "s.selectedIndex = 1;"
            "s.dispatchEvent(new Event('change', { bubbles: true }));"
        )

        self.wait.until(
            lambda d: d.execute_script("return document.querySelectorAll('#sub_atencion_id option').length > 1;")
        )
        self.driver.execute_script(
            "const s = document.getElementById('sub_atencion_id');"
            "s.selectedIndex = 1;"
            "s.dispatchEvent(new Event('change', { bubbles: true }));"
        )

        # Ingresar descripción única para verificar que quedó guardada en tabla
        texto_prueba = f"Prueba Selenium E2E {int(time.time())}"
        self.driver.find_element(By.ID, "descripcion").send_keys(texto_prueba)
        self._guardar_captura("04a_modal_atencion_lleno")

        btn_guardar = self.driver.find_element(By.ID, "btn-guardar")
        self.driver.execute_script("arguments[0].scrollIntoView({block:'center'});", btn_guardar)
        btn_guardar.click()

        # Confirmar redirección y aparición de la descripción en el historial
        self.wait.until(EC.presence_of_element_located((By.TAG_NAME, "table")))
        self.wait.until(lambda d: texto_prueba in d.page_source)
        self._guardar_captura("04b_atencion_creada_en_historial")
        self.assertIn(texto_prueba, self.driver.page_source)


if __name__ == "__main__":
    unittest.main(verbosity=2)
