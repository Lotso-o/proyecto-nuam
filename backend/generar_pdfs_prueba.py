from dataclasses import dataclass
from pathlib import Path

import pymupdf as fitz


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEMO_PDF_DIR = PROJECT_ROOT / "pdfs_demo"


@dataclass(frozen=True)
class DemoCertificate:
    filename: str
    title: str
    lines: tuple[tuple[str, str], ...]
    footer: str


CERTIFICATES = (
    DemoCertificate(
        filename="01_certificado_chile_ok.pdf",
        title="CERTIFICADO TRIBUTARIO DE DIVIDENDOS Y RETENCIONES",
        lines=(
            ("País", "Chile"),
            ("Emisor", "Bolsa Comercio Santiago / Corredora Andes"),
            ("RUT", "76.543.210-K"),
            ("Periodo Tributario", "2026"),
            ("Tipo de Certificado", "Dividendos y Retenciones"),
            ("Monto Total", "$14.850.000 CLP"),
        ),
        footer="Documento de demostración con información ficticia.",
    ),
    DemoCertificate(
        filename="02_certificado_colombia_ok.pdf",
        title="CERTIFICADO DE INGRESOS POR ENAJENACIÓN",
        lines=(
            ("País", "Colombia"),
            ("Entidad emisora", "Bolsa de Valores de Colombia / Corredora Bogotá"),
            ("NIT", "900.123.456-7"),
            ("Año fiscal", "2026"),
            ("Concepto", "Enajenación de Acciones"),
            ("Total certificado", "$42.300.000 COP"),
        ),
        footer="Certificado de referencia generado exclusivamente para pruebas.",
    ),
    DemoCertificate(
        filename="03_certificado_peru_excepcion.pdf",
        title="CONSTANCIA TRIBUTARIA - COPIA CON DATOS INCOMPLETOS",
        lines=(
            ("País", "Perú"),
            ("Emisor", "Bolsa de Valores de Lima / Corredora Pacífico"),
            ("RUC", "20-1234 (dato parcial)"),
            ("Ejercicio", "2026"),
            ("Tipo de certificado", "Retenciones"),
            ("Monto Total", "Por confirmar"),
        ),
        footer="Ejemplo ambiguo intencional: requiere revisión humana.",
    ),
)


def _insert_text(
    page: fitz.Page,
    point: tuple[float, float],
    text: str,
    *,
    fontsize: float = 10,
    fontname: str = "helv",
    color: tuple[float, float, float] = (0.12, 0.18, 0.24),
) -> None:
    page.insert_text(point, text, fontsize=fontsize, fontname=fontname, color=color)


def _draw_certificate(certificate: DemoCertificate, output_path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=595, height=842)

    page.draw_rect(fitz.Rect(0, 0, 595, 118), color=None, fill=(0.06, 0.14, 0.23))
    page.draw_rect(fitz.Rect(0, 114, 595, 119), color=None, fill=(0.02, 0.55, 0.43))
    page.insert_text((48, 47), "NUAM EXCHANGE  |  IDP / OCR", fontsize=11, fontname="helv", color=(0.68, 0.91, 0.84))
    page.insert_text((48, 83), certificate.title, fontsize=15, fontname="hebo", color=(1, 1, 1))

    page.insert_text((48, 157), "INFORMACIÓN DEL CERTIFICADO", fontsize=9, fontname="hebo", color=(0.02, 0.43, 0.34))
    y = 198
    for label, value in certificate.lines:
        page.insert_text(
            (52, y),
            f"{label}: {value}",
            fontsize=10,
            fontname="helv",
            color=(0.12, 0.18, 0.24),
        )
        page.draw_line((50, y + 10), (545, y + 10), color=(0.88, 0.91, 0.93), width=0.6)
        y += 48

    page.draw_rect(fitz.Rect(48, 540, 547, 603), color=None, fill=(0.94, 0.97, 0.96))
    page.insert_textbox(
        fitz.Rect(63, 552, 530, 592),
        certificate.footer,
        fontsize=10,
        fontname="helv",
        color=(0.28, 0.38, 0.44),
        lineheight=1.4,
    )
    page.insert_text((48, 786), "Documento ficticio para demostración. No válido para fines tributarios.", fontsize=8, fontname="helv", color=(0.48, 0.54, 0.60))
    document.set_metadata(
        {
            "title": certificate.title,
            "author": "Nuam Exchange - Datos de demostración",
            "subject": "Certificado tributario sintético para pruebas IDP/OCR",
        }
    )
    document.save(output_path, garbage=4, deflate=True)
    document.close()


def _draw_sii_certificate(output_path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=842, height=595)
    navy = (0.08, 0.19, 0.31)
    green = (0.0, 0.43, 0.31)
    page.draw_rect(fitz.Rect(0, 0, 842, 96), color=None, fill=navy)
    page.draw_rect(fitz.Rect(0, 92, 842, 97), color=None, fill=green)
    _insert_text(page, (42, 34), "LARRAINVIAL  |  CORREDORES DE BOLSA", fontsize=11, fontname="hebo", color=(1, 1, 1))
    _insert_text(page, (42, 58), "CERTIFICADO N° 70 SII  -  DIVIDENDOS", fontsize=15, fontname="hebo", color=(1, 1, 1))
    _insert_text(page, (42, 126), "Folio: LV-2026-007184", fontsize=9, fontname="hebo")
    _insert_text(page, (300, 126), "Fecha de emisión: 15 de marzo de 2027", fontsize=9)
    _insert_text(page, (42, 151), "Razón social: LarrainVial Corredores de Bolsa S.A.", fontsize=10, fontname="hebo")
    _insert_text(page, (42, 172), "País: Chile", fontsize=9)
    _insert_text(page, (300, 172), "RUT: 96.789.450-3", fontsize=9)
    _insert_text(page, (548, 172), "Período tributario: 2026", fontsize=9)
    _insert_text(page, (42, 194), "Tipo de certificado: Dividendos", fontsize=9)
    _insert_text(page, (42, 228), "DETALLE DE DIVIDENDOS Y CRÉDITOS", fontsize=9, fontname="hebo", color=green)

    table = fitz.Rect(42, 240, 800, 390)
    page.draw_rect(table, color=(0.68, 0.75, 0.79), width=0.8)
    page.draw_rect(fitz.Rect(42, 240, 800, 267), color=None, fill=(0.89, 0.93, 0.94))
    columns = (42, 141, 310, 445, 584, 800)
    headers = ("Mes", "Dividendo Histórico", "Crédito IDPC", "Factor Actualización", "Monto Reajustado CLP")
    for x in columns[1:-1]:
        page.draw_line((x, 240), (x, 390), color=(0.78, 0.83, 0.85), width=0.6)
    for y in (267, 308, 349):
        page.draw_line((42, y), (800, y), color=(0.78, 0.83, 0.85), width=0.6)
    for index, header in enumerate(headers):
        page.insert_textbox(
            fitz.Rect(columns[index] + 5, 245, columns[index + 1] - 4, 263),
            header,
            fontsize=7.6,
            fontname="hebo",
            color=navy,
            align=0,
        )
    rows = (
        ("Enero", "$1.500.000", "$300.000", "1,012", "$1.518.000"),
        ("Abril", "$1.600.000", "$320.000", "1,008", "$1.613.000"),
        ("Agosto", "$1.700.000", "$340.000", "1,011", "$1.719.000"),
    )
    for row_index, row in enumerate(rows):
        top = 277 + row_index * 41
        for index, value in enumerate(row):
            page.insert_textbox(
                fitz.Rect(columns[index] + 5, top, columns[index + 1] - 4, top + 20),
                value,
                fontsize=8,
                color=(0.12, 0.18, 0.24),
            )
    _insert_text(page, (42, 426), "Monto total reajustado CLP: $4.850.000", fontsize=11, fontname="hebo", color=green)
    _insert_text(page, (42, 451), "Crédito por Impuesto de Primera Categoría (IDPC) informado: $960.000", fontsize=8)
    _insert_text(page, (42, 474), "Certificación emitida para fines informativos del año tributario 2026.", fontsize=8)
    _insert_text(page, (42, 555), "Documento ficticio para demostración. No válido para fines tributarios.", fontsize=7, color=(0.48, 0.54, 0.60))
    document.set_metadata({"title": "Certificado N° 70 SII - Dividendos", "author": "LarrainVial Corredores de Bolsa S.A."})
    document.save(output_path, garbage=4, deflate=True)
    document.close()


def _draw_dian_letter(output_path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=612, height=792)
    blue = (0.07, 0.23, 0.39)
    page.draw_rect(fitz.Rect(0, 0, 612, 112), color=None, fill=blue)
    page.draw_rect(fitz.Rect(0, 108, 612, 113), color=None, fill=(0.82, 0.57, 0.18))
    _insert_text(page, (48, 42), "VALORES BANCOLOMBIA", fontsize=16, fontname="hebo", color=(1, 1, 1))
    _insert_text(page, (48, 66), "Comisionista de Bolsa  |  Bogotá D.C.", fontsize=10, color=(0.91, 0.94, 0.97))
    _insert_text(page, (48, 91), "Certificación tributaria conforme al Art. 381 del Estatuto Tributario", fontsize=8, color=(0.91, 0.94, 0.97))
    _insert_text(page, (48, 151), "Bogotá D.C., 18 de marzo de 2027", fontsize=9)
    _insert_text(page, (48, 185), "A QUIEN INTERESE", fontsize=10, fontname="hebo", color=blue)
    _insert_text(page, (48, 220), "CERTIFICADO DE RETENCIONES EN LA FUENTE", fontsize=13, fontname="hebo", color=blue)
    _insert_text(page, (48, 255), "Emisor: Valores Bancolombia S.A.", fontsize=10, fontname="hebo")
    _insert_text(page, (48, 276), "Valores Bancolombia S.A. Comisionista de Bolsa, con domicilio en Bogotá D.C.,")
    _insert_text(page, (48, 294), "certifica que practicó retención en la fuente a título de renta durante el año")
    _insert_text(page, (48, 312), "gravable 2026 bajo el NIT 890.903.938-8, conforme al Art. 381 del Estatuto")
    _insert_text(page, (48, 330), "Tributario, por concepto de Retenciones sobre rendimientos financieros por valor total de")
    _insert_text(page, (48, 348), "$124.500.000 COP, según los registros tributarios del período informado.")
    _insert_text(page, (48, 430), "Resumen de la certificación", fontsize=10, fontname="hebo", color=blue)
    page.draw_line((48, 439), (564, 439), color=(0.82, 0.57, 0.18), width=1.2)
    _insert_text(page, (48, 464), "País: Colombia", fontsize=9)
    _insert_text(page, (48, 485), "Año gravable: 2026", fontsize=9)
    _insert_text(page, (48, 506), "Tipo de certificado: Retenciones", fontsize=9)
    _insert_text(page, (48, 527), "Normativa aplicable: Art. 381 Estatuto Tributario", fontsize=9)
    page.draw_rect(fitz.Rect(48, 575, 564, 638), color=None, fill=(0.95, 0.96, 0.97))
    _insert_text(page, (62, 600), "Documento de demostración. Información sintética para pruebas IDP/OCR.", fontsize=8, color=blue)
    _insert_text(page, (48, 750), "Documento ficticio para demostración. No válido para fines tributarios.", fontsize=7, color=(0.48, 0.54, 0.60))
    document.set_metadata({"title": "Certificado de retenciones - Año gravable 2026", "author": "Valores Bancolombia S.A."})
    document.save(output_path, garbage=4, deflate=True)
    document.close()


def _draw_sunat_receipt(output_path: Path) -> None:
    document = fitz.open()
    page = document.new_page(width=842, height=420)
    dark = (0.16, 0.20, 0.28)
    orange = (0.86, 0.38, 0.13)
    page.draw_rect(fitz.Rect(0, 0, 842, 82), color=None, fill=dark)
    page.draw_rect(fitz.Rect(0, 78, 842, 83), color=None, fill=orange)
    _insert_text(page, (35, 35), "CREDICORP CAPITAL BOLSA S.A.", fontsize=14, fontname="hebo", color=(1, 1, 1))
    _insert_text(page, (35, 59), "CONSTANCIA DE RETENCIÓN  |  COMPROBANTE SUNAT", fontsize=9, color=(0.93, 0.94, 0.96))
    _insert_text(page, (570, 37), "OP-BVL-9921", fontsize=12, fontname="hebo", color=(1, 1, 1))
    _insert_text(page, (570, 59), "Moneda: PEN", fontsize=9, color=(0.93, 0.94, 0.96))
    page.draw_rect(fitz.Rect(25, 103, 817, 335), color=(0.75, 0.76, 0.78), width=0.8)
    page.draw_line((421, 103), (421, 335), color=(0.82, 0.82, 0.82), width=0.7)
    page.draw_line((25, 163), (817, 163), color=(0.82, 0.82, 0.82), width=0.7)
    page.draw_line((25, 220), (817, 220), color=(0.82, 0.82, 0.82), width=0.7)
    page.draw_line((25, 277), (817, 277), color=(0.82, 0.82, 0.82), width=0.7)
    _insert_text(page, (45, 132), "Ejercicio Fiscal: 2026", fontsize=10, fontname="hebo")
    _insert_text(page, (450, 132), "RUC: 20100130204", fontsize=10, fontname="hebo")
    _insert_text(page, (45, 190), "Concepto: Dividendos", fontsize=10)
    _insert_text(page, (450, 190), "Titular: Registro de inversión", fontsize=9)
    _insert_text(page, (45, 247), "Entidad: Credicorp Capital Bolsa S.A.", fontsize=9)
    _insert_text(page, (450, 247), "País: Perú", fontsize=10)
    _insert_text(page, (45, 304), "Fecha de operación: 28/02/2027", fontsize=9)
    _insert_text(page, (450, 304), "Importe Neto Retenido: S/ [ILEGIBLE - REVISAR]", fontsize=9, fontname="hebo", color=orange)
    page.draw_rect(fitz.Rect(25, 350, 817, 388), color=None, fill=(0.97, 0.94, 0.90))
    _insert_text(page, (40, 374), "Comprobante de demostración con campo de importe ilegible. Requiere revisión en el panel de excepciones.", fontsize=8, color=dark)
    document.set_metadata({"title": "Comprobante SUNAT - OP-BVL-9921", "author": "Credicorp Capital Bolsa S.A."})
    document.save(output_path, garbage=4, deflate=True)
    document.close()


COMPLEX_CERTIFICATES = {
    "04_chile_formato_tabla_sii.pdf": _draw_sii_certificate,
    "05_colombia_formato_carta_dian.pdf": _draw_dian_letter,
    "06_peru_boleta_incompleta_excepcion.pdf": _draw_sunat_receipt,
}


def generate_pdfs(output_dir: Path | None = None) -> list[Path]:
    destination = output_dir or DEMO_PDF_DIR
    destination.mkdir(parents=True, exist_ok=True)
    generated_paths = []
    for certificate in CERTIFICATES:
        output_path = destination / certificate.filename
        if not output_path.exists():
            _draw_certificate(certificate, output_path)
        generated_paths.append(output_path)
    for filename, draw in COMPLEX_CERTIFICATES.items():
        output_path = destination / filename
        draw(output_path)
        generated_paths.append(output_path)
    return generated_paths


def main() -> None:
    for pdf_path in generate_pdfs():
        print(f"PDF de prueba generado: {pdf_path}")


if __name__ == "__main__":
    main()
