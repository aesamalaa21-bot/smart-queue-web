# Smart Queue — نظام الطابور الذكي لكلية الذكاء الاصطناعي، جامعة المنوفية

نظام ويب لإدارة طوابير مكاتب الكلية (شؤون الطلاب، الخزنة، المعامل، مكتب العميد) ومواعيد
الدكاترة والمعيدين، مع توقع ذكي لوقت الانتظار ولوحة تقارير للإدارة.

مشروع تخرج — Flask + SQLite + Bootstrap 5 (عربي RTL).

---

## المميزات

| الجزء | التفاصيل |
| --- | --- |
| الطالب | حجز دور في أي مكتب، حالة الدور والتذكرة، إلغاء التذكرة، دفع المصروفات أونلاين، حجز موعد مع دكتور، البحث في جداول الدكاترة (النهاردة / يوم معين / الأسبوع كله)، الإشعارات |
| الموظف | نداء التالي، بدء/إتمام الخدمة، تسجيل عدم الحضور، حذف تذكرة، شاشة عرض للمكتب |
| الخزنة | سجل مدفوعات كامل، بحث، فلتر بالتاريخ (من/إلى)، إجماليات لكل نوع رسوم، تصدير CSV |
| الدكتور / المعيد | إضافة وحذف مواعيد المقابلات، رؤية المواعيد المحجوزة بأسماء الطلاب |
| الأدمن | إحصائيات اليوم، إدارة المستخدمين (إضافة/تعديل/تعطيل)، إدارة المكاتب والخدمات، دقة موديل الذكاء الاصطناعي |
| شاشة العرض | `/display/<office_id>` شاشة كبيرة بدون تسجيل دخول، بتتحدث كل 15 ثانية |

## هيكل المشروع

```
project root/
├── app.py                # كل الـ routes والمنطق
├── database.py           # إنشاء الجداول + بيانات البداية
├── ai_model.py           # موديل توقع وقت الانتظار
├── local_time.py         # التوقيت المحلي (القاهرة) بدل UTC بتاع السيرفر
├── wsgi.py               # نقطة التشغيل لـ PythonAnywhere / gunicorn
├── requirements.txt
├── templates/            # صفحات HTML (Bootstrap 5 RTL)
├── README.md
└── .gitignore

قاعدة البيانات `smart_queue.db` بتتعمل محلياً أول تشغيل، ومش موجودة في الحزمة.
```

## التشغيل محلياً

```bash
python3 -m venv venv
source venv/bin/activate          # على ويندوز: venv\Scripts\activate
pip install -r requirements.txt

python app.py                     # بيعمل init_db ويشغل السيرفر على 127.0.0.1:5000
```

قاعدة البيانات `smart_queue.db` بتتعمل تلقائياً أول تشغيل مع بيانات البداية
(4 مكاتب، 5 خدمات، حسابات الموظفين والدكاترة والأدمن، وجداول المحاضرات).

### متغيرات البيئة

بتتقرأ من متغيرات البيئة أو من الملف `~/.smartqueue_env` (سطر `KEY=VALUE` في كل سطر):

| المتغير | الوظيفة |
| --- | --- |
| `SECRET_KEY` | مفتاح جلسات Flask — **مطلوب في الإنتاج** (من غيره بيتولد مفتاح عشوائي كل تشغيل) |
| `QUEUE_SENDER_EMAIL` | إيميل إرسال الإشعارات (Gmail) |
| `QUEUE_APP_PASSWORD` | App Password بتاع Gmail — من غيره إرسال الإيميل بيتقفل |
| `SESSION_COOKIE_SECURE` | افتراضياً `1`. حطها `0` مؤقتاً لو بتجرب على http بدون شهادة |

## النشر على PythonAnywhere

1. ارفع الملفات (أو `git clone`) في `~/mysite`.
2. Web tab ← Add a new web app ← Manual configuration ← Python 3.10.
3. في الـ WSGI configuration file، استبدل المحتوى بـ:

```python
import sys, os
path = "/home/<username>/mysite"
if path not in sys.path:
    sys.path.insert(0, path)
os.chdir(path)
from app import app as application
```

4. في Bash console: `pip install --user -r ~/mysite/requirements.txt`
5. ضيف `SECRET_KEY` في `~/.smartqueue_env`:

```bash
printf 'SECRET_KEY=%s\n' "$(python3 -c 'import secrets;print(secrets.token_hex(32))')" >> ~/.smartqueue_env
```

6. **مهم:** Web tab ← Security ← **Force HTTPS** ← Enable. الكوكي `SESSION_COOKIE_SECURE`
   مفعّلة، فمن غير HTTPS تسجيل الدخول مش هيشتغل.
7. Reload.

## ملاحظات أمنية

- كل فورم POST محمي بـ CSRF token (في الجلسة + hidden input)، وأي POST من غيره بيترفض.
- كوكي الجلسة: `HttpOnly` + `SameSite=Lax` + `Secure`.
- كلمات المرور متخزنة بـ `werkzeug.security` (PBKDF2).
- صفحات 403 / 404 / 500 عربية وبنفس شكل الموقع.
- شاشة العرض `/display/<office_id>` مفتوحة بدون تسجيل دخول (بتتعرض على شاشة في المكتب)
  وبتظهر الاسم الكامل للطالب.

## قاعدة البيانات

- `smart_queue.db` مش بيتحفظ في git (في `.gitignore`) — كل بيئة ليها قاعدة بياناتها.
- نسخة احتياطية قبل أي تعديل:

```bash
cp smart_queue.db smart_queue.db.bak
```
