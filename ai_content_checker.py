
import json
import urllib.request
import urllib.error

from gemini_checker import (
    analyze_project,
    analyze_project_components
)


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


def _format_gemini_result(gemini_result):
    """تنسيق نتائج Gemini سواء اكتمل التحليل أو اكتمل جزئياً."""

    analyses = []

    language_errors = gemini_result.get("language_errors") or []
    academic_notes = gemini_result.get("academic_notes") or []
    general_notes = gemini_result.get("general_notes") or []

    analyses.append("نتائج التدقيق اللغوي:")

    if language_errors:
        for error in language_errors:
            if not isinstance(error, dict):
                continue

            analyses.append(
                f"- النص الأصلي: {error.get('original', '')}\n"
                f"التصحيح المقترح: {error.get('correction', '')}\n"
                f"السبب: {error.get('reason', '')}"
            )
    else:
        analyses.append("لم تُكتشف أخطاء لغوية محتملة.")

    analyses.append("\nالملاحظات الأكاديمية:")

    if academic_notes:
        for note in academic_notes:
            if not isinstance(note, dict):
                continue

            analyses.append(
                f"- {note.get('title', 'ملاحظة')}\n"
                f"التوضيح: {note.get('description', '')}\n"
                f"الاقتراح: {note.get('suggestion', '')}"
            )
    else:
        analyses.append("لم تُسجل ملاحظات أكاديمية.")

    analyses.append("\nملاحظات عامة:")

    if general_notes:
        for note in general_notes:
            analyses.append(f"- {note}")
    else:
        analyses.append("لا توجد ملاحظات عامة.")

    # توضيح أن النتيجة جزئية إذا تعذر تحليل بعض الأجزاء.
    if gemini_result.get("partial_success"):
        failed = gemini_result.get("failed_chunks") or []

        if failed:
            failed_text = ", ".join(map(str, failed))
        else:
            failed_text = "غير محددة"

        analyses.append(
            "\nتنبيه: التحليل غير مكتمل. "
            "تعذر تحليل الأجزاء: "
            f"{failed_text}"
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


def analyze_content(paragraphs):
    """تحليل المحتوى الأكاديمي لنص مستند Word باستخدام Gemini أولاً."""

    text = "\n".join(
        paragraph.strip()
        for paragraph in paragraphs
        if paragraph and paragraph.strip()
    )

    if not text:
        return "لم يتم العثور على نص قابل للتحليل."

    if len(text) < MIN_TEXT_LENGTH:
        return (
            "النص قصير جدًا لإجراء تحليل أكاديمي موثوق. "
            "يرجى توفير نص أطول لتحليل وضوح الأفكار وترابطها والتكرار."
        )

    print("بدء تحليل المحتوى باستخدام Gemini...", flush=True)
    print(
        "عدد أحرف النص المرسل إلى Gemini:",
        len(text),
        flush=True
    )

    try:
        gemini_result = analyze_project(text)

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
    return _analyze_with_ollama(text)

def analyze_components(paragraphs):
    """
    التحقق من مكونات مشروع التخرج الخمسة عشر
    باستخدام Gemini بصورة مستقلة عن تحليل المحتوى الأكاديمي.
    """

    text = "\n".join(
        paragraph.strip()
        for paragraph in paragraphs
        if paragraph and paragraph.strip()
    )

    if not text:
        return {
            "success": False,
            "message": "لم يتم العثور على نص قابل للتحقق.",
            "components": []
        }

    print(
        "بدء التحقق من مكونات المشروع باستخدام Gemini...",
        flush=True
    )

    print(
        "عدد أحرف النص المرسل لفحص المكونات:",
        len(text),
        flush=True
    )

    try:
        result = analyze_project_components(text)

        if not isinstance(result, dict):
            raise TypeError(
                "أعاد Gemini نتيجة غير صالحة لفحص المكونات."
            )

        if result.get("success"):
            print(
                "اكتمل التحقق من مكونات المشروع بنجاح.",
                flush=True
            )
        else:
            print(
                "تعذر إكمال التحقق من مكونات المشروع:",
                result.get("message", "سبب غير محدد"),
                flush=True
            )

        return result

    except Exception as error:

        print(
            f"حدث خطأ أثناء التحقق من مكونات المشروع: "
            f"{type(error).__name__}: {error}",
            flush=True
        )

        return {
            "success": False,
            "message": "حدث خطأ أثناء التحقق من مكونات المشروع.",
            "components": []
        }
