
import os
import json
import time
import re
import random

from concurrent.futures import ThreadPoolExecutor

from google import genai
from google.genai import types


# أسماء النموذجين
GEMINI_MODELS = [
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite"
]

# مهلة الاتصال بالمللي ثانية
GEMINI_TIMEOUT = 120000

# عدد المحاولات الإجمالي لكل جزء
MAX_RETRIES = 5

# فترات الانتظار بين المحاولات
RETRY_DELAYS = [15, 30, 60, 90]

# عدد النماذج التي تعمل بالتوازي
MAX_WORKERS = 2


def _empty_result(message):
    """إرجاع نتيجة فارغة مع توضيح سبب الفشل."""

    return {
        "success": False,
        "message": message,
        "language_errors": [],
        "academic_notes": [],
        "general_notes": []
    }


def _is_temporary_error(error):
    """تحديد ما إذا كان الخطأ مؤقتًا ويمكن إعادة المحاولة."""

    error_message = str(error).lower()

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
        "deadline exceeded"
    ]

    if any(code in error_message for code in temporary_codes):
        return True

    if any(word in error_message for word in temporary_words):
        return True

    status_code = getattr(error, "code", None)

    if status_code in [408, 429, 500, 502, 503, 504]:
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
        return json.loads(result_text)

    except json.JSONDecodeError:

        start = result_text.find("{")
        end = result_text.rfind("}")

        if start == -1 or end == -1 or end <= start:
            raise ValueError(
                "لم يتم العثور على كائن JSON في استجابة Gemini."
            )

        json_text = result_text[start:end + 1]

        return json.loads(json_text)


def split_text_into_chunks(text, chunk_size=5000):
    """
    تقسيم نص المشروع إلى أجزاء مع المحافظة على الفقرات قدر الإمكان.
    """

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

            for i in range(0, len(paragraph), chunk_size):
                chunks.append(
                    paragraph[i:i + chunk_size]
                )

            continue

        if len(current_chunk) + len(paragraph) + 1 <= chunk_size:

            if current_chunk:
                current_chunk += "\n" + paragraph
            else:
                current_chunk = paragraph

        else:

            chunks.append(current_chunk)
            current_chunk = paragraph

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


def _build_prompt(chunk, chunk_index, total_chunks):
    """إنشاء تعليمات تحليل الجزء."""

    return f"""
أنت مراجع أكاديمي متخصص في مراجعة مشاريع التخرج في مجال تقنية المعلومات.

أنت تحلل جزءًا من مشروع تخرج، وليس المشروع كاملًا.
راجع النص المرفق بدقة، ولا تقدم إلا الملاحظات التي يوجد عليها دليل واضح في هذا الجزء.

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
- انقل العبارة الأصلية كما وردت حرفيًا.
- اقترح أقل تعديل ممكن لإصلاح الخطأ.
- لا تعتبر تحسين الأسلوب أو إعادة الصياغة خطأً لغويًا.
- لا تعتبر المسافات وعلامات الترقيم وتنسيق المصطلحات التقنية أخطاء لغوية.
- لا تعتبر الأسماء الشخصية وأسماء الجامعات والأماكن والمصطلحات التقنية أخطاء لمجرد عدم شيوعها.
- لا تقترح حذف كلمات أو إضافة معلومات غير موجودة.
- لا تكرر العبارة أو الخطأ نفسه.
- إذا كان التصحيح يعتمد على السياق وغير مؤكد، فلا تسجله.
- لا تسجل إلا الأخطاء ذات الثقة العالية.
- لا تسجل العبارة على أنها خطأ إذا كان التصحيح المقترح مطابقًا للأصل.
- لا تغيّر زمن الفعل أو صياغة الجملة لمجرد تفضيل أسلوب آخر.

ثانياً: المراجعة الأكاديمية

- افحص وضوح مشكلة المشروع وأهدافه وفكرته.
- افحص ترابط الأفكار وتسلسلها.
- لاحظ التكرار الواضح الذي يمكن إثباته من النص.
- حدد المعلومات التي تحتاج إلى توضيح إذا كان غيابها مؤثرًا.
- اربط كل ملاحظة بعبارة أو موضع واضح من النص.

قواعد مهمة جدًا عند مراجعة المنهجية والدراسات السابقة:

- ميّز بين المشروع الحالي والدراسات السابقة.
- لا تعتبر المنهجية المذكورة في دراسة سابقة هي منهجية المشروع الحالي.
- لا تعتبر اختلاف منهجيات الدراسات السابقة عن منهجية المشروع الحالي تضاربًا.
- لا تسجل تضاربًا في المنهجية إلا إذا وردت عبارتان متعارضتان بوضوح تصفان منهجية المشروع الحالي نفسه.
- لا تفترض أن كل معلومة غير موجودة في هذا الجزء غير موجودة في بقية المشروع.
- لا تحكم على اكتمال فصل أو مشروع كامل من جزء واحد.
- لا تعتبر نهاية الجزء دليلًا على نقص فصل أو عنوان أو فقرة.
- لا تخترع مراجع أو معلومات أو نتائج.

ثالثاً: الملاحظات العامة

- أضف فقط الملاحظات المهمة التي لا تندرج ضمن القسمين السابقين.
- لا تكرر أي ملاحظة سبق تسجيلها داخل هذا الجزء.
- لا تضف ملاحظات شكلية أو اقتراحات تجميلية بسيطة.
- لا تذكر مشكلة إلا إذا كان لها دليل واضح.

رابعاً: الثقة والأهمية

- confidence: استخدم high فقط للأخطاء اللغوية الواضحة.
- severity: استخدم high للمشكلات الأكاديمية المؤثرة، وmedium للمشكلات التي تحتاج تحسينًا، وlow للملاحظات البسيطة.
- لا ترفع درجة الخطورة دون دليل.

قواعد نهائية:

- الدقة أهم من عدد الملاحظات.
- لا تخترع أخطاء لإظهار أن التحليل قام بعمله.
- إذا لم تجد مشكلة واضحة، أعد قائمة فارغة للقسم المعني.
- اجعل النصوص التفسيرية باللغة العربية، مع إبقاء المصطلحات التقنية وأسماء الحقول كما هي عند الحاجة.
- أعد JSON صالحًا يمكن قراءته باستخدام json.loads.

هذا الجزء رقم {chunk_index} من أصل {total_chunks}.

النص المراد تحليله:

{chunk}
"""


def _analyze_single_chunk(
    client,
    model,
    chunk,
    chunk_index,
    total_chunks
):
    """تحليل جزء واحد باستخدام النموذج المحدد."""

    print(
        f"بدء تحليل الجزء {chunk_index} من {total_chunks} "
        f"باستخدام {model}..."
    )

    prompt = _build_prompt(
        chunk,
        chunk_index,
        total_chunks
    )

    response = None
    last_error = None

    for attempt in range(MAX_RETRIES):

        try:

            print(
                f"الاتصال بـ {model} لتحليل الجزء {chunk_index}..."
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

            break

        except Exception as error:

            last_error = error

            print(
                f"خطأ Gemini في الجزء {chunk_index} "
                f"باستخدام {model} "
                f"المحاولة {attempt + 1}: "
                f"{type(error).__name__}: {error}"
            )

            if not _is_temporary_error(error):
                raise

            if attempt == MAX_RETRIES - 1:
                raise

            wait_time = (
                RETRY_DELAYS[attempt] + random.uniform(0, 5)
            )

            print(
                f"إعادة محاولة الجزء {chunk_index} "
                f"بعد {wait_time:.1f} ثانية."
            )

            time.sleep(wait_time)

    if response is None:

        if last_error:
            raise last_error

        raise RuntimeError(
            f"لم يتم الحصول على استجابة للجزء {chunk_index}."
        )

    result_text = response.text

    if not result_text or not result_text.strip():
        raise ValueError(
            f"أعاد Gemini استجابة فارغة للجزء {chunk_index}."
        )

    result = _parse_json_response(result_text)

    if not isinstance(result, dict):
        raise ValueError(
            f"نتيجة الجزء {chunk_index} ليست كائن JSON."
        )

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

    print(
        f"اكتمل تحليل الجزء {chunk_index} باستخدام {model}."
    )

    return {
        "language_errors": language_errors,
        "academic_notes": academic_notes,
        "general_notes": general_notes
    }


def _analyze_model_chunks(api_key, model, assigned_chunks, total_chunks):
    """
    تشغيل نموذج واحد على الأجزاء المخصصة له.
    كل نموذج يعمل داخل عامل مستقل وباتصال مستقل.
    """

    client = None
    model_results = []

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

        for chunk_index, chunk in assigned_chunks:

            result = _analyze_single_chunk(
                client=client,
                model=model,
                chunk=chunk,
                chunk_index=chunk_index,
                total_chunks=total_chunks
            )

            model_results.append(
                (chunk_index, result)
            )

        return model_results

    finally:

        if client is not None:

            try:
                client.close()

            except Exception as close_error:

                print(
                    f"تعذر إغلاق اتصال {model}: {close_error}"
                )


def analyze_project(text):
    """
    تحليل المشروع باستخدام نموذجين من Gemini بالتوازي،
    ثم تجميع النتائج حسب ترتيب الأجزاء.
    """

    if not isinstance(text, str) or not text.strip():
        return _empty_result("لا يوجد نص كافٍ للتحليل.")

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key or not api_key.strip():
        return _empty_result(
            "مفتاح Gemini API غير موجود في متغيرات البيئة."
        )

    api_key = api_key.strip()

    chunks = split_text_into_chunks(
        text,
        chunk_size=5000
    )

    if not chunks:
        return _empty_result(
            "تعذر تقسيم نص المشروع للتحليل."
        )

    total_chunks = len(chunks)

    print(
        f"عدد أجزاء المشروع للتحليل: {total_chunks}"
    )

    print(
        "سيتم استخدام النموذجين بالتوازي:"
    )

    for model in GEMINI_MODELS:
        print(f"- {model}")

    # توزيع الأجزاء بالتناوب بين النموذجين
    first_model_chunks = [
        (index, chunk)
        for index, chunk in enumerate(chunks, start=1)
        if index % 2 == 1
    ]

    second_model_chunks = [
        (index, chunk)
        for index, chunk in enumerate(chunks, start=1)
        if index % 2 == 0
    ]

    results_by_chunk = {}

    try:

        print(
            f"{GEMINI_MODELS[0]} سيحلل "
            f"{len(first_model_chunks)} أجزاء."
        )

        print(
            f"{GEMINI_MODELS[1]} سيحلل "
            f"{len(second_model_chunks)} أجزاء."
        )

        # تشغيل النموذجين في الوقت نفسه
        with ThreadPoolExecutor(
            max_workers=MAX_WORKERS
        ) as executor:

            first_future = executor.submit(
                _analyze_model_chunks,
                api_key,
                GEMINI_MODELS[0],
                first_model_chunks,
                total_chunks
            )

            second_future = executor.submit(
                _analyze_model_chunks,
                api_key,
                GEMINI_MODELS[1],
                second_model_chunks,
                total_chunks
            )

            # استلام نتائج النموذج الأول
            first_results = first_future.result()

            # استلام نتائج النموذج الثاني
            second_results = second_future.result()

        # جمع النتائج من النموذجين
        for chunk_index, result in first_results:
            results_by_chunk[chunk_index] = result

        for chunk_index, result in second_results:
            results_by_chunk[chunk_index] = result

        # التأكد من اكتمال جميع الأجزاء
        if len(results_by_chunk) != total_chunks:
            raise RuntimeError(
                "لم تكتمل نتائج جميع أجزاء المشروع."
            )

        all_language_errors = []
        all_academic_notes = []
        all_general_notes = []

        # تجميع النتائج وفق ترتيب أجزاء المشروع
        for chunk_index in range(1, total_chunks + 1):

            result = results_by_chunk[chunk_index]

            all_language_errors.extend(
                result["language_errors"]
            )

            all_academic_notes.extend(
                result["academic_notes"]
            )

            all_general_notes.extend(
                result["general_notes"]
            )

        # إزالة تكرار الأخطاء اللغوية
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

        # إزالة تكرار الملاحظات الأكاديمية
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

        # إزالة تكرار الملاحظات العامة
        unique_general_notes = list(
            dict.fromkeys(all_general_notes)
        )

        print(
            "اكتمل تحليل جميع أجزاء المشروع باستخدام النموذجين."
        )

        print(
            f"الأخطاء اللغوية: {len(unique_language_errors)}"
        )

        print(
            f"الملاحظات الأكاديمية: {len(unique_academic_notes)}"
        )

        print(
            f"الملاحظات العامة: {len(unique_general_notes)}"
        )

        return {
            "success": True,
            "message": "اكتمل تحليل جميع أجزاء المشروع بنجاح.",
            "language_errors": unique_language_errors,
            "academic_notes": unique_academic_notes,
            "general_notes": unique_general_notes
        }

    except json.JSONDecodeError as error:

        print(f"خطأ في قراءة JSON: {error}")

        return _empty_result(
            f"تعذر قراءة نتائج Gemini بصيغة JSON. "
            f"السطر: {error.lineno}، العمود: {error.colno}."
        )

    except Exception as error:

        error_message = (
            f"تعذر إجراء التحليل باستخدام Gemini: "
            f"{type(error).__name__}: {error}"
        )

        print(error_message)

        # الحفاظ على الانتقال إلى Ollama عند فشل Gemini
        return _empty_result(error_message)
