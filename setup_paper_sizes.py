
from firebase_config import db

# أحجام الورق بوحدة المليمتر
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
    {"name": "B5 (JIS)", "width": 182, "height": 257}
]

# البحث عن مستند معيار حجم الورق
rules_ref = db.collection("rules")
query = rules_ref.where("checkType", "==", "paper_size").where(
    "documentType", "==", "final_report"
).limit(1)

documents = list(query.stream())

if not documents:
    raise RuntimeError("لم يتم العثور على معيار paper_size في Firebase.")

rule_doc = documents[0]

# تحديث الحقول المطلوبة فقط مع الاحتفاظ ببقية الحقول
rule_doc.reference.update({
    "options": paper_sizes,
    "expectedValue": {
        "name": "A4",
        "width": 210,
        "height": 297,
        "unit": "mm"
    }
})

print("تم تحديث أحجام الورق بنجاح.")
print(f"عدد الأحجام المضافة: {len(paper_sizes)}")
print(f"المستند المحدّث: {rule_doc.id}")
