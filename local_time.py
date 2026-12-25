"""التوقيت المحلي الموحّد للنظام (القاهرة).

السيرفر على PythonAnywhere شغال على UTC، فمن غير الحاجة دي كل حسابات الوقت
بتطلع غلط: ساعات العمل 9-14 كانت بتشتغل 11-16 بتوقيت مصر، و"النهاردة" كانت
بتقلب الساعة 2 صباحاً. مصر فيها توقيت صيفي، فبنستخدم zoneinfo بدل فرق ثابت +2.

الاستخدام: بدل datetime.now() استخدم now_local()، وبدل date.today() استخدم
today_local(). الدوال بترجّع datetime "naive" بالتوقيت المحلي عشان تتخزن في
الداتابيز وتتقارن بنفس شكل التوقيتات القديمة.
"""
from datetime import datetime, date
from zoneinfo import ZoneInfo

try:
    CAIRO = ZoneInfo("Africa/Cairo")
except Exception:  # لو النظام مفيهوش بيانات المناطق الزمنية (نادر)
    CAIRO = None


def now_local() -> datetime:
    """الوقت الحالي بتوقيت القاهرة، بدون timezone (naive)."""
    if CAIRO is None:
        return datetime.now()
    return datetime.now(CAIRO).replace(tzinfo=None)


def today_local() -> date:
    """تاريخ اليوم بتوقيت القاهرة."""
    return now_local().date()
