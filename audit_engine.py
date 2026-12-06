
from docx import Document
from docx.oxml.ns import qn

import os
import re
import shutil
import subprocess
import tempfile
import unicodedata
from pathlib import Path
import fitz  # PyMuPDF


_ARABIC_DIGITS_MAP = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)
_DIACRITICS_AND_BIDI_RE = re.compile(
    r"[\u064B-\u065F\u0670\u0640\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]"
)


def _normalize_base(text: str) -> str:
    """تطبيع النص العربي والإنجليزي والأرقام مع إزالة التشكيل وعلامات الاتجاه."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_ARABIC_DIGITS_MAP)
    text = _DIACRITICS_AND_BIDI_RE.sub("", text)
    text = re.sub(r"[أإآٱ]", "ا", text)
    text = text.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    return text.lower()


def _normalize_for_match(text: str) -> str:
    """تطبيع مدمج دون مسافات أو علامات ترقيم للمطابقة السريعة."""
    base = _normalize_base(text)
    return re.sub(r"[^\w\u0600-\u06FF]+", "", base)


def _tokenize_for_match(text: str) -> list[str]:
    """استخراج الكلمات المطبّعة للمطابقة المقاومة لعكس ترتيب النص العربي في PDF."""
    base = _normalize_base(text)
    return re.findall(r"[\w\u0600-\u06FF]+", base)


def _extract_page_body_text(page) -> str:
    """استخراج نص الصفحة مع استبعاد الرأس والتذييل لمنع القفز الخاطئ بين الصفحات."""
    page_height = page.rect.height or 1.0
    top_cut = page_height * 0.06
    bottom_cut = page_height * 0.94

    body_chunks = []
    for block in page.get_text("blocks"):
        # block = (x0, y0, x1, y1, text, block_no, block_type)
        if len(block) < 7 or block[6] != 0:
            continue
        _x0, y0, _x1, y1, text = block[:5]
        if y1 <= top_cut or y0 >= bottom_cut:
            continue
        cleaned = (text or "").strip()
        if cleaned:
            body_chunks.append(cleaned)

    return "\n".join(body_chunks) if body_chunks else (page.get_text("text") or "")


def _page_matches_paragraph(
    norm_p: str,
    p_tokens: list[str],
    page_compact: str,
    page_token_set: set[str],
    strict: bool = False,
) -> bool:
    """التحقق من تطابق فقرة Word مع صفحة PDF مع دعم النص المعكوس في PyMuPDF."""
    if not norm_p or not page_compact:
        return False

    probe_len = min(len(norm_p), 36)
    probes = [norm_p[:probe_len]]
    if len(norm_p) >= 72:
        mid = len(norm_p) // 2
        probes.append(norm_p[mid - 16 : mid + 20])

    for probe in probes:
        if probe in page_compact or probe[::-1] in page_compact:
            return True

    # مطابقة بديلة على مستوى الكلمات عند تغيّر ترتيب الكلمات بين العربية والإنجليزية
    long_tokens = [tok for tok in p_tokens if len(tok) >= 3]
    if len(long_tokens) >= 3:
        hits = sum(1 for tok in long_tokens if tok in page_token_set)
        ratio = hits / len(long_tokens)
        return ratio >= (0.80 if strict else 0.70)

    if not strict and len(long_tokens) == 2:
        return all(tok in page_token_set for tok in long_tokens)

    return False


def convert_docx_to_pdf(docx_path: str, output_dir: str) -> str:
    """تحويل ملف Word إلى PDF عبر LibreOffice في الوضع الخفي."""
    soffice_cmd = (
        shutil.which("soffice")
        or shutil.which("libreoffice")
        or r"C:\Program Files\LibreOffice\program\soffice.exe"
    )
    if not soffice_cmd or (not os.path.exists(soffice_cmd) and shutil.which(soffice_cmd) is None):
        raise RuntimeError("برنامج LibreOffice غير مثبت أو غير مضاف إلى PATH.")

    subprocess.run(
        [
            soffice_cmd,
            "--headless",
            "--convert-to",
            "pdf",
            "--outdir",
            output_dir,
            docx_path,
        ],
        check=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=120,
    )

    pdf_path = os.path.join(output_dir, Path(docx_path).stem + ".pdf")
    if not os.path.exists(pdf_path):
        raise RuntimeError("فشل إنشاء ملف PDF من مستند Word.")
    return pdf_path


def extract_pdf_layout(document, docx_path: str) -> dict:
    """
    تحويل المستند إلى PDF مؤقت وإرجاع:
    - total_pages: عدد الصفحات الحقيقي
    - paragraph_page_map: قاموس {رقم_الفقرة_بدءاً_من_1: رقم_الصفحة}
    - pages_data: قائمة الصفحات بنصوصها
    """
    with tempfile.TemporaryDirectory() as tmp_dir:
        pdf_path = convert_docx_to_pdf(docx_path, tmp_dir)
        pdf_doc = fitz.open(pdf_path)

        total_pages = len(pdf_doc)
        pages_data = []
        normalized_pages = []
        page_token_sets = []

        for idx in range(total_pages):
            page = pdf_doc[idx]
            full_text = (page.get_text("text") or "").strip()
            body_text = _extract_page_body_text(page)

            pages_data.append({
                "page": idx + 1,
                "text": full_text,
            })

            normalized_pages.append(_normalize_for_match(body_text))
            tokens = _tokenize_for_match(body_text)
            # تضمين الكلمة وعكسها لتفادي مشكلة عرض الأحرف العربية المعكوسة في PDF
            token_set = set(tokens)
            token_set.update(tok[::-1] for tok in tokens if len(tok) >= 3)
            page_token_sets.append(token_set)

        pdf_doc.close()

    paragraph_page_map = {}
    current_page = 1

    for p_idx, paragraph in enumerate(document.paragraphs, start=1):
        norm_p = _normalize_for_match(paragraph.text)

        if not norm_p:
            paragraph_page_map[p_idx] = current_page
            continue

        p_tokens = _tokenize_for_match(paragraph.text)
        found_page = None

        # الفقرات القصيرة جدًا تُفحص فقط في نطاق قريب جدًا لمنع القفز الخاطئ
        near_span = 2 if len(norm_p) < 12 else 4
        window_end = min(total_pages, current_page + near_span)

        for page_num in range(current_page, window_end + 1):
            if _page_matches_paragraph(
                norm_p,
                p_tokens,
                normalized_pages[page_num - 1],
                page_token_sets[page_num - 1],
                strict=False,
            ):
                found_page = page_num
                break

        # توسعة البحث للأمام فقط للفقرات الطويلة والمميزة (مثل ما بعد صفحات الصور/الجداول)
        if found_page is None and len(norm_p) >= 18:
            for page_num in range(window_end + 1, total_pages + 1):
                if _page_matches_paragraph(
                    norm_p,
                    p_tokens,
                    normalized_pages[page_num - 1],
                    page_token_sets[page_num - 1],
                    strict=True,
                ):
                    found_page = page_num
                    break

        if found_page is not None:
            current_page = found_page

        paragraph_page_map[p_idx] = current_page

    return {
        "total_pages": total_pages,
        "paragraph_page_map": paragraph_page_map,
        "pages_data": pages_data,
    }


def attach_page_numbers(results: list, paragraph_page_map: dict) -> list:
    """إرفاق رقم الصفحة الفعلي بكل نتيجة تدقيق وتحديث نص الرسالة."""
    if not paragraph_page_map:
        return results

    for item in results:
        p_num = item.get("paragraph")
        if p_num is not None and p_num in paragraph_page_map:
            page_num = paragraph_page_map[p_num]
            item["page"] = page_num

            msg = item.get("message", "")
            if msg and f"صفحة {page_num}" not in msg and f"الصفحة {page_num}" not in msg:
                item["message"] = f"(صفحة {page_num}) {msg}"
        else:
            item.setdefault("page", None)

    return results
def load_docx(file_stream):
    """قراءة ملف Word وإرجاع المستند."""
    return Document(file_stream)


def get_paragraph_count(document):
    """حساب جميع فقرات مستند Word بما فيها الفقرات الفارغة."""
    return len(document.paragraphs)


def get_document_text(document):
    """استخراج نص الفقرات لاستخدامه في الفحوصات القادمة."""
    return [
        paragraph.text.strip()
        for paragraph in document.paragraphs
        if paragraph.text.strip()
    ]


def get_active_rules(db, document_type):
    """إرجاع المعايير المفعّلة الخاصة بنوع المستند المحدد."""
    active_rules = []

    for doc in db.collection("rules").stream():
        rule = doc.to_dict() or {}

        if rule.get("isActive") is not True:
            continue

        if rule.get("documentType") != document_type:
            continue

        # الاحتفاظ بمعرّف المعيار لاستخدامه في التقرير.
        rule["ruleId"] = rule.get("ruleId") or doc.id
        active_rules.append(rule)

    return active_rules

def _extract_size_from_rpr(rpr, is_arabic: bool):
    """قراءة حجم الخط بالنقاط من خصائص rPr مع دعم النص العربي w:szCs."""
    if rpr is None:
        return None
    tags = (qn("w:szCs"), qn("w:sz")) if is_arabic else (qn("w:sz"), qn("w:szCs"))
    for tag in tags:
        el = rpr.find(tag)
        if el is not None:
            val = el.get(qn("w:val"))
            if val:
                try:
                    return float(val) / 2.0
                except ValueError:
                    pass
    return None


def _get_effective_font_size(run, paragraph, document, paragraph_is_arabic: bool = True):
    """استخراج حجم الخط الفعلي للـ run (المباشر ثم نمط الحرف ثم نمط الفقرة ثم الافتراضي)."""
    run_text = run.text or ""
    has_arabic = bool(re.search(r"[\u0600-\u06FF]", run_text))
    has_latin = bool(re.search(r"[A-Za-z]", run_text))

    if has_arabic:
        is_arabic = True
    elif has_latin:
        is_arabic = False
    else:
        # للأرقام والرموز نستخدم اللغة الغالبة في الفقرة بدل افتراض اللاتينية
        is_arabic = paragraph_is_arabic

    # 1. التنسيق المباشر على الـ run
    size = _extract_size_from_rpr(run._element.rPr, is_arabic)
    if size is not None:
        return size

    # 2. نمط الحرف (Character Style) والأنماط الموروثة منه
    char_style = run.style
    visited_char = set()
    while char_style is not None and char_style.style_id not in visited_char:
        visited_char.add(char_style.style_id)
        size = _extract_size_from_rpr(char_style._element.find(qn("w:rPr")), is_arabic)
        if size is not None:
            return size
        char_style = char_style.base_style

    # 3. نمط الفقرة والأنماط التي يرث منها
    style = paragraph.style
    visited = set()
    while style is not None and style.style_id not in visited:
        visited.add(style.style_id)
        size = _extract_size_from_rpr(style._element.find(qn("w:rPr")), is_arabic)
        if size is not None:
            return size
        style = style.base_style

    # 4. الإعداد الافتراضي للمستند (docDefaults)
    doc_defaults = document.styles.element.find(qn("w:docDefaults"))
    if doc_defaults is not None:
        rpr_default = doc_defaults.find(f"{qn('w:rPrDefault')}/{qn('w:rPr')}")
        size = _extract_size_from_rpr(rpr_default, is_arabic)
        if size is not None:
            return size

    return None


def _is_excluded_from_body_font_size(paragraph, paragraph_text: str) -> bool:
    """استثناء العناوين الرئيسية والفرعية والتسميات والفهارس من فحص حجم نص المتن."""
    # 1. استثناء حسب نمط الفقرة في Word
    style = paragraph.style
    if style is not None:
        style_key = f"{style.name or ''} {style.style_id or ''}".lower()
        excluded_style_keywords = (
            "heading",
            "title",
            "subtitle",
            "toc",
            "caption",
            "header",
            "footer",
            "footnote",
            "endnote",
            "عنوان",
            "فهرس",
        )
        if any(keyword in style_key for keyword in excluded_style_keywords):
            return True

        # فحص وجود outlineLvl داخل النمط
        style_ppr = style._element.find(qn("w:pPr"))
        if style_ppr is not None and style_ppr.find(qn("w:outlineLvl")) is not None:
            return True

    # 2. فحص وجود outlineLvl مباشر على الفقرة (تُعامل كعنوان في هيكل المستند)
    ppr = paragraph._p.pPr
    if ppr is not None and ppr.find(qn("w:outlineLvl")) is not None:
        return True

    # 3. استثناء عناوين الأبواب والفصول والأقسام القياسية
    compact_text = (
        paragraph_text.replace(" ", "")
        .replace("ـ", "")
        .replace("\u00a0", "")
    )
    compact_text = re.sub(r"[أإآٱ]", "ا", compact_text)

    chapter_prefixes = (
        "البابالاول",
        "البابالثاني",
        "البابالثالث",
        "البابالرابع",
        "البابالخامس",
        "البابالسادس",
        "الفصلالاول",
        "الفصلالثاني",
        "الفصلالثالث",
        "الفصلالرابع",
        "الفصلالخامس",
        "الفصلالسادس",
    )
    if any(compact_text.startswith(prefix) for prefix in chapter_prefixes):
        return True

    # عناوين الأقسام القصيرة فقط (حتى لا يُستثنى نص متن يبدأ بنفس الكلمة)
    if len(paragraph_text) <= 80:
        section_titles = (
            "المقدمه",
            "الملخص",
            "المستخلص",
            "الاهداء",
            "الشكر والتقدير",
            "شكروتقدير",
            "فهرسالمحتويات",
            "قائمهالمحتويات",
            "قائمهالاشكال",
            "قائمهالجداول",
            "قائمهالمختصرات",
            "المراجع",
            "المصادر",
            "الملاحق",
            "الملحق",
        )
        compact_tamarbuta = compact_text.replace("ة", "ه")
        if any(
            compact_tamarbuta.startswith(title.replace(" ", ""))
            for title in section_titles
        ):
            return True

        if re.match(
            r"^(?:abstract|acknowledg?ments?|dedication|table of contents|"
            r"list of (?:figures|tables)|references|appendix|chapter\s+\w+)",
            paragraph_text,
            re.IGNORECASE,
        ):
            return True

    # 4. استثناء تسميات الأشكال والجداول
    if len(paragraph_text) <= 180 and re.match(
        r"^(?:ال)?(?:شكل|جدول|صورة|رسم|مخطط)\s*[\(\[\-:]?\s*[\d٠-٩]|"
        r"^(?:figure|fig\.?|table)\s*[\(\[\-:]?\s*\d",
        paragraph_text,
        re.IGNORECASE,
    ):
        return True

    # 5. استثناء العناوين الفرعية المرقّمة القصيرة مثل: 1.2 أهداف النظام
    if len(paragraph_text) <= 100 and re.match(
        r"^[\d٠-٩]+(?:[\.\-][\d٠-٩]+)+\s+\S",
        paragraph_text,
    ):
        if not paragraph_text.endswith((".", "،", "؛")):
            return True

    return False


def check_font_size(document, expected_size):
    """فحص حجم النص الأساسي مع استثناء العناوين والتسميات والرموز المنفصلة."""
    results = []

    try:
        expected_size = float(expected_size)
    except (TypeError, ValueError):
        return [{
            "check": "font_size",
            "status": "error",
            "message": "قيمة حجم الخط المطلوبة غير صالحة."
        }]

    for paragraph_index, paragraph in enumerate(document.paragraphs, start=1):
        paragraph_text = paragraph.text.strip()

        if not paragraph_text:
            continue

        if _is_excluded_from_body_font_size(paragraph, paragraph_text):
            continue

        arabic_chars = len(re.findall(r"[\u0600-\u06FF]", paragraph_text))
        latin_chars = len(re.findall(r"[A-Za-z]", paragraph_text))
        paragraph_is_arabic = arabic_chars >= latin_chars

        incorrect_sizes = set()

        for run in paragraph.runs:
            run_text = run.text.strip()
            if not run_text:
                continue

            # تجاهل الـ runs التي تحتوي على علامات ترقيم أو رموز فقط دون حروف أو أرقام
            if not re.search(r"[\u0600-\u06FFA-Za-z0-9٠-٩]", run_text):
                continue

            actual_size = _get_effective_font_size(
                run, paragraph, document, paragraph_is_arabic
            )
            if actual_size is None:
                continue

            if abs(actual_size - expected_size) > 0.01:
                # إذا كان الـ run أرقامًا فقط، نقبلها إن طابقت القيمة بالاتجاه الآخر (sz أو szCs)
                if not re.search(r"[\u0600-\u06FFA-Za-z]", run_text):
                    alt_size = _get_effective_font_size(
                        run, paragraph, document, not paragraph_is_arabic
                    )
                    if alt_size is not None and abs(alt_size - expected_size) <= 0.01:
                        continue

                incorrect_sizes.add(actual_size)

        for actual_size in sorted(incorrect_sizes):
            results.append({
                "check": "font_size",
                "status": "warning",
                "paragraph": paragraph_index,
                "paragraphText": paragraph_text,
                "expected": expected_size,
                "actual": actual_size,
                "message": (
                    f"حجم الخط في الفقرة {paragraph_index} "
                    f"هو {actual_size:g} بدلًا من {expected_size:g}."
                )
            })

    return results


def run_font_size_checks(document, active_rules):
    """تنفيذ فحوصات حجم الخط وفق المعايير المفعّلة."""
    results = []

    for rule in active_rules:
        if rule.get("checkType") != "font_size":
            continue

        expected_value = rule.get("expectedValue")

        if expected_value is None or str(expected_value).strip() == "":
            results.append({
                "check": "font_size",
                "status": "error",
                "ruleName": rule.get("name", "حجم الخط"),
                "ruleId": rule.get("ruleId"),
                "message": "لم تُحدد القيمة المطلوبة لحجم الخط."
            })
            continue

        rule_results = check_font_size(document, expected_value)

        for result in rule_results:
            result["ruleName"] = rule.get("name", "حجم الخط")
            result["ruleId"] = rule.get("ruleId")
            result["category"] = rule.get("category")
            result["sourcePage"] = rule.get("sourcePage")
            result["severity"] = rule.get("severity", "warning")
            results.append(result)

    return results



def _extract_font_name_from_rpr(r_pr, language: str):
    """قراءة اسم الخط من rPr حسب اللغة."""
    if r_pr is None or r_pr.rFonts is None:
        return None
    r_fonts = r_pr.rFonts
    if language == "arabic":
        return (
            r_fonts.get(qn("w:cs"))
            or r_fonts.get(qn("w:eastAsia"))
            or r_fonts.get(qn("w:ascii"))
            or r_fonts.get(qn("w:hAnsi"))
        )
    return r_fonts.get(qn("w:ascii")) or r_fonts.get(qn("w:hAnsi"))


def _get_effective_font_name(run, paragraph, document, language: str):
    """استخراج اسم الخط الفعلي (المباشر ثم نمط الحرف ثم نمط الفقرة ثم الافتراضي)."""
    font_name = _extract_font_name_from_rpr(run._element.rPr, language)
    if font_name:
        return font_name

    if run.font.name:
        return run.font.name

    char_style = run.style
    visited_char = set()
    while char_style is not None and char_style.style_id not in visited_char:
        visited_char.add(char_style.style_id)
        font_name = _extract_font_name_from_rpr(
            char_style._element.find(qn("w:rPr")), language
        )
        if font_name:
            return font_name
        char_style = char_style.base_style

    style = paragraph.style
    visited = set()
    while style is not None and style.style_id not in visited:
        visited.add(style.style_id)
        font_name = _extract_font_name_from_rpr(
            style._element.find(qn("w:rPr")), language
        )
        if font_name:
            return font_name
        style = style.base_style

    doc_defaults = document.styles.element.find(qn("w:docDefaults"))
    if doc_defaults is not None:
        rpr_default = doc_defaults.find(f"{qn('w:rPrDefault')}/{qn('w:rPr')}")
        font_name = _extract_font_name_from_rpr(rpr_default, language)
        if font_name:
            return font_name

    return None


def check_font_name(document, expected_font):
    """فحص نوع الخط مع تجميع العبارات المتصلة وتوحيد الملاحظات داخل الفقرة الواحدة."""
    if not isinstance(expected_font, str) or not expected_font.strip():
        return [{
            "check": "font_name",
            "status": "error",
            "message": "لم يُحدد نوع الخط المطلوب في معيار التدقيق."
        }]

    expected_original = expected_font.strip()
    expected_normalized = expected_original.casefold()

    if expected_normalized == "simplified arabic":
        target_language = "arabic"
    elif expected_normalized == "times new roman":
        target_language = "latin"
    else:
        target_language = "all"

    connectors = set("-_/&.'’")
    results = []

    for paragraph_index, paragraph in enumerate(document.paragraphs, start=1):
        paragraph_text = paragraph.text.strip()
        if not paragraph_text:
            continue

        character_data = []
        for run in paragraph.runs:
            run_text = run.text
            if not run_text:
                continue

            for char in run_text:
                if "\u0621" <= char <= "\u06FF":
                    language = "arabic"
                elif char.isascii() and char.isalpha():
                    language = "latin"
                else:
                    language = None

                if language is None:
                    character_data.append({
                        "char": char,
                        "language": None,
                        "font": None,
                    })
                    continue

                actual_font = _get_effective_font_name(
                    run, paragraph, document, language
                )
                character_data.append({
                    "char": char,
                    "language": language,
                    "font": actual_font,
                })

        groups = []
        current_group = None

        for item in character_data:
            language = item["language"]
            actual_font = item["font"]
            ch = item["char"]

            if language is None or not actual_font:
                if current_group is not None and (ch.isspace() or ch in connectors):
                    current_group["text"] += ch
                    continue
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            if target_language != "all" and language != target_language:
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            if actual_font.casefold() == expected_normalized:
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            same_group = (
                current_group is not None
                and current_group["font"].casefold() == actual_font.casefold()
                and current_group["language"] == language
            )

            if same_group:
                current_group["text"] += ch
            else:
                if current_group is not None:
                    groups.append(current_group)
                current_group = {
                    "text": ch,
                    "font": actual_font,
                    "language": language,
                }

        if current_group is not None:
            groups.append(current_group)

        # دمج جميع العبارات المخالفة لنفس الخط داخل الفقرة في نتيجة واحدة
        grouped_by_font = {}
        for group in groups:
            offending_text = group["text"].strip(" \t\r\n-_/&.'’")
            if not offending_text:
                continue

            key = (group["font"].casefold(), group["language"])
            if key not in grouped_by_font:
                grouped_by_font[key] = {
                    "font": group["font"],
                    "language": group["language"],
                    "parts": [],
                }
            if offending_text not in grouped_by_font[key]["parts"]:
                grouped_by_font[key]["parts"].append(offending_text)

        for entry in grouped_by_font.values():
            parts = entry["parts"]
            if len(parts) == 1:
                text_label = f"النص «{parts[0]}»"
                verb = "يستخدم"
            else:
                preview = "» و«".join(parts[:3])
                extra = f" وغيرها ({len(parts)} مواضع)" if len(parts) > 3 else ""
                text_label = f"النصوص «{preview}»{extra}"
                verb = "تستخدم"

            results.append({
                "check": "font_name",
                "status": "warning",
                "paragraph": paragraph_index,
                "offendingText": "، ".join(parts),
                "offendingParts": parts,
                "paragraphText": paragraph_text,
                "expected": expected_original,
                "actual": entry["font"],
                "language": entry["language"],
                "message": (
                    f"{text_label} في الفقرة {paragraph_index} "
                    f"{verb} خط {entry['font']} بدلًا من {expected_original}."
                ),
            })

    return results

def run_font_name_checks(document, active_rules):
    """تنفيذ فحوصات نوع الخط وفق المعايير المفعّلة."""
    results = []

    for rule in active_rules:
        if rule.get("checkType") != "font_name":
            continue

        expected_value = rule.get("expectedValue")

        if not expected_value:
            results.append({
                "check": "font_name",
                "status": "error",
                "ruleName": rule.get("name", "نوع الخط"),
                "ruleId": rule.get("ruleId"),
                "message": "لم يُحدد نوع الخط المطلوب في معيار التدقيق."
            })
            continue

        rule_results = check_font_name(document, expected_value)

        for result in rule_results:
            result["ruleName"] = rule.get("name", "نوع الخط")
            result["ruleId"] = rule.get("ruleId")
            result["category"] = rule.get("category")
            result["sourcePage"] = rule.get("sourcePage")
            result["severity"] = rule.get("severity", "warning")
            results.append(result)

    return results



def _get_spacing_from_ppr(ppr):
    """قراءة إعداد التباعد من خصائص الفقرة أو النمط."""
    if ppr is None:
        return None

    spacing = ppr.find(qn("w:spacing"))

    if spacing is None:
        return None

    line = spacing.get(qn("w:line"))

    if line is None:
        return None

    try:
        line_value = float(line)
    except (TypeError, ValueError):
        return None

    line_rule = spacing.get(qn("w:lineRule"), "auto")

    if line_rule == "auto":
        # في Word، قيمة 240 تعني تباعدًا مفردًا.
        return {
            "kind": "multiple",
            "value": line_value / 240
        }

    # exact و atLeast تُخزّنان عادة بوحدة twips.
    return {
        "kind": "points" if line_rule == "exact" else "at_least",
        "value": line_value / 20
    }



def _get_paragraph_spacing(paragraph, document):
    """قراءة التباعد المباشر ثم البحث في الأنماط الموروثة."""
    # الأولوية لإعداد الفقرة نفسها.
    direct_ppr = paragraph._p.pPr
    spacing = _get_spacing_from_ppr(direct_ppr)

    if spacing is not None:
        return spacing

    # البحث في نمط الفقرة والنمط الأساسي الذي يرث منه.
    style = paragraph.style
    visited_styles = set()

    while style is not None:
        style_id = style.style_id

        if style_id in visited_styles:
            break

        visited_styles.add(style_id)

        style_ppr = style._element.pPr
        spacing = _get_spacing_from_ppr(style_ppr)

        if spacing is not None:
            return spacing

        style = style.base_style

    # البحث في الإعداد الافتراضي للفقرات داخل المستند.
    styles_element = document.styles.element
    doc_defaults = styles_element.find(qn("w:docDefaults"))

    if doc_defaults is not None:
        ppr_default = doc_defaults.find(
            f"{qn('w:pPrDefault')}/{qn('w:pPr')}"
        )
        spacing = _get_spacing_from_ppr(ppr_default)

        if spacing is not None:
            return spacing

    # عند عدم وجود إعداد صريح أو موروث، نستخدم القيمة الافتراضية
    # الشائعة في Word: تباعد مفرد.
    return {
        "kind": "multiple",
        "value": 1.0
    }


def check_line_spacing(document, expected_spacing):
    """فحص تباعد الأسطر باستخدام القيمة التي يحددها المسؤول."""
    results = []

    try:
        expected_spacing = float(expected_spacing)
    except (TypeError, ValueError):
        return [{
            "check": "line_spacing",
            "status": "error",
            "message": "قيمة تباعد الأسطر المطلوبة غير صالحة."
        }]

    if expected_spacing <= 0:
        return [{
            "check": "line_spacing",
            "status": "error",
            "message": "يجب أن تكون قيمة تباعد الأسطر أكبر من صفر."
        }]

    for paragraph_index, paragraph in enumerate(
        document.paragraphs, start=1
    ):
        paragraph_text = paragraph.text.strip()

        if not paragraph_text:
            continue

        spacing = _get_paragraph_spacing(paragraph, document)
        actual_value = spacing["value"]
        spacing_kind = spacing["kind"]

        # تتم مقارنة التباعد المتعدد بالقيمة التي أدخلها المسؤول.
        if spacing_kind == "multiple":
            is_match = abs(actual_value - expected_spacing) <= 0.01
            actual_display = actual_value
            expected_display = expected_spacing

        else:
            # التباعد الثابت بالنقاط أو الحد الأدنى بالنقاط
            # ليس هو نفسه قيمة التباعد المتعدد مثل 1.5.
            is_match = False
            actual_display = (
                f"{actual_value:g} نقطة "
                f"({'ثابت' if spacing_kind == 'points' else 'حد أدنى'})"
            )
            expected_display = expected_spacing

        if not is_match:
            results.append({
                "check": "line_spacing",
                "status": "warning",
                "paragraph": paragraph_index,
                "paragraphText": paragraph_text,
                "expected": expected_display,
                "actual": actual_display,
                "message": (
                    f"تباعد الأسطر في الفقرة {paragraph_index} "
                    f"لا يطابق القيمة المطلوبة {expected_display}. "
                    f"القيمة المكتشفة: {actual_display}."
                )
            })

    return results


def run_line_spacing_checks(document, active_rules):
    """تنفيذ فحوصات تباعد الأسطر وفق المعايير المفعّلة."""
    results = []

    for rule in active_rules:
        if rule.get("checkType") != "line_spacing":
            continue

        expected_value = rule.get("expectedValue")

        if expected_value is None or str(expected_value).strip() == "":
            results.append({
                "check": "line_spacing",
                "status": "error",
                "ruleName": rule.get("name", "تباعد الأسطر"),
                "ruleId": rule.get("ruleId"),
                "message": "لم تُحدد القيمة المطلوبة لتباعد الأسطر."
            })
            continue

        rule_results = check_line_spacing(document, expected_value)

        for result in rule_results:
            result["ruleName"] = rule.get("name", "تباعد الأسطر")
            result["ruleId"] = rule.get("ruleId")
            result["category"] = rule.get("category")
            result["sourcePage"] = rule.get("sourcePage")
            result["severity"] = rule.get("severity", "warning")
            results.append(result)

    return results
    

def _get_margin_cm(section, side):
    """قراءة هامش الصفحة بالسنتيمتر مع دعم القيم العشرية."""
    pg_mar = section._sectPr.pgMar

    if pg_mar is None:
        return None

    raw_value = pg_mar.get(qn(f"w:{side}"))

    if raw_value is None:
        return None

    try:
        return float(raw_value) * 2.54 / 1440
    except (TypeError, ValueError):
        return None

def run_page_margin_checks(document, rules):
    """فحص هوامش صفحات مستند Word وفق القواعد النشطة."""

    import re
    from docx.oxml.ns import qn

    results = []

    # قراءة الهامش مباشرة من XML لدعم القيم العشرية.
    def get_margin_cm(section, side):
        pg_mar = section._sectPr.pgMar

        if pg_mar is None:
            return None

        raw_value = pg_mar.get(qn(f"w:{side}"))

        if raw_value is None:
            return None

        try:
            return float(raw_value) * 2.54 / 1440
        except (TypeError, ValueError):
            return None

    margin_rules = [
        rule for rule in rules
        if rule.get("checkType") == "margins"
    ]

    if not margin_rules:
        return results

    # تحديد أول فقرة في كل قسم اعتمادًا على فواصل الأقسام في Word.
    section_start_paragraphs = [0]
    paragraph_index = 0

    for element in document.element.body.iterchildren():

        if element.tag == qn("w:p"):
            paragraph_properties = element.find(qn("w:pPr"))

            if paragraph_properties is not None:
                section_properties = paragraph_properties.find(
                    qn("w:sectPr")
                )

                if section_properties is not None:
                    section_start_paragraphs.append(
                        paragraph_index + 1
                    )

            paragraph_index += 1

    text = "\n".join(
        paragraph.text for paragraph in document.paragraphs
    )

    arabic_count = len(re.findall(r"[\u0600-\u06FF]", text))
    english_count = len(re.findall(r"[A-Za-z]", text))

    language = "AR" if arabic_count >= english_count else "EN"

    for rule in margin_rules:

        rule_id = rule.get("ruleId") or rule.get("id")
        expected_value = rule.get("expectedValue", "")

        match = re.search(
            rf"(?:^|;){language}:([^;]+)",
            expected_value.strip()
        )

        if not match:
            results.append({
                "ruleId": rule_id,
                "check": "margins",
                "status": "error",
                "ruleName": rule.get("name", "هوامش الصفحات"),
                "message": "تعذر قراءة قيم الهوامش المطلوبة من المعيار.",
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        try:
            values = [
                float(value.strip())
                for value in match.group(1).split(",")
            ]

            if len(values) != 4:
                raise ValueError("يجب تحديد أربعة هوامش.")

            expected_top, expected_bottom, expected_right, expected_left = values

        except (ValueError, TypeError):
            results.append({
                "ruleId": rule_id,
                "check": "margins",
                "status": "error",
                "ruleName": rule.get("name", "هوامش الصفحات"),
                "message": "صيغة الهوامش غير صحيحة؛ يجب تحديد أربعة أرقام بالسنتيمتر.",
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        for section_index, section in enumerate(document.sections):

            section_number = section_index + 1

            actual_margins = {
                "الأعلى": get_margin_cm(section, "top"),
                "الأسفل": get_margin_cm(section, "bottom"),
                "اليمين": get_margin_cm(section, "right"),
                "اليسار": get_margin_cm(section, "left")
            }

            expected_margins = {
                "الأعلى": expected_top,
                "الأسفل": expected_bottom,
                "اليمين": expected_right,
                "اليسار": expected_left
            }

            differences = []

            for side, expected in expected_margins.items():

                actual = actual_margins[side]

                if actual is None:
                    differences.append(
                        f"تعذر قراءة الهامش {side}"
                    )
                    continue

                if abs(actual - expected) > 0.05:
                    differences.append(
                        f"{side}: الحالي {actual:.2f} سم، "
                        f"والمطلوب {expected:.2f} سم"
                    )

            if differences:

                start_paragraph = (
                    section_start_paragraphs[section_index]
                    if section_index < len(section_start_paragraphs)
                    else None
                )

                if (
                    start_paragraph is not None
                    and start_paragraph >= len(document.paragraphs)
                ):
                    start_paragraph = None

                results.append({
                    "ruleId": rule_id,
                    "check": "margins",
                    "status": "warning",
                    "ruleName": rule.get("name", "هوامش الصفحات"),
                    "message": (
                        f"القسم {section_number}: "
                        + "؛ ".join(differences)
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": (start_paragraph + 1) if start_paragraph is not None else None
                })

    return results


def run_paper_size_checks(document, rules):
    """التحقق من أن حجم الورق A4 وفق القواعد النشطة."""

    results = []

    paper_rules = [
        rule for rule in rules
        if rule.get("checkType") == "paper_size"
    ]

    if not paper_rules:
        return results

    for rule in paper_rules:
        rule_id = rule.get("ruleId") or rule.get("id")

        expected_value = str(
            rule.get("expectedValue", "")
        ).strip().upper()

        if expected_value != "A4":
            results.append({
                "ruleId": rule_id,
                "check": "paper_size",
                "status": "error",
                "ruleName": rule.get("name", "حجم الورق"),
                "message": (
                    f"حجم الورق المطلوب '{expected_value}' "
                    "غير مدعوم في فحص حجم الورق الحالي."
                ),
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        expected_dimensions = sorted([21.0, 29.7])

        for section_number, section in enumerate(
            document.sections, start=1
        ):
            actual_width = section.page_width.cm
            actual_height = section.page_height.cm

            actual_dimensions = sorted([
                actual_width,
                actual_height
            ])

            is_a4 = all(
                abs(actual - expected) <= 0.1
                for actual, expected in zip(
                    actual_dimensions,
                    expected_dimensions
                )
            )

            if not is_a4:
                results.append({
                    "ruleId": rule_id,
                    "check": "paper_size",
                    "status": "warning",
                    "ruleName": rule.get("name", "حجم الورق"),
                    "message": (
                        f"القسم {section_number}: "
                        f"حجم الورق الحالي "
                        f"{actual_width:.2f} × " 
                        f"{actual_height:.2f} سم، "
                        "والمطلوب A4 "
                        "(21.00 × 29.70 سم)."
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": None
                })

    return results




def run_font_color_checks(document, rules):
    """فحص لون النص: قبول الأسود ودرجاته الداكنة، ورفض الألوان الأخرى."""

    from docx.oxml.ns import qn

    results = []

    color_rules = [
        rule for rule in rules
        if rule.get("checkType") == "font_color"
    ]

    if not color_rules:
        return results

    def get_run_color(run):
        """استخراج لون النص من التنسيق المباشر أو النمط."""

        r_pr = run._element.rPr

        if r_pr is not None:
            color_element = r_pr.find(qn("w:color"))

            if color_element is not None:
                color_value = color_element.get(qn("w:val"))

                if color_value:
                    if color_value.lower() == "auto":
                        return "000000"

                    if len(color_value) == 6:
                        return color_value.upper()

                if color_element.get(qn("w:themeColor")):
                    return None

        try:
            color = run.font.color

            if color.rgb is not None:
                return str(color.rgb).upper()

            if color.type is not None:
                return None

        except (AttributeError, ValueError):
            pass

        style = run.style

        while style is not None:
            try:
                color = style.font.color

                if color.rgb is not None:
                    return str(color.rgb).upper()

                if color.type is not None:
                    return None

                style = style.base_style

            except (AttributeError, ValueError):
                break

        return "000000"

    def is_black_shade(color):
        """قبول الأسود ودرجات الرمادي الداكن القريبة منه."""

        if not color or len(color) != 6:
            return False

        try:
            red = int(color[0:2], 16)
            green = int(color[2:4], 16)
            blue = int(color[4:6], 16)

            # قبول الدرجات الداكنة المحايدة القريبة من الأسود.
            return (
                max(red, green, blue) <= 85
                and max(red, green, blue) - min(red, green, blue) <= 12
            )

        except ValueError:
            return False

    def is_hyperlink(run):
        element = run._element
        parent = element.getparent()

        while parent is not None:
            if parent.tag == qn("w:hyperlink"):
                return True

            parent = parent.getparent()

        return False

    for rule in color_rules:

        rule_id = rule.get("ruleId") or rule.get("id")

        for paragraph_index, paragraph in enumerate(document.paragraphs):

            paragraph_text = paragraph.text.strip()

            if not paragraph_text:
                continue

            wrong_colors = set()
            unknown_color = False

            for run in paragraph.runs:

                if not run.text.strip():
                    continue

                if is_hyperlink(run):
                    continue

                actual_color = get_run_color(run)

                if actual_color is None:
                    unknown_color = True

                elif not is_black_shade(actual_color):
                    wrong_colors.add(actual_color)

            if not wrong_colors and not unknown_color:
                continue

            if wrong_colors:

                colors_text = "، ".join(
                    f"#{color}"
                    for color in sorted(wrong_colors)
                )

                message = (
                    f"لون النص في الفقرة {paragraph_index + 1} "
                    f"هو {colors_text}، والمطلوب الأسود أو إحدى درجاته."
                )

                status = "warning"

            else:

                message = (
                    f"تعذر تحديد لون النص في الفقرة "
                    f"{paragraph_index + 1} بدقة."
                )

                status = "error"

            results.append({
                "ruleId": rule_id,
                "check": "font_color",
                "status": status,
                "ruleName": rule.get("name", "لون الخط"),
                "message": message,
                "severity": rule.get("severity", "error"),
                "paragraph": paragraph_index + 1,
                "paragraphText": paragraph_text
            })

    return results


def run_page_numbering_checks(document, rules, file_path):
    """التحقق من وجود حقول ترقيم الصفحات دون الاعتماد على Microsoft Word."""

    import re
    from docx.oxml.ns import qn

    results = []

    numbering_rules = [
        rule for rule in rules
        if rule.get("checkType") == "page_numbering"
    ]

    if not numbering_rules:
        return results

    numbering_found = False

    note = (
        "لم يتم العثور على ترقيم للصفحات. يرجى إضافة أرقام الصفحات "
        "والالتزام بدليل الكلية: الصفحات بعد الملخص بالترقيم الروماني "
        "الكبير (I, II, III, IV...)، ويبدأ الترقيم العادي من صفحة "
        "الباب الأول أو الفصل الأول (1, 2, 3...)، أما الملاحق فتُرقّم "
        "مثل A1, A2, A3...، ويكون رقم الصفحة أسفل الصفحة وفي المنتصف."
    )

    try:
        for section in document.sections:

            footer_types = (
                "footer",
                "first_page_footer",
                "even_page_footer"
            )

            for footer_type in footer_types:

                footer = getattr(section, footer_type)
                footer_element = footer._element

                # فحص حقول الترقيم البسيطة
                for field in footer_element.xpath(".//w:fldSimple"):

                    instruction = field.get(qn("w:instr"), "")

                    if re.search(r"\bPAGE\b", instruction, re.IGNORECASE):
                        numbering_found = True
                        break

                if numbering_found:
                    break

                # فحص حقول الترقيم المركبة
                instruction_texts = footer_element.xpath(
                    ".//w:instrText"
                )

                instruction = " ".join(
                    node.text or ""
                    for node in instruction_texts
                )

                if re.search(r"\bPAGE\b", instruction, re.IGNORECASE):
                    numbering_found = True
                    break

            if numbering_found:
                break

        if numbering_found:
            return results

        for rule in numbering_rules:

            rule_id = rule.get("ruleId") or rule.get("id")

            results.append({
                "ruleId": rule_id,
                "check": "page_numbering",
                "status": "warning",
                "ruleName": rule.get("name", "ترقيم الصفحات"),
                "category": rule.get("category"),
                "sourcePage": rule.get("sourcePage"),
                "severity": rule.get("severity", "warning"),
                "message": note
            })

        return results

    except Exception as error:

        print(f"Page numbering check failed: {error}")

        for rule in numbering_rules:

            rule_id = rule.get("ruleId") or rule.get("id")

            results.append({
                "ruleId": rule_id,
                "check": "page_numbering",
                "status": "error",
                "ruleName": rule.get("name", "ترقيم الصفحات"),
                "severity": "warning",
                "message": (
                    "تعذر التحقق من ترقيم الصفحات. "
                    "يرجى التحقق من الملف يدويًا."
                )
            })

        return results
