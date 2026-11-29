
import firebase_admin
from firebase_admin import credentials, firestore
import os

if not firebase_admin._apps:
    credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")

    if not credentials_path:
        raise RuntimeError(
            "لم يتم تحديد مسار مفتاح Firebase."
        )

    credential = credentials.Certificate(credentials_path)
    firebase_admin.initialize_app(credential)

db = firestore.client()
