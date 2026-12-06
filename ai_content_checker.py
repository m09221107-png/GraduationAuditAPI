import json
import os
import re
import unicodedata
import urllib.error
import urllib.request

from gemini_checker import analyze_project, analyze_project_components


# إعدادات Ollama الاحتياطي (يمكن تعديلها عبر متغيرات البيئة دون تعديل الكود)
OLLAMA_URL = os.getenv("OLLAMA_URL", "http://localhost:11434/api/generate")
MODEL_NAME = os.getenv("OLLAMA_MODEL", "qwen2.5:1.5b")

CHUNK_SIZE = 1800
REQUEST_TIMEOUT = 120
MIN_TEXT_LENGTH = 300

_ARABIC_DIGITS_MAP = str.maketrans(
    "٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹",
    "01234567890123456789",
)
_DIACRITICS_RE = re.compile(
    r"[\u064B-\u065F\u0670\u0640\u200B-\u200F\u202A-\u202E\u2066-\u2069\uFEFF]"
)
_PAGE_MARKER_RE = re.compile(r"^===\s*صفحة\s*(\d+)\s*===$")


def _extract_paragraph_text(paragraph) -> str:
    """استخراج النص سواء كان العنصر سلسلة نصية أو كائن Paragraph من python-docx."""
    if paragraph is None:
        return ""
    if isinstance(paragraph, str):
        return paragraph
    return getattr(paragraph, "text", "") or ""


def _lookup_page(paragraph_page_map, idx: int):
    """قراءة رقم الصفحة مع دعم المفاتيح الرقمية أو النصية."""
    if not paragraph_page_map:
        return None
    page = paragraph_page_map.get(idx)
    if page is None:
        page = paragraph_page_map.get(str(idx))
    return page


def _normalize_for_lookup(text: str) -> str:
    """تطبيع خفيف للنص لمطابقة اقتباسات Gemini مع فقرات Word."""
    if not text:
        return ""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(_ARABIC_DIGITS_MAP)
    text = _DIACRITICS_RE.sub("", text)
    text = re.sub(r"[أإآٱ]", "ا", text)
    text = text.replace("ة", "ه").replace("ى", "ي").replace("ؤ", "و").replace("ئ", "ي")
    text = re.sub(r"\s+", " ", text).strip()
    return text.lower()


def _parse_page_number(value):
    """استخراج رقم الصفحة كعدد صحيح من مخرجات النموذج إن وجد."""
    if value is None:
        return None
    if isinstance(value, int):
        return value
    cleaned = str(value).translate(_ARABIC_DIGITS_MAP)
    match = re.search(r"\d+", cleaned)
    return int(match.group()) if match else None


def split_text(text):
    """تقسيم النص إلى أجزاء مع الحفاظ على حدود الفقرات وتمرير رقم الصفحة الحالية لكل جزء."""
    paragraphs = [
        paragraph.strip()
        for paragraph in text.splitlines()
        if paragraph.strip()
    ]

    chunks = []
    current_chunk = ""
    current_page_header = None

    for paragraph in paragraphs:
        if _PAGE_MARKER_RE.match(paragraph):
            current_page_header = paragraph

        if len(paragraph) > CHUNK_SIZE:
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""

            for start in range(0, len(paragraph), CHUNK_SIZE):
                piece = paragraph[start:start + CHUNK_SIZE]
                if current_page_header and not piece.startswith("=== صفحة"):
                    piece = f"{current_page_header}\n{piece}"
                chunks.append(piece)
            continue

        if not current_chunk:
            if current_page_header and not _PAGE_MARKER_RE.match(paragraph):
                candidate = f"{current_page_header}\n{paragraph}"
            else:
                candidate = paragraph
        else:
            candidate = current_chunk + "\n" + paragraph

        if len(candidate) <= CHUNK_SIZE:
            current_chunk = candidate
        else:
            if current_chunk:
                chunks.append(current_chunk)
            if current_page_header and not _PAGE_MARKER_RE.match(paragraph):
                current_chunk = f"{current_page_header}\n{paragraph}"
            else:
                current_chunk = paragraph

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def analyze_chunk(chunk, number, total):
    """إرسال جزء واحد إلى Ollama وتحليل محتواه."""
    prompt = f"""
أنت مساعد لمراجعة المحتوى الأكاديمي لمشاريع التخرج.

راجع النص المرفق فقط، ولا تفترض معلومات غير موجودة فيه.

افحص الجوانب التالية:

1. وضوح الأفكار: هل توجد عبارات غامضة؟
2. ترابط الأفكار: هل يوجد انتقال غير واضح بين الجمل؟
3. التكرار: هل توجد فكرة مكررة بوضوح؟
4. التوضيح: هل توجد عبارة تحتاج إلى شرح إضافي؟
5. الأسلوب الأكاديمي: هل توجد صياغة غير مناسبة للكتابة الأكاديمية؟

تعليمات مهمة:
- لا تخترع اقتباسات أو عبارات من النص.
- عند تحديد مشكلة، انقل العبارة الأصلية حرفيًا واذكر رقم الصفحة إن ظهر في العلامات (=== صفحة X ===).
- لا تعتبر المصطلحات التقنية أخطاء.
- لا تعتبر اختلاف الصياغة دليلًا على التكرار.
- لا تحكم على صحة المعلومات العلمية.
- لا تحكم على المشروع كاملًا من جزء واحد.
- إذا لم تجد مشكلة واضحة، قل ذلك.
- إذا لم تتوفر معلومات كافية، اذكر أن الحكم غير ممكن.
- لا تعِد كتابة النص ولا تقدم معلومات من خارجه.
- اكتب بالعربية وباختصار.

استخدم هذا التنسيق:

وضوح الأفكار:
ترابط الأفكار:
التكرار:
مواضع تحتاج إلى توضيح:
ملاحظات الأسلوب الأكاديمي:

هذا الجزء رقم {number} من {total}.

النص:
{chunk}
"""

    payload = json.dumps({
        "model": MODEL_NAME,
        "prompt": prompt,
        "stream": False,
        "keep_alive": "5m",
        "options": {
            "temperature": 0,
            "num_ctx": 4096,
            "num_predict": 250,
            "num_thread": 4,
        },
    }).encode("utf-8")

    request = urllib.request.Request(
        OLLAMA_URL,
        data=payload,
        headers={"Content-Type": "application/json"},
    )

    with urllib.request.urlopen(request, timeout=REQUEST_TIMEOUT) as response:
        result = json.loads(response.read().decode("utf-8"))

    return result.get("response", "").strip()


def _build_paged_text(paragraphs, paragraph_page_map=None):
    """
    بناء نص المستند مع إدراج علامات أرقام الصفحات (=== صفحة X ===)
    بالاعتماد على خريطة الفقرات، مع الحفاظ على النص العربي السليم من Word.
    """
    if paragraph_page_map and len(paragraphs) != len(paragraph_page_map):
        print(
            f"تحذير: عدد الفقرات المرسلة ({len(paragraphs)}) لا يطابق "
            f"عدد مفاتيح خريطة الصفحات ({len(paragraph_page_map)}). "
            "تأكدي من تمرير جميع فقرات المستند دون تصفية الفقرات الفارغة.",
            flush=True,
        )

    lines = []
    current_page = None

    for idx, paragraph in enumerate(paragraphs, start=1):
        clean = _extract_paragraph_text(paragraph).strip()
        if not clean:
            continue

        page = _lookup_page(paragraph_page_map, idx)
        if page is not None and page != current_page:
            lines.append(f"\n=== صفحة {page} ===")
            current_page = page

        lines.append(clean)

    return "\n".join(lines).strip()


def _reconcile_result_pages(gemini_result, paragraphs, paragraph_page_map):
    """
    التحقق من أرقام الصفحات التي أعادها Gemini وتصحيحها تلقائيًا
    عبر مطابقة النص المقتبس (original) مع فقرات المستند وخريطة الصفحات.
    """
    if not isinstance(gemini_result, dict) or not paragraph_page_map:
        return gemini_result

    indexed_paragraphs = []
    for idx, paragraph in enumerate(paragraphs, start=1):
        clean = _extract_paragraph_text(paragraph).strip()
        if not clean:
            continue
        page = _lookup_page(paragraph_page_map, idx)
        if page is not None:
            indexed_paragraphs.append((page, _normalize_for_lookup(clean)))

    if not indexed_paragraphs:
        return gemini_result

    sections_with_quotes = (
        "language_errors",
        "punctuation_errors",
        "terminology_notes",
        "style_suggestions",
        "academic_notes",
    )

    for section_key in sections_with_quotes:
        items = gemini_result.get(section_key)
        if not isinstance(items, list):
            continue

        for item in items:
            if not isinstance(item, dict):
                continue

            quote = item.get("original") or item.get("quote") or ""
            norm_quote = _normalize_for_lookup(str(quote))
            if len(norm_quote) < 4:
                continue

            # استخدام مقطع مميز عند طول الاقتباس لتفادي فشل المطابقة بسبب تقطيع الأسطر
            probe = norm_quote[:50] if len(norm_quote) > 60 else norm_quote

            matched_pages = []
            for page, norm_p in indexed_paragraphs:
                if probe in norm_p and page not in matched_pages:
                    matched_pages.append(page)

            if not matched_pages:
                continue

            reported_page = _parse_page_number(item.get("page"))

            if len(matched_pages) == 1:
                item["page"] = matched_pages[0]
            elif reported_page is not None:
                item["page"] = min(
                    matched_pages,
                    key=lambda p: abs(p - reported_page),
                )

    return gemini_result


def _format_gemini_result(gemini_result):
    """تنسيق جميع نتائج Gemini سواء اكتمل التحليل أو اكتمل جزئياً."""
    analyses = []

    def add_section(title, items, empty_message, fields):
        analyses.append(f"\n{title}")

        if not items:
            analyses.append(empty_message)
            return

        added_any = False

        for item in items:
            if isinstance(item, dict):
                lines = []

                if fields:
                    for label, key in fields:
                        value = item.get(key)
                        if value is not None and str(value).strip():
                            lines.append(f"{label}: {str(value).strip()}")
                else:
                    # احتياطي لقسم general_notes إذا أعاد النموذج قاموسًا بدل نص مباشر
                    for val in item.values():
                        if val is not None and str(val).strip():
                            lines.append(str(val).strip())

                if lines:
                    analyses.append("- " + "\n  ".join(lines))
                    added_any = True

            elif isinstance(item, str) and item.strip():
                analyses.append(f"- {item.strip()}")
                added_any = True

        if not added_any:
            analyses.append(empty_message)

    # 1. الأخطاء الإملائية والنحوية
    add_section(
        "الأخطاء الإملائية والنحوية:",
        gemini_result.get("language_errors") or [],
        "لم تُكتشف أخطاء لغوية محتملة.",
        [
            ("الصفحة", "page"),
            ("النص الأصلي", "original"),
            ("التصحيح المقترح", "correction"),
            ("السبب", "reason"),
        ],
    )

    # 2. أخطاء علامات الترقيم والمسافات
    add_section(
        "أخطاء علامات الترقيم والمسافات:",
        gemini_result.get("punctuation_errors") or [],
        "لم تُسجل ملاحظات في هذا القسم.",
        [
            ("الصفحة", "page"),
            ("النص الأصلي", "original"),
            ("التعديل المقترح", "correction"),
            ("السبب", "reason"),
        ],
    )

    # 3. ملاحظات المصطلحات
    add_section(
        "ملاحظات المصطلحات وتوحيد كتابتها:",
        gemini_result.get("terminology_notes") or [],
        "لم تُسجل ملاحظات على المصطلحات.",
        [
            ("الصفحة", "page"),
            ("المصطلح الأصلي", "original"),
            ("الصيغة المقترحة", "correction"),
            ("التوضيح", "reason"),
        ],
    )

    # 4. تحسينات الصياغة الأكاديمية
    add_section(
        "اقتراحات تحسين الصياغة الأكاديمية (اختيارية):",
        gemini_result.get("style_suggestions") or [],
        "لا توجد اقتراحات إضافية لتحسين الصياغة.",
        [
            ("الصفحة", "page"),
            ("الصياغة الأصلية", "original"),
            ("الصياغة المقترحة", "correction"),
            ("سبب الاقتراح", "reason"),
        ],
    )

    # 5. الملاحظات الأكاديمية
    add_section(
        "الملاحظات الأكاديمية:",
        gemini_result.get("academic_notes") or [],
        "لم تُسجل ملاحظات أكاديمية.",
        [
            ("الصفحة", "page"),
            ("العنوان", "title"),
            ("التوضيح", "description"),
            ("الاقتراح", "suggestion"),
        ],
    )

    # 6. الملاحظات العامة
    add_section(
        "ملاحظات عامة:",
        gemini_result.get("general_notes") or [],
        "لا توجد ملاحظات عامة.",
        [],
    )

    # التنبيه عند عدم اكتمال تحليل بعض الأجزاء
    if gemini_result.get("partial_success"):
        failed = gemini_result.get("failed_chunks") or []
        failed_text = ", ".join(map(str, failed)) if failed else "غير محددة"

        analyses.append(
            "\nتنبيه: التحليل غير مكتمل. "
            f"تعذر تحليل الأجزاء: {failed_text}"
        )
        analyses.append(
            "النتائج أعلاه تخص الأجزاء التي نجح Gemini في تحليلها فقط."
        )

    return "\n".join(analyses).strip()


def _analyze_with_ollama(text):
    """استخدام Ollama كخيار احتياطي عند تعذر Gemini."""
    chunks = split_text(text)

    if not chunks:
        return (
            "تعذر تقسيم النص للتحليل. "
            "يمكن الاستفادة من نتائج التدقيق الأخرى."
        )

    analyses = []
    failed_chunks = []

    for number, chunk in enumerate(chunks, start=1):
        print(
            f"بدء تحليل الجزء {number} من {len(chunks)} باستخدام Ollama...",
            flush=True,
        )

        try:
            answer = analyze_chunk(chunk, number, len(chunks))

            if answer:
                analyses.append(f"نتائج تحليل الجزء {number}:\n{answer}")
            else:
                failed_chunks.append(number)

        except urllib.error.URLError as error:
            print(
                f"تعذر الاتصال بخادم Ollama ({error.reason}). إيقاف المحاولات.",
                flush=True,
            )
            failed_chunks.extend(range(number, len(chunks) + 1))
            break

        except Exception as error:
            print(
                f"تعذر تحليل الجزء {number} باستخدام Ollama: {error}",
                flush=True,
            )
            failed_chunks.append(number)

    if not analyses:
        return (
            "تعذر إجراء تحليل المحتوى باستخدام Gemini أو Ollama. "
            "يمكن الاستفادة من نتائج التدقيق الأخرى. "
            "تحققي من إعدادات Gemini، ومن تشغيل Ollama وإمكانية الوصول إليه "
            "من بيئة الخادم."
        )

    final_result = "\n\n".join(analyses)

    if failed_chunks:
        final_result += (
            "\n\nتنبيه: تحليل Ollama غير مكتمل. "
            "تعذر تحليل الأجزاء: "
            + ", ".join(map(str, failed_chunks))
        )

    return final_result


def analyze_content(paragraphs, paragraph_page_map=None):
    """تحليل المحتوى الأكاديمي لنص مستند Word باستخدام Gemini أولاً."""
    raw_text = "\n".join(
        _extract_paragraph_text(paragraph).strip()
        for paragraph in paragraphs
        if _extract_paragraph_text(paragraph).strip()
    )

    if not raw_text:
        return "لم يتم العثور على نص قابل للتحليل."

    if len(raw_text) < MIN_TEXT_LENGTH:
        return (
            "النص قصير جدًا لإجراء تحليل أكاديمي موثوق. "
            "يرجى توفير نص أطول لتحليل وضوح الأفكار وترابطها والتكرار."
        )

    paged_text = _build_paged_text(paragraphs, paragraph_page_map)

    print("بدء تحليل المحتوى باستخدام Gemini...", flush=True)
    print("عدد أحرف النص المرسل إلى Gemini:", len(paged_text), flush=True)

    try:
        gemini_result = analyze_project(paged_text)

        if not isinstance(gemini_result, dict):
            raise TypeError(
                "أعاد gemini_checker نتيجة غير صالحة؛ المتوقع قاموس."
            )

        if gemini_result.get("success") or gemini_result.get("partial_success"):
            if gemini_result.get("success"):
                print("اكتمل تحليل Gemini بنجاح.", flush=True)
            else:
                print("اكتمل تحليل Gemini جزئياً مع وجود أجزاء متعذرة.", flush=True)

            gemini_result = _reconcile_result_pages(
                gemini_result, paragraphs, paragraph_page_map
            )
            return _format_gemini_result(gemini_result)

        print(
            "لم يكتمل تحليل Gemini. سيتم تجربة Ollama كخيار احتياطي.",
            flush=True,
        )
        print(
            "سبب تعذر Gemini:",
            gemini_result.get("message", "سبب غير محدد"),
            flush=True,
        )

    except Exception as error:
        print(
            f"حدث خطأ أثناء تحليل Gemini: "
            f"{type(error).__name__}: {error}. "
            "سيتم تجربة Ollama كخيار احتياطي.",
            flush=True,
        )

    return _analyze_with_ollama(paged_text)


def analyze_components(paragraphs, paragraph_page_map=None):
    """فحص مكونات مشروع التخرج بواسطة Gemini وفق دليل الكلية."""
    raw_text = "\n".join(
        _extract_paragraph_text(paragraph).strip()
        for paragraph in paragraphs
        if _extract_paragraph_text(paragraph).strip()
    )

    if not raw_text:
        return None, "لا يوجد نص لفحص مكونات المشروع."

    project_text = _build_paged_text(paragraphs, paragraph_page_map)

    print("بدء فحص مكونات المشروع بواسطة Gemini...", flush=True)
    print("عدد أحرف النص المرسل لفحص المكونات:", len(project_text), flush=True)

    try:
        components_result = analyze_project_components(project_text)

        if not isinstance(components_result, dict):
            return None, "أعاد Gemini نتيجة غير صالحة لفحص مكونات المشروع."

        if not components_result.get("success"):
            error_message = components_result.get(
                "message",
                "تعذر إكمال فحص مكونات المشروع.",
            )
            print(f"تعذر فحص مكونات المشروع: {error_message}", flush=True)
            return components_result, error_message

        print("اكتمل فحص مكونات المشروع بواسطة Gemini بنجاح.", flush=True)
        return components_result, None

    except Exception as error:
        error_message = str(error)
        print(
            f"حدث خطأ أثناء فحص مكونات المشروع: "
            f"{type(error).__name__}: {error}",
            flush=True,
        )
        return None, error_message
