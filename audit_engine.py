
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

        rule["ruleId"] = rule.get("ruleId") or doc.id
        active_rules.append(rule)

    return active_rules


def check_font_size(document, expected_size):
    """فحص حجم الخط مع تحديد النصوص التي تستخدم حجمًا مخالفًا."""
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

        # تجميع النصوص التي تستخدم حجم الخط المخالف نفسه.
        incorrect_sizes = {}

        for run in paragraph.runs:
            run_text = run.text

            if not run_text.strip() or run.font.size is None:
                continue

            actual_size = run.font.size.pt

            if abs(actual_size - expected_size) > 0.01:
                if actual_size not in incorrect_sizes:
                    incorrect_sizes[actual_size] = []

                incorrect_sizes[actual_size].append(run_text)

        for actual_size, offending_parts in sorted(
            incorrect_sizes.items()
        ):
            offending_text = "".join(offending_parts).strip()

            results.append({
                "check": "font_size",
                "status": "warning",
                "paragraph": paragraph_index,
                "paragraphText": paragraph_text,
                "offendingText": offending_text,
                "offendingParts": offending_parts,
                "expected": expected_size,
                "actual": actual_size,
                "message": (
                    f"حجم الخط في الفقرة {paragraph_index} "
                    f"هو {actual_size} بدلًا من {expected_size}."
                )
            })

    return results


def run_font_size_checks(document, active_rules):
    """تنفيذ فحوصات حجم الخط وفق المعايير المفعّلة."""
    results = []

    for rule in active_rules:
        if rule.get("checkType") != "font_size":
            continue

        expected_value = rule.get("expectedValue")

        if expected_value is None or str(expected_value).strip() == "":
            results.append({
                "check": "font_size",
                "status": "error",
                "ruleName": rule.get("name", "حجم الخط"),
                "ruleId": rule.get("ruleId"),
                "message": "لم تُحدد القيمة المطلوبة لحجم الخط."
            })
            continue

        rule_results = check_font_size(document, expected_value)

        for result in rule_results:
            result["ruleName"] = rule.get("name", "حجم الخط")
            result["ruleId"] = rule.get("ruleId")
            result["category"] = rule.get("category")
            result["sourcePage"] = rule.get("sourcePage")
            result["severity"] = rule.get("severity", "warning")
            results.append(result)

    return results


def check_font_name(document, expected_font, target_language=None):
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

    # لغة الفحص مستقلة عن اسم الخط المطلوب وتُحدد من معيار Firebase.
    # لا نخمن اللغة إذا كان الحقل غائبًا أو غير صالح.
    if not isinstance(target_language, str):
        target_language = ""
    else:
        target_language = target_language.strip().casefold()

    if target_language not in ("arabic", "latin", "all"):
        return [{
            "check": "font_name",
            "status": "error",
            "message": (
                "لغة التدقيق غير محددة أو غير صالحة. "
                "يرجى ضبط targetLanguage في معيار التدقيق "
                "على arabic أو latin أو all."
            )
        }]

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
                suffix = "major" if level == "majorFont" else "minor"

                # قراءة الخط اللاتيني
                latin_node = root.find(
                    f".//a:fontScheme/a:{level}/a:latin",
                    namespaces=ns
                )

                if latin_node is not None:
                    typeface = latin_node.get("typeface")

                    if typeface:
                        theme_fonts[f"{suffix}Ascii"] = typeface
                        theme_fonts[f"{suffix}HAnsi"] = typeface

                # قراءة الخط العربي من cs أولاً
                cs_node = root.find(
                    f".//a:fontScheme/a:{level}/a:cs",
                    namespaces=ns
                )

                typeface = (
                    cs_node.get("typeface")
                    if cs_node is not None
                    else None
                )

                # إذا لم يوجد، نقرأ الخط المخصص للغة العربية
                if not typeface:
                    arab_node = root.find(
                        f".//a:fontScheme/a:{level}/a:font[@script='Arab']",
                        namespaces=ns
                    )

                    if arab_node is not None:
                        typeface = arab_node.get("typeface")

                if typeface:
                    theme_fonts[f"{suffix}Bidi"] = typeface

                print(
                    "THEME:",
                    level,
                    "Latin:",
                    theme_fonts.get(f"{suffix}Ascii"),
                    "Bidi:",
                    theme_fonts.get(f"{suffix}Bidi")
                )
                        
                        
    except Exception:
        # لا نوقف التدقيق كله إذا تعذر تحليل ملف القالب.
        theme_fonts = {}

    def get_run_font_name(run, language):
        """قراءة الخط المباشر أو الموروث من أنماط Word."""

        if language == "arabic":
            direct_keys = ("cs", "ascii", "hAnsi", "eastAsia")
            theme_keys = (
                "cstheme",
                "asciiTheme",
                "hAnsiTheme",
                "eastAsiaTheme"
            )
        else:
            direct_keys = ("ascii", "hAnsi", "cs", "eastAsia")
            theme_keys = (
                "asciiTheme",
                "hAnsiTheme",
                "cstheme",
                "eastAsiaTheme"
            )

        def read_font(r_fonts):
            if r_fonts is None:
                return None

            for direct_key, theme_key in zip(
                direct_keys, theme_keys
            ):
                theme_value = r_fonts.get(qn(f"w:{theme_key}"))

                if not theme_value:
                    theme_value = r_fonts.get(
                        qn(f"w:{theme_key.lower()}")
                    )

                if theme_value:
                    resolved_font = theme_fonts.get(theme_value)

                    if resolved_font:
                        return resolved_font

                direct_font = r_fonts.get(
                    qn(f"w:{direct_key}")
                )

                if direct_font:
                    return direct_font

            return None

        # 1. الخط المحدد مباشرة داخل النص.
        run_properties = run._element.rPr

        if run_properties is not None:
            font_name = read_font(run_properties.rFonts)

            if font_name:
                return font_name

        # 2. البحث داخل نمط النص ونمط الفقرة.
        styles = [run.style, run._parent.style]
        visited_styles = set()

        for style in styles:
            while style is not None:
                if style.style_id in visited_styles:
                    break

                visited_styles.add(style.style_id)

                style_properties = style._element.rPr

                if style_properties is not None:
                    font_name = read_font(
                        style_properties.rFonts
                    )

                    if font_name:
                        return font_name

                style = style.base_style

        # 3. الخط الافتراضي للمستند.
        styles_element = document.styles.element

        default_fonts = styles_element.find(
            f"{qn('w:docDefaults')}/"
            f"{qn('w:rPrDefault')}/"
            f"{qn('w:rPr')}/"
            f"{qn('w:rFonts')}"
        )

        font_name = read_font(default_fonts)

        if font_name:
            return font_name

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

        # نقرأ لغة الفحص والخط المطلوب من نفس المعيار النشط.
        target_language = rule.get("targetLanguage")
        rule_results = check_font_name(
            document,
            expected_value,
            target_language
        )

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
        line_value = float(line)
    except (TypeError, ValueError):
        return None

    line_rule = spacing.get(qn("w:lineRule"), "auto")

    if line_rule == "auto":
        return {
            "kind": "multiple",
            "value": line_value / 240
        }

    return {
        "kind": "points" if line_rule == "exact" else "at_least",
        "value": line_value / 20
    }


def _get_paragraph_spacing(paragraph, document):
    """قراءة التباعد المباشر ثم البحث في الأنماط الموروثة."""
    direct_ppr = paragraph._p.pPr
    spacing = _get_spacing_from_ppr(direct_ppr)

    if spacing is not None:
        return spacing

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

    styles_element = document.styles.element
    doc_defaults = styles_element.find(qn("w:docDefaults"))

    if doc_defaults is not None:
        ppr_default = doc_defaults.find(
            f"{qn('w:pPrDefault')}/{qn('w:pPr')}"
        )
        spacing = _get_spacing_from_ppr(ppr_default)

        if spacing is not None:
            return spacing

    return {
        "kind": "multiple",
        "value": 1.0
    }


def check_line_spacing(document, expected_spacing):
    """فحص تباعد الأسطر وتحديد الفقرة المتأثرة."""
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

        if spacing_kind == "multiple":
            is_match = abs(actual_value - expected_spacing) <= 0.01
            actual_display = actual_value
            expected_display = expected_spacing
        else:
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

                # التباعد خاص بالفقرة كلها، لذلك النص المتأثر
                # هو الفقرة كاملة وليس كلمة منفردة.
                "offendingText": paragraph_text,
                "offendingParts": [paragraph_text],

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


def _get_margin_cm(section, side):
    """قراءة هامش الصفحة بالسنتيمتر مع دعم القيم العشرية."""
    pg_mar = section._sectPr.pgMar

    if pg_mar is None:
        return None

    raw_value = pg_mar.get(qn(f"w:{side}"))

    if raw_value is None:
        return None

    try:
        return float(raw_value) * 2.54 / 1440
    except (TypeError, ValueError):
        return None



def run_page_margin_checks(document, rules):
    """فحص هوامش صفحات مستند Word مع إرفاق أول فقرة من كل قسم."""

    import re
    from docx.oxml.ns import qn

    results = []

    def get_margin_cm(section, side):
        pg_mar = section._sectPr.pgMar

        if pg_mar is None:
            return None

        raw_value = pg_mar.get(qn(f"w:{side}"))

        if raw_value is None:
            return None

        try:
            return float(raw_value) * 2.54 / 1440
        except (TypeError, ValueError):
            return None

    margin_rules = [
        rule for rule in rules
        if rule.get("checkType") == "margins"
    ]

    if not margin_rules:
        return results

    # تحديد بداية كل قسم اعتمادًا على فواصل الأقسام في Word.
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

    # تحديد لغة المستند.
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
                "الأعلى": get_margin_cm(section, "top"),
                "الأسفل": get_margin_cm(section, "bottom"),
                "اليمين": get_margin_cm(section, "right"),
                "اليسار": get_margin_cm(section, "left")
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

                if actual is None:
                    differences.append(
                        f"تعذر قراءة الهامش {side}"
                    )
                    continue

                if abs(actual - expected) > 0.05:
                    differences.append(
                        f"{side}: الحالي {actual:.2f} سم، "
                        f"والمطلوب {expected:.2f} سم"
                    )

            if differences:

                # رقم أول فقرة في القسم، مع الإبقاء على الترقيم الحالي.
                start_paragraph = (
                    section_start_paragraphs[section_index]
                    if section_index < len(section_start_paragraphs)
                    else None
                )

                # تحديد أول فقرة غير فارغة داخل القسم.
                paragraph_text = ""

                if start_paragraph is not None:

                    if section_index + 1 < len(section_start_paragraphs):
                        end_paragraph = section_start_paragraphs[
                            section_index + 1
                        ]
                    else:
                        end_paragraph = len(document.paragraphs)

                    for index in range(
                        start_paragraph,
                        min(end_paragraph, len(document.paragraphs))
                    ):
                        candidate = document.paragraphs[index].text.strip()

                        if candidate:
                            paragraph_text = candidate
                            break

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
                    "paragraph": start_paragraph,
                    "paragraphText": paragraph_text
                })

    return results



def run_paper_size_checks(document, rules):
    """التحقق من حجم الورق وفق الأبعاد المحفوظة في Firebase."""

    results = []

    paper_rules = [
        rule for rule in rules
        if rule.get("checkType") == "paper_size"
    ]

    for rule in paper_rules:
        rule_id = rule.get("ruleId") or rule.get("id")
        expected_value = rule.get("expectedValue")

        if not isinstance(expected_value, dict):
            results.append({
                "ruleId": rule_id,
                "check": "paper_size",
                "status": "error",
                "ruleName": rule.get("name", "حجم الورق"),
                "message": "قيمة حجم الورق في Firebase غير صالحة.",
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        try:
            paper_name = str(expected_value["name"]).strip()
            width = float(expected_value["width"])
            height = float(expected_value["height"])
            unit = str(expected_value.get("unit", "mm")).lower()

            if unit == "mm":
                width /= 10
                height /= 10
            elif unit == "m":
                width *= 100
                height *= 100
            elif unit != "cm":
                raise ValueError("وحدة قياس غير مدعومة.")

            if width <= 0 or height <= 0:
                raise ValueError("الأبعاد يجب أن تكون أكبر من صفر.")

        except (KeyError, TypeError, ValueError):
            results.append({
                "ruleId": rule_id,
                "check": "paper_size",
                "status": "error",
                "ruleName": rule.get("name", "حجم الورق"),
                "message": "تعذر قراءة اسم أو أبعاد حجم الورق من Firebase.",
                "severity": rule.get("severity", "error"),
                "paragraph": None
            })
            continue

        expected_dimensions = sorted([width, height])

        for section_number, section in enumerate(
            document.sections, start=1
        ):
            actual_width = section.page_width.cm
            actual_height = section.page_height.cm

            actual_dimensions = sorted([
                actual_width,
                actual_height
            ])

            is_match = all(
                abs(actual - expected) <= 0.1
                for actual, expected in zip(
                    actual_dimensions,
                    expected_dimensions
                )
            )

            if not is_match:
                results.append({
                    "ruleId": rule_id,
                    "check": "paper_size",
                    "status": "warning",
                    "ruleName": rule.get("name", "حجم الورق"),
                    "message": (
                        f"القسم {section_number}: "
                        f"حجم الورق الحالي "
                        f"{actual_width:.2f} × {actual_height:.2f} سم، "
                        f"والمطلوب {paper_name} "
                        f"({width:.2f} × {height:.2f} سم)."
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": None
                })

    return results


def run_font_color_checks(document, rules):
    """فحص لون النص باستخدام اللون المطلوب من Firebase."""

    from docx.oxml.ns import qn

    results = []

    color_rules = [
        rule for rule in rules
        if rule.get("checkType") == "font_color"
    ]

    if not color_rules:
        return results

    def normalize_color(value):
        """توحيد صيغة اللون إلى ستة أحرف hexadecimal."""

        if not isinstance(value, str):
            return None

        color = value.strip().replace("#", "").upper()

        if len(color) != 6:
            return None

        try:
            int(color, 16)
            return color
        except ValueError:
            return None

    def get_run_color(run):
        """استخراج لون النص من التنسيق المباشر أو النمط."""

        r_pr = run._element.rPr

        if r_pr is not None:
            color_element = r_pr.find(qn("w:color"))

            if color_element is not None:
                color_value = color_element.get(qn("w:val"))

                if color_value:
                    if color_value.lower() == "auto":
                        return "000000"

                    normalized = normalize_color(color_value)

                    if normalized:
                        return normalized

                if color_element.get(qn("w:themeColor")):
                    return None

        try:
            color = run.font.color

            if color.rgb is not None:
                return normalize_color(str(color.rgb))

            if color.type is not None:
                return None

        except (AttributeError, ValueError):
            pass

        style = run.style

        while style is not None:
            try:
                color = style.font.color

                if color.rgb is not None:
                    return normalize_color(str(color.rgb))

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
        expected_value = normalize_color(rule.get("expectedValue"))

        if expected_value is None:
            results.append({
                "ruleId": rule_id,
                "check": "font_color",
                "status": "error",
                "ruleName": rule.get("name", "لون الخط"),
                "message": "قيمة لون الخط في Firebase غير صالحة.",
                "severity": rule.get("severity", "error")
            })
            continue

        for paragraph_index, paragraph in enumerate(
            document.paragraphs, start=1
        ):
            paragraph_text = paragraph.text.strip()

            if not paragraph_text:
                continue

            wrong_colors = {}
            unknown_color_parts = []

            for run in paragraph.runs:

                run_text = run.text

                if not run_text.strip():
                    continue

                if is_hyperlink(run):
                    continue

                actual_color = get_run_color(run)

                if actual_color is None:
                    unknown_color_parts.append(run_text)

                elif actual_color != expected_value:
                    if actual_color not in wrong_colors:
                        wrong_colors[actual_color] = []

                    wrong_colors[actual_color].append(run_text)

            for actual_color, offending_parts in wrong_colors.items():

                offending_text = "".join(offending_parts).strip()

                if not offending_text:
                    continue

                results.append({
                    "ruleId": rule_id,
                    "check": "font_color",
                    "status": "warning",
                    "ruleName": rule.get("name", "لون الخط"),
                    "message": (
                        f"لون النص في الفقرة {paragraph_index} "
                        f"هو #{actual_color}، "
                        f"والمطلوب #{expected_value}."
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": paragraph_index,
                    "paragraphText": paragraph_text,
                    "offendingText": offending_text,
                    "offendingParts": offending_parts,
                    "expected": f"#{expected_value}",
                    "actual": f"#{actual_color}"
                })

            if unknown_color_parts:

                offending_text = "".join(
                    unknown_color_parts
                ).strip()

                results.append({
                    "ruleId": rule_id,
                    "check": "font_color",
                    "status": "error",
                    "ruleName": rule.get("name", "لون الخط"),
                    "message": (
                        f"تعذر تحديد لون بعض النصوص في الفقرة "
                        f"{paragraph_index} بدقة."
                    ),
                    "severity": rule.get("severity", "error"),
                    "paragraph": paragraph_index,
                    "paragraphText": paragraph_text,
                    "offendingText": offending_text,
                    "offendingParts": unknown_color_parts,
                    "expected": f"#{expected_value}",
                    "actual": "تعذر تحديد اللون"
                })

    return results


def run_page_numbering_checks(document, rules, file_path):
    """التحقق من وجود ترقيم الصفحات وفق وصف المعيار في Firebase."""

    import re
    from docx.oxml.ns import qn

    results = []

    numbering_rules = [
        rule for rule in rules
        if rule.get("checkType") == "page_numbering"
    ]

    if not numbering_rules:
        return results

    try:
        numbering_found = False

        for section in document.sections:

            footer_types = (
                "footer",
                "first_page_footer",
                "even_page_footer"
            )

            for footer_type in footer_types:

                footer = getattr(section, footer_type)
                footer_element = footer._element

                for field in footer_element.xpath(".//w:fldSimple"):

                    instruction = field.get(qn("w:instr"), "")

                    if re.search(
                        r"\bPAGE\b",
                        instruction,
                        re.IGNORECASE
                    ):
                        numbering_found = True
                        break

                if numbering_found:
                    break

                instruction_texts = footer_element.xpath(
                    ".//w:instrText"
                )

                instruction = " ".join(
                    node.text or ""
                    for node in instruction_texts
                )

                if re.search(
                    r"\bPAGE\b",
                    instruction,
                    re.IGNORECASE
                ):
                    numbering_found = True
                    break

            if numbering_found:
                break

        if numbering_found:
            return results

        for rule in numbering_rules:

            rule_id = rule.get("ruleId") or rule.get("id")
            expected_value = rule.get("expectedValue")

            if not isinstance(expected_value, str):
                expected_value = ""

            expected_value = expected_value.strip()

            if not expected_value:
                results.append({
                    "ruleId": rule_id,
                    "check": "page_numbering",
                    "status": "error",
                    "ruleName": rule.get("name", "ترقيم الصفحات"),
                    "severity": rule.get("severity", "error"),
                    "message": "لم تُحدد متطلبات ترقيم الصفحات في Firebase."
                })
                continue

            results.append({
                "ruleId": rule_id,
                "check": "page_numbering",
                "status": "warning",
                "ruleName": rule.get("name", "ترقيم الصفحات"),
                "category": rule.get("category"),
                "sourcePage": rule.get("sourcePage"),
                "severity": rule.get("severity", "warning"),
                "expected": expected_value,
                "message": (
                    "لم يتم العثور على ترقيم للصفحات. "
                    f"المطلوب وفق معيار Firebase: {expected_value}"
                )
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
