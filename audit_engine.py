
from docx import Document
from docx.oxml.ns import qn


def load_docx(file_stream):
    """قراءة ملف Word وإرجاع المستند."""
    return Document(file_stream)


def get_paragraph_count(document):
    """حساب جميع فقرات مستند Word بما فيها الفقرات الفارغة."""
    return len(document.paragraphs)


def get_document_text(document):
    """استخراج نص الفقرات لاستخدامه في الفحوصات القادمة."""
    return [
        paragraph.text.strip()
        for paragraph in document.paragraphs
        if paragraph.text.strip()
    ]


def get_active_rules(db, document_type):
    """إرجاع المعايير المفعّلة الخاصة بنوع المستند المحدد."""
    active_rules = []

    for doc in db.collection("rules").stream():
        rule = doc.to_dict() or {}

        if rule.get("isActive") is not True:
            continue

        if rule.get("documentType") != document_type:
            continue

        # الاحتفاظ بمعرّف المعيار لاستخدامه في التقرير.
        rule["ruleId"] = rule.get("ruleId") or doc.id
        active_rules.append(rule)

    return active_rules






def check_font_size(document, expected_size):
    """فحص حجم الخط وحفظ المقاطع المتجاورة التي تحمل حجمًا مخالفًا."""
    results = []

    try:
        expected_size = float(expected_size)
    except (TypeError, ValueError):
        return [{
            "check": "font_size",
            "status": "error",
            "message": "قيمة حجم الخط المطلوبة غير صالحة."
        }]

    chapter_titles = (
        "الباب الأول: المقدمة",
        "الباب الثاني",
        "الباب الثالث",
        "الباب الرابع",
        "الباب الخامس",
        "الفصل الأول",
        "الفصل الثاني",
        "الفصل الثالث",
        "الفصل الرابع",
        "الفصل الخامس",
    )

    normalized_titles = tuple(
        title.replace(" ", "").replace("ـ", "")
        for title in chapter_titles
    )

    for paragraph_index, paragraph in enumerate(
        document.paragraphs, start=1
    ):
        paragraph_text = paragraph.text.strip()

        if not paragraph_text:
            continue

        normalized_text = (
            paragraph_text.replace(" ", "")
            .replace("ـ", "")
            .replace("\u00a0", "")
        )

        if any(
            normalized_text.startswith(title)
            for title in normalized_titles
        ):
            continue

        groups = []
        current_group = None

        for run in paragraph.runs:
            run_text = run.text

            if not run_text.strip() or run.font.size is None:
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            actual_size = run.font.size.pt

            if abs(actual_size - expected_size) <= 0.01:
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            if (
                current_group is not None
                and abs(current_group["size"] - actual_size) <= 0.01
            ):
                current_group["text"] += run_text
            else:
                if current_group is not None:
                    groups.append(current_group)

                current_group = {
                    "text": run_text,
                    "size": actual_size
                }

        if current_group is not None:
            groups.append(current_group)

        for group in groups:
            offending_text = group["text"].strip()

            if not offending_text:
                continue

            actual_size = group["size"]

            results.append({
                "check": "font_size",
                "status": "warning",
                "paragraph": paragraph_index,
                "paragraphText": paragraph_text,
                "offendingText": offending_text,
                "expected": expected_size,
                "actual": actual_size,
                "message": (
                    f"حجم الخط في النص «{offending_text}» "
                    f"في الفقرة {paragraph_index} "
                    f"هو {actual_size} بدلًا من {expected_size}."
                )
            })

    return results





def run_font_size_checks(document, rules):
    """تشغيل فحص حجم الخط باستخدام القاعدة المحددة."""
    expected_size = None

    for rule in rules:
        if rule.get("checkType") == "font_size":
            expected_size = rule.get("expectedValue")
            break

    if expected_size is None:
        return []

    return check_font_size(document, expected_size)




def check_font_name(document, expected_font):
    """فحص نوع الخط مع مراعاة الخطوط المباشرة والموروثة من قالب Word."""

    import re
    from lxml import etree

    if not isinstance(expected_font, str) or not expected_font.strip():
        return [{
            "check": "font_name",
            "status": "error",
            "message": "لم يُحدد نوع الخط المطلوب في معيار التدقيق."
        }]

    expected_original = expected_font.strip()
    expected_normalized = expected_original.casefold()

    if expected_normalized == "simplified arabic":
        target_language = "arabic"
    elif expected_normalized == "times new roman":
        target_language = "latin"
    else:
        target_language = "all"

    # قراءة أسماء خطوط القالب (Theme) مرة واحدة؛ فقد يخزن Word
    # مرجعًا مثل minorHAnsi بدلًا من اسم الخط نفسه داخل الكلمة.
    theme_fonts = {}
    try:
        for part in document.part.package.parts:
            part_name = str(getattr(part, "partname", ""))
            if "/theme/" not in part_name or not part_name.endswith(".xml"):
                continue
            root = etree.fromstring(part.blob)
            ns = {"a": "http://schemas.openxmlformats.org/drawingml/2006/main"}
            for level in ("majorFont", "minorFont"):
                node = root.find(f".//a:fontScheme/a:{level}/a:latin", namespaces=ns)
                if node is not None:
                    suffix = "major" if level == "majorFont" else "minor"
                    typeface = node.get("typeface")
                    if typeface:
                        theme_fonts[f"{suffix}Ascii"] = typeface
                        theme_fonts[f"{suffix}HAnsi"] = typeface
                node = root.find(f".//a:fontScheme/a:{level}/a:cs", namespaces=ns)
                if node is not None:
                    suffix = "major" if level == "majorFont" else "minor"
                    typeface = node.get("typeface")
                    if typeface:
                        theme_fonts[f"{suffix}Bidi"] = typeface
    except Exception:
        # لا نوقف التدقيق كله إذا تعذر تحليل ملف القالب.
        theme_fonts = {}

    def get_run_font_name(run, language):
        r_pr = run._element.rPr
        r_fonts = r_pr.rFonts if r_pr is not None else None

        if r_fonts is not None:
            if language == "arabic":
                direct_keys = ("cs", "eastAsia", "ascii", "hAnsi")
                theme_keys = ("cstheme", "eastAsiaTheme", "asciiTheme", "hAnsiTheme")
            else:
                direct_keys = ("ascii", "hAnsi", "cs", "eastAsia")
                theme_keys = ("asciiTheme", "hAnsiTheme", "cstheme", "eastAsiaTheme")

            for key in direct_keys:
                value = r_fonts.get(qn(f"w:{key}"))
                if value:
                    return value

            for key in theme_keys:
                value = r_fonts.get(qn(f"w:{key}"))
                if value:
                    resolved = theme_fonts.get(value)
                    if resolved:
                        return resolved

        # python-docx قد يعيد اسمًا موروثًا من النمط إن كان متاحًا.
        try:
            inherited_name = run.font.name
            if inherited_name:
                return inherited_name
        except Exception:
            pass

        return None

    results = []

    for paragraph_index, paragraph in enumerate(
        document.paragraphs, start=1
    ):
        paragraph_text = paragraph.text.strip()
        if not paragraph_text:
            continue

        character_data = []
        for run in paragraph.runs:
            run_text = run.text
            if not run_text:
                continue

            actual_font_by_language = {}
            for char in run_text:
                if "\u0621" <= char <= "\u06FF":
                    language = "arabic"
                elif char.isascii() and char.isalpha():
                    language = "latin"
                else:
                    language = None

                if language is None:
                    character_data.append({"char": char, "language": None, "font": None})
                    continue

                if language not in actual_font_by_language:
                    actual_font_by_language[language] = get_run_font_name(run, language)
                character_data.append({
                    "char": char,
                    "language": language,
                    "font": actual_font_by_language[language]
                })

        groups = []
        current_group = None
        for item in character_data:
            language = item["language"]
            actual_font = item["font"]

            if language is None or not actual_font:
                if current_group is not None and item["char"].isspace():
                    current_group["text"] += item["char"]
                    continue
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            if target_language != "all" and language != target_language:
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            if actual_font.casefold() == expected_normalized:
                if current_group is not None:
                    groups.append(current_group)
                    current_group = None
                continue

            same_group = (
                current_group is not None
                and current_group["font"].casefold() == actual_font.casefold()
                and current_group["language"] == language
            )
            if same_group:
                current_group["text"] += item["char"]
            else:
                if current_group is not None:
                    groups.append(current_group)
                current_group = {
                    "text": item["char"],
                    "font": actual_font,
                    "language": language
                }

        if current_group is not None:
            groups.append(current_group)

        for group in groups:
            offending_text = group["text"].strip()
            if not offending_text:
                continue
            results.append({
                "check": "font_name",
                "status": "warning",
                "paragraph": paragraph_index,
                "offendingText": offending_text,
                "offendingParts": [offending_text],
                "paragraphText": paragraph_text,
                "expected": expected_original,
                "actual": group["font"],
                "language": group["language"],
                "message": (
                    f"النص «{offending_text}» في الفقرة "
                    f"{paragraph_index} يستخدم خط {group['font']} "
                    f"بدلًا من {expected_original}."
                )
            })

    return results


def run_font_name_checks(document, active_rules):
    """تنفيذ فحوصات نوع الخط وفق المعايير المفعّلة."""
    results = []

    for rule in active_rules:
        if rule.get("checkType") != "font_name":
            continue

        expected_value = rule.get("expectedValue")

        if not expected_value:
            results.append({
                "check": "font_name",
                "status": "error",
                "ruleName": rule.get("name", "نوع الخط"),
                "ruleId": rule.get("ruleId"),
                "message": "لم يُحدد نوع الخط المطلوب في معيار التدقيق."
            })
            continue

        rule_results = check_font_name(document, expected_value)

        for result in rule_results:
            result["ruleName"] = rule.get("name", "نوع الخط")
            result["ruleId"] = rule.get("ruleId")
            result["category"] = rule.get("category")
            result["sourcePage"] = rule.get("sourcePage")
            result["severity"] = rule.get("severity", "warning")
            results.append(result)

    return results


def _get_spacing_from_ppr(ppr):
    """قراءة إعداد التباعد من خصائص الفقرة أو النمط."""
    if ppr is None:
        return None

    spacing = ppr.find(qn("w:spacing"))

    if spacing is None:
        return None

    line = spacing.get(qn("w:line"))

    if line is None:
        return None

    try:
        line_value = int(line)
    except (TypeError, ValueError):
        return None

    line_rule = spacing.get(qn("w:lineRule"), "auto")

    if line_rule == "auto":
        # في Word، قيمة 240 تعني تباعدًا مفردًا.
        return {
            "kind": "multiple",
            "value": line_value / 240
        }

    # exact و atLeast تُخزّنان عادة بوحدة twips.
    return {
        "kind": "points" if line_rule == "exact" else "at_least",
        "value": line_value / 20
    }


def _get_paragraph_spacing(paragraph, document):
    """قراءة التباعد المباشر ثم البحث في الأنماط الموروثة."""
    # الأولوية لإعداد الفقرة نفسها.
    direct_ppr = paragraph._p.pPr
    spacing = _get_spacing_from_ppr(direct_ppr)

    if spacing is not None:
        return spacing

    # البحث في نمط الفقرة والنمط الأساسي الذي يرث منه.
    style = paragraph.style
    visited_styles = set()

    while style is not None:
        style_id = style.style_id

        if style_id in visited_styles:
            break

        visited_styles.add(style_id)

        style_ppr = style._element.pPr
        spacing = _get_spacing_from_ppr(style_ppr)

        if spacing is not None:
            return spacing

        style = style.base_style

    # البحث في الإعداد الافتراضي للفقرات داخل المستند.
    styles_element = document.styles.element
    doc_defaults = styles_element.find(qn("w:docDefaults"))

    if doc_defaults is not None:
        ppr_default = doc_defaults.find(
            f"{qn('w:pPrDefault')}/{qn('w:pPr')}"
        )
        spacing = _get_spacing_from_ppr(ppr_default)

        if spacing is not None:
            return spacing

    # عند عدم وجود إعداد صريح أو موروث، نستخدم القيمة الافتراضية
    # الشائعة في Word: تباعد مفرد.
    return {
        "kind": "multiple",
        "value": 1.0
    }


def check_line_spacing(document, expected_spacing):
    """فحص تباعد الأسطر باستخدام القيمة التي يحددها المسؤول."""
    results = []

    try:
        expected_spacing = float(expected_spacing)
    except (TypeError, ValueError):
        return [{
            "check": "line_spacing",
            "status": "error",
            "message": "قيمة تباعد الأسطر المطلوبة غير صالحة."
        }]

    if expected_spacing <= 0:
        return [{
            "check": "line_spacing",
            "status": "error",
            "message": "يجب أن تكون قيمة تباعد الأسطر أكبر من صفر."
        }]

    for paragraph_index, paragraph in enumerate(
        document.paragraphs, start=1
    ):
        paragraph_text = paragraph.text.strip()

        if not paragraph_text:
            continue

        spacing = _get_paragraph_spacing(paragraph, document)
        actual_value = spacing["value"]
        spacing_kind = spacing["kind"]

        # تتم مقارنة التباعد المتعدد بالقيمة التي أدخلها المسؤول.
        if spacing_kind == "multiple":
            is_match = abs(actual_value - expected_spacing) <= 0.01
            actual_display = actual_value
            expected_display = expected_spacing

        else:
            # التباعد الثابت بالنقاط أو الحد الأدنى بالنقاط
            # ليس هو نفسه قيمة التباعد المتعدد مثل 1.5.
            is_match = False
            actual_display = (
                f"{actual_value:g} نقطة "
                f"({'ثابت' if spacing_kind == 'points' else 'حد أدنى'})"
            )
            expected_display = expected_spacing

        if not is_match:
            results.append({
                "check": "line_spacing",
                "status": "warning",
                "paragraph": paragraph_index,
                "paragraphText": paragraph_text,
                "expected": expected_display,
                "actual": actual_display,
                "message": (
                    f"تباعد الأسطر في الفقرة {paragraph_index} "
                    f"لا يطابق القيمة المطلوبة {expected_display}. "
                    f"القيمة المكتشفة: {actual_display}."
                )
            })

    return results


def run_line_spacing_checks(document, active_rules):
    """تنفيذ فحوصات تباعد الأسطر وفق المعايير المفعّلة."""
    results = []

    for rule in active_rules:
        if rule.get("checkType") != "line_spacing":
            continue

        expected_value = rule.get("expectedValue")

        if expected_value is None or str(expected_value).strip() == "":
            results.append({
                "check": "line_spacing",
                "status": "error",
                "ruleName": rule.get("name", "تباعد الأسطر"),
                "ruleId": rule.get("ruleId"),
                "message": "لم تُحدد القيمة المطلوبة لتباعد الأسطر."
            })
            continue

        rule_results = check_line_spacing(document, expected_value)

        for result in rule_results:
            result["ruleName"] = rule.get("name", "تباعد الأسطر")
            result["ruleId"] = rule.get("ruleId")
            result["category"] = rule.get("category")
            result["sourcePage"] = rule.get("sourcePage")
            result["severity"] = rule.get("severity", "warning")
            results.append(result)

    return results
    


def run_page_margin_checks(document, rules):
    """فحص هوامش صفحات مستند Word وفق القواعد النشطة."""

    import re
    from docx.oxml.ns import qn

    results = []

    margin_rules = [
        rule for rule in rules
        if rule.get("checkType") == "margins"
    ]

    if not margin_rules:
        return results

    # تحديد أول فقرة في كل قسم اعتمادًا على فواصل الأقسام في Word.
    section_start_paragraphs = [0]
    paragraph_index = 0

    for element in document.element.body.iterchildren():

        if element.tag == qn("w:p"):
            paragraph_properties = element.find(qn("w:pPr"))

            if paragraph_properties is not None:
                section_properties = paragraph_properties.find(
                    qn("w:sectPr")
                )

                if section_properties is not None:
                    section_start_paragraphs.append(
                        paragraph_index + 1
                    )

            paragraph_index += 1

    text = "\n".join(
        paragraph.text for paragraph in document.paragraphs
    )

    arabic_count = len(re.findall(r"[\u0600-\u06FF]", text))
    english_count = len(re.findall(r"[A-Za-z]", text))

    language = "AR" if arabic_count >= english_count else "EN"

    for rule in margin_rules:

        rule_id = rule.get("ruleId") or rule.get("id")
        expected_value = rule.get("expectedValue", "")

        match = re.search(
            rf"(?:^|;){language}:([^;]+)",
            expected_value.strip()
        )

        if not match:
            results.append({
                "ruleId": rule_id,
                "check": "margins",
                "status": "error",
                "ruleName": rule.get("name", "هوامش الصفحات"),
                "message": "تعذر قراءة قيم الهوامش المطلوبة من المعيار.",
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        try:
            values = [
                float(value.strip())
                for value in match.group(1).split(",")
            ]

            if len(values) != 4:
                raise ValueError("يجب تحديد أربعة هوامش.")

            expected_top, expected_bottom, expected_right, expected_left = values

        except (ValueError, TypeError):
            results.append({
                "ruleId": rule_id,
                "check": "margins",
                "status": "error",
                "ruleName": rule.get("name", "هوامش الصفحات"),
                "message": "صيغة الهوامش غير صحيحة؛ يجب تحديد أربعة أرقام بالسنتيمتر.",
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        for section_index, section in enumerate(document.sections):

            section_number = section_index + 1

            actual_margins = {
                "الأعلى": section.top_margin.cm,
                "الأسفل": section.bottom_margin.cm,
                "اليمين": section.right_margin.cm,
                "اليسار": section.left_margin.cm
            }

            expected_margins = {
                "الأعلى": expected_top,
                "الأسفل": expected_bottom,
                "اليمين": expected_right,
                "اليسار": expected_left
            }

            differences = []

            for side, expected in expected_margins.items():

                actual = actual_margins[side]

                if abs(actual - expected) > 0.05:
                    differences.append(
                        f"{side}: الحالي {actual:.2f} سم، "
                        f"والمطلوب {expected:.2f} سم"
                    )

            if differences:

                start_paragraph = (
                    section_start_paragraphs[section_index]
                    if section_index < len(section_start_paragraphs)
                    else None
                )

                # لا نستخدم فهرسًا خارج عدد فقرات المستند.
                if (
                    start_paragraph is not None
                    and start_paragraph >= len(document.paragraphs)
                ):
                    start_paragraph = None

                results.append({
                    "ruleId": rule_id,
                    "check": "margins",
                    "status": "warning",
                    "ruleName": rule.get("name", "هوامش الصفحات"),
                    "message": (
                        f"القسم {section_number}: "
                        + "؛ ".join(differences)
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": start_paragraph
                })

    return results

def run_paper_size_checks(document, rules):
    """التحقق من أن حجم الورق A4 وفق القواعد النشطة."""

    results = []

    paper_rules = [
        rule for rule in rules
        if rule.get("checkType") == "paper_size"
    ]

    if not paper_rules:
        return results

    for rule in paper_rules:
        rule_id = rule.get("ruleId") or rule.get("id")

        expected_value = str(
            rule.get("expectedValue", "")
        ).strip().upper()

        if expected_value != "A4":
            results.append({
                "ruleId": rule_id,
                "check": "paper_size",
                "status": "error",
                "ruleName": rule.get("name", "حجم الورق"),
                "message": (
                    f"حجم الورق المطلوب '{expected_value}' "
                    "غير مدعوم في فحص حجم الورق الحالي."
                ),
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        expected_dimensions = sorted([21.0, 29.7])

        for section_number, section in enumerate(
            document.sections, start=1
        ):
            actual_width = section.page_width.cm
            actual_height = section.page_height.cm

            actual_dimensions = sorted([
                actual_width,
                actual_height
            ])

            is_a4 = all(
                abs(actual - expected) <= 0.1
                for actual, expected in zip(
                    actual_dimensions,
                    expected_dimensions
                )
            )

            if not is_a4:
                results.append({
                    "ruleId": rule_id,
                    "check": "paper_size",
                    "status": "warning",
                    "ruleName": rule.get("name", "حجم الورق"),
                    "message": (
                        f"القسم {section_number}: "
                        f"حجم الورق الحالي "
                        f"{actual_width:.2f} × " 
                        f"{actual_height:.2f} سم، "
                        "والمطلوب A4 "
                        "(21.00 × 29.70 سم)."
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": None
                })

    return results





def run_font_color_checks(document, rules):
    """فحص لون النص مع تجميع المقاطع المتجاورة ذات اللون المخالف."""

    from docx.oxml.ns import qn

    results = []

    color_rules = [
        rule for rule in rules
        if rule.get("checkType") == "font_color"
    ]

    if not color_rules:
        return results

    expected_color = "000000"

    def get_run_color(run):
        r_pr = run._element.rPr

        if r_pr is not None:
            color_element = r_pr.find(qn("w:color"))

            if color_element is not None:
                color_value = color_element.get(qn("w:val"))

                if color_value and color_value.lower() != "auto":
                    if len(color_value) == 6:
                        return color_value.upper()

                if color_element.get(qn("w:themeColor")):
                    return None

                if color_value == "auto":
                    return "000000"

        try:
            color = run.font.color

            if color.rgb is not None:
                return str(color.rgb).upper()

            if color.type is not None:
                return None
        except (AttributeError, ValueError):
            pass

        style = run.style

        while style is not None:
            try:
                color = style.font.color

                if color.rgb is not None:
                    return str(color.rgb).upper()

                if color.type is not None:
                    return None

                style = style.base_style
            except (AttributeError, ValueError):
                break

        return "000000"

    def is_hyperlink(run):
        element = run._element
        parent = element.getparent()

        while parent is not None:
            if parent.tag == qn("w:hyperlink"):
                return True
            parent = parent.getparent()

        return False

    for rule in color_rules:
        rule_id = rule.get("ruleId") or rule.get("id")

        for paragraph_index, paragraph in enumerate(document.paragraphs):
            paragraph_text = paragraph.text.strip()

            if not paragraph_text:
                continue

            wrong_groups = []
            current_group = None
            unknown_color = False

            for run in paragraph.runs:
                if not run.text:
                    continue

                if is_hyperlink(run):
                    if current_group is not None:
                        wrong_groups.append(current_group)
                        current_group = None
                    continue

                actual_color = get_run_color(run)

                if actual_color is None:
                    unknown_color = True

                    if current_group is not None:
                        wrong_groups.append(current_group)
                        current_group = None

                    continue

                if actual_color == expected_color:
                    if current_group is not None:
                        wrong_groups.append(current_group)
                        current_group = None
                    continue

                if (
                    current_group is not None
                    and current_group["color"] == actual_color
                ):
                    current_group["text"] += run.text

                else:
                    if current_group is not None:
                        wrong_groups.append(current_group)

                    current_group = {
                        "text": run.text,
                        "color": actual_color
                    }

            if current_group is not None:
                wrong_groups.append(current_group)

            # إنشاء ملاحظة لكل مقطع متصل يحمل اللون المخالف.
            for group in wrong_groups:
                offending_text = group["text"].strip()
                actual_color = group["color"]

                if not offending_text:
                    continue

                results.append({
                    "ruleId": rule_id,
                    "check": "font_color",
                    "status": "warning",
                    "ruleName": rule.get("name", "لون الخط"),
                    "message": (
                        f"لون النص «{offending_text}» "
                        f"في الفقرة {paragraph_index + 1} "
                        f"هو #{actual_color} بدلًا من #000000."
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": paragraph_index,
                    "paragraphText": paragraph_text,
                    "offendingText": offending_text,
                    "expected": "#000000",
                    "actual": f"#{actual_color}"
                })

            if unknown_color and not wrong_groups:
                results.append({
                    "ruleId": rule_id,
                    "check": "font_color",
                    "status": "error",
                    "ruleName": rule.get("name", "لون الخط"),
                    "message": (
                        f"تعذر تحديد لون النص في الفقرة "
                        f"{paragraph_index + 1} بدقة."
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": paragraph_index,
                    "paragraphText": paragraph_text
                })

    return results





def run_page_numbering_checks(document, rules, file_path):
    """التحقق من وجود حقول ترقيم الصفحات دون الاعتماد على Microsoft Word."""

    import re
    from docx.oxml.ns import qn

    results = []

    numbering_rules = [
        rule for rule in rules
        if rule.get("checkType") == "page_numbering"
    ]

    if not numbering_rules:
        return results

    numbering_found = False

    note = (
        "لم يتم العثور على ترقيم للصفحات. يرجى إضافة أرقام الصفحات "
        "والالتزام بدليل الكلية: الصفحات بعد الملخص بالترقيم الروماني "
        "الكبير (I, II, III, IV...)، ويبدأ الترقيم العادي من صفحة "
        "الباب الأول أو الفصل الأول (1, 2, 3...)، أما الملاحق فتُرقّم "
        "مثل A1, A2, A3...، ويكون رقم الصفحة أسفل الصفحة وفي المنتصف."
    )

    try:
        for section in document.sections:

            footer_types = (
                "footer",
                "first_page_footer",
                "even_page_footer"
            )

            for footer_type in footer_types:

                footer = getattr(section, footer_type)
                footer_element = footer._element

                # فحص حقول الترقيم البسيطة
                for field in footer_element.xpath(".//w:fldSimple"):

                    instruction = field.get(qn("w:instr"), "")

                    if re.search(r"\bPAGE\b", instruction, re.IGNORECASE):
                        numbering_found = True
                        break

                if numbering_found:
                    break

                # فحص حقول الترقيم المركبة
                instruction_texts = footer_element.xpath(
                    ".//w:instrText"
                )

                instruction = " ".join(
                    node.text or ""
                    for node in instruction_texts
                )

                if re.search(r"\bPAGE\b", instruction, re.IGNORECASE):
                    numbering_found = True
                    break

            if numbering_found:
                break

        if numbering_found:
            return results

        for rule in numbering_rules:

            rule_id = rule.get("ruleId") or rule.get("id")

            results.append({
                "ruleId": rule_id,
                "check": "page_numbering",
                "status": "warning",
                "ruleName": rule.get("name", "ترقيم الصفحات"),
                "category": rule.get("category"),
                "sourcePage": rule.get("sourcePage"),
                "severity": rule.get("severity", "warning"),
                "message": note
            })

        return results

    except Exception as error:

        print(f"Page numbering check failed: {error}")

        for rule in numbering_rules:

            rule_id = rule.get("ruleId") or rule.get("id")

            results.append({
                "ruleId": rule_id,
                "check": "page_numbering",
                "status": "error",
                "ruleName": rule.get("name", "ترقيم الصفحات"),
                "severity": "warning",
                "message": (
                    "تعذر التحقق من ترقيم الصفحات. "
                    "يرجى التحقق من الملف يدويًا."
                )
            })

        return results
