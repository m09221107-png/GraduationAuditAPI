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
# مكونات المشروع وفق دليل الكلية
# ============================================================

PROJECT_COMPONENTS = [
    {
        "id": "title_page",
        "name": "صفحة العنوان",
        "required": True,
        "instruction": "تحقق من وجود صفحة عنوان المشروع."
    },
    {
        "id": "quran_page",
        "name": "صفحة الآية القرآنية",
        "required": True,
        "instruction": "تحقق من وجود صفحة تتضمن آية قرآنية."
    },
    {
        "id": "department_approval",
        "name": "صفحة الاعتماد من القسم",
        "required": True,
        "instruction": "تحقق من وجود صفحة الاعتماد من القسم."
    },
    {
        
"id": "abstracts",
"name": "الملخص باللغتين العربية والإنجليزية",
"required": True,
"instruction": (
    "تحقق من وجود ملخص باللغة العربية وملخص باللغة الإنجليزية داخل المشروع. "
    "إذا وجدت الملخصين معًا، فاجعل الحالة 'موجود' حتى لو لم يكن كل منهما في صفحة مستقلة. "
    "إذا وجدت ملخصًا واحدًا فقط، فاجعل الحالة 'غير موجود'. "
    "إذا تعذر التأكد من وجود أحد الملخصين، فاجعل الحالة 'غير مؤكد'. "
    "شرط استقلال كل ملخص في صفحة منفصلة لا يحدد حالة وجود المكوّن، "
    "بل يجب ذكر عدم تحقق هذا الشرط في حقل note فقط. "
    "إذا كان الملخصان موجودين دون أن يكون كل منهما في صفحة مستقلة، "
    "استخدم الملاحظة التالية: "
    "'الملخصان موجودان، لكن يجب تخصيص صفحة مستقلة لكل ملخص وفق دليل الكلية.' "
    "اذكر في evidence وجود الملخص العربي والملخص الإنجليزي، "
    "ولا تصنفهما على أنهما غير موجودين بسبب عدم استقلال الصفحتين."
)

    },
    {
        "id": "dedication",
        "name": "صفحة الإهداء",
        "required": True,
        "instruction": "تحقق من وجود صفحة الإهداء."
    },
    {
        "id": "acknowledgements",
        "name": "صفحة شكر وتقدير",
        "required": True,
        "instruction": "تحقق من وجود صفحة الشكر والتقدير."
    },
    {
        "id": "table_of_contents",
        "name": "قائمة المحتويات (الفهرس)",
        "required": True,
        "instruction": "تحقق من وجود قائمة المحتويات أو الفهرس."
    },
    {
        "id": "tables_list",
        "name": "قائمة الجداول",
        "required": False,
        "instruction": "تحقق من وجود قائمة الجداول إن وجدت جداول."
    },
    {
        "id": "figures_list",
        "name": "قائمة الرسومات والأشكال",
        "required": False,
        "instruction": "تحقق من وجود قائمة الرسومات والأشكال إن وجدت."
    },
    {
        "id": "abbreviations_list",
        "name": "قائمة المختصرات المستعملة",
        "required": False,
        "instruction": "تحقق من وجود قائمة المختصرات إن وجدت."
    },
    {
        "id": "symbols_list",
        "name": "قائمة الرموز",
        "required": False,
        "instruction": "تحقق من وجود قائمة الرموز إن وجدت."
    },
    {
        "id": "project_chapters",
        "name": "فصول المشروع",
        "required": True,
        "instruction": (
            "تحقق من وجود فصول المشروع، وأن يبدأ بفصل المقدمة."
        )
    },
    {
        "id": "conclusion_recommendations",
        "name": "الخاتمة والاستنتاجات والتوصيات",
        "required": True,
        "instruction": (
            "تحقق من وجود الخاتمة والاستنتاجات والتوصيات."
        )
    },
    {
        "id": "references",
        "name": "قائمة المراجع",
        "required": True,
        "instruction": "تحقق من وجود قائمة المراجع."
    },
    {
        "id": "appendices",
        "name": "الملاحق",
        "required": False,
        "instruction": "تحقق من وجود الملاحق إن وجدت."
    }
]

VALID_COMPONENT_STATUSES = {
    "موجود",
    "غير موجود",
    "غير مؤكد",
    "غير مطلوب"
}


# ============================================================
# النتائج الافتراضية
# ============================================================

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


def _empty_components_result(message):
    return {
        "success": False,
        "message": message,
        "components": [],
        "summary": {
            "total": len(PROJECT_COMPONENTS),
            "present": 0,
            "missing": 0,
            "uncertain": 0,
            "not_required": 0
        }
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

        result = json.loads(
            result_text[start:end + 1]
        )

    if not isinstance(result, dict):

        raise ValueError(
            "نتيجة Gemini ليست كائن JSON."
        )

    language_errors = result.get(
        "language_errors",
        []
    )

    academic_notes = result.get(
        "academic_notes",
        []
    )

    general_notes = result.get(
        "general_notes",
        []
    )

    if not isinstance(language_errors, list):
        raise ValueError("تنسيق الأخطاء اللغوية غير صحيح.")

    if not isinstance(academic_notes, list):
        raise ValueError("تنسيق الملاحظات الأكاديمية غير صحيح.")

    if not isinstance(general_notes, list):
        raise ValueError("تنسيق الملاحظات العامة غير صحيح.")

    if not all(
        isinstance(item, dict)
        for item in language_errors
    ):
        raise ValueError("بعض الأخطاء اللغوية غير صحيحة.")

    if not all(
        isinstance(item, dict)
        for item in academic_notes
    ):
        raise ValueError("بعض الملاحظات الأكاديمية غير صحيحة.")

    if not all(
        isinstance(item, str)
        for item in general_notes
    ):
        raise ValueError("بعض الملاحظات العامة غير صحيحة.")

    return {
        "language_errors": language_errors,
        "academic_notes": academic_notes,
        "general_notes": general_notes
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

def _build_prompt(
    chunk,
    chunk_index,
    total_chunks
):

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
            "أو فكرة في الجزء التالي. "
            "ممنوع اعتبار نهاية هذا الجزء نهاية للمشروع. "
            "ممنوع تسجيل ملاحظة انقطاع النص أو عدم اكتمال الفكرة "
            "بسبب توقف النص عند حد هذا الجزء."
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
- لا تعتبر عنواناً مثل "مشكلة المشروع:" غير مكتمل لمجرد ظهوره قرب نهاية الجزء.
- لا تسجل ملاحظة مثل "انقطاع النص في نهاية الجزء".
- لا تسجل ملاحظة "عدم اكتمال الفقرة في نهاية النص" بسبب حدود التقسيم.
- لا تستنتج غياب تكملة الفكرة من الجزء الحالي.
- لا تحكم على اكتمال المشروع أو الفصل من جزء منفرد.
- قيّم المعلومات والعبارات التي يظهر عليها دليل واضح داخل النص.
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

def _remove_duplicates(
    results_by_chunk,
    total_chunks
):

    all_language_errors = []

    all_academic_notes = []

    all_general_notes = []

    for index in range(
        1,
        total_chunks + 1
    ):

        result = results_by_chunk.get(index)

        if not result:
            continue

        all_language_errors.extend(
            result["language_errors"]
        )

        chunk_notes = result["academic_notes"]

        # لا نأخذ ملاحظات انقطاع النص من الأجزاء الوسيطة.
        # نحتفظ بتقييم الجزء الأخير لأنه نهاية المشروع فعلاً.

        if index < total_chunks:

            chunk_notes = [
                note
                for note in chunk_notes
                if not _is_chunk_boundary_note(note)
            ]

        all_academic_notes.extend(chunk_notes)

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

    (
        language_errors,
        academic_notes,
        general_notes
    ) = _remove_duplicates(
        results_by_chunk,
        total_chunks
    )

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
# قراءة استجابة فحص مكونات المشروع
# ============================================================

def _parse_components_response(response_text):

    if not response_text:

        raise ValueError(
            "استجابة Gemini لفحص المكونات فارغة."
        )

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

        data = json.loads(result_text)

    except json.JSONDecodeError:

        start = result_text.find("{")
        end = result_text.rfind("}")

        if start < 0 or end <= start:

            raise ValueError(
                "لم يتم العثور على JSON صالح في استجابة فحص المكونات."
            )

        data = json.loads(
            result_text[start:end + 1]
        )

    if not isinstance(data, dict):

        raise ValueError(
            "نتيجة فحص المكونات ليست كائن JSON."
        )

    raw_components = data.get("components")

    if not isinstance(raw_components, list):

        raise ValueError(
            "قائمة مكونات المشروع غير موجودة أو غير صحيحة."
        )

    received = {}

    for item in raw_components:

        if not isinstance(item, dict):
            continue

        component_id = str(
            item.get("id", "")
        ).strip()

        if component_id:
            received[component_id] = item

    normalized = []

    for definition in PROJECT_COMPONENTS:

        item = received.get(
            definition["id"],
            {}
        )

        status = str(
            item.get("status", "غير مؤكد")
        ).strip()

        if status not in VALID_COMPONENT_STATUSES:
            status = "غير مؤكد"

        if (
            not definition["required"]
            and status == "غير موجود"
        ):

            applicability = str(
                item.get("applicability", "")
            ).strip()

            if applicability == "لا ينطبق":
                status = "غير مطلوب"

        evidence = str(
            item.get("evidence", "")
        ).strip()

        details = str(
            item.get("details", "")
        ).strip()

        # لا نقبل وجود مكون دون دليل.

        if status == "موجود" and not evidence:
            status = "غير مؤكد"

        # لا يمكن اعتبار عنصر مطلوب غير مطلوب.

        if (
            status == "غير مطلوب"
            and definition["required"]
        ):
            status = "غير مؤكد"

        normalized.append({
            "id": definition["id"],
            "name": definition["name"],
            "required": definition["required"],
            "status": status,
            "evidence": evidence,
            "details": details
        })

    summary = {
        "total": len(normalized),

        "present": sum(
            1 for item in normalized
            if item["status"] == "موجود"
        ),

        "missing": sum(
            1 for item in normalized
            if item["status"] == "غير موجود"
        ),

        "uncertain": sum(
            1 for item in normalized
            if item["status"] == "غير مؤكد"
        ),

        "not_required": sum(
            1 for item in normalized
            if item["status"] == "غير مطلوب"
        )
    }

    return {
        "success": True,
        "message": "اكتمل فحص مكونات المشروع بواسطة Gemini.",
        "components": normalized,
        "summary": summary
    }


# ============================================================
# بناء تعليمات فحص مكونات المشروع
# ============================================================

def _build_components_prompt(project_text):

    component_instructions = "\n".join(
        (
            f'- {item["id"]}: {item["name"]} — '
            f'{item["instruction"]} '
            f'({"مطلوب" if item["required"] else "اختياري"})'
        )
        for item in PROJECT_COMPONENTS
    )

    return f"""
أنت مراجع متخصص في التحقق من مكونات مشاريع التخرج وفق دليل كلية تقنية المعلومات.

مهمتك هي التحقق من وجود مكونات المشروع وترتيبها اعتماداً على النص المستخرج.

هذا الفحص مستقل عن التدقيق اللغوي والمراجعة الأكاديمية والتنسيق.

قائمة الدليل الرسمية:

{component_instructions}

قواعد التقييم:

1. افحص النص كاملاً، ولا تحكم على غياب مكون من موضع واحد فقط.

2. ابحث عن العناوين والمرادفات الواضحة، واستعمل محتوى الصفحة عند الحاجة لتأكيد المكون.

3. لا تعتبر مجرد ذكر المكون داخل فقرة دليلاً على وجود صفحته أو قائمته.

4. الحالة "موجود" تعني وجود دليل واضح في النص.

5. الحالة "غير موجود" تستخدم للمكونات المطلوبة فقط عندما لا يظهر لها دليل بعد فحص النص الكامل.

6. الحالة "غير مؤكد" تستخدم عندما لا يكفي النص المستخرج للحكم، أو عندما يكون العنوان أو المحتوى ملتبساً.

7. الحالة "غير مطلوب" تستخدم للمكونات الاختيارية التي لا تنطبق على المشروع.

8. لا تصنف المكونات الاختيارية على أنها مفقودة لمجرد عدم وجودها.

9. الملخص العربي والملخص الإنجليزي كلاهما مطلوبان. إذا ظهر أحدهما فقط، فلا تصنف المكون كاملاً على أنه موجود.

10. يجب أن يكون كل ملخص في صفحة مستقلة، ويكون ترتيب الملخصين حسب لغة المشروع. إذا لم تتوفر معلومات كافية عن فواصل الصفحات أو لغة المشروع، اذكر ذلك في details واجعل الحالة "غير مؤكد" عند تعذر التحقق.

11. يجب أن تبدأ فصول المشروع بفصل المقدمة. تحقق من تسلسل العناوين، ولا تعتمد على ذكر كلمة "المقدمة" داخل النص فقط.

12. لا تستنتج وجود صفحة اعتماد أو صفحة عنوان من معلومات متناثرة داخل المشروع.

13. لا تخترع أدلة أو أرقام صفحات.

14. عند الحالة "موجود"، اكتب في evidence عنواناً أو مقتطفاً قصيراً يثبت وجود المكون.

15. أعد جميع العناصر الخمسة عشر، ولا تحذف أي عنصر.

أعد JSON صالحاً فقط، دون Markdown، وفق البنية التالية:

{{
    "components": [
        {{
            "id": "title_page",
            "status": "موجود",
            "evidence": "عنوان أو مقتطف يثبت الوجود",
            "details": "تفاصيل إضافية عند الحاجة",
            "applicability": "ينطبق أو لا ينطبق"
        }}
    ]
}}

استخدم الحالات التالية حرفياً فقط:

"موجود"
"غير موجود"
"غير مؤكد"
"غير مطلوب"

نص المشروع الكامل:

{project_text}
"""


# ============================================================
# فحص مكونات المشروع بواسطة Gemini
# ============================================================

def analyze_project_components(text):
    """
    فحص وجود مكونات مشروع التخرج وفق دليل الكلية.
    هذه الدالة مستقلة عن analyze_project.
    """

    if not isinstance(text, str) or not text.strip():

        return _empty_components_result(
            "لا يوجد نص كافٍ لفحص مكونات المشروع."
        )

    api_key = os.getenv("GEMINI_API_KEY")

    if not api_key or not api_key.strip():

        return _empty_components_result(
            "مفتاح Gemini API غير موجود في متغيرات البيئة."
        )

    api_key = api_key.strip()

    # تحديد حجم النص المرسل إلى Gemini.

    max_chars = 90000

    prompt_text = text

    if len(prompt_text) > max_chars:

        print(
            "نص المشروع طويل لفحص المكونات؛ "
            "سيتم إرسال بدايته ووسطه ونهايته.",
            flush=True
        )

        third = max_chars // 3

        middle_start = (
            len(text) // 2 - third // 2
        )

        middle_end = (
            len(text) // 2 + third // 2
        )

        prompt_text = (
            text[:third]
            + "\n\n[مقتطف من منتصف المشروع]\n\n"
            + text[middle_start:middle_end]
            + "\n\n[مقتطف من نهاية المشروع]\n\n"
            + text[-third:]
        )

    prompt = _build_components_prompt(
        prompt_text
    )

    client = genai.Client(
        api_key=api_key,
        http_options=types.HttpOptions(
            timeout=GEMINI_TIMEOUT,
            retry_options=types.HttpRetryOptions(
                attempts=1
            )
        )
    )

    last_error = None

    try:

        for model in GEMINI_MODELS:

            print(
                f"فحص مكونات المشروع باستخدام {model}.",
                flush=True
            )

            for attempt in range(
                MAX_RETRIES_PER_MODEL
            ):

                try:

                    response = client.models.generate_content(
                        model=model,
                        contents=prompt,
                        config=types.GenerateContentConfig(
                            temperature=0,
                            max_output_tokens=6000,
                            response_mime_type="application/json"
                        )
                    )

                    result = _parse_components_response(
                        response.text
                    )

                    print(
                        "اكتمل فحص مكونات المشروع: "
                        f"{result['summary']}",
                        flush=True
                    )

                    return result

                except Exception as error:

                    last_error = error

                    print(
                        f"فشل فحص المكونات باستخدام {model}: "
                        f"{type(error).__name__}: {error}",
                        flush=True
                    )

                    if not _is_temporary_error(error):
                        break

                    if attempt < MAX_RETRIES_PER_MODEL - 1:

                        wait_time = (
                            RETRY_DELAYS[attempt]
                            + random.uniform(0, 3)
                        )

                        print(
                            f"انتظار {wait_time:.1f} ثانية "
                            "قبل إعادة المحاولة.",
                            flush=True
                        )

                        time.sleep(wait_time)

        return _empty_components_result(
            f"تعذر إكمال فحص مكونات المشروع. آخر خطأ: {last_error}"
        )

    finally:

        try:
            client.close()
        except Exception:
            pass