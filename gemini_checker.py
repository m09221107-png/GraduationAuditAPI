
import os
import json
import time
import re
import random

from concurrent.futures import ThreadPoolExecutor, as_completed

from google import genai
from google.genai import types


# أسماء النماذج الحالية دون تغيير
GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite"
]

GEMINI_TIMEOUT = 120000

# محاولتان لكل نموذج، ثم الانتقال تلقائياً للنموذج الآخر
MAX_RETRIES_PER_MODEL = 2

RETRY_DELAYS = [8, 18]

MAX_WORKERS = 2

FINAL_RETRY_DELAY = 30

CHUNK_SIZE = 5000


def _empty_result(message):
    return {
        "success": False,
        "partial_success": False,
        "message": message,
        "language_errors": [],
        "academic_notes": [],
        "general_notes": [],
        "failed_chunks": []
    }


def _is_temporary_error(error):
    """التعرف على أخطاء الاتصال والضغط المؤقت."""

    message = str(error).lower()

    temporary_codes = [
        "408", "429", "500", "502", "503", "504"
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


def _parse_json_response(response_text):
    """تنظيف استجابة Gemini وتحويلها إلى JSON."""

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

    language_errors = result.get("language_errors", [])
    academic_notes = result.get("academic_notes", [])
    general_notes = result.get("general_notes", [])

    if not isinstance(language_errors, list):
        raise ValueError("تنسيق الأخطاء اللغوية غير صحيح.")

    if not isinstance(academic_notes, list):
        raise ValueError("تنسيق الملاحظات الأكاديمية غير صحيح.")

    if not isinstance(general_notes, list):
        raise ValueError("تنسيق الملاحظات العامة غير صحيح.")

    if not all(isinstance(item, dict) for item in language_errors):
        raise ValueError("بعض الأخطاء اللغوية غير صحيحة.")

    if not all(isinstance(item, dict) for item in academic_notes):
        raise ValueError("بعض الملاحظات الأكاديمية غير صحيحة.")

    if not all(isinstance(item, str) for item in general_notes):
        raise ValueError("بعض الملاحظات العامة غير صحيحة.")

    return {
        "language_errors": language_errors,
        "academic_notes": academic_notes,
        "general_notes": general_notes
    }


def split_text_into_chunks(text, chunk_size=CHUNK_SIZE):
    """تقسيم النص مع المحافظة على الفقرات قدر الإمكان."""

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

            for start in range(0, len(paragraph), chunk_size):
                chunks.append(
                    paragraph[start:start + chunk_size]
                )

            continue

        candidate = (
            current_chunk + "\n" + paragraph
            if current_chunk else paragraph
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



def _build_prompt(chunk, chunk_index, total_chunks):

    is_first_chunk = chunk_index == 1
    is_last_chunk = chunk_index == total_chunks

    if is_last_chunk:
        chunk_position = (
            "هذا هو الجزء الأخير من المشروع. "
            "يمكنك تقييم نهاية المشروع، لكن لا تفترض أن النص ناقص "
            "لمجرد أنه ينتهي بعنوان أو نقطتين أو عبارة تمهيدية. "
            "لا تسجل انقطاع النص إلا إذا كان هناك دليل واضح "
            "على أن المشروع انتهى فعلاً وسط جملة أو فكرة غير مكتملة."
        )
    else:
        chunk_position = (
            "هذا ليس الجزء الأخير من المشروع. "
            "توجد أجزاء أخرى بعده، وقد تكون تكملة أي جملة أو عنوان "
            "أو فكرة تظهر في نهاية هذا الجزء موجودة في الجزء التالي. "
            "ممنوع اعتبار نهاية هذا الجزء نهاية للمشروع. "
            "ممنوع تسجيل ملاحظة انقطاع النص أو عدم اكتمال الفكرة "
            "بسبب أن النص توقف عند نهاية هذه القطعة."
        )

    return f"""
أنت مراجع أكاديمي متخصص في مراجعة مشاريع التخرج في مجال تقنية المعلومات.

أنت تحلل جزءاً من مشروع تخرج مقسم إلى أجزاء متتابعة.
هذا الجزء ليس بالضرورة نصاً مستقلاً أو مكتملاً.

معلومات الجزء:
- رقم الجزء: {chunk_index}
- عدد الأجزاء الكلي: {total_chunks}
- هل هو الجزء الأول؟: {"نعم" if is_first_chunk else "لا"}
- هل هو الجزء الأخير؟: {"نعم" if is_last_chunk else "لا"}

تعليمات مهمة جداً بشأن حدود الأجزاء:

{chunk_position}

- نهاية الجزء الحالي قد تكون مجرد حد تقني ناتج عن تقسيم الملف.
- لا تعتبر توقف النص عند نهاية الجزء دليلاً على نقص المحتوى.
- لا تعتبر عنواناً مثل "مشكلة المشروع:" غير مكتمل لمجرد ظهوره في نهاية الجزء.
- لا تسجل ملاحظة مثل "انقطاع النص في نهاية الجزء" أو
  "عدم اكتمال الفقرة في نهاية النص" بسبب حدود التقسيم.
- لا تستنتج غياب تكملة الفكرة من الجزء الحالي؛ فقد تكون في الجزء التالي.
- لا تحكم على اكتمال المشروع أو الفصل من جزء منفرد.
- قيّم فقط المعلومات والعبارات التي يظهر عليها دليل واضح داخل النص.
- لا تخترع تكملة للنص ولا تفترض وجود مشكلة غير مثبتة.

راجع النص المرفق بدقة، ولا تقدم إلا الملاحظات التي يوجد عليها دليل واضح.

أخرج النتيجة بصيغة JSON صحيحة فقط، دون Markdown أو أي نص خارج JSON.

استخدم البنية التالية بالضبط:

{{
    "language_errors": [
        {{
            "original": "العبارة الأصلية",
            "correction": "التصحيح المقترح",
            "reason": "سبب التصحيح",
            "confidence": "high"
        }}
    ],
    "academic_notes": [
        {{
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

أولاً: التدقيق اللغوي

- اكتشف الأخطاء الإملائية والنحوية والصرفية الواضحة فقط.
- انقل العبارة الأصلية كما وردت حرفياً.
- اقترح أقل تعديل ممكن لإصلاح الخطأ.
- لا تعتبر تحسين الأسلوب أو إعادة الصياغة خطأً لغوياً.
- لا تعتبر المسافات وعلامات الترقيم وتنسيق المصطلحات التقنية أخطاء لغوية.
- لا تعتبر الأسماء الشخصية وأسماء الجامعات والأماكن والمصطلحات التقنية أخطاء لمجرد عدم شيوعها.
- لا تقترح حذف كلمات أو إضافة معلومات غير موجودة.
- لا تكرر العبارة أو الخطأ نفسه.
- لا تسجل إلا الأخطاء ذات الثقة العالية.

ثانياً: المراجعة الأكاديمية

- افحص وضوح مشكلة المشروع وأهدافه وفكرته.
- افحص ترابط الأفكار وتسلسلها.
- لاحظ التكرار الواضح الذي يمكن إثباته من النص.
- حدد المعلومات التي تحتاج إلى توضيح إذا كان غيابها مؤثراً.
- اربط كل ملاحظة بعبارة أو موضع واضح من النص.
- لا تعتبر الفكرة غير مكتملة لمجرد أن شرحها لم ينته في هذا الجزء.
- لا تسجل ملاحظة عن انقطاع النص بسبب نهاية الجزء.

قواعد مهمة عند مراجعة المنهجية والدراسات السابقة:

- ميّز بين المشروع الحالي والدراسات السابقة.
- لا تعتبر المنهجية المذكورة في دراسة سابقة هي منهجية المشروع الحالي.
- لا تعتبر اختلاف منهجيات الدراسات السابقة عن منهجية المشروع الحالي تضارباً.
- لا تسجل تضارباً إلا إذا وردت عبارتان متعارضتان تصفان منهجية المشروع الحالي نفسه.
- لا تفترض أن كل معلومة غير موجودة في هذا الجزء غير موجودة في بقية المشروع.
- لا تحكم على اكتمال فصل أو مشروع كامل من جزء واحد.
- لا تخترع مراجع أو معلومات أو نتائج.

ثالثاً: الملاحظات العامة

- أضف الملاحظات المهمة فقط.
- لا تكرر الملاحظات السابقة.
- لا تضف ملاحظات شكلية بسيطة.
- لا تذكر مشكلة إلا إذا كان لها دليل واضح.

قواعد الثقة والأهمية:

- confidence: استخدم high فقط للأخطاء اللغوية الواضحة.
- severity: استخدم high للمشكلات الأكاديمية المؤثرة، وmedium للمشكلات التي تحتاج تحسيناً، وlow للملاحظات البسيطة.
- الدقة أهم من عدد الملاحظات.
- لا تخترع أخطاء لإظهار أن التحليل قام بعمله.
- إذا لم تجد مشكلة، أعد قائمة فارغة للقسم المعني.
- اكتب باللغة العربية مع إبقاء المصطلحات التقنية كما هي عند الحاجة.
- أعد JSON صالحاً يمكن قراءته باستخدام json.loads.

النص المراد تحليله:

{chunk}
"""


def _analyze_single_chunk(
    api_key,
    chunk,
    chunk_index,
    total_chunks
):
    """
    تحليل الجزء باستخدام النموذجين بالتتابع.
    إذا فشل الأول ينتقل إلى الثاني.
    """

    prompt = _build_prompt(
        chunk,
        chunk_index,
        total_chunks
    )

    # تغيير أولوية النماذج بين الأجزاء
    # حتى لا يعتمد جميع الأجزاء على نموذج واحد.
    model_order = GEMINI_MODELS[
        (chunk_index - 1) % len(GEMINI_MODELS):
    ] + GEMINI_MODELS[
        :(chunk_index - 1) % len(GEMINI_MODELS)
    ]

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

            for attempt in range(MAX_RETRIES_PER_MODEL):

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

                    result = _parse_json_response(response.text)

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

                    # الأخطاء غير المؤقتة لا تحتاج تكرار
                    if not _is_temporary_error(error):
                        break

                    # انتهت محاولات هذا النموذج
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
                f"الانتقال إلى النموذج التالي للجزء {chunk_index}.",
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


def _analyze_chunk_worker(
    api_key,
    chunk,
    chunk_index,
    total_chunks
):
    """عامل مستقل لمعالجة جزء واحد دون إيقاف بقية الأجزاء."""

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


def _remove_duplicates(results_by_chunk, total_chunks):

    all_language_errors = []
    all_academic_notes = []
    all_general_notes = []

    for index in range(1, total_chunks + 1):

        result = results_by_chunk.get(index)

        if not result:
            continue

        all_language_errors.extend(
            result["language_errors"]
        )

        all_academic_notes.extend(
            result["academic_notes"]
        )

        all_general_notes.extend(
            result["general_notes"]
        )

    unique_language_errors = []
    seen_language_errors = set()

    for item in all_language_errors:

        key = (
            item.get("original", ""),
            item.get("correction", "")
        )

        if key not in seen_language_errors:
            seen_language_errors.add(key)
            unique_language_errors.append(item)

    unique_academic_notes = []
    seen_academic_notes = set()

    for item in all_academic_notes:

        key = (
            item.get("title", ""),
            item.get("description", "")
        )

        if key not in seen_academic_notes:
            seen_academic_notes.add(key)
            unique_academic_notes.append(item)

    unique_general_notes = list(
        dict.fromkeys(all_general_notes)
    )

    return (
        unique_language_errors,
        unique_academic_notes,
        unique_general_notes
    )



def analyze_project(text):
    """
    تحليل المشروع باستخدام نموذجين من Gemini.
    كل جزء لديه آلية إعادة محاولة وانتقال تلقائي.
    """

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

    # المرحلة الأولى: تحليل الأجزاء بالتوازي
    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = []

        for index, chunk in enumerate(chunks, start=1):

            future = executor.submit(
                _analyze_chunk_worker,
                api_key,
                chunk,
                index,
                total_chunks
            )

            futures.append(future)

        # جمع نتائج جميع المهام بعد اكتمالها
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

    # المرحلة الثانية: إعادة محاولة الأجزاء الفاشلة
    if failed_chunks:

        print(
            "بدء المرحلة النهائية لإعادة تحليل الأجزاء الفاشلة.",
            flush=True
        )

        failed_indexes = sorted(failed_chunks.keys())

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

    # المرحلة الثالثة: تجميع نتائج الأجزاء الناجحة
    (
        language_errors,
        academic_notes,
        general_notes
    ) = _remove_duplicates(
        results_by_chunk,
        total_chunks
    )

    completed_count = len(results_by_chunk)

    failed_indexes = sorted(failed_chunks.keys())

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
        "academic_notes": academic_notes,
        "general_notes": general_notes,
        "failed_chunks": []
    }

# ============================================================
# التحقق المستقل من مكونات مشروع التخرج وفق دليل الكلية
# لا يؤثر هذا الفحص في نتائج التدقيق اللغوي أو الأكاديمي
# ============================================================

PROJECT_COMPONENTS = [
    {
        "id": "title_page",
        "name": "صفحة العنوان",
        "required": True
    },
    {
        "id": "quran_page",
        "name": "صفحة الآية القرآنية",
        "required": True
    },
    {
        "id": "department_approval",
        "name": "صفحة الاعتماد من القسم",
        "required": True
    },
    {
        "id": "abstracts",
        "name": "الملخص باللغتين العربية والإنجليزية",
        "required": True
    },
    {
        "id": "dedication",
        "name": "صفحة الإهداء",
        "required": True
    },
    {
        "id": "acknowledgements",
        "name": "صفحة شكر وتقدير",
        "required": True
    },
    {
        "id": "table_of_contents",
        "name": "قائمة المحتويات (الفهرس)",
        "required": True
    },
    {
        "id": "tables_list",
        "name": "قائمة الجداول",
        "required": False
    },
    {
        "id": "figures_list",
        "name": "قائمة الرسومات والأشكال",
        "required": False
    },
    {
        "id": "abbreviations_list",
        "name": "قائمة المختصرات المستعملة",
        "required": False
    },
    {
        "id": "symbols_list",
        "name": "قائمة الرموز",
        "required": False
    },
    {
        "id": "project_chapters",
        "name": "فصول المشروع، ويبدأ بفصل المقدمة",
        "required": True
    },
    {
        "id": "conclusions",
        "name": "الخلاصة والاستنتاجات والتوصيات",
        "required": True
    },
    {
        "id": "references",
        "name": "قائمة المراجع",
        "required": True
    },
    {
        "id": "appendices",
        "name": "الملاحق",
        "required": False
    }
]


def _empty_components_result(message):
    """إرجاع نتيجة فارغة عند تعذر التحقق."""

    return {
        "success": False,
        "message": message,
        "components": [
            {
                "id": item["id"],
                "name": item["name"],
                "required": item["required"],
                "status": "غير مؤكد",
                "evidence": "",
                "note": "تعذر التحقق من هذا المكوّن."
            }
            for item in PROJECT_COMPONENTS
        ]
    }


def _parse_components_response(response_text):
    """تحويل استجابة فحص المكونات إلى بيانات منظمة."""

    if not response_text:
        raise ValueError("استجابة Gemini الخاصة بالمكونات فارغة.")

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
                "لم يتم العثور على JSON صالح في نتيجة فحص المكونات."
            )

        result = json.loads(result_text[start:end + 1])

    if not isinstance(result, dict):
        raise ValueError("نتيجة فحص المكونات ليست كائن JSON.")

    returned_components = result.get("components")

    if not isinstance(returned_components, list):
        raise ValueError("قائمة المكونات في استجابة Gemini غير صحيحة.")

    allowed_statuses = {
        "موجود",
        "غير موجود",
        "غير مؤكد",
        "غير مطلوب"
    }

    returned_by_id = {}

    for component in returned_components:

        if not isinstance(component, dict):
            continue

        component_id = component.get("id")

        if component_id not in {
            item["id"] for item in PROJECT_COMPONENTS
        }:
            continue

        status = component.get("status")

        if status not in allowed_statuses:
            continue

        returned_by_id[component_id] = component

    final_components = []

    for required_component in PROJECT_COMPONENTS:

        component_id = required_component["id"]
        returned = returned_by_id.get(component_id)

        if returned is None:
            final_components.append({
                "id": component_id,
                "name": required_component["name"],
                "required": required_component["required"],
                "status": "غير مؤكد",
                "evidence": "",
                "note": "لم يقدم Gemini نتيجة واضحة لهذا المكوّن."
            })
            continue

        status = returned.get("status")

        # لا نسمح باعتبار المكونات الإلزامية غير مطلوبة.
        if required_component["required"] and status == "غير مطلوب":
            status = "غير مؤكد"

        # المكونات الاختيارية لا تعتبر مخالفة عند عدم وجودها.
        if not required_component["required"] and status == "غير موجود":
            status = "غير مطلوب"

        final_components.append({
            "id": component_id,
            "name": required_component["name"],
            "required": required_component["required"],
            "status": status,
            "evidence": str(
                returned.get("evidence", "")
            ).strip(),
            "note": str(
                returned.get("note", "")
            ).strip()
        })

    return final_components


def analyze_project_components(text):
    """
    التحقق من مكونات مشروع التخرج الخمسة عشر وفق دليل الكلية.

    هذه الوظيفة مستقلة عن analyze_project،
    ولا تضيف نتائجها إلى مخالفات التنسيق.
    """

    if not isinstance(text, str) or not text.strip():
        return _empty_components_result(
            "لا يوجد نص كافٍ للتحقق من مكونات المشروع."
        )

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key or not api_key.strip():
        return _empty_components_result(
            "مفتاح Gemini API غير موجود في متغيرات البيئة."
        )

    api_key = api_key.strip()

    components_description = "\n".join(
        [
            (
                f"- المعرف: {item['id']}\n"
                f"  المكوّن: {item['name']}\n"
                f"  إلزامي: {'نعم' if item['required'] else 'لا، اختياري'}"
            )
            for item in PROJECT_COMPONENTS
        ]
    )

    prompt = f"""
أنت مراجع أكاديمي متخصص في تدقيق مشاريع التخرج
بكلية تقنية المعلومات - جامعة مصراتة.

مهمتك هي التحقق من وجود مكونات المشروع وفق القائمة
المأخوذة من دليل الكلية.

أمامك النص الكامل المستخرج من مشروع التخرج.
افحص المشروع كاملاً قبل إصدار أي حكم.

المكونات المطلوب التحقق منها:

{components_description}

قواعد التحقق:

1. افحص النص كاملاً، ولا تحكم على غياب مكوّن
   لمجرد أنك لم تجده في بداية المشروع أو نهايته.

2. استخدم حالة "موجود" عندما تجد دليلاً واضحاً
   على وجود المكوّن في المشروع.

3. استخدم حالة "غير موجود" للمكوّن الإلزامي فقط،
   عندما يكون غيابه واضحاً بعد فحص النص كاملاً.

4. استخدم حالة "غير مؤكد" عندما لا يكفي النص
   لإثبات وجود المكوّن أو غيابه.

5. المكونات الاختيارية هي:
   - قائمة الجداول.
   - قائمة الرسومات والأشكال.
   - قائمة المختصرات المستعملة.
   - قائمة الرموز.
   - الملاحق.

   إذا لم يظهر دليل على الحاجة إليها أو وجودها،
   فاستخدم حالة "غير مطلوب"، ولا تعتبر غيابها مخالفة.

6. بالنسبة إلى الملخص:
   تحقق من وجود ملخص باللغة العربية وملخص باللغة الإنجليزية.
   يجب أن يكون كل ملخص في صفحة مستقلة.
   راعِ ترتيب الملخصين حسب لغة المشروع.
   إذا وجدت ملخصاً واحداً فقط، فلا تعتبر المكوّن مكتملاً.

7. بالنسبة إلى فصول المشروع:
   تحقق من وجود الفصول، وأن يبدأ المشروع بفصل المقدمة.
   لا تعتبر مجرد ذكر كلمة "المقدمة" داخل النص دليلاً كافياً
   على وجود فصل المقدمة.

8. بالنسبة إلى قائمة المحتويات:
   تحقق من وجود قائمة فعلية للمحتويات،
   وليس مجرد ورود عبارة "قائمة المحتويات" في نص عادي.

9. لا تعتمد على مجرد ذكر اسم المكوّن داخل فقرة
   لإثبات وجود صفحة أو قسم مستقل له.

10. لا تخترع أرقام صفحات أو أدلة غير موجودة في النص.

11. لا تخلط بين ذكر أحد المكونات في الشرح النظري
    وبين وجوده فعلياً ضمن مكونات المشروع.

12. إذا تعذر التأكد من استقلال صفحة معينة من النص المستخرج،
    فاستخدم "غير مؤكد" بدلاً من الجزم.

13. لا تضف مكونات جديدة خارج القائمة المحددة.

14. لا تقدم أحكاماً تتعلق بالتنسيق أو الخطوط أو الهوامش.
    هذه المهمة خاصة بوجود مكونات المشروع فقط.

أعد النتيجة بصيغة JSON صحيحة فقط، دون Markdown،
وفق البنية التالية:

{{
    "components": [
        {{
            "id": "title_page",
            "status": "موجود",
            "evidence": "الدليل الذي ظهر في نص المشروع",
            "note": "ملاحظة مختصرة"
        }}
    ]
}}

يجب أن تتضمن النتيجة جميع المعرفات الخمسة عشر
كما وردت في القائمة، دون حذف أي مكوّن.

النص الكامل للمشروع:

{text}
"""

    client = None
    last_error = None

    try:
        client = genai.Client(
            api_key=api_key,
            http_options=types.HttpOptions(
                timeout=GEMINI_TIMEOUT,
                retry_options=types.HttpRetryOptions(
                    attempts=1
                )
            )
        )

        for model in GEMINI_MODELS:

            print(
                f"بدء التحقق من مكونات المشروع باستخدام {model}.",
                flush=True
            )

            for attempt in range(MAX_RETRIES_PER_MODEL):

                try:
                    response = client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0,
                            max_output_tokens=4096,
                            response_mime_type="application/json"
                        )
                    )

                    components = _parse_components_response(
                        response.text
                    )

                    print(
                        "اكتمل التحقق من مكونات المشروع بواسطة Gemini.",
                        flush=True
                    )

                    return {
                        "success": True,
                        "message": "اكتمل التحقق من مكونات المشروع.",
                        "components": components
                    }

                except Exception as error:

                    last_error = error

                    print(
                        f"فشل فحص المكونات باستخدام {model}: "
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
                        f"إعادة المحاولة بعد {wait_time:.1f} ثانية.",
                        flush=True
                    )

                    time.sleep(wait_time)

            print(
                "الانتقال إلى نموذج Gemini التالي لفحص المكونات.",
                flush=True
            )

        raise RuntimeError(
            f"تعذر فحص مكونات المشروع باستخدام النموذجين. "
            f"آخر خطأ: {last_error}"
        )

    except Exception as error:

        print(
            f"فشل التحقق من مكونات المشروع: {error}",
            flush=True
        )

        return _empty_components_result(
            "تعذر إكمال التحقق من مكونات المشروع بواسطة Gemini."
        )

    finally:

        if client is not None:
            try:
                client.close()
            except Exception:
                pass
