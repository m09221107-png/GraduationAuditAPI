
import firebase_admin
from firebase_admin import credentials, firestore
import os
import json

if not firebase_admin._apps:
    service_account_json = os.environ.get("FIREBASE_SERVICE_ACCOUNT_JSON")
    credentials_path = os.environ.get("GOOGLE_APPLICATION_CREDENTIALS")

    if service_account_json:
        service_account_info = json.loads(service_account_json)
        credential = credentials.Certificate(service_account_info)

    elif credentials_path:
        credential = credentials.Certificate(credentials_path)

    else:
        raise RuntimeError(
            "لم يتم تحديد بيانات اعتماد Firebase."
        )

    firebase_admin.initialize_app(credential)

db = firestore.client()
