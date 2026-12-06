import json
import urllib.request
import urllib.error

from gemini_checker import analyze_project, analyze_project_components


# إعدادات Ollama الاحتياطي
# ملاحظة: localhost في Render يشير إلى خادم Render نفسه،
# وليس إلى جهازك الشخصي.
OLLAMA_URL = "http://localhost:11434/api/generate"
MODEL_NAME = "qwen2.5:1.5b"

CHUNK_SIZE = 1800
REQUEST_TIMEOUT = 120
MIN_TEXT_LENGTH = 300


def split_text(text):
    """تقسيم النص إلى أجزاء مع الحفاظ على حدود الفقرات قدر الإمكان."""
    paragraphs = [
        paragraph.strip()
        for paragraph in text.splitlines()
        if paragraph.strip()
    ]

    chunks = []
    current_chunk = ""

    for paragraph in paragraphs:
        if len(paragraph) > CHUNK_SIZE:
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""

            for start in range(0, len(paragraph), CHUNK_SIZE):
                chunks.append(paragraph[start:start + CHUNK_SIZE])
            continue

        candidate = (
            current_chunk + "\n" + paragraph
            if current_chunk else paragraph
        )

        if len(candidate) <= CHUNK_SIZE:
            current_chunk = candidate
        else:
            if current_chunk:
                chunks.append(current_chunk)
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
- عند تحديد مشكلة، انقل العبارة الأصلية حرفيًا.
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
            "num_thread": 4
        }
    }).encode("utf-8")

    request = urllib.request.Request(
        OLLAMA_URL,
        data=payload,
        headers={"Content-Type": "application/json"}
    )

    with urllib.request.urlopen(
        request,
        timeout=REQUEST_TIMEOUT
    ) as response:
        result = json.loads(response.read().decode("utf-8"))

    return result.get("response", "").strip()

def _build_paged_text(paragraphs, paragraph_page_map=None):
    """
    بناء نص المستند مع إدراج علامات أرقام الصفحات (=== صفحة X ===)
    بالاعتماد على خريطة الفقرات، مع الحفاظ على النص العربي السليم من Word.
    """
    lines = []
    current_page = None

    for idx, paragraph in enumerate(paragraphs, start=1):
        clean = (paragraph or "").strip()
        if not clean:
            continue

        if paragraph_page_map:
            page = paragraph_page_map.get(idx)
            if page is not None and page != current_page:
                lines.append(f"\n=== صفحة {page} ===")
                current_page = page

        lines.append(clean)

    return "\n".join(lines).strip()

def _format_gemini_result(gemini_result):
    """تنسيق جميع نتائج Gemini سواء اكتمل التحليل أو اكتمل جزئياً."""

    analyses = []

    def add_section(title, items, empty_message, fields):
        analyses.append(f"\n{title}")

        if not items:
            analyses.append(empty_message)
            return

        for item in items:
            if isinstance(item, dict):
                lines = []

                for label, key in fields:
                    value = item.get(key)

                    if value is not None and str(value).strip():
                        lines.append(f"{label}: {str(value).strip()}")

                if lines:
                    analyses.append("- " + "\n".join(lines))

            elif isinstance(item, str) and item.strip():
                analyses.append(f"- {item.strip()}")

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

        failed_text = (
            ", ".join(map(str, failed))
            if failed else "غير محددة"
        )

        analyses.append(
            "\nتنبيه: التحليل غير مكتمل. "
            f"تعذر تحليل الأجزاء: {failed_text}"
        )

        analyses.append(
            "النتائج أعلاه تخص الأجزاء التي نجح Gemini في تحليلها فقط."
        )

    return "\n".join(analyses)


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
            flush=True
        )

        try:
            answer = analyze_chunk(
                chunk,
                number,
                len(chunks)
            )

            if answer:
                analyses.append(
                    f"نتائج تحليل الجزء {number}:\n{answer}"
                )
            else:
                failed_chunks.append(number)

        except urllib.error.URLError as error:
            print(
                f"تعذر الاتصال بخادم Ollama ({error.reason}). إيقاف المحاولات.",
                flush=True
            )
            failed_chunks.extend(range(number, len(chunks) + 1))
            break
            
        except Exception as error:
            print(
                f"تعذر تحليل الجزء {number} باستخدام Ollama: {error}",
                flush=True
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
        paragraph.strip()
        for paragraph in paragraphs
        if paragraph and paragraph.strip()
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
    print(
        "عدد أحرف النص المرسل إلى Gemini:",
        len(paged_text),
        flush=True
    )

    try:
        gemini_result = analyze_project(paged_text)

        if not isinstance(gemini_result, dict):
            raise TypeError(
                "أعاد gemini_checker نتيجة غير صالحة؛ المتوقع قاموس."
            )

        # قبول النجاح الكامل أو الجزئي والاحتفاظ بالنتائج.
        if (
            gemini_result.get("success")
            or gemini_result.get("partial_success")
        ):
            if gemini_result.get("success"):
                print(
                    "اكتمل تحليل Gemini بنجاح.",
                    flush=True
                )
            else:
                print(
                    "اكتمل تحليل Gemini جزئياً مع وجود أجزاء متعذرة.",
                    flush=True
                )

            return _format_gemini_result(gemini_result)

        print(
            "لم يكتمل تحليل Gemini. "
            "سيتم تجربة Ollama كخيار احتياطي.",
            flush=True
        )

        print(
            "سبب تعذر Gemini:",
            gemini_result.get("message", "سبب غير محدد"),
            flush=True
        )

    except Exception as error:
        print(
            f"حدث خطأ أثناء تحليل Gemini: "
            f"{type(error).__name__}: {error}. "
            "سيتم تجربة Ollama كخيار احتياطي.",
            flush=True
        )

    # الانتقال إلى Ollama فقط عند عدم وجود نتيجة كاملة أو جزئية من Gemini.
    return _analyze_with_ollama(raw_text)


def analyze_components(paragraphs, paragraph_page_map=None):
    """فحص مكونات مشروع التخرج بواسطة Gemini وفق دليل الكلية."""

    raw_text = "\n".join(
        paragraph.strip()
        for paragraph in paragraphs
        if paragraph and paragraph.strip()
    )

    if not raw_text:
        return None, "لا يوجد نص لفحص مكونات المشروع."

    project_text = _build_paged_text(paragraphs, paragraph_page_map)

    print(
        "بدء فحص مكونات المشروع بواسطة Gemini...",
        flush=True
    )

    print(
        "عدد أحرف النص المرسل لفحص المكونات:",
        len(project_text),
        flush=True
    )

    try:
        components_result = analyze_project_components(project_text)

        if not isinstance(components_result, dict):
            return None, "أعاد Gemini نتيجة غير صالحة لفحص مكونات المشروع."

        if not components_result.get("success"):
            error_message = components_result.get(
                "message",
                "تعذر إكمال فحص مكونات المشروع."
            )

            print(
                f"تعذر فحص مكونات المشروع: {error_message}",
                flush=True
            )

            return components_result, error_message

        print(
            "اكتمل فحص مكونات المشروع بواسطة Gemini بنجاح.",
            flush=True
        )

        return components_result, None

    except Exception as error:
        error_message = str(error)

        print(
            f"حدث خطأ أثناء فحص مكونات المشروع: "
            f"{type(error).__name__}: {error}",
            flush=True
        )

        return None, error_message
