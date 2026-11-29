
import json
import urllib.request
import urllib.error
from gemini_checker import analyze_project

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
            chunks.append(current_chunk)
            current_chunk = paragraph

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def analyze_chunk(chunk, number, total):
    """إرسال جزء واحد إلى النموذج وتحليل محتواه."""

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


def analyze_content(paragraphs):
    """تحليل المحتوى الأكاديمي لنص مستند Word."""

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
            # المحاولة الأولى: استخدام Gemini
    print("بدء تحليل المحتوى باستخدام Gemini...", flush=True)

    try:
        print("عدد أحرف النص المرسل إلى Gemini:", len(text), flush=True)
        gemini_result = analyze_project(text)
        
        if gemini_result.get("success"):
            analyses = []

            language_errors = gemini_result.get("language_errors", [])
            academic_notes = gemini_result.get("academic_notes", [])
            general_notes = gemini_result.get("general_notes", [])

            analyses.append("نتائج التدقيق اللغوي:")

            if language_errors:
                for error in language_errors:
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

            print("اكتمل تحليل Gemini بنجاح.", flush=True)

            return "\n".join(analyses)

        print(
            "تعذر تحليل Gemini، سيتم الانتقال إلى Ollama.",
            flush=True
        )

    except Exception as error:
        print(
            f"حدث خطأ في Gemini: {error}. سيتم الانتقال إلى Ollama.",
            flush=True
        )

    chunks = split_text(text)

    analyses = []
    failed_chunks = []

    for number, chunk in enumerate(chunks, start=1):
        print(
            f"بدء تحليل الجزء {number} من {len(chunks)}...",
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
                f"تعذر تحليل الجزء {number}: {error}",
                flush=True
            )
            failed_chunks.append(number)

    if not analyses:
        return (
            "تعذر إجراء تحليل المحتوى حاليًا. "
            "يمكن الاستفادة من نتائج التدقيق الأخرى."
        )

    final_result = "\n\n".join(analyses)

    if failed_chunks:
        final_result += (
            "\n\nتنبيه: التحليل غير مكتمل. "
            "تعذر تحليل الأجزاء: "
            + ", ".join(map(str, failed_chunks))
        )

    return final_result
