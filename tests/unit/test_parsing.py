import io
from pathlib import Path

import pytest
from docx import Document as DocxDocument
from docx.oxml import parse_xml
from docx.oxml.ns import nsdecls
from pypdf import PdfReader, PdfWriter

from app.services.parsing import ParsingError, detect_file_type, parse_document
from tests.builders import build_docx, build_pdf

FIXTURES = Path(__file__).parent.parent / "fixtures"


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("tema.pdf", "pdf"),
        ("Tema.DOCX", "docx"),
        ("notas.md", "markdown"),
        ("notas.markdown", "markdown"),
        ("foto.png", None),
        ("sin-extension", None),
    ],
)
def test_file_type_comes_from_the_extension(name: str, expected: str | None) -> None:
    assert detect_file_type(name) == expected


def test_pdf_has_one_section_per_page_labelled_by_page() -> None:
    content = build_pdf(["Primera pagina sobre ecuaciones", "Segunda pagina"])

    parsed = parse_document("pdf", content)

    assert parsed.page_count == 2
    assert [s.location_label for s in parsed.sections] == ["p. 1", "p. 2"]
    assert [s.section for s in parsed.sections] == ["1", "2"]
    assert "ecuaciones" in parsed.sections[0].text


BODY = 10.0
TITLE = 16.0


def _labels(content: bytes) -> list[tuple[str, str]]:
    return [
        (s.section, s.location_label) for s in parse_document("pdf", content).sections
    ]


def test_pdf_sections_follow_its_outline() -> None:
    content = build_pdf(
        [
            [
                (BODY, "Ecuaciones lineales"),
                (BODY, "Una ecuacion lineal tiene grado uno."),
            ],
            [(BODY, "Mas ejemplos de ecuaciones.")],
            [(BODY, "Sistemas"), (BODY, "Dos ecuaciones con dos incognitas.")],
        ],
        outline=[("Ecuaciones lineales", 0), ("Sistemas", 2)],
    )

    assert _labels(content) == [
        ("Ecuaciones lineales", "§ Ecuaciones lineales, p. 1"),
        ("Ecuaciones lineales", "§ Ecuaciones lineales, p. 2"),
        ("Sistemas", "§ Sistemas, p. 3"),
    ]


def test_pdf_outline_under_a_single_title_uses_the_next_level() -> None:
    content = build_pdf(
        [[(BODY, "Libro")], [(BODY, "Capitulo uno")], [(BODY, "Capitulo dos")]],
    )
    reader = PdfReader(io.BytesIO(content))
    writer = PdfWriter(clone_from=reader)
    book = writer.add_outline_item(title="Libro", page_number=0)
    writer.add_outline_item(title="Capitulo uno", page_number=1, parent=book)
    writer.add_outline_item(title="Capitulo dos", page_number=2, parent=book)
    out = io.BytesIO()
    writer.write(out)

    assert [name for name, _ in _labels(out.getvalue())] == [
        "Inicio",
        "Capitulo uno",
        "Capitulo dos",
    ]


def test_pdf_sections_follow_headings_set_larger_than_the_body() -> None:
    content = build_pdf(
        [
            [(BODY, "Texto antes del primer titulo.")],
            [
                (TITLE, "Fracciones"),
                (BODY, "Una fraccion representa partes de un todo."),
            ],
            [
                (BODY, "Fracciones equivalentes."),
                (TITLE, "Decimales"),
                (BODY, "Un decimal."),
            ],
        ]
    )

    parsed = parse_document("pdf", content)

    assert [(s.section, s.location_label) for s in parsed.sections] == [
        ("Inicio", "§ Inicio, p. 1"),
        ("Fracciones", "§ Fracciones, p. 2"),
        ("Fracciones", "§ Fracciones, p. 3"),
        ("Decimales", "§ Decimales, p. 3"),
    ]
    # A section that starts mid-page leaves the text above it to the previous one.
    assert parsed.sections[2].text == "Fracciones equivalentes."
    assert parsed.sections[3].text == "Decimales\nUn decimal."
    assert parsed.page_count == 3


def test_pdf_heading_over_two_lines_is_one_heading() -> None:
    body = (BODY, "Una ecuacion de primer grado tiene la incognita elevada a uno.")
    content = build_pdf(
        [
            [(TITLE, "Ecuaciones de primer grado"), (TITLE, "con una incognita"), body],
            [(TITLE, "Sistemas"), body, body],
        ]
    )

    assert _labels(content)[0][0] == "Ecuaciones de primer grado con una incognita"


def test_pdf_repeated_headings_are_numbered() -> None:
    content = build_pdf(
        [
            [(TITLE, "Ejercicios"), (BODY, "Primeros ejercicios.")],
            [(TITLE, "Teoria"), (BODY, "Explicacion.")],
            [(TITLE, "Ejercicios"), (BODY, "Mas ejercicios.")],
        ]
    )

    assert [name for name, _ in _labels(content)] == [
        "Ejercicios",
        "Teoria",
        "Ejercicios (2)",
    ]


def test_pdf_running_header_is_not_a_heading() -> None:
    header = (TITLE, "Matematicas 3 ESO")
    content = build_pdf(
        [
            [header, (BODY, "Primera pagina.")],
            [header, (BODY, "Segunda pagina.")],
            [header, (BODY, "Tercera pagina.")],
        ]
    )

    assert [name for name, _ in _labels(content)] == ["1", "2", "3"]


def test_pdf_with_one_larger_line_keeps_its_pages() -> None:
    # A cover title is not a structure: two headings are needed.
    content = build_pdf(
        [[(TITLE, "Portada"), (BODY, "Texto.")], [(BODY, "Mas texto.")]]
    )

    assert _labels(content) == [("1", "p. 1"), ("2", "p. 2")]


def test_markdown_sections_follow_headings() -> None:
    content = (FIXTURES / "ecuaciones.md").read_bytes()

    parsed = parse_document("markdown", content)

    labels = [s.location_label for s in parsed.sections]
    assert labels == [
        "§ Tema 3: Ecuaciones de primer grado",
        "§ 3.1 Transponer términos",
        "§ 3.2 Despejar la incógnita",
        "§ 3.3 Quitar paréntesis",
    ]
    assert parsed.page_count == 4
    assert "se resta 3" in parsed.sections[1].text


def test_docx_sections_follow_heading_styles() -> None:
    content = build_docx(
        [
            ("", "Texto previo al primer título."),
            ("Heading 1", "Fracciones"),
            ("", "Una fracción representa partes de un todo."),
            ("Heading 2", "Suma de fracciones"),
            ("", "Se busca un denominador común."),
        ]
    )

    parsed = parse_document("docx", content)

    assert [s.section for s in parsed.sections] == [
        "Inicio",
        "Fracciones",
        "Suma de fracciones",
    ]
    assert parsed.sections[2].text == "Se busca un denominador común."


def test_document_without_text_is_rejected() -> None:
    with pytest.raises(ParsingError) as error:
        parse_document("markdown", b"   \n\n")
    assert error.value.reason == "no_readable_text"


@pytest.mark.parametrize("file_type", ["pdf", "docx"])
def test_corrupt_binary_files_are_unsupported(file_type: str) -> None:
    with pytest.raises(ParsingError) as error:
        parse_document(file_type, b"this is not a real file")
    assert error.value.reason == "unsupported_format"


def _docx(document) -> bytes:
    out = io.BytesIO()
    document.save(out)
    return out.getvalue()


def test_docx_tables_are_read_in_place_row_by_row() -> None:
    document = DocxDocument()
    document.add_heading("Verbos", level=1)
    document.add_paragraph("Antes de la tabla.")
    table = document.add_table(rows=2, cols=2)
    for row, texts in zip(
        table.rows, [("Infinitivo", "Pasado"), ("go", "went")], strict=True
    ):
        for cell, text in zip(row.cells, texts, strict=True):
            cell.text = text
    document.add_paragraph("Después de la tabla.")

    [section] = parse_document("docx", _docx(document)).sections

    assert section.text == (
        "Antes de la tabla.\n\nInfinitivo | Pasado\n\ngo | went\n\nDespués de la tabla."
    )


def test_docx_merged_cells_appear_once() -> None:
    document = DocxDocument()
    table = document.add_table(rows=3, cols=3)
    for i, row in enumerate(table.rows):
        for j, cell in enumerate(row.cells):
            cell.text = "" if (i, j) in {(0, 1), (0, 2), (2, 0)} else f"{i}{j}"
    table.cell(0, 0).merge(table.cell(0, 2))
    table.cell(1, 0).merge(table.cell(2, 0))

    [section] = parse_document("docx", _docx(document)).sections

    assert section.text == "00\n\n10 | 11 | 12\n\n | 21 | 22"


def test_docx_boxed_text_and_nested_tables_are_read() -> None:
    document = DocxDocument()
    box = document.add_table(rows=1, cols=1).cell(0, 0)
    box.text = "Definición"
    box.add_paragraph("Una fracción es una parte.")
    inner = document.add_table(rows=1, cols=2)
    inner.cell(0, 0).text = "a"
    inner.cell(0, 1).add_table(rows=1, cols=1).cell(0, 0).text = "dentro"

    [section] = parse_document("docx", _docx(document)).sections

    assert section.text == "Definición\n\nUna fracción es una parte.\n\na | dentro"


def _run(text: str) -> str:
    return f"<m:r><m:t>{text}</m:t></m:r>"


def _equation(body: str):
    return parse_xml(f"<m:oMath {nsdecls('m')}>{body}</m:oMath>")


def _part(name: str, body: str) -> str:
    return f"<m:{name}>{body}</m:{name}>"


HALF = _part("f", _part("num", _run("1")) + _part("den", _run("2")))
SQUARE = _part("sSup", _part("e", _run("x")) + _part("sup", _run("2")))


@pytest.mark.parametrize(
    ("body", "expected"),
    [
        (_run("x") + _run("=3"), "x=3"),
        # Not "31/2": three and a half.
        (_run("3") + HALF, "3(1/2)"),
        (
            _part("f", _part("num", _run("a+b")) + _part("den", _run("2c"))),
            "((a+b)/(2c))",
        ),
        (SQUARE + _run("+1"), "x^2+1"),
        (
            _part("sSup", _part("e", _run("e")) + _part("sup", _run("-x"))),
            "e^(-x)",
        ),
        (_part("sSub", _part("e", _run("v")) + _part("sub", _run("0"))), "v_0"),
        (
            _part(
                "sSubSup",
                _part("e", _run("x"))
                + _part("sub", _run("i"))
                + _part("sup", _run("2")),
            ),
            "x_i^2",
        ),
        (
            _part(
                "sPre",
                _part("sub", _run("6"))
                + _part("sup", _run("14"))
                + _part("e", _run("C")),
            ),
            "_6^14 C",
        ),
        (_part("rad", "<m:deg/>" + _part("e", SQUARE + _run("+1"))), "√(x^2+1)"),
        (_part("rad", _part("deg", _run("3")) + _part("e", _run("8"))), "√[3](8)"),
        (
            _part(
                "d",
                _part("dPr", '<m:begChr m:val="|"/><m:endChr m:val="|"/>')
                + _part("e", _run("x")),
            ),
            "|x|",
        ),
        (_part("d", _part("e", _run("a")) + _part("e", _run("b"))), "(a|b)"),
        (
            _part(
                "nary",
                _part("naryPr", '<m:chr m:val="∑"/>')
                + _part("sub", _run("i=1"))
                + _part("sup", _run("n"))
                + _part("e", _run("i")),
            ),
            "∑_(i=1)^n i",
        ),
        (_part("nary", "<m:sub/><m:sup/>" + _part("e", _run("xdx"))), "∫ xdx"),
        (_part("func", _part("fName", _run("sin")) + _part("e", _run("x"))), "sin x"),
        (
            _part("limLow", _part("e", _run("lim")) + _part("lim", _run("x→0"))),
            "lim_(x→0)",
        ),
        (
            _part("acc", _part("accPr", '<m:chr m:val="⃗"/>') + _part("e", _run("v"))),
            "v⃗",
        ),
        (
            _part(
                "m",
                _part("mr", _part("e", _run("1")) + _part("e", _run("2")))
                + _part("mr", _part("e", _run("3")) + _part("e", _run("4"))),
            ),
            "[1, 2; 3, 4]",
        ),
        (
            _part("eqArr", _part("e", _run("x+y=1")) + _part("e", _run("x-y=3"))),
            "x+y=1; x-y=3",
        ),
    ],
)
def test_docx_equations_are_written_in_line(body: str, expected: str) -> None:
    document = DocxDocument()
    paragraph = document.add_paragraph("Sea ")
    paragraph._p.append(_equation(body))
    paragraph.add_run(" siempre.")

    [section] = parse_document("docx", _docx(document)).sections

    assert section.text == f"Sea {expected} siempre."


def test_docx_equations_on_their_own_line_and_in_tables_are_kept() -> None:
    document = DocxDocument()
    display = parse_xml(f"<m:oMathPara {nsdecls('m')}/>")
    display.append(_equation(SQUARE + _run("=4")))
    document.add_paragraph()._p.append(display)
    table = document.add_table(rows=1, cols=2)
    table.cell(0, 0).text = "Mitad"
    table.cell(0, 1).paragraphs[0]._p.append(_equation(HALF))

    [section] = parse_document("docx", _docx(document)).sections

    assert section.text == "x^2=4\n\nMitad | (1/2)"


REPEATED = ["Tema 1", "Ejercicios", "Tema 2", "Ejercicios", "Inicio"]


@pytest.mark.parametrize("file_type", ["docx", "markdown"])
def test_repeated_headings_are_numbered(file_type: str) -> None:
    if file_type == "docx":
        blocks = [("", "Previo.")]
        for heading in REPEATED:
            blocks += [("Heading 1", heading), ("", f"Texto de {heading}.")]
        content = build_docx(blocks)
    else:
        content = (
            b"Previo.\n\n"
            + "\n\n".join(
                f"# {heading}\n\nTexto de {heading}." for heading in REPEATED
            ).encode()
        )

    sections = parse_document(file_type, content).sections

    assert [s.section for s in sections] == [
        "Inicio",
        "Tema 1",
        "Ejercicios",
        "Tema 2",
        "Ejercicios (2)",
        "Inicio (2)",
    ]
    assert sections[4].location_label == "§ Ejercicios (2)"


def test_a_numbered_heading_of_the_document_is_not_taken_twice() -> None:
    content = b"# A\n\nuno\n\n# A (2)\n\ndos\n\n# A\n\ntres"

    names = [s.section for s in parse_document("markdown", content).sections]

    assert names == ["A", "A (2)", "A (3)"]
