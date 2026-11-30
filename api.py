"""خدمة التدقيق المحلية للموقع الثابت - دون Flask."""
import os
import json
import tempfile
import shutil
import subprocess
import pymupdf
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
from ai_content_checker import analyze_content

class ChatbotRequest(BaseModel):
    message: str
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
    allow_methods=["GET", "POST", "OPTIONS"],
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
    """استخراج أرقام الصفحات من PDF الناتج عن تحويل DOCX بواسطة LibreOffice."""

    soffice = shutil.which("soffice")

    if not soffice:
        print("LibreOffice غير متوفر على الخادم.", flush=True)
        return {}

    def normalize(value):
        return " ".join(
            str(value)
            .replace("\r", " ")
            .replace("\x07", " ")
            .replace("\xa0", " ")
            .replace("\u00ad", "")
            .replace("\u200b", "")
            .split()
        ).casefold()

    page_numbers = {}

    try:
        source_path = Path(file_path).resolve()

        with tempfile.TemporaryDirectory(
            prefix="graduation_audit_pages_"
        ) as temporary_directory:

            work_dir = Path(temporary_directory)
            profile_dir = work_dir / "lo_profile"
            output_dir = work_dir / "output"
            output_dir.mkdir()

            command = [
                soffice,
                f"-env:UserInstallation={profile_dir.as_uri()}",
                "--headless",
                "--convert-to",
                "pdf:writer_pdf_Export",
                "--outdir",
                str(output_dir),
                str(source_path)
            ]

            conversion = subprocess.run(
                command,
                capture_output=True,
                text=True,
                timeout=120,
                check=False
            )

            pdf_path = output_dir / f"{source_path.stem}.pdf"

            if conversion.returncode != 0 or not pdf_path.exists():
                print(
                    "فشل تحويل ملف Word إلى PDF:",
                    conversion.stderr[:1000],
                    flush=True
                )
                return {}

            with pymupdf.open(str(pdf_path)) as pdf:

                page_texts = [
                    normalize(page.get_text("text"))
                    for page in pdf
                ]

                if not page_texts:
                    print("ملف PDF لا يحتوي على صفحات.", flush=True)
                    return {}

                print(
                    f"عدد صفحات PDF الناتج: {len(page_texts)}",
                    flush=True
                )

                for paragraph_index, paragraph_text in enumerate(
                    paragraph_texts, start=1
                ):
                    target = normalize(paragraph_text)

                    if len(target) < 3:
                        continue

                    matched_page = None

                    # البحث عن الفقرة كاملة أولاً.
                    for page_index, page_text in enumerate(page_texts):
                        if target in page_text:
                            matched_page = page_index + 1
                            break

                    # إذا امتدت الفقرة بين صفحتين، نبحث عن بدايتها.
                    if matched_page is None:
                        for prefix_length in (100, 80, 60, 40):
                            if len(target) < prefix_length:
                                continue

                            prefix = target[:prefix_length]

                            matches = [
                                page_index + 1
                                for page_index, page_text
                                in enumerate(page_texts)
                                if prefix in page_text
                            ]

                            # لا نعتمد المطابقة الجزئية إذا كانت ملتبسة.
                            if len(matches) == 1:
                                matched_page = matches[0]
                                break

                    if matched_page is not None:
                        page_numbers[paragraph_index] = matched_page

                print(
                    f"تم تحديد صفحات {len(page_numbers)} فقرة من "
                    f"أصل {len(paragraph_texts)} فقرة.",
                    flush=True
                )

        return page_numbers

    except subprocess.TimeoutExpired:
        print("انتهت مهلة تحويل ملف Word إلى PDF.", flush=True)
        return {}

    except Exception as exc:
        print(
            "تعذر استخراج أرقام الصفحات:",
            repr(exc),
            flush=True
        )
        return {}




def perform_audit(file_path: str, filename: str, uid: str, profile: dict):
    document = load_docx(file_path)
    paragraph_count = get_paragraph_count(document)
    paragraph_texts = [paragraph.text for paragraph in document.paragraphs]

    page_numbers = get_word_page_numbers(file_path, paragraph_texts)
    rules = get_active_rules(db, "final_report")
    results = []

    if page_numbers:
        total_pages = max(page_numbers.values())
        if total_pages < 50 or total_pages > 100:
            results.append({
                "type": "عدد صفحات المشروع",
                "check": "page_count",
                "checkType": "page_count",
                "status": "review",
                "message": (
                    f"عدد صفحات المشروع {total_pages} صفحة؛ يرجى مراجعته وفق الحد المذكور في الدليل (50–100 صفحة)."
                ),
                "actualValue": total_pages,
            })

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

    for result in results:
        paragraph_index = result.get("paragraph")
        if paragraph_index is not None:
            result["filePage"] = page_numbers.get(int(paragraph_index))

    compliance = calculate_compliance_percentage(rules, results)
    results = [item for item in results if not item.get("_complianceOnly")]

    content_analysis = None
    content_analysis_error = None

    try:
        content_analysis = analyze_content(paragraph_texts)
    except Exception as exc:
        content_analysis_error = str(exc)

    audit_ref = db.collection("audits").document()
    created_at = datetime.now(timezone.utc)

    audit_data = {
        "auditId": audit_ref.id,
        "uid": uid,
        "filename": filename,
        "documentType": "final_report",
        "paragraphCount": paragraph_count,
        "results": results,
        "compliance": compliance,
        "issueCount": len(results),
        "contentAnalysis": content_analysis,
        "contentAnalysisError": content_analysis_error,
        "status": "completed",
        "createdAt": created_at,
    }

    audit_ref.set(audit_data)

    # إنشاء إشعار داخل الموقع
    notification_ref = db.collection("notifications").document()
    notification_ref.set({
        "uid": uid,
        "userId": uid,
        "title": "اكتمل تدقيق ملفك",
        "message": f"اكتمل تدقيق الملف {filename}، ويمكنك الآن الاطلاع على النتائج.",
        "type": "audit",
        "isRead": False,
        "auditId": audit_ref.id,
        "createdAt": created_at,
    })

    # إرسال رسالة إلى البريد الإلكتروني للطالب
    student_email = profile.get("email")

    if student_email:
        email_sent = send_audit_email(
            student_email,
            filename,
            audit_ref.id
        )
        print("حالة إرسال البريد:", email_sent, flush=True)
    else:
        print("لم يتم العثور على بريد الطالب في Firebase.", flush=True)

    return {
        "success": True,
        "auditId": audit_ref.id,
        "filename": filename,
        "paragraphCount": paragraph_count,
        "issueCount": len(results),
        "compliance": compliance,
        "contentAnalysisError": content_analysis_error,
    }



@app.get("/api/health")
def health():
    return {"success": True, "service": "graduation-audit-api"}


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