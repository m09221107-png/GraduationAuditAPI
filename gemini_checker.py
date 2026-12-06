import os
import json
import time
import re
import random

from concurrent.futures import ThreadPoolExecutor, as_completed

from google import genai
from google.genai import types


# ============================================================
# إعدادات Gemini
# ============================================================

GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite"
]

GEMINI_TIMEOUT = 120000

MAX_RETRIES_PER_MODEL = 2

RETRY_DELAYS = [8, 18]

MAX_WORKERS = 2

FINAL_RETRY_DELAY = 30

CHUNK_SIZE = 5000


# ============================================================
# النتائج الافتراضية
# ============================================================

def _empty_result(message):
    return {
        "success": False,
        "partial_success": False,
        "message": message,
        "language_errors": [],
        "punctuation_errors": [],
        "terminology_notes": [],
        "style_suggestions": [],
        "academic_notes": [],
        "general_notes": [],
        "failed_chunks": []
    }


# ============================================================
# التعرف على أخطاء Gemini المؤقتة
# ============================================================

def _is_temporary_error(error):

    message = str(error).lower()

    temporary_codes = [
        "408",
        "429",
        "500",
        "502",
        "503",
        "504"
    ]

    temporary_words = [
        "timeout",
        "timed out",
        "temporarily unavailable",
        "service unavailable",
        "resource exhausted",
        "rate limit",
        "connection reset",
        "connection error",
        "internal server error",
        "deadline exceeded",
        "unavailable"
    ]

    status_code = getattr(error, "code", None)

    if status_code in [408, 429, 500, 502, 503, 504]:
        return True

    if any(code in message for code in temporary_codes):
        return True

    if any(word in message for word in temporary_words):
        return True

    return False


# ============================================================
# قراءة استجابة التحليل الأكاديمي
# ============================================================

def _parse_json_response(response_text):

    if not response_text:
        raise ValueError("استجابة Gemini فارغة.")

    result_text = response_text.strip()

    if result_text.startswith("```"):

        result_text = re.sub(
            r"^```(?:json)?\s*",
            "",
            result_text,
            flags=re.IGNORECASE
        )

        result_text = re.sub(
            r"\s*```$",
            "",
            result_text
        ).strip()

    try:
        result = json.loads(result_text)

    except json.JSONDecodeError:

        start = result_text.find("{")
        end = result_text.rfind("}")

        if start == -1 or end == -1 or end <= start:
            raise ValueError(
                "لم يتم العثور على JSON صالح في استجابة Gemini."
            )

        result = json.loads(result_text[start:end + 1])

    if not isinstance(result, dict):
        raise ValueError("نتيجة Gemini ليست كائن JSON.")

    # الأقسام المطلوبة في نتيجة التدقيق
    sections = [
        "language_errors",
        "punctuation_errors",
        "terminology_notes",
        "style_suggestions",
        "academic_notes",
        "general_notes"
    ]

    # التأكد من أن كل قسم عبارة عن قائمة
    for section in sections:

        items = result.get(section, [])

        if not isinstance(items, list):
            raise ValueError(
                f"تنسيق القسم {section} غير صحيح."
            )

        result[section] = items

    # الأقسام التي يجب أن تحتوي على عناصر من نوع Dictionary
    dictionary_sections = [
        "language_errors",
        "punctuation_errors",
        "terminology_notes",
        "style_suggestions",
        "academic_notes"
    ]

    for section in dictionary_sections:

        if not all(
            isinstance(item, dict)
            for item in result[section]
        ):
            raise ValueError(
                f"بعض عناصر القسم {section} غير صحيحة."
            )

    # توحيد الملاحظات العامة إلى نصوص
    normalized_general_notes = []

    for item in result["general_notes"]:

        if isinstance(item, str):
            note = item.strip()

        elif isinstance(item, dict):
            note = (
                item.get("description")
                or item.get("text")
                or item.get("note")
                or item.get("title")
                or ""
            )
            note = str(note).strip()

        else:
            continue

        if note:
            normalized_general_notes.append(note)

    result["general_notes"] = normalized_general_notes

    return {
        section: result[section]
        for section in sections
    }


# ============================================================
# تقسيم النص إلى أجزاء
# ============================================================

def split_text_into_chunks(
    text,
    chunk_size=CHUNK_SIZE
):

    paragraphs = text.splitlines()

    chunks = []

    current_chunk = ""

    for paragraph in paragraphs:

        paragraph = paragraph.strip()

        if not paragraph:
            continue

        if len(paragraph) > chunk_size:

            if current_chunk:

                chunks.append(current_chunk)

                current_chunk = ""

            for start in range(
                0,
                len(paragraph),
                chunk_size
            ):

                chunks.append(
                    paragraph[start:start + chunk_size]
                )

            continue

        candidate = (
            current_chunk + "\n" + paragraph
            if current_chunk
            else paragraph
        )

        if len(candidate) <= chunk_size:

            current_chunk = candidate

        else:

            if current_chunk:
                chunks.append(current_chunk)

            current_chunk = paragraph

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


# ============================================================
# بناء تعليمات التحليل الأكاديمي
# ============================================================

def _build_prompt(chunk, chunk_index, total_chunks):

    is_first_chunk = chunk_index == 0
    is_last_chunk = chunk_index == total_chunks - 1

    if is_last_chunk:
        chunk_position = (
            "هذا هو الجزء الأخير من المشروع. "
            "لا تسجل انقطاع النص إلا إذا ظهر دليل واضح على عدم اكتمال الفكرة."
        )
    else:
        chunk_position = (
            "هذا ليس الجزء الأخير من المشروع. "
            "قد تكون الجمل والأفكار مستمرة في الأجزاء التالية. "
            "لا تعتبر نهاية هذا الجزء دليلاً على نقص المحتوى."
        )

    return f"""
أنت مراجع أكاديمي ومدقق لغوي متخصص في مشاريع التخرج
في مجال تقنية المعلومات.

مهمتك تدقيق النص التالي بدقة، مع الحفاظ على المعنى العلمي
وعدم اختراع معلومات أو أخطاء غير موجودة.

رقم الجزء: {chunk_index + 1} من {total_chunks}
هل هو الجزء الأول؟ {"نعم" if is_first_chunk else "لا"}
هل هو الجزء الأخير؟ {"نعم" if is_last_chunk else "لا"}

{chunk_position}

أولاً: الأخطاء اللغوية والإملائية:
- اكتشف الأخطاء الإملائية والنحوية والصرفية الواضحة.
- انقل النص الأصلي حرفياً.
- اقترح التصحيح بأقل تعديل ممكن.
- اذكر سبب التصحيح.
- لا تعتبر تحسين الأسلوب خطأً لغوياً.
- لا تكرر الخطأ نفسه.
- لا تسجل إلا الأخطاء الواضحة.
- تأكد من مواضع الهمزة.
- تأكد من علامات الترقيم ومواضعها.

ثانياً: الملاحظات الأكاديمية:
- افحص وضوح مشكلة المشروع وأهدافه.
- افحص ترابط الأفكار وتسلسلها.
- لاحظ التكرار الواضح.
- اذكر المعلومات التي تحتاج إلى توضيح إذا كان ذلك مؤثراً.
- لا تخترع مراجع أو معلومات أو نتائج.
- لا تحكم على اكتمال المشروع من جزء واحد.
- لا تخلط بين منهجية المشروع الحالي ومنهجيات الدراسات السابقة.

ثالثاً: الملاحظات العامة:
- اذكر الملاحظات العامة المهمة فقط.
- لا تكرر الملاحظات الموجودة في الأقسام السابقة.
- لا تضف ملاحظات شكلية بسيطة.
- اربط كل ملاحظة بدليل واضح.

قواعد مهمة:
- الدقة أهم من عدد الملاحظات.
- لا تخترع أخطاء لإظهار أن التحليل قام بعمله.
- إذا لم توجد ملاحظات في قسم، أعد قائمة فارغة.
- استخدم اللغة العربية.
- أعد JSON صالحاً فقط دون Markdown أو نص إضافي.

استخدم البنية التالية بالضبط:

{{
    "language_errors": [
        {{
            "page": null,
            "original": "النص الأصلي",
            "correction": "التصحيح المقترح",
            "reason": "سبب الخطأ والتصحيح",
            "confidence": "high"
        }}
    ],
    "punctuation_errors": [
        {{
            "page": null,
            "original": "المصطلح الأصلي",
            "correction": "المصطلح المقترح",
            "reason": "سبب توحيد المصطلح"
        }}
    ],
    "terminology_notes": [
        {{
            "page": null,
            "original": "المصطلح الأصلي",
            "correction": "المصطلح المقترح",
            "reason": "سبب توحيد المصطلح"
        }}
    ],
    "style_suggestions": [
        {{
            "page": null,
            "original": "الصياغة الأصلية",
            "correction": "الصياغة المقترحة",
            "reason": "سبب اقتراح تحسين الصياغة"
        }}
    ],
    "academic_notes": [
        {{
            "page": null,
            "title": "عنوان الملاحظة",
            "description": "شرح المشكلة والدليل عليها",
            "suggestion": "اقتراح التحسين",
            "severity": "medium"
        }}
    ],
    "general_notes": [
        "ملاحظة عامة"
    ]
}}

النص المراد تدقيقه:

{chunk}
"""


# ============================================================
# تصفية ملاحظات انقطاع النص الناتجة عن التقسيم
# ============================================================

def _is_chunk_boundary_note(note):

    if not isinstance(note, dict):
        return False

    text = " ".join([
        str(note.get("title", "")),
        str(note.get("description", "")),
        str(note.get("suggestion", ""))
    ]).lower()

    boundary_phrases = [
        "انقطاع النص",
        "انقطاع في النص",
        "نهاية الجزء",
        "نهاية هذا الجزء",
        "نهاية القطعة",
        "حدود التقسيم",
        "بسبب التقسيم",
        "توقف النص",
        "توقف عند نهاية",
        "عدم اكتمال الفقرة في نهاية",
        "عدم اكتمال النص في نهاية",
        "انتهى النص عند",
        "النص مقطوع عند"
    ]

    return any(
        phrase in text
        for phrase in boundary_phrases
    )


# ============================================================
# تجميع النتائج وإزالة التكرار
# ============================================================

def _remove_duplicates(results_by_chunk, total_chunks):

    sections = [
        "language_errors",
        "punctuation_errors",
        "terminology_notes",
        "style_suggestions",
        "academic_notes",
        "general_notes"
    ]

    all_results = {
        section: []
        for section in sections
    }

    # جمع نتائج جميع الأجزاء
    for index in range(1, total_chunks + 1):

        result = results_by_chunk.get(index)

        if not result:
            continue

        for section in sections:

            items = result.get(section, [])

            if section == "academic_notes" and index < total_chunks:
                items = [
                    note for note in items
                    if not _is_chunk_boundary_note(note)
                ]

            all_results[section].extend(items)

    # إزالة التكرار مع الاحتفاظ بسبب كل ملاحظة
    unique_results = {}

    for section in sections:

        seen = set()
        unique_results[section] = []

        for item in all_results[section]:

            if isinstance(item, dict):

                if section == "academic_notes":

                    key = (
                        item.get("title", ""),
                        item.get("description", ""),
                        item.get("suggestion", "")
                    )

                else:

                    original = str(
                        item.get("original", "")
                    ).strip()

                    correction = str(
                        item.get("correction", "")
                    ).strip()

                    reason = str(
                        item.get("reason")
                        or item.get("explanation")
                        or ""
                    ).strip()

                    key = (
                        original,
                        correction,
                        reason
                    )

                    # تجاهل التصحيحات التي لا تغير النص
                    if section in [
                        "language_errors",
                        "punctuation_errors",
                        "terminology_notes",
                        "style_suggestions"
                    ]:

                        normalized_original = re.sub(
                            r"\s+",
                            " ",
                            original
                        )

                        normalized_correction = re.sub(
                            r"\s+",
                            " ",
                            correction
                        )

                        if (
                            normalized_original
                            and normalized_original
                            == normalized_correction
                        ):
                            continue

            else:

                key = str(item).strip()

            if key not in seen:

                seen.add(key)

                # الاحتفاظ بالعنصر كاملاً، بما فيه reason
                unique_results[section].append(item)

    return unique_results


# ============================================================
# تحليل جزء واحد باستخدام Gemini
# ============================================================

def _analyze_single_chunk(
    api_key,
    chunk,
    chunk_index,
    total_chunks
):

    prompt = _build_prompt(
        chunk,
        chunk_index,
        total_chunks
    )

    model_offset = (
        chunk_index - 1
    ) % len(GEMINI_MODELS)

    model_order = (
        GEMINI_MODELS[model_offset:]
        + GEMINI_MODELS[:model_offset]
    )

    last_error = None

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=GEMINI_TIMEOUT,
            retry_options=types.HttpRetryOptions(
                attempts=1
            )
        )
    )

    try:

        for model in model_order:

            print(
                f"الجزء {chunk_index}: تجربة النموذج {model}.",
                flush=True
            )

            for attempt in range(
                MAX_RETRIES_PER_MODEL
            ):

                try:

                    print(
                        f"الجزء {chunk_index} - "
                        f"{model} - المحاولة {attempt + 1}.",
                        flush=True
                    )

                    response = client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0,
                            max_output_tokens=4096,
                            response_mime_type="application/json"
                        )
                    )

                    result = _parse_json_response(
                        response.text
                    )

                    print(
                        f"نجح تحليل الجزء {chunk_index} "
                        f"باستخدام {model}.",
                        flush=True
                    )

                    return result

                except Exception as error:

                    last_error = error

                    print(
                        f"فشل الجزء {chunk_index} "
                        f"باستخدام {model}: "
                        f"{type(error).__name__}: {error}",
                        flush=True
                    )

                    if not _is_temporary_error(error):
                        break

                    if attempt == MAX_RETRIES_PER_MODEL - 1:
                        break

                    wait_time = (
                        RETRY_DELAYS[attempt]
                        + random.uniform(0, 3)
                    )

                    print(
                        f"انتظار {wait_time:.1f} ثانية "
                        f"قبل إعادة المحاولة.",
                        flush=True
                    )

                    time.sleep(wait_time)

            print(
                f"الانتقال إلى النموذج التالي "
                f"للجزء {chunk_index}.",
                flush=True
            )

        raise RuntimeError(
            f"فشل النموذجان في تحليل الجزء {chunk_index}. "
            f"آخر خطأ: {last_error}"
        )

    finally:

        try:
            client.close()
        except Exception:
            pass


# ============================================================
# عامل تحليل مستقل
# ============================================================

def _analyze_chunk_worker(
    api_key,
    chunk,
    chunk_index,
    total_chunks
):

    try:

        result = _analyze_single_chunk(
            api_key,
            chunk,
            chunk_index,
            total_chunks
        )

        return chunk_index, result, None

    except Exception as error:

        print(
            f"تعذر تحليل الجزء {chunk_index}: {error}",
            flush=True
        )

        return chunk_index, None, str(error)


# ============================================================
# التحليل الأكاديمي الكامل
# ============================================================

def analyze_project(text):

    if not isinstance(text, str) or not text.strip():

        return _empty_result(
            "لا يوجد نص كافٍ للتحليل."
        )

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key or not api_key.strip():

        return _empty_result(
            "مفتاح Gemini API غير موجود في متغيرات البيئة."
        )

    api_key = api_key.strip()

    chunks = split_text_into_chunks(text)

    if not chunks:

        return _empty_result(
            "تعذر تقسيم نص المشروع للتحليل."
        )

    total_chunks = len(chunks)

    print(
        f"عدد أجزاء المشروع للتحليل: {total_chunks}",
        flush=True
    )

    print(
        "سيتم استخدام نظام المحاولة والانتقال التلقائي بين النموذجين:",
        flush=True
    )

    for model in GEMINI_MODELS:
        print(f"- {model}", flush=True)

    results_by_chunk = {}

    failed_chunks = {}

    # المرحلة الأولى: تحليل الأجزاء بالتوازي.

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = []

        for index, chunk in enumerate(
            chunks,
            start=1
        ):

            future = executor.submit(
                _analyze_chunk_worker,
                api_key,
                chunk,
                index,
                total_chunks
            )

            futures.append(future)

        for future in as_completed(futures):

            try:

                chunk_index, result, error = future.result()

                if error is None and result is not None:

                    results_by_chunk[chunk_index] = result

                    print(
                        f"تم تسجيل نتائج الجزء {chunk_index} بنجاح.",
                        flush=True
                    )

                else:

                    failed_chunks[chunk_index] = (
                        error or "نتيجة التحليل فارغة."
                    )

                    print(
                        f"تم تسجيل فشل الجزء {chunk_index}.",
                        flush=True
                    )

            except Exception as error:

                print(
                    f"حدث خطأ أثناء استلام نتيجة إحدى المهام: {error}",
                    flush=True
                )

    # المرحلة الثانية: إعادة محاولة الأجزاء الفاشلة.

    if failed_chunks:

        print(
            "بدء المرحلة النهائية لإعادة تحليل الأجزاء الفاشلة.",
            flush=True
        )

        failed_indexes = sorted(
            failed_chunks.keys()
        )

        for chunk_index in failed_indexes:

            print(
                f"إعادة المحاولة النهائية للجزء {chunk_index}.",
                flush=True
            )

            print(
                f"انتظار {FINAL_RETRY_DELAY} ثانية قبل إعادة المحاولة.",
                flush=True
            )

            time.sleep(FINAL_RETRY_DELAY)

            try:

                result = _analyze_single_chunk(
                    api_key,
                    chunks[chunk_index - 1],
                    chunk_index,
                    total_chunks
                )

                results_by_chunk[chunk_index] = result

                failed_chunks.pop(chunk_index, None)

                print(
                    f"نجحت إعادة تحليل الجزء {chunk_index}.",
                    flush=True
                )

            except Exception as error:

                failed_chunks[chunk_index] = str(error)

                print(
                    f"فشلت المحاولة النهائية للجزء "
                    f"{chunk_index}: {error}",
                    flush=True
                )

    # المرحلة الثالثة: تجميع النتائج.

    final_results = _remove_duplicates(
        results_by_chunk,
        total_chunks
    )

    language_errors = final_results["language_errors"]
    punctuation_errors = final_results["punctuation_errors"]
    terminology_notes = final_results["terminology_notes"]
    style_suggestions = final_results["style_suggestions"]
    academic_notes = final_results["academic_notes"]
    general_notes = final_results["general_notes"]

    completed_count = len(results_by_chunk)

    failed_indexes = sorted(
        failed_chunks.keys()
    )

    print(
        f"الأجزاء الناجحة: {completed_count} من {total_chunks}",
        flush=True
    )

    if failed_indexes:

        print(
            f"الأجزاء التي تعذر تحليلها: {failed_indexes}",
            flush=True
        )

        return {
            "success": False,
            "partial_success": completed_count > 0,
            "message": (
                "التحليل غير مكتمل. "
                f"نجح تحليل {completed_count} من {total_chunks} أجزاء."
            ),
            "language_errors": language_errors,
            "punctuation_errors": punctuation_errors,
            "terminology_notes": terminology_notes,
            "style_suggestions": style_suggestions,
            "academic_notes": academic_notes,
            "general_notes": general_notes,
            "failed_chunks": failed_indexes
        }

    print(
        "اكتمل تحليل جميع أجزاء المشروع بنجاح.",
        flush=True
    )

    print(
        f"الأخطاء اللغوية: {len(language_errors)}",
        flush=True
    )

    print(
        f"الملاحظات الأكاديمية: {len(academic_notes)}",
        flush=True
    )

    print(
        f"الملاحظات العامة: {len(general_notes)}",
        flush=True
    )

    return {
        "success": True,
        "partial_success": False,
        "message": "اكتمل تحليل جميع أجزاء المشروع بنجاح.",

        "language_errors": language_errors,
        "punctuation_errors": punctuation_errors,
        "terminology_notes": terminology_notes,
        "style_suggestions": style_suggestions,

        "academic_notes": academic_notes,
        "general_notes": general_notes,

        "failed_chunks": []
    }
