"""Organizador de AirDrop Web: decide en qué carpeta va cada archivo que llega.

  Fotos y videos/                    fotos, capturas y videos
  Documentos/<tipo>/                 PDF, Word, Excel, texto…, separados por tema:
      Bancarios, Facturas, Escolares, Trabajo, Salud, Personales, Otros
  Audio/                             notas de voz, música
  Otros/                             todo lo demás (zip, apps, scripts…)

El tema de un documento se deduce con palabras clave en el nombre del archivo (pesan más)
y en su texto (PDF con pdftotext, Word/Excel/PowerPoint/LibreOffice leyendo el XML interno,
texto plano directo). Una foto cuyo nombre indica claramente un documento ("INE frente.jpg",
"comprobante SPEI.png") se archiva como documento. Sin dependencias: solo la librería estándar.
"""
from __future__ import annotations

import os
import re
import shutil
import subprocess
import unicodedata
import zipfile
from collections import Counter
from pathlib import Path

MEDIA = "Fotos y videos"
DOCS = "Documentos"
AUDIO = "Audio"
OTHER = "Otros"
UNSORTED_DOCS = "Otros"  # Documentos/Otros: no se pudo deducir el tema

IMAGE_EXT = {".jpg", ".jpeg", ".png", ".heic", ".heif", ".gif", ".webp", ".avif", ".dng", ".tif", ".tiff", ".bmp"}
VIDEO_EXT = {".mov", ".mp4", ".m4v", ".3gp", ".avi", ".mkv", ".webm"}
AUDIO_EXT = {".m4a", ".mp3", ".wav", ".aac", ".ogg", ".opus", ".flac", ".amr", ".caf"}
OOXML = {".docx": ("word/document.xml",), ".xlsx": ("xl/sharedStrings.xml",),
         ".pptx": tuple(f"ppt/slides/slide{i}.xml" for i in range(1, 6))}
ODF_EXT = {".odt", ".ods", ".odp"}
TEXT_EXT = {".txt", ".md", ".csv", ".tsv", ".xml", ".json", ".rtf"}
DOC_EXT = ({".pdf", ".doc", ".xls", ".ppt", ".pages", ".numbers", ".key", ".epub"}
           | set(OOXML) | ODF_EXT | TEXT_EXT)

# Lo único que "Ver" abre en su app: tipos que van a un visor, nunca algo ejecutable
# (.sh, .desktop, .AppImage…), ni HTML/SVG (correrían JavaScript en el navegador).
SAFE_TO_OPEN = (IMAGE_EXT | VIDEO_EXT | AUDIO_EXT | {".pdf", ".txt", ".md", ".csv", ".epub"}
                | {".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx"} | ODF_EXT)

STRONG, WEAK = 3, 1   # peso de cada palabra clave
NAME_FACTOR = 3       # una palabra en el nombre del archivo vale el triple que en el texto
MIN_SCORE = 3         # puntaje mínimo para decidir un tema
TEXT_LIMIT = 60_000   # caracteres del documento que se analizan (basta con el principio)

# Palabras clave sin acentos y en minúsculas (el texto se normaliza igual antes de comparar).
TOPICS: dict[str, dict[int, list[str]]] = {
    "Bancarios": {
        STRONG: ["estado de cuenta", "edo de cuenta", "edo cta", "clabe", "spei",
                 "comprobante de transferencia", "transferencia electronica", "comprobante de pago",
                 "numero de cuenta", "no de cuenta", "tarjeta de credito", "tarjeta de debito",
                 "fecha de corte", "pago minimo", "cuenta de ahorro", "bank statement"],
        WEAK: ["banco", "bancario", "bancaria", "bbva", "bancomer", "banorte", "santander", "banamex",
               "citibanamex", "hsbc", "scotiabank", "inbursa", "banco azteca", "bancoppel", "banregio",
               "afirme", "banbajio", "nu mexico", "nubank", "mercado pago", "hey banco", "spin", "stori",
               "klar", "paypal", "transferencia", "deposito", "retiro", "saldo", "movimientos",
               "prestamo", "hipoteca", "intereses", "beneficiario", "cuenta destino", "cuenta origen",
               "cajero", "sucursal", "credito"],
    },
    "Facturas": {
        STRONG: ["factura", "facturas", "cfdi", "folio fiscal", "comprobante fiscal",
                 "constancia de situacion fiscal", "declaracion anual", "regimen fiscal", "uso del cfdi",
                 "timbre fiscal", "sello digital del sat", "nota de credito", "invoice"],
        WEAK: ["sat", "rfc", "iva", "isr", "subtotal", "emisor", "receptor", "importe", "total a pagar",
               "ticket", "recibo", "forma de pago", "metodo de pago", "clave sat"],
    },
    "Escolares": {
        STRONG: ["kardex", "boleta", "calificaciones", "constancia de estudios", "certificado de estudios",
                 "historial academico", "tarea", "tareas", "semestre", "cuatrimestre", "universidad",
                 "tesis", "matricula", "reporte de practica", "plan de estudios", "temario", "syllabus",
                 "cedula profesional", "titulo profesional", "servicio social", "homework", "assignment"],
        WEAK: ["examen", "escuela", "colegio", "preparatoria", "bachillerato", "secundaria", "primaria",
               "facultad", "instituto", "tecnologico", "unam", "ipn", "uam", "udg", "uanl", "itesm",
               "alumno", "alumna", "estudiante", "profesor", "profesora", "maestro", "maestra", "docente",
               "materia", "asignatura", "clase", "curso", "parcial", "apuntes", "ejercicios",
               "proyecto final", "ensayo", "exposicion", "bibliografia", "inscripcion", "reinscripcion",
               "horario", "carrera", "licenciatura", "ingenieria", "maestria", "doctorado", "beca",
               "calculo", "algebra", "fisica", "quimica", "programacion", "practica", "laboratorio",
               "exam", "quiz", "lecture", "university", "school"],
    },
    "Trabajo": {
        STRONG: ["recibo de nomina", "nomina", "contrato laboral", "contrato individual de trabajo",
                 "curriculum", "curriculum vitae", "cv", "carta oferta", "oferta laboral", "minuta",
                 "cotizacion", "propuesta comercial", "orden de compra", "finiquito", "infonavit",
                 "evaluacion de desempeno", "resume"],
        WEAK: ["empresa", "empleado", "empleador", "patron", "puesto", "salario", "sueldo", "jefe",
               "cliente", "clientes", "proveedor", "reunion", "junta", "presupuesto", "entregable",
               "informe", "proyecto", "vacaciones", "imss", "meeting", "client", "deadline"],
    },
    "Salud": {
        STRONG: ["receta", "receta medica", "diagnostico", "resultados de laboratorio", "analisis clinicos",
                 "estudios de laboratorio", "biometria hematica", "quimica sanguinea", "radiografia",
                 "ultrasonido", "tomografia", "resonancia magnetica", "historia clinica",
                 "expediente clinico", "certificado medico", "examen medico", "incapacidad",
                 "cartilla de vacunacion", "gastos medicos"],
        WEAK: ["medico", "medica", "doctor", "hospital", "clinica", "consultorio", "paciente", "consulta",
               "tratamiento", "farmacia", "medicamento", "sintomas", "issste", "imss", "vacuna",
               "glucosa", "colesterol", "presion arterial", "dentista", "dental", "psicologo",
               "terapia", "salud", "laboratorio"],
    },
    "Personales": {
        STRONG: ["ine", "credencial para votar", "credencial de elector", "curp", "acta de nacimiento",
                 "acta de matrimonio", "pasaporte", "licencia de conducir", "comprobante de domicilio",
                 "identificacion oficial", "cartilla militar", "visa", "escrituras", "testamento",
                 "poder notarial", "contrato de arrendamiento", "contrato de renta", "passport"],
        WEAK: ["cfe", "telmex", "izzi", "totalplay", "megacable", "recibo de luz", "recibo de agua",
               "predial", "tenencia", "refrendo", "tarjeta de circulacion", "poliza", "seguro de auto",
               "boleto", "reservacion", "vuelo", "itinerario", "hotel", "domicilio", "fecha de nacimiento",
               "estado civil", "nacionalidad", "personal", "personales", "familia"],
    },
}


def _norm(text: str) -> str:
    """minúsculas, sin acentos, solo letras y números separados por un espacio."""
    text = unicodedata.normalize("NFKD", text.lower())
    text = "".join(c for c in text if not unicodedata.combining(c))
    return " " + re.sub(r"[^a-z0-9]+", " ", text).strip() + " "


def _compile() -> dict[str, tuple[re.Pattern, dict[str, int]]]:
    compiled = {}
    for topic, tiers in TOPICS.items():
        weights = {_norm(kw).strip(): w for w, kws in tiers.items() for kw in kws}
        alts = sorted(weights, key=len, reverse=True)  # frases largas antes que sus palabras sueltas
        pattern = re.compile(r"(?<= )(" + "|".join(map(re.escape, alts)) + r")(?= )")
        compiled[topic] = (pattern, weights)
    return compiled


PATTERNS = _compile()


def _hits(text: str) -> dict[str, Counter]:
    """Palabras clave encontradas por tema, con cuántas veces aparece cada una."""
    return {topic: Counter(pattern.findall(text)) for topic, (pattern, _) in PATTERNS.items()}


def topic_scores(name: str, text: str = "") -> dict[str, int]:
    stem = os.path.splitext(name)[0]
    in_name, in_text = _hits(_norm(stem)), _hits(_norm(text[:TEXT_LIMIT]) if text else " ")
    scores = {}
    for topic, (_, weights) in PATTERNS.items():
        score = sum(weights[kw] * NAME_FACTOR for kw in in_name[topic])
        score += sum(weights[kw] * min(n, 3) for kw, n in in_text[topic].items())
        scores[topic] = score
    return scores


def pick_topic(scores: dict[str, int]) -> str | None:
    ranked = sorted(scores.items(), key=lambda kv: kv[1], reverse=True)
    best, score = ranked[0]
    if score < MIN_SCORE or (len(ranked) > 1 and ranked[1][1] == score):
        return None  # poca evidencia o empate: mejor no adivinar
    return best


# ------------------------------------------------------------ texto del documento

def _strip_xml(data: bytes) -> str:
    text = data.decode("utf-8", "ignore")
    text = re.sub(r"</(w:p|a:p|text:p|text:h|si|row)>", "\n", text)
    return re.sub(r"<[^>]+>", " ", text)


def _zip_text(path: Path, members: tuple[str, ...]) -> str:
    parts = []
    with zipfile.ZipFile(path) as z:
        names = set(z.namelist())
        for member in members:
            if member in names:
                with z.open(member) as fh:
                    parts.append(_strip_xml(fh.read(4 << 20)))  # tope: evita bombas zip
    return "\n".join(parts)


def extract_text(path: Path, ext: str) -> str:
    """Texto del principio del documento ("" si no se puede leer)."""
    try:
        if ext == ".pdf":
            if not shutil.which("pdftotext"):
                return ""
            out = subprocess.run(["pdftotext", "-l", "3", "-enc", "UTF-8", "-q", str(path), "-"],
                                 capture_output=True, timeout=10)
            return out.stdout.decode("utf-8", "ignore")
        if ext in OOXML:
            return _zip_text(path, OOXML[ext])
        if ext in ODF_EXT:
            return _zip_text(path, ("content.xml",))
        if ext in TEXT_EXT:
            with open(path, "rb") as fh:  # en .xml también cuentan las etiquetas (cfdi:Comprobante)
                return fh.read(256 << 10).decode("utf-8", "ignore")
    except (OSError, ValueError, zipfile.BadZipFile, subprocess.SubprocessError):
        pass
    return ""


# ------------------------------------------------------------------ clasificar

def classify(path: Path, name: str) -> Path:
    """Carpeta relativa (dentro de la carpeta de recibidos) para un archivo ya descargado.

    path es el archivo en disco (puede tener otro nombre, p. ej. el .part temporal);
    name es el nombre final, de donde sale la extensión.
    """
    ext = os.path.splitext(name)[1].lower()
    if ext in IMAGE_EXT:
        topic = pick_topic(topic_scores(name))  # ¿foto de un documento? solo por el nombre
        return Path(DOCS, topic) if topic else Path(MEDIA)
    if ext in VIDEO_EXT:
        return Path(MEDIA)
    if ext in AUDIO_EXT:
        return Path(AUDIO)
    if ext in DOC_EXT:
        topic = pick_topic(topic_scores(name, extract_text(path, ext)))
        return Path(DOCS, topic or UNSORTED_DOCS)
    return Path(OTHER)


def safe_to_open(path: Path) -> bool:
    return path.suffix.lower() in SAFE_TO_OPEN


if __name__ == "__main__":  # prueba rápida: python3 organizer.py archivo1 archivo2 …
    import sys
    for arg in sys.argv[1:]:
        p = Path(arg)
        scores = {k: v for k, v in topic_scores(p.name, extract_text(p, p.suffix.lower())).items() if v}
        print(f"{classify(p, p.name)}/{p.name}   {scores or ''}")
