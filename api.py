"""خدمة التدقيق المحلية للموقع الثابت - دون Flask."""
import json
import os
import tempfile
import traceback
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

import firebase_admin
from fastapi import FastAPI, File, Header, HTTPException, UploadFile
from fastapi.middleware.cors import CORSMiddleware
from firebase_admin import auth as firebase_auth
from firebase_admin import credentials, firestore
from pydantic import BaseModel

from ai_content_checker import analyze_components, analyze_content
from audit_engine import (
    attach_page_numbers,
    extract_pdf_layout,
    get_active_rules,
    get_paragraph_count,
    load_docx,
    run_font_color_checks,
    run_font_name_checks,
    run_font_size_checks,
    run_line_spacing_checks,
    run_page_margin_checks,
    run_page_numbering_checks,
    run_paper_size_checks,
)
from chatbot_service import get_chatbot_response

MAX_FILE_SIZE = 20 * 1024 * 1024


class ChatbotRequest(BaseModel):
    message: str


class StudentStatusRequest(BaseModel):
    active: bool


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
        except Exception as exc:
            raise RuntimeError(f"فشل إعداد Firebase من متغير البيئة: {exc}") from exc

    credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")
    if credentials_path and os.path.isfile(credentials_path):
        credential = credentials.Certificate(credentials_path)
        firebase_admin.initialize_app(credential)
        return firestore.client()

    raise RuntimeError("لم يتم العثور على بيانات اعتماد Firebase.")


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


def send_audit_email(recipient, filename, audit_id):
    """إرسال إشعار التدقيق عبر Google Apps Script باستخدام HTTPS."""
    script_url = os.environ.get("GMAIL_SCRIPT_URL", "").strip()
    shared_secret = os.environ.get("GMAIL_SCRIPT_SECRET", "").strip()

    if not script_url or not shared_secret:
        print("لم يتم ضبط إعدادات خدمة البريد في Render.", flush=True)
        return False

    if (
        not script_url.startswith("https://script.google.com/macros/s/")
        or not script_url.endswith("/exec")
    ):
        print("رابط خدمة البريد غير صالح.", flush=True)
        return False

    payload = {
        "secret": shared_secret,
        "recipient": recipient,
        "filename": filename,
        "auditId": audit_id,
    }

    request = Request(
        script_url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json; charset=utf-8",
            "Accept": "application/json",
        },
        method="POST",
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


def _verify_user(
    authorization: str | None,
    expected_role: str,
    missing_profile_msg: str,
    inactive_msg: str,
    wrong_role_msg: str,
):
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status_code=401, detail="يجب تسجيل الدخول أولًا.")

    token = authorization.split(" ", 1)[1].strip()
    try:
        decoded = firebase_auth.verify_id_token(token)
    except Exception:
        raise HTTPException(
            status_code=401,
            detail="انتهت جلسة الدخول أو أن رمز الدخول غير صالح.",
        )

    uid = decoded.get("uid")
    if not uid:
        raise HTTPException(status_code=401, detail="تعذر تحديد حساب المستخدم.")

    profile_snapshot = db.collection("users").document(uid).get()
    if not profile_snapshot.exists:
        raise HTTPException(status_code=403, detail=missing_profile_msg)

    profile = profile_snapshot.to_dict() or {}
    if profile.get("active") is not True:
        raise HTTPException(status_code=403, detail=inactive_msg)
    if profile.get("role") != expected_role:
        raise HTTPException(status_code=403, detail=wrong_role_msg)

    return uid, profile


def verify_student(authorization: str | None):
    return _verify_user(
        authorization=authorization,
        expected_role="student",
        missing_profile_msg="ملف المستخدم غير موجود.",
        inactive_msg="الحساب غير نشط.",
        wrong_role_msg="خدمة التدقيق متاحة لحسابات الطلاب فقط.",
    )


def verify_admin(authorization: str | None):
    return _verify_user(
        authorization=authorization,
        expected_role="admin",
        missing_profile_msg="ملف المسؤول غير موجود.",
        inactive_msg="حساب المسؤول غير نشط.",
        wrong_role_msg="هذه الخدمة مخصصة للمسؤول فقط.",
    )


def calculate_compliance_percentage(rules, results):
    supported_checks = {
        "font_size",
        "font_name",
        "line_spacing",
        "margins",
        "paper_size",
        "font_color",
        "page_numbering",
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


def perform_audit(file_path: str, filename: str, uid: str, profile: dict):
    document = load_docx(file_path)
    paragraph_count = get_paragraph_count(document)

    # تمرير جميع الفقرات دون تصفية الفارغة للحفاظ على تطابق الفهارس مع خريطة الصفحات
    paragraph_texts = [paragraph.text for paragraph in document.paragraphs]

    # ========================================================
    # استخراج عدد الصفحات وخريطة ربط الفقرات بالصفحات (مرة واحدة)
    # ========================================================
    total_pages = None
    paragraph_page_map = {}

    try:
        layout = extract_pdf_layout(document, file_path)
        total_pages = layout.get("total_pages")
        paragraph_page_map = layout.get("paragraph_page_map") or {}
        print(
            f"تم استخراج تخطيط المستند بنجاح: {total_pages} صفحة "
            f"({len(paragraph_page_map)} فقرة مربوطة).",
            flush=True,
        )
    except Exception as exc:
        print(
            "تعذر استخراج صفحات PDF عبر LibreOffice:",
            repr(exc),
            flush=True,
        )

    rules = get_active_rules(db, "final_report")
    results = []

    # ========================================================
    # فحوصات بنية المشروع والتنسيق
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

    # إرفاق رقم الصفحة الفعلي بكل نتيجة تدقيق
    results = attach_page_numbers(results, paragraph_page_map)

    # ========================================================
    # حساب الالتزام بمعايير التنسيق
    # ========================================================
    compliance = calculate_compliance_percentage(rules, results)

    results = [item for item in results if not item.get("_complianceOnly")]

    # ========================================================
    # تحليل المحتوى الأكاديمي واللغوي بواسطة Gemini
    # ========================================================
    content_analysis = None
    content_analysis_error = None

    try:
        content_analysis = analyze_content(paragraph_texts, paragraph_page_map)
    except Exception as exc:
        content_analysis_error = str(exc)
        print("خطأ تحليل المحتوى:", repr(exc), flush=True)

    # ========================================================
    # فحص مكونات المشروع بواسطة Gemini
    # ========================================================
    components_analysis = None
    components_analysis_error = None

    try:
        components_analysis, components_analysis_error = analyze_components(
            paragraph_texts, paragraph_page_map
        )
    except Exception as exc:
        components_analysis_error = str(exc)
        print("خطأ فحص مكونات المشروع:", repr(exc), flush=True)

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
    notification_ref.set(
        {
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
        }
    )

    # ========================================================
    # إرسال رسالة إلى البريد الإلكتروني للطالب
    # ========================================================
    student_email = profile.get("email")
    if student_email:
        email_sent = send_audit_email(student_email, filename, audit_ref.id)
        print("حالة إرسال البريد:", email_sent, flush=True)
    else:
        print("لم يتم العثور على بريد الطالب في Firebase.", flush=True)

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
def get_admin_students(authorization: str | None = Header(default=None)):
    verify_admin(authorization)

    students = []
    students_ref = (
        db.collection("users").where("role", "==", "student").stream()
    )

    for student_doc in students_ref:
        student = student_doc.to_dict() or {}
        created_at = student.get("createdAt")

        students.append(
            {
                "uid": student_doc.id,
                "fullname": student.get("fullname", ""),
                "email": student.get("email", ""),
                "active": student.get("active") is True,
                "createdAt": (
                    created_at.isoformat()
                    if hasattr(created_at, "isoformat")
                    else None
                ),
            }
        )

    students.sort(key=lambda item: item["fullname"].lower())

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
        raise HTTPException(status_code=404, detail="حساب الطالب غير موجود.")

    student = student_snapshot.to_dict() or {}
    if student.get("role") != "student":
        raise HTTPException(
            status_code=403,
            detail="يمكن تغيير حالة حسابات الطلاب فقط.",
        )

    student_ref.update(
        {
            "active": request.active,
            "updatedAt": firestore.SERVER_TIMESTAMP,
            "updatedBy": admin_uid,
        }
    )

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
    uid, profile = verify_student(authorization)
    filename = (project_file.filename or "").strip()

    if not filename.lower().endswith(".docx"):
        raise HTTPException(
            status_code=400,
            detail="يسمح برفع ملفات Word بصيغة DOCX فقط.",
        )

    suffix = Path(filename).suffix.lower()
    temp_path = None
    try:
        content = project_file.file.read(MAX_FILE_SIZE + 1)
        if not content:
            raise HTTPException(status_code=400, detail="الملف فارغ.")
        if len(content) > MAX_FILE_SIZE:
            raise HTTPException(
                status_code=413,
                detail="حجم الملف يتجاوز 20 ميجابايت.",
            )

        with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as temp:
            temp.write(content)
            temp_path = temp.name

        try:
            return perform_audit(temp_path, Path(filename).name, uid, profile)
        except HTTPException:
            raise
        except Exception as exc:
            traceback.print_exc()
            print("Audit failed:", repr(exc), flush=True)
            raise HTTPException(
                status_code=500,
                detail="تعذر تدقيق الملف , حاول مرة أخرى.",
            )
    finally:
        if temp_path and os.path.exists(temp_path):
            try:
                os.remove(temp_path)
            except OSError:
                pass
        try:
            project_file.file.close()
        except Exception:
            pass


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
        raise HTTPException(
            status_code=400,
            detail="السؤال طويل جدًا. يرجى اختصاره.",
        )

    try:
        reply = get_chatbot_response(message)
        return {"success": True, "reply": reply}
    except Exception as exc:
        print("Chatbot error:", repr(exc), flush=True)
        raise HTTPException(
            status_code=500,
            detail="تعذر الحصول على إجابة حاليًا. يرجى المحاولة مرة أخرى.",
        )
