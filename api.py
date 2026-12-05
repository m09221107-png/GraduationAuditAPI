"""خدمة التدقيق المحلية للموقع الثابت - دون Flask."""
import os
import json
import tempfile
import shutil
import subprocess
import pymupdf
import traceback
from pathlib import Path
from datetime import datetime, timezone

import firebase_admin
from firebase_admin import credentials, firestore, auth as firebase_auth
from fastapi import FastAPI, UploadFile, File, Header, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.concurrency import run_in_threadpool
from urllib.request import Request, urlopen
from urllib.error import HTTPError, URLError
from pydantic import BaseModel
from chatbot_service import get_chatbot_response

from audit_engine import (
    load_docx,
    get_paragraph_count,
    get_active_rules,
    run_font_size_checks,
    run_font_name_checks,
    run_line_spacing_checks,
    run_page_margin_checks,
    run_paper_size_checks,
    run_font_color_checks,
    run_page_numbering_checks,
)
from project_structure import check_project_structure
from ai_content_checker import analyze_content, analyze_components

class ChatbotRequest(BaseModel):
    message: str


class StudentStatusRequest(BaseModel):
    active: bool
MAX_FILE_SIZE = 20 * 1024 * 1024

def initialize_firebase():
    if firebase_admin._apps:
        return firestore.client()

    service_account_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")

    if service_account_json:
        try:
            service_account_info = json.loads(service_account_json)
            credential = credentials.Certificate(service_account_info)
            firebase_admin.initialize_app(credential)
            return firestore.client()
        except Exception as e:
            raise RuntimeError(
                f"فشل إعداد Firebase من متغير البيئة: {e}"
            )

    credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")

    if credentials_path and os.path.isfile(credentials_path):
        credential = credentials.Certificate(credentials_path)
        firebase_admin.initialize_app(credential)
        return firestore.client()

    raise RuntimeError(
        "لم يتم العثور على بيانات اعتماد Firebase."
    )
db = initialize_firebase()
app = FastAPI(title="Graduation Audit API", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://127.0.0.1:5500",
        "http://localhost:5500",
        "http://127.0.0.1:5501",
        "http://localhost:5501",
        "https://m09221107-png.github.io",
    ],
    allow_credentials=False,
    allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
GMAIL_ADDRESS = "graduationaudit@gmail.com"



def send_audit_email(recipient, filename, audit_id):
    """إرسال إشعار التدقيق عبر Google Apps Script باستخدام HTTPS."""

    script_url = os.environ.get("GMAIL_SCRIPT_URL", "").strip()
    shared_secret = os.environ.get("GMAIL_SCRIPT_SECRET", "").strip()

    if not script_url or not shared_secret:
        print("لم يتم ضبط إعدادات خدمة البريد في Render.", flush=True)
        return False

    if not script_url.startswith("https://script.google.com/macros/s/") or not script_url.endswith("/exec"):
        print("رابط خدمة البريد غير صالح.", flush=True)
        return False

    payload = {
        "secret": shared_secret,
        "recipient": recipient,
        "filename": filename,
        "auditId": audit_id
    }

    request = Request(
        script_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json"
        },
        method="POST"
    )

    try:
        # يتبع إعادة التوجيه التي تستخدمها Google Content Service.
        with urlopen(request, timeout=45) as response:
            response_text = response.read().decode("utf-8")

        result = json.loads(response_text)

        if result.get("success") is True:
            print("تم إرسال رسالة التدقيق بنجاح.", flush=True)
            return True

        error_code = result.get("error", "unknown_error")
        print(f"فشل إرسال البريد. رمز الخطأ: {error_code}", flush=True)
        return False

    except HTTPError as exc:
        print(f"خطأ HTTP من خدمة البريد: {exc.code}", flush=True)
        return False

    except URLError as exc:
        print(f"تعذر الاتصال بخدمة البريد: {exc.reason}", flush=True)
        return False

    except (TimeoutError, OSError) as exc:
        print("حدث خطأ أثناء الاتصال بخدمة البريد:", repr(exc), flush=True)
        return False

    except json.JSONDecodeError:
        print("استجابة خدمة البريد ليست بصيغة JSON صحيحة.", flush=True)
        return False

    except Exception as exc:
        print("خطأ غير متوقع أثناء إرسال البريد:", repr(exc), flush=True)
        return False

def verify_student(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="يجب تسجيل الدخول أولًا.")

    token = authorization.split(" ", 1)[1].strip()
    try:
        decoded = firebase_auth.verify_id_token(token)
    except Exception:
        raise HTTPException(status_code=401, detail="انتهت جلسة الدخول أو أن رمز الدخول غير صالح.")

    uid = decoded.get("uid")
    if not uid:
        raise HTTPException(status_code=401, detail="تعذر تحديد حساب المستخدم.")

    profile_snapshot = db.collection("users").document(uid).get()
    if not profile_snapshot.exists:
        raise HTTPException(status_code=403, detail="ملف المستخدم غير موجود.")

    profile = profile_snapshot.to_dict() or {}
    if profile.get("active") is not True:
        raise HTTPException(status_code=403, detail="الحساب غير نشط.")
    if profile.get("role") != "student":
        raise HTTPException(status_code=403, detail="خدمة التدقيق متاحة لحسابات الطلاب فقط.")

    return uid, profile

def verify_admin(authorization: str | None):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(
            status_code=401,
            detail="يجب تسجيل الدخول أولاً."
        )

    token = authorization.split(" ", 1)[1].strip()

    try:
        decoded = firebase_auth.verify_id_token(token)
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="انتهت جلسة الدخول أو أن رمز الدخول غير صالح."
        )

    uid = decoded.get("uid")

    if not uid:
        raise HTTPException(
            status_code=401,
            detail="تعذر تحديد حساب المستخدم."
        )

    profile_snapshot = db.collection("users").document(uid).get()

    if not profile_snapshot.exists:
        raise HTTPException(
            status_code=403,
            detail="ملف المسؤول غير موجود."
        )

    profile = profile_snapshot.to_dict() or {}

    if profile.get("active") is not True:
        raise HTTPException(
            status_code=403,
            detail="حساب المسؤول غير نشط."
        )

    if profile.get("role") != "admin":
        raise HTTPException(
            status_code=403,
            detail="هذه الخدمة مخصصة للمسؤول فقط."
        )

    return uid, profile
def calculate_compliance_percentage(rules, results):
    supported_checks = {
        "font_size", "font_name", "line_spacing", "margins",
        "paper_size", "font_color", "page_numbering"
    }
    eligible_rules = {}
    for rule in rules:
        rule_id = rule.get("ruleId") or rule.get("id")
        if rule_id and rule.get("checkType") in supported_checks:
            eligible_rules[rule_id] = rule

    failed_rules = set()
    uncheckable_rules = set()
    for result in results:
        rule_id = result.get("ruleId")
        if rule_id not in eligible_rules:
            continue
        if result.get("status") in ("warning", "review"):
            failed_rules.add(rule_id)
        elif result.get("status") == "error":
            uncheckable_rules.add(rule_id)

    uncheckable_rules -= failed_rules
    total = len(eligible_rules)
    uncheckable = len(uncheckable_rules)
    checked_total = total - uncheckable
    not_matched = len(failed_rules)
    matched = checked_total - not_matched
    percentage = round((matched / checked_total) * 100) if checked_total else None

    matched_rules, not_matched_rules, uncheckable_list = [], [], []
    for rule_id, rule in eligible_rules.items():
        info = {
            "ruleId": rule_id,
            "name": rule.get("name", "معيار بدون اسم"),
            "checkType": rule.get("checkType"),
            "expectedValue": rule.get("expectedValue"),
        }
        if rule_id in failed_rules:
            not_matched_rules.append(info)
        elif rule_id in uncheckable_rules:
            uncheckable_list.append(info)
        else:
            matched_rules.append(info)

    return {
        "percentage": percentage,
        "matched": matched,
        "not_matched": not_matched,
        "uncheckable": uncheckable,
        "total": total,
        "checked_total": checked_total,
        "matched_rules": matched_rules,
        "not_matched_rules": not_matched_rules,
        "uncheckable_rules": uncheckable_list,
    }






def get_word_page_numbers(file_path, paragraph_texts):
    """
    استخراج أرقام صفحات تقريبية من DOCX باستخدام علامات الصفحات
    وفواصل الأقسام، مع الاحتفاظ بفهرسة فقرات python-docx التي تبدأ من الصفر.
    """
    import zipfile
    import xml.etree.ElementTree as ET

    W = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    page_numbers = {}

    def get_paragraph_break_positions(paragraph_element):
        """جمع مواضع فواصل الصفحات مع إزالة العلامات المكررة."""
        positions = set()
        text_length = 0
        page_break_before = False

        paragraph_properties = paragraph_element.find(W + "pPr")

        if paragraph_properties is not None:
            page_break_before = (
                paragraph_properties.find(W + "pageBreakBefore") is not None
            )

        for element in paragraph_element.iter():
            if element.tag == W + "t":
                text_length += len(element.text or "")

            elif element.tag == W + "lastRenderedPageBreak":
                positions.add(text_length)

            elif element.tag == W + "br":
                if element.get(W + "type") == "page":
                    positions.add(text_length)

        return positions, page_break_before

    try:
        with zipfile.ZipFile(file_path, "r") as docx:
            root = ET.fromstring(docx.read("word/document.xml"))
            body = root.find(W + "body")

            if body is None:
                return {}

            page = 1
            direct_index = 0
            previous_section_break = False

            for child in list(body):
                kind = child.tag.split("}")[-1]

                # معالجة علامات الصفحات داخل الجداول.
                if kind == "tbl":
                    for table_paragraph in child.findall(".//" + W + "p"):
                        break_positions, page_break_before = (
                            get_paragraph_break_positions(table_paragraph)
                        )

                        if page_break_before:
                            page += 1

                        leading_breaks = sum(
                            1 for position in break_positions if position == 0
                        )

                        internal_breaks = sum(
                            1 for position in break_positions if position > 0
                        )

                        page += leading_breaks + internal_breaks

                    continue

                if kind != "p":
                    continue

                if direct_index >= len(paragraph_texts):
                    break

                break_positions, page_break_before = (
                    get_paragraph_break_positions(child)
                )

                if page_break_before:
                    page += 1

                # منع احتساب بداية صفحة مكررة بعد فاصل القسم.
                if previous_section_break and 0 in break_positions:
                    break_positions.discard(0)

                leading_breaks = sum(
                    1 for position in break_positions if position == 0
                )

                page += leading_breaks

                # الفهرسة تبدأ من الصفر.
                page_numbers[direct_index] = page
                direct_index += 1

                internal_breaks = sum(
                    1 for position in break_positions if position > 0
                )

                page += internal_breaks

                paragraph_properties = child.find(W + "pPr")

                section_properties = (
                    paragraph_properties.find(W + "sectPr")
                    if paragraph_properties is not None
                    else None
                )

                previous_section_break = False

                if section_properties is not None:
                    section_type = section_properties.find(W + "type")

                    section_value = (
                        section_type.get(W + "val")
                        if section_type is not None
                        else "nextPage"
                    )

                    if section_value == "nextPage":
                        page += 1
                        previous_section_break = True

                    elif section_value == "oddPage":
                        page += 1

                        if page % 2 == 0:
                            page += 1

                        previous_section_break = True

                    elif section_value == "evenPage":
                        page += 1

                        if page % 2 == 1:
                            page += 1

                        previous_section_break = True

                    # continuous و nextColumn لا يبدآن صفحة جديدة بالضرورة.

            print(
                f"تم تحديد صفحات {len(page_numbers)} فقرة "
                f"من أصل {len(paragraph_texts)}.",
                flush=True
            )

            return page_numbers

    except Exception as exc:
        print(
            "تعذر استخراج أرقام الصفحات:",
            repr(exc),
            flush=True
        )

        return {}

def get_actual_page_count(file_path):
    """
    استخراج عدد الصفحات من بيانات Word المحفوظة.
    عند عدم توفر العدد، يتم تحويل DOCX إلى PDF باستخدام LibreOffice.
    """

    import zipfile
    import xml.etree.ElementTree as ET

    # الطريقة الأولى: قراءة عدد الصفحات المحفوظ في Word.
    try:
        with zipfile.ZipFile(file_path, "r") as docx:
            app_xml = docx.read("docProps/app.xml")
            root = ET.fromstring(app_xml)

            for element in root.iter():
                if element.tag.split("}")[-1] == "Pages":
                    value = (element.text or "").strip()

                    if value.isdigit() and int(value) > 0:
                        pages = int(value)

                        print(
                            f"عدد الصفحات المحفوظ في Word: {pages}",
                            flush=True
                        )

                        return pages

    except Exception as exc:
        print(
            "تعذر قراءة عدد الصفحات المحفوظ في Word:",
            repr(exc),
            flush=True
        )

    # الطريقة الثانية: تحويل المستند إلى PDF بواسطة LibreOffice.
    temp_dir = None

    try:
        libreoffice = (
            shutil.which("libreoffice")
            or shutil.which("soffice")
        )

        if not libreoffice:
            raise RuntimeError("LibreOffice غير متوفر على الخادم.")

        temp_dir = tempfile.mkdtemp(prefix="page_count_")

        profile_dir = os.path.join(temp_dir, "lo_profile")
        os.makedirs(profile_dir, exist_ok=True)

        command = [
            libreoffice,
            "--headless",
            f"-env:UserInstallation={Path(profile_dir).as_uri()}",
            "--convert-to",
            "pdf",
            "--outdir",
            temp_dir,
            file_path
        ]

        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=180
        )

        pdf_path = os.path.join(
            temp_dir,
            Path(file_path).stem + ".pdf"
        )

        if process.returncode != 0 or not os.path.isfile(pdf_path):
            raise RuntimeError(
                f"فشل تحويل المستند إلى PDF: {process.stderr}"
            )

        with pymupdf.open(pdf_path) as pdf:
            pages = len(pdf)

        if pages <= 0:
            raise RuntimeError("لم يتم استخراج عدد صفحات صالح.")

        print(
            f"عدد الصفحات بعد تحويل PDF: {pages}",
            flush=True
        )

        return pages

    except Exception as exc:
        print(
            "تعذر حساب عدد الصفحات:",
            repr(exc),
            flush=True
        )

        return None

    finally:
        if temp_dir and os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
            

def get_pdf_page_data(file_path, paragraph_texts):
    """
    تحويل ملف DOCX إلى PDF، واستخراج رقم الصفحة لكل فقرة
    اعتمادًا على النص الموجود فعليًا في صفحات PDF.
    """

    import re
    import unicodedata

    temp_dir = None

    def normalize_text(text):
        if not text:
            return ""

        text = unicodedata.normalize("NFKC", text)

        # إزالة التشكيل والتطويل.
        text = re.sub(r"[\u064B-\u065F\u0670ـ]", "", text)

        # إزالة المسافات والأسطر لتسهيل المطابقة.
        text = re.sub(r"\s+", "", text)

        return text

    try:
        libreoffice = (
            shutil.which("libreoffice")
            or shutil.which("soffice")
        )

        if not libreoffice:
            raise RuntimeError("LibreOffice غير متوفر على الخادم.")

        temp_dir = tempfile.mkdtemp(prefix="paragraph_pages_")

        profile_dir = os.path.join(temp_dir, "lo_profile")
        os.makedirs(profile_dir, exist_ok=True)

        command = [
            libreoffice,
            "--headless",
            f"-env:UserInstallation={Path(profile_dir).as_uri()}",
            "--convert-to",
            "pdf",
            "--outdir",
            temp_dir,
            file_path
        ]

        process = subprocess.run(
            command,
            capture_output=True,
            text=True,
            timeout=180
        )

        pdf_path = os.path.join(
            temp_dir,
            Path(file_path).stem + ".pdf"
        )

        if process.returncode != 0 or not os.path.isfile(pdf_path):
            raise RuntimeError(
                f"فشل تحويل المستند إلى PDF: {process.stderr}"
            )

        with pymupdf.open(pdf_path) as pdf:

            total_pages = len(pdf)

            page_texts = [
                normalize_text(page.get_text("text"))
                for page in pdf
            ]

            print("\n===== PDF PAGE DEBUG =====", flush=True)

            for i, page_text in enumerate(page_texts):
                print(
                    f"PDF PAGE {i + 1}: {page_text[:250]}",
                    flush=True
                )

            print("===== END PDF PAGE DEBUG =====\n", flush=True)

        page_numbers = {}
        last_page_index = 0

        for paragraph_index, paragraph_text in enumerate(paragraph_texts):

            normalized_paragraph = normalize_text(paragraph_text)

            if not normalized_paragraph:
                continue

            found_page = None

            # البحث عن الفقرة كاملة أولاً.
            for page_index in range(
                last_page_index,
                len(page_texts)
            ):
                if normalized_paragraph in page_texts[page_index]:
                    found_page = page_index
                    break

            # إذا كانت الفقرة طويلة وموزعة بين صفحتين،
            # نبحث عن بدايتها لتحديد صفحة بدايتها.
            if found_page is None and len(normalized_paragraph) >= 60:

                paragraph_prefix = normalized_paragraph[:60]

                for page_index in range(
                    last_page_index,
                    len(page_texts)
                ):
                    if paragraph_prefix in page_texts[page_index]:
                        found_page = page_index
                        break

            if found_page is not None:
                page_numbers[paragraph_index] = found_page + 1

                if paragraph_index == 124:
                    print(
                        "PAGE DEBUG:",
                        {
                            "paragraph_index": paragraph_index,
                            "paragraph_text": paragraph_text[:120],
                            "found_page": found_page + 1,
                            "total_pages": total_pages
                        },
                        flush=True
                    )

                last_page_index = found_page

        print(
            f"تم تحديد صفحات {len(page_numbers)} فقرة "
            f"من أصل {len(paragraph_texts)} باستخدام PDF.",
            flush=True
        )

        print(
            f"إجمالي صفحات PDF: {total_pages}",
            flush=True
        )

        return page_numbers, total_pages

    except Exception as exc:

        print(
            "تعذر تحديد صفحات الفقرات باستخدام PDF:",
            repr(exc),
            flush=True
        )

        return {}, None

    finally:

        if temp_dir and os.path.isdir(temp_dir):
            shutil.rmtree(temp_dir, ignore_errors=True)
        
def get_section_start_paragraphs(document):
    """
    تحديد أول فقرة في كل قسم تلقائيًا من فواصل الأقسام في XML.
    الفهارس تبدأ من الصفر ومتوافقة مع document.paragraphs.
    """
    from docx.oxml.ns import qn

    paragraph_count = len(document.paragraphs)
    section_count = len(document.sections)

    if paragraph_count == 0 or section_count == 0:
        return []

    section_starts = [0]
    paragraph_index = 0

    for element in document.element.body.iterchildren():

        if element.tag != qn("w:p"):
            continue

        paragraph_properties = element.find(qn("w:pPr"))

        section_properties = (
            paragraph_properties.find(qn("w:sectPr"))
            if paragraph_properties is not None
            else None
        )

        if section_properties is not None:
            next_section_start = paragraph_index + 1

            if (
                next_section_start < paragraph_count
                and next_section_start not in section_starts
            ):
                section_starts.append(next_section_start)

        paragraph_index += 1

    # احتياط للأقسام التي لا يتوفر لها نص مستقل.
    while len(section_starts) < section_count:
        section_starts.append(section_starts[-1])

    return section_starts[:section_count]



def perform_audit(file_path: str, filename: str, uid: str, profile: dict):
    document = load_docx(file_path)
    paragraph_count = get_paragraph_count(document)
    paragraph_texts = [paragraph.text for paragraph in document.paragraphs]

    # تحديد صفحات الفقرات وإجمالي الصفحات باستخدام PDF.
    pdf_page_numbers, pdf_total_pages = get_pdf_page_data(
        file_path,
        paragraph_texts
    )

    # الاحتفاظ بالطريقة القديمة كخطة احتياطية عند تعذر استخراج PDF.
    page_numbers = get_word_page_numbers(
        file_path,
        paragraph_texts
    )

    # استخدام عدد صفحات PDF، وعند تعذره نستخدم الطريقة السابقة.
    total_pages = (
        pdf_total_pages
        if pdf_total_pages is not None
        else get_actual_page_count(file_path)
    )

    rules = get_active_rules(db, "final_report")
    results = []

    # ========================================================
    # التحقق من عدد صفحات المشروع
    # ========================================================

    if total_pages is None:
        results.append({
            "type": "عدد صفحات المشروع",
            "check": "page_count",
            "checkType": "page_count",
            "status": "error",
            "message": "تعذر تحديد عدد صفحات المشروع بدقة.",
            "actualValue": None,
        })

    elif total_pages < 50 or total_pages > 100:
        results.append({
            "type": "عدد صفحات المشروع",
            "check": "page_count",
            "checkType": "page_count",
            "status": "review",
            "message": (
                f"عدد صفحات المشروع {total_pages} صفحة؛ "
                "يرجى مراجعته وفق الحد المذكور في الدليل (50–100 صفحة)."
            ),
            "actualValue": total_pages,
        })

    else:
        print(
            f"عدد صفحات المشروع ضمن الحد المطلوب: {total_pages}",
            flush=True
        )

    # ========================================================
    # فحوصات بنية المشروع والتنسيق
    # ========================================================

   
    results.extend(check_project_structure(document))

    checks = [
        run_font_size_checks(document, rules),
        run_font_name_checks(document, rules),
        run_line_spacing_checks(document, rules),
        run_page_margin_checks(document, rules),
        run_paper_size_checks(document, rules),
        run_font_color_checks(document, rules),
        run_page_numbering_checks(document, rules, file_path),
    ]

    for check_results in checks:
        results.extend(check_results)

    # ========================================================
    # تحديد بداية الأقسام تلقائيًا
    # ========================================================

    section_start_paragraphs = get_section_start_paragraphs(document)

    # ========================================================
    # ربط نتائج التدقيق بأرقام الصفحات
    # ========================================================

    

    # ========================================================
    # ربط نتائج التدقيق بأرقام الصفحات
    # ========================================================

    for result in results:
        paragraph_index = result.get("paragraph")

        if paragraph_index is not None:
            paragraph_index = int(paragraph_index)

            # هذه الفحوصات تحفظ رقم الفقرة ابتداءً من 1،
            # بينما فهرسة paragraph_texts تبدأ من 0.
            if result.get("check") in {
                "font_size",
                "font_name",
                "line_spacing"
            }:
                paragraph_index -= 1

            # استخدام رقم الصفحة المستخرج من PDF أولاً.
            # عند تعذر المطابقة نستخدم الرقم التقديري القديم.
            result["filePage"] = pdf_page_numbers.get(
                paragraph_index,
                page_numbers.get(paragraph_index)
            )

        elif result.get("check") == "margins":
            import re

            match = re.search(
                r"القسم\s+(\d+)",
                result.get("message", "")
            )

            if match:
                section_number = int(match.group(1))
                section_index = section_number - 1

                if 0 <= section_index < len(section_start_paragraphs):
                    start_index = section_start_paragraphs[section_index]

                    # استخدام PDF أولاً، ثم الطريقة القديمة كاحتياط.
                    result["filePage"] = pdf_page_numbers.get(
                        start_index,
                        page_numbers.get(start_index)
                    )


    # ========================================================

    # حساب الالتزام بمعايير التنسيق فقط
    # ========================================================

    compliance = calculate_compliance_percentage(
        rules,
        results
    )


    results = [
        item
        for item in results
        if not item.get("_complianceOnly")
    ]

    # ========================================================
    # تحليل المحتوى الأكاديمي واللغوي بواسطة Gemini
    # ========================================================

    content_analysis = None
    content_analysis_error = None

    try:
        content_analysis = analyze_content(paragraph_texts)

    except Exception as exc:
        content_analysis_error = str(exc)

        print(
            "خطأ تحليل المحتوى:",
            repr(exc),
            flush=True
        )

    # ========================================================
    # فحص مكونات المشروع بواسطة Gemini بشكل مستقل
    # ========================================================

    components_analysis = None
    components_analysis_error = None

    try:
        (
            components_analysis,
            components_analysis_error
        ) = analyze_components(paragraph_texts)

    except Exception as exc:
        components_analysis_error = str(exc)

        print(
            "خطأ فحص مكونات المشروع:",
            repr(exc),
            flush=True
        )

    # ========================================================
    # حفظ تقرير التدقيق في Firestore
    # ========================================================

    audit_ref = db.collection("audits").document()
    created_at = datetime.now(timezone.utc)

    audit_data = {
        "auditId": audit_ref.id,
        "uid": uid,
        "filename": filename,
        "documentType": "final_report",
        "paragraphCount": paragraph_count,
        "pageCount": total_pages,

        "results": results,
        "compliance": compliance,
        "issueCount": len(results),

        "contentAnalysis": content_analysis,
        "contentAnalysisError": content_analysis_error,

        "componentsAnalysis": components_analysis,
        "componentsAnalysisError": components_analysis_error,

        "status": "completed",
        "createdAt": created_at,
    }

    audit_ref.set(audit_data)

    # ========================================================
    # إنشاء إشعار داخل الموقع
    # ========================================================

    notification_ref = db.collection("notifications").document()

    notification_ref.set({
        "uid": uid,
        "userId": uid,
        "title": "اكتمل تدقيق ملفك",
        "message": (
            f"اكتمل تدقيق الملف {filename}، "
            "ويمكنك الآن الاطلاع على النتائج."
        ),
        "type": "audit",
        "isRead": False,
        "auditId": audit_ref.id,
        "createdAt": created_at,
    })

    # ========================================================
    # إرسال رسالة إلى البريد الإلكتروني للطالب
    # ========================================================

    student_email = profile.get("email")

    if student_email:
        email_sent = send_audit_email(
            student_email,
            filename,
            audit_ref.id
        )

        print(
            "حالة إرسال البريد:",
            email_sent,
            flush=True
        )

    else:
        print(
            "لم يتم العثور على بريد الطالب في Firebase.",
            flush=True
        )

    # ========================================================
    # إرجاع نتيجة عملية التدقيق
    # ========================================================

    return {
        "success": True,
        "auditId": audit_ref.id,
        "filename": filename,
        "paragraphCount": paragraph_count,
        "pageCount": total_pages,
        "issueCount": len(results),
        "compliance": compliance,
        "contentAnalysisError": content_analysis_error,
        "componentsAnalysisError": components_analysis_error,
    }




@app.get("/api/health")
def health():
    return {"success": True, "service": "graduation-audit-api"}
@app.get("/api/admin/students")
def get_admin_students(
    authorization: str | None = Header(default=None),
):
    verify_admin(authorization)

    students = []

    students_ref = db.collection("users").where(
        "role", "==", "student"
    ).stream()

    for student_doc in students_ref:
        student = student_doc.to_dict() or {}

        created_at = student.get("createdAt")

        students.append({
            "uid": student_doc.id,
            "fullname": student.get("fullname", ""),
            "email": student.get("email", ""),
            "active": student.get("active") is True,
            "createdAt": (
                created_at.isoformat()
                if hasattr(created_at, "isoformat")
                else None
            ),
        })

    students.sort(
        key=lambda item: item["fullname"].lower()
    )

    return {
        "success": True,
        "students": students,
        "total": len(students),
        "active": sum(1 for s in students if s["active"]),
        "inactive": sum(1 for s in students if not s["active"]),
    }
@app.patch("/api/admin/students/{student_uid}/status")
def update_student_status(
    student_uid: str,
    request: StudentStatusRequest,
    authorization: str | None = Header(default=None),
):
    admin_uid, _admin_profile = verify_admin(authorization)

    student_ref = db.collection("users").document(student_uid)
    student_snapshot = student_ref.get()

    if not student_snapshot.exists:
        raise HTTPException(
            status_code=404,
            detail="حساب الطالب غير موجود."
        )

    student = student_snapshot.to_dict() or {}

    if student.get("role") != "student":
        raise HTTPException(
            status_code=403,
            detail="يمكن تغيير حالة حسابات الطلاب فقط."
        )

    student_ref.update({
        "active": request.active,
        "updatedAt": firestore.SERVER_TIMESTAMP,
        "updatedBy": admin_uid,
    })

    return {
        "success": True,
        "uid": student_uid,
        "active": request.active,
        "message": (
            "تم تفعيل حساب الطالب بنجاح."
            if request.active
            else "تم تعطيل حساب الطالب بنجاح."
        ),
    }    

@app.post("/api/audits")
def create_audit(
    project_file: UploadFile = File(...),
    authorization: str | None = Header(default=None),
):
    uid, _profile = verify_student(authorization)
    filename = (project_file.filename or "").strip()
    if not filename.lower().endswith(".docx"):
        raise HTTPException(status_code=400, detail="يسمح برفع ملفات Word بصيغة DOCX فقط.")

    suffix = Path(filename).suffix.lower()
    temp_path = None
    try:
        content = project_file.file.read(MAX_FILE_SIZE + 1)
        if not content:
            raise HTTPException(status_code=400, detail="الملف فارغ.")
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(status_code=413, detail="حجم الملف يتجاوز 20 ميجابايت.")

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp:
            temp.write(content)
            temp_path = temp.name

        try:
            result = perform_audit(temp_path, Path(filename).name, uid, _profile)
        except HTTPException:
            raise
        except Exception as exc:
            traceback.print_exc()
            print("Audit failed:", repr(exc), flush=True)
            raise HTTPException(
                status_code=500,
                detail="تعذر تنفيذ التدقيق. راجعي رسائل خدمة التدقيق في Terminal.",
            )
        return result
    finally:
        if temp_path and os.path.exists(temp_path):
            try: os.remove(temp_path)
            except OSError: pass
        try: project_file.file.close()
        except Exception: pass
@app.post("/api/chatbot")
def chatbot_reply(
    request: ChatbotRequest,
    authorization: str | None = Header(default=None),
):
    verify_student(authorization)

    message = request.message.strip()

    if not message:
        raise HTTPException(status_code=400, detail="يرجى كتابة السؤال أولًا.")

    if len(message) > 1000:
        raise HTTPException(status_code=400, detail="السؤال طويل جدًا. يرجى اختصاره.")

    try:
        reply = get_chatbot_response(message)
        return {"success": True, "reply": reply}

    except Exception as exc:
        print("Chatbot error:", repr(exc), flush=True)
        raise HTTPException(
            status_code=500,
            detail="تعذر الحصول على إجابة حاليًا. يرجى المحاولة مرة أخرى."
        )
if __name__ == "__main__":
    from docx import Document

    test_file = r"C:\Users\الخليج للحاسبات\Desktop\موقع تدقيق.docx"

    doc = Document(test_file)
    paragraphs = [p.text for p in doc.paragraphs]

    pages = get_word_page_numbers(test_file, paragraphs)

    print("\n--- اختبار صفحات بداية الأقسام ---")

    for section_index, start_index in enumerate([0, 15, 42]):
        if section_index >= len(doc.sections):
            break

        print(
            f"القسم {section_index + 1}: "
            f"الفقرة {start_index}، "
            f"الصفحة التقديرية: {pages.get(start_index)}"
        )
