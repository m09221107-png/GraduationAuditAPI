"""خدمة التدقيق المحلية للموقع الثابت - دون Flask."""
import os
import json
import secrets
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

from ai_content_checker import analyze_content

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
    allow_methods=["GET", "POST", "PATCH", "DELETE", "OPTIONS"],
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
    
def save_audit_results_in_chunks(audit_ref, audit_data, results):
    """
    حفظ جميع نتائج التدقيق في أجزاء منفصلة داخل Firestore،
    لتجنب تجاوز حد حجم المستند الواحد.
    لا يتم حذف أو اختصار أي نتيجة.
    """

    MAX_CHUNK_SIZE = 700 * 1024  # 700 KB بهامش أمان

    chunks = []
    current_chunk = []

    for result in results:
        candidate = current_chunk + [result]

        candidate_size = len(
            json.dumps(
                candidate,
                ensure_ascii=False,
                separators=(",", ":"),
                default=str
            ).encode("utf-8")
        )

        if candidate_size > MAX_CHUNK_SIZE:

            if not current_chunk:
                raise RuntimeError(
                    "إحدى نتائج التدقيق أكبر من الحجم المسموح لحفظها."
                )

            chunks.append(current_chunk)
            current_chunk = [result]

            single_result_size = len(
                json.dumps(
                    current_chunk,
                    ensure_ascii=False,
                    separators=(",", ":"),
                    default=str
                ).encode("utf-8")
            )

            if single_result_size > MAX_CHUNK_SIZE:
                raise RuntimeError(
                    "إحدى نتائج التدقيق أكبر من الحجم المسموح لحفظها."
                )

        else:
            current_chunk = candidate

    if current_chunk:
        chunks.append(current_chunk)

    chunk_refs = []

    try:
        # حفظ أجزاء النتائج أولًا.
        for index, chunk in enumerate(chunks):

            chunk_ref = (
                audit_ref
                .collection("resultChunks")
                .document(f"{index:06d}")
            )

            chunk_refs.append(chunk_ref)

            chunk_ref.set({
                "auditId": audit_ref.id,
                "chunkIndex": index,
                "resultCount": len(chunk),
                "results": chunk,
            })

        # حفظ بيانات التقرير بعد نجاح حفظ جميع الأجزاء.
        audit_data["resultsStorage"] = "chunks"
        audit_data["resultsChunkCount"] = len(chunks)

        audit_ref.set(audit_data)

        print(
            f"تم حفظ {len(results)} نتيجة تدقيق "
            f"في {len(chunks)} جزء بنجاح.",
            flush=True
        )

    except Exception:
        # تنظيف الأجزاء التي حُفظت إذا فشلت العملية.
        for chunk_ref in chunk_refs:
            try:
                chunk_ref.delete()
            except Exception as cleanup_error:
                print(
                    "تعذر تنظيف جزء نتائج:",
                    repr(cleanup_error),
                    flush=True
                )

        raise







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
    تحويل DOCX إلى PDF وتحديد صفحة بداية كل فقرة.
    تحسين مطابقة الفقرات باستخدام مقاطع متعددة وفواصل بين الصفحات.
    """

    import re
    import os
    import shutil
    import tempfile
    import subprocess
    import unicodedata
    from pathlib import Path

    temp_dir = None
    PAGE_SEPARATOR = "\uFFFF"

    def normalize_text(text):
        if not text:
            return ""

        text = unicodedata.normalize("NFKC", text)
        text = re.sub(r"[\u064B-\u065F\u0670ـ]", "", text)
        text = re.sub(r"[أإآٱ]", "ا", text)
        text = text.replace("ى", "ي")

        text = re.sub(
            r"[\u200e\u200f\u202a-\u202e\u2066-\u2069]",
            "",
            text
        )

        return re.sub(r"[^\w]", "", text, flags=re.UNICODE)

    def find_all(text, anchor):
        positions = []
        start = 0

        while True:
            position = text.find(anchor, start)

            if position == -1:
                break

            positions.append(position)
            start = position + 1

        return positions
        
    
    def find_mixed_language_paragraph(
        paragraph_text,
        full_text,
        character_pages
    ):
        """
        مطابقة احتياطية عامة تعتمد على مقاطع من الفقرة نفسها،
        وليس على عبارات ثابتة خاصة بفقرة معينة.
        """

        normalized = normalize_text(paragraph_text)

        if len(normalized) < 30:
            return None

        positions = [
            0,
            int(len(normalized) * 0.35),
            int(len(normalized) * 0.70)
        ]

        candidates = []

        for anchor_index, position in enumerate(positions):

            for anchor_length in [32, 24, 16]:

                anchor = normalized[
                    position:position + anchor_length
                ]

                if len(anchor) < 15:
                    continue

                matches = find_all(full_text, anchor)

                if matches:
                    for match in matches:

                        estimated_start = match - position

                        if estimated_start >= 0:
                            candidates.append({
                                "start": estimated_start,
                                "anchor": anchor_index
                            })

                    break

        if not candidates:
            return None

        candidates.sort(key=lambda x: x["start"])

        clusters = []

        for candidate in candidates:

            selected = None

            for cluster in clusters:
                if abs(
                    candidate["start"] - cluster["center"]
                ) <= 100:
                    selected = cluster
                    break

            if selected is None:
                clusters.append({
                    "items": [candidate],
                    "center": candidate["start"]
                })
            else:
                selected["items"].append(candidate)

                selected["center"] = sum(
                    item["start"]
                    for item in selected["items"]
                ) // len(selected["items"])

        clusters.sort(
            key=lambda cluster: len(set(
                item["anchor"]
                for item in cluster["items"]
            )),
            reverse=True
        )

        best = clusters[0]

        distinct = set(
            item["anchor"]
            for item in best["items"]
        )

        if len(distinct) < 2:
            return None

        starts = sorted(
            item["start"]
            for item in best["items"]
        )

        estimated_start = starts[len(starts) // 2]

        return get_page_at_position(
            estimated_start,
            character_pages
        )


        
    
    def get_page_at_position(position, character_pages):
        """
        العثور على أقرب حرف حقيقي إذا وقع الموضع
        التقديري عند الفاصل بين صفحتين.
        """

        if not character_pages:
            return None

        position = max(0, min(position, len(character_pages) - 1))

        if character_pages[position] > 0:
            return character_pages[position]

        for distance in range(1, 51):

            right = position + distance
            left = position - distance

            if (
                right < len(character_pages)
                and character_pages[right] > 0
            ):
                return character_pages[right]

            if left >= 0 and character_pages[left] > 0:
                return character_pages[left]

        return None

    try:
        libreoffice = (
            shutil.which("libreoffice")
            or shutil.which("soffice")
        )

        if not libreoffice:
            raise RuntimeError("LibreOffice غير متوفر على الخادم.")

        temp_dir = tempfile.mkdtemp(
            prefix="paragraph_pages_"
        )

        profile_dir = os.path.join(temp_dir, "lo_profile")
        os.makedirs(profile_dir, exist_ok=True)

        pdf_path = os.path.join(
            temp_dir,
            Path(file_path).stem + ".pdf"
        )

        command = [
            libreoffice,
            "--headless",
            "--norestore",
            "--nodefault",
            "--nolockcheck",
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
            timeout=180,
            check=False
        )

        if process.returncode != 0:
            raise RuntimeError(
                f"فشل تحويل Word إلى PDF: {process.stderr}"
            )

        if (
            not os.path.isfile(pdf_path)
            or os.path.getsize(pdf_path) == 0
        ):
            raise RuntimeError(
                "لم يتم إنشاء ملف PDF صالح: " + process.stderr
            )

        # ====================================================
        # استخراج نص الصفحات مع الاحتفاظ برقم صفحة كل حرف
        # ====================================================

        with pymupdf.open(pdf_path) as pdf:

            total_pages = len(pdf)

            combined_text = []
            character_pages = []

            for page_index, page in enumerate(pdf):

                page_number = page_index + 1

                page_text = normalize_text(
                    page.get_text("text")
                )

                combined_text.append(page_text)

                character_pages.extend(
                    [page_number] * len(page_text)
                )

                # فاصل يمنع مطابقة نص يمتد بشكل وهمي
                # من نهاية صفحة إلى بداية الصفحة التالية.
                if page_index < total_pages - 1:
                    combined_text.append(PAGE_SEPARATOR)
                    character_pages.append(0)

        full_text = "".join(combined_text)

        page_numbers = {}

        # ====================================================
        # تحديد مواقع الفقرات
        # ====================================================

        for paragraph_index, paragraph_text in enumerate(
            paragraph_texts
        ):

            normalized = normalize_text(paragraph_text)

            if len(normalized) < 15:
                continue

            # خمسة مقاطع موزعة على الفقرة.
            positions = [
                0,
                int(len(normalized) * 0.20),
                int(len(normalized) * 0.40),
                int(len(normalized) * 0.60),
                int(len(normalized) * 0.80)
            ]

            candidates = []

            # =================================================
            # البحث عن مقاطع الفقرة بأطوال متعددة
            # =================================================

            for anchor_index, position in enumerate(positions):

                remaining = len(normalized) - position

                anchor = None
                matches = []

                # نبدأ بالمقطع الأطول، ونقلل طوله عند الحاجة.
                for anchor_length in [36, 28, 20, 16]:

                    actual_length = min(
                        anchor_length,
                        remaining
                    )

                    if actual_length < 15:
                        continue

                    test_anchor = normalized[
                        position:position + actual_length
                    ]

                    test_matches = find_all(
                        full_text,
                        test_anchor
                    )

                    if test_matches:
                        anchor = test_anchor
                        matches = test_matches
                        break

                if not anchor or not matches:
                    continue

                for match_position in matches:

                    estimated_start = match_position - position

                    if estimated_start < 0:
                        continue

                    candidates.append({
                        "start": estimated_start,
                        "anchor": anchor_index
                    })

            if not candidates:

                fallback_page = find_mixed_language_paragraph(
                   paragraph_text,
                   full_text,
                   character_pages
                )

                if fallback_page is not None:
                   page_numbers[paragraph_index] = fallback_page

                continue

            # =================================================
            # إذا كانت بداية الفقرة فريدة نعتمدها
            # =================================================

            first_anchor = normalized[:min(36, len(normalized))]

            first_matches = find_all(
                full_text,
                first_anchor
            )

            if len(first_matches) == 1:

                start_position = first_matches[0]

            else:

                # =================================================
                # تجميع المرشحات المتقاربة
                # =================================================

                candidates.sort(
                    key=lambda item: item["start"]
                )

                clusters = []

                for candidate in candidates:

                    selected_cluster = None

                    for cluster in clusters:

                        if abs(
                            candidate["start"] - cluster["center"]
                        ) <= 100:

                            selected_cluster = cluster
                            break

                    if selected_cluster is None:

                        clusters.append({
                            "items": [candidate],
                            "center": candidate["start"]
                        })

                    else:

                        selected_cluster["items"].append(candidate)

                        selected_cluster["center"] = sum(
                            item["start"]
                            for item in selected_cluster["items"]
                        ) // len(selected_cluster["items"])

                # =================================================
                # اختيار أفضل مجموعة بناءً على تنوع المقاطع
                # =================================================

                for cluster in clusters:

                    starts = [
                        item["start"]
                        for item in cluster["items"]
                    ]

                    cluster["distinct"] = len(set(
                        item["anchor"]
                        for item in cluster["items"]
                    ))

                    cluster["spread"] = (
                        max(starts) - min(starts)
                        if starts else float("inf")
                    )

                clusters.sort(
                    key=lambda cluster: (
                        cluster["distinct"],
                        len(cluster["items"]),
                        -cluster["spread"]
                    ),
                    reverse=True
                )

                best_cluster = clusters[0]

                # لا نعتمد مطابقة مبنية على مقطع واحد فقط.
                
                if best_cluster["distinct"] < 2:

                    fallback_page = find_mixed_language_paragraph(
                        paragraph_text,
                        full_text,
                        character_pages
                    )

                    if (
                        isinstance(fallback_page, int)
                        and 1 <= fallback_page <= total_pages
                    ):
                        page_numbers[paragraph_index] = fallback_page

                    continue


                starts = sorted(
                    item["start"]
                    for item in best_cluster["items"]
                )

                start_position = starts[len(starts) // 2]

            # =================================================
            # تحويل موضع الفقرة إلى رقم الصفحة
            # =================================================

            page_number = get_page_at_position(
                start_position,
                character_pages
            )

            if (
                isinstance(page_number, int)
                and 1 <= page_number <= total_pages
            ):
                page_numbers[paragraph_index] = page_number

        print(
            f"تم تحديد صفحات {len(page_numbers)} فقرة "
            f"من أصل {len(paragraph_texts)}.",
            flush=True
        )

        print(
            f"إجمالي صفحات PDF: {total_pages}",
            flush=True
        )

        # عرض نتائج الفقرات التي نريد اختبارها.
        for paragraph_index in [14, 222, 283]:
            print(
                f"PAGE MATCH DEBUG | "
                f"PARAGRAPH: {paragraph_index + 1} | "
                f"PAGE: {page_numbers.get(paragraph_index)}",
                flush=True
            )

        return page_numbers, total_pages

    except subprocess.TimeoutExpired:

        print(
            "انتهت مهلة تحويل Word إلى PDF.",
            flush=True
        )

        return {}, None

    except Exception as exc:

        print(
            "تعذر تحديد صفحات الفقرات:",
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

    paragraph_texts = [
        paragraph.text
        for paragraph in document.paragraphs
    ]

   
    # ========================================================
    # استخراج عدد الصفحات وخريطة ربط الفقرات بالصفحات
    # ========================================================

    total_pages = None
    paragraph_page_map = {}

    try:
        paragraph_page_numbers, total_pages = get_pdf_page_data(
            file_path,
            paragraph_texts
        )

        # لا نضع صفحة افتراضية للفقرات التي لم يتم تحديدها.
        # نضيف فقط الفقرات التي تم العثور على صفحاتها فعليًا.
        for idx, page_number in paragraph_page_numbers.items():

            if (
               isinstance(total_pages, int)
               and isinstance(page_number, int)
               and 1 <= page_number <= total_pages
            ):
               paragraph_page_map[idx + 1] = page_number

        print(
            f"تم ربط {len(paragraph_page_map)} فقرة بصفحات PDF "
            f"من أصل {len(paragraph_texts)} فقرة.",
            flush=True
        )

    except Exception as exc:
        print(
            "تعذر استخراج خريطة الصفحات:",
            repr(exc),
            flush=True
        )


    # ========================================================
    # تحميل قواعد التدقيق
    # ========================================================

    rules = get_active_rules(db, "final_report")

    results = []

    # ========================================================
    # فحوصات التنسيق
    # ========================================================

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
    # ربط نتائج التدقيق بأرقام الصفحات
    # ========================================================

    for item in results:
        item.pop("page", None)
        
        p_num = item.get("paragraph")

        if not isinstance(p_num, int):
            continue
            

            # الهوامش تستخدم فهرسة تبدأ من صفر.
            # بقية المعايير تستخدم ترقيمًا يبدأ من 1.
        if item.get("check") == "margins":
            paragraph_number = p_num + 1
        else: 
            paragraph_number = p_num

        if not 1 <= paragraph_number <= paragraph_count:
            continue
        page_num = paragraph_page_map.get(paragraph_number) 
        if (
            isinstance(page_num, int)
            and isinstance(total_pages, int)
            and 1 <= page_num <= total_pages
        ):

            item["page"] = page_num

    # ========================================================
    print("========== PAGE DEBUG ==========", flush=True)

    print("TOTAL PDF PAGES:", total_pages, flush=True)

    for item in results:
        if item.get("check") in (
            "font_size",
            "line_spacing",
            "font_color"
        ):
            print(
                 "CHECK:", item.get("check"),
                 "| PARAGRAPH:", item.get("paragraph"),
                 "| PAGE:", item.get("page"),
                 flush=True
            )

    print("================================", flush=True)
    # حساب نسبة الالتزام بمعايير التنسيق
    # ========================================================

    compliance = calculate_compliance_percentage(
        rules,
        results
    )

    # إزالة النتائج المستخدمة لحساب الالتزام فقط.
    results = [
        item
        for item in results
        if not item.get("_complianceOnly")
    ]

    # ========================================================
    # تحديد الصفحات التي تحتاج إلى مراجعة
    # ========================================================

    pages_needing_review = sorted({
        item.get("page")
        for item in results
        if (
            isinstance(item.get("page"), int)
            and item.get("status") in (
                "warning",
                "review",
                "error"
            )
        )
    })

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
    # حفظ تقرير التدقيق في Firestore
    # ========================================================


    # ========================================================

    audit_ref = db.collection("audits").document()

    created_at = datetime.now(timezone.utc)

    audit_data = {
        "auditId": audit_ref.id,
        "uid": uid,
        "filename": filename,
        "documentType": "final_report",
        "paragraphCount": paragraph_count,

        "compliance": compliance,
        "issueCount": len(results),

        "contentAnalysis": content_analysis,
        "contentAnalysisError": content_analysis_error,

        "pagesNeedingReview": pages_needing_review,

        "status": "completed",
        "createdAt": created_at,
    }

    save_audit_results_in_chunks(
        audit_ref,
        audit_data,
        results
    )

    # يجب أن يبدأ كود إنشاء الإشعار هنا بنفس مستوى السطر السابق


    # ========================================================
    # إنشاء إشعار داخل الموقع
    # ========================================================

    notification_ref = db.collection("notifications").document()

    notification_ref.set({
        "uid": uid,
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
        "issueCount": len(results),
        "compliance": compliance,
        "contentAnalysisError": content_analysis_error,
        "pagesNeedingReview": pages_needing_review,
    }

@app.get("/api/diagnostics-runtime")
def diagnostics_runtime():
    import platform
    import docx

    # إصدار LibreOffice
    libreoffice_path = (
        shutil.which("libreoffice")
        or shutil.which("soffice")
    )

    libreoffice_version = "غير متوفر"

    if libreoffice_path:
        try:
            result = subprocess.run(
                [libreoffice_path, "--version"],
                capture_output=True,
                text=True,
                timeout=15
            )
            libreoffice_version = (
                result.stdout.strip()
                or result.stderr.strip()
                or "تعذر قراءة الإصدار"
            )
        except Exception as exc:
            libreoffice_version = str(exc)

    # الخطوط العربية المثبتة
    try:
        result = subprocess.run(
            ["fc-list", ":lang=ar", "family"],
            capture_output=True,
            text=True,
            timeout=15
        )

        arabic_fonts = sorted(set(
            line.strip()
            for line in result.stdout.splitlines()
            if line.strip()
        ))
    except Exception as exc:
        arabic_fonts = [str(exc)]

    return {
        "python_version": platform.python_version(),
        "libreoffice_version": libreoffice_version,
        "pymupdf_version": pymupdf.VersionBind,
        "python_docx_version": docx.__version__,
        "arabic_fonts": arabic_fonts
    }






@app.get("/api/health")
def health():
    return {"success": True, "service": "graduation-audit-api"}

@app.post("/api/admin/setup-paper-sizes")
def setup_paper_sizes(
    setup_secret: str | None = Header(default=None, alias="X-Setup-Secret")
):
    expected_secret = os.environ.get("PAPER_SETUP_SECRET", "")

    if not expected_secret:
        raise HTTPException(
            status_code=503,
            detail="إعداد كلمة السر غير متوفر."
        )

    if not setup_secret or not secrets.compare_digest(
        setup_secret, expected_secret
    ):
        raise HTTPException(
            status_code=403,
            detail="غير مصرح بتنفيذ العملية."
        )

    paper_sizes = [
        {"name": "A4", "width": 210, "height": 297},
        {"name": "A3", "width": 297, "height": 420},
        {"name": "A5", "width": 148, "height": 210},
        {"name": "Letter", "width": 215.9, "height": 279.4},
        {"name": "Legal", "width": 215.9, "height": 355.6},
        {"name": "Tabloid", "width": 279.4, "height": 431.8},
        {"name": "Statement", "width": 139.7, "height": 215.9},
        {"name": "Executive", "width": 184.2, "height": 266.7},
        {"name": "B4 (JIS)", "width": 257, "height": 364},
        {"name": "B5 (JIS)", "width": 182, "height": 257},
    ]

    query = (
        db.collection("rules")
        .where("checkType", "==", "paper_size")
        .where("documentType", "==", "final_report")
        .limit(2)
    )

    documents = list(query.stream())

    if len(documents) == 0:
        raise HTTPException(
            status_code=404,
            detail="لم يتم العثور على معيار paper_size."
        )

    if len(documents) > 1:
        raise HTTPException(
            status_code=409,
            detail="يوجد أكثر من مستند مطابق؛ لم يتم تعديل أي مستند."
        )

    documents[0].reference.update({
        "options": paper_sizes,
        "expectedValue": {
            "name": "A4",
            "width": 210,
            "height": 297,
            "unit": "mm"
        }
    })

    return {
        "success": True,
        "message": "تم تحديث أحجام الورق بنجاح.",
        "count": len(paper_sizes),
        "documentId": documents[0].id
    }
    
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
  
@app.delete("/api/admin/students/{student_uid}")
def delete_student(
    student_uid: str,
    authorization: str | None = Header(default=None),
):
    admin_uid, _admin_profile = verify_admin(authorization)

    # منع المسؤول من حذف حسابه الشخصي.
    if student_uid == admin_uid:
        raise HTTPException(
            status_code=400,
            detail="لا يمكن حذف حساب المسؤول الحالي."
        )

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
            detail="يمكن حذف حسابات الطلاب فقط."
        )

    try:
        # حذف حساب الطالب من Firebase Authentication.
        firebase_auth.delete_user(student_uid)

        # حذف ملف الطالب من مجموعة users في Firestore.
        student_ref.delete()

        return {
            "success": True,
            "uid": student_uid,
            "message": "تم حذف حساب الطالب بنجاح."
        }

    except firebase_auth.UserNotFoundError:
        # الحساب غير موجود في Authentication؛ نحذف ملفه اليتيم.
        student_ref.delete()

        return {
            "success": True,
            "uid": student_uid,
            "message": "تم حذف سجل الطالب غير المرتبط بحساب دخول."
        }

    except Exception as exc:
        print(
            "خطأ حذف حساب الطالب:",
            repr(exc),
            flush=True
        )

        raise HTTPException(
            status_code=500,
            detail="تعذر حذف حساب الطالب. يرجى المحاولة مرة أخرى."
        )
  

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
                detail=" تعذر التدقيق , حاول مرة اخرى.",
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

