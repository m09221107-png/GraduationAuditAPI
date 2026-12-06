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
    "instruction": (
        "تحقق من وجود قائمة مستقلة للجداول، وابحث عن عنوان مثل "
        "'قائمة الجداول' أو 'فهرس الجداول'. "
        "لا تعتبر 'قائمة الأشكال' أو 'فهرس الأشكال' دليلاً على وجود قائمة الجداول. "
        "لا تعتبر وجود جداول داخل فصول المشروع دليلاً على وجود قائمة الجداول. "
        "إذا احتوى المشروع على جداول ولم توجد قائمة لها، فاذكر ذلك في details. "
        "إذا لم يحتو المشروع على جداول، فالحالة 'غير مطلوب'."
    )
},
{
    "id": "figures_list",
    "name": "قائمة الرسومات والأشكال",
    "required": False,
    "instruction": (
        "تحقق من وجود قائمة مستقلة للرسومات والأشكال، وابحث عن عنوان مثل "
        "'قائمة الأشكال' أو 'فهرس الأشكال' أو 'قائمة الرسومات'. "
        "لا تعتبر قائمة الجداول دليلاً على وجود قائمة الأشكال. "
        "إذا احتوى المشروع على أشكال أو رسومات ولم توجد قائمة لها، فاذكر ذلك في details. "
        "إذا لم يحتو المشروع على أشكال أو رسومات، فالحالة 'غير مطلوب'."
    )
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
        "punctuation_errors": [],
        "terminology_notes": [],
        "style_suggestions": [],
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

def _normalize_page(value):
    """تحويل رقم الصفحة إلى عدد صحيح موجب أو None."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value if value > 0 else None
    if isinstance(value, str):
        match = re.search(r"\d+", value)
        if match:
            num = int(match.group())
            return num if num > 0 else None
    return None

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
    for section in dictionary_sections:
         for item in result[section]:
             item["page"] = _normalize_page(item.get("page"))
         
       
    # الملاحظات العامة نصوص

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

PAGE_MARKER_RE = re.compile(r"^===\s*صفحة\s+(\d+)\s*===$")


def split_text_into_chunks(text, chunk_size=CHUNK_SIZE):
    paragraphs = text.splitlines()
    chunks = []
    current_chunk = ""
    current_page_marker = ""

    def start_new_chunk(initial_text):
        if (
            current_page_marker
            and not PAGE_MARKER_RE.match(initial_text)
        ):
            return f"{current_page_marker}\n{initial_text}"
        return initial_text

    for paragraph in paragraphs:
        paragraph = paragraph.strip()
        if not paragraph:
            continue

        if PAGE_MARKER_RE.match(paragraph):
            current_page_marker = paragraph

        if len(paragraph) > chunk_size:
            if current_chunk:
                chunks.append(current_chunk)
                current_chunk = ""

            for start in range(0, len(paragraph), chunk_size):
                piece = paragraph[start:start + chunk_size]
                chunks.append(start_new_chunk(piece))
            continue

        candidate = (
            current_chunk + "\n" + paragraph
            if current_chunk
            else start_new_chunk(paragraph)
        )

        if len(candidate) <= chunk_size:
            current_chunk = candidate
        else:
            if current_chunk:
                chunks.append(current_chunk)
            current_chunk = start_new_chunk(paragraph)

    if current_chunk:
        chunks.append(current_chunk)

    return chunks


# ============================================================
# بناء تعليمات التحليل الأكاديمي
# ============================================================



def _build_prompt(chunk, chunk_index, total_chunks):
    is_first_chunk = chunk_index == 1
    is_last_chunk = chunk_index == total_chunks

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

رقم الجزء: {chunk_index} من {total_chunks}
هل هو الجزء الأول؟ {"نعم" if is_first_chunk else "لا"}
هل هو الجزء الأخير؟ {"نعم" if is_last_chunk else "لا"}

{chunk_position}

ملاحظة تقنية مهمة حول ترقيم الصفحات:
- يحتوي النص على علامات فاصلة مثل `=== صفحة 5 ===` لتحديد رقم الصفحة التي يظهر فيها النص التالي لها.
- استخدم أقرب علامة `=== صفحة X ===` تسبق كل ملاحظة لتعبئة حقل `"page"` برقم الصفحة كعدد صحيح (أو `null` إذا لم تتوفر علامة صفحة).
- لا تعتبر علامات `=== صفحة X ===` جزءاً من نص الطالب، ولا تسجل عليها أي أخطاء لغوية أو ترقيمية.

أولاً: الأخطاء اللغوية والإملائية:
- اكتشف الأخطاء الإملائية والنحوية والصرفية الواضحة.
- انقل النص الأصلي حرفياً.
- اقترح التصحيح بأقل تعديل ممكن.
- اذكر سبب التصحيح.
- لا تعتبر تحسين الأسلوب خطأً لغوياً.
- لا تكرر الخطأ نفسه.
- لا تسجل إلا الأخطاء الواضحة.

ثانياً: الملاحظات الأكاديمية:
- افحص وضوح مشكلة المشروع وأهدافه.
- افحص ترابط الأفكار وتسلسلها.
- لاحظ التكرار الواضح.
- اذكر المعلومات التي تحتاج إلى توضيح إذا كان ذلك مؤثراً.
- لا تخترع مراجع أو معلومات أو نتائج.
- لا تحكم على اكتمال المشروع من جزء واحد.
- لا تخلط بين منهجية المشروع الحالي ومنهجيات الدراسات السابقة.

ثانياً مكرر (الترقيم والمصطلحات والصياغة):
- سجل أخطاء علامات الترقيم والمسافات الواضحة في `punctuation_errors`.
- سجل عدم توحيد المصطلحات التقنية في `terminology_notes`.
- سجل اقتراحات تحسين الصياغة الاختيارية في `style_suggestions`.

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
            "page": 1,
            "original": "النص الأصلي",
            "correction": "التصحيح المقترح",
            "reason": "سبب الخطأ والتصحيح",
            "confidence": "high"
        }}
    ],
    "punctuation_errors": [
        {{
            "page": 1,
            "original": "النص الأصلي",
            "correction": "التصحيح المقترح",
            "reason": "سبب الخطأ والتصحيح",
            "confidence": "high"
        }}
    ],
    "terminology_notes": [
        {{
            "page": 1,
            "original": "المصطلح الأصلي",
            "correction": "المصطلح المقترح",
            "reason": "سبب توحيد المصطلح"
        }}
    ],
    "style_suggestions": [
        {{
            "page": 1,
            "original": "الصياغة الأصلية",
            "correction": "الصياغة المقترحة",
            "reason": "سبب اقتراح تحسين الصياغة"
        }}
    ],
    "academic_notes": [
        {{
            "page": 1,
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

        
        applicability = str(
            item.get("applicability", "")
        ).strip()

        if applicability not in ["ينطبق", "لا ينطبق"]:
            applicability = ""

        # المكونات الاختيارية التي لا تنطبق على المشروع
        # تصنف على أنها غير مطلوبة.
        if (
            not definition["required"]
            and applicability == "لا ينطبق"
        ):
            status = "غير مطلوب"

        # لا يجوز اعتبار مكوّن مطلوب غير مطلوب.
        if definition["required"] and status == "غير مطلوب":
            status = "غير مؤكد"

        evidence = str(
            item.get("evidence", "")
        ).strip()

        details = str(
            item.get("details", "")
        ).strip()

        # لا نقبل وجود مكوّن دون دليل.
        if status == "موجود" and not evidence:
            status = "غير مؤكد"
            details = (
                details
                or "لم يقدم Gemini دليلاً نصياً كافياً لإثبات وجود المكوّن."
            )

        # إذا كان المكوّن اختيارياً وحالته غير موجود،
        # يجب معرفة هل ينطبق على المشروع أم لا.
        if (
            not definition["required"]
            and status == "غير موجود"
            and not applicability
        ):
            status = "غير مؤكد"
            details = (
                details
                or "لم يتضح ما إذا كان هذا المكوّن ينطبق على المشروع."
            )

        # توضيح الحالات التي تحتاج إلى مراجعة.
        if status == "غير مؤكد" and not details:
            details = "لم تتوفر أدلة كافية للحسم، ويُنصح بمراجعة الملف."

        evidence = str(
            item.get("evidence", "")
        ).strip()

        details = str(
            item.get("details")
            or item.get("note")
            or ""
        ).strip()

        page = _normalize_page(item.get("page"))

        # لا نقبل وجود مكوّن دون دليل.
        if status == "موجود" and not evidence:
            status = "غير مؤكد"
            details = (
                details
                or "لم يقدم Gemini دليلاً نصياً كافياً لإثبات وجود المكوّن."
            )

        # إذا كان المكوّن اختيارياً وحالته غير موجود،
        # يجب معرفة هل ينطبق على المشروع أم لا.
        if (
            not definition["required"]
            and status == "غير موجود"
            and not applicability
        ):
            status = "غير مؤكد"
            details = (
                details
                or "لم يتضح ما إذا كان هذا المكوّن ينطبق على المشروع."
            )

        # توضيح الحالات التي تحتاج إلى مراجعة.
        if status == "غير مؤكد" and not details:
            details = "لم تتوفر أدلة كافية للحسم، ويُنصح بمراجعة الملف."

        normalized.append({
            "id": definition["id"],
            "name": definition["name"],
            "required": definition["required"],
            "status": status,
            "page": page,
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
أنت مراجع أكاديمي متخصص في التحقق من مكونات مشاريع التخرج
وفق دليل كلية تقنية المعلومات.

مهمتك فحص مكونات المشروع الخمسة عشر والتحقق من وجودها
اعتماداً على النص المستخرج من الملف.

هذا الفحص مستقل عن التدقيق اللغوي والمراجعة الأكاديمية والتنسيق.

قائمة المكونات وتعليمات فحصها:

{component_instructions}

أولاً: قواعد التحقق العامة

1. افحص النص المتاح كاملاً قبل إصدار الحكم.
2. ابحث عن العناوين والمرادفات ومحتوى الصفحات.
3. لا تعتبر مجرد ذكر اسم المكوّن داخل فقرة دليلاً على وجود صفحته.
4. لا تصنف المكوّن على أنه موجود إلا عند وجود دليل واضح ومناسب له.
5. لا تخترع عناوين أو أدلة أو أرقام صفحات؛ يحتوي النص على علامات فاصلة مثل `=== صفحة 5 ===` لتحديد رقم الصفحة، فاستخرج رقم الصفحة في حقل "page" من أقرب علامة تسبق المكوّن (كعدد صحيح)، أو ضع null إذا لم تتوفر أو لم يظهر المكوّن. ولا تعتبر علامات الصفحات جزءاً من نص المشروع.
6. لا تستخدم دليلاً واحداً لإثبات وجود مكوّنين مختلفين.
7. لا تخلط بين قوائم الجداول وقوائم الأشكال والرسومات.
8. إذا لم يكن النص المستخرج كافياً للحكم، استخدم "غير مؤكد"
   بدلاً من الجزم بأن المكوّن غير موجود.
9. لا تعتبر المكوّن الاختياري مفقوداً إذا كان غير منطبق على المشروع.
10. أعد جميع المكونات الخمسة عشر دون حذف أي مكوّن.

ثانياً: قواعد الأدلة

- evidence:
  اكتب مقتطفاً قصيراً من النص يثبت وجود المكوّن.
- details:
  اشرح سبب النتيجة، أو وضح ما لم تتمكن من التحقق منه.
- إذا كانت الحالة "موجود"، يجب أن يكون evidence دليلاً خاصاً بالمكوّن.
- إذا كانت الحالة "غير موجود"، اشرح ما الذي لم يتم العثور عليه.
- إذا كانت الحالة "غير مؤكد"، اشرح سبب تعذر الحسم.
- إذا كانت الحالة "غير مطلوب"، اشرح لماذا لا ينطبق المكوّن.

ثالثاً: قواعد خاصة بالمكونات

صفحة العنوان:
يجب العثور على محتوى واضح يثبت أنها صفحة عنوان للمشروع،
وليس مجرد اسم الجامعة أو اسم الطالب في موضع آخر.

صفحة الآية القرآنية:
ابحث عن آية قرآنية في موضع مخصص لها،
ولا تعتبر اقتباساً قرآنياً عابراً داخل فصل دليلاً على وجود الصفحة.

صفحة الاعتماد من القسم:
ابحث عن صفحة اعتماد أو موافقة رسمية من القسم.
لا تعتبر صفحة العنوان أو بيانات إعداد المشروع دليلاً عليها.

الملخص باللغتين:
تحقق من وجود ملخص عربي وملخص إنجليزي كلٌّ على حدة.
إذا وُجدا معاً، فالحالة "موجود".
إذا وُجد أحدهما فقط، فالحالة "غير موجود".
إذا تعذر التأكد من أحدهما بسبب نقص النص، فالحالة "غير مؤكد".
عدم التأكد من استقلال الصفحتين لا يغيّر حالة وجود الملخصين،
بل يذكر في details فقط.

صفحة الإهداء:
ابحث عن عنوان الإهداء ومحتوى مخصص له.
لا تعتبر الشكر والتقدير إهداءً.

صفحة الشكر والتقدير:
ابحث عن عنوان الشكر أو التقدير ومحتوى مخصص له.
لا تعتبر الإهداء دليلاً على وجودها.

قائمة المحتويات:
ابحث عن فهرس أو قائمة محتويات تعرض الفصول أو العناوين
مع ما يدل على أنها قائمة منظمة للمشروع.
لا تعتبر مجرد ذكر أسماء الفصول داخل المقدمة دليلاً عليها.

قائمة الجداول:
يجب أن يكون الدليل خاصاً بالجداول.
لا تقبل "فهرس الأشكال" أو "قائمة الرسومات" دليلاً عليها.
وجود جداول داخل الفصول لا يثبت وجود قائمة الجداول.
إذا وجدت جداول ولم تجد قائمة لها، فاذكر ذلك في details.
إذا لم توجد جداول في المشروع، فالحالة "غير مطلوب".

قائمة الرسومات والأشكال:
يجب أن يكون الدليل خاصاً بالأشكال أو الرسومات.
لا تقبل "قائمة الجداول" دليلاً عليها.
إذا وجدت أشكالاً ولم تجد قائمة لها، فاذكر ذلك في details.
إذا لم توجد أشكال أو رسومات في المشروع، فالحالة "غير مطلوب".

قائمة المختصرات:
تحقق من وجود قائمة مخصصة للمختصرات.
لا تعتبر ظهور اختصارات متفرقة داخل النص دليلاً على وجود القائمة.
إذا لم توجد مختصرات تستلزم قائمة، فالحالة "غير مطلوب".

قائمة الرموز:
تحقق من وجود قائمة مخصصة للرموز.
لا تعتبر الرموز الموجودة داخل المعادلات أو النص دليلاً على وجود القائمة.
إذا لم توجد رموز تستلزم قائمة، فالحالة "غير مطلوب".

فصول المشروع:
تحقق من وجود فصول واضحة ومنظمة.
يجب أن يبدأ تسلسل الفصول بفصل المقدمة.
لا تعتبر مجرد ورود كلمة "المقدمة" داخل فقرة دليلاً على وجود الفصل.

الخاتمة والاستنتاجات والتوصيات:
تحقق من وجود قسم واضح للخاتمة.
افحص وجود الاستنتاجات والتوصيات ضمن القسم أو في أقسام واضحة.
إذا وجدت الخاتمة ولم تتمكن من التحقق من الاستنتاجات أو التوصيات،
فلا تصنف المكوّن كاملاً على أنه موجود.
وضح الجزء الذي لم تتمكن من التحقق منه في details.
لا تعتبر نهاية أحد مقتطفات النص دليلاً على غياب الخاتمة.

قائمة المراجع:
ابحث عن عنوان المراجع أو المصادر وعن مراجع فعلية تحته.
لا تعتبر ذكر أسماء مؤلفين داخل المتن وحده دليلاً على وجود قائمة المراجع.

الملاحق:
تحقق من وجود قسم مخصص للملاحق.
إذا لم توجد ملاحق وكان هذا المكوّن اختيارياً، فالحالة "غير مطلوب".

رابعاً: الحالات المسموح بها

"موجود":
يوجد دليل واضح ومباشر على المكوّن.

"غير موجود":
المكوّن مطلوب، وتم فحص النص المتاح ولم يظهر دليل عليه.

"غير مؤكد":
النص أو الدليل غير كافٍ للحكم.

"غير مطلوب":
المكوّن اختياري ولا ينطبق على المشروع.

خامساً: صيغة الإخراج

أعد JSON صالحاً فقط، دون Markdown أو أي نص خارجه.

يجب أن يحتوي components على العناصر الخمسة عشر جميعها،
مع استخدام id المطابق تماماً للقائمة التالية:

title_page
quran_page
department_approval
abstracts
dedication
acknowledgements
table_of_contents
tables_list
figures_list
abbreviations_list
symbols_list
project_chapters
conclusion_recommendations
references
appendices

استخدم البنية التالية:

{{
    "components": [
        {{
            "id": "title_page",
            "status": "موجود",
            "page": 1,
            "evidence": "مقتطف واضح من النص",
            "details": "توضيح إضافي",
            "applicability": "ينطبق"
        }}
    ]
}}

يجب أن تكون قيمة applicability إحدى القيمتين:
"ينطبق" أو "لا ينطبق".

لا تضع حالة "غير مطلوب" لمكوّن مطلوب.
لا تضع حالة "موجود" دون evidence واضح.
لا تستخدم دليلاً واحداً لإثبات مكونات مختلفة.

نص المشروع:

{project_text}
"""



# ============================================================
# فحص مكونات المشروع بواسطة Gemini
# ============================================================

def _analyze_component_chunk(
    api_key,
    chunk,
    chunk_index,
    total_chunks
):
    """
    تحليل جزء واحد من المشروع لاكتشاف مكونات الدليل.
    لا يُسمح باعتبار المكون غائباً اعتماداً على جزء واحد.
    """

    chunk_notice = f"""
تنبيه مهم:
أنت تفحص الجزء رقم {chunk_index} من أصل {total_chunks} أجزاء.
هذا الجزء ليس المشروع كاملاً، وقد يظهر المكون في جزء آخر.

قواعد خاصة بهذا الفحص الجزئي:
1. إذا وجدت دليلاً واضحاً على وجود مكون، سجله بحالة "موجود" وحدد رقم صفحته في "page".
2. إذا لم تجد المكون في هذا الجزء، فلا تصنفه "غير موجود".
3. إذا لم تجد المكون في هذا الجزء، استخدم "غير مؤكد" وضع "page": null.
4. لا تستخدم "غير مطلوب" لمجرد أن المكون لم يظهر في هذا الجزء.
5. لا تستنتج غياب المكون الاختياري من جزء واحد.
6. احتفظ بالمقتطفات النصية الدقيقة التي تثبت وجود المكونات.
"""

    prompt = _build_components_prompt(
        chunk_notice + "\n\n" + chunk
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

            for attempt in range(MAX_RETRIES_PER_MODEL):

                try:

                    print(
                        f"فحص مكونات الجزء {chunk_index}/{total_chunks} "
                        f"باستخدام {model} - المحاولة {attempt + 1}.",
                        flush=True
                    )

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

                    return result

                except Exception as error:

                    last_error = error

                    print(
                        f"فشل الجزء {chunk_index} باستخدام {model}: "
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

                        time.sleep(wait_time)

        raise RuntimeError(
            f"تعذر تحليل الجزء {chunk_index}. آخر خطأ: {last_error}"
        )

    finally:

        try:
            client.close()
        except Exception:
            pass


def analyze_project_components(text):
    """
    فحص جميع مكونات مشروع التخرج باستخدام Gemini.

    يتم تقسيم النص الكامل إلى أجزاء،
    ثم تحليل الأجزاء وتجميع النتائج دون تكرار المكونات.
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

    # --------------------------------------------------------
    # المرحلة الأولى: تقسيم النص الكامل
    # --------------------------------------------------------

    chunks = split_text_into_chunks(
        text,
        chunk_size=CHUNK_SIZE
    )

    if not chunks:

        return _empty_components_result(
            "تعذر تقسيم نص المشروع."
        )

    total_chunks = len(chunks)

    print(
        f"بدء فحص مكونات المشروع بالكامل. "
        f"عدد الأجزاء: {total_chunks} "
        f"وحجم الجزء: {CHUNK_SIZE} حرف.",
        flush=True
    )

    # --------------------------------------------------------
    # المرحلة الثانية: تحليل جميع الأجزاء
    # --------------------------------------------------------

    results_by_chunk = {}
    failed_chunks = {}

    with ThreadPoolExecutor(
        max_workers=MAX_WORKERS
    ) as executor:

        futures = {}

        for index, chunk in enumerate(chunks, start=1):

            future = executor.submit(
                _analyze_component_chunk,
                api_key,
                chunk,
                index,
                total_chunks
            )

            futures[future] = index

        for future in as_completed(futures):

            chunk_index = futures[future]

            try:

                result = future.result()

                results_by_chunk[chunk_index] = result

                print(
                    f"نجح فحص الجزء {chunk_index}/{total_chunks}.",
                    flush=True
                )

            except Exception as error:

                failed_chunks[chunk_index] = str(error)

                print(
                    f"تعذر فحص الجزء {chunk_index}: {error}",
                    flush=True
                )

    # --------------------------------------------------------
    # المرحلة الثالثة: إعادة محاولة الأجزاء الفاشلة
    # --------------------------------------------------------

    if failed_chunks:

        print(
            "بدء إعادة محاولة الأجزاء التي فشل تحليلها.",
            flush=True
        )

        for chunk_index in sorted(list(failed_chunks.keys())):

            print(
                f"إعادة محاولة الجزء {chunk_index}.",
                flush=True
            )

            try:

                time.sleep(FINAL_RETRY_DELAY)

                result = _analyze_component_chunk(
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
                    f"فشلت إعادة محاولة الجزء {chunk_index}: {error}",
                    flush=True
                )

    # --------------------------------------------------------
    # المرحلة الرابعة: تجميع نتائج المكونات
    # --------------------------------------------------------

    final_components = []

    GENERIC_UNCERTAIN_DETAIL = (
        "لم تتوفر أدلة كافية للحسم، ويُنصح بمراجعة الملف."
    )

    for definition in PROJECT_COMPONENTS:

        component_id = definition["id"]

        component_results = []

        for chunk_index in sorted(results_by_chunk):

            result = results_by_chunk[chunk_index]

            component = next(
                (
                    item
                    for item in result.get("components", [])
                    if item.get("id") == component_id
                ),
                None
            )

            if component:
                component_results.append(component)

        # العناصر التي أثبتت وجود المكوّن بدليل واضح.
        found_items = [
            item
            for item in component_results
            if item.get("status") == "موجود"
            and str(item.get("evidence", "")).strip()
        ]

        found_component = bool(found_items)
        has_failed_chunks = bool(failed_chunks)

        # جمع الأدلة والصفحات والتفاصيل من الأجزاء ذات الصلة فقط.
        evidences = []
        pages = []
        details_list = []

        source_items = found_items if found_component else component_results

        for item in source_items:

            evidence = str(
                item.get("evidence", "")
            ).strip()

            details = str(
                item.get("details", "")
            ).strip()

            page = _normalize_page(item.get("page"))

            if evidence and evidence not in evidences:
                evidences.append(evidence)

            if page is not None and page not in pages:
                pages.append(page)

            if (
                details
                and details != GENERIC_UNCERTAIN_DETAIL
                and details not in details_list
            ):
                details_list.append(details)

        pages.sort()

        # تحديد الحالة النهائية.
        if found_component:

            status = "موجود"

        elif has_failed_chunks:

            status = "غير مؤكد"

            details_list.append(
                "تعذر تحليل بعض أجزاء المشروع؛ "
                "لذلك لا يمكن الجزم بغياب هذا المكون."
            )

        elif definition["required"]:

            # المكون إلزامي ولم يظهر بعد فحص جميع الأجزاء.
            status = "غير موجود"

            details_list.append(
                "تم فحص جميع أجزاء النص المستخرج من المشروع "
                "ولم يتم العثور على دليل يثبت وجود هذا المكون."
            )

        else:

            # المكون اختياري ولم يظهر بعد فحص جميع الأجزاء.
            status = "غير موجود"

            details_list.append(
                "لم يتم العثور على هذا المكون في المشروع بعد فحص "
                "جميع الأجزاء. هذا المكون اختياري وفق دليل الكلية."
            )

        # ----------------------------------------------------
        # معالجة خاصة بالملخصين العربي والإنجليزي
        # ----------------------------------------------------

        if component_id == "abstracts" and found_component:

            details_list.append(
                "يرجى التأكد من أن الدليل المقدم يثبت وجود "
                "الملخص العربي والملخص الإنجليزي معاً، "
                "وليس وجود أحدهما فقط."
            )

        if not definition["required"]:

            details_list.append(
                "تصنيف المتطلب: اختياري وفق دليل الكلية."
            )

        final_components.append({
            "id": component_id,
            "name": definition["name"],
            "required": definition["required"],
            "status": status,
            "page": pages[0] if pages else None,
            "pages": pages,
            "evidence": " | ".join(evidences),
            "details": " ".join(dict.fromkeys(details_list))
        })

    # --------------------------------------------------------
    # المرحلة الخامسة: حساب الملخص النهائي
    # --------------------------------------------------------

    summary = {
        "total": len(final_components),

        "present": sum(
            1 for item in final_components
            if item["status"] == "موجود"
        ),

        "missing": sum(
            1 for item in final_components
            if item["status"] == "غير موجود"
        ),

        "uncertain": sum(
            1 for item in final_components
            if item["status"] == "غير مؤكد"
        ),

        "not_required": sum(
            1 for item in final_components
            if item["status"] == "غير مطلوب"
        )
    }

    # --------------------------------------------------------
    # المرحلة السادسة: النتيجة النهائية
    # --------------------------------------------------------

    if failed_chunks:

        message = (
            "فحص مكونات المشروع غير مكتمل. "
            f"نجح تحليل {len(results_by_chunk)} "
            f"من أصل {total_chunks} أجزاء."
        )

        success = False

    else:

        message = (
            "اكتمل فحص جميع أجزاء المشروع "
            "وتجميع مكوناته بنجاح."
        )

        success = True

    print(
        f"نتيجة فحص مكونات المشروع: {summary}",
        flush=True
    )

    if failed_chunks:

        print(
            f"الأجزاء التي تعذر تحليلها: "
            f"{sorted(failed_chunks.keys())}",
            flush=True
        )

    return {
        "success": success,
        "message": message,
        "components": final_components,
        "summary": summary
    }
