"""Pruebas de estados.py con datos sintéticos (sin PDFs reales ni el dashboard real).

  python3 -m unittest test_estados -v
"""
from __future__ import annotations

import datetime as dt
import json
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock

import estados
from estados import Estado

NU_CREDITO = """Este es tu estado de cuenta de octubre
Periodo: 17 OCT 2026 al 16 NOV 2026   Fecha de corte: 16 NOV 2026
Producto: Tarjeta de Crédito Nu, Oro   Pago mínimo $100.00"""
NU_DEBITO = """Cuenta Nu: 00000000000   Periodo: del 01 al 30 sep 2026   Saldo inicial $1.00
Pago a tu tarjeta de crédito Nu   Enviado a BBVA MEXICO   Enviado a BANAMEX   Enviado a SANTANDER
Nubank, S.A., Institución de Banca Múltiple"""
BBVA_CREDITO = "TARJETA AZUL BBVA (CLASICA)\nFecha de corte: 11-oct-2026\nPago mínimo: $1.00"
BANAMEX_ROTO = "Fecha de corte: 05-sep-2026\nPago m¥nimo: $1.00\nintegrante del Grupo Financiero\nBanamex"
BANAMEX_DEBITO = "Banco Nacional de México, S.A., integrante del Grupo Financiero Banamex\nSaldo inicial"


def n(text: str) -> str:
    return estados._norm(text)


class Marcas(unittest.TestCase):
    def test_productos(self):
        self.assertTrue(estados.marks_match(n(NU_CREDITO), "NU", "CREDITO"))
        self.assertTrue(estados.marks_match(n(NU_DEBITO), "NU", "DEBITO"))
        self.assertTrue(estados.marks_match(n(BBVA_CREDITO), "BBVA", "CREDITO"))
        self.assertTrue(estados.marks_match(n(BANAMEX_ROTO), "BANAMEX", "CREDITO"))

    def test_nu_debito_no_se_confunde_con_las_spei_ni_el_pago_a_la_tarjeta(self):
        text = n(NU_DEBITO)
        for banco, tipo in [("NU", "CREDITO"), ("BBVA", "CREDITO"), ("BANAMEX", "CREDITO")]:
            self.assertFalse(estados.marks_match(text, banco, tipo), (banco, tipo))

    def test_sin_muestras_no_se_adivina(self):
        self.assertFalse(estados.maybe_statement(n(BANAMEX_DEBITO)))  # Banamex débito: sin muestras
        self.assertFalse(estados.marks_match(n(BBVA_CREDITO), "BBVA", "DEBITO"))
        self.assertFalse(estados.maybe_statement(n("Constancia de estudios, Universidad")))


class Deteccion(unittest.TestCase):
    def detect(self, text: str, analysis: dict | None):
        with mock.patch.object(estados, "pdf_text", return_value=n(text)), \
             mock.patch.object(estados, "analyze", return_value=analysis):
            return estados.detect(Path("x.pdf"))

    def test_credito_usa_la_fecha_de_corte(self):
        e = self.detect(NU_CREDITO, {"tipo": "tarjeta_credito", "banco": "Nu", "fecha_corte": "2026-09-21",
                                     "periodo": {"inicio": "2026-08-23", "fin": "2026-09-21"}})
        self.assertEqual(e, Estado("NU", "CREDITO", dt.date(2026, 9, 21)))

    def test_debito_usa_el_fin_del_periodo(self):
        e = self.detect(NU_DEBITO, {"tipo": "cuenta_debito", "banco": "Nu", "fecha_corte": "2026-09-30",
                                    "periodo": {"inicio": "2026-09-01", "fin": "2026-09-30"}})
        self.assertEqual(e, Estado("NU", "DEBITO", dt.date(2026, 9, 30)))

    def test_extractor_y_emisor_deben_coincidir(self):
        # El extractor cuenta menciones: con muchas SPEI a BBVA podría decir "BBVA". No se adivina.
        self.assertIsNone(self.detect(NU_DEBITO, {"tipo": "cuenta_debito", "banco": "BBVA", "fecha_corte": "2026-09-30"}))
        self.assertIsNone(self.detect(NU_CREDITO, {"tipo": "cuenta_debito", "banco": "Nu", "fecha_corte": "2026-11-16"}))
        self.assertIsNone(self.detect(NU_CREDITO, None))  # sin extractor
        self.assertIsNone(self.detect(NU_CREDITO, {"tipo": "tarjeta_credito", "banco": "Nu", "fecha_corte": None}))

    def test_nombres(self):
        e = Estado("NU", "CREDITO", dt.date(2026, 11, 16))
        self.assertEqual(e.filename, "11_Noviembre_2026_NU.pdf")
        self.assertEqual(e.folder, Path("NU/CREDITO/2026"))
        self.assertEqual(e.label, "NU crédito · nov 2026")

    def test_id_del_dashboard(self):
        self.assertEqual(estados.dashboard_id({"tipo": "tarjeta_credito", "banco": "Nu", "tarjeta_terminacion": "1234",
                                               "fecha_corte": "2026-11-16"}), "nu-1234-2026-11-16")
        self.assertEqual(estados.dashboard_id({"tipo": "cuenta_debito", "banco": "Nu", "cuenta_terminacion": "5678",
                                               "fecha_corte": "2026-09-30"}), "debito-nu-5678-2026-09-30")
        self.assertEqual(estados.dashboard_id({"tipo": "cuenta_debito", "banco": "Nu", "fecha_corte": "2026-09-30"}),
                         "debito-nu-cuenta-2026-09-30")
        self.assertIsNone(estados.dashboard_id({"tipo": "tarjeta_credito", "banco": "Nu", "fecha_corte": "2026-09-30"}))

    def test_autoprueba_lee_carpeta_y_nombre(self):
        f = estados.expected_from_path
        self.assertEqual(f(Path("/x/2026/NU/CREDITO/octubre 2026.pdf")), ("NU", "CREDITO", 2026, 10))
        self.assertEqual(f(Path("/x/2026/Banamex/Credito/10_Octubre_2026_BANAMEX.pdf")), ("BANAMEX", "CREDITO", 2026, 10))
        self.assertEqual(f(Path("/x/NU/DEBITO/2026/09_Septiembre_2026_NU.pdf")), ("NU", "DEBITO", 2026, 9))
        self.assertIsNone(f(Path("/x/Documentos/Bancarios/noviembre 2026.pdf")))


class Temporal(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="estados-prueba-"))
        conf = self.tmp / "conf"
        self.patches = [mock.patch.multiple(
            estados, ARCHIVE=self.tmp / "Estados de cuenta", CONF_DIR=conf,
            QUEUE_FILE=conf / "cola.json", QUEUE_LOCK=conf / "cola.lock", SEND_LOCK=conf / "envio.lock")]
        for p in self.patches:
            p.start()

    def tearDown(self):
        for p in self.patches:
            p.stop()
        import shutil
        shutil.rmtree(self.tmp, ignore_errors=True)

    def pdf(self, name: str, data: bytes) -> Path:
        p = self.tmp / "origen" / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(data)
        return p


class Archivar(Temporal):
    E = Estado("NU", "CREDITO", dt.date(2026, 11, 16))

    def test_copia_sin_tocar_el_original_y_sin_duplicar(self):
        src = self.pdf("noviembre 2026.pdf", b"%PDF-1 uno")
        path, new = estados.store(src, self.E, move=False)
        self.assertTrue(new)
        self.assertTrue(src.exists())
        self.assertEqual(path, estados.ARCHIVE / "NU/CREDITO/2026/11_Noviembre_2026_NU.pdf")
        again, new = estados.store(self.pdf("copia.pdf", b"%PDF-1 uno"), self.E, move=False)
        self.assertEqual((again, new), (path, False))
        otro, new = estados.store(self.pdf("otro.pdf", b"%PDF-1 dos"), self.E, move=False)
        self.assertEqual((otro.name, new), ("11_Noviembre_2026_NU (2).pdf", True))
        igual_al_2, new = estados.store(self.pdf("otro2.pdf", b"%PDF-1 dos"), self.E, move=False)
        self.assertEqual((igual_al_2, new), (otro, False))
        self.assertEqual(sorted(p.name for p in path.parent.iterdir()),
                         ["11_Noviembre_2026_NU (2).pdf", "11_Noviembre_2026_NU.pdf"])

    def test_mover_consume_el_origen(self):
        src = self.pdf(".abc.part", b"%PDF-1 tres")
        path, new = estados.store(src, self.E, move=True)
        self.assertTrue(new and path.exists() and not src.exists())
        dup = self.pdf(".def.part", b"%PDF-1 tres")
        self.assertEqual(estados.store(dup, self.E, move=True), (path, False))
        self.assertFalse(dup.exists())

    def test_ruta_archivada(self):
        p = estados.ARCHIVE / "NU/DEBITO/2026/09_Septiembre_2026_NU (2).pdf"
        self.assertEqual(estados.from_archive_path(p), Estado("NU", "DEBITO", dt.date(2026, 9, 1)))
        self.assertIsNone(estados.from_archive_path(estados.ARCHIVE / "NU/DEBITO/2026/otro.pdf"))


class FakeFinanzas:
    """Un finanzas-dashboard falso: /api/estados/guardados, /api/debito y POST /api/estados."""

    def __init__(self):
        self.saved: set[str] = set()
        self.posts: list[bytes] = []
        self.headers: list[dict[str, str]] = []
        self.pages = 0  # pestañas abiertas en "este equipo"
        self.llegada_pages: int | None = None  # vistas de llegada abiertas (None: dashboard viejo, sin el campo)
        self.avisos: list[dict] = []  # lo recibido en POST /api/estados/avisos
        self.reply: tuple[int, dict] = (200, {"resultados": [{"tipo": "credito", "guardado": "x", "noGuardado": None}]})
        fake = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def send(self, code, data):
                body = json.dumps(data).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/api/estados/paginas":
                    data = {"total": fake.pages, "locales": fake.pages}
                    if fake.llegada_pages is not None:
                        data["llegada"] = fake.llegada_pages
                    return self.send(200, data)
                deb = self.path == "/api/debito"
                self.send(200, {"estados": [{"id": i} for i in fake.saved if i.startswith("debito-") == deb]})

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if self.path == "/api/estados/avisos":
                    fake.avisos.append(json.loads(body))
                    return self.send(200, {"ok": True})
                fake.posts.append(body)
                fake.headers.append({k.lower(): v for k, v in self.headers.items()})
                self.send(*fake.reply)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Enviar(Temporal):
    ANALISIS = {"tipo": "tarjeta_credito", "banco": "Nu", "tarjeta_terminacion": "1234", "fecha_corte": "2026-11-16"}

    def setUp(self):
        super().setUp()
        self.fake = FakeFinanzas()
        e = Estado("NU", "CREDITO", dt.date(2026, 11, 16))
        self.path, _ = estados.store(self.pdf("n.pdf", b"%PDF-1 nov"), e, move=False)
        self.key = estados.enqueue(self.path, e)
        for p in (mock.patch.object(estados, "FINANZAS_URL", self.fake.url),
                  mock.patch.object(estados, "detect_full", return_value=(e, self.ANALISIS))):
            p.start()
            self.patches.append(p)

    def tearDown(self):
        self.fake.close()
        super().tearDown()

    def drain(self) -> dict:
        done = estados.drain(force=True, wait=True)
        self.assertEqual(len(done), 1)
        return done[0]

    def test_enviado(self):
        r = self.drain()
        self.assertEqual(r["estado"], "enviado")
        self.assertEqual(len(self.fake.posts), 1)
        self.assertIn(b'name="archivo"; filename="11_Noviembre_2026_NU.pdf"', self.fake.posts[0])
        self.assertIn(b"%PDF-1 nov", self.fake.posts[0])
        self.assertEqual((self.fake.headers[0]["x-origen"], self.fake.headers[0]["x-lote"]), ("airdrop", "1/1"))
        self.assertEqual(estados.drain(force=True, wait=True), [])  # ya no está pendiente

    def test_lote_dice_cuantos_van_en_la_tanda(self):
        e = Estado("BBVA", "CREDITO", dt.date(2026, 11, 11))
        otro, _ = estados.store(self.pdf("b.pdf", b"%PDF-1 bbva"), e, move=False)
        estados.enqueue(otro, e)
        done = estados.drain(force=True, wait=True)
        self.assertEqual([d["estado"] for d in done], ["enviado", "enviado"])
        self.assertEqual([h["x-lote"] for h in self.fake.headers], ["1/2", "2/2"])

    def test_no_reenvia_lo_que_finanzas_ya_tiene(self):
        self.fake.saved = {"nu-1234-2026-11-16"}
        self.assertEqual(self.drain()["estado"], "ya_estaba")
        self.assertEqual(self.fake.posts, [])  # nunca se reemplaza (borraría las correcciones del modo Debug)

    def test_finanzas_apagado_queda_pendiente(self):
        self.fake.close()
        r = self.drain()
        self.assertEqual((r["estado"], r["nota"]), ("pendiente", "Finanzas no está corriendo"))
        self.assertGreater(r["siguiente"], 0)
        self.assertEqual(estados.drain(force=False, wait=True), [])  # respeta el reintento programado
        self.fake = FakeFinanzas()  # vuelve a estar arriba
        with mock.patch.object(estados, "FINANZAS_URL", self.fake.url):
            self.assertEqual(self.drain()["estado"], "enviado")

    def test_no_guardado_es_definitivo(self):
        self.fake.reply = (200, {"resultados": [{"tipo": "credito", "guardado": None, "noGuardado": "motivo"}]})
        r = self.drain()
        self.assertEqual((r["estado"], r["nota"]), ("no_guardado", "motivo"))
        self.assertEqual(estados.drain(force=True, wait=True), [])

    def test_error_5xx_se_reintenta(self):
        self.fake.reply = (500, {"error": "x"})
        r = self.drain()
        self.assertEqual((r["estado"], r["errores"]), ("pendiente", 1))

    def test_cuando_abre_y_cuando_no(self):
        opened: list[str] = []
        opener = lambda url, env: opened.append(url) or True  # noqa: E731
        env_fn = lambda: {"WAYLAND_DISPLAY": "wayland-0"}  # noqa: E731
        with mock.patch.object(estados, "_opened_at", None), \
             mock.patch.object(estados, "FINANZAS_PAGINA", "http://localhost:3124/#estados"):
            self.fake.pages = 1  # ya hay una página abierta: se actualiza ahí
            self.assertFalse(estados.open_page(env_fn, opener))
            self.fake.pages = 0
            self.assertFalse(estados.open_page(None, opener))  # sin escritorio (o AIRDROP_NOTIFY=0)
            self.assertTrue(estados.open_page(env_fn, opener))
            self.assertFalse(estados.open_page(env_fn, opener))  # recién abierta: aún no se conecta
            self.assertEqual(opened, ["http://localhost:3124/#estados"])
            with mock.patch.object(estados, "_opened_at", None), mock.patch.object(estados, "OPEN_PAGE", False):
                self.assertFalse(estados.open_page(env_fn, opener))  # AIRDROP_FINANZAS_ABRIR=0
            self.fake.close()
            with mock.patch.object(estados, "_opened_at", None):
                self.assertFalse(estados.open_page(env_fn, opener))  # Finanzas apagado: no abrir una página muerta
        self.assertEqual(len(opened), 1)
        self.fake = FakeFinanzas()  # para tearDown

    def test_solo_localhost(self):
        with mock.patch.object(estados, "FINANZAS_URL", "http://192.168.1.10:3124"):
            self.assertIsNone(estados.finanzas_url())
            self.assertEqual(estados.drain(force=True, wait=True), [])
        self.assertEqual(self.fake.posts, [])


ENV = lambda: {"WAYLAND_DISPLAY": "wayland-0"}  # noqa: E731  sesión gráfica simulada


class Llegada(Temporal):
    """Una llegada abre la vista de Finanzas (/?llegada=<id>) si no está abierta, y le avisa qué pasó."""

    E = Estado("NU", "CREDITO", dt.date(2026, 11, 16))
    ANALISIS = {"tipo": "tarjeta_credito", "banco": "Nu", "tarjeta_terminacion": "1234", "fecha_corte": "2026-11-16"}

    def setUp(self):
        super().setUp()
        self.fake = FakeFinanzas()
        self.fake.llegada_pages = 0
        self.opened: list[str] = []
        self.notify = mock.MagicMock()
        for p in (mock.patch.object(estados, "FINANZAS_URL", self.fake.url),
                  mock.patch.object(estados, "FINANZAS_PAGINA", "http://localhost:3124/"),
                  mock.patch.object(estados, "INBOX", self.tmp / "Documentos" / "Bancarios"),
                  mock.patch.object(estados, "detect_full", return_value=(self.E, self.ANALISIS)),
                  mock.patch.object(estados, "_xdg_open", lambda url, env: self.opened.append(url) or True),
                  mock.patch.object(estados, "_opened_at", None),
                  mock.patch.object(estados, "notify", self.notify)):
            p.start()
            self.patches.append(p)
        self.path, _ = estados.store(self.pdf("n.pdf", b"%PDF-1 nov"), self.E, move=False)

    def tearDown(self):
        self.fake.close()
        super().tearDown()

    def inbox_pdf(self, name: str) -> Path:
        p = estados.INBOX / name
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b"%PDF-1 comprobante")
        return p

    def test_llegada_nueva_abre_la_vista_y_avisa_el_resultado(self):
        estados._after_arrival([self.path, self.inbox_pdf("comprobante.pdf")], ENV)
        llegada = self.fake.avisos[0]
        self.assertEqual(llegada["tipo"], "llegada")
        self.assertRegex(llegada["llegada"], r"^\d{10,16}$")
        self.assertEqual(llegada["items"], [{"nombre": "11_Noviembre_2026_NU.pdf", "etiqueta": "NU crédito · nov 2026"}])
        self.assertEqual(llegada["noReconocidos"], ["comprobante.pdf"])
        self.assertEqual(self.opened, [f"http://localhost:3124/?llegada={llegada['llegada']}"])
        self.assertEqual(self.fake.headers[0]["x-llegada"], llegada["llegada"])
        self.assertEqual(self.fake.avisos[1], {"tipo": "resultado", "llegada": llegada["llegada"],
                                               "nombre": "11_Noviembre_2026_NU.pdf", "etiqueta": "NU crédito · nov 2026",
                                               "estado": "enviado", "nota": ""})
        self.assertEqual(len(self.fake.avisos), 2)

    def test_el_mismo_estado_otra_vez_dice_ya_estaba_y_abre_la_vista(self):
        estados._after_arrival([self.path], ENV)
        self.fake.saved = {"nu-1234-2026-11-16"}  # Finanzas ya lo tiene
        estados._opened_at = None  # pasaron más de REOPEN_AFTER s
        estados._after_arrival([self.path], ENV)
        self.assertEqual(len(self.fake.posts), 1)  # no se vuelve a subir (borraría las correcciones del modo Debug)
        segunda = self.fake.avisos[2]["llegada"]
        self.assertEqual(self.fake.avisos[3]["estado"], "ya_estaba")
        self.assertEqual(self.fake.avisos[3]["llegada"], segunda)
        self.assertEqual(self.opened[-1], f"http://localhost:3124/?llegada={segunda}")
        self.assertEqual(len(self.opened), 2)
        ultimo_aviso = self.notify.call_args.args[1]
        self.assertEqual([e["estado"] for e in ultimo_aviso], ["ya_estaba"])

    def test_la_ventana_se_abre_ya_con_la_informacion_lista(self):
        # La ventana se abre DESPUÉS de procesar: Finanzas ya tiene el estado y el resultado ya se avisó.
        visto: dict = {}

        def opener(url, env):
            visto.update(posts=len(self.fake.posts), tipos=[a["tipo"] for a in self.fake.avisos])
            return True

        with mock.patch.object(estados, "_xdg_open", opener):
            estados._after_arrival([self.path], ENV)
        self.assertEqual(visto, {"posts": 1, "tipos": ["llegada", "resultado"]})

    def test_la_segunda_llegada_usa_la_ventana_abierta(self):
        estados._after_arrival([self.path], ENV)
        self.assertEqual(len(self.opened), 1)
        self.fake.pages = 1  # esa ventana ya se conectó a Finanzas
        estados._opened_at = time.monotonic() - 20 * 60  # aunque se haya abierto hace rato
        otro, _ = estados.store(self.pdf("b.pdf", b"%PDF-1 otro"), Estado("BBVA", "CREDITO", dt.date(2026, 11, 11)), move=False)
        estados._after_arrival([otro], ENV)
        self.assertEqual(len(self.opened), 1)
        # La ventana abierta se entera por los avisos: los de la segunda llegada también se mandan.
        self.assertEqual([a["tipo"] for a in self.fake.avisos], ["llegada", "resultado"] * 2)
        self.assertGreaterEqual(int(self.fake.avisos[2]["llegada"]), int(self.fake.avisos[0]["llegada"]))

    def test_tras_reiniciar_el_servicio_tambien_usa_la_ventana_abierta(self):
        self.fake.pages = 1
        estados._opened_at = None
        estados._after_arrival([self.path], ENV)
        self.assertEqual(self.opened, [])

    def test_si_cerraste_la_ventana_la_siguiente_llegada_abre_otra(self):
        estados._after_arrival([self.path], ENV)
        self.fake.pages = 0
        estados._opened_at = time.monotonic() - 30  # ya pasó REOPEN_AFTER
        otro, _ = estados.store(self.pdf("b.pdf", b"%PDF-1 otro"), Estado("BBVA", "CREDITO", dt.date(2026, 11, 11)), move=False)
        estados._after_arrival([otro], ENV)
        self.assertEqual(len(self.opened), 2)

    def test_no_abre_dos_seguidas_aunque_la_primera_no_se_haya_conectado(self):
        estados._after_arrival([self.path], ENV)
        otro, _ = estados.store(self.pdf("b.pdf", b"%PDF-1 otro"), Estado("BBVA", "CREDITO", dt.date(2026, 11, 11)), move=False)
        estados._after_arrival([otro], ENV)
        self.assertEqual(len(self.opened), 1)

    def test_finanzas_apagado_no_abre_ni_truena(self):
        self.fake.close()
        estados._after_arrival([self.path], ENV)
        self.assertEqual(self.opened, [])
        entry = next(iter(estados.queue_items().values()))
        self.assertEqual((entry["estado"], entry["nota"]), ("pendiente", "Finanzas no está corriendo"))
        self.fake = FakeFinanzas()  # para tearDown

    def test_reintentos_sin_llegada_no_mandan_avisos(self):
        estados.enqueue(self.path, self.E)  # p. ej. de antes de esta versión, o de la terminal
        done = estados.drain(force=True, wait=True)
        self.assertEqual([d["estado"] for d in done], ["enviado"])
        self.assertNotIn("x-llegada", self.fake.headers[0])
        self.assertEqual(self.fake.avisos, [])

    def test_sin_estados_reconocidos_no_abre_nada(self):
        estados._after_arrival([self.inbox_pdf("comprobante.pdf")], ENV)
        self.assertEqual((self.opened, self.fake.avisos, self.fake.posts), ([], [], []))

    def test_url_de_la_vista_respeta_query_y_ancla(self):
        self.assertEqual(estados.page_url(None), "http://localhost:3124/")
        with mock.patch.object(estados, "FINANZAS_PAGINA", "http://localhost:3124/?tema=oscuro&llegada=1#estados"):
            self.assertEqual(estados.page_url("1794979200000"),
                             "http://localhost:3124/?tema=oscuro&llegada=1794979200000#estados")


class Navegador(Temporal):
    """La vista se abre en una VENTANA nueva del navegador predeterminado (no una pestaña escondida)."""

    def env(self, exec_line: str) -> dict:
        apps = self.tmp / "share" / "applications"
        apps.mkdir(parents=True)
        (apps / "navegador.desktop").write_text(f"[Desktop Entry]\nName=X\n{exec_line}\n\n[Desktop Action new-window]\nExec=otro\n")
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        for nombre in ("brave", "firefox", "midori"):
            exe = bin_dir / nombre
            exe.write_text("#!/bin/sh\n")
            exe.chmod(0o755)
        return {"XDG_DATA_HOME": str(self.tmp / "share"), "XDG_DATA_DIRS": "/no-existe", "PATH": str(bin_dir)}

    def cmd(self, exec_line: str) -> list[str]:
        resultado = mock.Mock(stdout="navegador.desktop\n")
        with mock.patch.object(estados.subprocess, "run", return_value=resultado):
            return estados._browser_cmd("http://localhost:3124/?llegada=1", self.env(exec_line))

    def test_brave_abre_ventana_nueva(self):
        self.assertEqual(self.cmd("Exec=brave %U"), [str(self.tmp / "bin" / "brave"), "--new-window", "http://localhost:3124/?llegada=1"])

    def test_firefox_tambien(self):
        self.assertEqual(self.cmd("Exec=firefox %u")[1], "--new-window")

    def test_otro_navegador_usa_xdg_open(self):
        self.assertEqual(self.cmd("Exec=midori %U"), ["xdg-open", "http://localhost:3124/?llegada=1"])


if __name__ == "__main__":
    unittest.main()
