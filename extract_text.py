import sys
import fitz  # PyMuPDF
from docx import Document
from docx.table import Table
from docx.text.paragraph import Paragraph

def extract_pdf(path):
    pages = []
    with fitz.open(path) as doc:
        for page in doc:
            pages.append(page.get_text())
    return pages  # قائمة نصوص، عنصر لكل صفحة


def extract_container_text(container):
    parts = []

    for item in container.iter_inner_content():

        if isinstance(item, Paragraph):
            text = item.text.strip()

            if text:
                parts.append(text)

        elif isinstance(item, Table):
            for row in item.rows:
                cells_text = []

                for cell in row.cells:
                    cell_parts = extract_container_text(cell)
                    cell_text = " ".join(cell_parts).strip()

                    if cell_text:
                        cells_text.append(cell_text)

                if cells_text:
                    parts.append(" | ".join(cells_text))

    return parts


def extract_docx(path):
    doc = Document(path)
    return extract_container_text(doc)

def extract(path):
    path_lower = path.lower()
    if path_lower.endswith(".pdf"):
        return extract_pdf(path)
    if path_lower.endswith(".docx"):
        return extract_docx(path)
    raise ValueError("نوع الملف غير مدعوم، المسموح PDF أو DOCX")


if __name__ == "__main__":
    parts = extract(sys.argv[1])
    print(f"عدد الأجزاء المستخرجة: {len(parts)}")
    print("--- أول 500 حرف ---")
    print("\n".join(parts)[:500])