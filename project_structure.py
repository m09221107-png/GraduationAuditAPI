
import re


def normalize_text(text):
    """توحيد النص لتسهيل مقارنة العناوين."""
    text = str(text or "").strip().casefold()
    text = re.sub(r"[\u064B-\u065F\u0670]", "", text)
    text = re.sub(r"\s+", " ", text)
    text = text.replace("أ", "ا").replace("إ", "ا").replace("آ", "ا")
    return text.strip(" :：-ـ")


def is_heading(paragraph, keywords):
    """التحقق من أن الفقرة عنوان وليست مجرد كلمة داخل النص."""
    text = normalize_text(paragraph.text)

    if not text or len(text) > 150:
        return False

    for keyword in keywords:
        key = normalize_text(keyword)

        if text == key or text.startswith(key + " "):
            return True

    return False


def find_heading(document, keywords):
    """البحث عن عنوان بين فقرات المستند."""
    for index, paragraph in enumerate(document.paragraphs):
        if is_heading(paragraph, keywords):
            return index

    return None


def check_project_structure(document):
    """
    فحص وجود أجزاء مشروع التخرج وترتيب عناوينها.
    لا يعتبر غياب الأجزاء الاختيارية مخالفة.
    """

    requirements = [
        ("صفحة العنوان", ["عنوان المشروع", "مشروع تخرج"], True),
        ("صفحة الآية القرآنية", ["بسم الله الرحمن الرحيم"], True),
        ("صفحة الاعتماد من القسم", ["الاعتماد", "اعتماد المشروع"], True),
        ("الملخص باللغة العربية", ["الملخص", "ملخص"], True),
        ("الملخص باللغة الإنجليزية", ["abstract"], True),
        ("صفحة الإهداء", ["الإهداء", "الاهداء"], True),
        ("صفحة الشكر والتقدير", ["شكر وتقدير", "الشكر والتقدير"], True),
        ("قائمة المحتويات", ["قائمة المحتويات", "الفهرس", "المحتويات"], True),
        ("قائمة الجداول", ["قائمة الجداول"], False),
        ("قائمة الرسومات والأشكال", ["قائمة الأشكال", "قائمة الرسومات"], False),
        ("قائمة المختصرات", ["قائمة المختصرات", "المختصرات"], False),
        ("قائمة الرموز", ["قائمة الرموز"], False),
        ("فصل المقدمة", [
    "الفصل الأول: المقدمة",
    "الفصل الاول: المقدمة",
    "الفصل الأول",
    "الفصل الاول",
    "الباب الأول: المقدمة",
    "الباب الاول: المقدمة",
    "الباب الأول",
    "الباب الاول"
], True),
        ("الخاتمة والاستنتاجات والتوصيات", [
            "الخاتمة",
            "الاستنتاجات",
            "التوصيات"
        ], True),
        ("قائمة المراجع", ["قائمة المراجع", "المراجع"], True),
        ("الملاحق", ["الملاحق", "ملحق"], False),
    ]

    results = []
    found_positions = []

    for name, keywords, required in requirements:
        position = find_heading(document, keywords)

        if position is None:
            if required:
                results.append({
                    "check": "project_structure",
                    "status": "warning",
                    "message": f"لم يتم العثور على الجزء المطلوب: {name}."
                })
            continue

        found_positions.append((position, name))

    # فحص ترتيب الأجزاء التي تم العثور عليها
    for index in range(1, len(found_positions)):
        previous_position, previous_name = found_positions[index - 1]
        current_position, current_name = found_positions[index]

        if current_position < previous_position:
            results.append({
                "check": "project_structure",
                "status": "warning",
                "message": (
                    f"ترتيب «{current_name}» غير صحيح؛ "
                    f"يظهر قبل «{previous_name}»."
                )
            })

    if not results:
        results.append({
            "check": "project_structure",
            "status": "success",
            "message": "تم العثور على الأجزاء الإلزامية وبالترتيب المتوقع."
        })

    return results
