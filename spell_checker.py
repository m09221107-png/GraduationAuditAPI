
from pathlib import Path
from functools import lru_cache
import re
import requests

from rapidfuzz import fuzz
from spylls.hunspell import Dictionary
from ar_corrector.corrector import Corrector


# ==========================================
# إعداد القواميس المحلية
# ==========================================

BASE_DIR = Path(__file__).resolve().parent
DICTIONARIES_DIR = BASE_DIR / "dictionaries"

# لن يتم تحميل القواميس عند تشغيل الموقع
# بل سيتم تحميل كل قاموس عند أول استخدام له.

arabic_dict = None
english_dict = None


def get_dictionary(language):
    """
    تحميل القاموس المطلوب عند الحاجة فقط،
    والاحتفاظ به لاستخدامه لاحقًا دون إعادة تحميله.
    """

    global arabic_dict, english_dict

    if language == "ar":

        if arabic_dict is None:
            print("جارٍ تحميل القاموس العربي...")

            arabic_dict = Dictionary.from_files(
                str(DICTIONARIES_DIR / "ar")
            )

            print("تم تحميل القاموس العربي بنجاح.")

        return arabic_dict

    elif language == "en":

        if english_dict is None:
            print("جارٍ تحميل القاموس الإنجليزي...")

            english_dict = Dictionary.from_files(
                str(DICTIONARIES_DIR / "en_US")
            )

            print("تم تحميل القاموس الإنجليزي بنجاح.")

        return english_dict

    else:
        raise ValueError("اللغة غير مدعومة")


# ==========================================
# إعداد المصحح العربي الإضافي
# ==========================================

_arabic_corrector = None


def get_arabic_corrector():
    """تحميل المصحح العربي مرة واحدة فقط عند الحاجة."""

    global _arabic_corrector

    if _arabic_corrector is None:
        _arabic_corrector = Corrector()

    return _arabic_corrector


# ==========================================
# التحقق من الكلمات والاقتراحات
# ==========================================

def check_word(word, language):
    return get_dictionary(language).lookup(word)


def suggest_corrections(word, language):
    return get_dictionary(language).suggest(word)


# ==========================================
# البحث عبر الإنترنت
# ==========================================

@lru_cache(maxsize=2000)
def search_english_online(word):
    """التحقق من الكلمة الإنجليزية عبر قاموس مجاني."""

    try:

        url = (
            "https://api.dictionaryapi.dev/api/v2/entries/en/"
            + requests.utils.quote(word)
        )

        response = requests.get(url, timeout=5)

        if response.status_code == 200:
            return True

        return False

    except requests.RequestException:
        return None


@lru_cache(maxsize=2000)
def search_arabic_online(word):
    """
    لا توجد خدمة تحقق عربية مدمجة حاليًا.
    """

    return None


# ==========================================
# اقتراحات التصحيح العربية الإضافية
# ==========================================

def suggest_arabic_corrections(word):
    """
    اقتراح تصحيحات عربية محافظة.
    لا تعرض إلا الكلمات الموجودة في القاموس المحلي.
    """

    try:

        candidates = []

        def add_candidate(candidate):

            if (
                candidate != word
                and get_dictionary("ar").lookup(candidate)
                and candidate not in candidates
            ):
                candidates.append(candidate)

        # 1. استبدال الهاء بالتاء المربوطة
        if word.endswith("ه"):
            add_candidate(word[:-1] + "ة")

        # 2. معالجة تكرار الحروف المتتالية
        collapsed = re.sub(r"(.)\1+", r"\1", word)

        if collapsed != word:
            add_candidate(collapsed)

        # 3. معالجة كتابة الواو المكررة بدل الهمزة على الواو
        if "وو" in word:
            add_candidate(word.replace("وو", "ؤو", 1))

        # 4. ترتيب الاقتراحات حسب التشابه
        ranked = []

        for candidate in candidates:

            similarity = fuzz.ratio(word, candidate)

            if similarity >= 65:
                ranked.append((candidate, similarity))

        ranked.sort(
            key=lambda item: item[1],
            reverse=True
        )

        return [
            candidate
            for candidate, score in ranked[:3]
        ]

    except Exception:
        return []


# ==========================================
# تصنيف الكلمات
# ==========================================

def classify_word(word, language):
    """
    تصنيف الكلمات دون عرض اقتراحات للتصحيح.
    """

    # البحث أولاً في القاموس المحلي
    if check_word(word, language):
        return "كلمة معروفة", []

    # ==========================================
    # التدقيق باللغة الإنجليزية
    # ==========================================

    if language == "en":

        # استبعاد الاختصارات والمصطلحات المختلطة
        if re.match(r"^[A-Z]{2,}", word):
            return "يحتاج إلى مراجعة", []

        if re.search(r"[a-z][A-Z]", word):
            return "يحتاج إلى مراجعة", []

        if len(word) < 5:
            return "يحتاج إلى مراجعة", []

        # التحقق من الكلمة عبر المصدر الإلكتروني
        online_result = search_english_online(word)

        if online_result is True:
            return "كلمة معروفة", []

        if online_result is None:
            return "يحتاج إلى مراجعة", []

        return "خطأ إملائي محتمل", []

    # ==========================================
    # التدقيق باللغة العربية
    # ==========================================

    elif language == "ar":

        arabic_suggestions = suggest_arabic_corrections(word)

        if arabic_suggestions:
            return "خطأ إملائي محتمل", []

        return "يحتاج إلى مراجعة", []

    # ==========================================
    # لغة غير مدعومة
    # ==========================================

    return "يحتاج إلى مراجعة", []
